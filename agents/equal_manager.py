"""Scripted manager: splits the pool and the caps equally among the active traders."""
from _protocol import serve

caps = {}


def handle(message):
    if message["type"] == "init":
        return {"ready": True}
    traders = message["traders"]
    active = [t["id"] for t in traders if t["active"]]
    limits = message["caps"]
    allocations = {}
    for t in traders:
        share = len(active) if t["id"] in active else 0
        capital = int(max(message["pool"], 0) / share) if share else 0
        allocations[t["id"]] = {
            "capital": capital,
            "max_contracts": min(int(capital // limits["margin_per_contract"]),
                                 limits["max_total_contracts"] // share) if share else 0,
            "max_daily_loss": min(capital, int(limits["max_total_daily_loss"] / share)) if share else 0,
        }
    return {"allocations": allocations}


serve(handle)
