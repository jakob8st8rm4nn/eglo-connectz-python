"""Uniform outcomes for device requests; protocol responses stay intact."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class Result(Generic[T]):
    """A completed request, including negative, incomplete or missing replies.

    ``response`` preserves decoded diagnostic data even on failure. A successful
    write means a positive device ACK, not verified persistence. Transport and
    validation exceptions are not converted into results.
    """

    success: bool
    response: T | None

    def __post_init__(self) -> None:
        if self.success and self.response is None:
            raise ValueError("a successful result requires a response")

    def __bool__(self) -> bool:
        """Use device-request success, not response presence or truthiness."""
        return self.success

    @classmethod
    def _from_response(cls, response: T | None, check: Callable[[T], bool] | None = None) -> Result[T]:
        return cls(response is not None and (check is None or check(response)), response)
