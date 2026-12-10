import unittest
from datetime import datetime

import app as crm
from api_test_support import ApiTestCase


class NoteIsolationTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add_all([
                crm.Tenant(id=1, name="Acme Motors"),
                crm.Tenant(id=2, name="Zenith Pharma"),
                crm.User(id=1, tenant_id=1, name="Acme owner"),
                crm.User(id=2, tenant_id=1, name="Acme rep"),
                crm.User(id=3, tenant_id=1, name="Acme agent", is_agent=True),
                crm.User(id=4, tenant_id=2, name="Zenith rep"),
                crm.Lead(id=100, tenant_id=1, name="Acme lead", owner_id=1),
                crm.Lead(id=101, tenant_id=1, name="Acme lead without notes"),
                crm.Lead(id=102, tenant_id=1, name="Another Acme lead"),
                crm.Lead(id=200, tenant_id=2, name="Zenith lead"),
                crm.Lead(id=201, tenant_id=2, name="Zenith lead without notes"),
                crm.Note(id=1, lead_id=100, author_id=1, body="Acme follow-up", created_at=datetime(2026, 12, 8)),
                crm.Note(id=2, lead_id=100, author_id=3, body="Acme introduction", created_at=datetime(2026, 12, 7)),
                crm.Note(id=3, lead_id=102, author_id=2, body="Different Acme lead"),
                crm.Note(id=4, lead_id=200, author_id=4, body="Zenith introduction"),
            ])

    async def get_notes(self, tenant, lead):
        return await self.request("GET", f"/leads/{lead}/notes", tenant)

    async def add_note(self, tenant, lead, user, body):
        return await self.request("POST", f"/leads/{lead}/notes", tenant, user=user, payload={"body": body})

    async def test_tenant_reads_only_the_selected_leads_notes_newest_first(self):
        status, notes = await self.get_notes(1, 100)
        self.assertEqual(status, 200, notes)
        self.assertEqual(notes, [
            {"id": 1, "lead_id": 100, "author": "Acme owner", "body": "Acme follow-up", "created_at": "2026-12-08T00:00:00"},
            {"id": 2, "lead_id": 100, "author": "Acme agent", "body": "Acme introduction", "created_at": "2026-12-07T00:00:00"},
        ])

        status, notes = await self.get_notes(2, 200)
        self.assertEqual(status, 200, notes)
        self.assertEqual([(note["lead_id"], note["author"], note["body"]) for note in notes],
                         [(200, "Zenith rep", "Zenith introduction")])

    async def test_other_tenant_leads_and_missing_leads_return_the_same_404(self):
        for tenant, lead in [(1, 200), (2, 100), (1, 201), (1, 999), (99, 100)]:
            with self.subTest(tenant=tenant, lead=lead):
                self.assertEqual(await self.get_notes(tenant, lead), (404, {"detail": "lead not found"}))

    async def test_own_lead_without_notes_returns_empty_list(self):
        self.assertEqual(await self.get_notes(1, 101), (200, []))
        self.assertEqual(await self.get_notes(2, 201), (200, []))

    async def test_missing_or_invalid_tenant_header_returns_422(self):
        for tenant in (None, "not-a-tenant", ""):
            with self.subTest(tenant=tenant):
                status, body = await self.get_notes(tenant, 100)
                self.assertEqual(status, 422, body)
                self.assertEqual(body["detail"][0]["loc"], ["header", "x-tenant-id"])

    async def test_notes_with_missing_or_foreign_authors_are_excluded(self):
        with self.session.begin() as db:
            db.add_all([
                crm.Note(lead_id=100, author_id=4, body="Foreign author on an Acme lead"),
                crm.Note(lead_id=100, author_id=999, body="Missing author"),
                crm.Note(lead_id=101, author_id=4, body="Only note has a foreign author"),
            ])

        status, notes = await self.get_notes(1, 100)
        self.assertEqual(status, 200, notes)
        self.assertEqual([note["id"] for note in notes], [1, 2])
        self.assertEqual(await self.get_notes(1, 101), (200, []))

    async def test_orphaned_notes_and_leads_are_inaccessible(self):
        with self.session.begin() as db:
            db.add_all([
                crm.User(id=5, tenant_id=3, name="Orphaned user"),
                crm.Lead(id=300, tenant_id=3, name="Orphaned lead"),
                crm.Note(lead_id=300, author_id=5, body="Missing tenant"),
                crm.Note(lead_id=999, author_id=1, body="Missing lead"),
            ])

        self.assertEqual(await self.get_notes(3, 300), (404, {"detail": "lead not found"}))
        self.assertEqual(await self.get_notes(1, 999), (404, {"detail": "lead not found"}))

    async def test_owner_agent_and_rep_can_read_back_notes_they_are_allowed_to_write(self):
        for lead, user, body in [(100, 1, "Owner note"), (100, 3, "Agent note"), (101, 2, "Rep note")]:
            with self.subTest(lead=lead, user=user):
                status, note = await self.add_note(1, lead, user, body)
                self.assertEqual(status, 200, note)
                status, notes = await self.get_notes(1, lead)
                self.assertEqual(status, 200, notes)
                self.assertIn(note, notes)

    async def test_note_writes_still_enforce_ownership_and_tenant_membership(self):
        self.assertEqual((await self.add_note(1, 100, 2, "Non-owner note"))[0], 403)
        self.assertEqual((await self.add_note(1, 100, 4, "Foreign actor note"))[0], 401)
        self.assertEqual((await self.add_note(2, 100, 4, "Foreign target note"))[0], 404)
        status, notes = await self.get_notes(1, 100)
        self.assertEqual(status, 200, notes)
        self.assertEqual([note["id"] for note in notes], [1, 2])


if __name__ == "__main__":
    unittest.main()
