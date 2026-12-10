import unittest

import app as crm
from api_test_support import ApiTestCase


class MessageIdempotencyTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add_all([
                crm.Tenant(id=1, name="Acme Motors"),
                crm.Tenant(id=2, name="Zenith Pharma"),
                crm.User(id=1, tenant_id=1, name="Acme agent", is_agent=True),
                crm.User(id=2, tenant_id=1, name="Acme rep"),
                crm.User(id=3, tenant_id=2, name="Zenith rep"),
                crm.Lead(id=100, tenant_id=1, name="Acme lead"),
                crm.Lead(id=101, tenant_id=1, name="Another Acme lead"),
                crm.Lead(id=200, tenant_id=2, name="Zenith lead"),
            ])

    async def send(self, key="demo-100", *, tenant=1, user=1, **message_fields):
        payload = {"lead_id": 100, "body": "Confirming your demo", **message_fields}
        return await self.request("POST", "/messages", tenant, user=user, idempotency_key=key, payload=payload)

    def assert_queue(self, *expected):
        with self.session() as db:
            rows = db.query(crm.OutboundMessage).order_by(crm.OutboundMessage.id).all()
            self.assertEqual([(row.id, row.tenant_id, row.idempotency_key) for row in rows], list(expected))

    async def test_retry_returns_the_original_message_and_leaves_one_queue_row(self):
        status, first = await self.send()
        self.assertEqual(status, 200, first)
        self.assertEqual((first["channel"], first["status"]), ("whatsapp", "queued"))
        self.assertEqual(await self.send(user=2, channel="whatsapp"), (200, first))
        self.assert_queue((first["id"], 1, "demo-100"))

    async def test_concurrent_matching_requests_share_one_message(self):
        first, second = await self.concurrent_requests("INSERT INTO outbound_messages ", self.send(), self.send())
        self.assertEqual(first[0], 200, first)
        self.assertEqual(first, second)
        self.assert_queue((first[1]["id"], 1, "demo-100"))

    async def test_key_reused_with_a_different_payload_returns_conflict(self):
        status, first = await self.send()
        self.assertEqual(status, 200, first)
        for changes in [{"body": "Different text"}, {"channel": "sms"}, {"lead_id": 101}]:
            with self.subTest(changes=changes):
                self.assertEqual(await self.send(**changes), (
                    409, {"detail": "idempotency key already used for a different message"},
                ))
        self.assertEqual(await self.send(), (200, first))
        self.assert_queue((first["id"], 1, "demo-100"))

    async def test_concurrent_different_payloads_with_same_key_have_one_winner(self):
        bodies = ["First draft", "Second draft"]
        results = await self.concurrent_requests(
            "INSERT INTO outbound_messages ", self.send(body=bodies[0]), self.send(body=bodies[1]),
        )
        self.assertEqual(sorted(status for status, _ in results), [200, 409])
        winner_index = 0 if results[0][0] == 200 else 1
        msg_id = results[winner_index][1]["id"]
        self.assert_queue((msg_id, 1, "demo-100"))
        with self.session() as db:
            self.assertEqual(db.get(crm.OutboundMessage, msg_id).body, bodies[winner_index])

    async def test_same_key_is_independent_between_tenants(self):
        first_status, first = await self.send()
        second_status, second = await self.send(tenant=2, user=3, lead_id=200)
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(await self.send(tenant=2, user=3, lead_id=200), (200, second))
        self.assert_queue((first["id"], 1, "demo-100"), (second["id"], 2, "demo-100"))

    async def test_distinct_keys_and_requests_without_keys_enqueue_separately(self):
        expected = []
        for key in ("one", "two", None, None):
            status, message = await self.send(key)
            self.assertEqual(status, 200, message)
            expected.append((message["id"], 1, key))
        self.assertEqual(len({msg_id for msg_id, _, _ in expected}), 4)
        self.assert_queue(*expected)

    async def test_blank_key_is_invalid(self):
        for key in ("", "   "):
            with self.subTest(key=key):
                status, error = await self.send(key)
                self.assertEqual(status, 422, error)
                self.assertEqual(error["detail"][0]["loc"], ["header", "idempotency-key"])
        self.assert_queue()

    async def test_retry_after_delivery_preserves_the_current_message_status(self):
        status, first = await self.send()
        self.assertEqual(status, 200, first)
        with self.session.begin() as db:
            db.get(crm.OutboundMessage, first["id"]).status = "sent"
        self.assertEqual(await self.send(), (200, {**first, "status": "sent"}))
        self.assert_queue((first["id"], 1, "demo-100"))

    async def test_legacy_duplicate_keys_replay_the_first_message_without_creating_another(self):
        with self.session.begin() as db:
            for msg_id in (10, 11):
                db.add(crm.OutboundMessage(id=msg_id, tenant_id=1, lead_id=100,
                                          body="Confirming your demo", idempotency_key="demo-100"))
        status, message = await self.send()
        self.assertEqual(status, 200, message)
        self.assertEqual(message["id"], 10)
        self.assert_queue((10, 1, "demo-100"), (11, 1, "demo-100"))

    async def test_existing_key_does_not_bypass_user_or_lead_access(self):
        status, first = await self.send()
        self.assertEqual(status, 200, first)
        self.assertEqual((await self.send(user=3))[0], 401)
        self.assertEqual((await self.send(tenant=2, user=3))[0], 404)
        self.assertEqual((await self.send(lead_id=999))[0], 404)
        self.assert_queue((first["id"], 1, "demo-100"))


if __name__ == "__main__":
    unittest.main()
