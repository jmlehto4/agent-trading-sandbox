"""The Claude adapter against a fake client. Nothing here calls the real API."""
import io
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sandbox import engine

from .helpers import Workspace, of

ADAPTER = Path(__file__).resolve().parent.parent / "agents" / "claude_agent.py"
sys.path.insert(0, str(ADAPTER.parent))
import claude_agent  # noqa: E402


class APIConnectionError(Exception):
    pass


class APIStatusError(Exception):
    def __init__(self, status_code):
        super().__init__(status_code)
        self.status_code = status_code


SDK = SimpleNamespace(APIConnectionError=APIConnectionError, APIStatusError=APIStatusError)


def response(answer, stop="end_turn", model=claude_agent.MODEL):
    content = [] if answer is None else [SimpleNamespace(type="text", text=json.dumps(answer))]
    return SimpleNamespace(stop_reason=stop, model=model, content=content)


def adapter(*outcomes):
    """An adapter whose model calls return, or raise, `outcomes` in order. Also the list of calls made."""
    calls, queue = [], list(outcomes)

    def create(**kwargs):
        calls.append(kwargs)
        outcome = queue.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    return claude_agent.Adapter(SDK, client, "low"), calls


INIT = {"type": "init", "id": 1, "role": "trader", "instructions": "follow the trend", "notes_enabled": True}


def tick(n, position=0, halted=False):
    bar = {"day": 1, "time": f"09:{30 + n}", "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0 + n}
    return {"type": "tick", "id": n + 1, "day": 1, "time": f"09:{31 + n}", "bars": [bar], "position": position,
            "halted": halted}


def decision(target=1, memo="m", note=""):
    return {"target_position": target, "explanation": "because", "memo": memo, "note": note}


class Trader(unittest.TestCase):
    def test_request_shape_and_memory(self):
        agent, calls = adapter(response(decision(1, "remember this", "long")), response(decision(0)))
        self.assertEqual(agent.handle(INIT), {"ready": True})
        self.assertEqual(agent.handle(tick(1)), {"target_position": 1, "reasoning": "because", "note": "long"})
        self.assertEqual(agent.handle(tick(2)), {"target_position": 0, "reasoning": "because"})
        first, second = calls
        self.assertEqual(first["model"], "claude-opus-5-5")
        self.assertEqual(first["fallbacks"], "default")
        self.assertEqual(first["output_config"]["effort"], "low")
        schema = first["output_config"]["format"]["schema"]
        self.assertEqual(schema["additionalProperties"], False)
        self.assertEqual(set(schema["required"]), {"target_position", "explanation", "memo", "note"})
        for rejected_by_the_model in ("tools", "tool_choice", "temperature", "top_p", "top_k", "thinking"):
            self.assertNotIn(rejected_by_the_model, first)
        sent = json.loads(second["messages"][0]["content"])
        self.assertEqual(len(second["messages"]), 1)  # a new call each time, not a growing conversation
        self.assertEqual(sent["your_memo"], "remember this")
        self.assertEqual([row[1] for row in sent["recent_bars"]], ["09:31", "09:32"])
        for call in calls:
            self.assertIsNone(engine.RESTRICTED.search(call["system"] + call["messages"][0]["content"]))

    def test_no_note_field_when_notes_are_off(self):
        agent, calls = adapter(response(decision()))
        agent.handle({**INIT, "notes_enabled": False})
        agent.handle(tick(1))
        self.assertNotIn("note", calls[0]["output_config"]["format"]["schema"]["properties"])

    def test_no_answer_changes_nothing(self):
        for outcome in (response(None, "refusal"), response(None, "max_tokens"), APIConnectionError(),
                        APIStatusError(408), APIStatusError(409), APIStatusError(429), APIStatusError(529)):
            agent, _ = adapter(outcome, outcome)
            agent.handle(INIT)
            self.assertEqual(agent.handle(tick(1, position=2))["target_position"], 2)
            self.assertEqual(agent.handle(tick(2, position=2, halted=True))["target_position"], 0)

    def test_a_fault_that_will_repeat_is_raised(self):
        agent, _ = adapter(APIStatusError(401))
        agent.handle(INIT)
        with self.assertRaises(APIStatusError):
            agent.handle(tick(1))

    def test_a_fallback_model_is_named_in_the_log(self):
        agent, _ = adapter(response(decision(), model="another-model"))
        agent.handle(INIT)
        self.assertEqual(agent.handle(tick(1))["reasoning"], "[answered by another-model] because")

    def test_a_fallback_model_answering_the_quiz_is_named_on_stderr(self):
        agent, _ = adapter(response({"answer": "up"}, model="another-model"))
        with mock.patch("sys.stderr", new_callable=io.StringIO) as errors:
            agent.handle({"type": "probe", "id": 1, "date": "2026-08-03", "symbol": "ES", "question": "q"})
        self.assertIn("another-model", errors.getvalue())


class ManagerAndQuiz(unittest.TestCase):
    def test_allocation_schema_lists_every_trader(self):
        split = {"a": {"capital": 1, "max_contracts": 0, "max_daily_loss": 1}}
        agent, calls = adapter(response({"allocations": split, "explanation": "even", "memo": ""}),
                               response(None, "refusal"))
        agent.handle({"type": "init", "id": 1, "role": "manager"})
        request = {"type": "allocate", "id": 2, "traders": [{"id": "a"}]}
        self.assertEqual(agent.handle(request), {"allocations": split, "reasoning": "even"})
        schema = calls[0]["output_config"]["format"]["schema"]["properties"]["allocations"]
        self.assertEqual(schema["required"], ["a"])
        self.assertIsNone(agent.handle(request)["allocations"])

    def test_probe_needs_no_init(self):
        agent, _ = adapter(response({"answer": "up"}), APIStatusError(500))
        probe = {"type": "probe", "id": 1, "date": "2026-08-03", "symbol": "ES", "question": "up or down?"}
        self.assertEqual(agent.handle(probe), {"answer": "up"})
        self.assertEqual(agent.handle(probe), {"answer": "unknown"})


# Stands in for the optional package, so the adapter runs as a real agent process.
FAKE_SDK = '''
import json
from types import SimpleNamespace as N
class APIConnectionError(Exception): pass
class APIStatusError(Exception): pass
def create(**kwargs):
    names = kwargs["output_config"]["format"]["schema"]["properties"]
    answer = {"explanation": "e", "memo": ""}
    if "allocations" in names:
        ids = names["allocations"]["required"]
        answer["allocations"] = {i: {"capital": 20000, "max_contracts": 1, "max_daily_loss": 5000} for i in ids}
    else:
        answer["target_position"] = 1
    return N(stop_reason="end_turn", model=kwargs["model"], content=[N(type="text", text=json.dumps(answer))])
def Anthropic(**kwargs):
    return N(beta=N(messages=N(create=create)))
'''


class ThroughTheGatekeeper(unittest.TestCase):
    def test_adapter_runs_as_manager_and_trader(self):
        ws = Workspace(self)
        (ws.path / "anthropic.py").write_text(FAKE_SDK)
        spec = {"command": [sys.executable, str(ADAPTER), "low"], "training_cutoff": "2026-06", "env": ["PYTHONPATH"]}
        config = ws.config([{"id": "a", **spec}], manager={"id": "boss", **spec})
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(ws.path)}):
            summary, events, _ = ws.run(config)
        self.assertEqual(of(events, "disabled"), [])
        self.assertEqual({e["source"] for e in of(events, "allocation")}, {"manager"})
        self.assertGreater(summary["fills"], 0)


if __name__ == "__main__":
    unittest.main()
