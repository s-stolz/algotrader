import unittest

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
            history = (await client.get(path)).json()[0]["history"]
            trade = history[0]["trades"][0]
            self.assertEqual((trade["stop_distance"], trade["target_distance"]), ("1.47", "2.94"))
            self.assertEqual(trade["fills"], [fill])
            self.assertEqual(history[0]["trades"][0]["status"], "filled")
