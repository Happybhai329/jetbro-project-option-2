"""Action errors with stable machine-readable codes."""

from __future__ import annotations


class ActionError(Exception):
    """A rejected action that must be shown to the user with a reason."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "status": "rejected",
            "http_status": self.status_code,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class ValidationError(ActionError):
    def __init__(self, message: str, details: dict | None = None) -> None:
        super().__init__(400, "invalid_request", message, details)
