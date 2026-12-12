import unittest

from domain.types import ExecutionArrayBundle, FeatureMatrix, SignalMatrix


class TestDomainTypes(unittest.TestCase):
    def test_vectorized_contract_types_construct(self) -> None:
        feature_matrix = FeatureMatrix(
            timestamp_ms=[1, 2, 3],
            features_by_symbol={"AAPL": {"sma_fast": [1.0, 2.0, 3.0], "sma_slow": [1.5, 1.7, 2.1]}},
        )
        signal_matrix = SignalMatrix(timestamp_ms=[1, 2, 3], signals_by_symbol={"AAPL": [0, 1, 1]})
        execution_bundle = ExecutionArrayBundle(
            timestamp_ms=[1, 2, 3],
            target_quantity_by_symbol={"AAPL": [0.0, 1.0, 1.0]},
        )

        self.assertEqual(feature_matrix.timestamp_ms, [1, 2, 3])
        self.assertEqual(signal_matrix.signals_by_symbol["AAPL"], [0, 1, 1])
        self.assertEqual(execution_bundle.target_quantity_by_symbol["AAPL"], [0.0, 1.0, 1.0])
