import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import app as crm
from api_test_support import ApiTestCase


class CrmWorkflowTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add_all([
                crm.Tenant(id=1, name="Acme Motors", timezone="Asia/Kolkata"),
                crm.Tenant(id=2, name="Zenith Pharma", timezone="UTC"),
                crm.User(id=1, tenant_id=1, name="Acme rep"),
                crm.User(id=2, tenant_id=2, name="Zenith agent", is_agent=True),
                crm.Lead(id=100, tenant_id=1, name="Acme lead"),
                crm.Lead(id=101, tenant_id=1, name="Second Acme lead"),
                crm.Lead(id=200, tenant_id=2, name="Zenith lead"),
            ])

    async def ok(self, method, path, tenant=1, **options):
        status, body = await self.request(method, path, tenant, **options)
        self.assertEqual(status, 200, body)
        return body

    async def test_lead_workflow_through_all_ten_routes(self):
        payload = {"name": "Siobhan O'Brien", "company": "Harbor Textiles", "phone": "+919876543210"}
        lead = await self.ok("POST", "/leads", payload=payload)
        lead_id = lead["id"]
        path = f"/leads/{lead_id}"
        self.assertEqual(lead, {**payload, "id": lead_id, "stage": "new", "owner_id": None, "owner_name": None})
        self.assertEqual(await self.ok("GET", "/leads", query={"q": "O'Brien"}), [lead])

        claimed = await self.ok("POST", f"{path}/claim", user=1)
        self.assertEqual(claimed, {**lead, "stage": "contacted", "owner_id": 1, "owner_name": "Acme rep"})
        self.assertEqual(await self.ok("GET", path), claimed)

        note = await self.ok("POST", f"{path}/notes", user=1, payload={"body": "Demo confirmed"})
        self.assertEqual((note["lead_id"], note["author"], note["body"]), (lead_id, "Acme rep", "Demo confirmed"))
        self.assertEqual(await self.ok("GET", f"{path}/notes"), [note])

        followup = await self.ok("POST", f"{path}/followups", payload={"due_local": "2026-12-15T09:00:00"})
        self.assertEqual((followup["lead_id"], followup["due_at_utc"]), (lead_id, "2026-12-15T03:30:00"))
        with patch.object(crm, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
            self.assertEqual(await self.ok("GET", "/followups/due"), [followup])

        message = await self.ok("POST", "/messages", user=1, idempotency_key="demo-confirmation",
                                payload={"lead_id": lead_id, "body": "Your demo is confirmed"})
        self.assertEqual((message["lead_id"], message["channel"], message["status"]), (lead_id, "whatsapp", "queued"))
        self.assertEqual(await self.ok("GET", "/messages", query={"lead_id": lead_id}), [message])

    async def test_lead_creation_defaults_optional_fields(self):
        lead = await self.ok("POST", "/leads", payload={"name": "New prospect"})
        self.assertIsNone(lead["phone"])
        self.assertIsNone(lead["company"])
        self.assertEqual(await self.ok("GET", f"/leads/{lead['id']}"), lead)

    async def test_invalid_lead_creation_returns_422_without_inserting(self):
        for payload in ({}, {"name": 17}):
            with self.subTest(payload=payload):
                status, error = await self.request("POST", "/leads", 1, payload=payload)
                self.assertEqual(status, 422, error)
                self.assertIn(["body", "name"], [item["loc"] for item in error["detail"]])
        with self.session() as db:
            self.assertEqual(db.query(crm.Lead).count(), 3)

    async def test_lead_detail_returns_the_same_404_for_foreign_and_missing_leads(self):
        for lead_id in (200, 999):
            with self.subTest(lead_id=lead_id):
                self.assertEqual(await self.request("GET", f"/leads/{lead_id}", 1),
                                 (404, {"detail": "lead not found"}))
        status, error = await self.request("GET", "/leads/invalid", 1)
        self.assertEqual(status, 422, error)
        self.assertEqual(error["detail"][0]["loc"], ["path", "lead_id"])

    async def test_list_messages_preserves_queue_order_and_filters_by_lead_and_tenant(self):
        first = await self.ok("POST", "/messages", user=1, payload={"lead_id": 100, "body": "First queued"})
        foreign = await self.ok("POST", "/messages", 2, user=2, payload={"lead_id": 200, "body": "Tenant two"})
        second = await self.ok("POST", "/messages", user=1, payload={"lead_id": 101, "body": "Second queued"})
        third = await self.ok("POST", "/messages", user=1, payload={"lead_id": 100, "body": "Third queued"})

        self.assertEqual(await self.ok("GET", "/messages"), [first, second, third])
        self.assertEqual(await self.ok("GET", "/messages", 2), [foreign])
        self.assertEqual(await self.ok("GET", "/messages", query={"lead_id": 100}), [first, third])
        for lead_id in (200, 999):
            with self.subTest(lead_id=lead_id):
                self.assertEqual(await self.ok("GET", "/messages", query={"lead_id": lead_id}), [])
        status, error = await self.request("GET", "/messages", 1, query={"lead_id": "invalid"})
        self.assertEqual(status, 422, error)
        self.assertEqual(error["detail"][0]["loc"], ["query", "lead_id"])


if __name__ == "__main__":
    unittest.main()
