from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pandas as pd


DETAILS = {"hour": "Час", "day": "Сутки", "week": "Неделя", "month": "Месяц"}


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date

    @classmethod
    def from_form(cls, start, end):
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if (first.isoformat(), last.isoformat()) != (start, end) or first > last:
            raise ValueError("Invalid date range")
        return cls(first, last)

    @property
    def start_hour(self):
        return f"{self.start.isoformat()} 00:00:00"

    @property
    def stop_hour(self):
        if self.end == date.max:
            return "9999-12-31 24:00:00"
        next_day = date.fromordinal(self.end.toordinal() + 1)
        return f"{next_day.isoformat()} 00:00:00"

    @property
    def expected_hours(self):
        return ((self.end - self.start).days + 1) * 24


def bucket(day, detail, hour=0):
    ordinal = day.toordinal()
    if detail == "hour":
        return ordinal * 24 + hour
    if detail == "week":
        return (ordinal - 1) // 7
    if detail == "month":
        return (day.year - 1) * 12 + day.month - 1
    return ordinal


def bucket_start(key, detail):
    if detail == "week":
        return (key * 7 + 1) * 24
    if detail == "month":
        year, month = divmod(key, 12)
        return (date(year + 1, month + 1, 1).toordinal()
                if year < 9999 else date.max.toordinal() + 1) * 24
    return key if detail == "hour" else key * 24


def bucket_label(key, detail):
    ordinal, hour = divmod(bucket_start(key, detail), 24)
    day = date.fromordinal(ordinal).isoformat()
    if detail == "hour":
        return f"{day} {hour:02d}:00"
    return day[:7] if detail == "month" else day


@dataclass(frozen=True)
class Summary:
    groups: pd.DataFrame
    total: float | None
    measured_hours: int
    expected_hours: int
    mean: float | None


    def intervals(self, period, detail):
        start = period.start.toordinal() * 24
        stop = start + period.expected_hours
        for key, total, count in self.groups.itertuples():
            expected = min(stop, bucket_start(key + 1, detail)) - max(start, bucket_start(key, detail))
            yield bucket_label(key, detail), total, count, expected


def summarize(rows, period, detail):
    frame = pd.DataFrame.from_records(rows, columns=["timestamp", "kwh"])
    keys = [bucket(date.fromisoformat(ts[:10]), detail, int(ts[11:13])) for ts in frame["timestamp"]]
    groups = frame.groupby(pd.Series(keys, dtype=int))["kwh"].agg(["sum", "count"])
    total = float(frame["kwh"].sum()) if len(frame) else None
    mean = total / len(frame) if total is not None else None
    return Summary(groups, total, len(frame), period.expected_hours, mean)


def difference(first, second):
    if first.total is None or second.total is None:
        return None, None
    delta = second.total - first.total
    percent = None
    if first.total > 0:
        percent = Decimal.from_float(delta) * 100 / Decimal.from_float(first.total)
    return delta, percent
