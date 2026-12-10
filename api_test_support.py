import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from urllib.parse import urlencode

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app as crm


class ApiTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db_path = Path(directory.name) / "test.db"
        self.engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        self.session = sessionmaker(bind=self.engine)
        crm.Base.metadata.create_all(self.engine)

        def get_test_db():
            with self.session() as db:
                yield db

        crm.app.dependency_overrides[crm.get_db] = get_test_db
        self.addCleanup(crm.app.dependency_overrides.pop, crm.get_db)

    async def request(self, method, path, tenant, *, user=None, idempotency_key=None, query=None, payload=None):
        headers = []
        if tenant is not None:
            headers.append((b"x-tenant-id", str(tenant).encode()))
        if user is not None:
            headers.append((b"x-user-id", str(user).encode()))
        if idempotency_key is not None:
            headers.append((b"idempotency-key", idempotency_key.encode()))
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
            "query_string": urlencode(query or {}).encode(),
            "root_path": "",
            "headers": headers,
        }
        await crm.app(scope, receive, send)
        body = b"".join(message["body"] for message in messages if message["type"] == "http.response.body")
        return messages[0]["status"], json.loads(body)

    async def concurrent_requests(self, statement_prefix, *requests):
        gate = Barrier(len(requests), timeout=5)

        def wait_before_statement(connection, cursor, statement, parameters, context, executemany):
            if statement.startswith(statement_prefix):
                gate.wait()

        event.listen(self.engine, "before_cursor_execute", wait_before_statement)
        try:
            return await asyncio.gather(*requests)
        finally:
            event.remove(self.engine, "before_cursor_execute", wait_before_statement)
