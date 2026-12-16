import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx
from app import market_cache
from app.database import get_db
from app.models import candles, history_download_jobs, markets
from main import app
from sqlalchemy import create_engine, delete, insert, select
from test_market_editing import Session

SPEC = dict(
    symbol="EURUSD",
    exchange="CSV",
    market_type="Forex",
    min_move=0.00001,
    timezone="UTC",
    settlement_currency="USD",
    contract_multiplier=1,
    minimum_quantity=1,
    quantity_step=1,
)


class CandleWriteIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        markets.create(self.engine)
        self.connection = self.engine.connect()
        self.session = Session(self.connection)
        self.connection.execute(insert(markets).values(symbol_id=1, **SPEC))
        self.connection.commit()

        async def database():
            yield self.session

        app.dependency_overrides[get_db] = database
        market_cache._rebuild_cache([])
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        app.dependency_overrides.clear()
        market_cache._rebuild_cache([])
        self.connection.close()
        self.engine.dispose()

    async def test_explicit_id_rejects_recreated_name_and_mismatched_identity(self):
        self.connection.execute(delete(markets).where(markets.c.symbol_id == 1))
        self.connection.execute(insert(markets).values(symbol_id=2, **SPEC))
        self.connection.commit()
        for path, extra in (
            ("/candles", {}),
            ("/candles/historical", {"start_ms": 0, "end_ms": 59999}),
        ):
            with self.subTest(path=path):
                for identity, symbol, expected in ((1, "EURUSD", 404), (2, "GBPUSD", 409)):
                    response = await self.client.post(
                        path,
                        json=dict(
                            market_id=identity,
                            symbol=symbol,
                            exchange="CSV",
                            candles=[],
                            **extra,
                        ),
                    )
                    self.assertEqual(response.status_code, expected, response.text)

    def add_broker_market(self, identity, account):
        self.connection.execute(
            insert(markets).values(
                **SPEC,
                symbol_id=identity,
                live_start_ms=0,
                source_type="broker",
                broker_account_id=account,
                broker_provider="ctrader",
                broker_environment="demo",
                broker_symbol_id=7,
            )
        )
        self.connection.commit()

    async def test_delete_only_the_selected_market_and_its_candles(self):
        candles.create(self.engine)
        history_download_jobs.create(self.engine)
        self.add_broker_market(2, "42")
        self.add_broker_market(3, "23")
        for identity in (1, 2, 3):
            self.connection.execute(
                insert(candles).values(
                    symbol_id=identity,
                    timestamp_utc=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    open=1,
                    high=2,
                    low=1,
                    close=2,
                    volume=3,
                )
            )
        self.connection.commit()
        target = {"exchange": "CSV", "market_id": 2}
        for path in ("candles", "markets"):
            ambiguous = await self.client.delete(f"/{path}/EURUSD?exchange=CSV")
            self.assertEqual(ambiguous.status_code, 409)
            mismatch = await self.client.delete(f"/{path}/GBPUSD", params=target)
            self.assertEqual(mismatch.status_code, 409)
            response = await self.client.delete(f"/{path}/EURUSD", params=target)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertCountEqual(self.connection.scalars(select(candles.c.symbol_id)), [1, 3])
        custom = await self.client.delete("/markets/EURUSD?exchange=CSV&market_id=1")
        self.assertEqual(custom.status_code, 200)
        for path in ("candles", "markets"):
            stale = await self.client.delete(f"/{path}/EURUSD", params=target)
            self.assertEqual(stale.status_code, 404)
        self.assertEqual(self.connection.scalars(select(markets.c.symbol_id)).one(), 3)
        self.assertIn(3, self.connection.scalars(select(candles.c.symbol_id)))

    async def test_upload_to_custom_market_with_same_named_broker(self):
        self.add_broker_market(2, "42")
        for identity, expected in ((1, 200), (2, 409)):
            response = await self.client.post(
                "/candles/upload",
                json=dict(market_id=identity, symbol="EURUSD", exchange="CSV", candles=[]),
            )
            self.assertEqual(response.status_code, expected, response.text)

    async def test_upload_binds_the_source_checked_id_instead_of_resolving_again(self):
        self.connection.execute(delete(markets).where(markets.c.symbol_id == 1))
        self.connection.execute(insert(markets).values(symbol_id=2, **SPEC))
        self.connection.commit()
        stale_custom = {**SPEC, "symbol_id": 1, "source_type": "custom"}
        with patch("main.crud.get_markets", new=AsyncMock(return_value=[stale_custom])):
            response = await self.client.post(
                "/candles/upload",
                json=dict(
                    symbol="EURUSD",
                    exchange="CSV",
                    candles=[],
                ),
            )
        self.assertEqual(response.status_code, 404, response.text)
