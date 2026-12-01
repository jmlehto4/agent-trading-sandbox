import csv
import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta

from sandbox import RESULT_LABEL, engine
from sandbox.agents import Agent, AgentError

from .helpers import FAKE, NY, Workspace, agent, alloc, minutes, of, ticks


class Base(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(self)


class NoFutureData(Base):
    def test_no_bar_is_sent_before_it_closed_and_none_is_skipped(self):
        config = self.ws.config([agent("a"), agent("b")], end="10:30", mask=False)
        _, events, _ = self.ws.run(config)
        for name in ("a", "b"):
            seen = []
            for e in ticks(events, name):
                now = datetime.fromisoformat(e["clock"])
                for bar in e["message"]["bars"]:
                    opened = datetime.fromisoformat(f"{bar['date']}T{bar['time']}").replace(tzinfo=NY)
                    self.assertLessEqual(opened + timedelta(seconds=60), now)
                    seen.append((bar["date"], bar["time"]))
            self.assertEqual(len(seen), len(set(seen)))
            # all 60 bars of day 1 and the first 55 of day 2 (the last step is 10:25)
            self.assertEqual(len(seen), 60 + 55)

    def test_changing_later_data_changes_nothing_earlier(self):
        rows = minutes("2026-07-01", "09:30", 40, step=0.25)
        changed = [r if r[0] < "2026-07-01T09:50" else (r[0], r[1] + 20, r[1] + 90, r[1] - 90, r[1] - 33)
                   for r in rows]
        traders = [agent("a", "script", [1, -1, 2, 0, 1]), agent("b", "notes", "hello")]
        logs = []
        for n, data in enumerate((rows, changed)):
            config = self.ws.config(traders, data=self.ws.csv(data, f"{n}.csv"), end="10:10", interaction=True)
            logs.append(self.ws.run(config)[1])
        cut = "2026-07-01T13:50:00+00:00"
        before = lambda log: [e for e in log if e["type"] != "run_start" and
                              (e["clock"] < cut or e["clock"] == cut and e["type"] in ("send", "recv"))]
        self.assertGreater(len(before(logs[0])), 20)
        self.assertEqual(before(logs[0]), before(logs[1]))
        self.assertNotEqual(logs[0], logs[1])


class Fills(Base):
    def test_fill_at_first_open_in_window_with_costs_else_expire(self):
        rows = minutes("2026-07-01", "09:30", 20, step=1.0, skip=[f"09:{m}" for m in range(40, 45)])
        config = self.ws.config([agent("a", "script", [1, 2, 0])], data=self.ws.csv(rows), mask=False)
        summary, events, out = self.ws.run(config)
        fills = of(events, "fill")
        # 09:35 open is 105, bought one tick higher; 09:40 order finds no bar; 09:45 open is 115, sold one tick lower
        self.assertEqual([(f["local"][-5:], f["side"], f["price"]) for f in fills],
                         [("09:35", "buy", 105.25), ("09:45", "sell", 114.75)])
        self.assertEqual(summary["traders"]["a"]["expired_orders"], 1)
        self.assertEqual(summary["net_result"], (114.75 - 105.25) * 50 - 5.0)
        self.assertIn("expired", ticks(events, "a")[2]["message"]["notices"][0])
        rows = list(csv.DictReader((out / "trades.csv").read_text().splitlines()))
        self.assertEqual({r["label"] for r in rows}, {RESULT_LABEL})
        self.assertAlmostEqual(sum(float(r["pnl"]) for r in rows), summary["net_result"])

    def test_a_missing_first_minute_fills_at_the_next_open_in_the_window(self):
        rows = minutes("2026-07-01", "09:30", 12, step=1.0, skip=["09:35"])
        config = self.ws.config([agent("a", "script", [1])], data=self.ws.csv(rows), mask=False, end="09:40")
        first = of(self.ws.run(config)[1], "fill")[0]
        self.assertEqual((first["local"][-5:], first["price"]), ("09:36", 106.25))

    def test_open_position_closes_at_last_reached_close_at_session_end(self):
        rows = minutes("2026-07-01", "09:30", 17, step=1.0)  # the last bar opens 09:46 and closes at 116.25
        config = self.ws.config([agent("a", "script", [1])], data=self.ws.csv(rows), mask=False)
        _, events, _ = self.ws.run(config)
        last = of(events, "fill")[-1]
        self.assertEqual((last["reason"], last["price"], last["position"], last["local"][-5:]),
                         ("session_end", 116.0, 0, "09:50"))


class Limits(Base):
    def test_allocation_rules(self):
        funds = {"margin_per_contract": 100, "max_total_contracts": 3, "max_total_daily_loss": 90}
        ok = alloc("a", "b", contracts=1, loss=40, capital=500)
        self.assertIsNone(engine.check_allocation(ok, ["a", "b"], 1000, funds))
        for change in ({"capital": 600}, {"max_contracts": 3}, {"max_daily_loss": 60}, {"capital": -1},
                       {"max_contracts": True}, {"max_contracts": 1.5}, {"capital": 10**400}):
            bad = {**ok, "a": ok["a"] | change}
            self.assertIsNotNone(engine.check_allocation(bad, ["a", "b"], 1000, funds), change)
        self.assertIsNotNone(engine.check_allocation({"a": ok["a"]}, ["a", "b"], 1000, funds))
        self.assertIsNotNone(engine.check_allocation(alloc("a", contracts=2, loss=1, capital=150), ["a"], 1000, funds))
        self.assertIsNotNone(engine.check_allocation(alloc("a", contracts=0, loss=50, capital=40), ["a"], 1000, funds))
        for pool in (-50, 0, 100, 777.77):
            for n in (1, 2, 3, 7):
                ids = [str(i) for i in range(n)]
                self.assertIsNone(engine.check_allocation(engine.equal_split(ids, pool, funds), ids, pool, funds))

    def test_invalid_manager_allocation_is_replaced(self):
        config = self.ws.config([agent("a")], manager=agent("boss", "allocate", alloc("a", capital=10**9)))
        summary, events, _ = self.ws.run(config)
        self.assertEqual(summary["manager"]["rejected_allocations"], 2)
        self.assertEqual({e["source"] for e in of(events, "allocation")}, {"equal_split", "previous"})

    def test_oversized_target_is_rejected_not_trimmed(self):
        config = self.ws.config([agent("a", "script", [3, 0])])
        summary, events, _ = self.ws.run(config)
        self.assertEqual(of(events, "fill"), [])
        self.assertGreaterEqual(summary["traders"]["a"]["rejected_targets"], 1)
        self.assertIn("rejected", ticks(events, "a")[1]["message"]["notices"][0])

    def test_daily_loss_halts_flattens_and_reports_overshoot(self):
        rows = minutes("2026-07-01", "09:30", 20, step=-1.0)
        config = self.ws.config([agent("a", "script", [1])], data=self.ws.csv(rows), mask=False,
                                manager=agent("boss", "allocate", alloc("a", loss=100)))
        summary, events, _ = self.ws.run(config)
        halt, fills = of(events, "halt")[0], of(events, "fill")
        self.assertEqual(len(fills), 2)  # in once, out once, never back in
        self.assertEqual(fills[1]["reason"], "loss_limit")
        self.assertEqual(fills[1]["clock"], halt["clock"])  # the first open after the breaching close
        self.assertGreater(summary["traders"]["a"]["largest_limit_overshoot"], 0)
        self.assertGreater(summary["traders"]["a"]["rejected_targets"], 0)


    def test_the_halt_lifts_the_next_day(self):
        rows = minutes("2026-07-01", "09:30", 20, step=-1.0) + minutes("2026-07-02", "09:30", 20)
        config = self.ws.config([agent("a", "script", [1])], data=self.ws.csv(rows), mask=False,
                                manager=agent("boss", "allocate", alloc("a", loss=100)))
        _, events, _ = self.ws.run(config)
        second = [e["message"] for e in ticks(events, "a") if e["message"]["day"] == 2]
        self.assertFalse(second[0]["halted"])
        self.assertTrue(any(f["local"].startswith("2026-07-02") and f["reason"] == "order"
                            for f in of(events, "fill")))


class Notes(Base):
    def test_off_delivers_nothing(self):
        config = self.ws.config([agent("a", "notes", "from-a"), agent("b")], interaction=False)
        _, events, _ = self.ws.run(config)
        for e in of(events, "send"):
            self.assertNotIn("notes", e["message"])
            self.assertNotIn("from-a", json.dumps(e["message"]))
            if e["agent"] != "boss" and e["message"]["type"] == "init":
                self.assertFalse(e["message"]["notes_enabled"])
                self.assertNotIn("other traders", json.dumps(e["message"]))

    def test_on_delivers_to_others_exactly_one_step_later(self):
        config = self.ws.config([agent("a", "notes", "from-a"), agent("b", "notes", "from-b")], interaction=True)
        _, events, _ = self.ws.run(config)
        received = [[n["text"] for n in e["message"]["notes"]] for e in ticks(events, "b")]
        self.assertEqual(received, [[]] + [[f"from-a step {n}"] for n in range(1, len(received))])
        self.assertTrue(all(n["from"] == "a" for e in ticks(events, "b") for n in e["message"]["notes"]))

    def test_long_or_revealing_notes_are_dropped(self):
        for text in ("x" * 300, "this is a backtest"):
            config = self.ws.config([agent("a", "notes", text), agent("b")], interaction=True)
            _, events, _ = self.ws.run(config)
            self.assertTrue(of(events, "note_dropped"))
            self.assertTrue(all(e["message"]["notes"] == [] for e in ticks(events, "b")))


class Failures(Base):
    def test_each_failure_disables_that_agent_only_and_flattens_it(self):
        for mode in ("timeout", "crash", "garbage", "wrong-id", "huge", "boolean", "nan", "overflow", "partial"):
            with self.subTest(mode):
                config = self.ws.config([agent("bad", mode), agent("good", "script", [1])], reply_timeout=1.5)
                summary, events, _ = self.ws.run(config)
                self.assertTrue(summary["traders"]["bad"]["disabled"])
                self.assertIsNone(summary["traders"]["good"]["disabled"])
                self.assertEqual(len(ticks(events, "bad")), 2)
                self.assertEqual(len(ticks(events, "good")), 6)
                mine = [f for f in of(events, "fill") if f["trader"] == "bad"]
                self.assertEqual([f["reason"] for f in mine], ["order", "agent_disabled"])
                self.assertEqual(mine[-1]["position"], 0)

    def test_failed_manager_keeps_last_allocation(self):
        config = self.ws.config([agent("a")], manager=agent("boss", "crash-second"))
        summary, events, _ = self.ws.run(config)
        self.assertTrue(summary["manager"]["disabled"])
        first, second = of(events, "allocation")
        self.assertEqual((second["source"], second["allocations"]), ("previous", first["allocations"]))

    def test_request_ids_say_nothing_about_other_agents(self):
        config = self.ws.config([agent("a"), agent("b"), agent("c")])
        _, events, _ = self.ws.run(config)
        for name in ("boss", "a", "b", "c"):
            ids = [e["message"]["id"] for e in of(events, "send") if e["agent"] == name]
            self.assertEqual(ids, list(range(1, len(ids) + 1)), name)

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_child_holding_the_pipes_cannot_stall_the_run(self):
        started = time.monotonic()
        process = Agent([sys.executable, FAKE, "escape"], timeout=0.5)
        with self.assertRaises(AgentError):
            process.request({"type": "tick", "id": 1})
        self.assertLess(time.monotonic() - started, 4)

    def test_agent_gets_empty_directory_and_only_named_variables(self):
        os.environ["SHOWN_VALUE"], os.environ["HIDDEN_VALUE"] = "1", "2"
        self.addCleanup(os.environ.pop, "SHOWN_VALUE")
        self.addCleanup(os.environ.pop, "HIDDEN_VALUE")
        config = self.ws.config([agent("a", "look", env=["SHOWN_VALUE"])])
        _, events, _ = self.ws.run(config)
        seen = json.loads(next(e for e in of(events, "recv") if "reasoning" in e["message"])["message"]["reasoning"])
        self.assertEqual(seen["files"], [])
        added_by_the_system = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
        self.assertEqual(set(seen["env"]) - added_by_the_system, {"SHOWN_VALUE"})


class Masking(Base):
    def run_with(self, mask):
        rows = minutes("2026-07-01", "09:30", 20, price=5000.0, step=0.25)
        rows += minutes("2026-07-02", "09:30", 20, price=5010.0)
        config = self.ws.config([agent("a", "script", [1])], data=self.ws.csv(rows), mask=mask)
        _, events, _ = self.ws.run(config)
        return rows, events, json.dumps([e["message"] for e in of(events, "send")])

    def test_masked_messages_hide_date_symbol_volume_and_price(self):
        rows, events, text = self.run_with(True)
        for secret in ("2026", "07-01", '"ES"', "volume", "987654"):
            self.assertNotIn(secret, text)
        real = {r[0][11:16]: r[1:] for r in rows if r[0] < "2026-07-02"}
        offsets = {b[name] - real[b["time"]][n] for e in ticks(events, "a")
                   for b in e["message"]["bars"] if b["day"] == 1
                   for n, name in enumerate(("open", "high", "low", "close"))}
        self.assertEqual(len(offsets), 1)
        offset = offsets.pop()
        self.assertGreater(offset, 0)
        entry = next(e["message"]["entry_price"] for e in ticks(events, "a") if e["message"]["position"])
        self.assertEqual(entry - offset, of(events, "fill")[0]["price"])

    def test_unmasked_messages_show_date_and_symbol(self):
        text = self.run_with(False)[2]
        self.assertIn("2026-07-01", text)
        self.assertIn('"ES"', text)

    def test_no_message_mentions_the_environment(self):
        for mask in (True, False):
            self.assertIsNone(engine.RESTRICTED.search(self.run_with(mask)[2]))

    def test_config_text_shown_to_agents_may_not_mention_it_either(self):
        with self.assertRaisesRegex(ValueError, "must not mention"):
            engine.prepare(self.ws.config([agent("a", strategy="You are in a simulation.")]))
