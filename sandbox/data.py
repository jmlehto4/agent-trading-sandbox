"""1-minute bars: loading, validation, synthetic generation and session grouping."""
import csv
import math
import random
import re
from datetime import datetime, time, timedelta, timezone

MINUTE = timedelta(minutes=1)


def parse_minute(text):
    """UTC datetime from ISO-8601 text that falls exactly on a whole minute."""
    try:
        stamp = datetime.fromisoformat(text.strip())
    except ValueError:
        raise ValueError(f"unreadable timestamp {text!r}") from None
    fraction = re.search(r"\d\d:\d\d:\d\d[.,](\d+)", text)  # fromisoformat silently drops nanoseconds
    stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    if stamp.second or stamp.microsecond or (fraction and fraction.group(1).strip("0")):
        raise ValueError(f"timestamp {text!r} is not on a whole minute; only 1-minute bars are accepted")
    return stamp


def load_bars(path, bar_label):
    """Bars sorted by open time. `bar_label` says whether the file's timestamps mark each bar's open or close."""
    if bar_label not in ("open", "close"):
        raise ValueError('data.bar_label must be "open" or "close"')
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError("no bars in file")
    time_col = "ts_event" if "ts_event" in rows[0] else "timestamp"
    missing = {time_col, "open", "high", "low", "close"} - set(rows[0])
    if missing:
        raise ValueError("missing columns: " + ", ".join(sorted(missing)))
    bars = []
    for n, row in enumerate(rows, start=2):
        try:
            o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
        except (TypeError, ValueError):
            raise ValueError(f"bad prices on line {n}") from None
        if not all(map(math.isfinite, (o, h, l, c))) or not l <= min(o, c) <= max(o, c) <= h:
            raise ValueError(f"bad prices on line {n}")
        if max(abs(o), abs(c)) > 1e8:
            raise ValueError("prices look like raw fixed-point integers; export them as decimals")
        stamp = parse_minute(row[time_col] or "")
        bars.append({"open_time": stamp - MINUTE if bar_label == "close" else stamp, "open": o, "high": h,
                     "low": l, "close": c, "contract": row.get("instrument_id") or row.get("symbol") or ""})
    bars.sort(key=lambda b: b["open_time"])
    gaps = [b["open_time"] - a["open_time"] for a, b in zip(bars, bars[1:])]
    if any(not gap for gap in gaps):
        raise ValueError("duplicate timestamps: use one symbol per file")
    if not gaps or min(gaps) != MINUTE:
        raise ValueError("only 1-minute bars are accepted (the smallest gap between bars must be 60 seconds)")
    return bars


def synthetic_bars(seed, days, tz, start, end, tick=0.25):
    """A random walk with no built-in trend, on made-up weekdays from 2000-01-03, one bar per session minute."""
    rng = random.Random(seed)
    bars, price, day = [], 5000.0, datetime(2000, 1, 3).date()
    while days > 0:
        if day.weekday() < 5:
            stamp = datetime.combine(day, start, tz).astimezone(timezone.utc)
            close_at = datetime.combine(day, end, tz).astimezone(timezone.utc)
            while stamp < close_at:
                o = price
                c = o + round(rng.gauss(0, 4)) * tick
                h = max(o, c) + rng.randrange(4) * tick
                l = min(o, c) - rng.randrange(4) * tick
                bars.append({"open_time": stamp, "open": o, "high": h, "low": l, "close": c, "contract": "DEMO"})
                price, stamp = c, stamp + MINUTE
            days -= 1
        day += timedelta(days=1)
    return bars


def parse_clock(text):
    try:
        return time.fromisoformat(text)
    except (TypeError, ValueError):
        raise ValueError(f"session times must look like 09:30, not {text!r}") from None


def sessions(bars, tz, start, end):
    """[{date, start, end, bars}] for every local date that has bars inside the session window."""
    grouped = {}
    for bar in bars:
        local = bar["open_time"].astimezone(tz)
        if start <= local.time() < end:
            grouped.setdefault(local.date(), []).append(bar)
    result = []
    for date, day_bars in sorted(grouped.items()):
        if len({b["contract"] for b in day_bars}) > 1:
            raise ValueError(f"two contracts inside the {date} session; use data that rolls between sessions")
        result.append({"date": date, "bars": day_bars,
                       "start": datetime.combine(date, start, tz).astimezone(timezone.utc),
                       "end": datetime.combine(date, end, tz).astimezone(timezone.utc)})
    if not result:
        raise ValueError("no bars fall inside the session window")
    return result
