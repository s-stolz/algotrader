import unittest
from uuid import uuid4

from app.infrastructure.manual_actions import Intervention
from ctrader_open_api.messages import OpenApiMessages_pb2 as api


class InterventionTests(unittest.TestCase):
    def test_order_error_requires_matching_account_and_target(self):
        for action, field in (("close", "positionId"), ("cancel", "orderId")):
            command = Intervention.model_validate(
                dict(
                    commandId=str(uuid4()),
                    environment="demo",
                    accountId="42",
                    instrumentId="7",
                    targetId="6",
                    action=action,
                    side="BUY",
                    remaining="2.50",
                    quantity="1.25" if action == "close" else None,
                )
            )
            for account, target in ((41, 6), (42, 7), (42, 0), (42, 6)):
                with self.subTest(action=action, account=account, target=target):
                    error = api.ProtoOAOrderErrorEvent(
                        ctidTraderAccountId=account,
                        errorCode="TRADING_BAD_VOLUME",
                        **{field: target},
                    )
                    expected = {"status": "unknown"}
                    if account == 42 and target == 6:
                        expected = {"status": "rejected", "reason": "TRADING_BAD_VOLUME"}
                    self.assertEqual(command.acknowledgement(error), expected)
