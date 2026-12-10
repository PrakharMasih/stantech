import unittest

import app as crm
from api_test_support import ApiTestCase


class LeadPaginationTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add_all([
                crm.Tenant(id=1, name="Acme Motors"),
                crm.Tenant(id=2, name="Zenith Pharma"),
                crm.Tenant(id=3, name="Empty Tenant"),
            ])
            db.add_all(crm.Lead(id=lead_id, tenant_id=1, name=f"Example Lead {lead_id}")
                       for lead_id in range(1, 104))
            db.add(crm.Lead(id=104, tenant_id=2, name="Example Lead 104"))

    async def lead_ids(self, *, tenant=1, **query):
        status, leads = await self.request("GET", "/leads", tenant, query=query)
        self.assertEqual(status, 200, leads)
        return [lead["id"] for lead in leads]

    async def assert_query_error(self, field, **query):
        status, body = await self.request("GET", "/leads", 1, query=query)
        self.assertEqual(status, 422, body)
        self.assertIn(["query", field], [error["loc"] for error in body["detail"]])

    async def test_adjacent_pages_of_ten_have_no_overlap(self):
        for query in ({}, {"q": "example"}):
            with self.subTest(query=query):
                first = await self.lead_ids(page=1, page_size=10, **query)
                second = await self.lead_ids(page=2, page_size=10, **query)
                self.assertEqual(first, list(range(103, 93, -1)))
                self.assertEqual(second, list(range(93, 83, -1)))

    async def test_default_page_is_the_newest_twenty_leads(self):
        self.assertEqual(await self.lead_ids(), list(range(103, 83, -1)))

    async def test_minimum_page_size_returns_one_lead_per_page(self):
        self.assertEqual(await self.lead_ids(page=1, page_size=1), [103])
        self.assertEqual(await self.lead_ids(page=2, page_size=1), [102])

    async def test_maximum_page_size_final_partial_page_and_end_of_list(self):
        for query in ({}, {"q": "example"}):
            with self.subTest(query=query):
                self.assertEqual(await self.lead_ids(page=1, page_size=100, **query), list(range(103, 3, -1)))
                self.assertEqual(await self.lead_ids(page=2, page_size=100, **query), [3, 2, 1])
                self.assertEqual(await self.lead_ids(page=3, page_size=100, **query), [])

    async def test_tenant_with_no_leads_returns_an_empty_page(self):
        self.assertEqual(await self.lead_ids(tenant=3, page=1, page_size=10), [])

    async def test_invalid_page_sizes_return_validation_errors(self):
        for page_size in (0, -1, 101, "", "all", "5.5", "10.0", "1_0", 2**63):
            for query in ({}, {"q": "example"}):
                with self.subTest(page_size=page_size, query=query):
                    await self.assert_query_error("page_size", page_size=page_size, **query)

    async def test_invalid_page_numbers_return_validation_errors(self):
        for page in (0, -1, "", "last", "1.5", "2.0"):
            with self.subTest(page=page):
                await self.assert_query_error("page", page=page)

    async def test_very_large_offsets_return_empty_pages(self):
        for page, page_size in ((2**63, 1), (2**63 + 1, 1), (2**62 + 1, 2)):
            for query in ({}, {"q": "example"}):
                with self.subTest(page=page, page_size=page_size, query=query):
                    self.assertEqual(await self.lead_ids(page=page, page_size=page_size, **query), [])

    def test_openapi_describes_integer_page_bounds(self):
        parameters = crm.app.openapi()["paths"]["/leads"]["get"]["parameters"]
        schemas = {parameter["name"]: parameter["schema"] for parameter in parameters}
        page = schemas["page"]
        page_size = schemas["page_size"]
        self.assertEqual((page["type"], page["minimum"], page["default"]), ("integer", 1, 1))
        self.assertEqual(
            (page_size["type"], page_size["minimum"], page_size["maximum"], page_size["default"]),
            ("integer", 1, 100, 20),
        )


if __name__ == "__main__":
    unittest.main()
