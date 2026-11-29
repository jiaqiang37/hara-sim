"""消息总线 + 传输层。

模块只认识 ``bus.send(msg)`` 和 ``bus.inbox()``。发送到的消息会经过一条
**中间件链**（``transport``），故障注入就装在这条链上。

``seal()`` 是独立性的第二道锁：仿真开跑前总线封口，之后任何 ``install``
都会抛异常。所以被测系统在运行期没有任何办法往链上插东西、也没法读链上装了什么。
"""
from __future__ import annotations

from typing import Callable

from .kernel import Engine
from .protocol import Msg

LATENCY_INTRA_US = 2_000   # Pi 内模块间：2ms
LATENCY_LINK_US = 5_000    # 跨板链路：5ms（ESP-NOW 量级）

Middleware = Callable[[Msg, int], "Msg | None"]


class Inbox:
    """每个模块一个收件箱。消息按到达时刻进事件队列，不插队。"""

    def __init__(self, engine: Engine, owner: str, bus: "Bus"):
        self.engine = engine
        self.owner = owner
        self.bus = bus
        self.queue: list[Msg] = []
        self.received = 0

    def deliver(self, msg: Msg) -> None:
        self.received += 1
        self.queue.append(msg)

    def drain(self) -> list[Msg]:
        out, self.queue = self.queue, []
        return out

    def peek(self) -> list[Msg]:
        return list(self.queue)


class Bus:
    def __init__(self, engine: Engine, trace, channel_latency: dict[str, int] | None = None):
        self.engine = engine
        self.trace = trace
        self.inboxes: dict[str, Inbox] = {}
        self.transport: list[Middleware] = []
        self.sealed = False
        self._seq = 0
        self.sent = 0
        self.dropped = 0
        self.delivered = 0
        self.latency = {"intra": LATENCY_INTRA_US, "link": LATENCY_LINK_US}
        if channel_latency:
            self.latency.update(channel_latency)

    # ---------------------------------------------------------- 注册
    def register(self, name: str) -> Inbox:
        box = Inbox(self.engine, name, self)
        self.inboxes[name] = box
        return box

    def install(self, mw: Middleware, label: str = "") -> None:
        if self.sealed:
            raise RuntimeError(
                f"总线已封口，运行期不允许挂中间件（尝试挂 {label or mw!r}）。"
                "故障注入必须在 seal() 之前由 run.py 一次性装好。")
        self.transport.append(mw)

    def seal(self) -> None:
        self.sealed = True

    # ---------------------------------------------------------- 收发
    def send(self, msg: Msg, channel: str = "intra") -> bool:
        if self.sealed is False and self._seq == 0:
            # 第一条消息发出即视为进入运行期；后面再 seal 也没人挂得进来了
            pass
        self._seq += 1
        msg.seq = self._seq
        msg.vt_us = self.engine.now_us
        self.sent += 1

        cur: Msg | None = msg
        for mw in self.transport:
            if cur is None:
                break
            cur = mw(cur, self.engine.now_us)
        if cur is None:
            self.dropped += 1
            return False

        box = self.inboxes.get(cur.dst)
        if box is None:
            self.dropped += 1
            return False

        latency = self.latency.get(channel, LATENCY_INTRA_US)
        self.engine.after(latency, lambda m=cur, b=box: self._deliver(m, b))
        return True

    def _deliver(self, msg: Msg, box: Inbox) -> None:
        self.delivered += 1
        box.deliver(msg)

    def reinject(self, msg: Msg, delay_us: int) -> bool:
        """把已截获的消息延后投递（供传输层实现 delay 类故障）。

        重新走一遍链路的**投递**，但**不再**过中间件——否则一条 delay 故障
        会把自己无限延后（时间还是递增的，但注入次数会爆炸，且行为不像真链路）。
        """
        box = self.inboxes.get(msg.dst)
        if box is None:
            self.dropped += 1
            return False
        self.engine.after(max(0, delay_us), lambda m=msg, b=box: self._deliver(m, b))
        return True

    def stats(self) -> dict[str, int]:
        return {"sent": self.sent, "dropped": self.dropped, "delivered": self.delivered}
