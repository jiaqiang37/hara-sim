"""离散事件内核。

时间一律用**整数微秒**（``vt_us``）。理由：浮点秒在 66.7ms（15fps）、20ms、50ms
这些周期混排时会累出 1e-15 级漂移，同一 seed 两次跑的事件顺序可能只因为浮点尾数
而互换——那就没法复现了。整数微秒让「同一场景 + 同一 seed = 逐字节相同」成立。

事件排序键 = ``(vt_us, seq)``，``seq`` 是入队单调序号。同刻事件按入队先后处理，
所以顺序完全由代码路径决定，不由 dict/set 迭代顺序决定。
"""
from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Callable

SECOND = 1_000_000
MS = 1_000

Callback = Callable[[], None]


@dataclass(order=True)
class _Event:
    vt_us: int
    seq: int
    cb: Callable[[], None] = field(compare=False)
    cancelled: bool = field(default=False, compare=False)


class Timer:
    """周期/一次性定时器。可停，可限次数。"""

    def __init__(self, engine: "Engine", period_us: int, cb: Callable[[], None],
                 start_us: int | None = None, limit: int | None = None, tag: str = ""):
        self.engine = engine
        self.period_us = period_us
        self.cb = cb
        self.tag = tag
        self.limit = limit
        self.fired = 0
        self.cancelled = False
        self.next_us = engine.now_us if start_us is None else start_us
        self._event: _Event | None = None
        self._arm()

    def _arm(self) -> None:
        if self.cancelled:
            return
        self._event = self.engine.at(self.next_us, self._fire)

    def _fire(self) -> None:
        if self.cancelled:
            return
        self.fired += 1
        self.cb()
        if self.cancelled:
            return
        if self.limit is not None and self.fired >= self.limit:
            self.cancelled = True
            return
        self.next_us += self.period_us
        self._arm()

    def cancel(self) -> None:
        self.cancelled = True
        if self._event is not None:
            self._event.cancelled = True


class Engine:
    def __init__(self, seed: int = 0):
        self.seed = seed
        self.now_us = 0
        self._queue: list[_Event] = []
        self._seq = 0
        self._timers: list[Timer] = []
        self.processed = 0
        self.stopped = False

    # ---------------------------------------------------------- 调度
    def at(self, vt_us: int, cb: Callable[[], None]) -> _Event:
        self._seq += 1
        ev = _Event(max(vt_us, self.now_us), self._seq, cb)
        heapq.heappush(self._queue, ev)
        return ev

    def after(self, delay_us: int, cb: Callable[[], None]) -> _Event:
        return self.at(self.now_us + max(0, delay_us), cb)

    def every(self, period_us: int, cb: Callable[[], None],
              start_us: int | None = None, limit: int | None = None,
              tag: str = "") -> Timer:
        t = Timer(self, period_us, cb, start_us, limit, tag)
        self._timers.append(t)
        return t

    # ---------------------------------------------------------- 运行
    def run_until(self, end_us: int) -> None:
        while self._queue and not self.stopped:
            ev = heapq.heappop(self._queue)
            if ev.cancelled:
                continue
            if ev.vt_us > end_us:
                heapq.heappush(self._queue, ev)
                break
            self.now_us = ev.vt_us
            self.processed += 1
            ev.cb()
        self.now_us = max(self.now_us, min(end_us, self.now_us) if self.stopped else end_us)

    def stop(self) -> None:
        self.stopped = True

    # ---------------------------------------------------------- 随机流
    def rng(self, stream: str) -> random.Random:
        """按名字派生独立随机流。同一 seed + 同一名字 → 同一序列，
        且流之间互不干扰（加一条噪声不会挪动故障注入的抽样）。"""
        digest = sha256(f"{self.seed}:{stream}".encode()).digest()
        return random.Random(int.from_bytes(digest[:8], "big"))


def us(ms: float) -> int:
    return int(round(ms * MS))


def ms(vt_us: int) -> float:
    return vt_us / MS
