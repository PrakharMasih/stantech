import asyncio
import unittest
from threading import Barrier

from sqlalchemy import event

import app as crm
from api_test_support import ApiTestCase


class LeadClaimTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add_all([
                crm.Tenant(id=1, name="Acme Motors"),
                crm.Tenant(id=2, name="Zenith Pharma"),
                crm.User(id=1, tenant_id=1, name="Acme rep"),
                crm.User(id=2, tenant_id=1, name="Acme agent", is_agent=True),
                crm.User(id=3, tenant_id=2, name="Zenith rep"),
                crm.Lead(id=100, tenant_id=1, name="Unowned lead"),
                crm.Lead(id=101, tenant_id=1, name="Second unowned lead"),
                crm.Lead(id=102, tenant_id=1, name="Contacted lead", stage="contacted"),
                crm.Lead(id=103, tenant_id=1, name="Qualified lead", stage="qualified"),
                crm.Lead(id=104, tenant_id=1, name="Won lead", stage="won"),
                crm.Lead(id=105, tenant_id=1, name="Lost lead", stage="lost"),
                crm.Lead(id=110, tenant_id=1, name="Already owned lead", owner_id=1, stage="new"),
                crm.Lead(id=200, tenant_id=2, name="Zenith lead"),
            ])

    async def claim(self, lead, user, *, tenant=1):
        return await self.request("POST", f"/leads/{lead}/claim", tenant, user=user)

    async def concurrent_claims(self, first, second):
        gate = Barrier(2, timeout=5)

        def wait_before_update(connection, cursor, statement, parameters, context, executemany):
            if statement.startswith("UPDATE leads "):
                gate.wait()

        event.listen(self.engine, "before_cursor_execute", wait_before_update)
        try:
            return await asyncio.gather(self.claim(*first), self.claim(*second))
        finally:
            event.remove(self.engine, "before_cursor_execute", wait_before_update)

    def assert_stored_lead(self, lead_id, *, owner, stage):
        with self.session() as db:
            lead = db.get(crm.Lead, lead_id)
            self.assertEqual((lead.owner_id, lead.stage), (owner, stage))

    async def test_claim_sets_owner_and_moves_new_lead_to_contacted(self):
        status, lead = await self.claim(100, 1)
        self.assertEqual(status, 200, lead)
        self.assertEqual((lead["owner_id"], lead["owner_name"], lead["stage"]), (1, "Acme rep", "contacted"))
        self.assert_stored_lead(100, owner=1, stage="contacted")

    async def test_claim_preserves_every_non_new_stage(self):
        for lead_id, stage in [(102, "contacted"), (103, "qualified"), (104, "won"), (105, "lost")]:
            with self.subTest(stage=stage):
                status, lead = await self.claim(lead_id, 2)
                self.assertEqual(status, 200, lead)
                self.assertEqual((lead["owner_id"], lead["stage"]), (2, stage))
                self.assert_stored_lead(lead_id, owner=2, stage=stage)

    async def test_owned_lead_rejects_both_a_retry_and_a_different_user(self):
        for user in (1, 2):
            with self.subTest(user=user):
                self.assertEqual(await self.claim(110, user), (409, {"detail": "lead already owned by user 1"}))
        self.assert_stored_lead(110, owner=1, stage="new")

    async def test_concurrent_claims_by_different_users_have_one_winner(self):
        results = await self.concurrent_claims((100, 1), (100, 2))
        self.assertEqual(sorted(status for status, _ in results), [200, 409])
        winner = next(lead for status, lead in results if status == 200)
        conflict = next(error for status, error in results if status == 409)
        winning_user = winner["owner_id"]
        self.assertEqual(winning_user, 1 if results[0][0] == 200 else 2)
        self.assertEqual(winner["stage"], "contacted")
        self.assertEqual(conflict, {"detail": f"lead already owned by user {winning_user}"})
        self.assert_stored_lead(100, owner=winning_user, stage="contacted")

    async def test_concurrent_retries_by_the_same_user_claim_once(self):
        results = await self.concurrent_claims((100, 1), (100, 1))
        self.assertEqual(sorted(status for status, _ in results), [200, 409])
        self.assertIn((409, {"detail": "lead already owned by user 1"}), results)
        self.assert_stored_lead(100, owner=1, stage="contacted")

    async def test_concurrent_claims_on_different_leads_both_succeed(self):
        first, second = await self.concurrent_claims((100, 1), (101, 2))
        self.assertEqual((first[0], second[0]), (200, 200))
        self.assert_stored_lead(100, owner=1, stage="contacted")
        self.assert_stored_lead(101, owner=2, stage="contacted")

    async def test_missing_and_foreign_leads_have_the_same_404(self):
        for lead_id in (999, 200):
            with self.subTest(lead_id=lead_id):
                self.assertEqual(await self.claim(lead_id, 1), (404, {"detail": "lead not found"}))
        self.assert_stored_lead(200, owner=None, stage="new")

    async def test_invalid_users_cannot_claim(self):
        for user in (3, 999, None):
            with self.subTest(user=user):
                status, body = await self.claim(100, user)
                self.assertEqual(status, 422 if user is None else 401, body)
        self.assert_stored_lead(100, owner=None, stage="new")


if __name__ == "__main__":
    unittest.main()
