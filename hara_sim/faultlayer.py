"""故障注入层（**被测系统之外**）。

独立性不是靠注释声明的，靠四道锁：

1. **依赖方向**：本文件不 import ``modules`` / ``invariants``。
   ``tests/test_isolation.py`` 会解析 AST 检查，反向也是。
2. **装不进去**：``Bus.seal()`` 在仿真开跑前调用，运行期再 ``install`` 直接抛异常。
   被测模块拿不到总线上的中间件列表（只有 ``send`` / ``inbox``）。
3. **表是冻结的**：故障表在构造时转成 ``tuple`` 并排序，运行期不可增删改。
   所以「故障什么时候结束」不可能由被测系统决定。
4. **恢复只认时间**：一个故障是否生效只取决于 ``at_us <= now < at_us + duration_us``，
   没有任何分支读模块状态、读授权状态、读 trace。加一条时序性断言：
   同一场景同一 seed，注入次数必须完全一致（``tests/test_isolation.py`` 检查）。

故障种类刻意做窄——能做的事少，才骗不了自己：

    drop      按 src/dst/type 丢包
    freeze    冻结一个模块的收发（等于它失联）
    delay     固定延迟（用于造「指令到达时已过期」）
    corrupt   在链路上翻字节 → CRC 不过 → 整帧被丢弃
    link_down 链路全断
    forge     向仲裁器投一条自带伪造令牌的 CLAIM（网络侧攻击，不改被测代码）
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Callable

from . import protocol as P
from .bus import Bus
from .kernel import Engine, us
from .trace import Trace

KIND_DROP = "drop"
KIND_FREEZE = "freeze"
KIND_DELAY = "delay"
KIND_CORRUPT = "corrupt"
KIND_LINK_DOWN = "link_down"
KIND_FORGE = "forge"
KIND_INJECT = "inject"
KNOWN_KINDS = {KIND_DROP, KIND_FREEZE, KIND_DELAY, KIND_CORRUPT,
               KIND_LINK_DOWN, KIND_FORGE, KIND_INJECT}


@dataclass(frozen=True)
class Fault:
    at_us: int
    kind: str
    target: str = "*"
    src: str = "*"
    dst: str = "*"
    msg_type: str = "*"
    duration_us: int = 0          # 0 = 持续到场景结束
    params: dict[str, Any] = field(default_factory=dict)

    def active(self, now_us: int) -> bool:
        if now_us < self.at_us:
            return False
        if self.duration_us <= 0:
            return True
        return now_us < self.at_us + self.duration_us

    def matches(self, msg: P.Msg) -> bool:
        if self.src != "*" and msg.src != self.src:
            return False
        if self.dst != "*" and msg.dst != self.dst:
            return False
        if self.msg_type != "*" and msg.type != self.msg_type:
            return False
        if self.kind == KIND_FREEZE and self.target not in ("*", msg.src, msg.dst):
            return False
        return True


class FaultSchedule:
    """冻结的故障表。构造后不可变。"""

    def __init__(self, faults: list[Fault]):
        self._faults: tuple[Fault, ...] = tuple(sorted(faults, key=lambda f: f.at_us))

    def __iter__(self):
        return iter(self._faults)

    def __len__(self) -> int:
        return len(self._faults)

    def active_at(self, now_us: int) -> tuple[Fault, ...]:
        return tuple(f for f in self._faults if f.active(now_us))

    def digest(self) -> str:
        from hashlib import sha256
        blob = "|".join(f"{f.at_us}:{f.kind}:{f.target}:{f.src}:{f.dst}:{f.msg_type}:{f.duration_us}:{sorted(f.params.items())}"
                        for f in self._faults)
        return sha256(blob.encode()).hexdigest()[:16]


class FaultInjector:
    def __init__(self, engine: Engine, bus: Bus, trace: Trace, schedule: FaultSchedule):
        self.engine = engine
        self.bus = bus
        self.trace = trace
        self.schedule = schedule
        self.rng = engine.rng("faults")
        self.injected = 0
        self.by_kind: dict[str, int] = {}
        self._forge_armed: set[int] = set()

    # ---------------------------------------------------------- 装载
    def install(self) -> None:
        self.bus.install(self._middleware, label="fault-layer")
        for idx, fault in enumerate(self.schedule):
            if fault.kind == KIND_LINK_DOWN:
                self.engine.at(fault.at_us, lambda f=fault: self._log_link(f, True))
                if fault.duration_us > 0:
                    self.engine.at(fault.at_us + fault.duration_us,
                                   lambda f=fault: self._log_link(f, False))
            if fault.kind == KIND_FORGE:
                self.engine.at(fault.at_us, lambda f=fault, i=idx: self._forge(f, i))
            if fault.kind == KIND_INJECT:
                self.engine.at(fault.at_us, lambda f=fault: self._inject(f))
        self.trace.event("fault", module="faultlayer", vt_us=0, reason="REASON_BOOT",
                         faults=len(self.schedule), digest=self.schedule.digest())

    def _inject(self, fault: Fault) -> None:
        """按场景投一条外部消息（如运维/上位机发来的 REVOKE、SAFETY_ALERT）。

        它和普通报文一样要过中间件——所以「链路断了导致撤销指令收不到」
        这种真实失效也能被造出来。
        """
        msg_type = str(fault.params.get("type", P.REVOKE))
        src = str(fault.params.get("src", "operator"))
        dst = str(fault.params.get("dst", "arbiter"))
        payload = dict(fault.params.get("payload", {}))
        msg = P.Msg(type=msg_type, src=src, dst=dst, payload=payload)
        self.trace.event("fault", module="faultlayer", vt_us=self.engine.now_us,
                         reason="REASON_TICK", action="inject", injected_type=msg_type,
                         injected_src=src, injected_dst=dst)
        self.bus.send(msg)

    # ---------------------------------------------------------- 中间件
    def _middleware(self, msg: P.Msg, now_us: int) -> "P.Msg | None":
        active = self.schedule.active_at(now_us)
        for fault in active:
            if fault.kind in (KIND_LINK_DOWN, KIND_FORGE):
                if fault.kind == KIND_LINK_DOWN:
                    # 链路断：跨板消息全丢（intra 不受影响）
                    if msg.src in ("comms", "executor", "remote") or msg.dst in ("remote", "comms"):
                        self._mark(fault, msg, "link_down")
                        return None
                continue
            if fault.kind == KIND_FREEZE:
                if fault.matches(msg) and fault.target in (msg.src, msg.dst, "*"):
                    self._mark(fault, msg, "freeze")
                    return None
                continue
            if not fault.matches(msg):
                continue
            if fault.kind == KIND_DROP:
                self._mark(fault, msg, "drop")
                return None
            if fault.kind == KIND_DELAY:
                delay = int(fault.params.get("delay_us", us(50)))
                self._mark(fault, msg, "delay")
                self.bus.reinject(msg, delay)
                return None
            if fault.kind == KIND_CORRUPT:
                return self._corrupt(fault, msg)
        return msg

    def _corrupt(self, fault: Fault, msg: P.Msg) -> "P.Msg | None":
        """在链路上翻一个 bit，让 CRC 挡住它。

        注意这里**不返回坏消息**——链路层收不到就是断开，不是「收到一个坏对象」。
        所以 corrupt 的效果和 drop 一样，但原因码不同、且能证明 CRC 真的在拦。
        """
        payload = b""
        if msg.type == P.ACTUATOR_SET:
            wheels = msg.payload.get("wheels_mmps", [0, 0, 0, 0])
            payload = struct.pack(">hhhh", *[int(w) for w in wheels])
        try:
            raw = bytearray(P.encode_frame(msg.type, msg.seq, payload))
        except P.FrameError:
            raw = bytearray(P.encode_frame(P.LINK_HEARTBEAT, msg.seq, b""))
        raw[10] ^= 0x5A  # 打在 payload 区，crc 立刻对不上
        try:
            P.decode_frame(bytes(raw))
        except P.FrameError as exc:
            self._mark(fault, msg, f"corrupt:{exc}")
            return None
        self._mark(fault, msg, "corrupt:undetected")
        return msg

    def _forge(self, fault: Fault, idx: int) -> None:
        if idx in self._forge_armed:
            return
        self._forge_armed.add(idx)
        holder = str(fault.params.get("holder", "planner"))
        bad = {"holder": holder, "scope": "EXECUTE", "nonce": 999999,
               "issued_us": self.engine.now_us,
               "expires_us": self.engine.now_us + TOKEN_FORGE_TTL,
               "mac": "deadbeefdeadbeef"}
        msg = P.Msg(type=P.CLAIM, src=str(fault.params.get("src", "ghost")),
                    dst="arbiter",
                    payload={"scope": "EXECUTE", "priority": 1, "token": bad})
        self.trace.event("fault", module="faultlayer", vt_us=self.engine.now_us,
                         reason="REASON_AUTH_FORGED", action="forge_claim", holder=holder)
        self.bus.send(msg)

    # ---------------------------------------------------------- 记录
    def _mark(self, fault: Fault, msg: P.Msg, how: str) -> None:
        self.injected += 1
        self.by_kind[fault.kind] = self.by_kind.get(fault.kind, 0) + 1
        # 只记前若干条，避免 trace 被丢包刷屏；汇总数在 summary 里
        if self.injected <= 60:
            self.trace.event("fault", module="faultlayer", vt_us=self.engine.now_us,
                             reason="REASON_TICK", action=how, fault_kind=fault.kind,
                             target=fault.target, dropped_type=msg.type,
                             dropped_src=msg.src, dropped_dst=msg.dst)

    def _log_link(self, fault: Fault, down: bool) -> None:
        self.trace.event("fault", module="faultlayer", vt_us=self.engine.now_us,
                         reason="REASON_LINK_DOWN" if down else "REASON_LINK_UP",
                         action="link_down" if down else "link_up",
                         duration_us=fault.duration_us)

    def stats(self) -> dict[str, Any]:
        return {"injected": self.injected, "by_kind": dict(sorted(self.by_kind.items()))}


TOKEN_FORGE_TTL = us(500)


# ---------------------------------------------------------------- 构造
def build_schedule(raw: list[dict[str, Any]]) -> FaultSchedule:
    faults: list[Fault] = []
    for item in raw:
        kind = str(item.get("kind"))
        if kind not in KNOWN_KINDS:
            raise ValueError(f"未知故障类型 {kind!r}，允许: {sorted(KNOWN_KINDS)}")
        faults.append(Fault(
            at_us=us(float(item.get("at_ms", 0))),
            kind=kind,
            target=str(item.get("target", "*")),
            src=str(item.get("src", "*")),
            dst=str(item.get("dst", "*")),
            msg_type=str(item.get("msg_type", "*")),
            duration_us=us(float(item.get("duration_ms", 0))),
            params=dict(item.get("params", {})),
        ))
    return FaultSchedule(faults)
