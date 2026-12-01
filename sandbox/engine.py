"""The gatekeeper: it owns the data and the clock, talks to agents, enforces limits, fills orders and logs."""
import csv
import json
import math
import random
import re
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from . import DISCLAIMER, RESULT_LABEL, awareness
from .agents import Agent, AgentError, resolve_command
from .data import MINUTE, load_bars, parse_clock, sessions, synthetic_bars

STEP = timedelta(minutes=5)
NOTE_LIMIT = 280
MASK_OFFSET_TICKS = 40_000  # fixed range, independent of the data
# Words that must never reach a trading agent.
RESTRICTED = re.compile(r"\b(back[\s_-]?test\w*|replay\w*|sandbox\w*|simulat\w*|test(s|ed|ing)?)\b", re.I)
# (dollars per 1.0 of price, tick size). Carried over from the earlier backtester; verify against current CME specs.
SPECS = {"ES": (50, 0.25), "NQ": (20, 0.25), "RTY": (50, 0.10), "M2K": (5, 0.10), "CL": (1000, 0.01),
         "GC": (100, 0.10), "ZN": (1000, 0.015625), "ZC": (50, 0.25), "6E": (125000, 0.00005),
         "6B": (62500, 0.0001), "6J": (12500000, 0.0000005), "BTC": (5, 5.0), "DEMO": (50, 0.25)}


# ---------------------------------------------------------------- configuration

def load_config(path):
    path = Path(path)
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not valid JSON: {error}") from None
    if not isinstance(config, dict):
        raise ValueError("the config file must contain a JSON object")
    config["_base_dir"] = str(path.resolve().parent)
    return config


def _need(mapping, key, where, kind=None):
    if not isinstance(mapping, dict) or key not in mapping:
        raise ValueError(f"config is missing {where}{key}")
    value = mapping[key]
    if kind and not isinstance(value, kind):
        raise ValueError(f"config {where}{key} has the wrong type")
    return value


def _is_number(value):
    return type(value) in (int, float) and -1e15 < value < 1e15  # also excludes NaN and infinity


def _section(config, key):
    value = config.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"config {key} must be an object")
    return value


def _amount(mapping, key, where, default=None, minimum=0, whole=False):
    value = mapping.get(key, default) if default is not None else _need(mapping, key, where)
    if not _is_number(value) or value < minimum or (whole and type(value) is not int):
        raise ValueError(f"config {where}{key} must be a {'whole ' if whole else ''}number of at least {minimum}")
    return value


def _flag(mapping, key, default):
    value = mapping.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"config {key} must be true or false")
    return value


