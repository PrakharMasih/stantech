import unittest

import app as crm
from api_test_support import ApiTestCase


class LeadSearchTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add_all([
                crm.Tenant(id=1, name="Acme Motors"),
                crm.Tenant(id=2, name="Zenith Pharma"),
                crm.User(id=1, tenant_id=1, name="Ravi"),
                crm.Lead(id=1, tenant_id=1, name="Siobhan O'Brien", company="Harbor Textiles"),
                crm.Lead(id=2, tenant_id=1, name="Marcus D'Souza"),
                crm.Lead(id=3, tenant_id=1, name="Nora O’Neill", company="Harbor Home"),
                crm.Lead(id=4, tenant_id=1, name="Alex Price", company="O'Brien & Sons", owner_id=1),
                crm.Lead(id=5, tenant_id=1, name="Casey Harbor", company="Harbor Textiles"),
                crm.Lead(id=6, tenant_id=1, name="Sam OBrien"),
                crm.Lead(id=7, tenant_id=2, name="Tanya O'Brien", company="Harbor Textiles"),
            ])

    async def list_leads(self, *, tenant=1, **query):
        status, leads = await self.request("GET", "/leads", tenant, query=query)
        self.assertEqual(status, 200, leads)
        return leads

    async def test_search_names_with_straight_and_curly_apostrophes(self):
        for term, expected_name in [
            ("sioBHAN o'bRIen", "Siobhan O'Brien"),
            ("d'SOUZA", "Marcus D'Souza"),
            ("o’neill", "Nora O’Neill"),
        ]:
            with self.subTest(term=term):
                leads = await self.list_leads(q=term)
                self.assertEqual([lead["name"] for lead in leads], [expected_name])

    async def test_search_company_with_apostrophe_spaces_and_ampersand(self):
        leads = await self.list_leads(q="o'BRIEN & sOnS")
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["company"], "O'Brien & Sons")
        self.assertEqual(leads[0]["owner_name"], "Ravi")

    async def test_search_matches_name_or_company_within_the_requested_tenant(self):
        acme = await self.list_leads(tenant=1, q="O'Brien")
        zenith = await self.list_leads(tenant=2, q="O'Brien")
        self.assertEqual([lead["id"] for lead in acme], [4, 1])
        self.assertEqual([lead["id"] for lead in zenith], [7])

    async def test_search_returns_empty_list_when_nothing_matches(self):
        self.assertEqual(await self.list_leads(q="L'Esperance"), [])

    async def test_search_supports_existing_like_wildcards(self):
        for term in ("harbor%textiles", "harbor_textiles"):
            with self.subTest(term=term):
                leads = await self.list_leads(q=term)
                self.assertEqual([lead["id"] for lead in leads], [5, 1])

    async def test_search_pages_are_ordered_distinct_and_limited(self):
        for page, expected_ids in [(1, [5, 3]), (2, [1]), (3, [])]:
            with self.subTest(page=page):
                leads = await self.list_leads(q="harbor", page=page, page_size=2)
                self.assertEqual([lead["id"] for lead in leads], expected_ids)

    async def test_empty_search_uses_the_default_lead_list(self):
        unfiltered = await self.list_leads()
        self.assertEqual([lead["id"] for lead in unfiltered], [6, 5, 4, 3, 2, 1])
        self.assertEqual(await self.list_leads(q=""), unfiltered)


if __name__ == "__main__":
    unittest.main()
