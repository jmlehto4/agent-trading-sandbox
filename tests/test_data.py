import unittest
from datetime import time

from sandbox.data import load_bars, parse_minute, sessions, synthetic_bars

from .helpers import NY, Workspace, minutes

OPEN, CLOSE = time(9, 30), time(16, 0)


class DataTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(self)

    def load(self, text, label="open"):
        path = self.ws.path / "x.csv"
        path.write_text("timestamp,open,high,low,close\n" + text)
        return load_bars(path, label)

    def test_five_minute_and_off_minute_and_duplicate_bars_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "1-minute"):
            self.load("2026-07-01T13:30:00Z,1,1,1,1\n2026-07-01T13:35:00Z,1,1,1,1\n")
        for stamp in ("2026-07-01T13:30:30Z", "2026-07-01T13:30:00.000000001Z"):
            with self.assertRaisesRegex(ValueError, "whole minute"):
                parse_minute(stamp)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.load("2026-07-01T13:30:00Z,1,1,1,1\n" * 2)

    def test_bad_prices_and_missing_label_are_rejected(self):
        good = "2026-07-01T13:31:00Z,1,1,1,1\n"
        for row in ("2026-07-01T13:30:00Z,nan,1,1,1", "2026-07-01T13:30:00Z,2,1,1,1",
                    "2026-07-01T13:30:00Z,5000000000000,5000000000000,5000000000000,5000000000000"):
            with self.assertRaises(ValueError):
                self.load(row + "\n" + good)
        with self.assertRaisesRegex(ValueError, "bar_label"):
            self.load(good, None)

    def test_close_labelled_bars_open_one_minute_earlier(self):
        text = "2026-07-01T13:31:00Z,1,1,1,1\n2026-07-01T13:32:00Z,1,1,1,1\n"
        self.assertEqual(self.load(text, "close")[0]["open_time"], parse_minute("2026-07-01T13:30:00Z"))

    def test_contract_change_inside_a_session_is_rejected(self):
        bars = load_bars(self.ws.csv(minutes("2026-07-01", "09:30", 4))["path"], "open")
        bars[2]["contract"] = "NQ"
        with self.assertRaisesRegex(ValueError, "two contracts"):
            sessions(bars, NY, OPEN, CLOSE)

    def test_session_stays_on_local_time_across_daylight_saving(self):
        rows = minutes("2026-03-06", "09:30", 3) + minutes("2026-03-09", "09:30", 3)
        found = sessions(load_bars(self.ws.csv(rows)["path"], "open"), NY, OPEN, CLOSE)
        self.assertEqual([s["start"].hour for s in found], [14, 13])

    def test_synthetic_data_repeats_for_a_seed(self):
        make = lambda seed: synthetic_bars(seed, 2, NY, OPEN, CLOSE)
        self.assertEqual(make(1), make(1))
        self.assertNotEqual(make(1), make(2))
        self.assertEqual(len(make(1)), 780)
