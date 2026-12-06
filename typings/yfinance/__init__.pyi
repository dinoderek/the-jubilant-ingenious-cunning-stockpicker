"""Type stubs for the part of `yfinance` the harness uses.

The library ships no type information. These declarations cover only what
`stockpicker.data.yahoo` calls; the `live-yahoo` lane exercises them against
the real library and Yahoo.
"""

from datetime import datetime
from typing import Literal

class Timestamp:
    """A pandas Timestamp: a daily bar's label, midnight in the exchange's zone.

    Not exported at run time: import it only under `TYPE_CHECKING`.
    """

    def to_pydatetime(self) -> datetime: ...

class DataFrame:
    """A pandas DataFrame. Not exported at run time: import it only under `TYPE_CHECKING`."""

    def to_dict(self, orient: Literal["index"]) -> dict[Timestamp, dict[str, float]]: ...

class Ticker:
    def __init__(self, ticker: str) -> None: ...
    def history(
        self,
        *,
        start: datetime,
        interval: str = ...,
        actions: bool = ...,
        auto_adjust: bool = ...,
        timeout: float = ...,
    ) -> DataFrame: ...
    def get_earnings_dates(self, limit: int = ..., offset: int = ...) -> DataFrame | None: ...
