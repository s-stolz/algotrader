import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException
from live_trading.bots.strategy_catalog import current_strategy


class StrategyCatalogTests(unittest.TestCase):
    def test_unreadable_archive_does_not_silently_select_a_shipped_strategy(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, STRATEGY_ARCHIVE_DIR=directory))
        self.assertEqual(current_strategy("sma_crossover").strategy_id, "sma_crossover")
        (Path(directory) / "sources.sqlite3").write_bytes(b"corrupted archive")
        with self.assertRaises(HTTPException) as unavailable:
            current_strategy("sma_crossover")
        self.assertEqual(unavailable.exception.status_code, 503)
