"""E2 dynamic work distribution (stdlib; shared by the independent-worker coordinator and the Ray driver).

Work = units of UNIT inputs (shuffled once with a fixed seed so every unit mixes lengths). A lease is a run of units
from the queue head, sized from the node's measured throughput so that it takes about `target_s`:

  tokens(lease) ~= rate[node] * target_s                 rate = tokens/s, EWMA over the node's finished leases
  tail: when the queue would empty sooner than target_s at the current aggregate rate, each node gets its
        proportional share  rate[node] * R / sum(rate)  of the remaining tokens R; a share below half a unit goes to
        nobody but the fastest live node (slow nodes stop instead of becoming the straggler).
  speculation: with the queue empty, an idle node re-runs an in-flight lease of a slower node when its own expected
        time is < 1/spec_factor of that lease's expected remaining time. The first verified result wins.
A failed lease (worker died, timeout, bad collection) returns its unfinished units to the queue head.
"""
from __future__ import annotations

import random
from collections import deque

UNIT = 20


def make_units(n_inputs: int, tokens: list[int], seed: int = 20261129, unit: int = UNIT) -> list[dict]:
    order = list(range(n_inputs))
    random.Random(seed).shuffle(order)
    units = []
    for u, i in enumerate(range(0, n_inputs, unit)):
        idx = sorted(order[i:i + unit])
        units.append({"uid": u, "idx": idx, "tokens": sum(tokens[j] for j in idx)})
    return units


class Scheduler:
    def __init__(self, units: list[dict], prior: dict[str, float], target_s: float = 120.0, alpha: float = 0.5,
                 spec_factor: float = 1.5, speculate: bool = True):
        self.units = {u["uid"]: u for u in units}
        self.queue = deque(u["uid"] for u in units)
        self.done: dict[int, str] = {}            # uid -> lease id that produced it
        self.inflight: dict[str, dict] = {}       # lid -> lease
        self.rate = dict(prior)
        self.alive: set[str] = set()
        self.target_s, self.alpha, self.spec_factor, self.speculate = target_s, alpha, spec_factor, speculate
        self.n_lease = 0
        self.history: list[dict] = []             # rate updates

    # ------------------------------------------------------------ helpers
    def remaining_tokens(self) -> int:
        return sum(self.units[u]["tokens"] for u in self.queue)

    def agg_rate(self) -> float:
        return sum(self.rate[n] for n in self.alive) or 1.0

    def fastest(self) -> str | None:
        return max(self.alive, key=lambda n: self.rate[n]) if self.alive else None

    def finished(self) -> bool:
        return len(self.done) == len(self.units)

    def mark_done(self, uids):
        for u in uids:
            self.done.setdefault(u, "resume")
        self.queue = deque(u for u in self.queue if u not in self.done)

    def _new(self, node, uids, now, dup_of=None) -> dict:
        self.n_lease += 1
        lid = f"L{self.n_lease:04d}-{node}"
        toks = sum(self.units[u]["tokens"] for u in uids)
        lease = {"lid": lid, "node": node, "uids": list(uids), "idx": [i for u in uids for i in self.units[u]["idx"]],
                 "tokens": toks, "t_assign": now, "expect_s": toks / max(self.rate[node], 1e-6), "dup_of": dup_of}
        self.inflight[lid] = lease
        return lease

    # ------------------------------------------------------------ API
    def next_lease(self, node: str, now: float) -> dict | None:
        if self.queue:
            R, S = self.remaining_tokens(), self.agg_rate()
            want = self.rate[node] * self.target_s
            if R / S < self.target_s:                          # tail: proportional share of what is left
                want = self.rate[node] * R / S
                head = self.units[self.queue[0]]["tokens"]
                if want < 0.5 * head and node != self.fastest():
                    return None
            uids, toks = [], 0
            while self.queue and (not uids or toks < want):
                u = self.queue.popleft(); uids.append(u); toks += self.units[u]["tokens"]
            return self._new(node, uids, now)
        if not self.speculate:
            return None
        best, best_gain = None, 0.0
        for l in self.inflight.values():
            if l["node"] == node or l.get("dup_of") or any(x.get("dup_of") == l["lid"] for x in self.inflight.values()):
                continue
            if self.rate[node] <= self.rate[l["node"]]:
                continue
            left = max(0.0, l["expect_s"] - (now - l["t_assign"]))
            mine = l["tokens"] / self.rate[node]
            if left > self.spec_factor * mine and left - mine > best_gain:
                best, best_gain = l, left - mine
        if best is None:
            return None
        return self._new(node, [u for u in best["uids"] if u not in self.done], now, dup_of=best["lid"])

    def complete(self, lid: str, wall_s: float) -> dict:
        """Worker finished computing the lease: update the node rate. Returns the lease."""
        l = self.inflight[lid]
        if wall_s > 0:
            r = l["tokens"] / wall_s
            n = l["node"]
            self.rate[n] = r if not self.history or all(h["node"] != n for h in self.history) else \
                self.alpha * r + (1 - self.alpha) * self.rate[n]
            self.history.append({"node": n, "lid": lid, "tok_s": round(r, 2), "ewma": round(self.rate[n], 2)})
        return l

    def accept(self, lid: str) -> list[int]:
        """Lease output verified at Parrot: its units are done. Returns the units this lease newly completed."""
        l = self.inflight.pop(lid)
        new = [u for u in l["uids"] if u not in self.done]
        for u in new:
            self.done[u] = lid
        self.queue = deque(u for u in self.queue if u not in self.done)
        return new

    def fail(self, lid: str) -> list[int]:
        """Lease lost: put its unfinished units back at the queue head (unless a duplicate is still running)."""
        l = self.inflight.pop(lid, None)
        if not l:
            return []
        running = {u for x in self.inflight.values() for u in x["uids"]}
        back = [u for u in l["uids"] if u not in self.done and u not in running and u not in self.queue]
        self.queue.extendleft(reversed(back))
        return back

    def leases_of(self, node: str) -> list[str]:
        return [lid for lid, l in self.inflight.items() if l["node"] == node]

    def redundant(self) -> list[str]:
        """In-flight leases whose units are all done already (losing duplicates)."""
        return [lid for lid, l in self.inflight.items() if all(u in self.done for u in l["uids"])]
