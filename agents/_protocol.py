"""The whole agent side of the protocol: read a JSON line, write a JSON line with the same id."""
import json
import sys


def serve(handle):
    """Call `handle(message)` for every message; its dict is sent back with the message's id."""
    for line in sys.stdin:
        message = json.loads(line)
        if message["type"] == "end":
            return
        reply = handle(message)
        print(json.dumps({**reply, "id": message["id"]}), flush=True)
