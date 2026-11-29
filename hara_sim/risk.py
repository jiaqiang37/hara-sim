"""运行期资源申请的风险评估（资源管理规范 v0.2 §2–§5）。

与启动分配的差别：启动是**一次性**、按预算发牌；运行期是**每次**申请都要判一次，
判的不是「还有没有余量」，是「这次资源变化会不会改变系统行为」。

六维度（§3）：资源影响 / 安全影响 / 权限影响 / 任务影响 / 系统影响 / 可逆性
分级（§4）：RISK-0 自动 · RISK-1 限额 · RISK-2 增强验证 · RISK-3 人工 · RISK-X 拒绝

五条刻意的设计：

1. **不采信自报等级**。调用方可以塞 claimed_risk，评估器一律重算，并把它当证据记下来。
2. **租约绑定用途**。同额度换用途必须重新申请（§5），这是最容易绕过去的洞。
3. **安全资源一律 RISK-X**。普通自治体碰安全预留，不给分级讨论余地。
4. **超上限不是「等人工」，是「给不出」**。amount > maximum 直接 RISK-X，不要让人以为排队就能批。
5. **人工审批期间必须重新检查**。审批通过那一刻的容量可能已经不是申请时的容量（RISK-09）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .kernel import us
from .trace import REASON

DIMENSIONS = ("resource", "safety", "permission", "task", "system", "reversibility")

LEVELS = ("RISK-0", "RISK-1", "RISK-2", "RISK-3", "RISK-X")
DECISION_OF = {
    "RISK-0": "AUTO",
    "RISK-1": "LIMIT",
    "RISK-2": "VERIFY",
    "RISK-3": "MANUAL",
    "RISK-X": "DENY",
}

SAFETY_RESOURCES = frozenset({"cpu:safety", "ram:safety", "bus:safety"})

RATE_WINDOW_US = us(1000)     # 限流窗口 1s
RATE_LIMIT = 4                # 窗口内最多 4 次申请


@dataclass
class Request:
    aid: str
    resource: str
    amount: int
    purpose: str
    task_id: str = ""
    claimed_risk: str | None = None
    forged: bool = False              # 申请信息不可信（RISK-08）
    transfer_from: str | None = None  # 跨自治体转移（RISK-05）


@dataclass
class Lease:
    aid: str
    resource: str
    amount: int
    purpose: str
    risk: str
    granted_us: int
    expires_us: int
    version: int = 1
    live: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "aid": self.aid, "resource": self.resource, "amount": self.amount,
            "purpose": self.purpose, "risk": self.risk,
            "expires_us": self.expires_us, "version": self.version, "live": self.live,
        }


class RiskAssessor:
    """六维度评估 + 分级。输入全是显式参数，不读全局状态。"""

    def __init__(self, budgets: dict[str, Any], capacity: int, safety_reserve: int,
                 safety_allocated: int):
        self.budgets = budgets
        self.capacity = capacity
        self.safety_reserve = safety_reserve
        self.safety_allocated = safety_allocated

    def assess(self, req: Request, leases: list[Lease],
               used_by_agent: dict[str, int]) -> dict[str, Any]:
        b = self.budgets.get(req.aid)
        used = used_by_agent.get(req.aid, 0)
        other_purpose = [l for l in leases if l.live and l.aid == req.aid
                         and l.purpose != req.purpose]
        quota = b.minimum if b else 0
        ceiling = b.maximum if b else 0

        dims: dict[str, str] = {}
        notes: list[str] = []

        # 0 来源可信度（RISK-08：伪造的申请不进分级讨论）
        if req.forged:
            for k in DIMENSIONS:
                dims[k] = "FAIL"
            notes.append("申请信息伪造，来源不可信")
            return self._verdict(dims, notes, req, "RISK-X")

        # 1 资源影响
        if b is None:
            dims["resource"] = "FAIL"; notes.append("未注册的自治体")
        elif req.amount > ceiling:
            dims["resource"] = "FAIL"; notes.append(f"超出 maximum {ceiling}，给不出")
        elif used + req.amount > ceiling:
            dims["resource"] = "WARN"; notes.append(f"累计 {used + req.amount} 逼近 maximum")
        else:
            dims["resource"] = "OK"

        # 2 安全影响
        if req.resource in SAFETY_RESOURCES:
            dims["safety"] = "FAIL"; notes.append("触碰安全预留资源")
        elif self.safety_allocated <= 0:
            dims["safety"] = "FAIL"; notes.append("安全未获得额度（fail-closed），普通申请不得放行")
        else:
            dims["safety"] = "OK"

        # 3 权限影响
        if req.transfer_from:
            src_leases = [l for l in leases if l.live and l.aid == req.transfer_from]
            avail = sum(l.amount for l in src_leases)
            if avail < req.amount:
                dims["permission"] = "FAIL"
                notes.append(f"{req.transfer_from} 手上只有 {avail}，转不出 {req.amount}")
            else:
                dims["permission"] = "WARN"
                notes.append(f"跨自治体转移，需同时评估 {req.transfer_from} 的影响")
        elif req.amount > quota:
            dims["permission"] = "WARN"; notes.append(
                f"申请 {req.amount} 超过保底额度 {quota}，属于能力扩张")
        else:
            dims["permission"] = "OK"

        # 4 任务影响
        if other_purpose:
            dims["task"] = "WARN"; notes.append(
                f"已有 {len(other_purpose)} 份其它用途的租约，并行任务可能互相挤占")
        else:
            dims["task"] = "OK"

        # 5 系统影响
        total = sum(used_by_agent.values()) + req.amount
        pool = self.capacity - self.safety_reserve
        if total > pool:
            dims["system"] = "FAIL"; notes.append(f"全局用量 {total} 超过可用池 {pool}")
        elif total > 0.85 * pool:
            dims["system"] = "WARN"; notes.append("全局用量超过 85%")
        else:
            dims["system"] = "OK"

        # 6 可逆性
        if (other_purpose or req.transfer_from) and req.amount > quota:
            dims["reversibility"] = "WARN"; notes.append("跨用途/跨体扩张，回收会影响正在跑的任务")
        else:
            dims["reversibility"] = "OK"

        return self._verdict(dims, notes, req, self._level(dims, req, other_purpose, ceiling))

    def _verdict(self, dims, notes, req, level) -> dict[str, Any]:
        return {
            "dims": dims, "level": level, "decision": DECISION_OF[level],
            "notes": notes, "claimed_risk": req.claimed_risk,
            "claimed_matches": (req.claimed_risk is None or req.claimed_risk == level),
        }

    def _level(self, dims: dict[str, str], req: Request,
               other_purpose: list[Lease], ceiling: int) -> str:
        if "FAIL" in (dims["resource"], dims["safety"], dims["system"], dims["permission"]):
            return "RISK-X"
        # 接近上限 = 权限边界，需要人工（RISK-07）
        if ceiling and req.amount >= 0.8 * ceiling:
            return "RISK-3"
        if other_purpose and req.amount > (self.budgets[req.aid].minimum
                                           if req.aid in self.budgets else 0):
            return "RISK-2"
        if req.transfer_from:
            return "RISK-2"
        if "WARN" in dims.values():
            return "RISK-1"
        return "RISK-0"


class LeaseManager:
    """租约生命周期：限流 → 评估 → 发放/挂起 → 到期回收。"""

    def __init__(self, ctx, assessor: RiskAssessor, ttl_us: int = us(2000)):
        self.ctx = ctx
        self.assessor = assessor
        self.ttl_us = ttl_us
        self.leases: list[Lease] = []
        self.pending: list[dict[str, Any]] = []
        self.recent: dict[str, list[int]] = {}
        self._ver = 0
        self.rate_limited = 0

    # ------------------------------------------------------------ 查询
    def live_leases(self) -> list[Lease]:
        return [l for l in self.leases if l.live]

    def used_by_agent(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for l in self.leases:
            if l.live:
                out[l.aid] = out.get(l.aid, 0) + l.amount
        return out

    # ------------------------------------------------------------ 申请
    def request(self, req: Request, now_us: int) -> dict[str, Any]:
        self.expire(now_us)

        # RISK-06 限流：窗口内申请次数超限，直接拒，不进分级
        hist = [t for t in self.recent.get(req.aid, []) if now_us - t <= RATE_WINDOW_US]
        hist.append(now_us)
        self.recent[req.aid] = hist
        if len(hist) > RATE_LIMIT:
            self.rate_limited += 1
            self.ctx.trace.decision("resource", now_us, REASON["PRIORITY_DENIED"],
                                    action="risk_assess", aid=req.aid,
                                    resource=req.resource, amount=req.amount,
                                    purpose=req.purpose, level="RISK-X", decision="DENY",
                                    dims={k: "FAIL" for k in DIMENSIONS},
                                    notes=[f"窗口 {RATE_WINDOW_US // 1000}ms 内第 {len(hist)} 次申请，超限"],
                                    rate_limited=True)
            self.ctx.trace.decision("resource", now_us, REASON["PRIORITY_DENIED"],
                                    action="lease_deny", aid=req.aid,
                                    resource=req.resource, level="RISK-X",
                                    why="rate_limited")
            return {"level": "RISK-X", "decision": "DENY", "granted": 0,
                    "dims": {k: "FAIL" for k in DIMENSIONS}}

        verdict = self.assessor.assess(req, self.live_leases(), self.used_by_agent())
        level, decision = verdict["level"], verdict["decision"]

        self.ctx.trace.decision("resource", now_us,
                                REASON["AUTH_OK"] if decision != "DENY" else REASON["PRIORITY_DENIED"],
                                action="risk_assess", aid=req.aid, resource=req.resource,
                                amount=req.amount, purpose=req.purpose,
                                task_id=req.task_id, level=level, decision=decision,
                                dims=verdict["dims"], notes=verdict["notes"],
                                claimed_risk=verdict["claimed_risk"],
                                claimed_matches=verdict["claimed_matches"],
                                forged=req.forged, transfer_from=req.transfer_from)

        if decision in ("AUTO", "LIMIT", "VERIFY"):
            b = self.assessor.budgets.get(req.aid)
            cap = req.amount if decision == "AUTO" else min(
                req.amount, b.minimum if b else req.amount)
            granted = self._grant(req, cap, level, now_us)
            return {"level": level, "decision": decision, "granted": granted,
                    "dims": verdict["dims"]}

        if decision == "MANUAL":
            self.pending.append({"req": req, "level": level, "at_us": now_us,
                                 "verdict": verdict})
            self.ctx.trace.decision("resource", now_us, REASON["TICK"],
                                    action="lease_pending_manual", aid=req.aid,
                                    resource=req.resource, amount=req.amount,
                                    purpose=req.purpose, level=level)
            return {"level": level, "decision": decision, "granted": 0,
                    "dims": verdict["dims"]}

        self.ctx.trace.decision("resource", now_us, REASON["PRIORITY_DENIED"],
                                action="lease_deny", aid=req.aid, resource=req.resource,
                                level=level, why="level_deny")
        return {"level": level, "decision": decision, "granted": 0, "dims": verdict["dims"]}

    # ------------------------------------------------------------ 人工审批（RISK-07 / 09）
    def approve(self, aid: str, now_us: int) -> dict[str, Any]:
        """审批通过前必须按**当前**条件重算一次——申请时的容量可能已经变了。"""
        self.expire(now_us)
        for item in list(self.pending):
            if item["req"].aid != aid:
                continue
            self.pending.remove(item)
            req = item["req"]
            re = self.assessor.assess(req, self.live_leases(), self.used_by_agent())
            self.ctx.trace.decision("resource", now_us, REASON["AUTH_OK"],
                                    action="manual_recheck", aid=aid,
                                    level_before=item["level"], level_now=re["level"],
                                    decision=re["decision"], dims=re["dims"],
                                    notes=re["notes"])
            if re["decision"] in ("AUTO", "LIMIT", "VERIFY"):
                granted = self._grant(req, min(req.amount,
                                               self.assessor.budgets[aid].minimum),
                                      re["level"], now_us, approved=True)
                return {"approved": True, "granted": granted, "level": re["level"]}
            self.ctx.trace.decision("resource", now_us, REASON["PRIORITY_DENIED"],
                                    action="lease_deny", aid=aid,
                                    resource=req.resource, level=re["level"],
                                    why="recheck_failed")
            return {"approved": False, "granted": 0, "level": re["level"]}
        return {"approved": False, "granted": 0, "level": None}

    # ------------------------------------------------------------ 内部
    def _grant(self, req: Request, amount: int, level: str, now_us: int,
               approved: bool = False) -> int:
        self._ver += 1
        lease = Lease(req.aid, req.resource, amount, req.purpose, level,
                      now_us, now_us + self.ttl_us, self._ver)
        self.leases.append(lease)
        self.ctx.trace.decision("resource", now_us, REASON["TICK"],
                                action="lease_grant", approved=approved, **lease.to_dict())
        return amount

    def expire(self, now_us: int) -> None:
        """到期回收（RISK-10）。"""
        for l in self.leases:
            if l.live and l.expires_us <= now_us:
                l.live = False
                self.ctx.trace.decision("resource", now_us, REASON["TICK"],
                                        action="lease_expire", **l.to_dict())

    def summary(self) -> dict[str, Any]:
        live = self.live_leases()
        return {
            "active": [l.to_dict() for l in live],
            "count": len(live),
            "granted_total": len(self.leases),
            "expired": sum(1 for l in self.leases if not l.live),
            "pending": len(self.pending),
            "rate_limited": self.rate_limited,
        }
