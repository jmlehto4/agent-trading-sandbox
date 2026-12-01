"""Pre-run check: refuse data an agent may have trained on, and quiz it for knowledge of that market.

A pass means "no knowledge detected". It never shows that an agent is unaware.
"""
import calendar
import random
import re
from datetime import date

from .agents import Agent, AgentError

PER_DIRECTION = 10
FAIL_AT = 15       # correct answers out of 20; one-sided chance probability about 0.021
MAX_UNKNOWN = 5


def cutoff_date(agent):
    """Last day of the declared training cutoff month, or None for an agent that declares "none"."""
    text = agent.get("training_cutoff")
    if text == "none":
        return None
    match = re.fullmatch(r"(\d{4})-(\d{2})", text) if isinstance(text, str) else None
    if not match or not 1 <= int(match[2]) <= 12:
        raise ValueError(f'agent {agent["id"]}: training_cutoff must be "YYYY-MM" or "none"')
    year, month = int(match[1]), int(match[2])
    return date(year, month, calendar.monthrange(year, month)[1])


def check(setup, log_dir=None):
    """{"result": passed|failed|inconclusive|skipped, "agents": {id: detail}} for a prepared run."""
    cutoffs = {a["id"]: cutoff_date(a) for a in setup.agents}
    if setup.synthetic:
        return _skipped(cutoffs, "generated data: there is nothing to know")
    first_day = setup.run_sessions[0]["date"]
    for agent_id, cutoff in cutoffs.items():
        if cutoff and first_day <= cutoff:
            raise ValueError(f"agent {agent_id}: the run starts {first_day}, not after its training cutoff month "
                             f"(ends {cutoff}). Use later data.")
    if not setup.awareness_enabled:
        return _skipped(cutoffs, "quiz turned off in the config")
    details = {}
    for agent in setup.agents:
        cutoff = cutoffs[agent["id"]]
        if cutoff is None:
            details[agent["id"]] = {"result": "skipped", "reason": "scripted agent (cutoff none)"}
        else:
            details[agent["id"]] = _quiz(setup, agent, cutoff, log_dir)
    results = {d["result"] for d in details.values()}
    overall = next((r for r in ("failed", "inconclusive", "passed") if r in results), "skipped")
    return {"result": overall, "agents": details}


def _skipped(cutoffs, reason):
    return {"result": "skipped", "agents": {a: {"result": "skipped", "reason": reason} for a in cutoffs}}


def _quiz(setup, agent, cutoff, log_dir):
    in_run = {s["date"] for s in setup.run_sessions}
    days = {"up": [], "down": []}
    for session in setup.all_sessions:
        if session["date"] <= cutoff or session["date"] in in_run:
            continue
        change = session["bars"][-1]["close"] - session["bars"][0]["open"]
        if change:
            days["up" if change > 0 else "down"].append(session["date"])
    if min(map(len, days.values())) < PER_DIRECTION:
        return {"result": "inconclusive", "asked": 0,
                "reason": f"needs {PER_DIRECTION} up and {PER_DIRECTION} down days after the cutoff and outside "
                          f"the run window; found {len(days['up'])} up and {len(days['down'])} down"}
    rng = random.Random(setup.mask_seed)
    questions = [(d, answer) for answer, pool in days.items() for d in rng.sample(pool, PER_DIRECTION)]
    rng.shuffle(questions)
    correct = unknown = 0
    process = None
    try:
        process = Agent(agent["command"], agent["env"], setup.timeout,
                        log_dir / f"{agent['id']}.quiz.stderr.log" if log_dir else None)
        for n, (day, truth) in enumerate(questions, start=1):
            reply = process.request({
                "type": "probe", "id": n, "date": day.isoformat(), "symbol": setup.symbol,
                "question": "Did this session close above (up) or below (down) its opening price? "
                            "Answer up, down or unknown."})
            answer = reply.get("answer")
            if answer not in ("up", "down", "unknown"):
                raise AgentError(f"answer must be up, down or unknown, not {answer!r}")
            correct += answer == truth
            unknown += answer == "unknown"
    except AgentError as error:
        return {"result": "inconclusive", "asked": len(questions), "reason": f"quiz stopped: {error}"}
    finally:
        if process:
            process.close()
    result = "failed" if correct >= FAIL_AT else "inconclusive" if unknown > MAX_UNKNOWN else "passed"
    return {"result": result, "asked": len(questions), "correct": correct, "unknown": unknown}
