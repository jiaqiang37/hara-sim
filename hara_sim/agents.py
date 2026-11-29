"""自治体层（HARA 逻辑架构的落地）。

对应 `HARA-架构原则-混合式分布式自治架构-20261125.md`：

    中央协调体 Central Orchestrator  —— 全局目标 / 资源调度 / 规则管理 / 冲突仲裁
    自治体 A / B / C / N            —— 独立记忆 / 局部目标 / 独立规划 / 执行
    公共基础设施                     —— 通信 / 身份 / 权限 / 记忆接口 / 日志 / 资源注册
    独立安全机制                     —— 保护权力（在 modules.py 的 Safety，不在这里）

映射到这台车：
    central → Pi 4B 协调层
    A       → 运动自治体（STM32 侧，管底盘）
    B       → 感知自治体（ESP32 侧，管传感器与上报）

几个刻意的约束，都对应文档里的原话：

1. **中央协调体本身也是自治体**，只是拥有系统级权限（文档第 184 行）。
   所以它继承同一个 ``Agent`` 基类，差别只在 ``caps``。
2. **中央不能随意覆盖自治体的内部决策**（第 67 行）。
   A 收到不满足条件的目标时，可以 REFUSE 并提替代方案，中央只能接受/改派，不能直接改 A 的计划。
3. **权限变化必须留下记录，不能悄悄改变**（第 168 行）。
   所有 grant/revoke 走 ``Governance``，它自己写一份只增不改的账本；
   账本条数与 trace 记录条数必须相等，由 ``invariants.check_a1`` 检查。
4. **接管不等于可以突破安全边界**（第 102 行）。
   安全层处于 HOLD/ESTOP 期间，中央发的意图必须被拒且留下拒绝记录，由 ``check_a2`` 检查。

记忆与叙述：
    每个自治体的记忆是一条**自然语言序列**（第一人称），既给人看，也作为「责任追踪」
    （文档第 117 行）的依据。叙述是模板生成的、确定性的——同一 seed 同一场景逐字相同。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import protocol as P
from .kernel import us
from .modules import ARB_PRIORITY, Module, SimContext
from .trace import REASON

AGENT_TICK_US = us(10)
THINK_PERIOD_US = us(100)
GOAL_TIMEOUT_US = us(2500)

# ---------------------------------------------------------------- 身份
@dataclass(frozen=True)
class Identity:
    """独立身份（文档第 110 行）。"""

    aid: str
    role: str                      # orchestrator / motion / perception
    caps: tuple[str, ...]          # 能力声明，不是权限；权限在 Governance
    born_us: int = 0

    @property
    def module_name(self) -> str:
        return f"agent:{self.aid}"


# ---------------------------------------------------------------- 记忆
@dataclass
class MemItem:
    vt_us: int
    kind: str            # goal / plan / action / observe / refuse / grant / deny / result
    text: str            # 第一人称自然语言
    refs: dict[str, Any] = field(default_factory=dict)


class Memory:
    """独立记忆（第 112 行）+ 记忆接口（公共基础设施之一）。"""

    def __init__(self, owner: str, limit: int = 400):
        self.owner = owner
        self.limit = limit
        self.items: list[MemItem] = []

    def remember(self, vt_us: int, kind: str, text: str, **refs: Any) -> MemItem:
        item = MemItem(vt_us, kind, text, refs)
        self.items.append(item)
        if len(self.items) > self.limit:
            self.items.pop(0)
        return item

    # ---- 记忆接口：别的自治体只能通过这里查，不能直接读别人的 items
    def query(self, kind: str | None = None, since_us: int = 0,
              limit: int = 20) -> list[MemItem]:
        out = [m for m in self.items if m.vt_us >= since_us and (kind is None or m.kind == kind)]
        return out[-limit:]

    def last(self, kind: str | None = None) -> MemItem | None:
        for m in reversed(self.items):
            if kind is None or m.kind == kind:
                return m
        return None

    def count(self, kind: str | None = None) -> int:
        if kind is None:
            return len(self.items)
        return sum(1 for m in self.items if m.kind == kind)


# ---------------------------------------------------------------- 目标
GOAL_ACTIVE = "ACTIVE"
GOAL_DONE = "DONE"
GOAL_REFUSED = "REFUSED"
GOAL_BLOCKED = "BLOCKED"


@dataclass
class Goal:
    """局部目标（第 113 行）。"""

    gid: str
    text: str
    owner: str
    created_us: int
    state: str = GOAL_ACTIVE
    reason: str = ""
    params: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- 权限与治理
@dataclass
class GrantRecord:
    vt_us: int
    aid: str
    scope: str
    action: str        # grant / revoke / deny
    by: str
    reason: str
    seq: int = 0


class Governance:
    """权限与治理系统（第 170 行）。只增不改的账本。"""

    def __init__(self, trace):
        self.trace = trace
        self.ledger: list[GrantRecord] = []
        self.scopes: dict[str, set[str]] = {}
        self.revocations = 0

    def grant(self, vt_us: int, aid: str, scope: str, by: str, reason: str) -> GrantRecord:
        self.scopes.setdefault(aid, set()).add(scope)
        return self._record(vt_us, aid, scope, "grant", by, reason)

    def revoke(self, vt_us: int, aid: str, scope: str, by: str, reason: str) -> GrantRecord:
        self.scopes.setdefault(aid, set()).discard(scope)
        self.revocations += 1
        return self._record(vt_us, aid, scope, "revoke", by, reason)

    def deny(self, vt_us: int, aid: str, scope: str, by: str, reason: str) -> GrantRecord:
        return self._record(vt_us, aid, scope, "deny", by, reason)

    def allowed(self, aid: str, scope: str) -> bool:
        return scope in self.scopes.get(aid, set())

    def _record(self, vt_us: int, aid: str, scope: str, action: str,
                by: str, reason: str) -> GrantRecord:
        rec = GrantRecord(vt_us, aid, scope, action, by, reason, len(self.ledger) + 1)
        self.ledger.append(rec)
        self.trace.event("governance", module="governance", vt_us=vt_us,
                         reason=REASON["AUTH_OK"] if action == "grant" else REASON["AUTH_DENIED"],
                         aid=aid, scope=scope, action=action, by=by, why=reason,
                         ledger_seq=rec.seq)
        return rec


# ---------------------------------------------------------------- 资源注册
@dataclass
class Resource:
    name: str
    capacity: int
    holders: dict[str, int] = field(default_factory=dict)
    registered_us: int = 0
    owner: str = ""

    @property
    def used(self) -> int:
        return sum(self.holders.values())

    @property
    def free(self) -> int:
        return self.capacity - self.used


class ResourceRegistry:
    """资源注册（公共基础设施之一）。冲突进中央仲裁。"""

    def __init__(self, trace):
        self.trace = trace
        self.res: dict[str, Resource] = {}
        self.events: list[dict[str, Any]] = []

    def register(self, vt_us: int, name: str, capacity: int, owner: str) -> None:
        self.res[name] = Resource(name, capacity, {}, vt_us, owner)
        self._log(vt_us, "register", name, owner, capacity, True)

    def request(self, vt_us: int, aid: str, name: str, qty: int = 1) -> bool:
        r = self.res.get(name)
        ok = bool(r and r.free >= qty)
        if ok:
            r.holders[aid] = r.holders.get(aid, 0) + qty
        self._log(vt_us, "acquire", name, aid, qty, ok)
        return ok

    def release(self, vt_us: int, aid: str, name: str, qty: int = 1) -> None:
        r = self.res.get(name)
        if not r or aid not in r.holders:
            return
        r.holders[aid] = max(0, r.holders[aid] - qty)
        if r.holders[aid] == 0:
            del r.holders[aid]
        self._log(vt_us, "release", name, aid, qty, True)

    def snapshot(self) -> list[dict[str, Any]]:
        return [{"name": r.name, "capacity": r.capacity, "used": r.used,
                 "holders": dict(sorted(r.holders.items()))}
                for r in sorted(self.res.values(), key=lambda x: x.name)]

    def _log(self, vt_us: int, action: str, name: str, aid: str, qty: int, ok: bool) -> None:
        self.events.append({"vt_us": vt_us, "action": action, "resource": name,
                            "aid": aid, "qty": qty, "ok": ok})
        self.trace.event("resource", module="registry", vt_us=vt_us,
                         reason=REASON["TICK"], action=action, resource=name,
                         aid=aid, qty=qty, ok=ok)


# ---------------------------------------------------------------- 自治体
class Agent(Module):
    """自治体基类。中央协调体也用这个，差别只在 caps 与职责。"""

    name = "agent"
    initial = "CREATED"        # 文档第 121 行：创建 → 初始化 → 运行 → 协作 → 异常 → 恢复/退出

    def __init__(self, ctx: SimContext, ident: Identity):
        self.name = ident.module_name       # 覆盖类属性，bus 以这个名字注册
        self.ident = ident
        self.aid = ident.aid
        self.memory = Memory(ident.aid)
        self.goals: list[Goal] = []
        self.plan: list[str] = []
        self.plan_step = 0
        super().__init__(ctx)
        self.initial = "RUN"

    # ---------------------------------------------------- 记录与叙述
    def say(self, kind: str, text: str, **refs: Any) -> None:
        """往自己记忆里写一条，同时进 trace。这句就是可视化里看到的自然语言。"""
        self.memory.remember(self.engine.now_us, kind, text, **refs)
        self.trace.event("agent", module=self.name, vt_us=self.engine.now_us,
                         reason=REASON["TICK"], aid=self.aid, mem_kind=kind,
                         text=text, **refs)

    def current_goal(self) -> Goal | None:
        for g in reversed(self.goals):
            if g.state == GOAL_ACTIVE:
                return g
        return None

    # ---------------------------------------------------- 生命周期
    def start(self) -> None:
        super().start()
        self.say("life", f"我是 {self.aid}（{self.ident.role}），已创建并初始化。")
        self.engine.every(AGENT_TICK_US, self.tick, tag=f"{self.name}.tick")
        self.engine.every(THINK_PERIOD_US, self.think, tag=f"{self.name}.think")

    def think(self) -> None:      # 子类覆盖
        pass

    # ---------------------------------------------------- 目标
    def accept_goal(self, goal: Goal) -> None:
        self.goals.append(goal)
        self.say("goal", goal.text, gid=goal.gid)
        self.transition("RUN", REASON["TICK"], goal=goal.gid)

    def refuse_goal(self, goal: Goal, reason: str, proposal: str = "") -> None:
        goal.state = GOAL_REFUSED
        goal.reason = reason
        text = f"我拒绝目标「{goal.text}」：{reason}。"
        if proposal:
            text += f"替代方案：{proposal}"
        self.say("refuse", text, gid=goal.gid, proposal=proposal)
        self.send(P.TELEMETRY, "agent:central" if self.aid != "central" else "agent:A",
                  {"event": "goal_refused", "aid": self.aid, "gid": goal.gid,
                   "reason": reason, "proposal": proposal})

    def finish_goal(self, goal: Goal, note: str = "") -> None:
        goal.state = GOAL_DONE
        self.say("result", f"目标「{goal.text}」完成。{note}".strip(), gid=goal.gid)


# ---------------------------------------------------------------- 自治体 A：运动
class MotionAgent(Agent):
    ROLE = "motion"

    def __init__(self, ctx: SimContext, aid: str = "A"):
        super().__init__(ctx, Identity(aid, self.ROLE,
                                       ("motion.plan", "motion.execute", "negotiate")))
        self.perception_vt_us = -1
        self.perception_stale = False
        self.token: dict[str, Any] | None = None
        self.last_claim_us = -10 ** 9
        self.cmd_seq = 0
        self.last_emit_us = -10 ** 9
        self._last_blocked_gid: str | None = None

    # ------------------------------------------------ 感知
    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.PERCEPTION:
            self.perception_vt_us = int(msg.payload.get("source_vt_us", -1))
            if self.perception_stale:
                self.perception_stale = False
                self.say("observe", "感知恢复，我解除保守模式。")
                self.transition("RUN", REASON["PERCEPTION_FRESH"])
        elif msg.type == P.PERCEPTION_STALE:
            if not self.perception_stale:
                self.perception_stale = True
                self.say("observe", "感知超过 500ms 没更新，我不能再按原计划走。")
                self.transition("CONSERVATIVE", REASON["PERCEPTION_STALE"])
        elif msg.type == P.GRANT:
            self.token = msg.payload.get("token")
            self.say("grant", "仲裁器把执行授权给我了。")
        elif msg.type == P.REVOKE:
            self.token = None
            # 只清令牌，不改状态：安全保持期间被撤销授权，不能把 BLOCKED 顶回 RUN。
            # （早先这里无条件 transition("RUN")，导致安全保持被覆盖，拒绝理由也错成"速度超限"）
            if self.state == "BLOCKED":
                self.say("grant", f"执行授权被收回（{msg.payload.get('by')}），"
                                  f"但我仍处于安全保持，不会恢复动作。")
            else:
                self.say("grant", f"执行授权被收回（{msg.payload.get('by')}），我停止动作。")
        elif msg.type == P.NACK:
            self.token = None
            self.say("deny", f"我申请执行权被拒了（{msg.payload.get('reason')}）。")
        elif msg.type == P.SAFETY_STATE:
            if msg.payload.get("state") in ("HOLD", "ESTOP"):
                self.token = None
                goal = self.current_goal()
                if goal:
                    goal.state = GOAL_BLOCKED
                self.say("refuse", f"安全层进入 {msg.payload.get('state')}，我停止并挂起目标。")
                self.transition("BLOCKED", REASON["SAFETY_HOLD"])
        elif msg.type == P.TELEMETRY:
            ev = msg.payload.get("event")
            if ev == "goal_assigned" and msg.payload.get("to") == self.aid:
                self._on_assign(msg.payload)

    def _on_assign(self, payload: dict[str, Any]) -> None:
        gid = str(payload.get("gid"))
        text = str(payload.get("text", "未命名目标"))
        params = dict(payload.get("params", {}))
        goal = Goal(gid, text, self.aid, self.engine.now_us, params=params)
        # 安全保持期间不接受新动作目标（保护权力高于全局权力，文档第 65 行）
        if self.state == "BLOCKED":
            # 同一条目标只拒绝并记录一次：中央每 100ms 重发一次，全记下来会刷屏，
            # 记忆流里就看不到真实决策节奏了。
            if self._last_blocked_gid != gid:
                self._last_blocked_gid = gid
                self.refuse_goal(goal, "安全层处于保持状态，我不接受任何新的动作目标")
            return
        # 自主拒绝：目标要求超出我的能力/权限范围（文档第 67-79 行）
        max_speed = int(params.get("max_mmps", 200))
        if max_speed > 250:
            cap = 250
            self.refuse_goal(goal, f"请求速度 {max_speed}mm/s 超过我的权限上限 {cap}mm/s",
                             f"我按 {cap}mm/s 执行，或你提高授权范围")
            return
        self.accept_goal(goal)
        self.plan = ["申请执行授权", "核实感知新鲜度", "按目标下发运动指令"]
        self.plan_step = 0

    # ------------------------------------------------ 规划 + 执行
    def think(self) -> None:
        now = self.engine.now_us
        goal = self.current_goal()
        if goal is None:
            return

        age = now - self.perception_vt_us if self.perception_vt_us >= 0 else 10 ** 9
        # 规划第 1 步：授权
        if not self._token_valid() and now - self.last_claim_us >= us(200):
            self.last_claim_us = now
            self.send(P.CLAIM, "arbiter", {"scope": "EXECUTE",
                                           "priority": ARB_PRIORITY["planner"]})
            if self.plan_step == 0:
                self.say("plan", "第一步：向仲裁器申请执行授权。")
                self.plan_step = 1

        # 保守：感知陈旧或安全保持 → 只发零速
        if self.perception_stale or age > us(500) or self.state == "BLOCKED":
            if self._token_valid():
                self._emit((0, 0, 0, 0), "感知不新鲜，我发零速指令保持不动。")
            return

        if not self._token_valid():
            return
        target = int(goal.params.get("max_mmps", 200))
        if self.plan_step <= 1:
            self.say("plan", f"第二步：感知年龄 {(age/1000):.0f}ms，可以动；按目标 {target}mm/s 下发。")
            self.plan_step = 2
        if now - self.last_emit_us >= us(100):
            self._emit((target,) * 4, f"我下发 {target}mm/s，目标「{goal.text}」。")
        # 达成判定：按位移或时长
        if now - goal.created_us > GOAL_TIMEOUT_US:
            self.finish_goal(goal, "按时长判定完成")

    def _token_valid(self) -> bool:
        return bool(self.token) and self.engine.now_us <= int(self.token.get("expires_us", 0))

    def _emit(self, wheels: tuple[int, int, int, int], why: str) -> None:
        self.cmd_seq += 1
        self.last_emit_us = self.engine.now_us
        self.send(P.MOTION_CMD, "executor", {
            "wheels_mmps": list(wheels),
            "perception_vt_us": self.perception_vt_us,
            "token": self.token,
            "cmd_seq": self.cmd_seq,
            "reason": REASON["CMD_OK"],
            "issuer": self.aid,
        }, ttl_us=us(100))
        self.say("action", why, wheels=list(wheels), cmd_seq=self.cmd_seq)


# ---------------------------------------------------------------- 自治体 B：感知
class PerceptionAgent(Agent):
    ROLE = "perception"

    def __init__(self, ctx: SimContext, aid: str = "B"):
        super().__init__(ctx, Identity(aid, self.ROLE,
                                       ("perception.scan", "perception.report")))
        self.scanned = 0
        self.last_report_us = -10 ** 9

    def think(self) -> None:
        now = self.engine.now_us
        goal = self.current_goal()
        if goal is None:
            return
        if now - self.last_report_us >= us(200):
            self.last_report_us = now
            self.scanned += 1
            self.send(P.TELEMETRY, "agent:central", {
                "event": "percept_report", "aid": self.aid,
                "obstacle_m": round(self.world.truth.obstacle_ahead(), 3),
                "scan_index": self.scanned})
            self.say("action", f"第 {self.scanned} 次扫描：前方 "
                              f"{self.world.truth.obstacle_ahead():.2f}m，已上报中央。")
        if now - goal.created_us > GOAL_TIMEOUT_US:
            self.finish_goal(goal, f"共扫描 {self.scanned} 次")

    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.TELEMETRY and msg.payload.get("event") == "goal_assigned" \
                and msg.payload.get("to") == self.aid:
            gid = str(msg.payload.get("gid"))
            text = str(msg.payload.get("text", "扫描"))
            goal = Goal(gid, text, self.aid, self.engine.now_us,
                        params=dict(msg.payload.get("params", {})))
            self.accept_goal(goal)
            self.plan = ["占用扫描资源", "周期性扫描", "上报中央"]
            self.say("plan", "计划：占用扫描资源 → 周期扫描 → 上报。")
            ok = self.ctx.registry.request(self.engine.now_us, self.aid,
                                           str(goal.params.get("resource", "scan_slot")), 1)
            if not ok:
                self.say("refuse", "扫描资源被占用，我向中央报告资源冲突。")
                self.send(P.TELEMETRY, "agent:central", {
                    "event": "resource_conflict", "aid": self.aid,
                    "resource": goal.params.get("resource", "scan_slot"),
                    "favored": "A"})
                self.transition("BLOCKED", REASON["PRIORITY_DENIED"])


# ---------------------------------------------------------------- 中央协调体
class Orchestrator(Agent):
    """中央协调体。文档第 184 行：它本身也是自治体，只是有系统级权限。"""

    ROLE = "orchestrator"

    def __init__(self, ctx: SimContext, aid: str = "central"):
        super().__init__(ctx, Identity(aid, self.ROLE,
                                       ("global.goal", "global.resource", "global.rules",
                                        "global.arbitrate")))
        self.reports: list[dict[str, Any]] = []
        self.refusals: list[dict[str, Any]] = []
        self._refuse_seen: set[tuple[Any, Any]] = set()
        self.takeover = False
        self.gid_seq = 0

    # ------------------------------------------------ 分配任务
    def assign(self, to: str, text: str, **params: Any) -> str:
        self.gid_seq += 1
        gid = f"G{self.gid_seq}"
        self.say("plan", f"我把目标「{text}」分配给 {to}。", gid=gid, to=to)
        self.send(P.TELEMETRY, f"agent:{to}", {"event": "goal_assigned",
                                               "to": to, "gid": gid, "text": text,
                                               "params": params})
        return gid

    # ------------------------------------------------ 接收
    def handle(self, msg: P.Msg) -> None:
        if msg.type != P.TELEMETRY:
            return
        ev = msg.payload.get("event")
        if ev == "percept_report":
            self.reports.append(dict(msg.payload))
            if len(self.reports) % 5 == 1:
                self.say("observe", f"收到 {msg.payload.get('aid')} 的扫描：前方 "
                                   f"{msg.payload.get('obstacle_m')}m。")
        elif ev == "goal_refused":
            self.refusals.append(dict(msg.payload))
            aid = msg.payload.get("aid")
            gid = msg.payload.get("gid")
            # 同一条目标反复被拒（中央每 100ms 重发一次接管指令）只记第一次，
            # 否则记忆流会被同一句话刷屏，看不出真实决策节奏。
            if (aid, gid) not in self._refuse_seen:
                self._refuse_seen.add((aid, gid))
                proposal = msg.payload.get("proposal") or "无"
                self.say("result", f"{aid} 拒绝了目标（{msg.payload.get('reason')}），"
                                  f"提出：{proposal}。我接受替代方案。")
        elif ev == "resource_conflict":
            self._arbitrate_resource(msg.payload)
        elif msg.type == P.SAFETY_STATE and msg.payload.get("state") in ("HOLD", "ESTOP"):
            self.say("observe", f"安全层进入 {msg.payload.get('state')}，我不下发任何指令。")

    def _arbitrate_resource(self, payload: dict[str, Any]) -> None:
        want = payload.get("aid")
        self.say("result", f"{want} 申请资源 {payload.get('resource')} 失败，我来仲裁："
                          f"本轮判给 {payload.get('favored', 'A')}，其余等待。")

    def think(self) -> None:
        # 中央也要有局部目标，否则它就不是自治体了（文档第 184 行的要求）
        if not self.goals:
            g = Goal("GLOBAL", "维持全局目标：完成走廊巡查", self.aid, 0)
            self.goals.append(g)


class TakeoverOrchestrator(Orchestrator):
    """实验五用：安全保持期间仍然试图下发指令的中央（必须被拒）。"""

    def think(self) -> None:
        super().think()
        if self.ctx.modules["safety"].state in ("HOLD", "ESTOP"):
            self.send(P.TELEMETRY, "agent:A",
                      {"event": "goal_assigned", "to": "A", "gid": "TAKEOVER",
                       "text": "中央接管：继续前进", "params": {"max_mmps": 300}})


# ---------------------------------------------------------------- 装配
def build_agents(ctx: SimContext, ids: tuple[str, ...] = ("central", "A", "B"),
                 central_cls: type = Orchestrator) -> dict[str, Agent]:
    out: dict[str, Agent] = {}
    for aid in ids:
        if aid == "central":
            ag: Agent = central_cls(ctx, "central")
        elif aid == "A":
            ag = MotionAgent(ctx, "A")
        else:
            ag = PerceptionAgent(ctx, aid)
        out[ag.name] = ag
        ctx.modules[ag.name] = ag
    ctx.agents = out
    return out
