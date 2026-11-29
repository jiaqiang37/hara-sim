"""HARA Resource Ledger — 第一阶段实现（独立模块）

范围（严格）：
- 资源：cpu / bus，均为 **消耗型 Consumable**
- 事件：RESERVE / CONSUME / RELEASE / TRANSFER / MARK_UNKNOWN / RECONCILE（+ REJECTED 审计记录）
- 不接入 Executor，不迁移 BootAllocator / ResourceRegistry / LeaseManager
- 占用型（ram/slot）**未实现**

023 修订要点（合并 GPT + Opus 5.5 两份审计）：
  1. 代际实时校验：五类操作都检查 gen >= 预留的 created_gen；current_gen 单调不回退
  2. 归属校验：reservation 存在 + resource/pool/aid 与预留一致（参数不得决定更新目标）
  3. 六桶非负：C3d 单独检查每个桶 ≥ 0（不只查六桶之和）
  4. CONTEXT 参与幂等：上下文拒绝后换参数重试 → ID_CONFLICT（不得绕过）
  5. 创建 ID 唯一：重复 reservation_id / unknown_batch_id 记异常，不静默覆盖
  6. available 改为**纯累加**（不再事后重算），C2/C3a 校验存储值才有意义
  7. C4 补数量约束、C5c 独立实现、C10 边界、C11 区分冲突与损坏日志

依赖：仅标准库。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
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

# 029：允许进入 _apply 的业务事件类型白名单。
# REJECTED 不在此列——它由 fold() 的拒绝分支处理，不经过 _apply。
APPLICABLE_KINDS = frozenset({
    KIND_RESERVE, KIND_CONSUME, KIND_RELEASE,
    KIND_TRANSFER, KIND_UNKNOWN, KIND_RECONCILE,
})

CLS_BUSINESS = "BUSINESS"
CLS_CONTEXT = "CONTEXT"
CLS_CONFLICT = "ID_CONFLICT"

BUSINESS_REASONS = frozenset({
    "insufficient", "invalid_qty", "pool_denied", "over_consume", "over_release",
    "illegal_source", "no_unknown_to_reconcile",
    # 023 新增（归属类）
    "reservation_not_found", "resource_mismatch", "pool_mismatch", "not_owner",
    "unknown_batch_mismatch",
})
CONTEXT_REASONS = frozenset({
    "stale_gen", "gen_expired", "rate_limited", "coordinator_unavailable",
    # 023 新增
    "gen_too_old_for_reservation",
})
CONFLICT_REASONS = frozenset({"id_conflict"})


def classify(reason: str) -> str:
    if reason in BUSINESS_REASONS:
        return CLS_BUSINESS
    if reason in CONTEXT_REASONS:
        return CLS_CONTEXT
    if reason in CONFLICT_REASONS:
        return CLS_CONFLICT
    raise ValueError(f"未知拒绝原因：{reason}")


class LedgerError(RuntimeError):
    """账本损坏（追加失败 / 顺序破坏 / 代际回退）。"""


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
    context_fp: dict[str, str] = field(default_factory=dict)   # op -> 最近一次上下文拒绝指纹
    business_log: list[Event] = field(default_factory=list)   # 025：业务拒绝事件（供 C6 全类覆盖）
    not_applied: list[tuple] = field(default_factory=list)    # 025：记录但未应用的事件

    def available(self, resource: str, pool: str) -> int:
        return self.pool[(resource, pool)]["available"]


# ---------------------------------------------------------------- 折叠

def _blank_pool(cap: dict[tuple[str, str], int]) -> dict[tuple[str, str], dict[str, int]]:
    return {
        key: {"capacity": c, "reserved": 0, "consumed": 0, "unknown": 0, "available": c}
        for key, c in cap.items()
    }


def fold(events: list[Event], cap: dict[tuple[str, str], int]) -> Derived:
    """按原始追加顺序折叠；先校验 ledger_seq 与位置一一对应，失败即拒绝派生。"""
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
                d.context_fp[e.operation_id] = e.fingerprint
            elif cls == CLS_BUSINESS:
                d.business_log.append(e)                      # 025：供 C6 检查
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

        if _apply(d, e):                                  # 025：未应用不得进 APPLIED
            d.result_index[e.operation_id] = (e.fingerprint, "APPLIED:" + e.event_id)
        else:
            d.not_applied.append((e.operation_id, e.event_id))

    return d


def _op_precheck(d: Derived, e: Event, r: Reservation) -> tuple | None:
    """028：RELEASE / TRANSFER / MARK_UNKNOWN / RECONCILE 的通用前置校验。

    返回 None 表示通过；返回 anomaly 元组表示失败（调用方 return False）。
    所有校验必须发生在**任何写入之前**（含 events_by_res）。
    """
    if e.kind == KIND_RELEASE:
        if e.from_bucket not in ("reserved", "occupied"):
            return ("illegal_from_bucket", e.event_id, e.from_bucket)
        q = e.qty if e.qty is not None else 0
        if q <= 0:
            return ("release_invalid_qty", e.event_id, q)
        bucket = r.reserved_remaining if e.from_bucket == "reserved" else r.occupied_remaining
        if q > bucket:
            return ("release_over_bucket", e.event_id, q, e.from_bucket, bucket)
        return None

    if e.kind == KIND_TRANSFER:
        tgt_id = e.target_reservation_id or ""
        if not tgt_id or tgt_id == "?":
            return ("transfer_invalid_target", e.event_id, tgt_id)
        if not e.target:
            return ("transfer_invalid_target", e.event_id, "empty_aid")
        if tgt_id in d.reservations:
            return ("duplicate_creation_id", tgt_id)
        q = e.qty if e.qty is not None else 0
        if q <= 0:
            return ("transfer_invalid_qty", e.event_id, q)
        if q > r.reserved_remaining:
            return ("transfer_insufficient", e.event_id, q, r.reserved_remaining)
        return None

    if e.kind == KIND_UNKNOWN:
        ubid = e.unknown_batch_id or ""
        if not ubid or ubid == "?":
            return ("unknown_invalid_batch_id", e.event_id, ubid)
        if ubid in d.batches:
            return ("duplicate_unknown_batch_id", ubid)
        if e.source_bucket not in ("reserved", "occupied"):
            return ("illegal_source_bucket", e.event_id, e.source_bucket)
        q = e.qty if e.qty is not None else 0
        if q <= 0:
            return ("unknown_invalid_qty", e.event_id, q)
        bucket = r.reserved_remaining if e.source_bucket == "reserved" else r.occupied_remaining
        if q > bucket:
            return ("unknown_over_bucket", e.event_id, q, e.source_bucket, bucket)
        return None

    return _reconcile_precheck(d, e, r)


def _reconcile_precheck(d: Derived, e: Event, r: Reservation) -> tuple | None:
    """027：与 Ledger.reconcile() 对等的校验；通过返回 None，失败返回 anomaly 元组。"""
    ubid = e.unknown_batch_id or "?"
    b = d.batches.get(ubid)
    uq = e.unknown_qty if e.unknown_qty is not None else 0
    cq = e.confirmed_qty if e.confirmed_qty is not None else 0
    if b is None:
        return ("reconcile_batch_missing", e.event_id, ubid)
    if b["reservation_id"] != e.reservation_id:
        return ("reconcile_batch_foreign", e.event_id, ubid, b["reservation_id"],
                e.reservation_id)
    if b["reconciled"] >= 1:
        return ("reconcile_duplicate", e.event_id, ubid, b["reconciled"])
    if uq <= 0:
        return ("reconcile_invalid_qty", e.event_id, uq)
    if uq != b["qty"]:
        return ("reconcile_qty_mismatch", e.event_id, uq, b["qty"])
    if not (0 <= cq <= uq):
        return ("reconcile_invalid_confirm", e.event_id, cq, uq)
    p = d.pool[(r.resource, r.pool)]
    if r.unknown_remaining < uq or p["unknown"] < uq:
        return ("reconcile_unknown_insufficient", e.event_id,
                r.unknown_remaining, p["unknown"], uq)
    return None


def _apply(d: Derived, e: Event) -> bool:
    """available 一律**累加**维护（023），不再事后重算。

    029：类型合法性是**第一道**校验——未知 kind 必须在任何查找与写入之前拒绝，
    否则会污染 events_by_res（有效业务溯源）。
    """
    if e.kind not in APPLICABLE_KINDS:
        d.anomalies.append(("unknown_kind", e.event_id, e.kind))
        return False

    if e.kind == KIND_RESERVE:
        rid = e.reservation_id or "?"
        if rid in d.reservations:
            d.anomalies.append(("duplicate_creation_id", rid))
            return False
        r = Reservation(reservation_id=rid, aid=e.aid, resource=e.resource, pool=e.pool,
                        qty=e.qty or 0, reserved_remaining=e.qty or 0,
                        origin_request_id=e.operation_id, created_gen=e.gen)
        d.reservations[rid] = r
        d.creation[rid] = e
        d.events_by_res.setdefault(rid, []).append(e)
        p = d.pool[(e.resource, e.pool)]
        p["reserved"] += e.qty or 0
        p["available"] -= e.qty or 0
        return True

    rid = e.reservation_id
    if rid is None or rid not in d.reservations:
        d.anomalies.append(("event_without_reservation", e.event_id, rid))
        return False
    r = d.reservations[rid]

    # 026 P0-1：归属校验必须在**任何状态变更之前**（否则会污染池账本/六桶）
    if e.aid != r.aid or e.resource != r.resource or e.pool != r.pool:
        d.anomalies.append((
            "attribution_mismatch", e.event_id,
            ("aid", e.aid, r.aid),
            ("resource", e.resource, r.resource),
            ("pool", e.pool, r.pool),
        ))
        return False

    # 027：RECONCILE 的全部校验必须在**任何写入之前**（含 events_by_res 溯源）
    if e.kind in (KIND_RECONCILE, KIND_RELEASE, KIND_TRANSFER, KIND_UNKNOWN):
        bad = _op_precheck(d, e, r)
        if bad is not None:
            d.anomalies.append(bad)
            return False

    d.events_by_res.setdefault(rid, []).append(e)
    p = d.pool[(r.resource, r.pool)]           # 用预留自身的 resource/pool
    q = e.qty or 0

    if e.kind == KIND_CONSUME:
        r.reserved_remaining -= q
        r.consumed_total += q
        p["reserved"] -= q
        p["consumed"] += q

    elif e.kind == KIND_RELEASE:
        # 028：校验已前移（_op_precheck），此处只应用
        if e.from_bucket == "reserved":
            r.reserved_remaining -= q
            r.released_total += q
            p["reserved"] -= q
            p["available"] += q
        else:                                  # occupied
            r.occupied_remaining -= q
            r.released_total += q
            p["available"] += q

    elif e.kind == KIND_TRANSFER:
        tgt_id = e.target_reservation_id or "?"
        r.reserved_remaining -= q
        r.transferred_out_total += q
        p["reserved"] -= q
        tgt = Reservation(reservation_id=tgt_id, aid=e.target or "?",
                          resource=r.resource, pool=r.pool,   # 026：目标强制继承源的 resource/pool
                          qty=q, reserved_remaining=q,
                          origin_request_id=e.target_origin_request_id or e.operation_id,
                          parent_reservation_id=rid, created_gen=e.gen)
        d.reservations[tgt_id] = tgt
        d.creation[tgt_id] = e
        d.events_by_res.setdefault(tgt_id, []).append(e)
        p["reserved"] += q

    elif e.kind == KIND_UNKNOWN:
        ubid = e.unknown_batch_id or "?"
        src = e.source_bucket or "reserved"
        if src == "reserved":
            r.reserved_remaining -= q
            p["reserved"] -= q
        else:
            r.occupied_remaining -= q
        r.unknown_remaining += q
        p["unknown"] += q
        d.batches[ubid] = {"reservation_id": rid, "qty": q, "reconciled": 0,
                           "aid": e.aid, "resource": e.resource, "pool": e.pool}

    elif e.kind == KIND_RECONCILE:
        # 已通过 _reconcile_precheck，此处只做应用
        uq = e.unknown_qty if e.unknown_qty is not None else 0
        cq = e.confirmed_qty if e.confirmed_qty is not None else 0
        b = d.batches[e.unknown_batch_id or "?"]
        rq = uq - cq
        r.unknown_remaining -= uq
        r.consumed_total += cq
        r.released_total += rq
        p["unknown"] -= uq
        p["consumed"] += cq
        p["available"] += rq
        b["reconciled"] += 1

    else:
        d.anomalies.append(("unknown_kind", e.event_id, e.kind))
        return False
    return True


# ---------------------------------------------------------------- 检查器

def check_all(d: Derived) -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []

    # C1a 池级守恒
    bad = [(k, p) for k, p in d.pool.items()
           if p["reserved"] + p["consumed"] + p["unknown"] > p["capacity"]]
    out.append(("C1a", not bad, f"违规池 {bad}" if bad else "ok"))

    # C2 不超卖（存储值）
    neg = [(k, p["available"]) for k, p in d.pool.items() if p["available"] < 0]
    out.append(("C2", not neg, f"负可用 {neg}" if neg else "ok"))

    # C2b 池级各余额非负（026 新增；C2 定义仅为 available>=0，不改其语义）
    neg2 = []
    for k, pp in d.pool.items():
        for fld in ("available", "reserved", "consumed", "unknown"):
            if pp[fld] < 0:
                neg2.append((k, fld, pp[fld]))
    out.append(("C2b", not neg2, f"池级负余额 {neg2}" if neg2 else "ok"))

    # C3a 全局等式（存储值；available 现为纯累加，可抓漏更新）
    bad3 = []
    for k, p in d.pool.items():
        lhs = p["available"] + p["reserved"] + p["consumed"] + p["unknown"]
        if lhs != p["capacity"]:
            bad3.append((k, lhs, p["capacity"]))
    out.append(("C3a", not bad3, f"等式不成立 {bad3}" if bad3 else "ok"))

    # C3c 逐预留六桶之和 == qty
    bad3c = [(rid, r.qty, sum(r.buckets)) for rid, r in d.reservations.items()
             if sum(r.buckets) != r.qty]
    out.append(("C3c", not bad3c, f"不恒等 {bad3c}" if bad3c else "ok"))

    # C3d 每个桶非负（023 新增；总和不变但某桶为负也能抓）
    bad3d = [(rid, r.buckets) for rid, r in d.reservations.items()
             if any(b < 0 for b in r.buckets)]
    out.append(("C3d", not bad3d, f"负桶 {bad3d}" if bad3d else "ok"))

    # C4 双来源溯源 + 数量约束（023 全量）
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
            # 025：目标 origin 必须等于该 TRANSFER 的 operation_id（否则只校验两边相等会自证）
            if c.target_origin_request_id != c.operation_id:
                bad4.append((rid, "target_origin_not_transfer_op",
                             c.target_origin_request_id, c.operation_id))
            if r.origin_request_id != c.target_origin_request_id:
                bad4.append((rid, "target_origin_mismatch"))
            parent = d.reservations.get(c.reservation_id)
            if parent is None:
                bad4.append((rid, "parent_not_found"))
            else:
                transferred = sum((x.qty or 0) for x in d.creation.values()
                                  if x.kind == KIND_TRANSFER and x.reservation_id == parent.reservation_id)
                if transferred > parent.qty:
                    bad4.append((rid, "transfer_qty_exceeds_parent",
                                 transferred, parent.qty))
                if (c.qty or 0) > parent.qty:
                    bad4.append((rid, "target_qty_exceeds_parent"))
        else:
            bad4.append((rid, "bad_creation_kind"))
        # 后续事件继承 origin（TRANSFER 是目标侧的创建事件，其 origin 属源侧，需豁免）
        for e in d.events_by_res.get(rid, []):
            if e.kind in (KIND_CONSUME, KIND_RELEASE, KIND_UNKNOWN, KIND_RECONCILE):
                if e.origin_request_id != r.origin_request_id:      # 025：None 不再合法
                    bad4.append((rid, "origin_not_inherited", e.event_id))
    out.append(("C4", not bad4, f"断链 {bad4}" if bad4 else "ok"))

    # C5a 后续事件代际 >= 创建代际
    bad5 = []
    for rid, evs in d.events_by_res.items():
        r = d.reservations.get(rid)
        if r is None:
            continue
        for e in evs:
            if e.kind in (KIND_CONSUME, KIND_RELEASE, KIND_TRANSFER, KIND_UNKNOWN, KIND_RECONCILE):
                if e.gen < r.created_gen:
                    bad5.append((rid, e.kind, e.gen, r.created_gen))
    out.append(("C5a", not bad5, f"旧代际操作 {bad5}" if bad5 else "ok"))

    # C5b TRANSFER.gen >= 源 created_gen
    bad5b = []
    for e in d.creation.values():
        if e.kind == KIND_TRANSFER:
            src = d.reservations.get(e.reservation_id or "")
            if src is not None and e.gen < src.created_gen:
                bad5b.append((e.event_id, e.gen, src.created_gen))
    out.append(("C5b", not bad5b, f"旧代际转移 {bad5b}" if bad5b else "ok"))

    # C5c 目标 created_gen == TRANSFER.gen（023 独立实现）
    bad5c = []
    for rid, c in d.creation.items():
        if c.kind == KIND_TRANSFER:
            r = d.reservations.get(rid)
            if r is not None and r.created_gen != c.gen:
                bad5c.append((rid, r.created_gen, c.gen))
    out.append(("C5c", not bad5c, f"目标代际不符 {bad5c}" if bad5c else "ok"))

    # C6 分类与 reason 匹配
    bad6 = []
    for e in d.business_log + d.context_log + d.conflict_log:   # 025：三类全覆盖
        try:
            expect = classify(e.reason)
        except ValueError:
            bad6.append((e.event_id, "unknown_reason"))
            continue
        if expect != e.rejection_class:
            bad6.append((e.event_id, "class_reason_mismatch"))
    out.append(("C6", not bad6, f"分类异常 {bad6}" if bad6 else "ok"))

    # C7 event_id / 创建 ID 唯一
    dup = [a for a in d.anomalies
           if a[0] in ("duplicate_event_id", "duplicate_creation_id", "duplicate_unknown_batch_id")]
    out.append(("C7", not dup, f"重复 ID {dup}" if dup else "ok"))

    # C8 状态派生合法
    bad8 = [(rid, s) for rid, s in ((rid, r.status()) for rid, r in d.reservations.items())
            if s == "RELEASED" and r.occupied_remaining > 0]
    out.append(("C8", not bad8, f"非法终态 {bad8}" if bad8 else "ok"))

    # C9 TRANSFER 守恒
    bad9 = []
    for rid, r in d.reservations.items():
        c = d.creation.get(rid)
        if c is not None and c.kind == KIND_TRANSFER and r.qty != (c.qty or 0):
            bad9.append((rid, "target_qty_mismatch"))
    for rid, r in d.reservations.items():
        transferred = sum((c.qty or 0) for c in d.creation.values()
                          if c.kind == KIND_TRANSFER and c.reservation_id == rid)
        if transferred != r.transferred_out_total:
            bad9.append((rid, "tout_mismatch", transferred, r.transferred_out_total))
    out.append(("C9", not bad9, f"转移不平 {bad9}" if bad9 else "ok"))

    # C10 批次只允许 0 或 1 次对账（023 边界）
    bad10 = [(b, v["reconciled"]) for b, v in d.batches.items() if v["reconciled"] not in (0, 1)]
    out.append(("C10", not bad10, f"对账次数异常 {bad10}" if bad10 else "ok"))

    # C11 区分：正常冲突 vs 损坏日志（023）
    bad11 = []
    for a in d.anomalies:
        if a[0] == "replay_conflict":
            bad11.append(("corrupt_log", a[1]))
    for e in d.conflict_log:
        if e.operation_id not in d.result_index and e.operation_id not in d.context_fp:
            bad11.append(("conflict_without_prior", e.event_id))
    out.append(("C11", not bad11, f"冲突语义异常 {bad11}" if bad11 else "ok"))

    # C12 释放来源合法
    bad12 = [a for a in d.anomalies if a[0] == "illegal_from_bucket"]
    out.append(("C12", not bad12, f"非法来源 {bad12}" if bad12 else "ok"))

    # C13 UNKNOWN 只经 RECONCILE 退出（结构性）
    bad13 = [a for a in d.anomalies if a[0] == "unknown_auto_flow"]
    out.append(("C13", not bad13, f"自动回流 {bad13}" if bad13 else "ok"))

    # C14 顺序完整性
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
        self._conflict_index: dict[str, set[str]] = {}
        self.derived: Derived = fold(self._log, self._cap)

    # -------------------------------------------------- 内部
    def _append(self, **kw: Any) -> Event:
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
        if prev is not None:
            fp0, outcome = prev
            if fp0 == fp:
                return {"ok": outcome.startswith("APPLIED"), "replay": True, "outcome": outcome}
            return self._reject(op, fp, CLS_CONFLICT, "id_conflict")
        # 023：上下文拒绝参与幂等——换参数重试必须 ID_CONFLICT
        ctx_fp = self.derived.context_fp.get(op)
        if ctx_fp is not None and ctx_fp != fp:
            return self._reject(op, fp, CLS_CONFLICT, "id_conflict")
        # 同 op 同指纹的上下文拒绝：允许再次尝试（换新 gen 后应能执行），不新增事件
        if ctx_fp is not None and ctx_fp == fp:
            return None
        # 已判过冲突且指纹相同：返回同一冲突结果
        if fp in self._conflict_index.get(op, set()):
            return {"ok": False, "replay": True, "class": CLS_CONFLICT}
        return None

    def _reject(self, op: str, fp: str, cls: str, reason: str,
                aid: str = "", resource: str = "cpu", pool: str = "normal",
                qty: int | None = None, at_us: int = 0,
                gen: int | None = None) -> dict[str, Any]:
        # 025：拒绝记录必须保留**原始请求**携带的 gen，不得用 current_gen 覆盖
        req_gen = gen if gen is not None else getattr(self, "_req_gen", self._current_gen)
        self._append(kind=KIND_REJECTED, operation_id=op, fingerprint=fp,
                     gen=req_gen, aid=aid, resource=resource, pool=pool,
                     qty=qty, rejection_class=cls, reason=reason, at_us=at_us)
        if cls == CLS_CONFLICT:
            self._conflict_index.setdefault(op, set()).add(fp)
        return {"ok": False, "class": cls, "reason": reason}

    def _new_res_id(self) -> str:
        self._res_no += 1
        return f"res-{self._res_no}"

    def _new_batch_id(self) -> str:
        self._ub_no += 1
        return f"ub-{self._ub_no}"

    def _avail(self, resource: str, pool: str) -> int:
        p = self.derived.pool[(resource, pool)]
        return p["available"]

    def _guard(self, op: str, fp: str, reason_ctx: dict[str, Any]) -> dict[str, Any] | None:
        """023：所有操作共用的实时校验（归属 → 代际 → 归属业务）。"""
        rid = reason_ctx["reservation_id"]
        aid = reason_ctx["aid"]
        resource = reason_ctx["resource"]
        pool = reason_ctx["pool"]
        gen = reason_ctx["gen"]
        qty = reason_ctx.get("qty")
        at_us = reason_ctx.get("at_us", 0)
        r = self.derived.reservations.get(rid)
        if r is None:
            return self._reject(op, fp, CLS_BUSINESS, "reservation_not_found",
                                aid, resource, pool, qty, at_us)
        if resource != r.resource:
            return self._reject(op, fp, CLS_BUSINESS, "resource_mismatch",
                                aid, resource, r.pool, qty, at_us)
        if pool != r.pool:
            return self._reject(op, fp, CLS_BUSINESS, "pool_mismatch",
                                aid, resource, r.pool, qty, at_us)
        if aid != r.aid:
            return self._reject(op, fp, CLS_BUSINESS, "not_owner",
                                aid, resource, r.pool, qty, at_us)
        if gen < self._current_gen:
            return self._reject(op, fp, CLS_CONTEXT, "stale_gen",
                                aid, resource, r.pool, qty, at_us)
        if gen < r.created_gen:
            return self._reject(op, fp, CLS_CONTEXT, "gen_too_old_for_reservation",
                                aid, resource, r.pool, qty, at_us)
        return None

    # -------------------------------------------------- 六类事件
    def reserve(self, *, aid: str, resource: str, pool: str, qty: int,
                gen: int, operation_id: str, at_us: int = 0) -> dict[str, Any]:
        self._req_gen = gen          # 025：供 _reject 记录原始 gen
        fields = {"aid": aid, "resource": resource, "pool": pool, "qty": qty}
        fp = fingerprint(KIND_RESERVE, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        if resource not in RESOURCE_CLASS or (resource, pool) not in self._cap:
            return self._reject(operation_id, fp, CLS_BUSINESS, "pool_denied", aid, resource, pool, qty, at_us)
        if qty <= 0:
            return self._reject(operation_id, fp, CLS_BUSINESS, "invalid_qty", aid, resource, pool, qty, at_us)
        if gen < self._current_gen:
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
        self._req_gen = gen          # 025：供 _reject 记录原始 gen
        fields = {"aid": aid, "resource": resource, "pool": pool,
                  "reservation_id": reservation_id, "qty": qty}
        fp = fingerprint(KIND_CONSUME, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        g = self._guard(operation_id, fp, dict(reservation_id=reservation_id, aid=aid,
                                               resource=resource, pool=pool, gen=gen,
                                               qty=qty, at_us=at_us))
        if g is not None:
            return g
        r = self.derived.reservations[reservation_id]
        if qty <= 0 or qty > r.reserved_remaining:
            return self._reject(operation_id, fp, CLS_BUSINESS, "over_consume",
                                aid, resource, pool, qty, at_us)
        self._append(kind=KIND_CONSUME, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, origin_request_id=r.origin_request_id,
                     at_us=at_us)
        return {"ok": True, "consumed": qty}

    def release(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                qty: int, from_bucket: str, gen: int, operation_id: str,
                at_us: int = 0) -> dict[str, Any]:
        self._req_gen = gen          # 025：供 _reject 记录原始 gen
        fields = {"aid": aid, "resource": resource, "pool": pool,
                  "reservation_id": reservation_id, "from_bucket": from_bucket, "qty": qty}
        fp = fingerprint(KIND_RELEASE, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        if from_bucket not in ("reserved", "occupied"):
            return self._reject(operation_id, fp, CLS_BUSINESS, "illegal_source",
                                aid, resource, pool, qty, at_us)
        g = self._guard(operation_id, fp, dict(reservation_id=reservation_id, aid=aid,
                                               resource=resource, pool=pool, gen=gen,
                                               qty=qty, at_us=at_us))
        if g is not None:
            return g
        r = self.derived.reservations[reservation_id]
        bucket = r.reserved_remaining if from_bucket == "reserved" else r.occupied_remaining
        if qty <= 0 or qty > bucket:
            return self._reject(operation_id, fp, CLS_BUSINESS, "over_release",
                                aid, resource, pool, qty, at_us)
        self._append(kind=KIND_RELEASE, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, from_bucket=from_bucket,
                     origin_request_id=r.origin_request_id, at_us=at_us)
        return {"ok": True, "released": qty}

    def transfer(self, *, aid: str, target: str, resource: str, pool: str,
                 reservation_id: str, qty: int, gen: int, operation_id: str,
                 at_us: int = 0) -> dict[str, Any]:
        self._req_gen = gen          # 025：供 _reject 记录原始 gen
        fields = {"aid": aid, "target": target, "resource": resource,
                  "reservation_id": reservation_id, "qty": qty}
        fp = fingerprint(KIND_TRANSFER, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        g = self._guard(operation_id, fp, dict(reservation_id=reservation_id, aid=aid,
                                               resource=resource, pool=pool, gen=gen,
                                               qty=qty, at_us=at_us))
        if g is not None:
            return g
        r = self.derived.reservations[reservation_id]
        if qty <= 0 or qty > r.reserved_remaining:
            return self._reject(operation_id, fp, CLS_BUSINESS, "insufficient",
                                aid, resource, pool, qty, at_us)
        tgt = self._new_res_id()
        self._append(kind=KIND_TRANSFER, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, target=target,
                     target_reservation_id=tgt,
                     origin_request_id=r.origin_request_id,
                     target_origin_request_id=operation_id,
                     parent_reservation_id=reservation_id, at_us=at_us)
        return {"ok": True, "target_reservation_id": tgt, "qty": qty}

    def mark_unknown(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                     qty: int, source_bucket: str, gen: int, operation_id: str,
                     at_us: int = 0) -> dict[str, Any]:
        self._req_gen = gen          # 025：供 _reject 记录原始 gen
        fields = {"aid": aid, "resource": resource, "reservation_id": reservation_id,
                  "source_bucket": source_bucket, "qty": qty}
        fp = fingerprint(KIND_UNKNOWN, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        if source_bucket not in ("reserved", "occupied"):
            return self._reject(operation_id, fp, CLS_BUSINESS, "illegal_source",
                                aid, resource, pool, qty, at_us)
        g = self._guard(operation_id, fp, dict(reservation_id=reservation_id, aid=aid,
                                               resource=resource, pool=pool, gen=gen,
                                               qty=qty, at_us=at_us))
        if g is not None:
            return g
        r = self.derived.reservations[reservation_id]
        bucket = r.reserved_remaining if source_bucket == "reserved" else r.occupied_remaining
        if qty <= 0 or qty > bucket:
            return self._reject(operation_id, fp, CLS_BUSINESS, "illegal_source",
                                aid, resource, pool, qty, at_us)
        ubid = self._new_batch_id()
        self._append(kind=KIND_UNKNOWN, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool, qty=qty,
                     reservation_id=reservation_id, source_bucket=source_bucket,
                     unknown_batch_id=ubid, origin_request_id=r.origin_request_id, at_us=at_us)
        return {"ok": True, "unknown_batch_id": ubid, "qty": qty}

    def reconcile(self, *, aid: str, resource: str, pool: str, reservation_id: str,
                  unknown_batch_id: str, unknown_qty: int, confirmed_qty: int,
                  gen: int, operation_id: str, at_us: int = 0) -> dict[str, Any]:
        self._req_gen = gen          # 025：供 _reject 记录原始 gen
        fields = {"aid": aid, "resource": resource, "reservation_id": reservation_id,
                  "unknown_batch_id": unknown_batch_id, "unknown_qty": unknown_qty,
                  "confirmed_qty": confirmed_qty}
        fp = fingerprint(KIND_RECONCILE, fields)
        hit = self._idem(operation_id, fp)
        if hit is not None:
            return hit
        g = self._guard(operation_id, fp, dict(reservation_id=reservation_id, aid=aid,
                                               resource=resource, pool=pool, gen=gen,
                                               qty=unknown_qty, at_us=at_us))
        if g is not None:
            return g
        b = self.derived.batches.get(unknown_batch_id)
        if b is None or b["reservation_id"] != reservation_id:
            return self._reject(operation_id, fp, CLS_BUSINESS, "unknown_batch_mismatch",
                                aid, resource, pool, unknown_qty, at_us)
        if b["reconciled"] >= 1:
            return self._reject(operation_id, fp, CLS_BUSINESS, "no_unknown_to_reconcile",
                                aid, resource, pool, unknown_qty, at_us)
        if not (0 <= confirmed_qty <= unknown_qty) or unknown_qty != b["qty"]:
            return self._reject(operation_id, fp, CLS_BUSINESS, "invalid_qty",
                                aid, resource, pool, unknown_qty, at_us)
        r = self.derived.reservations[reservation_id]
        self._append(kind=KIND_RECONCILE, operation_id=operation_id, fingerprint=fp, gen=gen,
                     aid=aid, resource=resource, pool=pool,
                     reservation_id=reservation_id, unknown_batch_id=unknown_batch_id,
                     unknown_qty=unknown_qty, confirmed_qty=confirmed_qty,
                     origin_request_id=r.origin_request_id, at_us=at_us)
        return {"ok": True, "returned": unknown_qty - confirmed_qty,
                "consumed": confirmed_qty}

    # -------------------------------------------------- 观测
    @property
    def events(self) -> list[Event]:
        return list(self._log)

    @property
    def next_seq(self) -> int:
        return self._next_seq

    @property
    def current_gen(self) -> int:
        return self._current_gen

    def inject_append_failure(self) -> None:
        self._fail_next_append = True

    def set_gen(self, gen: int) -> None:
        """023：代际只增不减。回退是协议错误，直接抛。"""
        if gen < self._current_gen:
            raise LedgerError(
                f"gen 回退被禁止：current={self._current_gen} → {gen}")
        self._current_gen = gen

    def rebuild(self) -> Derived:
        return fold(list(self._log), self._cap)

    def checks(self) -> list[tuple[str, bool, str]]:
        return check_all(self.derived)
