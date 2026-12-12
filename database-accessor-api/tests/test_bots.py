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
