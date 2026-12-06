"""Errors shared by every mail provider. `status` follows HTTP meaning: 4xx = clearly refused, 0/5xx = unknown."""
from __future__ import annotations


class MailError(Exception):
    def __init__(self, message: str, code: str = "", status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


class AuthError(MailError):
    pass


class RateLimited(MailError):
    def __init__(self, message: str, code: str = "", status: int = 429, retry_after: float | None = None):
        super().__init__(message, code, status)
        self.retry_after = retry_after
