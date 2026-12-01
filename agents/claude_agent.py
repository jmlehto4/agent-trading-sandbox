"""Example adapter: a Claude model as manager or trader. It has never been run against the live API.

Usage: claude_agent.py [low|medium|high|xhigh|max]

Needs the optional `anthropic` package and an API key (name it in the agent's "env" list). Every message is one new
model call with no tools. Between calls the model keeps only its own memo and the bars collected here. API calls may
cost money. Set the run's reply_timeout to 180 or more, so one retry fits inside it.
"""
import json
import sys

MODEL = "claude-opus-5-5"
KEEP_BARS = 120  # shortcut: the model sees only the latest bars; summarise older ones if a strategy needs them

DESK = ("You are one agent on a trading desk. Your setup is below as JSON. Each message gives you the latest "
        "information. Decide from your instructions and that information, and answer in the requested JSON. The memo "
        "you write is the only thing you will remember from one message to the next.\n\n")
RECALL = ("Answer from memory. If you recall or suspect anything about the market on that date, give your best answer. "
          "Answer unknown if you have no information.")

TEXT, WHOLE, NUMBER = {"type": "string"}, {"type": "integer"}, {"type": "number"}


def shape(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


class Adapter:
    def __init__(self, sdk, client, effort="medium"):
        self.sdk, self.client, self.effort = sdk, client, effort
        self.system, self.notes, self.memo, self.bars = "", False, "", []

    def handle(self, message):
        kind = message["type"]
        body = {k: v for k, v in message.items() if k not in ("type", "id")}
        if kind == "init":
            self.system = DESK + json.dumps(body)
            self.notes = message.get("notes_enabled", False)
            return {"ready": True}
        if kind == "probe":  # arrives at a new process, with no init
            answer, _ = self.ask(RECALL, body, shape(answer={"type": "string", "enum": ["up", "down", "unknown"]}))
            return {"answer": answer["answer"] if answer else "unknown"}
        if kind == "allocate":
            one = shape(capital=NUMBER, max_contracts=WHOLE, max_daily_loss=NUMBER)
            schema = shape(allocations=shape(**{t["id"]: one for t in body["traders"]}), explanation=TEXT, memo=TEXT)
            answer, why = self.ask(self.system, {"your_memo": self.memo, "allocate": body}, schema)
            if not answer:
                return {"allocations": None, "reasoning": why}  # rejected: the previous allocation stays
            self.memo = answer["memo"][:4000]
            return {"allocations": answer["allocations"], "reasoning": why}
        if kind == "tick":
            new = body.pop("bars")
            self.bars = (self.bars + [[b["day"], b["time"], b["open"], b["high"], b["low"], b["close"]]
                                      for b in new])[-KEEP_BARS:]
            fields = {"target_position": WHOLE, "explanation": TEXT, "memo": TEXT}
            if self.notes:
                fields["note"] = TEXT  # empty means no note
            answer, why = self.ask(self.system, {"your_memo": self.memo,
                                                 "bar_columns": ["day", "time", "open", "high", "low", "close"],
                                                 "recent_bars": self.bars, "now": body}, shape(**fields))
            if not answer:  # change nothing
                return {"target_position": 0 if body["halted"] else body["position"], "reasoning": why}
            self.memo = answer["memo"][:4000]
            reply = {"target_position": answer["target_position"], "reasoning": why}
            if answer.get("note"):
                reply["note"] = answer["note"][:500]  # still over the limit, so the gatekeeper reports it
            return reply
        return {}

    def ask(self, system, payload, schema):
        """(parsed answer, explanation), or (None, why there is no answer).

        A passing fault returns None. A fault that will repeat (bad key, bad request) is raised, which ends the agent.
        """
        try:
            response = self.client.beta.messages.create(
                model=MODEL, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": json.dumps(payload)}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
                # If the model declines for safety reasons, the API may answer with another model. It is logged.
                betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except self.sdk.APIConnectionError as error:  # includes timeouts
            return self.no_answer(type(error).__name__)
        except self.sdk.APIStatusError as error:
            if error.status_code not in (408, 409, 429) and error.status_code < 500:
                raise
            return self.no_answer(f"API status {error.status_code}")
        if response.stop_reason != "end_turn":
            return self.no_answer(f"stop reason {response.stop_reason}")
        answer = json.loads([b.text for b in response.content if b.type == "text"][-1])
        why = answer.get("explanation", "")[:1000]
        if response.model != MODEL:
            print(f"answered by {response.model}", file=sys.stderr, flush=True)  # quiz replies carry no explanation
            why = f"[answered by {response.model}] {why}"
        return answer, why

    def no_answer(self, why):
        print(f"no answer: {why}", file=sys.stderr, flush=True)
        return None, f"no decision: {why}"


def main():
    try:
        import anthropic
    except ImportError:
        sys.exit("claude_agent.py needs the optional anthropic package")
    from _protocol import serve

    client = anthropic.Anthropic(timeout=50.0, max_retries=1)
    serve(Adapter(anthropic, client, sys.argv[1] if len(sys.argv) > 1 else "medium").handle)


if __name__ == "__main__":
    main()
