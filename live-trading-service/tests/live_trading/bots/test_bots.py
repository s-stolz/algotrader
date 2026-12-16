import json
import unittest
from dataclasses import replace

import httpx
from live_trading.main import create_app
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
            "mode": "hedged",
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
                if request.url.path == "/connection":
                    return httpx.Response(200, json=account)
                self.assertEqual(request.headers["X-Account-Id"], account["account_id"])
                self.assertEqual(request.url.path, "/symbols/")
                return httpx.Response(200, json=[{"symbolId": 42, "symbolName": "BTCUSD"}])
            if request.method == "PATCH":
                self.assertEqual(str(request.url), "http://db" + path + "/2")
                records[1].update(json.loads(request.content))
                return httpx.Response(200, json=records[1])
            self.assertEqual(str(request.url), "http://db" + path)
            if request.method == "POST":
                records.append(
                    dict(
                        json.loads(request.content),
                        id=len(records) + 1,
                        environment=account["environment"],
                        account_id=account["account_id"],
                    )
                )
                return httpx.Response(200, json=records[-1])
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
            self.assertFalse(saved.get("demo_orders"))

            draft["execution"] = dict(
                sizing=dict(mode="units", value="1", leverage="1"),
                stop_loss=dict(mode="none"),
                take_profit=dict(mode="none"),
                allowed_directions="long_only",
            )
            response = await client.post(path, json=dict(draft, name="Copy"))
            copy = response.raise_for_status().json()
            self.assertIs(copy.get("demo_orders"), True)
            self.assertEqual((await client.get(path)).json(), [saved, copy])
            response = await client.patch(path + "/2", json={"name": "Morning"})
            renamed = response.raise_for_status().json()
            self.assertEqual(renamed, dict(copy, name="Morning"))
            self.assertEqual((await client.get(path)).json(), [saved, renamed])

    async def test_review_and_save_bind_required_markets(self):
        from unittest.mock import patch

        from indicator_engine.indicators.currency_strength import CurrencyStrength
        from strategies.base import IndicatorFeatureRequirement
        from strategies.examples.sma_crossover import build_sma_crossover_strategy
        from strategies.registry import RegisteredStrategy

        def basket():
            model = build_sma_crossover_strategy()
            model.indicator_requirements += (
                IndicatorFeatureRequirement(
                    "strength", "currency_strength", "EUR", output_asset="FX"
                ),
            )
            return model

        assets = CurrencyStrength.spec.required_assets or []
        markets = [
            dict(
                symbol=asset,
                symbol_id=i,
                source_type="broker",
                broker_provider="ctrader",
                broker_account_id="42",
                broker_environment="demo",
                broker_symbol_id=i + 100,
            )
            for i, asset in enumerate(assets, 1)
        ]

        def upstream(request):
            if request.url.path == "/connection":
                return httpx.Response(200, json=dict(environment="demo", account_id="42"))
            if request.url.path == "/markets":
                return httpx.Response(200, json=markets)
            if request.url.path == "/symbols/":
                return httpx.Response(
                    200,
                    json=[dict(symbolId=7, symbolName="BTCUSD")]
                    + [
                        dict(symbolId=row["broker_symbol_id"], symbolName=row["symbol"])
                        for row in markets
                    ],
                )
            return httpx.Response(200, json=json.loads(request.content))

        app = create_app("http://broker", httpx.MockTransport(upstream), database_url="http://db")
        draft = dict(
            name="Basket",
            strategy_id="basket",
            strategy_version=1,
            instrument_id="7",
            timeframe="M5",
            parameters={},
            execution=dict(
                allowed_directions="long_only",
                sizing=dict(mode="units", value="1", leverage="1"),
                stop_loss=dict(mode="none"),
                take_profit=dict(mode="none"),
            ),
        )
        path = "/bots/demo/42"
        with patch(
            "live_trading.bots.bot_configuration.current_strategy",
            return_value=RegisteredStrategy("basket", 1, basket),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://live"
            ) as client:
                review = (
                    (await client.post(path + "/preview", json=draft)).raise_for_status().json()
                )
                self.assertEqual(set(review["required_inputs"]), set(assets))
                self.assertEqual((await client.post(path, json=draft)).status_code, 422)
                inputs = {
                    row["symbol"]: dict(
                        market_id=row["symbol_id"],
                        instrument_id=str(row["broker_symbol_id"]),
                        timeframe="M10",
                    )
                    for row in markets
                }
                draft["inputs"] = inputs
                saved = (await client.post(path, json=draft)).raise_for_status().json()
                self.assertEqual(saved["configuration"]["inputs"], inputs)
                for change in (
                    dict(source_type="custom"),
                    dict(broker_account_id="43"),
                    dict(broker_environment="live"),
                    dict(symbol_id=99),
                ):
                    original = markets[0]
                    markets[0] = dict(original, **change)
                    self.assertEqual((await client.post(path, json=draft)).status_code, 409)
                    markets[0] = original

    async def test_history_does_not_wait_for_an_unrelated_account_renewal(self):
        async def upstream(request):
            if request.url.path == "/connections":
                return httpx.Response(503)
            if request.url.path == "/connection":
                self.assertEqual(request.url.params["account_id"], "42")
                return httpx.Response(200, json=dict(environment="demo", account_id="42"))
            self.assertEqual(request.url.path, "/bots/demo/42")
            return httpx.Response(200, json=[])

        app = create_app("http://broker", httpx.MockTransport(upstream), database_url="http://db")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://live"
        ) as client:
            self.assertEqual((await client.get("/bots/demo/42")).status_code, 200)
            self.assertEqual((await client.get("/bots/live/42")).status_code, 403)
