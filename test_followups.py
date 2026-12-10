import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app as crm


class FollowUpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db_path = Path(directory.name) / "test.db"
        engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        self.session = sessionmaker(bind=engine)
        crm.Base.metadata.create_all(engine)

        timezones = {
            1: "Asia/Kolkata",
            2: "America/New_York",
            3: "Asia/Kathmandu",
            4: "UTC",
            5: "Australia/Lord_Howe",
            6: "Invalid/Timezone",
        }
        with self.session.begin() as db:
            for tenant, tz in timezones.items():
                db.add(crm.Tenant(id=tenant, name=f"Tenant {tenant}", timezone=tz))
                db.add(crm.Lead(id=tenant, tenant_id=tenant, name=f"Lead {tenant}"))

        def get_test_db():
            with self.session() as db:
                yield db

        crm.app.dependency_overrides[crm.get_db] = get_test_db
        self.addCleanup(crm.app.dependency_overrides.pop, crm.get_db)

    async def request(self, method, path, tenant, *, query=b"", payload=None):
        headers = [(b"x-tenant-id", str(tenant).encode())]
        body = b""
        if payload is not None:
            headers.append((b"content-type", b"application/json"))
            body = json.dumps(payload).encode()

        messages = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "query_string": query,
            "root_path": "",
            "headers": headers,
        }
        await crm.app(scope, receive, send)
        body = b"".join(message["body"] for message in messages if message["type"] == "http.response.body")
        return messages[0]["status"], json.loads(body)

    async def schedule(self, due_local, *, tenant=1, lead=None, note=None):
        lead = tenant if lead is None else lead
        return await self.request(
            "POST", f"/leads/{lead}/followups", tenant,
            payload={"due_local": due_local, "note": note},
        )

    async def poll(self, now, *, tenant=1, within_minutes=0):
        with patch.object(crm, "datetime") as clock:
            clock.now.return_value = now
            status, body = await self.request(
                "GET", "/followups/due", tenant, query=f"within_minutes={within_minutes}".encode(),
            )
        self.assertEqual(status, 200, body)
        return body

    def assert_no_followups(self):
        with self.session() as db:
            self.assertEqual(db.query(crm.FollowUp).count(), 0)

    async def test_acme_followup_is_stored_and_polled_at_correct_utc_time(self):
        status, followup = await self.schedule("2026-12-15T09:00:00", note="Demo call")
        self.assertEqual(status, 200, followup)
        self.assertEqual(followup["due_at_utc"], "2026-12-15T03:30:00")
        self.assertEqual(followup["due_local"], "2026-12-15 09:00 IST")
        self.assertEqual(followup["note"], "Demo call")
        self.assertFalse(followup["done"])
        with self.session() as db:
            stored = db.get(crm.FollowUp, followup["id"])
            self.assertEqual(stored.due_at_utc, datetime(2026, 12, 15, 3, 30))

        due = datetime(2026, 12, 15, 3, 30, tzinfo=timezone.utc)
        self.assertEqual(await self.poll(due - timedelta(seconds=1)), [])
        self.assertEqual(await self.poll(due), [followup])

    async def test_local_to_utc_handles_date_rollovers_and_fractional_offsets(self):
        cases = [
            (1, "2027-01-01T00:15:00", "2026-12-31T18:45:00", "2027-01-01 00:15 IST"),
            (2, "2026-12-31T23:30:00", "2027-01-01T04:30:00", "2026-12-31 23:30 EST"),
            (3, "2026-12-15T09:00:00", "2026-12-15T03:15:00", "2026-12-15 09:00 +0545"),
            (4, "2028-02-29T09:00:12.123456", "2028-02-29T09:00:12.123456", "2028-02-29 09:00 UTC"),
        ]
        for tenant, supplied, expected_utc, expected_local in cases:
            with self.subTest(tenant=tenant, supplied=supplied):
                status, followup = await self.schedule(supplied, tenant=tenant)
                self.assertEqual(status, 200, followup)
                self.assertEqual(followup["due_at_utc"], expected_utc)
                self.assertEqual(followup["due_local"], expected_local)

    async def test_offset_aware_input_represents_an_explicit_instant(self):
        inputs = ["2026-12-15T03:30:00Z", "2026-12-15T09:00:00+05:30", "2026-12-14T22:30:00-05:00"]
        for supplied in inputs:
            with self.subTest(supplied=supplied):
                status, followup = await self.schedule(supplied)
                self.assertEqual(status, 200, followup)
                self.assertEqual(followup["due_at_utc"], "2026-12-15T03:30:00")
                self.assertEqual(followup["due_local"], "2026-12-15 09:00 IST")

    async def test_valid_times_on_each_side_of_spring_forward(self):
        for supplied, expected_utc in [
            ("2026-03-08T01:59:59", "2026-03-08T06:59:59"),
            ("2026-03-08T03:00:00", "2026-03-08T07:00:00"),
        ]:
            with self.subTest(supplied=supplied):
                status, followup = await self.schedule(supplied, tenant=2)
                self.assertEqual(status, 200, followup)
                self.assertEqual(followup["due_at_utc"], expected_utc)

    async def test_nonexistent_local_times_are_rejected(self):
        for tenant, supplied in [(2, "2026-03-08T02:30:00"), (5, "2026-10-04T02:15:00")]:
            with self.subTest(tenant=tenant):
                status, body = await self.schedule(supplied, tenant=tenant)
                self.assertEqual(status, 422, body)
                self.assertIn("does not exist", body["detail"])
        self.assert_no_followups()

    async def test_repeated_local_times_require_an_offset(self):
        for tenant, supplied in [(2, "2026-11-01T01:30:00"), (5, "2026-04-05T01:45:00")]:
            with self.subTest(tenant=tenant):
                status, body = await self.schedule(supplied, tenant=tenant)
                self.assertEqual(status, 422, body)
                self.assertIn("ambiguous", body["detail"])
        self.assert_no_followups()

    async def test_explicit_offsets_distinguish_repeated_hours(self):
        for offset, expected_utc, tz_abbreviation in [
            ("-04:00", "2026-11-01T05:30:00", "EDT"),
            ("-05:00", "2026-11-01T06:30:00", "EST"),
        ]:
            with self.subTest(offset=offset):
                status, followup = await self.schedule(f"2026-11-01T01:30:00{offset}", tenant=2)
                self.assertEqual(status, 200, followup)
                self.assertEqual(followup["due_at_utc"], expected_utc)
                self.assertEqual(followup["due_local"], f"2026-11-01 01:30 {tz_abbreviation}")

    async def test_invalid_dates_and_out_of_range_conversions_are_rejected(self):
        for supplied in ["2026-02-30T09:00:00", "0001-01-01T00:00:00", "9999-12-31T23:59:59Z"]:
            with self.subTest(supplied=supplied):
                status, body = await self.schedule(supplied)
                self.assertEqual(status, 422, body)
        self.assert_no_followups()

    async def test_bad_tenant_timezone_leaves_no_row(self):
        status, body = await self.schedule("2026-12-15T09:00:00", tenant=6)
        self.assertEqual(status, 500, body)
        self.assertEqual(body["detail"], "Invalid tenant timezone")
        self.assert_no_followups()

    async def test_missing_or_other_tenant_lead_cannot_be_scheduled(self):
        for lead in (2, 999):
            with self.subTest(lead=lead):
                status, body = await self.schedule("2026-12-15T09:00:00", lead=lead)
                self.assertEqual(status, 404, body)
        self.assert_no_followups()

    async def test_poll_window_keeps_existing_utc_rows_and_filters_by_tenant_and_status(self):
        now = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
        horizon = now.replace(tzinfo=None) + timedelta(minutes=30)
        with self.session.begin() as db:
            db.add_all([
                crm.FollowUp(id=1, tenant_id=1, lead_id=1, due_at_utc=horizon),
                crm.FollowUp(id=2, tenant_id=1, lead_id=1, due_at_utc=horizon - timedelta(hours=1)),
                crm.FollowUp(id=3, tenant_id=1, lead_id=1, due_at_utc=horizon + timedelta(microseconds=1)),
                crm.FollowUp(id=4, tenant_id=1, lead_id=1, due_at_utc=horizon, done=True),
                crm.FollowUp(id=5, tenant_id=2, lead_id=2, due_at_utc=horizon),
            ])

        due = await self.poll(now, within_minutes=30)
        self.assertEqual([followup["id"] for followup in due], [2, 1])
        self.assertEqual(due[-1]["due_local"], "2026-12-15 09:00 IST")
        self.assertEqual(due[-1]["due_at_utc"], "2026-12-15T03:30:00")


if __name__ == "__main__":
    unittest.main()
