"""
Stantech - Agent Tools API (CRM)

A small multi-tenant service that our AI sales agent and our human sales reps
both call. Tenants are separate customer companies sharing one database; every
request carries X-Tenant-Id (and X-User-Id for the acting rep or agent).

Run:  python app.py      (reseeds crm.db every time)
Docs: http://localhost:8000/docs
"""
from __future__ import annotations

import os
import random
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, BeforeValidator, Field
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Integer, String,
                        Text, case, create_engine, insert, literal, select, text, update)
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crm.db")
engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


# --------------------------------------------------------------------------- models
class Tenant(Base):
    __tablename__ = "tenants"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    timezone = Column(String, nullable=False, default="Asia/Kolkata")


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    name = Column(String, nullable=False)
    is_agent = Column(Boolean, default=False)   # True for the AI agent's service user


class Lead(Base):
    __tablename__ = "leads"
    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    name = Column(String, nullable=False)
    company = Column(String)
    phone = Column(String)
    stage = Column(String, default="new")       # new / contacted / qualified / won / lost
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    owner = relationship("User")
    notes = relationship("Note", back_populates="lead")


class Note(Base):
    __tablename__ = "notes"
    id = Column(Integer, primary_key=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    lead = relationship("Lead", back_populates="notes")
    author = relationship("User")


class FollowUp(Base):
    __tablename__ = "followups"
    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False)
    due_at_utc = Column(DateTime, nullable=False)   # always stored in UTC
    note = Column(String)
    done = Column(Boolean, default=False)


class OutboundMessage(Base):
    __tablename__ = "outbound_messages"
    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False)
    channel = Column(String, default="whatsapp")
    body = Column(Text, nullable=False)
    idempotency_key = Column(String, nullable=True)
    status = Column(String, default="queued")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


# --------------------------------------------------------------------------- app
app = FastAPI(title="Stantech Agent Tools API", version="0.4.1")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def tenant_id(x_tenant_id: int = Header(...)) -> int:
    return x_tenant_id


def current_user(x_user_id: int = Header(...), tenant: int = Depends(tenant_id),
                 db: Session = Depends(get_db)) -> User:
    user = db.query(User).filter(User.id == x_user_id, User.tenant_id == tenant).first()
    if not user:
        raise HTTPException(401, "unknown user for tenant")
    return user


# --------------------------------------------------------------------------- schemas
class LeadIn(BaseModel):
    name: str
    company: Optional[str] = None
    phone: Optional[str] = None


class LeadOut(BaseModel):
    id: int
    name: str
    company: Optional[str]
    phone: Optional[str]
    stage: str
    owner_id: Optional[int]
    owner_name: Optional[str]


class NoteIn(BaseModel):
    body: str


class NoteOut(BaseModel):
    id: int
    lead_id: int
    author: str
    body: str
    created_at: datetime


class FollowUpIn(BaseModel):
    due_local: datetime = Field(
        ...,
        description=(
            "Wall-clock time in the tenant's timezone, e.g. 2026-12-15T09:00:00. "
            "An explicit UTC offset specifies the instant and is required for a repeated local time."
        ),
    )
    note: Optional[str] = None


class FollowUpOut(BaseModel):
    id: int
    lead_id: int
    due_at_utc: datetime
    due_local: str
    note: Optional[str]
    done: bool


class MessageIn(BaseModel):
    lead_id: int
    body: str
    channel: str = "whatsapp"


class MessageOut(BaseModel):
    id: int
    lead_id: int
    channel: str
    status: str


# --------------------------------------------------------------------------- helpers
def lead_out(l: Lead) -> LeadOut:
    return LeadOut(id=l.id, name=l.name, company=l.company, phone=l.phone, stage=l.stage,
                   owner_id=l.owner_id, owner_name=l.owner.name if l.owner else None)


def to_local(dt_utc: datetime, tz: str) -> str:
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M %Z")


def followup_due_utc(due_local: datetime, tz: ZoneInfo) -> datetime:
    if due_local.utcoffset() is not None:
        return due_local.astimezone(timezone.utc).replace(tzinfo=None)

    # Try both occurrences of a repeated wall time. A skipped wall time cannot round-trip.
    candidates = set()
    for fold in (0, 1):
        utc = due_local.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)
        if utc.astimezone(tz).replace(tzinfo=None) == due_local:
            candidates.add(utc)

    if not candidates:
        raise HTTPException(422, "due_local does not exist in the tenant timezone")
    if len(candidates) > 1:
        raise HTTPException(422, "due_local is ambiguous in the tenant timezone; supply an explicit UTC offset")
    return candidates.pop().replace(tzinfo=None)


