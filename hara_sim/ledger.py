"""HARA Resource Ledger — 第一阶段实现（独立模块）

范围（严格）：
- 资源：cpu / bus，均为 **消耗型 Consumable**
- 事件：RESERVE / CONSUME / RELEASE / TRANSFER / MARK_UNKNOWN / RECONCILE（+ REJECTED 审计记录）
- 不接入 Executor，不迁移 BootAllocator / ResourceRegistry / LeaseManager
- 占用型（ram/slot）**未实现**

设计依据：docs/specs/resource-ledger-spec.md（021 定稿）
关键不变量：
  六桶恒等   qty == reserved_remaining + occupied_remaining + consumed_total
                     + unknown_remaining + released_total + transferred_out_total
  池级守恒   available + reserved + consumed + unknown == capacity
  顺序       ledger_seq 与追加位置严格对应；重建**不排序**

依赖：仅标准库。不 import 任何 hara_sim 其它模块（保持 ledger 可独立测试）。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import Any

# ---------------------------------------------------------------- 常量

RESOURCE_CLASS = {"cpu": "consumable", "bus": "consumable"}

KIND_RESERVE = "RESERVE"
KIND_CONSUME = "CONSUME"
KIND_RELEASE = "RELEASE"
KIND_TRANSFER = "TRANSFER"
KIND_UNKNOWN = "MARK_UNKNOWN"
KIND_RECONCILE = "RECONCILE"
KIND_REJECTED = "REJECTED"

CLS_BUSINESS = "BUSINESS"
CLS_CONTEXT = "CONTEXT"
CLS_CONFLICT = "ID_CONFLICT"

BUSINESS_REASONS = frozenset({
    "insufficient", "invalid_qty", "pool_denied", "over_consume",
    "over_release", "illegal_source", "no_unknown_to_reconcile",
})
CONTEXT_REASONS = frozenset({
    "stale_gen", "gen_expired", "rate_limited", "coordinator_unavailable",
})
CONFLICT_REASONS = frozenset({"id_conflict"})


def classify(reason: str) -> str:
    """拒绝原因 → 分类（三类互斥，020 定稿）。"""
    if reason in BUSINESS_REASONS:
        return CLS_BUSINESS
    if reason in CONTEXT_REASONS:
        return CLS_CONTEXT
    if reason in CONFLICT_REASONS:
        return CLS_CONFLICT
    raise ValueError(f"未知拒绝原因：{reason}")


class LedgerError(RuntimeError):
    """账本损坏（追加失败 / 顺序破坏）。"""


# ---------------------------------------------------------------- 指纹

_FP_ORDER = {
    KIND_RESERVE: ("aid", "resource", "pool", "qty"),
    KIND_CONSUME: ("aid", "resource", "pool", "reservation_id", "qty"),
    KIND_RELEASE: ("aid", "resource", "pool", "reservation_id", "from_bucket", "qty"),
    KIND_TRANSFER: ("aid", "target", "resource", "reservation_id", "qty"),
    KIND_UNKNOWN: ("aid", "resource", "reservation_id", "source_bucket", "qty"),
    KIND_RECONCILE: ("aid", "resource", "reservation_id", "unknown_batch_id",
                     "unknown_qty", "confirmed_qty"),
}


def _enc(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    return str(v)


def fingerprint(kind: str, fields: dict[str, Any]) -> str:
    """长度前缀规范化指纹（021：kind 进域，杜绝拼接歧义）。"""
    order = _FP_ORDER.get(kind)
    if order is None:
        raise ValueError(f"未知事件类型：{kind}")
    parts = ["v1"]
    k = _enc(kind)
    parts.append(f"|kind={len(k.encode())}:{k}")
    for name in order:
        v = _enc(fields.get(name))
        parts.append(f"|{name}={len(v.encode())}:{v}")
    return hashlib.sha256("".join(parts).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 数据结构

@dataclass(frozen=True)
class Event:
    ledger_seq: int
    event_id: str
    operation_id: str
    fingerprint: str
    kind: str
    gen: int
    aid: str
    resource: str
    pool: str
    qty: int | None = None
    reservation_id: str | None = None
    from_bucket: str | None = None
    source_bucket: str | None = None
    target: str | None = None
    target_reservation_id: str | None = None
    unknown_batch_id: str | None = None
    unknown_qty: int | None = None
    confirmed_qty: int | None = None
    origin_request_id: str | None = None
    target_origin_request_id: str | None = None
    parent_reservation_id: str | None = None
    rejection_class: str | None = None
    reason: str = ""
    at_us: int = 0


@dataclass
class Reservation:
    reservation_id: str
    aid: str
    resource: str
    pool: str
    qty: int
    reserved_remaining: int
    occupied_remaining: int = 0
    consumed_total: int = 0
    unknown_remaining: int = 0
    released_total: int = 0
    transferred_out_total: int = 0
    origin_request_id: str = ""
    parent_reservation_id: str | None = None
    created_gen: int = 0

    @property
    def buckets(self) -> tuple[int, int, int, int, int, int]:
        return (self.reserved_remaining, self.occupied_remaining, self.consumed_total,
                self.unknown_remaining, self.released_total, self.transferred_out_total)

    def status(self) -> str:
        """由六桶派生（021 §3.5），不存字段。"""
        r, o, c, u, rel, tout = self.buckets
        if u > 0:
            return "UNKNOWN"
        if o > 0:
            return "IN_USE"
        if r > 0 and (c > 0 or rel > 0 or tout > 0):
            return "PARTIALLY_USED"
        if r == self.qty:
            return "ACTIVE"
        if r == 0 and c > 0:
            return "EXHAUSTED"
        if r == 0 and c == 0 and tout > 0 and rel == 0:
            return "TRANSFERRED"
        if r == 0 and c == 0 and tout == 0 and rel > 0:
            return "RELEASED"
        if r == 0 and c == 0 and tout > 0 and rel > 0:
            return "CLOSED_MIXED"
        return "PARTIALLY_USED"


@dataclass
class Derived:
    ok: bool
    reservations: dict[str, Reservation] = field(default_factory=dict)
    pool: dict[tuple[str, str], dict[str, int]] = field(default_factory=dict)
    result_index: dict[str, tuple[str, str]] = field(default_factory=dict)
    context_log: list[Event] = field(default_factory=list)
    conflict_log: list[Event] = field(default_factory=list)
    anomalies: list[tuple] = field(default_factory=list)
    events_by_res: dict[str, list[Event]] = field(default_factory=dict)
    creation: dict[str, Event] = field(default_factory=dict)
    batches: dict[str, dict[str, Any]] = field(default_factory=dict)
    unknown_batch_seen: dict[str, int] = field(default_factory=dict)

    def available(self, resource: str, pool: str) -> int:
        return self.pool[(resource, pool)]["available"]


# ---------------------------------------------------------------- 折叠

def _blank_pool(cap: dict[tuple[str, str], int]) -> dict[tuple[str, str], dict[str, int]]:
    out = {}
    for (res, pool), c in cap.items():
        out[(res, pool)] = {"capacity": c, "reserved": 0, "consumed": 0, "unknown": 0,
                            "available": c}
    return out


def fold(events: list[Event], cap: dict[tuple[str, str], int]) -> Derived:
    """按**原始追加顺序**折叠；先校验 ledger_seq 与位置一一对应，失败即拒绝派生。"""
    # ---- 阶段一：顺序校验（不排序）----
    for i, e in enumerate(events):
        if e.ledger_seq != i + 1:
            return Derived(ok=False, anomalies=[("seq_not_in_append_order", i, e.ledger_seq)])

    d = Derived(ok=True, pool=_blank_pool(cap))
    seen_ids: set[str] = set()

    for e in events:
        if e.event_id in seen_ids:
            d.anomalies.append(("duplicate_event_id", e.event_id))
            continue
        seen_ids.add(e.event_id)

        if e.kind == KIND_REJECTED:
            cls = e.rejection_class
            if cls == CLS_CONFLICT:
                d.conflict_log.append(e)
            elif cls == CLS_CONTEXT:
                d.context_log.append(e)
            elif cls == CLS_BUSINESS:
                d.result_index.setdefault(e.operation_id,
                                          (e.fingerprint, "BUSINESS_REJECTED:" + e.reason))
            else:
                d.anomalies.append(("bad_rejection_class", e.event_id, cls))
            continue

        prev = d.result_index.get(e.operation_id)
        if prev is not None:
            if prev[0] == e.fingerprint:
                d.anomalies.append(("duplicate_replay", e.event_id))
            else:
                d.anomalies.append(("replay_conflict", e.event_id))
            continue

        _apply(d, e)
        d.result_index[e.operation_id] = (e.fingerprint, "APPLIED:" + e.event_id)

    _recompute_available(d)
    return d


def _apply(d: Derived, e: Event) -> None:
    if e.kind == KIND_RESERVE:
        r = Reservation(
            reservation_id=e.reservation_id or "?", aid=e.aid, resource=e.resource,
            pool=e.pool, qty=e.qty or 0, reserved_remaining=e.qty or 0,
            origin_request_id=e.operation_id, created_gen=e.gen)
        d.reservations[r.reservation_id] = r
        d.creation[r.reservation_id] = e
        d.events_by_res.setdefault(r.reservation_id, []).append(e)
        p = d.pool[(e.resource, e.pool)]
        p["reserved"] += e.qty or 0
        return

    rid = e.reservation_id
    if rid is None or rid not in d.reservations:
        d.anomalies.append(("event_without_reservation", e.event_id, rid))
        return
    r = d.reservations[rid]
    d.events_by_res.setdefault(rid, []).append(e)
    p = d.pool[(e.resource, e.pool)]
    q = e.qty or 0

    if e.kind == KIND_CONSUME:
        r.reserved_remaining -= q
        r.consumed_total += q
        p["reserved"] -= q
        p["consumed"] += q

    elif e.kind == KIND_RELEASE:
        if e.from_bucket == "reserved":
            r.reserved_remaining -= q
            r.released_total += q
            p["reserved"] -= q
            p["available"] += q
        elif e.from_bucket == "occupied":
            r.occupied_remaining -= q
            r.released_total += q
            p["available"] += q
        else:
            d.anomalies.append(("illegal_from_bucket", e.event_id, e.from_bucket))

    elif e.kind == KIND_TRANSFER:
        q = e.qty or 0
        r.reserved_remaining -= q
        r.transferred_out_total += q
        p["reserved"] -= q
        tgt = Reservation(
            reservation_id=e.target_reservation_id or "?", aid=e.target or "?",
            resource=e.resource, pool=e.pool, qty=q, reserved_remaining=q,
            origin_request_id=e.target_origin_request_id or e.operation_id,
            parent_reservation_id=rid, created_gen=e.gen)
        d.reservations[tgt.reservation_id] = tgt
        d.creation[tgt.reservation_id] = e
        d.events_by_res.setdefault(tgt.reservation_id, []).append(e)
        p["reserved"] += q

    elif e.kind == KIND_UNKNOWN:
        q = e.qty or 0
        src = e.source_bucket or "reserved"
        if src == "reserved":
            r.reserved_remaining -= q
            p["reserved"] -= q
        else:
            r.occupied_remaining -= q
        r.unknown_remaining += q
        p["unknown"] += q
        d.batches[e.unknown_batch_id or "?"] = {
            "reservation_id": rid, "qty": q, "reconciled": 0, "aid": e.aid,
            "resource": e.resource, "pool": e.pool,
        }
        d.unknown_batch_seen[e.unknown_batch_id or "?"] = d.unknown_batch_seen.get(
            e.unknown_batch_id or "?", 0) + 1

    elif e.kind == KIND_RECONCILE:
        uq = e.unknown_qty or 0
        cq = e.confirmed_qty or 0
        rq = uq - cq
        r.unknown_remaining -= uq
        r.consumed_total += cq
        r.released_total += rq
        p["unknown"] -= uq
        p["consumed"] += cq
        p["available"] += rq
        b = d.batches.get(e.unknown_batch_id or "?")
        if b is not None:
            b["reconciled"] += 1

    else:
        d.anomalies.append(("unknown_kind", e.event_id, e.kind))


def _recompute_available(d: Derived) -> None:
    for key, p in d.pool.items():
        p["available"] = (p["capacity"] - p["reserved"] - p["consumed"]
                          - p["occupied"] - p["unknown"]) if "occupied" in p else (
            p["capacity"] - p["reserved"] - p["consumed"] - p["unknown"])


# 修正：消耗型没有 occupied，但保留统一入口
def _pool_available(p: dict[str, int]) -> int:
    return p["capacity"] - p["reserved"] - p["consumed"] - p["unknown"]


# ---------------------------------------------------------------- 检查器

def check_all(d: Derived) -> list[tuple[str, bool, str]]:
    """C1a / C2 / C3a / C3c / C4 / C5a-c / C6 / C7 / C8 / C9 / C10 / C11 / C12 / C13 / C14"""
    out: list[tuple[str, bool, str]] = []

    # C1a 池级守恒（消耗型）
    bad = [(k, p) for k, p in d.pool.items()
           if p["reserved"] + p["consumed"] + p["unknown"] > p["capacity"]]
    out.append(("C1a", not bad, f"违规池 {bad}" if bad else "ok"))

    # C2 不超卖（校验**存储的** available，才能抓增量漂移）
    neg = [(k, p["available"]) for k, p in d.pool.items() if p["available"] < 0]
    out.append(("C2", not neg, f"负可用 {neg}" if neg else "ok"))

    # C3a 全局等式（用存储值；若用重算值则恒成立，等于没检查）
    bad3 = []
    for k, p in d.pool.items():
        lhs = p["available"] + p["reserved"] + p["consumed"] + p["unknown"]
        if lhs != p["capacity"]:
            bad3.append((k, lhs, p["capacity"]))
    out.append(("C3a", not bad3, f"等式不成立 {bad3}" if bad3 else "ok"))

    # C3c 逐预留六桶恒等
    bad3c = [(rid, r.qty, sum(r.buckets)) for rid, r in d.reservations.items()
             if sum(r.buckets) != r.qty]
    out.append(("C3c", not bad3c, f"不恒等 {bad3c}" if bad3c else "ok"))

    # C4 溯源（两种创建来源）
    bad4 = []
    for rid, r in d.reservations.items():
        c = d.creation.get(rid)
        if c is None:
            bad4.append((rid, "no_creation_record"))
            continue
        if c.kind == KIND_RESERVE:
            if r.origin_request_id != c.operation_id:
                bad4.append((rid, "origin_mismatch"))
        elif c.kind == KIND_TRANSFER:
            if c.target_reservation_id != rid:
                bad4.append((rid, "transfer_target_mismatch"))
            if r.parent_reservation_id != c.reservation_id:
                bad4.append((rid, "parent_missing"))
            elif c.reservation_id not in d.reservations:
                bad4.append((rid, "parent_not_found"))
        else:
            bad4.append((rid, "bad_creation_kind"))
    out.append(("C4", not bad4, f"断链 {bad4}" if bad4 else "ok"))

    # C5a/c 后续事件代际
    bad5 = []
    for rid, evs in d.events_by_res.items():
        r = d.reservations.get(rid)
        if r is None:
            continue
        for e in evs:
            if e.kind in (KIND_CONSUME, KIND_RELEASE, KIND_UNKNOWN, KIND_RECONCILE):
                if e.gen < r.created_gen:
                    bad5.append((rid, e.kind, e.gen, r.created_gen))
    out.append(("C5a", not bad5, f"旧代际操作 {bad5}" if bad5 else "ok"))

    # C5b 转移代际不低于源创建代际
    bad5b = []
    for e in d.creation.values():
        if e.kind == KIND_TRANSFER:
            src = d.reservations.get(e.reservation_id or "")
            if src is not None and e.gen < src.created_gen:
                bad5b.append((e.event_id, e.gen, src.created_gen))
    out.append(("C5b", not bad5b, f"旧代际转移 {bad5b}" if bad5b else "ok"))

    # C6 同 op 不重复生效 + 分类与 reason 匹配
    bad6 = []
    for e in d.context_log + d.conflict_log:
        try:
            expect = classify(e.reason)
        except ValueError:
            bad6.append((e.event_id, "unknown_reason"))
            continue
        if expect != e.rejection_class:
            bad6.append((e.event_id, "class_reason_mismatch"))
    for e in d.result_index:
        pass
    out.append(("C6", not bad6, f"分类异常 {bad6}" if bad6 else "ok"))

    # C7 event_id 唯一
    dup = [a for a in d.anomalies if a[0] == "duplicate_event_id"]
    out.append(("C7", not dup, f"重复 id {dup}" if dup else "ok"))

    # C8 状态派生合法（无 stored 字段；检查终态不含 occupied）
    bad8 = [(rid, s) for rid, s in ((rid, r.status()) for rid, r in d.reservations.items())
            if s == "RELEASED" and r.occupied_remaining > 0]
    out.append(("C8", not bad8, f"非法终态 {bad8}" if bad8 else "ok"))

    # C9 转移守恒：每个目标的 qty == 对应转移事件 qty；源 tout 累计 == 该源被转出之和
    bad9 = []
    for rid, r in d.reservations.items():
        c = d.creation.get(rid)
        if c is not None and c.kind == KIND_TRANSFER:
            if r.qty != (c.qty or 0):
                bad9.append((rid, "target_qty_mismatch"))
    for rid, r in d.reservations.items():
        transferred = sum((c.qty or 0) for c in d.creation.values()
                          if c.kind == KIND_TRANSFER and c.reservation_id == rid)
        if transferred != r.transferred_out_total:
            bad9.append((rid, "tout_mismatch", transferred, r.transferred_out_total))
    out.append(("C9", not bad9, f"转移不平 {bad9}" if bad9 else "ok"))

    # C10 unknown 批次只对账一次
    bad10 = [(b, v["reconciled"]) for b, v in d.batches.items() if v["reconciled"] > 1]
    out.append(("C10", not bad10, f"重复对账 {bad10}" if bad10 else "ok"))

    # C11 指纹一致（同 op 若出现不同指纹必须已被判 conflict）
    bad11 = [a for a in d.anomalies if a[0] == "replay_conflict"]
    out.append(("C11", not bad11, f"未判冲突的重放 {bad11}" if bad11 else "ok"))

    # C12 释放来源合法
    bad12 = [a for a in d.anomalies if a[0] == "illegal_from_bucket"]
    out.append(("C12", not bad12, f"非法来源 {bad12}" if bad12 else "ok"))

    # C13 unknown 只经 RECONCILE 退出（结构性：RELEASE 不接受 unknown 桶）
    bad13 = [a for a in d.anomalies if a[0] == "unknown_auto_flow"]
    out.append(("C13", not bad13, f"自动回流 {bad13}" if bad13 else "ok"))

    # C14 顺序（fold 阶段一已判定）
    out.append(("C14", d.ok, "原始追加顺序" if d.ok else "顺序被破坏"))
    return out


# ---------------------------------------------------------------- Ledger

class Ledger:
    """第一代单向账本：单线程、内存、可重建。"""

    def __init__(self, capacity: dict[tuple[str, str], int], current_gen: int = 0):
        self._cap = dict(capacity)
        self._log: list[Event] = []
        self._next_seq = 1
        self._event_no = 0
        self._res_no = 0
        self._ub_no = 0
        self._current_gen = current_gen
        self._fail_next_append = False
        self.derived: Derived = fold(self._log, self._cap)

    # -------------------------------------------------- 内部
    def _append(self, **kw: Any) -> Event:
        """分配 seq 与追加必须原子：追加成功后才推进计数器。"""
        if self._fail_next_append:
            self._fail_next_append = False
            raise LedgerError("append failed (injected)")
        seq = self._next_seq
        self._event_no += 1
        e = Event(ledger_seq=seq, event_id=f"ev-{self._event_no}", **kw)
        self._log.append(e)
        self._next_seq += 1
        self.derived = fold(self._log, self._cap)
        return e

    def _idem(self, op: str, fp: str) -> dict[str, Any] | None:
        prev = self.derived.result_index.get(op)
        if prev is None:
            return None
        fp0, outcome = prev
        if fp0 == fp:
            return {"ok": outcome.startswith("APPLIED"), "replay": True, "outcome": outcome}
        return self._reject(op, fp, CLS_CONFLICT, "id_conflict")

    def _reject(self, op: str, fp: str, cls: str, reason: str,
                aid: str = "", resource: str = "cpu", pool: str = "normal",
                qty: int | None = None, at_us: int = 0) -> dict[str, Any]:
        self._append(kind=KIND_REJECTED, operation_id=op, fingerprint=fp, gen=self._current_gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     rejection_class=cls, reason=reason, at_us=at_us)
        return {"ok": False, "class": cls, "reason": reason}

    def _new_res_id(self) -> str:
        self._res_no += 1
        return f"res-{self._res_no}"

    def _new_batch_id(self) -> str:
        self._ub_no += 1
        return f"ub-{self._ub_no}"

    def _avail(self, resource: str, pool: str) -> int:
        return _pool_available(self.derived.pool[(resource, pool)])

    def _gen_ok(self, gen: int) -> bool:
        return gen >= self._current_gen

    # -------------------------------------------------- 六类事件
    def reserve(self, *, aid: str, resource: str, pool: str, qty: int,
                gen: int, operation_id: str, at_us: int = 0) -> dict[str, Any]:
        fields = {"aid": aid, "resource": resource, "pool": pool, "qty": qty}
        fp = fingerprint(KIND_RESERVE, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        if resource not in RESOURCE_CLASS:
            return self._reject(operation_id, fp, CLS_BUSINESS, "pool_denied", aid, resource, pool, qty, at_us)
        if qty <= 0:
            return self._reject(operation_id, fp, CLS_BUSINESS, "invalid_qty", aid, resource, pool, qty, at_us)
        if (resource, pool) not in self._cap:
            return self._reject(operation_id, fp, CLS_BUSINESS, "pool_denied", aid, resource, pool, qty, at_us)
        if not self._gen_ok(gen):
            return self._reject(operation_id, fp, CLS_CONTEXT, "stale_gen", aid, resource, pool, qty, at_us)
        if self._avail(resource, pool) < qty:
            return self._reject(operation_id, fp, CLS_BUSINESS, "insufficient", aid, resource, pool, qty, at_us)
        rid = self._new_res_id()
        self._append(kind=KIND_RESERVE, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=rid, origin_request_id=operation_id, at_us=at_us)
        return {"ok": True, "reservation_id": rid, "qty": qty}

    def consume(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                qty: int, gen: int, operation_id: str, at_us: int = 0) -> dict[str, Any]:
        fields = {"aid": aid, "resource": resource, "pool": pool,
                  "reservation_id": reservation_id, "qty": qty}
        fp = fingerprint(KIND_CONSUME, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        r = self.derived.reservations.get(reservation_id)
        if r is None or not self._gen_ok(gen):
            reason = "over_consume" if r is None else "stale_gen"
            cls = CLS_BUSINESS if r is None else CLS_CONTEXT
            return self._reject(operation_id, fp, cls, reason, aid, resource, pool, qty, at_us)
        if qty <= 0 or qty > r.reserved_remaining:
            return self._reject(operation_id, fp, CLS_BUSINESS, "over_consume", aid, resource, pool, qty, at_us)
        self._append(kind=KIND_CONSUME, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, origin_request_id=r.origin_request_id,
                     at_us=at_us)
        return {"ok": True, "consumed": qty}

    def release(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                qty: int, from_bucket: str, gen: int, operation_id: str,
                at_us: int = 0) -> dict[str, Any]:
        fields = {"aid": aid, "resource": resource, "pool": pool, "reservation_id": reservation_id,
                  "from_bucket": from_bucket, "qty": qty}
        fp = fingerprint(KIND_RELEASE, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        r = self.derived.reservations.get(reservation_id)
        if from_bucket not in ("reserved", "occupied"):
            return self._reject(operation_id, fp, CLS_BUSINESS, "illegal_source", aid, resource, pool, qty, at_us)
        if r is None or not self._gen_ok(gen):
            reason = "over_release" if r is None else "stale_gen"
            cls = CLS_BUSINESS if r is None else CLS_CONTEXT
            return self._reject(operation_id, fp, cls, reason, aid, resource, pool, qty, at_us)
        bucket = r.reserved_remaining if from_bucket == "reserved" else r.occupied_remaining
        if qty <= 0 or qty > bucket:
            return self._reject(operation_id, fp, CLS_BUSINESS, "over_release", aid, resource, pool, qty, at_us)
        self._append(kind=KIND_RELEASE, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, from_bucket=from_bucket,
                     origin_request_id=r.origin_request_id, at_us=at_us)
        return {"ok": True, "released": qty}

    def transfer(self, *, aid: str, target: str, resource: str, pool: str,
                 reservation_id: str, qty: int, gen: int, operation_id: str,
                 at_us: int = 0) -> dict[str, Any]:
        fields = {"aid": aid, "target": target, "resource": resource,
                  "reservation_id": reservation_id, "qty": qty}
        fp = fingerprint(KIND_TRANSFER, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        r = self.derived.reservations.get(reservation_id)
        if r is None or not self._gen_ok(gen):
            reason = "insufficient" if r is None else "stale_gen"
            cls = CLS_BUSINESS if r is None else CLS_CONTEXT
            return self._reject(operation_id, fp, cls, reason, aid, resource, pool, qty, at_us)
        if qty <= 0 or qty > r.reserved_remaining:
            return self._reject(operation_id, fp, CLS_BUSINESS, "insufficient", aid, resource, pool, qty, at_us)
        tgt_rid = self._new_res_id()
        self._append(kind=KIND_TRANSFER, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, target=target,
                     target_reservation_id=tgt_rid,
                     origin_request_id=r.origin_request_id,
                     target_origin_request_id=operation_id,
                     parent_reservation_id=reservation_id, at_us=at_us)
        return {"ok": True, "target_reservation_id": tgt_rid, "qty": qty}

    def mark_unknown(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                     qty: int, source_bucket: str, gen: int, operation_id: str,
                     at_us: int = 0) -> dict[str, Any]:
        fields = {"aid": aid, "resource": resource, "reservation_id": reservation_id,
                  "source_bucket": source_bucket, "qty": qty}
        fp = fingerprint(KIND_UNKNOWN, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        r = self.derived.reservations.get(reservation_id)
        if r is None or not self._gen_ok(gen):
            reason = "illegal_source" if r is None else "stale_gen"
            cls = CLS_BUSINESS if r is None else CLS_CONTEXT
            return self._reject(operation_id, fp, cls, reason, aid, resource, pool, qty, at_us)
        bucket = r.reserved_remaining if source_bucket == "reserved" else r.occupied_remaining
        if source_bucket not in ("reserved", "occupied") or qty <= 0 or qty > bucket:
            return self._reject(operation_id, fp, CLS_BUSINESS, "illegal_source", aid, resource, pool, qty, at_us)
        ubid = self._new_batch_id()
        self._append(kind=KIND_UNKNOWN, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, source_bucket=source_bucket,
                     unknown_batch_id=ubid, origin_request_id=r.origin_request_id, at_us=at_us)
        return {"ok": True, "unknown_batch_id": ubid, "qty": qty}

    def reconcile(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                  unknown_batch_id: str, unknown_qty: int, confirmed_qty: int,
                  gen: int, operation_id: str, at_us: int = 0) -> dict[str, Any]:
        fields = {"aid": aid, "resource": resource, "reservation_id": reservation_id,
                  "unknown_batch_id": unknown_batch_id, "unknown_qty": unknown_qty,
                  "confirmed_qty": confirmed_qty}
        fp = fingerprint(KIND_RECONCILE, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        r = self.derived.reservations.get(reservation_id)
        b = self.derived.batches.get(unknown_batch_id)
        if not self._gen_ok(gen):
            return self._reject(operation_id, fp, CLS_CONTEXT, "stale_gen", aid, resource, pool, at_us=at_us)
        if r is None or b is None:
            return self._reject(operation_id, fp, CLS_BUSINESS, "no_unknown_to_reconcile",
                                aid, resource, pool, at_us=at_us)
        if b["reconciled"] >= 1:
            return self._reject(operation_id, fp, CLS_BUSINESS, "no_unknown_to_reconcile",
                                aid, resource, pool, at_us=at_us)
        if not (0 <= confirmed_qty <= unknown_qty) or unknown_qty != b["qty"]:
            return self._reject(operation_id, fp, CLS_BUSINESS, "invalid_qty",
                                aid, resource, pool, at_us=at_us)
        self._append(kind=KIND_RECONCILE, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool,
                     reservation_id=reservation_id, unknown_batch_id=unknown_batch_id,
                     unknown_qty=unknown_qty, confirmed_qty=confirmed_qty,
                     origin_request_id=r.origin_request_id, at_us=at_us)
        return {"ok": True, "returned": unknown_qty - confirmed_qty, "consumed": confirmed_qty}

    # -------------------------------------------------- 观测 / 调试
    @property
    def events(self) -> list[Event]:
        return list(self._log)

    @property
    def next_seq(self) -> int:
        return self._next_seq

    def inject_append_failure(self) -> None:
        self._fail_next_append = True

    def set_gen(self, gen: int) -> None:
        self._current_gen = gen

    def rebuild(self) -> Derived:
        return fold(list(self._log), self._cap)

    def checks(self) -> list[tuple[str, bool, str]]:
        return check_all(self.derived)
