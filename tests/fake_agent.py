"""Misbehaving and scripted agents for the tests. Usage: fake_agent.py MODE [ARG]."""
import json
import os
import sys
import time

mode = sys.argv[1]
arg = json.loads(sys.argv[2]) if len(sys.argv) > 2 else None
ticks = 0


def send(reply):
    print(json.dumps(reply), flush=True)


for line in sys.stdin:
    message = json.loads(line)
    kind, reply = message["type"], {"id": message["id"]}
    if kind == "end":
        break
    if kind == "init":
        send(reply | {"ready": True})
        continue
    if kind == "probe" and mode == "knows-n":  # right for the first `correct` questions, wrong after
        if message["id"] > arg.get("answers", 20):
            sys.exit(1)
        truth = arg["truth"][message["date"]]
        right = message["id"] <= arg["correct"]
        send(reply | {"answer": truth if right else {"up": "down", "down": "up"}[truth]})
        continue
    if kind == "probe":
        send(reply | {"answer": "unknown" if mode == "unknown" else arg.get(message["date"], "unknown")})
        continue
    if kind == "allocate":
        if mode == "allocate":
            send(reply | {"allocations": arg})
        elif mode == "crash-second" and message["day"] > 1:
            sys.exit(1)
        else:
            share = len(message["traders"])
            send(reply | {"allocations": {t["id"]: {"capital": 1000, "max_contracts": 1, "max_daily_loss": 500 / share}
                                          for t in message["traders"]}})
        continue
    ticks += 1
    if mode == "escape":  # a child outside the process group keeps the pipes open, and no reply comes
        if os.fork() == 0:
            os.setsid()
            time.sleep(6)
            os._exit(0)
        time.sleep(60)
    reply["target_position"] = 0
    if mode == "script":  # target for each tick; the last one repeats
        reply["target_position"] = arg[min(ticks, len(arg)) - 1]
    elif mode == "notes":
        reply["note"] = f"{arg} step {ticks}"
    elif mode == "look":
        reply["reasoning"] = json.dumps({"env": sorted(os.environ), "files": os.listdir(".")})
    elif ticks == 1:
        reply["target_position"] = 1  # failing agents take a position first, so the flattening can be checked
    elif mode == "timeout":
        time.sleep(60)
    elif mode == "crash":
        sys.exit(1)
    elif mode == "garbage":
        print("not json", flush=True)
        continue
    elif mode == "wrong-id":
        reply["id"] += 1
    elif mode == "huge":
        reply["reasoning"] = "x" * 70000
    elif mode == "boolean":
        reply["target_position"] = True
    elif mode == "nan":
        print('{"id": %d, "target_position": 0, "x": NaN}' % message["id"], flush=True)
        continue
    elif mode == "overflow":
        print('{"id": %d, "target_position": 0, "x": 1e999}' % message["id"], flush=True)
        continue
    elif mode == "partial":
        sys.stdout.write('{"id": ')
        sys.stdout.flush()
        sys.exit(0)
    send(reply)
