"""Clock and NSE F&O trading calendar."""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
BUCKET = timedelta(minutes=5)
MINUTE = timedelta(minutes=1)


class Clock:
    def __init__(self, offset: float = 0.0):
        self.offset = offset  # only non-zero in tests

    def time(self) -> float:
        return time.time() + self.offset

    def ms(self) -> int:
        return int(self.time() * 1000)

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.time(), IST)


class Calendar:
    def __init__(self, path: str | Path, open_: str = "09:15", close: str = "15:45"):
        raw = json.loads(Path(path).read_text())
        self.years = {int(y) for y in raw["years"]}
        self.holidays = {date.fromisoformat(d) for d in raw["holidays"]}
        self.special = {date.fromisoformat(d): (dtime.fromisoformat(a), dtime.fromisoformat(b))
                        for d, (a, b) in raw.get("special_sessions", {}).items()}
        self.hours = (dtime.fromisoformat(open_), dtime.fromisoformat(close))

    def session(self, d: date, instrument_type: str | None = None,
                expiry: date | None = None) -> tuple[datetime, datetime] | None:
        """Return the session for a contract.

        The general F&O session runs to 15:45. On an index-derivative expiry
        date, that expiring index contract stops at 15:30; stock derivatives
        and non-expiring index contracts retain the general close.
        """
        if d.year not in self.years:
            return None
        if d in self.special:
            a, b = self.special[d]
        elif d.weekday() >= 5 or d in self.holidays:
            return None
        else:
            a, b = self.hours
        if instrument_type == "FUTIDX" and expiry == d:
            b = min(b, dtime(15, 30))
        return datetime.combine(d, a, IST), datetime.combine(d, b, IST)

    def buckets(self, d: date, instrument_type: str | None = None,
                expiry: date | None = None) -> list[datetime]:
        session = self.session(d, instrument_type, expiry)
        if not session:
            return []
        out, current = [], session[0]
        while current < session[1]:
            out.append(current)
            current += BUCKET
        return out

    def bucket(self, ts: datetime, instrument_type: str | None = None,
               expiry: date | None = None) -> datetime | None:
        session = self.session(ts.date(), instrument_type, expiry)
        if not session or not (session[0] <= ts < session[1]):
            return None
        return session[0] + ((ts - session[0]) // BUCKET) * BUCKET
