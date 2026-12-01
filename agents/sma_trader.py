"""Scripted trader: moving-average crossover on 1-minute closes, the baseline from the earlier backtester.

Usage: sma_trader.py FAST SLOW. It shares a note when its direction changes. A baseline, not a claim of an edge.
"""
import sys

from _protocol import serve

FAST, SLOW = int(sys.argv[1]), int(sys.argv[2])
closes, state = [], {"day": None, "stance": "flat", "notes": False}


def handle(message):
    if message["type"] == "init":
        state["notes"] = message["notes_enabled"]
        return {"ready": True}
    for bar in message["bars"]:
        if bar["day"] != state["day"]:  # restart averages each day, so a contract change cannot distort them
            closes.clear()
            state["day"] = bar["day"]
        closes.append(bar["close"])
    if message["day"] != state["day"] or len(closes) < SLOW:
        stance, why = "flat", f"waiting for {SLOW} bars today"
    else:
        fast, slow = sum(closes[-FAST:]) / FAST, sum(closes[-SLOW:]) / SLOW
        stance = "long" if fast > slow else "short" if fast < slow else "flat"
        why = f"{FAST}-bar average {fast:.2f} against {SLOW}-bar average {slow:.2f}"
    size = min(1, message["limits"]["max_contracts"])
    reply = {"target_position": {"long": size, "short": -size, "flat": 0}[stance], "reasoning": why}
    if state["notes"] and stance != state["stance"]:
        reply["note"] = f"{stance}: {why}"
    state["stance"] = stance
    return reply


serve(handle)
