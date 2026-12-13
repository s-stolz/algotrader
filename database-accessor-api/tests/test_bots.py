import asyncio
import unittest
from uuid import uuid4

import httpx
from test_backtests_api import InMemoryAsyncSession, main


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_name_can_change_and_copies_have_new_ids(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/9007199254740993"
        draft = {
            "name": "First",
            "instrument_id": "42",
            "configuration": {"strategy_id": "sma_crossover", "parameters": {"fast_window": 8}},
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            first = (await client.post(path, json=draft)).raise_for_status().json()
            copy = (await client.post(path, json=draft)).raise_for_status().json()
            self.assertNotEqual(first["id"], copy["id"])
            url = f"{path}/{first['id']}"
            self.assertEqual((await client.patch(url, json=draft)).status_code, 422)
            renamed = {**first, "name": "Renamed"}
            response = await client.patch(url, json={"name": "Renamed"})
            self.assertEqual(response.json(), renamed)
            self.assertEqual((await client.get(path)).json(), [renamed, copy])
            self.assertEqual((await client.get(path.replace("demo", "live"))).json(), [])
            denied = await client.patch(f"/bots/demo/1/{first['id']}", json={"name": "Other"})
            self.assertEqual(denied.status_code, 404)

    async def test_confirmation_is_idempotent_and_stop_targets_one_execution(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/42"
        draft = {"name": "First", "instrument_id": "42", "configuration": {}}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            for _ in range(2):
                (await client.post(path, json=draft)).raise_for_status()
            first = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
            other = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68b"}
            start = path + "/1/start"
            result = (await client.post(start, json=first)).raise_for_status().json()
            self.assertEqual((await client.post(start, json=first)).json(), result)
            self.assertEqual((await client.post(path + "/2/start", json=other)).status_code, 409)
            stop = path + "/1/stop"
            ended = (await client.post(stop, json=first)).raise_for_status().json()
            self.assertGreaterEqual(ended["ended_ms"], result["started_ms"])
            self.assertEqual((await client.post(start, json=first)).json(), ended)
            restarted = (await client.post(start, json=other)).raise_for_status().json()
            self.assertIsNone(restarted["ended_ms"])
            self.assertEqual((await client.post(stop, json=first)).json(), ended)
            history = (await client.get(path)).json()[0]["history"]
            self.assertEqual(history, [restarted, ended])

    async def test_command_consumes_signal_and_confirmed_deals_survive_stop(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/42"
        draft = {"name": "First", "instrument_id": "7", "configuration": {}}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            (await client.post(path, json=draft)).raise_for_status()
            start = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
            run = (await client.post(path + "/1/start", json=start)).json()
            url = path + "/1/commands"
            command = dict(
                **start,
                command_id="a01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=run["started_ms"] + 1,
                side="BUY",
                equity="123.4567890123456789",
                valuation_ms=run["started_ms"],
                currency="EUR",
                stop_distance="1.47",
                target_distance="2.94",
                quantity="0.05",
            )
            (await client.post(url, json=command)).raise_for_status()
            duplicate = dict(command, command_id="b01e6589-8411-41c5-b487-011b5e3fc68a")
            self.assertEqual((await client.post(url, json=duplicate)).status_code, 409)
            (await client.post(path + "/1/stop", json=start)).raise_for_status()
            fill = dict(
                deal_id="9007199254740999",
                order_id="12",
                position_id="34",
                quantity="0.05",
                price="67890.12345678",
                time=run["started_ms"] + 2,
            )
            for _ in range(2):
                response = await client.patch(
                    url + "/" + command["command_id"], json=dict(fill=fill)
                )
                response.raise_for_status()
            for change in (
                dict(position_id="99"),
                dict(quantity="0.04"),
                dict(price="67890.12345679"),
                dict(time=run["started_ms"] + 3),
                dict(order_id="13"),
            ):
                with self.subTest(change=change):
                    response = await client.patch(
                        url + "/" + command["command_id"], json=dict(fill=dict(fill, **change))
                    )
                    self.assertEqual(response.status_code, 409)
            history = (await client.get(path)).json()[0]["history"]
            trade = history[0]["trades"][0]
            self.assertEqual((trade["stop_distance"], trade["target_distance"]), ("1.47", "2.94"))
            self.assertEqual(trade["fills"], [fill])
            self.assertEqual(history[0]["trades"][0]["status"], "filled")
            trade = history[0]["trades"][0]
            for field in ("currency", "valuation_ms", "equity", "quantity", "boundary_ms"):
                self.assertEqual(trade[field], command[field])

    async def test_resize_preserves_the_close_slot_until_dispatch(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        sqlite = session.connection.connection.driver_connection
        assert sqlite is not None
        sqlite.create_function("hashtextextended", 2, lambda key, seed: 1)
        sqlite.create_function("pg_advisory_xact_lock", 1, lambda key: None)
        session.connection.exec_driver_sql(
            "CREATE TABLE manual_actions (environment, account_id, action, target_id, status)"
        )
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/42"
        draft = {"name": "First", "instrument_id": "7", "configuration": {}}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            (await client.post(path, json=draft)).raise_for_status()
            start = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
            run = (await client.post(path + "/1/start", json=start)).json()
            url = path + "/1/commands"
            command = dict(
                **start,
                command_id="a01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=run["started_ms"] + 1,
                side="SELL",
                close_id="35",
                quantity="0.05",
            )
            (await client.post(url, json=command)).raise_for_status()
            (await client.post(url, json=command)).raise_for_status()
            for changes in (
                dict(command_id="a01e6589-8411-41c5-b487-011b5e3fc68b"),
                dict(side="BUY"),
                dict(quantity="0.03"),
                dict(stop_distance="2"),
            ):
                self.assertEqual(
                    (await client.post(url, json=dict(command, **changes))).status_code, 409
                )
            resize = dict(command, quantity="0.03", reserved_quantity="0.05")
            for changes in (
                dict(side="BUY"),
                dict(close_id="36"),
                dict(boundary_ms=run["started_ms"] + 2),
                dict(reserved_quantity="0.04"),
                dict(quantity="0.06"),
                dict(command_id="a01e6589-8411-41c5-b487-011b5e3fc68b"),
            ):
                response = await client.post(url, json=dict(resize, **changes))
                self.assertEqual(response.status_code, 409)
            for _ in range(2):
                (await client.post(url, json=resize)).raise_for_status()
            self.assertEqual((await client.post(url, json=command)).status_code, 409)
            outcome = url + "/" + command["command_id"]
            (await client.patch(outcome, json=dict(order_id="11"))).raise_for_status()
            replay = dict(command, quantity="0.03")
            self.assertEqual((await client.post(url, json=replay)).status_code, 409)
            smaller = dict(resize, quantity="0.02", reserved_quantity="0.03")
            self.assertEqual((await client.post(url, json=smaller)).status_code, 409)
            trades = (await client.get(path)).json()[0]["history"][0]["trades"]
            self.assertEqual(len(trades), 1)
            self.assertEqual(trades[0]["quantity"], "0.03")
            self.assertEqual(trades[0]["command_id"], command["command_id"])

    async def test_restart_stops_once_and_holds_the_pair_until_the_late_fill(self):
        await self.recover_fill("0.05")

    async def test_terminal_partial_requires_matching_durable_volume_before_restart(self):
        await self.recover_fill("0.03")

    async def test_linked_rejection_is_recoverable_without_preventing_a_new_start(self):
        await self.recover_fill("0")

    async def recover_fill(self, quantity):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/42"
        draft = {"name": "First", "instrument_id": "7", "configuration": {}}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            for _ in range(2):
                (await client.post(path, json=draft)).raise_for_status()
            start = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
            run = (await client.post(path + "/1/start", json=start)).json()
            url = path + "/1/commands"
            command = dict(
                **start,
                command_id="a01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=run["started_ms"] + 1,
                side="BUY",
                quantity="0.05",
            )
            (await client.post(url, json=command)).raise_for_status()
            for _ in range(2):
                pending = (await client.post("/bot-recovery")).raise_for_status().json()
                self.assertEqual(pending, [dict(environment="demo", account_id="42")])
            ended = (await client.post(path + "/1/start", json=start)).json()
            self.assertEqual(ended["end_reason"], "Service restart")
            other = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68b"}
            self.assertEqual((await client.post(path + "/2/start", json=other)).status_code, 409)
            if quantity == "0":
                rejected = dict(status="rejected", order_id="12")
                outcome = await client.patch(url + "/" + command["command_id"], json=rejected)
                outcome.raise_for_status()
                self.assertEqual((await client.post("/bot-recovery")).json(), pending)
                (await client.post(path + "/2/start", json=other)).raise_for_status()
                return
            fill = dict(
                deal_id="55",
                order_id="12",
                position_id="34",
                quantity=quantity,
                price="101.20",
                time=run["started_ms"] + 2,
            )
            (
                await client.patch(url + "/" + command["command_id"], json=dict(fill=fill))
            ).raise_for_status()
            if quantity == "0.03":
                path_to_command = url + "/" + command["command_id"]
                terminal = dict(order_id="12", executed_quantity="0.03")
                for disputed in ("0", "0.02", "0.04"):
                    update = dict(terminal, executed_quantity=disputed)
                    response = await client.patch(path_to_command, json=update)
                    self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    (await client.post(path + "/2/start", json=other)).status_code, 409
                )
                for update in (terminal, terminal, dict(fill=fill)):
                    response = await client.patch(path_to_command, json=update)
                    self.assertEqual(response.json(), {"status": "partially filled"})
                trade = (await client.get(path)).json()[0]["history"][0]["trades"][0]
                self.assertEqual(trade["quantity"], "0.05")
                self.assertEqual(trade["fills"], [fill])
                self.assertEqual((await client.post("/bot-recovery")).json(), pending)
                extra = dict(fill, deal_id="56", quantity="0.02")
                for disputed_fill in (dict(extra, position_id="99"), dict(extra, quantity="0.03")):
                    response = await client.patch(path_to_command, json=dict(fill=disputed_fill))
                    self.assertEqual(response.status_code, 409)
                for _ in range(2):
                    response = await client.patch(path_to_command, json=dict(fill=extra))
                    self.assertEqual(response.json(), {"status": "filled"})
                trade = (await client.get(path)).json()[0]["history"][0]["trades"][0]
                self.assertCountEqual(trade["fills"], [fill, extra])
            self.assertEqual((await client.post("/bot-recovery")).json(), [])
            (await client.post(path + "/2/start", json=other)).raise_for_status()

    async def test_resting_intent_and_partial_outcome_are_scoped_to_the_original_run(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/42"
        draft = {"name": "First", "instrument_id": "7", "configuration": {}}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            (await client.post(path, json=draft)).raise_for_status()
            start = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
            run = (await client.post(path + "/1/start", json=start)).json()
            url = path + "/1/resting"
            command: dict = dict(
                **start,
                command_id="a01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=run["started_ms"] + 1,
                signal_ms=run["started_ms"] + 1,
                entry="buy",
                side="BUY",
                quantity="0.05",
                oco_group="range:150",
                equity="42.000000000000000001",
                currency="USD",
                valuation_ms=run["started_ms"],
                resting=dict(
                    action="submit",
                    kind="LIMIT",
                    price="101.750000000000000001",
                    stop="90.12345678901234567",
                    profit="130.20",
                    expiry=run["started_ms"] + 60001,
                ),
            )
            (await client.post(url, json=command)).raise_for_status()
            self.assertEqual((await client.post(url, json=command)).status_code, 409)
            result: dict = dict(
                status="partial",
                order_id="9007199254740993",
                executed_quantity="0.02",
                remaining="0.03",
                fills=[
                    dict(
                        deal_id="9007199254740994",
                        order_id="9007199254740993",
                        position_id="9007199254740995",
                        price="101.749999999999999999",
                        quantity="0.02",
                        time=run["started_ms"] + 2,
                    )
                ],
            )
            patch = url + "/" + str(command["command_id"])
            self.assertEqual(
                (await client.patch(patch.replace("42", "43"), json=result)).status_code, 404
            )
            (await client.patch(patch, json=result)).raise_for_status()
            trade = (await client.get(path)).json()[0]["history"][0]["trades"][0]
            self.assertEqual(trade, {**command, **result})
            (await client.patch(patch, json=result)).raise_for_status()
            fill = result["fills"][0]
            for changes in (
                dict(fills=[]),
                dict(executed_quantity="0.06"),
                dict(fills=[dict(fill, price="101.75")]),
                dict(fills=[dict(fill, order_id="11")]),
                dict(fills=[dict(fill, time=fill["time"] + 1)]),
                dict(fills=[dict(fill, position_id="11")]),
                dict(fills=[dict(fill, quantity="0.03")]),
                dict(fills=[fill, dict(fill, deal_id="2", quantity="0.04")]),
            ):
                with self.subTest(changes=changes):
                    response = await client.patch(patch, json=dict(result, **changes))
                    self.assertEqual(response.status_code, 409)
            other: dict = dict(
                command, command_id="b01e6589-8411-41c5-b487-011b5e3fc68a", entry="ask"
            )
            (await client.post(url, json=other)).raise_for_status()
            conflict = await client.patch(url + "/" + other["command_id"], json=result)
            self.assertEqual(conflict.status_code, 409)
            market: dict = dict(
                start,
                command_id="d01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=command["boundary_ms"],
                side="BUY",
                quantity="0.05",
            )
            market_url = path + "/1/commands"
            (await client.post(market_url, json=market)).raise_for_status()
            conflict = await client.patch(
                market_url + "/" + market["command_id"], json=dict(fill=fill)
            )
            self.assertEqual(conflict.status_code, 409)
            (await client.post(path + "/1/stop", json=start)).raise_for_status()
            delayed = dict(fill, deal_id="2", quantity="0.03", time=fill["time"] + 4)
            final = dict(
                result, status="filled", remaining="0", fills=[delayed, fill], consumed=True
            )
            (await client.patch(patch, json=final)).raise_for_status()
            trades = (await client.get(path)).json()[0]["history"][0]["trades"]
            resting = [trade for trade in trades if "resting" in trade]
            self.assertEqual(resting[0], {**command, **final, "fills": [fill, delayed]})
            self.assertEqual(resting[1], {**other, "status": "pending", "fills": []})
            second = "/bots/demo/43"
            (await client.post(second, json=draft)).raise_for_status()
            next_run = dict(execution_id="e01e6589-8411-41c5-b487-011b5e3fc68a")
            run = (await client.post(second + "/2/start", json=next_run)).raise_for_status().json()
            reused: dict = dict(
                command,
                **next_run,
                command_id="f01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=run["started_ms"] + 1,
                signal_ms=run["started_ms"] + 1,
            )
            other_url = second + "/2/resting"
            (await client.post(other_url, json=reused)).raise_for_status()
            (
                await client.patch(other_url + "/" + reused["command_id"], json=result)
            ).raise_for_status()
            self.assertEqual(
                (await client.get(second)).json()[0]["history"][0]["trades"], [{**reused, **result}]
            )

    async def test_first_stop_choice_survives_retries_and_resting_recovery(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        path = "/bots/demo/42"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            draft = dict(name="Limit", instrument_id="7", configuration={})
            (await client.post(path, json=draft)).raise_for_status()
            start = {"execution_id": "c01e6589-8411-41c5-b487-011b5e3fc68a"}
            run = (await client.post(path + "/1/start", json=start)).json()
            intent = dict(
                **start,
                command_id="a01e6589-8411-41c5-b487-011b5e3fc68a",
                boundary_ms=run["started_ms"] + 1,
                signal_ms=run["started_ms"] + 1,
                entry="buy",
                oco_group="range",
                side="BUY",
                quantity="0.05",
                resting=dict(action="submit", kind="LIMIT", price="101.75"),
            )
            (await client.post(path + "/1/resting", json=intent)).raise_for_status()
            reserved = dict(
                intent,
                entry="other",
                oco_group=None,
                command_id="b01e6589-8411-41c5-b487-011b5e3fc68a",
                reserve_only=True,
            )
            response = await client.post(path + "/1/resting", json=reserved)
            self.assertEqual(response.raise_for_status().json()["status"], "reserved")
            sibling = dict(
                reserved,
                entry="sell",
                side="SELL",
                oco_group="range",
                command_id="d01e6589-8411-41c5-b487-011b5e3fc68a",
                resting=dict(action="submit", kind="LIMIT", price="105"),
            )
            (await client.post(path + "/1/resting", json=sibling)).raise_for_status()
            stop = path + "/1/stop"
            (await client.post(stop, json=dict(start, retain_entries=True))).raise_for_status()
            self.assertTrue((await client.post(stop, json=start)).json()["retain_entries"])
            for _ in range(2):
                accounts = (await client.post("/bot-recovery")).json()
                self.assertEqual(accounts, [dict(environment="demo", account_id="42")])
                history = (await client.get(path)).json()[0]["history"][0]
                self.assertTrue(history["retain_entries"])
                statuses = {t["entry"]: t["status"] for t in history["trades"]}
                self.assertEqual(statuses, dict(buy="pending", other="rejected", sell="cancelled"))
                self.assertEqual(
                    history["trades"][1]["reason"], "Service restarted before dispatch"
                )

    async def test_competing_pairs_have_one_winner_and_recover_under_original_accounts(self):
        session = InMemoryAsyncSession()
        self.addCleanup(session.close)
        main.app.dependency_overrides[main.get_db] = lambda: session
        self.addCleanup(main.app.dependency_overrides.pop, main.get_db)
        demo, live = "/bots/demo/42", "/bots/live/23"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://db"
        ) as client:
            paths = []
            for root, instrument in [(demo, "7"), (demo, "7"), (demo, "8"), (live, "7")]:
                body = dict(instrument_id=instrument, name="Bot", configuration={})
                bot = (await client.post(root, json=body)).raise_for_status().json()
                paths.append(f"{root}/{bot['id']}")
            requests = [dict(execution_id=str(uuid4())) for _ in paths]
            results = await asyncio.gather(
                *(
                    client.post(path + "/start", json=request)
                    for path, request in zip(paths, requests, strict=True)
                )
            )
            self.assertEqual(sorted(r.status_code for r in results[:2]), [200, 409])
            self.assertEqual([r.status_code for r in results[2:]], [200, 200])
            (await client.post("/bot-recovery")).raise_for_status()
            for root, indices in [(demo, [0, 1, 2]), (live, [3])]:
                rows = (await client.get(root)).raise_for_status().json()
                history = [run for row in rows for run in row.get("history", [])]
                expected = {requests[i]["execution_id"] for i in indices if results[i].is_success}
                self.assertEqual({run["execution_id"] for run in history}, expected)
                self.assertTrue(all(run["ended_ms"] is not None for run in history))
            replay = await client.post(paths[3] + "/start", json=requests[3])
            self.assertIsNotNone(replay.raise_for_status().json()["ended_ms"])
            fresh = await client.post(paths[3] + "/start", json=dict(execution_id=str(uuid4())))
            self.assertIsNone(fresh.raise_for_status().json()["ended_ms"])
