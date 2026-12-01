import csv
import unittest
from datetime import date, timedelta

from sandbox import awareness, engine

from .helpers import Workspace, agent, minutes


def trading_days(count):
    day, found = date(2026, 3, 2), []
    while len(found) < count:
        if day.weekday() < 5:
            found.append(day.isoformat())
        day += timedelta(days=1)
    return found


class AwarenessTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(self)
        self.days = trading_days(30)
        self.truth = {d: "up" if i % 2 else "down" for i, d in enumerate(self.days)}
        rows = [r for d in self.days
                for r in minutes(d, "09:30", 10, step=1.0 if self.truth[d] == "up" else -1.0)]
        self.data = self.ws.csv(rows)

    def config(self, mode, arg=None, cutoff="2026-02", window=-3, **extra):
        return self.ws.config([agent("ai", mode, arg, cutoff=cutoff)], data=self.data, end="09:40",
                              window={"from": self.days[window]}, **extra)

    def check(self, *args, **kwargs):
        return awareness.check(engine.prepare(self.config(*args, **kwargs)))

    def test_run_inside_training_period_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "training cutoff"):
            self.check("unknown", cutoff="2026-04")

    def test_missing_or_bad_cutoff_is_rejected(self):
        for cutoff in (None, "2026", "2026-13", "soon"):
            with self.assertRaisesRegex(ValueError, "training_cutoff"):
                engine.prepare(self.config("unknown", cutoff=cutoff))

    def test_agent_that_knows_fails_and_stops_the_run(self):
        config = self.config("script-knows", self.truth)
        with self.assertRaisesRegex(ValueError, "awareness check failed"):
            self.ws.run(config)
        summary, events, out = self.ws.run(config, allow_contaminated=True)
        self.assertEqual(summary["awareness"]["result"], "failed")
        self.assertEqual(summary["awareness"]["agents"]["ai"]["correct"], 20)
        self.assertEqual(events[0]["awareness"]["result"], "failed")

    def test_fifteen_correct_fails_and_fourteen_passes(self):
        for correct, result in ((15, "failed"), (14, "passed")):
            found = self.check("knows-n", {"correct": correct, "truth": self.truth})["agents"]["ai"]
            self.assertEqual((found["correct"], found["result"]), (correct, result))

    def test_a_quiz_that_cannot_finish_is_inconclusive_even_after_fifteen_correct(self):
        arg = {"correct": 19, "answers": 19, "truth": self.truth}
        summary, _, _ = self.ws.run(self.config("knows-n", arg))
        self.assertEqual(summary["awareness"]["result"], "inconclusive")
        self.assertGreater(summary["days"], 0)

    def test_quiz_never_asks_about_days_up_to_the_cutoff(self):
        days = trading_days(60)
        truth = {d: "up" if i % 2 else "down" for i, d in enumerate(days)}
        rows = [r for d in days for r in minutes(d, "09:30", 10, step=1.0 if truth[d] == "up" else -1.0)]
        before = {d: t for d, t in truth.items() if d <= "2026-03-31"}
        config = self.ws.config([agent("ai", "script-knows", before, cutoff="2026-03")],
                                data=self.ws.csv(rows), end="09:40", window={"from": days[-3]})
        found = awareness.check(engine.prepare(config))["agents"]["ai"]
        self.assertEqual((found["asked"], found["correct"], found["unknown"]), (20, 0, 20))

    def test_quiz_never_asks_about_run_days(self):
        run_days = set(self.days[-3:])
        poisoned = {d: self.truth[d] for d in run_days}
        result = self.check("script-knows", poisoned)
        self.assertEqual(result["agents"]["ai"]["correct"], 0)

    def test_unknown_answers_are_inconclusive_and_wrong_answers_pass(self):
        self.assertEqual(self.check("unknown")["result"], "inconclusive")
        wrong = {d: "up" if t == "down" else "down" for d, t in self.truth.items()}
        self.assertEqual(self.check("script-knows", wrong)["result"], "passed")

    def test_too_few_days_is_inconclusive(self):
        result = self.check("unknown", window=5)
        self.assertEqual(result["result"], "inconclusive")
        self.assertEqual(result["agents"]["ai"]["asked"], 0)

    def test_turned_off_and_scripted_are_skipped(self):
        self.assertEqual(self.check("unknown", awareness={"enabled": False})["result"], "skipped")
        self.assertEqual(self.check("script", [0], cutoff="none")["result"], "skipped")

    def test_result_is_written_into_trades(self):
        summary, _, out = self.ws.run(self.config("script", [1], cutoff="none"))
        rows = list(csv.DictReader((out / "trades.csv").read_text().splitlines()))
        self.assertEqual({r["awareness"] for r in rows}, {"skipped"})