# --------------------------------------------------------------------------- leads
@app.post("/leads", response_model=LeadOut)
def create_lead(payload: LeadIn, tenant: int = Depends(tenant_id), db: Session = Depends(get_db)):
    lead = Lead(tenant_id=tenant, name=payload.name, company=payload.company, phone=payload.phone)
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return lead_out(lead)


def validate_pagination_integer(value: object) -> object:
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value.strip()) is None:
        raise ValueError("must be an integer")
    return value


@app.get("/leads", response_model=list[LeadOut])
def list_leads(
    q: Optional[str] = None,
    page: Annotated[int, Query(ge=1), BeforeValidator(validate_pagination_integer)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100), BeforeValidator(validate_pagination_integer)] = 20,
    tenant: int = Depends(tenant_id),
    db: Session = Depends(get_db),
):
    """List leads for the tenant, newest first. `q` does a case-insensitive match on name or company."""
    offset = (page - 1) * page_size
    # SQLite requires signed 64-bit offsets. A page beyond that range is necessarily empty.
    if offset >= 2**63:
        return []
    if q:
        # free-text search; we build the SQL by hand because the ORM's ilike was slow on big tenants
        sql = text(
            "SELECT id FROM leads WHERE tenant_id = :tenant AND "
            "(lower(name) LIKE lower(:pattern) OR lower(company) LIKE lower(:pattern)) "
            "ORDER BY id DESC LIMIT :page_size OFFSET :offset"
        )
        ids = db.scalars(sql, {
            "tenant": tenant,
            "pattern": f"%{q}%",
            "page_size": page_size,
            "offset": offset,
        }).all()
        rows = db.query(Lead).filter(Lead.id.in_(ids)).order_by(Lead.id.desc()).all() if ids else []
    else:
        rows = (db.query(Lead).filter(Lead.tenant_id == tenant)
                .order_by(Lead.id.desc()).offset(offset).limit(page_size).all())
    return [lead_out(l) for l in rows]


@app.get("/leads/{lead_id}", response_model=LeadOut)
def get_lead(lead_id: int, tenant: int = Depends(tenant_id), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.tenant_id == tenant).first()
    if not lead:
        raise HTTPException(404, "lead not found")
    return lead_out(lead)


@app.post("/leads/{lead_id}/claim", response_model=LeadOut)
def claim_lead(lead_id: int, user: User = Depends(current_user), tenant: int = Depends(tenant_id),
               db: Session = Depends(get_db)):
    """A rep (or the agent on a rep's behalf) takes ownership of an unowned lead."""
    scope = (Lead.id == lead_id, Lead.tenant_id == tenant)
    # Ownership and stage are updated only if this lead is still unowned at write time.
    result = db.execute(
        update(Lead).where(*scope, Lead.owner_id.is_(None)).values(
            owner_id=user.id,
            stage=case((Lead.stage == "new", "contacted"), else_=Lead.stage),
        ),
        execution_options={"synchronize_session": False},
    )
    lead = db.query(Lead).filter(*scope).populate_existing().one_or_none()
    if lead is None:
        raise HTTPException(404, "lead not found")
    if result.rowcount != 1:
        raise HTTPException(409, f"lead already owned by user {lead.owner_id}")
    response = lead_out(lead)
    db.commit()
    return response


# --------------------------------------------------------------------------- notes
@app.get("/leads/{lead_id}/notes", response_model=list[NoteOut])
def list_notes(lead_id: int, tenant: int = Depends(tenant_id), db: Session = Depends(get_db)):
    # Start from the tenant's lead so an empty note list is distinct from an inaccessible lead.
    rows = (db.query(Note, User.name)
            .select_from(Lead)
            .join(Tenant, Tenant.id == Lead.tenant_id)
            .outerjoin(Lead.notes)
            .outerjoin(Note.author.and_(User.tenant_id == Lead.tenant_id))
            .filter(Lead.id == lead_id, Lead.tenant_id == tenant)
            .order_by(Note.created_at.desc()).all())
    if not rows:
        raise HTTPException(404, "lead not found")
    return [NoteOut(id=note.id, lead_id=note.lead_id, author=author, body=note.body, created_at=note.created_at)
            for note, author in rows if note is not None and author is not None]


