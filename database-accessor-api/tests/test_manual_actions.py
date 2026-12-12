"""Use an isolated PostgreSQL schema on the opt-in local test server."""

import asyncio
import os
import unittest
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

PORT = os.getenv("MANUAL_ACTIONS_TEST_PORT")


@unittest.skipUnless(PORT, "Set MANUAL_ACTIONS_TEST_PORT for disposable localhost PostgreSQL")
class ManualActionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_one_caller_can_dispatch_until_broker_resolution(self):
        os.environ.setdefault("TIMESCALEDB_PORT", "5432")
        from main import app, get_db

        url = f"postgresql://postgres@127.0.0.1:{PORT}/postgres"
        db = await asyncpg.connect(url)
        self.addAsyncCleanup(db.close)
        schema = "actions_" + uuid4().hex
        await db.execute(f"CREATE SCHEMA {schema}")
        self.addAsyncCleanup(db.execute, f"DROP SCHEMA {schema} CASCADE")
        await db.execute(f"SET search_path TO {schema}")
        engine = create_async_engine(
            url.replace("postgresql:", "postgresql+asyncpg:"),
            connect_args={"server_settings": {"search_path": schema}},
        )
        self.addAsyncCleanup(engine.dispose)

        async def session():
            async with async_sessionmaker(engine)() as connection:
                yield connection

        app.dependency_overrides[get_db] = session
        self.addCleanup(app.dependency_overrides.pop, get_db)
        path = "/manual-actions"
        migration = (
            Path(__file__).resolve().parents[2]
            / "timescaledb-init/migrations/V027__manual_actions.sql"
        )
        await db.execute(migration.read_text())
        data = dict(
            environment="demo",
            accountId="42",
            instrumentId="7",
            targetId="9007199254740993",
            action="close",
            side="BUY",
            remaining="2.50",
            quantity="1.25",
            commandId=str(uuid4()),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://db"
        ) as client:
            results = await asyncio.gather(*(client.post(path, json=data) for _ in range(2)))
            self.assertEqual(sorted(r.status_code for r in results), [200, 201])
            self.assertEqual(results[0].json(), dict(data, status="pending"))
            target = path + "/" + data["commandId"]
            await client.patch(target, json={"status": "unknown", "orderId": "5"})
            other = dict(data, commandId=str(uuid4()))
            self.assertEqual((await client.post(path, json=other)).status_code, 409)
            self.assertEqual(
                (await client.post(path, json=dict(data, side="SELL"))).status_code, 409
            )
            await client.patch(target, json={"status": "confirmed"})
            late = await client.patch(target, json={"status": "unknown"})
            self.assertEqual(late.json(), dict(data, status="confirmed", orderId="5"))
            self.assertEqual((await client.post(path, json=other)).status_code, 201)
            rows = await client.get(path, params={"environment": "demo", "accountId": "42"})
            self.assertEqual(rows.json(), [dict(other, status="pending")])
