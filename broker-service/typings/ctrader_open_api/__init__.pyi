from typing import Any

class Client:
    def __init__(self, *args: Any, **kwargs: Any) -> None: ...
    def __getattr__(self, name: str) -> Any: ...

class Protobuf:
    def __init__(self, *args: Any, **kwargs: Any) -> None: ...
    def __getattr__(self, name: str) -> Any: ...
    @classmethod
    def extract(cls, message: Any) -> Any: ...

class TcpProtocol:
    factory: Any
    transport: Any
    def send(
        self,
        message: Any,
        instant: bool = ...,
        clientMsgId: str | None = ...,  # noqa: N803
        isCanceled: Any = ...,  # noqa: N803
    ) -> None: ...
    def connectionMade(self) -> None: ...  # noqa: N802
    def connectionLost(self, reason: Any) -> None: ...  # noqa: N802
    def stringReceived(self, data: bytes) -> bytes: ...  # noqa: N802
    def __init__(self, *args: Any, **kwargs: Any) -> None: ...
    def __getattr__(self, name: str) -> Any: ...