@app.post("/leads/{lead_id}/notes", response_model=NoteOut)
def add_note(lead_id: int, payload: NoteIn, user: User = Depends(current_user),
             tenant: int = Depends(tenant_id), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.tenant_id == tenant).first()
    if not lead:
        raise HTTPException(404, "lead not found")
    # Product rule: only the lead's owner (or the agent) may write notes on an owned lead.
    if lead.owner_id is not None and lead.owner_id != user.id and not user.is_agent:
        raise HTTPException(403, "only the lead owner can add notes")
    note = Note(lead_id=lead.id, author_id=user.id, body=payload.body)
    db.add(note)
    db.commit()
    db.refresh(note)
    return NoteOut(id=note.id, lead_id=note.lead_id, author=user.name, body=note.body, created_at=note.created_at)


# --------------------------------------------------------------------------- follow-ups
@app.post("/leads/{lead_id}/followups", response_model=FollowUpOut)
def schedule_followup(lead_id: int, payload: FollowUpIn, tenant: int = Depends(tenant_id),
                      db: Session = Depends(get_db)):
    """Schedule a follow-up using the tenant timezone or an explicit UTC offset."""
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.tenant_id == tenant).first()
    if not lead:
        raise HTTPException(404, "lead not found")
    t = db.get(Tenant, tenant)
    if t is None:
        raise HTTPException(404, "tenant not found")
    try:
        tz = ZoneInfo(t.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(500, "Invalid tenant timezone") from exc
    try:
        due_utc = followup_due_utc(payload.due_local, tz)
        due_local = to_local(due_utc, t.timezone)
    except OverflowError as exc:
        raise HTTPException(422, "due_local is outside the supported datetime range") from exc

    fu = FollowUp(tenant_id=tenant, lead_id=lead.id, due_at_utc=due_utc, note=payload.note)
    db.add(fu)
    db.commit()
    db.refresh(fu)
    return FollowUpOut(id=fu.id, lead_id=fu.lead_id, due_at_utc=fu.due_at_utc,
                       due_local=due_local, note=fu.note, done=fu.done)


@app.get("/followups/due", response_model=list[FollowUpOut])
def due_followups(within_minutes: int = 60, tenant: int = Depends(tenant_id), db: Session = Depends(get_db)):
    """Follow-ups due in the next `within_minutes` minutes (the agent polls this every minute)."""
    t = db.get(Tenant, tenant)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    horizon = now + timedelta(minutes=within_minutes)
    rows = (db.query(FollowUp).filter(FollowUp.tenant_id == tenant, FollowUp.done == False,
                                      FollowUp.due_at_utc <= horizon).order_by(FollowUp.due_at_utc).all())
    return [FollowUpOut(id=f.id, lead_id=f.lead_id, due_at_utc=f.due_at_utc,
                        due_local=to_local(f.due_at_utc, t.timezone), note=f.note, done=f.done) for f in rows]


# --------------------------------------------------------------------------- messages
@app.post("/messages", response_model=MessageOut)
def send_message(payload: MessageIn, idempotency_key: Optional[str] = Header(None, pattern=r"\S"),
                 user: User = Depends(current_user), tenant: int = Depends(tenant_id),
                 db: Session = Depends(get_db)):
    """Queue a message or return the existing message for a matching tenant idempotency key."""
    lead = db.query(Lead).filter(Lead.id == payload.lead_id, Lead.tenant_id == tenant).first()
    if not lead:
        raise HTTPException(404, "lead not found")
    values = {
        "tenant_id": tenant,
        "lead_id": lead.id,
        "channel": payload.channel,
        "body": payload.body,
        "idempotency_key": idempotency_key,
    }
    if idempotency_key is None:
        msg = OutboundMessage(**values)
        db.add(msg)
        db.flush()
    else:
        same_key = select(OutboundMessage).where(
            OutboundMessage.tenant_id == tenant, OutboundMessage.idempotency_key == idempotency_key,
        )
        # SQLite serializes writes, so the existence check and insert are one statement.
        new_message = select(*(literal(value) for value in values.values())).where(~same_key.exists())
        db.execute(insert(OutboundMessage.__table__).from_select(values.keys(), new_message))
        # Earlier versions allowed duplicates. The first message remains the canonical result.
        msg = db.scalars(same_key.order_by(OutboundMessage.id).limit(1)).one()
        if (msg.lead_id, msg.channel, msg.body) != (lead.id, payload.channel, payload.body):
            raise HTTPException(409, "idempotency key already used for a different message")

    response = MessageOut(id=msg.id, lead_id=msg.lead_id, channel=msg.channel, status=msg.status)
    db.commit()
    return response


@app.get("/messages", response_model=list[MessageOut])
def list_messages(lead_id: Optional[int] = None, tenant: int = Depends(tenant_id), db: Session = Depends(get_db)):
    qry = db.query(OutboundMessage).filter(OutboundMessage.tenant_id == tenant)
    if lead_id is not None:
        qry = qry.filter(OutboundMessage.lead_id == lead_id)
    return [MessageOut(id=m.id, lead_id=m.lead_id, channel=m.channel, status=m.status)
            for m in qry.order_by(OutboundMessage.id).all()]


# --------------------------------------------------------------------------- seed
FIRST = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Sana", "Vihaan", "Zara", "Ishaan", "Nisha",
         "Arjun", "Priya", "Dev", "Anaya", "Kian", "Riya", "Neil", "Tara", "Yash", "Mira"]