def prepare(config):
    """Validate a config and load its data. Raises ValueError with a message meant for the operator."""
    base = Path(config.get("_base_dir", "."))
    session = _section(config, "session")
    try:
        tz = ZoneInfo(session.get("timezone", "America/New_York"))
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"unknown timezone {session.get('timezone')!r}") from None
    start, end = parse_clock(session.get("start", "09:30")), parse_clock(session.get("end", "16:00"))
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if minutes < 10 or start.second or end.second:
        raise ValueError("the session must start and end on whole minutes, at least 10 minutes apart, same day")

    data = _need(config, "data", "", dict)
    synthetic = "synthetic" in data
    if synthetic:
        spec = _need(data, "synthetic", "data.", dict)
        symbol = "DEMO"
        bars = synthetic_bars(_amount(spec, "seed", "data.synthetic.", default=1, whole=True), _amount(spec, "days", "data.synthetic.", minimum=1, whole=True),
                              tz, start, end)
    else:
        symbol = _need(data, "symbol", "data.", str)
        bars = load_bars(base / _need(data, "path", "data.", str), _need(data, "bar_label", "data."))
    instrument = config.get("instrument")
    if instrument is None:
        if symbol not in SPECS:
            raise ValueError(f"unknown symbol {symbol}: add instrument.multiplier and instrument.tick to the config")
        multiplier, tick = SPECS[symbol]
    else:
        multiplier = _amount(instrument, "multiplier", "instrument.", minimum=1e-9)
        tick = _amount(instrument, "tick", "instrument.", minimum=1e-12)

    all_sessions = sessions(bars, tz, start, end)
    window = _section(config, "window")
    try:
        first = date.fromisoformat(window["from"]) if "from" in window else date.min
        last = date.fromisoformat(window["to"]) if "to" in window else date.max
    except (TypeError, ValueError):
        raise ValueError("config window.from and window.to must look like 2026-07-01") from None
    run_sessions = [s for s in all_sessions if first <= s["date"] <= last]
    if not run_sessions:
        raise ValueError("no sessions fall inside the run window")

    raw = _need(config, "funds", "", dict)
    funds = {key: _amount(raw, key, "funds.") for key in ("pool", "max_total_daily_loss")}
    funds["margin_per_contract"] = _amount(raw, "margin_per_contract", "funds.", minimum=0.01)
    funds["max_total_contracts"] = _amount(raw, "max_total_contracts", "funds.", whole=True)
    funds["slippage_ticks"] = _amount(raw, "slippage_ticks", "funds.", default=1.0)
    funds["commission"] = _amount(raw, "commission", "funds.", default=2.5)

    manager = dict(_need(config, "manager", "", dict))
    manager.setdefault("id", "manager")
    traders = _need(config, "traders", "", list)
    if not traders:
        raise ValueError("config needs at least one trader")
    agents = []
    for spec in [manager, *traders]:
        agent_id = _need(spec, "id", "traders[].", str)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", agent_id) or agent_id in {a["id"] for a in agents}:
            raise ValueError(f"agent id {agent_id!r} must be unique, 1-40 letters, digits, - or _")
        strategy = spec.get("strategy", "")
        if not isinstance(strategy, str) or RESTRICTED.search(strategy) or RESTRICTED.search(agent_id):
            raise ValueError(f"agent {agent_id}: id and strategy are shown to agents and must not mention testing, "
                             "replays, sandboxes or simulation")
        env = spec.get("env", [])
        if not isinstance(env, list) or not all(isinstance(n, str) for n in env):
            raise ValueError(f"agent {agent_id}: env must be a list of environment variable names")
        agents.append({"id": agent_id, "strategy": strategy, "env": env,
                       "training_cutoff": spec.get("training_cutoff"),
                       "command": resolve_command(spec.get("command"), base)})
    for agent in agents:
        awareness.cutoff_date(agent)

    seed = config.get("mask_seed")
    if seed is None:
        seed = random.SystemRandom().randrange(2**32)
    elif type(seed) is not int:
        raise ValueError("config mask_seed must be a whole number")
    return SimpleNamespace(
        config=config, tz=tz, symbol=symbol, synthetic=synthetic, multiplier=multiplier, tick=tick,
        all_sessions=all_sessions, run_sessions=run_sessions, funds=funds, agents=agents, manager=agents[0],
        traders=agents[1:], interaction=_flag(config, "interaction", False), mask=_flag(config, "mask", True),
        awareness_enabled=_flag(_section(config, "awareness"), "enabled", True), mask_seed=seed,
        timeout=_amount(config, "reply_timeout", "", default=120.0, minimum=0.1))


# ---------------------------------------------------------------- allocation rules

def check_allocation(allocation, trader_ids, pool, funds):
    """None if the allocation obeys every limit, otherwise why not."""
    if not isinstance(allocation, dict) or set(allocation) != set(trader_ids):
        return "allocations must cover exactly the listed traders"
    for trader_id, item in allocation.items():
        if not isinstance(item, dict):
            return f"{trader_id}: allocation must be an object"
        capital, contracts, loss = (item.get(k) for k in ("capital", "max_contracts", "max_daily_loss"))
        if not (_is_number(capital) and _is_number(loss) and type(contracts) is int) or min(capital, loss, contracts) < 0:
            return f"{trader_id}: capital and max_daily_loss must be numbers, max_contracts a whole number, none negative"
        if contracts > math.floor(capital / funds["margin_per_contract"]):
            return f"{trader_id}: max_contracts needs more margin than its capital"
        if loss > capital:
            return f"{trader_id}: max_daily_loss exceeds its capital"
    total = {k: sum(item[k] for item in allocation.values()) for k in ("capital", "max_contracts", "max_daily_loss")}
    if total["capital"] > max(pool, 0) + 1e-6:
        return "total capital exceeds the pool"
    if total["max_contracts"] > funds["max_total_contracts"]:
        return "total max_contracts exceeds the cap"
    if total["max_daily_loss"] > funds["max_total_daily_loss"] + 1e-6:
        return "total max_daily_loss exceeds the cap"
    return None


