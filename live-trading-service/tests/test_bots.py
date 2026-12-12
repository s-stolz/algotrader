import json
import unittest
from dataclasses import replace

import httpx
from main import create_app
from strategies.base import IndicatorFeatureRequirement
from strategies.examples.sma_crossover import build_sma_crossover_strategy
from strategies.registry import register_strategy


@register_strategy("basket_test", provides=())
def basket():
    model = build_sma_crossover_strategy()
    strength = IndicatorFeatureRequirement(
        "strength", "currency_strength", "EUR", output_asset="FX"
    )
    return replace(
        model,
        strategy_id="basket_test",
        indicator_requirements=(*model.indicator_requirements, strength),
    )


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolve_review_and_save_without_trading(self):
        path = "/bots/demo/9007199254740993"
        account = {
            "environment": "demo",
            "account_id": "9007199254740993",
            "broker_name": "Northbank",
            "mode": "HEDGED",
            "ready": True,
        }
        draft = {
            "name": "Swing",
            "instrument_id": "42",
            "timeframe": "M5",
            "strategy_id": "sma_crossover",
            "strategy_version": 2,
            "parameters": {"fast_window": 8},
            "execution": {
                "sizing": {"mode": "units", "value": "0.01000000000000001", "leverage": "1"},
                "stop_loss": {"mode": "percent", "value": "0.5"},
                "take_profit": {"mode": "none"},
                "allowed_directions": "long_only",
                "max_entries_per_day": 3,
            },
        }
        records = []

        def upstream(request):
            if request.url.host == "broker":
                self.assertEqual(request.method, "GET")
                if request.url.path == "/connections":
                    return httpx.Response(200, json=[account])
                self.assertEqual(request.headers["X-Account-Id"], account["account_id"])
                self.assertEqual(request.url.path, "/symbols/")
                return httpx.Response(200, json=[{"symbolId": 42, "symbolName": "BTCUSD"}])
            self.assertEqual(str(request.url), "http://db" + path)
            if request.method == "POST":
                records.append({**json.loads(request.content), "id": 1})
                return httpx.Response(200, json=records[0])
            return httpx.Response(200, json=records)

        app = create_app("http://broker", httpx.MockTransport(upstream), database_url="http://db")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        ) as client:
            response = await client.post(path + "/preview", json=draft)
            preview = response.raise_for_status().json()
            self.assertEqual(
                preview["configuration"]["parameters"], {"fast_window": 8, "slow_window": 20}
            )
            basket_draft = {
                **draft,
                "strategy_id": "basket_test",
                "strategy_version": 1,
                "parameters": {},
            }
            response = await client.post(path + "/preview", json=basket_draft)
            self.assertEqual(
                response.raise_for_status().json()["configuration"]["additional_inputs"],
                ["AUDUSD", "EURUSD", "GBPUSD", "NZDUSD", "USDCAD", "USDCHF", "USDJPY"],
            )
            sizing = draft["execution"]["sizing"]
            for leverage in (
                "0.999999999999999999",
                "999999999999999999e-18",
                "1e99999999999999999999",
            ):
                sizing["leverage"] = leverage
                self.assertEqual((await client.post(path, json=draft)).status_code, 422)
            sizing["leverage"] = "1.000000000000000001"
            for invalid in (
                {"strategy_version": 1},
                {"instrument_id": "43"},
                {"name": " "},
                {"parameters": {"fast_window": 25}},
                {"execution": {**draft["execution"], "stop_loss": {"mode": "strategy"}}},
            ):
                self.assertEqual(
                    (await client.post(path, json={**draft, **invalid})).status_code, 422
                )
            self.assertEqual(
                (await client.post(path.replace("demo", "live"), json=draft)).status_code, 403
            )
            self.assertEqual(records, [])
            draft["parameters"]["slow_window"] = 21
            saved = (await client.post(path, json=draft)).raise_for_status().json()
            self.assertEqual(saved["configuration"]["parameters"], draft["parameters"])
            self.assertEqual(
                saved["configuration"]["execution"]["sizing"], draft["execution"]["sizing"]
            )
            self.assertEqual((await client.get(path)).json(), [saved])
