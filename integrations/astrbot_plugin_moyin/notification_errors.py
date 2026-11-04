"""Safe delivery errors shared by notification transports."""


class NotificationDeliveryError(RuntimeError):
    """An operator-safe error with an explicit Outbox retry policy."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable
