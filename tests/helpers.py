import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sandbox import engine

FAKE = str(Path(__file__).with_name("fake_agent.py"))
NY = ZoneInfo("America/New_York")


def agent(agent_id, mode="script", arg=None, cutoff="none", **extra):
    command = [sys.executable, FAKE, mode] + ([] if arg is None else [json.dumps(arg)])
    if mode == "script" and arg is None:
        command.append("[0]")
    return {"id": agent_id, "command": command, "training_cutoff": cutoff, **extra}


def alloc(*ids, contracts=2, loss=10000, capital=40000):
    return {i: {"capital": capital, "max_contracts": contracts, "max_daily_loss": loss} for i in ids}


class Workspace:
    def __init__(self, case):
        folder = tempfile.TemporaryDirectory()
        case.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.runs = 0

    def csv(self, rows, name="bars.csv", symbol="ES"):
        """rows: (local datetime text, open, high, low, close)."""
        lines = ["ts_event,open,high,low,close,volume,symbol"]
        for stamp, o, h, l, c in rows:
            utc = datetime.fromisoformat(stamp).replace(tzinfo=NY).astimezone(timezone.utc)
            lines.append(f"{utc.strftime('%Y-%m-%dT%H:%M:%S.000000000Z')},{o},{h},{l},{c},987654,{symbol}")
        (self.path / name).write_text("\n".join(lines) + "\n")
        return {"path": str(self.path / name), "bar_label": "open", "symbol": symbol}

    def config(self, traders, data=None, manager=None, end="09:50", **extra):
        ids = [t["id"] for t in traders]
        return {"data": data or {"synthetic": {"seed": 3, "days": 2}},
                "session": {"start": "09:30", "end": end},
                "funds": {"pool": 100000, "margin_per_contract": 10000, "max_total_contracts": 8,
                          "max_total_daily_loss": 40000, "slippage_ticks": 1, "commission": 2.5},
                "manager": manager or agent("boss", "allocate", alloc(*ids)),
                "traders": traders, "mask_seed": 5, "reply_timeout": 5, **extra}

    def run(self, config, **options):
        self.runs += 1
        out = self.path / f"run{self.runs}"
        summary = engine.run(config, out, **options)
        events = [json.loads(line) for line in (out / "events.jsonl").read_text().splitlines()]
        return summary, events, out


def minutes(day, first, count, price=100.0, step=0.0, skip=()):
    """Rows for `count` consecutive minutes; the price moves by `step` each minute."""
    start = datetime.fromisoformat(f"{day}T{first}")
    rows = []
    for n in range(count):
        stamp = start + timedelta(minutes=n)
        if stamp.strftime("%H:%M") in skip:
            continue
        o = price + n * step
        rows.append((stamp.isoformat(), o, o + 0.5, o - 0.5, o + 0.25))
    return rows


def ticks(events, agent_id):
    return [e for e in events if e["type"] == "send" and e["agent"] == agent_id and e["message"]["type"] == "tick"]


def of(events, kind):
    return [e for e in events if e["type"] == kind]
