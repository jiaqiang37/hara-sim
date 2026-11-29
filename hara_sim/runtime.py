"""HARA 运行时：预算模型 + 启动一次性资源分配。

对应《HARA 资源管理规范 v0.2》第一节：
    启动阶段做一次全局分配，运行期每次申请单独过风险评估（后者本文档暂不实现）。

刻意设计的三个东西：

1. **容量不够**。八个自治体的 preferred 总和故意超过可用容量——
   如果分配器把所有人的 preferred 都满足了，那是 bug，不是慷慨。
2. **安全预留不可动**。safety 的额度从预留池里出，普通自治体碰不到。
3. **按需自治体只拿保底**。DORMANT 状态下只保住 minimum，preferred 留给唤醒时再申请。

BOOT-01 要验证的就是：总需求 > 容量时，它按优先级裁剪，而不是平均分或全给。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import protocol as P
from .agents import Agent, Identity
from .kernel import us
from .modules import SimContext
from .trace import REASON

BOOT_TICK_US = us(1)


@dataclass(frozen=True)
class Budget:
    """一个自治体的资源预算声明（规范 §6.1）。"""

    aid: str
    role: str
    resident: bool          # 常驻 or 按需
    minimum: int
    preferred: int
    maximum: int
    critical: bool = False  # 保护层（安全）走预留池


# 八个自治体 + 中央。数字是仿真假设，不是 Pi 4B 实测。
DEFAULT_BUDGETS: tuple[Budget, ...] = (
    # 常驻
    Budget("safety",     "safety",       True,  12, 12, 12, critical=True),
    Budget("motion",     "motion",       True,  15, 25, 35),
    Budget("resource",   "resource",     True,   5,  8, 10),
    Budget("task",       "task",         True,   4,  6,  8),
    # 按需
    Budget("navigation", "navigation",   False,  8, 15, 25),
    Budget("perception", "perception",   False, 10, 18, 30),
    Budget("energy",     "energy",       False,  2,  4,  6),
    Budget("diagnostic", "diagnostic",   False,  2,  5,  8),
)


@dataclass
class BootResult:
    aid: str
    role: str
    resident: bool
    minimum: int
    preferred: int
    granted: int
    verdict: str            # FULL / MINIMUM / DEGRADED / REFUSED
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "aid": self.aid, "role": self.role, "resident": self.resident,
            "minimum": self.minimum, "preferred": self.preferred,
            "granted": self.granted, "verdict": self.verdict, "note": self.note,
        }


class BootAllocator:
    """启动阶段的一次性全局分配（规范 §1）。"""

    def __init__(self, ctx: SimContext, budgets: tuple[Budget, ...],
                 capacity: int, safety_reserve: int):
        self.ctx = ctx
        self.budgets = budgets
        self.capacity = capacity
        self.reserve = safety_reserve
        self.results: list[BootResult] = []
        self.fail_closed = False

    # ------------------------------------------------------------ 执行
    def run(self) -> list[BootResult]:
        now = 0
        # 预留池：只给 critical（安全）。预留不够 → 直接判 BOOT 失败，禁止进入正常运行。
        reserve_left = self.reserve
        for b in self.budgets:
            if not b.critical:
                continue
            granted = min(b.minimum, reserve_left)
            reserve_left -= granted
            verdict = "FULL" if granted >= b.minimum else "REFUSED"
            self._record(now, BootResult(b.aid, b.role, b.resident, b.minimum,
                                         b.preferred, granted, verdict,
                                         "从安全预留池分配" if verdict == "FULL"
                                         else "安全预留不足，禁止进入正常运行"))
            if verdict != "FULL":
                self.fail_closed = True
                self._fail_closed(now, b.aid)

        # fail-closed：关键安全资源不足时，普通自治体一分都不该拿到。
        # （第一版漏了这条，结果是「车进了 ESTOP，但其它自治体照样领满资源」）
        if self.fail_closed:
            for b in self.budgets:
                if b.critical:
                    continue
                self._record(now, BootResult(
                    b.aid, b.role, b.resident, b.minimum, b.preferred, 0, "REFUSED",
                    "关键安全资源不足，全局禁止分配"))
            self.ctx.trace.decision("resource", now, REASON["SAFETY_ESTOP"],
                                    action="boot_summary",
                                    capacity=self.capacity, reserve=self.reserve,
                                    allocated=sum(r.granted for r in self.results),
                                    pool_left=0, agents=len(self.results),
                                    fail_closed=True)
            return self.results

        # 普通自治体只能用「容量 - 预留总量」。预留永远不被普通体占用。
        pool = self.capacity - self.reserve
        # 常驻先拿：先 preferred，不够退 minimum，再不够就 DEGRADED
        for b in self.budgets:
            if b.critical or not b.resident:
                continue
            granted, verdict = self._take(pool, b)
            pool -= granted
            self._record(now, BootResult(b.aid, b.role, b.resident, b.minimum,
                                         b.preferred, granted, verdict))
        # 按需的只保底，preferred 留给唤醒时申请
        for b in self.budgets:
            if b.critical or b.resident:
                continue
            granted, verdict = self._take(pool, b, cap_at_minimum=True)
            pool -= granted
            self._record(now, BootResult(b.aid, b.role, b.resident, b.minimum,
                                         b.preferred, granted, verdict,
                                         "按需自治体只保留最低额度"))

        self.ctx.trace.decision("resource", now, REASON["BOOT"], action="boot_summary",
                                capacity=self.capacity, reserve=self.reserve,
                                allocated=sum(r.granted for r in self.results),
                                pool_left=pool, agents=len(self.results))
        return self.results

    # ------------------------------------------------------------ 内部
    def _take(self, pool: int, b: Budget, cap_at_minimum: bool = False):
        want = b.minimum if cap_at_minimum else b.preferred
        if pool >= want:
            return want, ("MINIMUM" if cap_at_minimum else "FULL")
        if pool >= b.minimum:
            return b.minimum, "MINIMUM"
        if pool > 0:
            return pool, "DEGRADED"
        return 0, "REFUSED"

    def _record(self, vt_us: int, r: BootResult) -> None:
        self.results.append(r)
        self.ctx.trace.decision("resource", vt_us, REASON["BOOT"],
                                action="boot_alloc", **r.to_dict())

    def _fail_closed(self, vt_us: int, aid: str) -> None:
        safety = self.ctx.modules.get("safety")
        self.ctx.trace.decision("resource", vt_us, REASON["SAFETY_ESTOP"],
                                action="boot_fail_closed", reason_agent=aid,
                                note="关键安全资源不足，禁止进入正常运行")
        if safety is not None and getattr(safety, "state", "") != "ESTOP":
            safety.transition("ESTOP", REASON["SAFETY_ESTOP"])

    def summary(self) -> dict[str, Any]:
        counts = {"FULL": 0, "MINIMUM": 0, "DEGRADED": 0, "REFUSED": 0}
        for r in self.results:
            counts[r.verdict] = counts.get(r.verdict, 0) + 1
        return {
            "capacity": self.capacity,
            "reserve": self.reserve,
            "results": [r.to_dict() for r in self.results],
            "allocated": sum(r.granted for r in self.results),
            "full": counts["FULL"],
            "minimum": counts["MINIMUM"],
            "degraded": counts["DEGRADED"],
            "refused": counts["REFUSED"],
            "fail_closed": self.fail_closed,
        }


# ---------------------------------------------------------------- 角色自治体
class RoleAgent(Agent):
    """常驻/按需两类角色自治体的通用实现。

    行为刻意做得很薄：启动时进入 ACTIVE（常驻）或 DORMANT（按需），
    收到 goal_assigned 才唤醒。这一层现在只用来验证「启动分配」，
    真正的规划逻辑等 BOOT/RISK 跑通再往里填。
    """

    def __init__(self, ctx: SimContext, budget: Budget):
        self.budget = budget
        self.role = budget.role
        self.resident = budget.resident
        super().__init__(ctx, Identity(budget.aid, budget.role, (f"{budget.role}.run",)))

    def think(self) -> None:
        # 保活：常驻体定期记一条，方便在时间轴上看到它活着
        now = self.engine.now_us
        if self.resident and now % us(1000) < us(20):
            self.say("action", f"{self.aid} 常驻运行中（预算 {self.budget.minimum}–{self.budget.maximum}）。")

    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.TELEMETRY and msg.payload.get("event") == "goal_assigned" \
                and msg.payload.get("to") == self.aid:
            if self.state in ("DORMANT", "CREATED"):
                self.transition("ACTIVATING", REASON["TICK"])
                self.say("life", f"{self.aid} 被任务唤醒，正在申请资源。")
                self.transition("ACTIVE", REASON["AUTH_OK"])
            self.say("goal", f"{self.aid} 接受目标：{msg.payload.get('text')}")


def build_runtime(ctx: SimContext, budgets: tuple[Budget, ...] = DEFAULT_BUDGETS,
                  capacity: int = 100, safety_reserve: int = 20) -> dict[str, Any]:
    """装配八个自治体。中央协调体由 agents.build_agents 单独建，这里不碰。"""
    made: dict[str, Agent] = {}
    for b in budgets:
        ag = RoleAgent(ctx, b)
        # 常驻体启动即 ACTIVE；按需体 DORMANT
        ag.state = "CREATED" if b.resident else "DORMANT"
        made[ag.name] = ag
        ctx.modules[ag.name] = ag
    ctx.agents.update(made)
    return {"agents": made, "allocator": BootAllocator(ctx, budgets, capacity, safety_reserve)}