LAST = ["Sharma", "Mehta", "O'Brien", "Kapoor", "Iyer", "D'Souza", "Bose", "Nair", "Gill", "Rao",
        "Khan", "Malhotra", "Reddy", "Joshi", "Sethi", "Pillai", "Chawla", "Dutta", "Verma", "Bhatia"]
COMPANIES = ["Northwind Traders", "Ridgeline Logistics", "Bluegrass Foods", "Harbor Textiles", "Pinecrest Pharma",
             "Summit Realty", "Oakwood Motors", "Lumen Energy", "Copperline Metals", "Vantage Retail"]


def seed():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    rnd = random.Random(42)
    db = SessionLocal()
    acme = Tenant(id=1, name="Acme Motors", timezone="Asia/Kolkata")
    zen = Tenant(id=2, name="Zenith Pharma", timezone="Asia/Kolkata")
    db.add_all([acme, zen])
    users = [User(id=1, tenant_id=1, name="Ravi (rep)"), User(id=2, tenant_id=1, name="Pooja (rep)"),
             User(id=3, tenant_id=1, name="acme-agent", is_agent=True),
             User(id=4, tenant_id=2, name="Karan (rep)"), User(id=5, tenant_id=2, name="Sneha (rep)"),
             User(id=6, tenant_id=2, name="zenith-agent", is_agent=True)]
    db.add_all(users)
    db.flush()
    leads = []
    for i in range(1, 61):
        t = 1 if i <= 42 else 2
        owner = None
        if rnd.random() < 0.5:
            owner = rnd.choice([1, 2] if t == 1 else [4, 5])
        leads.append(Lead(id=i, tenant_id=t, name=f"{rnd.choice(FIRST)} {rnd.choice(LAST)}",
                          company=rnd.choice(COMPANIES), phone=f"9{rnd.randint(100000000, 999999999)}",
                          stage=rnd.choice(["new", "new", "contacted", "qualified", "won", "lost"]) if owner else "new",
                          owner_id=owner, created_at=datetime(2026, 11, 1) + timedelta(hours=i * 7)))
    # a few guaranteed search targets
    leads[4].name = "Siobhan O'Brien"; leads[4].company = "Harbor Textiles"
    leads[9].name = "Marcus D'Souza"; leads[9].company = "Ridgeline Logistics"
    db.add_all(leads)
    db.flush()
    notes = []
    for i in range(1, 61):
        t = 1 if i <= 42 else 2
        for _ in range(rnd.randint(0, 2)):
            notes.append(Note(lead_id=i, author_id=rnd.choice([1, 2] if t == 1 else [4, 5]),
                              body=rnd.choice(["Called, no answer.", "Interested, wants a demo next week.",
                                               "Asked for pricing sheet.", "Decision maker is the CFO.",
                                               "Follow up after their board meeting."]),
                              created_at=datetime(2026, 11, 20) + timedelta(hours=rnd.randint(1, 300))))
    # Zenith Pharma's lead 50 carries a sensitive note
    notes.append(Note(lead_id=50, author_id=4, created_at=datetime(2026, 12, 1, 10, 0),
                      body="CONFIDENTIAL - Zenith internal: offered 38% off list to win against Acme Motors. Do not share."))
    db.add_all(notes)
    db.add_all([FollowUp(tenant_id=1, lead_id=3, due_at_utc=datetime(2026, 12, 15, 3, 30), note="Demo call"),
                FollowUp(tenant_id=1, lead_id=7, due_at_utc=datetime(2026, 12, 16, 5, 0), note="Send proposal"),
                FollowUp(tenant_id=2, lead_id=47, due_at_utc=datetime(2026, 12, 15, 4, 0), note="Pricing discussion")])
    db.commit()
    db.close()


if __name__ == "__main__":
    import uvicorn
    seed()
    print(f"seeded {DB_PATH}")
    uvicorn.run(app, host="0.0.0.0", port=8000)
