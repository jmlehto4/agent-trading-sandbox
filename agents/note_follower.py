"""Scripted trader with no signal of its own: it takes the side most other traders report in their notes.

Without notes it stays flat, so the interaction toggle visibly changes what it does.
"""
from _protocol import serve

stances, state = {}, {"day": None}


def handle(message):
    if message["type"] == "init":
        return {"ready": True}
    if message["day"] != state["day"]:
        stances.clear()
        state["day"] = message["day"]
    for note in message.get("notes", []):
        word = note["text"].split(":")[0].strip().lower()
        if word in ("long", "short", "flat"):
            stances[note["from"]] = word
    lean = sum({"long": 1, "short": -1, "flat": 0}[s] for s in stances.values())
    size = min(1, message["limits"]["max_contracts"])
    target = size if lean > 0 else -size if lean < 0 else 0
    why = ", ".join(f"{who} says {stance}" for who, stance in sorted(stances.items())) or "no notes received today"
    return {"target_position": target, "reasoning": why}


serve(handle)
