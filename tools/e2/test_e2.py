#!/usr/bin/env python3
"""E2 scheduler tests (stdlib, simulated clock): every unit done exactly once, proportional tail, failure requeue,
speculation only toward faster nodes, resume marking."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from e2_sched import Scheduler, make_units  # noqa: E402


def simulate(rates, n=2000, fail_at=None, speculate=True, target_s=120):
    toks = [50 + (i * 37) % 900 for i in range(n)]
    units = make_units(n, toks)
    s = Scheduler(units, {k: v * 0.8 for k, v in rates.items()}, target_s=target_s, speculate=speculate)
    s.alive = set(rates)
    now, busy, events, failed = 0.0, {}, [], False
    while not s.finished():
        for k in sorted(s.alive):
            if k not in busy:
                l = s.next_lease(k, now)
                if l:
                    busy[k] = (l, now + l["tokens"] / rates[k])
        if not busy:
            raise AssertionError("stalled")
        k, (l, t) = min(busy.items(), key=lambda kv: kv[1][1])
        now = t; del busy[k]
        if fail_at and not failed and k == fail_at and len(s.done) > len(units) // 3:
            failed = True; s.fail(l["lid"]); events.append(("fail", now)); continue
        if l["lid"] in s.inflight:
            s.complete(l["lid"], l["tokens"] / rates[k]); s.accept(l["lid"])
    return s, now, units, events


class T(unittest.TestCase):
    def test_units_cover_inputs_once(self):
        u = make_units(1003, [1] * 1003)
        idx = sorted(i for x in u for i in x["idx"])
        self.assertEqual(idx, list(range(1003)))

    def test_all_done_and_tail_short(self):
        rates = {"parrot": 740, "darek": 250, "marek": 167}
        s, t, units, _ = simulate(rates)
        tot = sum(u["tokens"] for u in units)
        ideal = tot / sum(rates.values())
        self.assertTrue(s.finished())
        self.assertLess(t, ideal * 1.12, (t, ideal))
        self.assertEqual(set(s.done), {u["uid"] for u in units})

    def test_failure_requeue(self):
        rates = {"parrot": 740, "marek": 167}
        s, t, units, ev = simulate(rates, fail_at="marek")
        self.assertTrue(ev and s.finished())
        self.assertEqual(len(s.done), len(units))

    def test_single_node(self):
        s, t, units, _ = simulate({"parrot": 740}, n=300)
        self.assertTrue(s.finished())

    def test_speculation_only_to_faster(self):
        units = make_units(800, [100] * 800)          # 40 units x 2,000 tokens
        s = Scheduler(units, {"fast": 1000.0, "slow": 10.0}, target_s=50)
        s.alive = {"fast", "slow"}
        l_slow = s.next_lease("slow", 0.0)
        self.assertIsNotNone(l_slow)
        while s.queue:
            l = s.next_lease("fast", 0.0); s.complete(l["lid"], 1.0); s.accept(l["lid"])
        d = s.next_lease("fast", 1.0)
        self.assertIsNotNone(d); self.assertEqual(d["dup_of"], l_slow["lid"])
        self.assertIsNone(s.next_lease("slow", 1.0))
        s.complete(d["lid"], 1.0); self.assertTrue(s.accept(d["lid"]))
        self.assertTrue(s.finished())
        self.assertEqual(s.redundant(), [l_slow["lid"]])

    def test_tail_slow_node_stops(self):
        units = make_units(40, [100] * 40)
        s = Scheduler(units, {"fast": 1000.0, "slow": 10.0}, target_s=1000)
        s.alive = {"fast", "slow"}
        self.assertIsNone(s.next_lease("slow", 0.0))     # its share of the remaining work is below half a unit
        self.assertIsNotNone(s.next_lease("fast", 0.0))

    def test_resume_mark_done(self):
        units = make_units(100, [10] * 100)
        s = Scheduler(units, {"p": 100.0})
        s.mark_done([0, 1, 2])
        self.assertEqual(len(s.queue), len(units) - 3)


if __name__ == "__main__":
    unittest.main(verbosity=1)
