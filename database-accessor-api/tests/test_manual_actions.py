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
class TradingDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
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
        self.app = app
        self.db = db
        migrations = Path(__file__).resolve().parents[2] / "timescaledb-init/migrations"
        for version in (25, 26, 27, 29, 30, 31, 32, 33, 34, 35):
            await db.execute(next(migrations.glob(f"V{version:03}__*.sql")).read_text())

        self.upgrade = "\n".join(
            next(migrations.glob(f"V{version:03}__*.sql")).read_text() for version in (36, 37, 38)
        )


class ManualActionsTests(TradingDatabase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.execute(self.upgrade)

    async def test_only_one_caller_can_dispatch_until_broker_resolution(self):
        path = "/manual-actions"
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
            transport=httpx.ASGITransport(app=self.app), base_url="http://db"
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

    async def test_bot_and_manual_close_share_one_position_until_settlement(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://db"
        ) as client:
            path = "/bots/demo/42"
            draft = dict(name="BTC", instrument_id="7", configuration={})
            (await client.post(path, json=draft)).raise_for_status()
            start = dict(request_id=str(uuid4()))
            run = (await client.post(path + "/1/start", json=start)).raise_for_status().json()
            url = path + "/1/commands"
            command = dict(
                execution_id=run["execution_id"],
                command_id=str(uuid4()),
                boundary_ms=run["started_ms"] + 1,
                close_id="35",
                side="SELL",
                quantity="0.05",
            )
            manual = dict(
                environment="demo",
                accountId="42",
                instrumentId="7",
                targetId="35",
                action="close",
                side="BUY",
                remaining="0.05",
                quantity="0.03",
            )

            async def close(**changes):
                return await client.post(
                    "/manual-actions", json=dict(manual, commandId=str(uuid4()), **changes)
                )

            (await client.post(url, json=command)).raise_for_status()
            self.assertEqual((await close()).status_code, 409)
            result = url + "/" + command["command_id"]
            (await client.patch(result, json=dict(status="unknown"))).raise_for_status()
            self.assertEqual((await close()).status_code, 409)
            self.assertEqual((await close(accountId="43")).status_code, 201)
            self.assertEqual((await close(environment="live")).status_code, 201)
            self.assertEqual((await close(targetId="36")).status_code, 201)
            self.assertEqual((await close(action="cancel", quantity=None)).status_code, 201)
            other = dict(command, command_id=str(uuid4()), close_id="36")
            self.assertEqual((await client.post(url, json=other)).status_code, 409)
            race = dict(command, command_id=str(uuid4()), close_id="37")
            responses = await asyncio.gather(client.post(url, json=race), close(targetId="37"))
            self.assertEqual(sum(r.is_success for r in responses), 1)
            self.assertIn(409, [r.status_code for r in responses])
            (
                await client.post(path + "/1/stop", json=dict(execution_id=run["execution_id"]))
            ).raise_for_status()
            self.assertEqual((await close()).status_code, 409)
            (await client.post("/bot-recovery")).raise_for_status()
            self.assertEqual((await close()).status_code, 409)
            (await client.patch(result, json=dict(status="rejected"))).raise_for_status()
            self.assertEqual((await close()).status_code, 201)

    async def test_manual_and_stop_cancellation_share_one_order_until_settlement(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://db"
        ) as client:
            path = "/bots/demo/42"
            draft = dict(name="BTC", instrument_id="7", configuration={})
            (await client.post(path, json=draft)).raise_for_status()
            start = dict(request_id=str(uuid4()))
            run = (await client.post(path + "/1/start", json=start)).raise_for_status().json()
            url = path + "/1/resting"
            intent: dict = dict(
                execution_id=run["execution_id"],
                command_id=str(uuid4()),
                boundary_ms=run["started_ms"] + 1,
                signal_ms=run["started_ms"] + 1,
                entry="buy",
                side="BUY",
                quantity="0.05",
                resting=dict(action="submit", kind="LIMIT", price="101.75"),
            )
            (await client.post(url, json=intent)).raise_for_status()
            (
                await client.patch(
                    url + "/" + intent["command_id"], json=dict(status="accepted", order_id="10")
                )
            ).raise_for_status()
            (
                await client.post(path + "/1/stop", json=dict(execution_id=run["execution_id"]))
            ).raise_for_status()
            cancel = dict(
                intent,
                command_id=str(uuid4()),
                resting=dict(action="cancel", target="10", remaining="0.05"),
            )
            manual = dict(
                environment="demo",
                accountId="42",
                instrumentId="7",
                targetId="10",
                action="cancel",
                commandId=str(uuid4()),
                side="BUY",
                remaining="0.05",
                quantity=None,
            )
            results = await asyncio.gather(
                client.post(url, json=cancel), client.post("/manual-actions", json=manual)
            )
            self.assertEqual(sum(r.is_success for r in results), 1)
            self.assertIn(409, [r.status_code for r in results])
            other = dict(manual, accountId="43", commandId=str(uuid4()))
            self.assertEqual((await client.post("/manual-actions", json=other)).status_code, 201)

    async def test_retained_cancellation_requires_trigger_from_same_execution_and_group(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://db"
        ) as client:
            path = "/bots/demo/42"
            draft = dict(name="BTC", instrument_id="7", configuration={})
            (await client.post(path, json=draft)).raise_for_status()
            start = dict(request_id=str(uuid4()))
            run = (await client.post(path + "/1/start", json=start)).raise_for_status().json()
            url = path + "/1/resting"
            intent: dict = dict(
                execution_id=run["execution_id"],
                command_id=str(uuid4()),
                boundary_ms=run["started_ms"] + 1,
                signal_ms=run["started_ms"] + 1,
                entry="buy",
                side="BUY",
                quantity="0.05",
                oco_group="range",
                resting=dict(action="submit", kind="STOP", price="90250.01"),
            )
            sibling = dict(
                intent,
                command_id=str(uuid4()),
                entry="sell",
                side="SELL",
                resting=dict(action="submit", kind="STOP", price="89749.99"),
            )
            other = dict(sibling, command_id=str(uuid4()), entry="other", oco_group="other")
            for command in (intent, sibling, other):
                (await client.post(url, json=command)).raise_for_status()
            (
                await client.patch(
                    url + "/" + intent["command_id"], json=dict(status="accepted", order_id="10")
                )
            ).raise_for_status()
            (
                await client.post(
                    path + "/1/stop",
                    json=dict(execution_id=run["execution_id"], retain_entries=True),
                )
            ).raise_for_status()
            cancel = dict(
                intent,
                command_id=str(uuid4()),
                resting=dict(action="cancel", target="10", remaining="0.05"),
            )
            for command in (other, sibling):
                self.assertEqual((await client.post(url, json=cancel)).status_code, 409)
                (
                    await client.patch(
                        url + "/" + str(command["command_id"]), json=dict(status="rejected")
                    )
                ).raise_for_status()
            (await client.post(url, json=cancel)).raise_for_status()

    async def test_retained_cancellation_follows_the_original_consumed_signal(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://db"
        ) as client:
            path = "/bots/demo/42"
            draft = dict(name="BTC", instrument_id="7", configuration={})
            (await client.post(path, json=draft)).raise_for_status()
            start = dict(request_id=str(uuid4()))
            run = (await client.post(path + "/1/start", json=start)).raise_for_status().json()
            url = path + "/1/resting"
            signal = run["started_ms"] + 1
            original = str(uuid4())
            for order, timestamp in (("10", signal), ("11", signal), ("12", signal + 1)):
                identity = original if order == "10" else str(uuid4())
                intent = dict(
                    execution_id=run["execution_id"],
                    command_id=identity,
                    boundary_ms=timestamp,
                    signal_ms=timestamp,
                    entry=order,
                    side="BUY",
                    quantity="0.05",
                    resting=dict(action="submit", kind="LIMIT", price="90000"),
                )
                (await client.post(url, json=intent)).raise_for_status()
                result = dict(status="accepted", order_id=order)
                (await client.patch(url + "/" + identity, json=result)).raise_for_status()
            (
                await client.post(
                    path + "/1/stop",
                    json=dict(execution_id=run["execution_id"], retain_entries=True),
                )
            ).raise_for_status()
            result = dict(status="cancelled", order_id="10", consumed=True)
            (await client.patch(url + "/" + original, json=result)).raise_for_status()
            for target, expected in (("12", 409), ("11", 200)):
                cancel = dict(
                    execution_id=run["execution_id"],
                    command_id=str(uuid4()),
                    boundary_ms=signal + 2,
                    signal_ms=signal,
                    entry=target,
                    side="BUY",
                    quantity="0.05",
                    resting=dict(action="cancel", target=target, remaining="0.05"),
                )
                self.assertEqual((await client.post(url, json=cancel)).status_code, expected)

    async def test_recover_only_verified_manual_cancellations_for_the_original_account(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://db"
        ) as client:
            scope = dict(environment="demo", accountId="42")
            intent = dict(
                **scope,
                instrumentId="7",
                targetId="10",
                action="cancel",
                side="BUY",
                remaining="0.05",
                quantity=None,
            )

            async def submit(**changes):
                command = str(uuid4())
                data = dict(intent, commandId=command, **changes)
                (await client.post("/manual-actions", json=data)).raise_for_status()
                return "/manual-actions/" + command

            async def recovered():
                result = await client.get("/manual-actions/cancellations", params=scope)
                return sorted(result.raise_for_status().json())

            for changes in (
                dict(accountId="43"),
                dict(environment="live"),
                dict(action="close", quantity="0.05"),
            ):
                target = await submit(**changes)
                (await client.patch(target, json=dict(status="confirmed"))).raise_for_status()
            target = await submit()
            self.assertEqual(await recovered(), [])
            (await client.patch(target, json=dict(status="rejected"))).raise_for_status()
            self.assertEqual(await recovered(), [])

            target = await submit()
            (
                await client.patch(target, json=dict(status="pending", orderId="10"))
            ).raise_for_status()
            for status in ("pending", "unknown", "confirmed"):
                (await client.patch(target, json=dict(status=status))).raise_for_status()
                self.assertEqual(await recovered(), ["10"])
            other = await submit(targetId="11")
            (await client.patch(other, json=dict(status="confirmed"))).raise_for_status()
            self.assertEqual(await recovered(), ["10", "11"])
            self.assertEqual((await client.get("/manual-actions", params=scope)).json(), [])