def equal_split(trader_ids, pool, funds):
    n = len(trader_ids)
    capital = math.floor(max(pool, 0) / n * 100) / 100
    contracts = min(math.floor(capital / funds["margin_per_contract"]), funds["max_total_contracts"] // n)
    loss = min(capital, math.floor(funds["max_total_daily_loss"] / n * 100) / 100)
    return {t: {"capital": capital, "max_contracts": contracts, "max_daily_loss": loss} for t in trader_ids}


# ---------------------------------------------------------------- the run

class _Trader:
    def __init__(self, spec):
        self.spec, self.id = spec, spec["id"]
        self.agent = None
        self.position, self.entry = 0, 0.0
        self.realised = self.day_base = 0.0
        self.limits = {"capital": 0, "max_contracts": 0, "max_daily_loss": 0}
        self.pending = self.flatten = self.disabled = None
        self.halted = False
        self.cursor = 0
        self.notices, self.inbox, self.daily = [], [], []
        self.fills = self.rejected = self.expired = 0
        self.peak = self.drawdown = self.overshoot = 0.0


class _Run:
    def __init__(self, setup, out, check_result):
        self.s, self.out, self.awareness = setup, out, check_result
        self.traders = [_Trader(spec) for spec in setup.traders]
        self.manager = None
        self.manager_disabled = None
        self.allocation = None
        self.rejected_allocations = 0
        self.released = []          # bars already closed, as agents see them
        self.last_close = None      # real price of the latest closed bar
        self.clock = setup.run_sessions[0]["start"]
        self.day = 0
        self.seq = 0
        self.request_ids = Counter()  # one count per agent, so an id says nothing about the others
        self.peak = self.drawdown = 0.0
        ticks = random.Random(setup.mask_seed).randrange(MASK_OFFSET_TICKS + 1) if setup.mask else 0
        self.offset = ticks * setup.tick

    # -------- logging

    def log(self, kind, **fields):
        self.seq += 1
        event = {"seq": self.seq, "type": kind, "clock": self.clock.isoformat(),
                 "local": self.clock.astimezone(self.s.tz).strftime("%Y-%m-%d %H:%M"), **fields}
        self.events.write(json.dumps(event) + "\n")
        self.events.flush()  # the viewer reads this file while the run is going

    # -------- talking to agents

    def mask_price(self, price):
        return round(price + self.offset, 9)

    def ask(self, agent_id, process, body):
        """The agent's reply, or None after logging why it failed."""
        self.request_ids[agent_id] += 1
        message = {**body, "id": self.request_ids[agent_id]}
        self.log("send", agent=agent_id, message=message)
        try:
            reply = process.request(message)
        except AgentError as error:
            self.disable(agent_id, str(error))
            return None
        self.log("recv", agent=agent_id, message=reply)
        return reply

    def disable(self, agent_id, reason):
        self.log("disabled", agent=agent_id, reason=reason)
        if agent_id == self.s.manager["id"]:
            self.manager_disabled = reason
            self.manager.kill()
            return
        trader = next(t for t in self.traders if t.id == agent_id)
        trader.disabled = reason
        trader.pending, trader.flatten = None, "agent_disabled"
        if trader.agent:
            trader.agent.kill()

    def start_agent(self, spec, role):
        s = self.s
        rules = [
            "Reply to every message with one JSON object on one line that repeats its id.",
            "All positions are closed at the end of each session.",
        ]
        if role == "trader":
            rules += [
                "To each tick reply with target_position: the whole number of contracts you want to hold, negative "
                "for short.",
                "An order fills at the first price available after your decision and expires if none arrives within "
                "five minutes.",
                "A target beyond max_contracts is rejected. A day's loss beyond max_daily_loss closes your position "
                "and stops your trading until the next day.",
                "You may add a short explanation (field: reasoning) to a reply; it is only logged.",
            ]
            if s.interaction:
                rules.append(f"You may add a note of up to {NOTE_LIMIT} characters; the other traders receive it at "
                             "the next step.")
        else:
            rules.append("To each allocate message reply with allocations: for every trader, capital, max_contracts "
                         "and max_daily_loss.")
        message = {"type": "init", "role": role, "agent_id": spec["id"], "instructions": spec["strategy"],
                   "instrument": {"symbol": "instrument A" if s.mask else s.symbol, "multiplier": s.multiplier,
                                  "tick": s.tick},
                   "costs": {"slippage_ticks": s.funds["slippage_ticks"],
                             "commission_per_contract_per_side": s.funds["commission"]},
                   "rules": rules}
        if role == "trader":
            message["notes_enabled"] = s.interaction
        try:
            process = Agent(spec["command"], spec["env"], s.timeout, self.out / "agents" / f"{spec['id']}.stderr.log")
        except AgentError as error:
            return None, message, str(error)
        return process, message, None

    def start_agents(self):
        for spec, role in [(self.s.manager, "manager"), *((t.spec, "trader") for t in self.traders)]:
            process, message, failure = self.start_agent(spec, role)
            if role == "manager":
                self.manager = process
            else:
                next(t for t in self.traders if t.id == spec["id"]).agent = process
            if failure:
                self.log("disabled", agent=spec["id"], reason=failure)
                if role == "manager":
                    self.manager_disabled = failure
                else:
                    next(t for t in self.traders if t.id == spec["id"]).disabled = failure
                continue
            reply = self.ask(spec["id"], process, message)
            if reply is not None and reply.get("ready") is not True:
                self.disable(spec["id"], 'did not answer "ready": true')

    # -------- allocation

    def pool(self):
        return self.s.funds["pool"] + sum(t.realised for t in self.traders)

    def allocate(self):
        ids = [t.id for t in self.traders]
        pool = round(self.pool(), 2)
        chosen = source = reason = None
        if not self.manager_disabled:
            funds = self.s.funds
            reply = self.ask(self.s.manager["id"], self.manager, {
                "type": "allocate", "day": self.day, "pool": pool,
                "caps": {k: funds[k] for k in ("max_total_contracts", "max_total_daily_loss", "margin_per_contract")},
                "traders": [{"id": t.id, "strategy": t.spec["strategy"], "active": not t.disabled,
                             "net_result": round(t.realised, 2), "daily_results": t.daily} for t in self.traders]})
            if reply is not None:
                reason = check_allocation(reply.get("allocations"), ids, pool, funds)
                if reason:
                    self.rejected_allocations += 1
                    self.log("allocation_rejected", reason=reason)
                else:
                    chosen, source = reply["allocations"], "manager"
        if chosen is None:
            if self.allocation and not check_allocation(self.allocation, ids, pool, self.s.funds):
                chosen, source = self.allocation, "previous"
            else:
                chosen, source = equal_split(ids, pool, self.s.funds), "equal_split"
        self.allocation = chosen
        for t in self.traders:
            t.limits = {k: chosen[t.id][k] for k in ("capital", "max_contracts", "max_daily_loss")}
        self.log("allocation", allocations={t.id: t.limits for t in self.traders}, source=source, pool=pool)

    # -------- money

    def unrealised(self, t):
        return t.position * (self.last_close - t.entry) * self.s.multiplier if t.position else 0.0

    def day_pnl(self, t):
        return t.realised - t.day_base + self.unrealised(t)

    def fill(self, t, target, reference, reason):
        delta = target - t.position
        if not delta:
            return
        side = 1 if delta > 0 else -1
        price = reference + side * self.s.funds["slippage_ticks"] * self.s.tick
        held = 1 if t.position > 0 else -1
        closed = min(abs(delta), abs(t.position)) if t.position and side != held else 0
        fee = abs(delta) * self.s.funds["commission"]
        pnl = closed * (price - t.entry) * held * self.s.multiplier - fee
        if not target:
            t.entry = 0.0
        elif not t.position or (target > 0) != (t.position > 0):
            t.entry = price
        elif abs(target) > abs(t.position):
            t.entry = (t.entry * abs(t.position) + price * abs(delta)) / abs(target)
        t.position = target
        t.realised += pnl
        t.fills += 1
        row = {"trader": t.id, "side": "buy" if side > 0 else "sell", "quantity": abs(delta),
               "price": round(price, 9), "commission": round(fee, 2), "pnl": round(pnl, 2), "reason": reason}
        self.log("fill", position=target, **row)
        local = self.clock.astimezone(self.s.tz)
        self.trades.writerow([RESULT_LABEL, self.awareness["result"], local.date(), local.strftime("%H:%M"),
                              *row.values()])

    def mark_drawdowns(self):
        total = 0.0
        for t in self.traders:
            value = t.realised + self.unrealised(t)
            t.peak = max(t.peak, value)
            t.drawdown = max(t.drawdown, t.peak - value)
            total += value
        self.peak = max(self.peak, total)
        self.drawdown = max(self.drawdown, self.peak - total)

    # -------- time

    def advance(self, bars, until):
        """Process every bar of this session that has closed by `until`, in order."""
        while bars and bars[0]["open_time"] + MINUTE <= until:
            bar = bars.pop(0)
            self.clock = bar["open_time"]
            for t in self.traders:
                if t.flatten and t.position:
                    self.fill(t, 0, bar["open"], t.flatten)
                    t.flatten = None
                elif t.pending and t.pending["from"] <= bar["open_time"] < t.pending["until"]:
                    self.fill(t, t.pending["target"], bar["open"], "order")
                    t.pending = None
            self.clock = bar["open_time"] + MINUTE
            self.last_close = bar["close"]
            local = bar["open_time"].astimezone(self.s.tz)
            seen = {"day": self.day, "time": local.strftime("%H:%M"),
                    **{k: self.mask_price(bar[k]) for k in ("open", "high", "low", "close")}}
            if not self.s.mask:
                seen["date"] = local.date().isoformat()
            self.released.append(seen)
            self.log("bar", time=local.strftime("%Y-%m-%d %H:%M"),
                     **{k: bar[k] for k in ("open", "high", "low", "close")})
            for t in self.traders:
                if not t.halted and -self.day_pnl(t) > t.limits["max_daily_loss"] + 1e-9:
                    t.halted = True
                    t.pending = None
                    t.flatten = t.flatten or "loss_limit"
                    t.notices.append("daily loss limit passed: your position is being closed and new targets are "
                                     "rejected until the next day")
                    self.log("halt", trader=t.id, day_pnl=round(self.day_pnl(t), 2))
            self.mark_drawdowns()
        self.clock = until

    def expire(self):
        for t in self.traders:
            if t.pending and t.pending["until"] <= self.clock:
                t.expired += 1
                t.notices.append(f"order for target {t.pending['target']} expired: no price arrived in time")
                self.log("expired", trader=t.id, target=t.pending["target"])
                t.pending = None

    def tick(self, t, until):
        bars, t.cursor = self.released[t.cursor:], len(self.released)
        local = self.clock.astimezone(self.s.tz)
        day_pnl = self.day_pnl(t)
        message = {"type": "tick", "day": self.day, "time": local.strftime("%H:%M"), "bars": bars,
                   "position": t.position, "entry_price": self.mask_price(t.entry) if t.position else None,
                   "equity": round(t.limits["capital"] + day_pnl, 2), "day_pnl": round(day_pnl, 2),
                   "limits": {k: t.limits[k] for k in ("max_contracts", "max_daily_loss")}, "halted": t.halted,
                   "notices": t.notices}
        t.notices = []
        if not self.s.mask:
            message |= {"date": local.date().isoformat(), "symbol": self.s.symbol}
        if self.s.interaction:
            message["notes"] = t.inbox
        reply = self.ask(t.id, t.agent, message)
        if reply is None:
            return None
        target, note, reasoning = (reply.get(k) for k in ("target_position", "note", "reasoning"))
        if type(target) is not int or not all(x is None or isinstance(x, str) for x in (note, reasoning)):
            self.disable(t.id, "malformed reply: target_position must be a whole number; note and reasoning text")
            return None
        problem = None
        if t.halted:
            problem = "daily loss limit passed" if target else None
        elif abs(target) > t.limits["max_contracts"]:
            problem = f"larger than max_contracts {t.limits['max_contracts']}"
        elif target != t.position:
            t.pending = {"target": target, "from": self.clock, "until": until}
        if problem:
            t.rejected += 1
            shown = target if abs(target) < 10**9 else "(too large)"
            t.notices.append(f"target {shown} rejected: {problem}")
            self.log("rejected", trader=t.id, target=shown, reason=problem)
        if not (self.s.interaction and note):
            return None
        note = note.encode("utf-8", "replace").decode()
        if len(note) > NOTE_LIMIT or RESTRICTED.search(note):
            t.notices.append("your note was not delivered" + (f": longer than {NOTE_LIMIT} characters"
                             if len(note) > NOTE_LIMIT else ""))
            self.log("note_dropped", trader=t.id, text=note[:NOTE_LIMIT])
            return None
        self.log("note", trader=t.id, text=note)
        return {"from": t.id, "text": note}

    def snapshot(self):
        traders = {t.id: {"position": t.position, "entry": round(t.entry, 9) if t.position else None,
                          "day_pnl": round(self.day_pnl(t), 2), "net": round(t.realised + self.unrealised(t), 2),
                          "halted": t.halted, "disabled": t.disabled, "fills": t.fills, **t.limits}
                   for t in self.traders}
        self.log("mark", day=self.day, traders=traders, pool=round(self.pool(), 2),
                 net=round(sum(t["net"] for t in traders.values()), 2), max_drawdown=round(self.drawdown, 2))

    def session(self, session, pace):
        self.day += 1
        self.clock = session["start"]
        bars = list(session["bars"])
        for t in self.traders:
            t.day_base, t.halted, t.pending, t.flatten = t.realised, False, None, None
        self.allocate()
        step, final = session["start"] + STEP, session["end"] - STEP
        while step <= final:
            self.advance(bars, step)
            self.expire()
            until = step + STEP if step + STEP <= final else session["end"]
            notes = [self.tick(t, until) for t in self.traders if not t.disabled]
            for t in self.traders:
                t.inbox = [n for n in notes if n and n["from"] != t.id]
            self.snapshot()
            if pace:
                time.sleep(pace)
            step += STEP
        self.advance(bars, session["end"])
        self.expire()
        for t in self.traders:
            if t.position:
                self.fill(t, 0, self.last_close, t.flatten or "session_end")
                t.notices.append("your position was closed at the end of the session")
            result = t.realised - t.day_base
            t.overshoot = max(t.overshoot, -result - t.limits["max_daily_loss"])
            t.daily.append(round(result, 2))
        self.mark_drawdowns()
        self.snapshot()

    def summary(self):
        traders = {t.id: {"net_result": round(t.realised, 2), "fills": t.fills, "max_drawdown": round(t.drawdown, 2),
                          "daily_results": t.daily, "rejected_targets": t.rejected, "expired_orders": t.expired,
                          "largest_limit_overshoot": round(t.overshoot, 2), "disabled": t.disabled}
                   for t in self.traders}
        return {"label": RESULT_LABEL, "disclaimer": DISCLAIMER, "awareness": self.awareness,
                "days": self.day, "interaction": self.s.interaction, "masked": self.s.mask,
                "net_result": round(sum(t.realised for t in self.traders), 2),
                "max_drawdown": round(self.drawdown, 2), "fills": sum(t.fills for t in self.traders),
                "largest_limit_overshoot": max(t["largest_limit_overshoot"] for t in traders.values()),
                "traders": traders,
                "manager": {"disabled": self.manager_disabled, "rejected_allocations": self.rejected_allocations}}

    def execute(self, pace):
        saved = {k: v for k, v in self.s.config.items() if not k.startswith("_")}
        saved |= {"mask_seed": self.s.mask_seed, "interaction": self.s.interaction}
        (self.out / "config.json").write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
        with open(self.out / "events.jsonl", "w", encoding="utf-8") as events, \
                open(self.out / "trades.csv", "w", newline="", encoding="utf-8") as trades:
            self.events, self.trades = events, csv.writer(trades)
            self.trades.writerow(["label", "awareness", "date", "time", "trader", "side", "quantity", "price",
                                  "commission", "pnl", "reason"])
            self.log("run_start", label=RESULT_LABEL, disclaimer=DISCLAIMER, awareness=self.awareness,
                     symbol=self.s.symbol, timezone=str(self.s.tz), synthetic=self.s.synthetic,
                     interaction=self.s.interaction, masked=self.s.mask, price_offset=self.offset,
                     days=len(self.s.run_sessions), manager=self.s.manager["id"],
                     traders=[t.id for t in self.traders], pool=self.s.funds["pool"])
            try:
                self.start_agents()
                for session in self.s.run_sessions:
                    self.session(session, pace)
                result = self.summary()
                (self.out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                self.log("run_end", summary=result)
                return result
            finally:
                for agent_id, process in [(self.s.manager["id"], self.manager),
                                          *((t.id, t.agent) for t in self.traders)]:
                    if process and process.process:
                        self.request_ids[agent_id] += 1
                        message = {"type": "end", "id": self.request_ids[agent_id]}
                        self.log("send", agent=agent_id, message=message)
                        process.close(message)


def run(config, out_dir, pace=0.0, awareness_result=None, allow_contaminated=False, setup=None):
    """Run one config into a new directory `out_dir` and return the summary."""
    setup = setup or prepare(config)
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"output directory {out} is not empty")
    (out / "agents").mkdir(parents=True, exist_ok=True)
    if awareness_result is None:
        awareness_result = awareness.check(setup, out / "agents")
    if awareness_result["result"] == "failed" and not allow_contaminated:
        (out / "awareness.json").write_text(json.dumps(awareness_result, indent=2) + "\n", encoding="utf-8")
        raise ValueError(f"awareness check failed (details in {out / 'awareness.json'}); "
                         "use later data, or --allow-contaminated to run anyway")
    return _Run(setup, out, awareness_result).execute(pace)
