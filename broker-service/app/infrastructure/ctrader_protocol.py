"""Guard cTrader transport liveness and queued command dispatch."""

import logging
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, override

from ctrader_open_api import TcpProtocol
from google.protobuf.message import Message
from twisted.internet import reactor
from twisted.internet.interfaces import IDelayedCall

logger = logging.getLogger(__name__)


class CommandNotSentError(ValueError):
    def __init__(self) -> None:
        super().__init__("Command not sent. Refresh the account and review the row.")


@dataclass
class QueuedCommand:
    message: Message
    eligible: Callable[[], bool]
    dispatched: bool = False

    def cancel_before_write(self) -> bool:
        if not self.eligible():
            return True
        self.dispatched = True
        return False


class CtraderProtocol(TcpProtocol):
    # The SDK sends heartbeats every 20 seconds, including while Markets are closed.
    receive_timeout_seconds = 60
    _receive_timeout: IDelayedCall | None = None

    @override
    def connectionMade(self) -> None:
        # The SDK defaults to a class-wide queue. Only this connection may drain its commands.
        self._send_queue = deque()
        super().connectionMade()
        self._arm_receive_timeout()

    @override
    def send(self, message, instant=False, clientMsgId=None, isCanceled=None):  # noqa: N803
        if not isinstance(message, QueuedCommand):
            return super().send(message, instant, clientMsgId, isCanceled)

        # The SDK polls this hook on the reactor immediately before writing each frame.
        def canceled():
            return (isCanceled and isCanceled()) or message.cancel_before_write()

        return super().send(message.message, False, clientMsgId, canceled)

    @override
    def stringReceived(self, data: bytes) -> bytes:
        result = super().stringReceived(data)
        self._arm_receive_timeout()
        return result

    @override
    def connectionLost(self, reason: Any) -> None:
        self._cancel_receive_timeout()
        super().connectionLost(reason)

    def _cancel_receive_timeout(self) -> None:
        if self._receive_timeout is not None and self._receive_timeout.active():
            self._receive_timeout.cancel()
        self._receive_timeout = None

    def _arm_receive_timeout(self) -> None:
        self._cancel_receive_timeout()
        self._receive_timeout = reactor.callLater(  # type: ignore[attr-defined]
            self.receive_timeout_seconds, self._abort_unresponsive_transport
        )

    def _abort_unresponsive_transport(self) -> None:
        self._receive_timeout = None
        logger.warning(
            "No cTrader protocol responses for %s seconds; resetting transport",
            self.receive_timeout_seconds,
        )
        self.transport.abortConnection()
