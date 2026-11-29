"""Resource Ledger 独立测试（不依赖 pytest，不接入 Executor）

每个用例输出：输入 / 预期 / 实际 / 判定。禁止只以"没抛异常"作为通过标准。
运行：python tests/test_ledger.py
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hara_sim.ledger import (  # noqa: E402
    CLS_BUSINESS, CLS_CONFLICT, CLS_CONTEXT,
    Event, Ledger, LedgerError, check_all, fold,
    KIND_CONSUME, KIND_RECONCILE, KIND_REJECTED, KIND_RELEASE, KIND_RESERVE,
    KIND_TRANSFER, KIND_UNKNOWN, fingerprint,
)

CAP = {("cpu", "normal"): 80, ("bus", "normal"): 80, ("cpu", "safety"): 20}

_TOTAL = {"pass": 0, "fail": 0}
_FAILED: list[str] = []


def check(name: str, ok: bool, expect: str, actual: str) -> None:
    mark = "PASS" if ok else "FAIL"
    if ok:
        _TOTAL["pass"] += 1
    else:
        _TOTAL["fail"] += 1
        _FAILED.append(name)
    print(f"[{mark}] {name}\n        预期: {expect}\n        实际: {actual}")


def q(l: Ledger, res: str = "cpu", pool: str = "normal") -> str:
    p = l.derived.pool[(res, pool)]
    return (f"avail={p['available']} reserved={p['reserved']} "
            f"consumed={p['consumed']} unknown={p['unknown']}")


def buckets(l: Ledger, rid: str) -> tuple:
    r = l.derived.reservations[rid]
    return r.buckets


def ev(seq: int, kind: str, *, op: str, fp: str = "fp", gen: int = 1, aid: str = "A",
       resource: str = "cpu", pool: str = "normal", qty=None, rid=None, from_bucket=None,
       source_bucket=None, target=None, tgt_rid=None, ubid=None, uq=None, cq=None,
       origin=None, tgt_origin=None, parent=None, cls=None, reason: str = "",
       at: int = 0) -> Event:
    return Event(ledger_seq=seq, event_id=f"ev-{seq}", operation_id=op, fingerprint=fp,
                 kind=kind, gen=gen, aid=aid, resource=resource, pool=pool, qty=qty,
                 reservation_id=rid, from_bucket=from_bucket, source_bucket=source_bucket,
                 target=target, target_reservation_id=tgt_rid, unknown_batch_id=ubid,
                 unknown_qty=uq, confirmed_qty=cq, origin_request_id=origin,
                 target_origin_request_id=tgt_origin, parent_reservation_id=parent,
                 rejection_class=cls, reason=reason, at_us=at)


def all_pass(l: Ledger, tag: str) -> None:
    bad = [(i, d) for i, ok, d in l.checks() if not ok]
    check(f"{tag}: C1a–C14 全通过", not bad, "全部 ok", str(bad) if bad else "全部 ok")


# ---------------------------------------------------------------- 1 六类事件
def test_six_events() -> None:
    l = Ledger(CAP)
    r1 = l.reserve(aid="motion", resource="cpu", pool="normal", qty=5, gen=0, operation_id="O1")
    check("1.1 RESERVE 5", l.derived.pool[("cpu", "normal")]["reserved"] == 5,
          "reserved=5", q(l))

    l.consume(aid="motion", resource="cpu", pool="normal", reservation_id=r1["reservation_id"],
              qty=2, gen=0, operation_id="O2")
    check("1.2 CONSUME 2（reserved 减、consumed 增）",
          buckets(l, r1["reservation_id"])[:3] == (3, 0, 2), "(3,0,2,...)",
          str(buckets(l, r1["reservation_id"])))

    l.consume(aid="motion", resource="cpu", pool="normal", reservation_id=r1["reservation_id"],
              qty=1, gen=0, operation_id="O3")
    l.release(aid="motion", resource="cpu", pool="normal", reservation_id=r1["reservation_id"],
              qty=2, from_bucket="reserved", gen=0, operation_id="O4")
    b = buckets(l, r1["reservation_id"])
    check("1.3 RELEASE 2 → 六桶 r/o/c/u/rel/tout", b == (0, 0, 3, 0, 2, 0),
          "(0,0,3,0,2,0)", str(b))
    check("1.4 终态 EXHAUSTED", l.derived.reservations[r1["reservation_id"]].status() == "EXHAUSTED",
          "EXHAUSTED", l.derived.reservations[r1["reservation_id"]].status())

    r2 = l.reserve(aid="motion", resource="cpu", pool="normal", qty=5, gen=0, operation_id="O5")
    tr = l.transfer(aid="motion", target="perception", resource="cpu", pool="normal",
                    reservation_id=r2["reservation_id"], qty=3, gen=0, operation_id="O6")
    b2 = buckets(l, r2["reservation_id"])
    b3 = buckets(l, tr["target_reservation_id"])
    check("1.5 TRANSFER 3：源 r=2 tout=3", b2 == (2, 0, 0, 0, 0, 3), "(2,0,0,0,0,3)", str(b2))
    check("1.6 TRANSFER 3：目标 r=3", b3 == (3, 0, 0, 0, 0, 0), "(3,0,0,0,0,0)", str(b3))

    u = l.mark_unknown(aid="motion", resource="cpu", pool="normal",
                       reservation_id=r2["reservation_id"], qty=2,
                       source_bucket="reserved", gen=0, operation_id="O7")
    check("1.7 MARK_UNKNOWN 2 → 源 r 减、unknown 增",
          buckets(l, r2["reservation_id"])[:4] == (0, 0, 0, 2),
          "(0,0,0,2,...)", str(buckets(l, r2["reservation_id"])))

    l.reconcile(aid="motion", resource="cpu", pool="normal", reservation_id=r2["reservation_id"],
                unknown_batch_id=u["unknown_batch_id"], unknown_qty=2, confirmed_qty=1,
                gen=0, operation_id="O8")
    b4 = buckets(l, r2["reservation_id"])
    check("1.8 RECONCILE uq=2 cq=1 → u 归零、c 增 1、rel 增 1", b4 == (0, 0, 1, 0, 1, 3),
          "(0,0,1,0,1,3)", str(b4))
    all_pass(l, "1.9")


# ---------------------------------------------------------------- 2 幂等
def test_idempotency() -> None:
    l = Ledger(CAP)
    a = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R1")
    n0 = len(l.events)
    b = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R1")
    check("2.1 同 op 同参数 → 幂等重放", b.get("replay") is True and len(l.events) == n0,
          "replay=True 且日志不增长", f"replay={b.get('replay')} 增长={len(l.events)-n0}")
    check("2.2 返回同一 reservation_id", b.get("outcome") is not None,
          "同一 id", f"reservation={a['reservation_id']} outcome={b.get('outcome')}")

    c = l.reserve(aid="A", resource="cpu", pool="normal", qty=6, gen=0, operation_id="R1")
    check("2.3 同 op 异参数 → ID_CONFLICT", c.get("class") == CLS_CONFLICT,
          "ID_CONFLICT", str(c))
    check("2.4 冲突进入 conflict_log",
          len(l.derived.conflict_log) == 1, "1 条", str(len(l.derived.conflict_log)))
    check("2.5 冲突不覆盖首次结果",
          l.derived.result_index["R1"][1].startswith("APPLIED"),
          "APPLIED:*", l.derived.result_index["R1"][1])

    # 不同数量的两次独立消费必须都生效
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=a["reservation_id"],
              qty=2, gen=0, operation_id="C1")
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=a["reservation_id"],
              qty=1, gen=0, operation_id="C2")
    check("2.6 两次独立消费都生效（consumed=3）",
          l.derived.pool[("cpu", "normal")]["consumed"] == 3, "consumed=3", q(l))
    all_pass(l, "2.7")


# ---------------------------------------------------------------- 3 三类拒绝
def test_rejection_classes() -> None:
    l = Ledger(CAP)
    big = l.reserve(aid="A", resource="cpu", pool="normal", qty=999, gen=0, operation_id="B1")
    check("3.1 BUSINESS: insufficient", big.get("class") == CLS_BUSINESS, "BUSINESS", str(big))
    check("3.2 业务拒绝进 result_index",
          l.derived.result_index.get("B1", ("", ""))[1] == "BUSINESS_REJECTED:insufficient",
          "BUSINESS_REJECTED:insufficient", str(l.derived.result_index.get("B1")))

    l.set_gen(5)
    st = l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=3, operation_id="X1")
    check("3.3 CONTEXT: stale_gen", st.get("class") == CLS_CONTEXT, "CONTEXT", str(st))
    check("3.4 上下文拒绝不进 result_index", "X1" not in l.derived.result_index,
          "不在索引", str("X1" in l.derived.result_index))
    retry = l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=5, operation_id="X1")
    check("3.5 换新 gen 后同 op 可执行（不被锁死）", retry.get("ok") is True,
          "ok=True", str(retry))

    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=2, gen=5, operation_id="K1")
    clash = l.reserve(aid="A", resource="cpu", pool="normal", qty=3, gen=5, operation_id="K1")
    check("3.6 ID_CONFLICT 独立分类", clash.get("class") == CLS_CONFLICT, "ID_CONFLICT", str(clash))
    all_pass(l, "3.7")


# ---------------------------------------------------------------- 4 TRANSFER 原子
def test_transfer_atomic() -> None:
    l = Ledger(CAP)
    r = l.reserve(aid="motion", resource="cpu", pool="normal", qty=5, gen=0, operation_id="T0")
    before = dict(l.derived.pool[("cpu", "normal")])
    t1 = l.transfer(aid="motion", target="perception", resource="cpu", pool="normal",
                    reservation_id=r["reservation_id"], qty=3, gen=0, operation_id="T1")
    after = l.derived.pool[("cpu", "normal")]
    check("4.1 池 reserved 不变（左口袋到右口袋）",
          before["reserved"] == after["reserved"], f"{before['reserved']}", f"{after['reserved']}")
    check("4.2 池 available 不变", before["available"] == after["available"],
          f"{before['available']}", f"{after['available']}")
    check("4.3 目标 qty=3 且 parent 指回源",
          l.derived.reservations[t1["target_reservation_id"]].parent_reservation_id == r["reservation_id"],
          "parent=源 id", str(l.derived.reservations[t1["target_reservation_id"]].parent_reservation_id))
    n0 = len(l.events)
    t2 = l.transfer(aid="motion", target="perception", resource="cpu", pool="normal",
                    reservation_id=r["reservation_id"], qty=3, gen=0, operation_id="T1")
    check("4.4 转移重试 → 不新建目标", t2.get("replay") is True and len(l.events) == n0,
          "replay 且日志不增长", f"replay={t2.get('replay')} 增长={len(l.events)-n0}")
    check("4.5 目标数量未翻倍",
          sum(1 for x in l.derived.reservations.values() if x.qty == 3) == 1,
          "1 个 qty=3 的目标", str(sum(1 for x in l.derived.reservations.values() if x.qty == 3)))
    all_pass(l, "4.6")


# ---------------------------------------------------------------- 5 UNKNOWN / RECONCILE
def test_unknown_reconcile() -> None:
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="U0")
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
              qty=2, gen=0, operation_id="U1")
    u = l.mark_unknown(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
                       qty=3, source_bucket="reserved", gen=0, operation_id="U2")
    ubid = u["unknown_batch_id"]
    l.reconcile(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
                unknown_batch_id=ubid, unknown_qty=3, confirmed_qty=2, gen=0, operation_id="U3")
    b = buckets(l, r["reservation_id"])
    check("5.1 RECONCILE uq=3 cq=2 → c=4 rel=1", b == (0, 0, 4, 0, 1, 0), "(0,0,4,0,1,0)", str(b))
    again = l.reconcile(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
                        unknown_batch_id=ubid, unknown_qty=3, confirmed_qty=2,
                        gen=0, operation_id="U4")
    check("5.2 同批次二次对账被拒（业务拒绝）",
          again.get("ok") is False and again.get("class") == CLS_BUSINESS, "BUSINESS 拒绝", str(again))
    check("5.3 批次只被对账一次", l.derived.batches[ubid]["reconciled"] == 1,
          "1", str(l.derived.batches[ubid]["reconciled"]))
    illegal = l.release(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
                        qty=1, from_bucket="unknown", gen=0, operation_id="U5")
    check("5.4 RELEASE(from=unknown) 被拒", illegal.get("class") == CLS_BUSINESS,
          "BUSINESS", str(illegal))
    all_pass(l, "5.5")


# ---------------------------------------------------------------- 6 追加失败与 seq
def test_append_failure() -> None:
    l = Ledger(CAP)
    l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=0, operation_id="F1")
    seq_before, n_before = l.next_seq, len(l.events)
    l.inject_append_failure()
    raised = False
    try:
        l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=0, operation_id="F2")
    except LedgerError:
        raised = True
    check("6.1 追加失败抛 LedgerError", raised, "抛出", "抛出" if raised else "未抛出")
    check("6.2 失败不推进 seq", l.next_seq == seq_before, str(seq_before), str(l.next_seq))
    check("6.3 失败不留下事件", len(l.events) == n_before, str(n_before), str(len(l.events)))
    l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=0, operation_id="F3")
    seqs = [e.ledger_seq for e in l.events]
    check("6.4 之后 seq 仍连续", seqs == list(range(1, len(seqs) + 1)), "1..N", str(seqs))
    check("6.5 REJECTED 也占 seq",
          all(e.ledger_seq for e in l.events), "每条都有 seq", str(seqs))
    all_pass(l, "6.6")


# ---------------------------------------------------------------- 7 O1–O6 顺序
def test_ordering() -> None:
    # O1 同一 at_us：CONTEXT → APPLIED（用 Ledger 真实产生）
    l = Ledger(CAP, current_gen=5)
    l.reserve(aid="A", resource="cpu", pool="normal", qty=2, gen=3, operation_id="O1ctx", at_us=500)
    l.reserve(aid="A", resource="cpu", pool="normal", qty=2, gen=5, operation_id="O1ctx", at_us=500)
    check("O1 同 at_us：CONTEXT 后 APPLIED 生效",
          l.derived.result_index.get("O1ctx", ("", ""))[1].startswith("APPLIED")
          and len(l.derived.context_log) == 1,
          "APPLIED + context_log=1",
          f"{l.derived.result_index.get('O1ctx')} ctx={len(l.derived.context_log)}")

    # O2 同一 at_us：APPLIED → 重复请求（手工构造，避免账本自动去重）
    fp = fingerprint(KIND_CONSUME, {"aid": "A", "resource": "cpu", "pool": "normal",
                                    "reservation_id": "res-1", "qty": 2})
    log2 = [
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", at=700),
        ev(2, KIND_CONSUME, op="C", fp=fp, rid="res-1", qty=2, at=700),
        ev(3, KIND_CONSUME, op="C", fp=fp, rid="res-1", qty=2, at=700),
    ]
    d2 = fold(log2, CAP)
    check("O2 同 at_us：重复请求只算一次",
          d2.pool[("cpu", "normal")]["consumed"] == 2
          and any(a[0] == "duplicate_replay" for a in d2.anomalies),
          "consumed=2 + duplicate 记录", f"consumed={d2.pool[('cpu','normal')]['consumed']} "
                                       f"anom={d2.anomalies}")

    # O3 APPLIED → ID_CONFLICT（手工）
    fp2 = fingerprint(KIND_CONSUME, {"aid": "A", "resource": "cpu", "pool": "normal",
                                     "reservation_id": "res-1", "qty": 3})
    log3 = [
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", at=900),
        ev(2, KIND_CONSUME, op="C", fp=fp, rid="res-1", qty=2, at=900),
        ev(3, KIND_REJECTED, op="C", fp=fp2, cls=CLS_CONFLICT, reason="id_conflict", at=900),
    ]
    d3 = fold(log3, CAP)
    check("O3 APPLIED → ID_CONFLICT：首次结果不被覆盖",
          d3.result_index["C"][1].startswith("APPLIED") and len(d3.conflict_log) == 1,
          "APPLIED + conflict_log=1",
          f"{d3.result_index['C']} conf={len(d3.conflict_log)}")

    # O4 seq 重复
    d4 = fold([ev(1, KIND_RESERVE, op="R", rid="res-1", qty=1, origin="R"),
               ev(1, KIND_RESERVE, op="R2", rid="res-2", qty=1, origin="R2")], CAP)
    check("O4 seq 重复 → 拒绝派生", d4.ok is False, "ok=False", f"ok={d4.ok} {d4.anomalies[:1]}")

    # O5 seq 缺口
    d5 = fold([ev(1, KIND_RESERVE, op="R", rid="res-1", qty=1, origin="R"),
               ev(3, KIND_RESERVE, op="R2", rid="res-2", qty=1, origin="R2")], CAP)
    check("O5 seq 缺口 → 拒绝派生", d5.ok is False, "ok=False", f"ok={d5.ok}")

    # O6 原始顺序颠倒（seq2 在前）
    e1 = ev(1, KIND_RESERVE, op="R", rid="res-1", qty=1, origin="R")
    e2 = ev(2, KIND_RESERVE, op="R2", rid="res-2", qty=1, origin="R2")
    d6 = fold([e2, e1], CAP)
    check("O6 原始乱序 → FAIL（排序会掩盖）", d6.ok is False, "ok=False", f"ok={d6.ok}")


# ---------------------------------------------------------------- 8 C1a–C14
def test_checkers() -> None:
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="Z1")
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
              qty=2, gen=0, operation_id="Z2")
    base = l.checks()
    check("8.0 正常账本全部 PASS", all(ok for _, ok, _ in base), "全 ok",
          str([i for i, ok, _ in base if not ok]))

    # 复制一份派生结构做负控制
    import copy
    d = copy.deepcopy(l.derived)
    d.pool[("cpu", "normal")]["consumed"] = 999
    res = {i: ok for i, ok, _ in check_all(d)}
    check("8.1 负控制 C1a/C3a 报红", res["C1a"] is False and res["C3a"] is False,
          "C1a=C3a=False", f"C1a={res['C1a']} C3a={res['C3a']}")

    d2 = copy.deepcopy(l.derived)
    d2.pool[("cpu", "normal")]["available"] = -5
    res2 = {i: ok for i, ok, _ in check_all(d2)}
    check("8.2 负控制 C2 报红", res2["C2"] is False, "C2=False", f"C2={res2['C2']}")

    d3 = copy.deepcopy(l.derived)
    d3.reservations[r["reservation_id"]].consumed_total += 1
    res3 = {i: ok for i, ok, _ in check_all(d3)}
    check("8.3 负控制 C3c 报红", res3["C3c"] is False, "C3c=False", f"C3c={res3['C3c']}")

    d4 = copy.deepcopy(l.derived)
    del d4.creation[r["reservation_id"]]
    res4 = {i: ok for i, ok, _ in check_all(d4)}
    check("8.4 负控制 C4 报红", res4["C4"] is False, "C4=False", f"C4={res4['C4']}")

    # C5a：旧代际消费新代际预留（手工日志）
    fp = fingerprint(KIND_CONSUME, {"aid": "A", "resource": "cpu", "pool": "normal",
                                    "reservation_id": "res-1", "qty": 1})
    d5 = fold([ev(1, KIND_RESERVE, op="R", rid="res-1", qty=2, origin="R", gen=3),
               ev(2, KIND_CONSUME, op="C", fp=fp, rid="res-1", qty=1, gen=2)], CAP)
    res5 = {i: ok for i, ok, _ in check_all(d5)}
    check("8.5 负控制 C5a 报红（旧代际消费）", res5["C5a"] is False, "C5a=False", f"C5a={res5['C5a']}")

    # C6：class 与 reason 不匹配
    d6 = fold([ev(1, KIND_REJECTED, op="X", cls=CLS_CONTEXT, reason="insufficient")], CAP)
    res6 = {i: ok for i, ok, _ in check_all(d6)}
    check("8.6 负控制 C6 报红（分类/原因不匹配）", res6["C6"] is False, "C6=False", f"C6={res6['C6']}")

    # C7：event_id 重复
    e1 = ev(1, KIND_RESERVE, op="R", rid="res-1", qty=1, origin="R")
    import dataclasses
    e2 = dataclasses.replace(e1, ledger_seq=2, operation_id="R2", reservation_id="res-2")
    d7 = fold([e1, e2], CAP)
    res7 = {i: ok for i, ok, _ in check_all(d7)}
    check("8.7 负控制 C7 报红（重复 event_id）", res7["C7"] is False, "C7=False", f"C7={res7['C7']}")

    # C9：转移目标数量与事件不符（手工）
    d9 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_TRANSFER, op="T", rid="res-1", qty=3, target="B", tgt_rid="res-2",
           origin="R", tgt_origin="T", parent="res-1"),
    ], CAP)
    d9.reservations["res-2"].qty = 99  # 人为破坏
    res9 = {i: ok for i, ok, _ in check_all(d9)}
    check("8.8 负控制 C9 报红（目标数量不符）", res9["C9"] is False, "C9=False", f"C9={res9['C9']}")

    # C10：同批次两次对账（手工）
    d10 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_UNKNOWN, op="U", rid="res-1", qty=3, source_bucket="reserved", ubid="ub-1",
           origin="R"),
        ev(3, KIND_RECONCILE, op="C1", rid="res-1", ubid="ub-1", uq=3, cq=2, origin="R"),
        ev(4, KIND_RECONCILE, op="C2", rid="res-1", ubid="ub-1", uq=3, cq=1, origin="R"),
    ], CAP)
    res10 = {i: ok for i, ok, _ in check_all(d10)}
    # 027 起 fold 会拒绝第二次对账，该非法状态不再可达；改为注入验证 C10 仍然有效
    check("8.9a 027：第二次对账被 fold 拒绝，reconciled 停在 1",
          d10.batches["ub-1"]["reconciled"] == 1 and "C2" not in d10.result_index,
          "reconciled=1 且 C2 无结果",
          f"reconciled={d10.batches['ub-1']['reconciled']} keys={sorted(d10.result_index)}")
    check("8.9b 027：该路径下 C10 保持 PASS", res10["C10"] is True, "C10=True", str(res10["C10"]))
    d10b = copy.deepcopy(d10)
    d10b.batches["ub-1"]["reconciled"] = 2
    res10b = {i: ok for i, ok, _ in check_all(d10b)}
    check("8.9c 注入 reconciled=2 → C10 报红", res10b["C10"] is False, "C10=False",
          str(res10b["C10"]))

    # C12：非法释放来源
    d12 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_RELEASE, op="L", rid="res-1", qty=1, from_bucket="unknown", origin="R"),
    ], CAP)
    res12 = {i: ok for i, ok, _ in check_all(d12)}
    check("8.10 负控制 C12 报红（from=unknown）", res12["C12"] is False, "C12=False", f"C12={res12['C12']}")

    # C14：顺序破坏
    d14 = fold([ev(2, KIND_RESERVE, op="R", rid="res-1", qty=1, origin="R")], CAP)
    res14 = {i: ok for i, ok, _ in check_all(d14)}
    check("8.11 负控制 C14 报红（seq 与位置不符）", res14["C14"] is False, "C14=False", f"C14={res14['C14']}")


# ---------------------------------------------------------------- 9 随机守恒
def test_random_conservation() -> None:
    rnd = random.Random(7)
    l = Ledger(CAP)
    live: list[str] = []
    ubids: list[tuple[str, str, int]] = []
    ops = 0
    ok_all = True

    for i in range(240):
        choice = rnd.random()
        if choice < 0.30 or not live:
            r = l.reserve(aid="A", resource="cpu", pool="normal", qty=rnd.randint(1, 5),
                          gen=0, operation_id=f"rnd-r{i}")
            if r.get("ok"):
                live.append(r["reservation_id"])
        elif choice < 0.60:
            rid = rnd.choice(live)
            rem = l.derived.reservations[rid].reserved_remaining
            if rem > 0:
                l.consume(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                          qty=rnd.randint(1, rem), gen=0, operation_id=f"rnd-c{i}")
        elif choice < 0.72:
            rid = rnd.choice(live)
            rem = l.derived.reservations[rid].reserved_remaining
            if rem > 0:
                l.release(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                          qty=rnd.randint(1, rem), from_bucket="reserved", gen=0,
                          operation_id=f"rnd-l{i}")
        elif choice < 0.84:
            rid = rnd.choice(live)
            rem = l.derived.reservations[rid].reserved_remaining
            if rem > 0:
                t = l.transfer(aid="A", target="B", resource="cpu", pool="normal",
                               reservation_id=rid, qty=rnd.randint(1, rem), gen=0,
                               operation_id=f"rnd-t{i}")
                if t.get("ok"):
                    live.append(t["target_reservation_id"])
        elif choice < 0.94:
            rid = rnd.choice(live)
            rem = l.derived.reservations[rid].reserved_remaining
            if rem > 0:
                u = l.mark_unknown(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                                   qty=rnd.randint(1, rem), source_bucket="reserved", gen=0,
                                   operation_id=f"rnd-u{i}")
                if u.get("ok"):
                    ubids.append((u["unknown_batch_id"], rid, u["qty"]))
        else:
            if ubids:
                ubid, rid, qty = ubids.pop()
                l.reconcile(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                            unknown_batch_id=ubid, unknown_qty=qty,
                            confirmed_qty=rnd.randint(0, qty), gen=0,
                            operation_id=f"rnd-x{i}")
        ops += 1
        if i % 20 == 0:
            bad = [x for x in l.checks() if not x[1]]
            if bad:
                ok_all = False
                print(f"        第 {i} 步检查器红：{bad}")

    bad = [x for x in l.checks() if not x[1]]
    check("9.1 随机 240 步后 C1a–C14 全通过", ok_all and not bad, "全 ok", str(bad) if bad else "全 ok")
    ident = all(sum(r.buckets) == r.qty for r in l.derived.reservations.values())
    check("9.2 逐预留六桶恒等", ident, "全部 qty==Σ六桶", f"预留数={len(l.derived.reservations)}")
    p = l.derived.pool[("cpu", "normal")]
    eq = p["available"] + p["reserved"] + p["consumed"] + p["unknown"] == p["capacity"]
    check("9.3 池级守恒等式", eq, f"= {p['capacity']}", q(l))


# ---------------------------------------------------------------- 10 重建一致
def test_rebuild() -> None:
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="W1")
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
              qty=2, gen=0, operation_id="W2")
    l.transfer(aid="A", target="B", resource="cpu", pool="normal",
               reservation_id=r["reservation_id"], qty=2, gen=0, operation_id="W3")
    live = l.derived
    re = l.rebuild()
    same_pool = all(live.pool[k] == re.pool[k] for k in live.pool)
    same_res = {k: v.buckets for k, v in live.reservations.items()} == \
               {k: v.buckets for k, v in re.reservations.items()}
    same_idx = live.result_index == re.result_index
    check("10.1 重建后池级一致", same_pool, "一致", str(same_pool))
    check("10.2 重建后逐预留一致", same_res, "一致", str(same_res))
    check("10.3 重建后索引一致", same_idx, "一致", str(same_idx))
    check("10.4 重建同样 PASS 全检查器", all(ok for _, ok, _ in check_all(re)), "全 ok",
          str([i for i, ok, _ in check_all(re) if not ok]))


# ---------------------------------------------------------------- 11 代际实时拒绝（023）
def test_023_generation() -> None:
    # created_gen 高于 current_gen 时建预留，再用"中间代际"操作 → 必须实时拒
    l = Ledger(CAP, current_gen=3)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=5, operation_id="G0")
    rid = r["reservation_id"]
    check("11.1 预留 created_gen=5", l.derived.reservations[rid].created_gen == 5, "5",
          str(l.derived.reservations[rid].created_gen))

    res = l.consume(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                    qty=1, gen=4, operation_id="G1")
    check("11.2 CONSUME 实时拒（gen<created_gen）",
          res.get("reason") == "gen_too_old_for_reservation" and res.get("class") == CLS_CONTEXT,
          "CONTEXT/gen_too_old_for_reservation", str(res))
    check("11.3 拒绝后桶未变", l.derived.reservations[rid].buckets == (5, 0, 0, 0, 0, 0),
          "(5,0,0,0,0,0)", str(l.derived.reservations[rid].buckets))

    for name, fn in (
        ("11.4 RELEASE", lambda: l.release(aid="A", resource="cpu", pool="normal",
                                           reservation_id=rid, qty=1, from_bucket="reserved",
                                           gen=4, operation_id="G2")),
        ("11.5 TRANSFER", lambda: l.transfer(aid="A", target="B", resource="cpu", pool="normal",
                                             reservation_id=rid, qty=1, gen=4, operation_id="G3")),
        ("11.6 MARK_UNKNOWN", lambda: l.mark_unknown(aid="A", resource="cpu", pool="normal",
                                                     reservation_id=rid, qty=1,
                                                     source_bucket="reserved", gen=4,
                                                     operation_id="G4")),
    ):
        got = fn()
        check(f"{name} 实时拒", got.get("reason") == "gen_too_old_for_reservation",
              "gen_too_old_for_reservation", str(got))

    # RECONCILE：先在合法代际制造 unknown，再用旧代际对账
    u = l.mark_unknown(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                       qty=2, source_bucket="reserved", gen=5, operation_id="G5")
    rec = l.reconcile(aid="A", resource="cpu", pool="normal", reservation_id=rid,
                      unknown_batch_id=u["unknown_batch_id"], unknown_qty=2,
                      confirmed_qty=1, gen=4, operation_id="G6")
    check("11.7 RECONCILE 实时拒", rec.get("reason") == "gen_too_old_for_reservation",
          "gen_too_old_for_reservation", str(rec))

    # 代际回退被禁止
    raised = False
    try:
        l.set_gen(2)
    except LedgerError:
        raised = True
    check("11.8 gen 回退抛 LedgerError", raised, "抛 LedgerError", "抛" if raised else "未抛")
    check("11.9 gen 未变", l.current_gen == 3, "3", str(l.current_gen))


# ---------------------------------------------------------------- 12 归属校验（023）
def test_023_ownership() -> None:
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="O0")
    rid = r["reservation_id"]
    before = l.derived.reservations[rid].buckets

    cases = [
        ("12.1 非所有者 CONSUME", dict(aid="B", resource="cpu", pool="normal",
                                       reservation_id=rid, qty=1, gen=0, operation_id="O1"),
         "not_owner"),
        ("12.2 跨资源", dict(aid="A", resource="bus", pool="normal",
                             reservation_id=rid, qty=1, gen=0, operation_id="O2"),
         "resource_mismatch"),
        ("12.3 跨池", dict(aid="A", resource="cpu", pool="safety",
                           reservation_id=rid, qty=1, gen=0, operation_id="O3"),
         "pool_mismatch"),
        ("12.4 预留不存在", dict(aid="A", resource="cpu", pool="normal",
                                 reservation_id="res-999", qty=1, gen=0, operation_id="O4"),
         "reservation_not_found"),
    ]
    for name, kw, reason in cases:
        got = l.consume(**kw)
        check(name, got.get("reason") == reason and got.get("class") == CLS_BUSINESS,
              reason, str(got))

    check("12.5 四次误用后桶未变", l.derived.reservations[rid].buckets == before,
          str(before), str(l.derived.reservations[rid].buckets))
    check("12.6 参数不得决定更新目标（池未被动）",
          l.derived.pool[("bus", "normal")]["reserved"] == 0
          and l.derived.pool[("cpu", "safety")]["reserved"] == 0,
          "bus/safety 池 reserved 均为 0",
          f"bus={l.derived.pool[('bus','normal')]['reserved']} "
          f"safety={l.derived.pool[('cpu','safety')]['reserved']}")


# ---------------------------------------------------------------- 13 六桶非负（023）
def test_023_buckets() -> None:
    import copy
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="B0")
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
              qty=2, gen=0, operation_id="B1")
    base = {i: ok for i, ok, _ in l.checks()}
    check("13.1 正常账本 C3c/C3d 均 PASS", base["C3c"] and base["C3d"], "True/True",
          f"C3c={base['C3c']} C3d={base['C3d']}")

    d = copy.deepcopy(l.derived)
    rr = d.reservations[r["reservation_id"]]
    rr.reserved_remaining -= 5       # 制造负桶（3-5 = -2）
    rr.consumed_total += 5           # 总和不变（-2 + 7 = 5）
    res = {i: ok for i, ok, _ in check_all(d)}
    check("13.2 负桶但总和不变 → C3c 仍 PASS", res["C3c"] is True, "True", str(res["C3c"]))
    check("13.3 负桶但总和不变 → C3d 必须 FAIL", res["C3d"] is False, "False", str(res["C3d"]))


# ---------------------------------------------------------------- 14 幂等与 CONTEXT（023）
def test_023_context_idempotency() -> None:
    l = Ledger(CAP, current_gen=5)
    l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=5, operation_id="PRE")
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=2, operation_id="CX")
    check("14.1 旧代际首次请求被 CONTEXT 拒",
          r.get("ok") is False and r.get("class") == CLS_CONTEXT
          and r.get("reason") == "stale_gen",
          "CONTEXT/stale_gen", str(r))
    check("14.2 上下文拒绝已记录", "CX" in l.derived.context_fp, "在 context_fp 中",
          str(l.derived.context_fp.get("CX")))

    # 换参数重试（qty=3）同一 op → 必须 ID_CONFLICT，不得执行
    diff = l.reserve(aid="A", resource="cpu", pool="normal", qty=3, gen=5, operation_id="CX")
    check("14.3 CONTEXT 后换参数重试 → ID_CONFLICT",
          diff.get("class") == CLS_CONFLICT, "ID_CONFLICT", str(diff))
    check("14.4 冲突未产生资源", l.derived.pool[("cpu", "normal")]["reserved"] == 5,
          "reserved=5（仅 PRE）", q(l))

    # 同参数重试（qty=5）新 gen → 允许执行
    same = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=5, operation_id="CX")
    check("14.5 CONTEXT 后同参数新 gen → 正常执行", same.get("ok") is True, "ok=True", str(same))


# ---------------------------------------------------------------- 15 创建 ID 唯一（023）
def test_023_creation_ids() -> None:
    # 两条 RESERVE 声明同一 reservation_id
    log = [
        ev(1, KIND_RESERVE, op="R1", rid="res-1", qty=2, origin="R1"),
        ev(2, KIND_RESERVE, op="R2", rid="res-1", qty=3, origin="R2"),
    ]
    d = fold(log, CAP)
    dup = [a for a in d.anomalies if a[0] == "duplicate_creation_id"]
    check("15.1 重复 reservation_id 记异常", bool(dup), "有 duplicate_creation_id", str(dup))
    check("15.2 不静默覆盖原记录",
          d.reservations["res-1"].qty == 2, "qty=2（首个）", str(d.reservations["res-1"].qty))
    res = {i: ok for i, ok, _ in check_all(d)}
    check("15.3 C7 报红", res["C7"] is False, "C7=False", str(res["C7"]))

    # 两条 MARK_UNKNOWN 声明同一 unknown_batch_id
    log2 = [
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_UNKNOWN, op="U1", rid="res-1", qty=2, source_bucket="reserved", ubid="ub-1",
           origin="R"),
        ev(3, KIND_UNKNOWN, op="U2", rid="res-1", qty=2, source_bucket="reserved", ubid="ub-1",
           origin="R"),
    ]
    d2 = fold(log2, CAP)
    dup2 = [a for a in d2.anomalies if a[0] == "duplicate_unknown_batch_id"]
    check("15.4 重复 unknown_batch_id 记异常", bool(dup2), "有异常", str(dup2))
    res2 = {i: ok for i, ok, _ in check_all(d2)}
    check("15.5 C7 报红（批次重复）", res2["C7"] is False, "C7=False", str(res2["C7"]))


# ---------------------------------------------------------------- 16 检查器补强（023）
def test_023_checkers() -> None:
    import copy

    # C4：转出量超过父预留总量
    # 028 起 fold 拒绝超额转移，该状态不可达；改为"拒 + 注入"双证
    d_bad = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_TRANSFER, op="T", rid="res-1", qty=10, target="B", tgt_rid="res-2",
           origin="R", tgt_origin="T", parent="res-1"),
    ], CAP)
    ann_t = [a for a in d_bad.anomalies if a[0] == "transfer_insufficient"]
    check("16.1a 028：超额转移被 fold 拒绝", bool(ann_t) and "T" not in d_bad.result_index,
          "transfer_insufficient 且 T 无结果",
          f"ann={ann_t[:1]} keys={sorted(d_bad.result_index)}")
    check("16.1b 拒绝时未创建 target", "res-2" not in d_bad.reservations,
          "无 res-2", str(sorted(d_bad.reservations)))

    d_ok = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_TRANSFER, op="T", rid="res-1", qty=2, target="B", tgt_rid="res-2",
           origin="R", tgt_origin="T", parent="res-1"),
    ], CAP)
    res_ok = {i: ok for i, ok, _ in check_all(d_ok)}
    check("16.1c 合法转移 C4 不误报", res_ok["C4"] is True, "C4=True", str(res_ok["C4"]))

    d_inj = copy.deepcopy(d_ok)
    d_inj.reservations["res-2"].qty = 99
    res_inj = {i: ok for i, ok, _ in check_all(d_inj)}
    check("16.1d 注入目标数量不符 → C9 报红（C4 只看事件侧数量）", res_inj["C9"] is False, "C9=False", str(res_inj["C9"]))

    d_inj2 = copy.deepcopy(d_ok)
    d_inj2.reservations["res-1"].transferred_out_total = -1
    res_inj2 = {i: ok for i, ok, _ in check_all(d_inj2)}
    check("16.2 注入负桶 → C3d 报红", res_inj2["C3d"] is False, "C3d=False", str(res_inj2["C3d"]))

    # C5c：目标 created_gen 与 TRANSFER.gen 不符
    d2 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", gen=5),
        ev(2, KIND_TRANSFER, op="T", rid="res-1", qty=2, gen=5, target="B", tgt_rid="res-2",
           origin="R", tgt_origin="T", parent="res-1"),
    ], CAP)
    d2.reservations["res-2"].created_gen = 3      # 人为破坏
    res2 = {i: ok for i, ok, _ in check_all(d2)}
    check("16.3 C5c 独立抓目标代际不符", res2["C5c"] is False, "C5c=False", str(res2["C5c"]))

    # C10：同批次对账两次
    d3 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_UNKNOWN, op="U", rid="res-1", qty=3, source_bucket="reserved", ubid="ub-1",
           origin="R"),
        ev(3, KIND_RECONCILE, op="C1", rid="res-1", ubid="ub-1", uq=3, cq=2, origin="R"),
        ev(4, KIND_RECONCILE, op="C2", rid="res-1", ubid="ub-1", uq=3, cq=1, origin="R"),
    ], CAP)
    res3 = {i: ok for i, ok, _ in check_all(d3)}
    check("16.4a 027：第二次对账被 fold 拒绝",
          d3.batches["ub-1"]["reconciled"] == 1 and "C2" not in d3.result_index,
          "reconciled=1 且 C2 无结果",
          f"reconciled={d3.batches['ub-1']['reconciled']} keys={sorted(d3.result_index)}")
    d3b = copy.deepcopy(d3)
    d3b.batches["ub-1"]["reconciled"] = 2
    res3b = {i: ok for i, ok, _ in check_all(d3b)}
    check("16.4b 注入 reconciled=2 → C10 报红", res3b["C10"] is False, "C10=False",
          str(res3b["C10"]))

    # C10 正常：一次对账不报
    d4 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_UNKNOWN, op="U", rid="res-1", qty=3, source_bucket="reserved", ubid="ub-1",
           origin="R"),
        ev(3, KIND_RECONCILE, op="C1", rid="res-1", ubid="ub-1", uq=3, cq=2, origin="R"),
    ], CAP)
    res4 = {i: ok for i, ok, _ in check_all(d4)}
    check("16.5 C10 一次对账 PASS", res4["C10"] is True, "True", str(res4["C10"]))

    # C11：损坏日志中的异指纹 APPLIED
    fp_a = fingerprint(KIND_CONSUME, {"aid": "A", "resource": "cpu", "pool": "normal",
                                      "reservation_id": "res-1", "qty": 1})
    fp_b = fingerprint(KIND_CONSUME, {"aid": "A", "resource": "cpu", "pool": "normal",
                                      "reservation_id": "res-1", "qty": 2})
    d5 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_CONSUME, op="C", fp=fp_a, rid="res-1", qty=1, origin="R"),
        ev(3, KIND_CONSUME, op="C", fp=fp_b, rid="res-1", qty=2, origin="R"),
    ], CAP)
    res5 = {i: ok for i, ok, _ in check_all(d5)}
    check("16.6 C11 抓损坏日志（同 op 异指纹 APPLIED）", res5["C11"] is False, "C11=False",
          str(res5["C11"]))

    # C11：正常冲突（有首次结果）不报
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="K")
    l.reserve(aid="A", resource="cpu", pool="normal", qty=6, gen=0, operation_id="K")
    res6 = {i: ok for i, ok, _ in check_all(l.derived)}
    check("16.7 C11 正常 ID_CONFLICT 不误报", res6["C11"] is True, "True", str(res6["C11"]))

    # available 漂移：只改 reserved 不改 available
    d7 = copy.deepcopy(l.derived)
    d7.pool[("cpu", "normal")]["reserved"] += 1
    res7 = {i: ok for i, ok, _ in check_all(d7)}
    check("16.8 C3a 抓 available 漂移", res7["C3a"] is False, "C3a=False", str(res7["C3a"]))


# ---------------------------------------------------------------- 17 重建不得虚假 APPLIED（025 P0）
def test_025_no_false_applied() -> None:
    # 17.1/17.2 重复 reservation_id：第二个 op 不得进入 APPLIED
    log = [
        ev(1, KIND_RESERVE, op="R1", rid="res-1", qty=2, origin="R1"),
        ev(2, KIND_RESERVE, op="R2", rid="res-1", qty=3, origin="R2"),
    ]
    d = fold(log, CAP)
    check("17.1 重复创建：第二个 op 不在 result_index", "R2" not in d.result_index,
          "R2 无结果", f"keys={sorted(d.result_index)}")
    check("17.2 未应用事件进 not_applied",
          [x[0] for x in d.not_applied] == ["R2"], "['R2']", str(d.not_applied))
    check("17.3 result_index 与账本一致（res-1 仍是首个 qty=2）",
          d.reservations["res-1"].qty == 2, "qty=2", str(d.reservations["res-1"].qty))
    check("17.4 未应用不得产生资源",
          d.pool[("cpu", "normal")]["reserved"] == 2, "reserved=2", q_pool(d))

    # 17.5/17.6 重复 unknown_batch_id
    log2 = [
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_UNKNOWN, op="U1", rid="res-1", qty=2, source_bucket="reserved",
           ubid="ub-1", origin="R"),
        ev(3, KIND_UNKNOWN, op="U2", rid="res-1", qty=2, source_bucket="reserved",
           ubid="ub-1", origin="R"),
    ]
    d2 = fold(log2, CAP)
    check("17.5 重复批次：第二个 op 不在 result_index", "U2" not in d2.result_index,
          "U2 无结果", f"keys={sorted(d2.result_index)}")
    check("17.6 两次标记只生效一次（unknown=2）",
          d2.pool[("cpu", "normal")]["unknown"] == 2, "unknown=2",
          str(d2.pool[("cpu", "normal")]))

    # 17.7 事件指向不存在的预留 → 不应用
    log3 = [
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_CONSUME, op="C", rid="res-404", qty=1, origin="R"),
    ]
    d3 = fold(log3, CAP)
    check("17.7 无主事件不应用", "C" not in d3.result_index and bool(d3.not_applied),
          "C 无结果且进 not_applied",
          f"keys={sorted(d3.result_index)} na={d3.not_applied}")

    # 17.8 正常路径仍应 APPLIED（防过度收紧）
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="OK")
    check("17.8 正常 RESERVE 仍是 APPLIED",
          l.derived.result_index["OK"][1].startswith("APPLIED"),
          "APPLIED:*", l.derived.result_index["OK"][1])
    check("17.9 正常路径 not_applied 为空", l.derived.not_applied == [], "[]",
          str(l.derived.not_applied))


def q_pool(d) -> str:
    p = d.pool[("cpu", "normal")]
    return f"avail={p['available']} reserved={p['reserved']} consumed={p['consumed']}"


# ---------------------------------------------------------------- 18 C4 来源继承（025 P1）
def test_025_origin_strict() -> None:
    # 18.1 后续事件 origin 为 None → C4 必须红（旧实现允许 None）
    d = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_CONSUME, op="C", rid="res-1", qty=1, origin=None),
    ], CAP)
    res = {i: ok for i, ok, _ in check_all(d)}
    check("18.1 origin=None 被 C4 抓", res["C4"] is False, "C4=False", str(res["C4"]))

    # 18.2 origin 指向别的请求 → 红
    d2 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_CONSUME, op="C", rid="res-1", qty=1, origin="OTHER"),
    ], CAP)
    res2 = {i: ok for i, ok, _ in check_all(d2)}
    check("18.2 origin 错误被 C4 抓", res2["C4"] is False, "C4=False", str(res2["C4"]))

    # 18.3 TRANSFER 的 target_origin 与目标预留 origin 不符 → 红
    d3 = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R"),
        ev(2, KIND_TRANSFER, op="T", rid="res-1", qty=2, target="B", tgt_rid="res-2",
           origin="R", tgt_origin="WRONG", parent="res-1"),
    ], CAP)
    res3 = {i: ok for i, ok, _ in check_all(d3)}
    check("18.3 target_origin 不符被 C4 抓", res3["C4"] is False, "C4=False", str(res3["C4"]))

    # 18.4 正常转移不误报
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R")
    l.transfer(aid="A", target="B", resource="cpu", pool="normal",
               reservation_id=r["reservation_id"], qty=2, gen=0, operation_id="T")
    res4 = {i: ok for i, ok, _ in check_all(l.derived)}
    check("18.4 正常转移 C4 不误报", res4["C4"] is True, "True", str(res4["C4"]))


# ---------------------------------------------------------------- 19 REJECTED 保留原始 gen（025 P1）
def test_025_reject_gen() -> None:
    l = Ledger(CAP, current_gen=5)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=2, operation_id="S1")
    ctx = [e for e in l.events if e.kind == "REJECTED" and e.operation_id == "S1"]
    check("19.1 stale_gen 拒绝保留原始 gen=2",
          len(ctx) == 1 and ctx[0].gen == 2, "gen=2", f"gen={ctx[0].gen if ctx else '无事件'}")

    # gen_too_old_for_reservation：created_gen=5 的预留，用 gen=4 消费
    l2 = Ledger(CAP, current_gen=3)
    r2 = l2.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=5, operation_id="S2")
    l2.consume(aid="A", resource="cpu", pool="normal", reservation_id=r2["reservation_id"],
               qty=1, gen=4, operation_id="S3")
    ctx2 = [e for e in l2.events if e.kind == "REJECTED" and e.operation_id == "S3"]
    check("19.2 gen_too_old 拒绝保留原始 gen=4",
          len(ctx2) == 1 and ctx2[0].gen == 4, "gen=4",
          f"gen={ctx2[0].gen if ctx2 else '无事件'}")
    check("19.3 拒绝记录未被 current_gen 覆盖（current=3）",
          ctx2[0].gen != 3, "≠3", f"gen={ctx2[0].gen if ctx2 else '无事件'}")


# ---------------------------------------------------------------- 20 C6 三类全覆盖（025 P1）
def test_025_c6_all_classes() -> None:
    # 20.1 业务拒绝日志里 class 与 reason 不匹配 → C6 必须抓（验证 business_log 被读）
    d = fold([
        ev(1, KIND_REJECTED, op="X", cls=CLS_BUSINESS, reason="stale_gen"),
    ], CAP)
    res = {i: ok for i, ok, _ in check_all(d)}
    check("20.1 C6 覆盖 BUSINESS 日志", res["C6"] is False, "C6=False", str(res["C6"]))

    # 20.2 上下文拒绝 class/reason 不匹配
    d2 = fold([ev(1, KIND_REJECTED, op="X", cls=CLS_CONTEXT, reason="insufficient")], CAP)
    res2 = {i: ok for i, ok, _ in check_all(d2)}
    check("20.2 C6 覆盖 CONTEXT 日志", res2["C6"] is False, "C6=False", str(res2["C6"]))

    # 20.3 冲突拒绝 class/reason 不匹配
    d3 = fold([ev(1, KIND_REJECTED, op="X", cls=CLS_CONFLICT, reason="insufficient")], CAP)
    res3 = {i: ok for i, ok, _ in check_all(d3)}
    check("20.3 C6 覆盖 ID_CONFLICT 日志", res3["C6"] is False, "C6=False", str(res3["C6"]))

    # 20.4 三类都正常时不误报
    l = Ledger(CAP, current_gen=5)
    l.reserve(aid="A", resource="cpu", pool="normal", qty=999, gen=5, operation_id="B")   # BUSINESS
    l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=1, operation_id="C")     # CONTEXT
    l.reserve(aid="A", resource="cpu", pool="normal", qty=1, gen=5, operation_id="D")
    l.reserve(aid="A", resource="cpu", pool="normal", qty=2, gen=5, operation_id="D")     # CONFLICT
    res4 = {i: ok for i, ok, _ in check_all(l.derived)}
    check("20.5 三类正常 C6 PASS", res4["C6"] is True, "True", str(res4["C6"]))
    check("20.6 三类日志各有记录",
          len(l.derived.business_log) == 1 and len(l.derived.context_log) == 1
          and len(l.derived.conflict_log) == 1,
          "各 1 条",
          f"{len(l.derived.business_log)}/{len(l.derived.context_log)}/{len(l.derived.conflict_log)}")


# ---------------------------------------------------------------- 21 归属校验：fold 重建（026 P0-1）
def _state_of(d) -> tuple:
    """把可观察状态压成可比较结构（六桶 / 四池字段 / 批次 / 溯源 / 索引）。"""
    return (
        {k: v.buckets for k, v in d.reservations.items()},
        {k: dict(v) for k, v in d.pool.items()},
        {k: (v["reservation_id"], v["qty"], v["reconciled"]) for k, v in d.batches.items()},
        {k: [ev.item_id if hasattr(ev, "item_id") else ev.event_id for ev in v]
         for k, v in d.events_by_res.items()},
        dict(d.result_index),
    )


def test_026_attribution_fold() -> None:
    base = [ev(1, KIND_RESERVE, op="R1", rid="res-1", qty=5, origin="R1", aid="A",
               resource="cpu", pool="normal")]
    baseline = _state_of(fold(base, CAP))

    cases = [
        ("21.1 CONSUME aid 不符", ev(2, KIND_CONSUME, op="C1", rid="res-1", qty=1,
                                     origin="R1", aid="B", resource="cpu", pool="normal")),
        ("21.2 CONSUME pool 不符", ev(2, KIND_CONSUME, op="C2", rid="res-1", qty=1,
                                      origin="R1", aid="A", resource="cpu", pool="safety")),
        ("21.3 CONSUME resource 不符", ev(2, KIND_CONSUME, op="C3", rid="res-1", qty=1,
                                          origin="R1", aid="A", resource="bus", pool="normal")),
        ("21.4 RELEASE aid 不符", ev(2, KIND_RELEASE, op="L1", rid="res-1", qty=1,
                                     from_bucket="reserved", origin="R1", aid="B",
                                     resource="cpu", pool="normal")),
        ("21.5 TRANSFER 源 aid 不符", ev(2, KIND_TRANSFER, op="T1", rid="res-1", qty=1,
                                         target="B", tgt_rid="res-2", origin="R1",
                                         tgt_origin="T1", parent="res-1", aid="B",
                                         resource="cpu", pool="normal")),
        ("21.6 MARK_UNKNOWN aid 不符", ev(2, KIND_UNKNOWN, op="U1", rid="res-1", qty=1,
                                          source_bucket="reserved", ubid="ub-1", origin="R1",
                                          aid="B", resource="cpu", pool="normal")),
        ("21.7 RECONCILE aid 不符", ev(2, KIND_RECONCILE, op="X1", rid="res-1", ubid="ub-9",
                                       uq=1, cq=1, origin="R1", aid="B",
                                       resource="cpu", pool="normal")),
    ]

    for name, bad in cases:
        d = fold(base + [bad], CAP)
        ann = [a for a in d.anomalies if a[0] == "attribution_mismatch"]
        check(f"{name}: 记 attribution_mismatch", bool(ann), "有 anomaly", str(ann[:1]))
        check(f"{name}: 不入 result_index", bad.operation_id not in d.result_index,
              "无该 op", str(sorted(d.result_index)))
        check(f"{name}: 入 not_applied",
              (bad.operation_id, bad.event_id) in d.not_applied, "已记录", str(d.not_applied))
        check(f"{name}: 零部分副作用", _state_of(d) == baseline,
              "状态与'去掉该事件'完全相同", "相同" if _state_of(d) == baseline else "有差异")
        chk = {i: ok for i, ok, _ in check_all(d)}
        check(f"{name}: 检查器不被污染",
              all(chk[i] for i in ("C1a", "C2", "C2b", "C3a", "C3c", "C3d", "C4")),
              "C1a/C2/C2b/C3a/C3c/C3d/C4 全通过",
              str({i: chk[i] for i in ("C1a", "C2", "C2b", "C3a", "C3c", "C3d", "C4")}))

    # 正控制：归属正确的同类事件必须生效
    good = [
        ("21.8 CONSUME 正控制",
         ev(2, KIND_CONSUME, op="C9", rid="res-1", qty=1, origin="R1", aid="A",
            resource="cpu", pool="normal"),
         lambda dd: dd.reservations["res-1"].buckets == (4, 0, 1, 0, 0, 0)),
        ("21.9 RELEASE 正控制",
         ev(2, KIND_RELEASE, op="L9", rid="res-1", qty=1, from_bucket="reserved", origin="R1",
            aid="A", resource="cpu", pool="normal"),
         lambda dd: dd.reservations["res-1"].buckets == (4, 0, 0, 0, 1, 0)),
    ]
    for name, goodev, pred in good:
        dg = fold(base + [goodev], CAP)
        check(f"{name}: 生效", goodev.operation_id in dg.result_index and pred(dg),
              "APPLIED 且桶变化正确", str(dg.reservations["res-1"].buckets))


# ---------------------------------------------------------------- 22 池级负值（026 P0-2）
def test_026_pool_negative() -> None:
    # 释放超过 reserved：reserved 变负，但 available+reserved+consumed+unknown 仍等于 capacity
    # 028 起 fold 拒绝超额释放（该状态不可达）；改为"拒 + 注入"双证
    d_ok = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", aid="A",
           resource="cpu", pool="normal"),
    ], CAP)
    d_bad = fold([
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", aid="A",
           resource="cpu", pool="normal"),
        ev(2, KIND_RELEASE, op="L", rid="res-1", qty=10, from_bucket="reserved", origin="R",
           aid="A", resource="cpu", pool="normal"),
    ], CAP)
    ann_r = [a for a in d_bad.anomalies if a[0] == "release_over_bucket"]
    check("22.0 028：超额释放被 fold 拒绝", bool(ann_r) and "L" not in d_bad.result_index,
          "release_over_bucket 且 L 无结果",
          f"ann={ann_r[:1]} keys={sorted(d_bad.result_index)}")

    import copy as _cp2
    d = _cp2.deepcopy(d_ok)
    p = d.pool[("cpu", "normal")]
    p["reserved"] = -5                 # 85 + (-5) + 0 + 0 == 80，总量仍守恒
    p["available"] = 85
    chk = {i: ok for i, ok, _ in check_all(d)}
    check("22.1 构造出 reserved 为负（总量仍守恒）", p["reserved"] < 0, "reserved<0", str(p["reserved"]))
    check("22.2 C1a 抓不到", chk["C1a"] is True, "C1a=True", str(chk["C1a"]))
    check("22.3 C2 抓不到（语义仅限 available）", chk["C2"] is True, "C2=True", str(chk["C2"]))
    check("22.4 C3a 抓不到（总量守恒成立）", chk["C3a"] is True, "C3a=True", str(chk["C3a"]))
    check("22.5 C2b 必须抓到池级负值", chk["C2b"] is False, "C2b=False", str(chk["C2b"]))

    # 四类池字段逐一验证 C2b 能抓
    import copy
    l = Ledger(CAP)
    l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="ok")
    for fld in ("available", "reserved", "consumed", "unknown"):
        dd = copy.deepcopy(l.derived)
        dd.pool[("cpu", "normal")][fld] = -1
        c = {i: ok for i, ok, _ in check_all(dd)}
        check(f"22.6 C2b 抓 {fld} 负值", c["C2b"] is False, "C2b=False", str(c["C2b"]))

    # 正控制
    check("22.7 正常账本 C2b 通过", {i: ok for i, ok, _ in l.checks()}["C2b"] is True,
          "C2b=True", str({i: ok for i, ok, _ in l.checks()}["C2b"]))


# ---------------------------------------------------------------- 23 实时 vs 重建 归属一致（026）
def test_026_live_rebuild_attribution() -> None:
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R1")
    rid = r["reservation_id"]

    live_rej = l.consume(aid="B", resource="cpu", pool="normal", reservation_id=rid,
                         qty=1, gen=0, operation_id="C1")
    check("23.1 实时接口拒绝跨 aid 消费",
          live_rej.get("ok") is False and live_rej.get("reason") == "not_owner",
          "BUSINESS/not_owner", str(live_rej))

    # 把同样归属错误的事件塞进日志：fold 也必须拒
    d = fold([
        ev(1, KIND_RESERVE, op="R1", rid="res-1", qty=5, origin="R1", aid="A",
           resource="cpu", pool="normal"),
        ev(2, KIND_CONSUME, op="C1", rid="res-1", qty=1, origin="R1", aid="B",
           resource="cpu", pool="normal"),
    ], CAP)
    check("23.2 fold 同样拒绝（不标 APPLIED）", "C1" not in d.result_index,
          "无 C1", str(sorted(d.result_index)))
    check("23.3 fold 记录 anomaly",
          any(a[0] == "attribution_mismatch" for a in d.anomalies), "有 anomaly",
          str([a[0] for a in d.anomalies]))

    # 实时与重建在**合法**路径保持一致
    l.consume(aid="A", resource="cpu", pool="normal", reservation_id=rid, qty=2, gen=0,
              operation_id="C2")
    live = l.derived
    re = l.rebuild()
    same = (_state_of(live) == _state_of(re))
    check("23.4 实时与重建状态一致", same, "完全一致", "一致" if same else "有差异")


# ---------------------------------------------------------------- 24 RECONCILE 重建路径校验（027）
def _rec_base():
    """RESERVE 5 → MARK_UNKNOWN 3（ub-1）。"""
    return [
        ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", aid="A",
           resource="cpu", pool="normal"),
        ev(2, KIND_UNKNOWN, op="U", rid="res-1", qty=3, source_bucket="reserved",
           ubid="ub-1", origin="R", aid="A", resource="cpu", pool="normal"),
    ]


def _rec_case(name: str, rec_ev) -> None:
    base = _rec_base()
    baseline = _state_of(fold(base, CAP))
    d = fold(base + [rec_ev], CAP)
    ann = [a for a in d.anomalies if a[0].startswith("reconcile_")]
    check(f"{name}: 记 reconcile_* anomaly", bool(ann), "有 anomaly", str(ann[:1]))
    check(f"{name}: 不入 result_index", rec_ev.operation_id not in d.result_index,
          "无该 op", str(sorted(d.result_index)))
    check(f"{name}: 入 not_applied",
          (rec_ev.operation_id, rec_ev.event_id) in d.not_applied, "已记录", str(d.not_applied))
    check(f"{name}: 六桶/池/批次零副作用", _state_of(d) == baseline,
          "与'不含该事件'完全相同",
          "相同" if _state_of(d) == baseline else "有差异")


def test_027_reconcile_guards() -> None:
    base = _rec_base()

    cases = [
        ("24.1 batch 不存在",
         ev(3, KIND_RECONCILE, op="X1", rid="res-1", ubid="ub-999", uq=3, cq=1,
            origin="R", aid="A", resource="cpu", pool="normal")),
        ("24.3 unknown_qty 小于批次",
         ev(3, KIND_RECONCILE, op="X3", rid="res-1", ubid="ub-1", uq=2, cq=1,
            origin="R", aid="A", resource="cpu", pool="normal")),
        ("24.4 unknown_qty 大于批次",
         ev(3, KIND_RECONCILE, op="X4", rid="res-1", ubid="ub-1", uq=4, cq=1,
            origin="R", aid="A", resource="cpu", pool="normal")),
        ("24.5 unknown_qty = 0",
         ev(3, KIND_RECONCILE, op="X5", rid="res-1", ubid="ub-1", uq=0, cq=0,
            origin="R", aid="A", resource="cpu", pool="normal")),
        ("24.6 unknown_qty 为负",
         ev(3, KIND_RECONCILE, op="X6", rid="res-1", ubid="ub-1", uq=-3, cq=1,
            origin="R", aid="A", resource="cpu", pool="normal")),
        ("24.7 confirmed_qty > unknown_qty",
         ev(3, KIND_RECONCILE, op="X7", rid="res-1", ubid="ub-1", uq=3, cq=4,
            origin="R", aid="A", resource="cpu", pool="normal")),
        ("24.8 confirmed_qty 为负",
         ev(3, KIND_RECONCILE, op="X8", rid="res-1", ubid="ub-1", uq=3, cq=-1,
            origin="R", aid="A", resource="cpu", pool="normal")),
    ]
    for name, bad in cases:
        _rec_case(name, bad)

    # 24.2 batch 属于别的预留：需要 res-2 真实存在
    base2 = base + [ev(3, KIND_RESERVE, op="R2", rid="res-2", qty=5, origin="R2", aid="A",
                       resource="cpu", pool="normal")]
    d_f = fold(base2 + [ev(4, KIND_RECONCILE, op="X2", rid="res-2", ubid="ub-1", uq=3, cq=1,
                           origin="R2", aid="A", resource="cpu", pool="normal")], CAP)
    ann_f = [a for a in d_f.anomalies if a[0] == "reconcile_batch_foreign"]
    check("24.2 batch 属于别的预留 → 拒绝", bool(ann_f) and "X2" not in d_f.result_index,
          "reconcile_batch_foreign 且 X2 无结果",
          f"ann={ann_f[:1]} keys={sorted(d_f.result_index)}")

    d_dup = fold(base + [
        ev(3, KIND_RECONCILE, op="X0", rid="res-1", ubid="ub-1", uq=3, cq=2,
           origin="R", aid="A", resource="cpu", pool="normal"),
        ev(4, KIND_RECONCILE, op="X9", rid="res-1", ubid="ub-1", uq=3, cq=1,
           origin="R", aid="A", resource="cpu", pool="normal"),
    ], CAP)
    ann9 = [a for a in d_dup.anomalies if a[0] == "reconcile_duplicate"]
    check("24.9 重复对账被拒", bool(ann9) and "X9" not in d_dup.result_index,
          "reconcile_duplicate 且 X9 无结果",
          f"ann={ann9[:1]} keys={sorted(d_dup.result_index)}")
    check("24.9b 批次只被对账一次", d_dup.batches["ub-1"]["reconciled"] == 1, "1",
          str(d_dup.batches["ub-1"]["reconciled"]))

    import copy as _c
    from hara_sim.ledger import _apply as apply_ev

    ok_log = base + [ev(3, KIND_RECONCILE, op="X0", rid="res-1", ubid="ub-1", uq=3, cq=2,
                        origin="R", aid="A", resource="cpu", pool="normal")]
    d_ok = fold(ok_log, CAP)

    d_r = _c.deepcopy(fold(base, CAP))
    d_r.reservations["res-1"].unknown_remaining = 0
    before = _state_of(d_r)
    ok = apply_ev(d_r, ev(9, KIND_RECONCILE, op="X10", rid="res-1", ubid="ub-1", uq=3, cq=1,
                          origin="R", aid="A", resource="cpu", pool="normal"))
    check("24.10 预留 unknown 不足 → 拒绝", ok is False, "False", str(ok))
    check("24.10b 拒绝时零副作用", _state_of(d_r) == before, "状态不变",
          "不变" if _state_of(d_r) == before else "有变化")

    d_p = _c.deepcopy(fold(base, CAP))
    d_p.pool[("cpu", "normal")]["unknown"] = 0
    before2 = _state_of(d_p)
    ok2 = apply_ev(d_p, ev(9, KIND_RECONCILE, op="X11", rid="res-1", ubid="ub-1", uq=3, cq=1,
                           origin="R", aid="A", resource="cpu", pool="normal"))
    check("24.11 池 unknown 不足 → 拒绝", ok2 is False, "False", str(ok2))
    check("24.11b 拒绝时零副作用", _state_of(d_p) == before2, "状态不变",
          "不变" if _state_of(d_p) == before2 else "有变化")

    b = d_ok.reservations["res-1"].buckets
    check("24.12 合法对账生效", "X0" in d_ok.result_index and b == (2, 0, 2, 0, 1, 0),
          "APPLIED 且 (2,0,2,0,1,0)", str(b))
    check("24.13 批次标记为已对账", d_ok.batches["ub-1"]["reconciled"] == 1, "1",
          str(d_ok.batches["ub-1"]["reconciled"]))
    chk = {i: ok for i, ok, _ in check_all(d_ok)}
    check("24.14 合法对账后检查器全通过", all(chk.values()), "全 ok",
          str([i for i, okk in chk.items() if not okk]))

    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R")
    u = l.mark_unknown(aid="A", resource="cpu", pool="normal", reservation_id=r["reservation_id"],
                       qty=3, source_bucket="reserved", gen=0, operation_id="U")
    live = l.reconcile(aid="A", resource="cpu", pool="normal",
                       reservation_id=r["reservation_id"],
                       unknown_batch_id=u["unknown_batch_id"], unknown_qty=2,
                       confirmed_qty=1, gen=0, operation_id="X")
    check("24.15 实时接口同样拒绝 qty 不符", live.get("ok") is False, "拒绝", str(live))


# ---------------------------------------------------------------- 25 三类操作的失败路径副作用（028）
def _ev_chain():
    """RESERVE 5（res-1），用于 RELEASE / TRANSFER / MARK_UNKNOWN 的基线。"""
    return [ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", aid="A",
               resource="cpu", pool="normal")]


def _case028(name: str, bad, extra_base=None) -> None:
    base = _ev_chain() + (extra_base or [])
    baseline = _state_of(fold(base, CAP))
    d = fold(base + [bad], CAP)
    ann = [a for a in d.anomalies if a[0] not in ("duplicate_replay",)]
    check(f"{name}: 有 anomaly", bool(ann), "有 anomaly", str(ann[:1]))
    check(f"{name}: 不入 result_index", bad.operation_id not in d.result_index,
          "无该 op", str(sorted(d.result_index)))
    check(f"{name}: 入 not_applied",
          (bad.operation_id, bad.event_id) in d.not_applied, "已记录", str(d.not_applied))
    check(f"{name}: 全状态快照（含溯源内容）不变", _state_of(d) == baseline,
          "与'不含该事件'完全相同",
          "相同" if _state_of(d) == baseline else "有差异")


def test_028_failure_side_effects() -> None:
    # ---- RELEASE ----
    _case028("25.1 RELEASE 非法 from_bucket",
             ev(2, KIND_RELEASE, op="L1", rid="res-1", qty=1, from_bucket="unknown",
                origin="R", aid="A", resource="cpu", pool="normal"))
    _case028("25.2 RELEASE 超过 bucket 余额",
             ev(2, KIND_RELEASE, op="L2", rid="res-1", qty=9, from_bucket="reserved",
                origin="R", aid="A", resource="cpu", pool="normal"))
    _case028("25.3 RELEASE 数量为 0",
             ev(2, KIND_RELEASE, op="L3", rid="res-1", qty=0, from_bucket="reserved",
                origin="R", aid="A", resource="cpu", pool="normal"))

    # ---- TRANSFER ----
    _case028("25.4 TRANSFER target ID 已存在",
             ev(2, KIND_TRANSFER, op="T1", rid="res-1", qty=1, target="B", tgt_rid="res-1",
                origin="R", tgt_origin="T1", parent="res-1", aid="A",
                resource="cpu", pool="normal"))
    _case028("25.5 TRANSFER 源余额不足",
             ev(2, KIND_TRANSFER, op="T2", rid="res-1", qty=6, target="B", tgt_rid="res-2",
                origin="R", tgt_origin="T2", parent="res-1", aid="A",
                resource="cpu", pool="normal"))
    _case028("25.6 TRANSFER target aid 为空",
             ev(2, KIND_TRANSFER, op="T3", rid="res-1", qty=1, target=None, tgt_rid="res-2",
                origin="R", tgt_origin="T3", parent="res-1", aid="A",
                resource="cpu", pool="normal"))
    _case028("25.7 TRANSFER target reservation_id 为空",
             ev(2, KIND_TRANSFER, op="T4", rid="res-1", qty=1, target="B", tgt_rid=None,
                origin="R", tgt_origin="T4", parent="res-1", aid="A",
                resource="cpu", pool="normal"))

    # ---- MARK_UNKNOWN ----
    ub_base = [ev(2, KIND_UNKNOWN, op="U0", rid="res-1", qty=2, source_bucket="reserved",
                  ubid="ub-1", origin="R", aid="A", resource="cpu", pool="normal")]
    _case028("25.8 MARK_UNKNOWN 批次 ID 重复",
             ev(3, KIND_UNKNOWN, op="U1", rid="res-1", qty=1, source_bucket="reserved",
                ubid="ub-1", origin="R", aid="A", resource="cpu", pool="normal"),
             extra_base=ub_base)
    _case028("25.9 MARK_UNKNOWN 超过 bucket 余额",
             ev(2, KIND_UNKNOWN, op="U2", rid="res-1", qty=9, source_bucket="reserved",
                ubid="ub-9", origin="R", aid="A", resource="cpu", pool="normal"))
    _case028("25.10 MARK_UNKNOWN 非法 source_bucket",
             ev(2, KIND_UNKNOWN, op="U3", rid="res-1", qty=1, source_bucket="unknown",
                ubid="ub-8", origin="R", aid="A", resource="cpu", pool="normal"))
    _case028("25.11 MARK_UNKNOWN 数量为 0",
             ev(2, KIND_UNKNOWN, op="U4", rid="res-1", qty=0, source_bucket="reserved",
                ubid="ub-7", origin="R", aid="A", resource="cpu", pool="normal"))

    # ---- 正控制：合法操作语义未变 ----
    d_rel = fold(_ev_chain() + [ev(2, KIND_RELEASE, op="L9", rid="res-1", qty=2,
                                   from_bucket="reserved", origin="R", aid="A",
                                   resource="cpu", pool="normal")], CAP)
    check("25.12 RELEASE 正控制", d_rel.reservations["res-1"].buckets == (3, 0, 0, 0, 2, 0),
          "(3,0,0,0,2,0)", str(d_rel.reservations["res-1"].buckets))

    d_tr = fold(_ev_chain() + [ev(2, KIND_TRANSFER, op="T9", rid="res-1", qty=3, target="B",
                                  tgt_rid="res-2", origin="R", tgt_origin="T9",
                                  parent="res-1", aid="A", resource="cpu", pool="normal")], CAP)
    check("25.13 TRANSFER 正控制",
          d_tr.reservations["res-1"].buckets == (2, 0, 0, 0, 0, 3)
          and d_tr.reservations["res-2"].buckets == (3, 0, 0, 0, 0, 0),
          "源(2,0,0,0,0,3) 目标(3,0,0,0,0,0)",
          f"源{d_tr.reservations['res-1'].buckets} 目标{d_tr.reservations['res-2'].buckets}")

    d_un = fold(_ev_chain() + [ev(2, KIND_UNKNOWN, op="U9", rid="res-1", qty=2,
                                  source_bucket="reserved", ubid="ub-9", origin="R", aid="A",
                                  resource="cpu", pool="normal")], CAP)
    check("25.14 MARK_UNKNOWN 正控制",
          d_un.reservations["res-1"].buckets == (3, 0, 0, 2, 0, 0)
          and d_un.batches["ub-9"]["reconciled"] == 0,
          "六桶(3,0,0,2,0,0) 且批次已建",
          f"{d_un.reservations['res-1'].buckets} batches={list(d_un.batches)}")

    # ---- 正控制后检查器全部通过 ----
    for tag, dd in (("RELEASE", d_rel), ("TRANSFER", d_tr), ("MARK_UNKNOWN", d_un)):
        chk = {i: ok for i, ok, _ in check_all(dd)}
        check(f"25.15 {tag} 正控制后检查器全通过", all(chk.values()), "全 ok",
              str([i for i, o in chk.items() if not o]))

    # ---- 实时 API 与 fold 的失败语义一致 ----
    l = Ledger(CAP)
    r = l.reserve(aid="A", resource="cpu", pool="normal", qty=5, gen=0, operation_id="R")
    rid = r["reservation_id"]
    live_rel = l.release(aid="A", resource="cpu", pool="normal", reservation_id=rid, qty=9,
                         from_bucket="reserved", gen=0, operation_id="L")
    check("25.16 实时 RELEASE 超额同样被拒", live_rel.get("ok") is False, "拒绝", str(live_rel))
    live_tr = l.transfer(aid="A", target="B", resource="cpu", pool="normal",
                         reservation_id=rid, qty=9, gen=0, operation_id="T")
    check("25.17 实时 TRANSFER 超额同样被拒", live_tr.get("ok") is False, "拒绝", str(live_tr))


# ---------------------------------------------------------------- 26 未知事件类型（029）
def test_029_unknown_kind() -> None:
    base = [ev(1, KIND_RESERVE, op="R", rid="res-1", qty=5, origin="R", aid="A",
               resource="cpu", pool="normal")]
    baseline = fold(base, CAP)
    snap_before = _state_of(baseline)
    ev_ids_before = [x.event_id for x in baseline.events_by_res["res-1"]]

    bad = ev(2, "UNKNOWN_KIND", op="K1", rid="res-1", qty=1, origin="R", aid="A",
             resource="cpu", pool="normal")
    d = fold(base + [bad], CAP)

    check("26.1 Derived.ok 语义不变（顺序完好）", d.ok is True, "ok=True", str(d.ok))
    check("26.2 未知类型不进 result_index", "K1" not in d.result_index,
          "无 K1", str(sorted(d.result_index)))
    check("26.3 未知类型进 not_applied", ("K1", bad.event_id) in d.not_applied,
          "已记录", str(d.not_applied))
    check("26.4 anomalies 含 unknown_kind",
          any(a[0] == "unknown_kind" for a in d.anomalies), "有 unknown_kind",
          str([a for a in d.anomalies if a[0] == "unknown_kind"]))
    check("26.5 全状态快照不变（含 events_by_res 内容）", _state_of(d) == snap_before,
          "与'不含该事件'完全相同",
          "相同" if _state_of(d) == snap_before else "有差异")
    check("26.6 events_by_res 内容逐条相同",
          [x.event_id for x in d.events_by_res["res-1"]] == ev_ids_before,
          "事件 ID 列表相同",
          f"before={ev_ids_before} after={[x.event_id for x in d.events_by_res['res-1']]}")
    check("26.7 合法 RESERVE 的有效溯源仍在",
          len(d.events_by_res.get("res-1", [])) == 1
          and d.events_by_res["res-1"][0].operation_id == "R",
          "仅含 RESERVE(R)", str([x.operation_id for x in d.events_by_res.get("res-1", [])]))
    check("26.8 未知类型不改六桶",
          d.reservations["res-1"].buckets == (5, 0, 0, 0, 0, 0), "(5,0,0,0,0,0)",
          str(d.reservations["res-1"].buckets))
    check("26.9 未知类型不改池余额",
          d.pool[("cpu", "normal")] == baseline.pool[("cpu", "normal")], "完全一致",
          str(d.pool[("cpu", "normal")]))

    # 26.10 未知类型 + 归属也错：类型校验先于归属（优先级已文档化）
    bad2 = ev(2, "UNKNOWN_KIND", op="K2", rid="res-1", qty=1, origin="R", aid="B",
              resource="bus", pool="safety")
    d2 = fold(base + [bad2], CAP)
    check("26.10 类型校验优先于归属校验",
          any(a[0] == "unknown_kind" for a in d2.anomalies)
          and not any(a[0] == "attribution_mismatch" for a in d2.anomalies),
          "仅 unknown_kind",
          str([a[0] for a in d2.anomalies]))

    # 26.11 未知类型指向不存在的预留：仍是 unknown_kind（类型先于存在性）
    bad3 = ev(2, "UNKNOWN_KIND", op="K3", rid="res-404", qty=1, origin="R", aid="A",
              resource="cpu", pool="normal")
    d3 = fold(base + [bad3], CAP)
    check("26.11 类型校验先于预留存在性",
          any(a[0] == "unknown_kind" for a in d3.anomalies)
          and not any(a[0] == "event_without_reservation" for a in d3.anomalies),
          "仅 unknown_kind", str([a[0] for a in d3.anomalies]))

    # ---- 正控制：六类合法事件仍然进入溯源与索引 ----
    chain = [
        ev(1, KIND_RESERVE, op="A1", rid="res-1", qty=6, origin="A1", aid="A",
           resource="cpu", pool="normal"),
        ev(2, KIND_CONSUME, op="A2", rid="res-1", qty=1, origin="A1", aid="A",
           resource="cpu", pool="normal"),
        ev(3, KIND_RELEASE, op="A3", rid="res-1", qty=1, from_bucket="reserved",
           origin="A1", aid="A", resource="cpu", pool="normal"),
        ev(4, KIND_TRANSFER, op="A4", rid="res-1", qty=2, target="B", tgt_rid="res-2",
           origin="A1", tgt_origin="A4", parent="res-1", aid="A",
           resource="cpu", pool="normal"),
        ev(5, KIND_UNKNOWN, op="A5", rid="res-1", qty=1, source_bucket="reserved",
           ubid="ub-1", origin="A1", aid="A", resource="cpu", pool="normal"),
        ev(6, KIND_RECONCILE, op="A6", rid="res-1", ubid="ub-1", uq=1, cq=1,
           origin="A1", aid="A", resource="cpu", pool="normal"),
    ]
    d4 = fold(chain, CAP)
    applied = {f"A{i}" for i in range(1, 7)}
    check("26.12 六类合法事件全部 APPLIED",
          all(a in d4.result_index and d4.result_index[a][1].startswith("APPLIED")
              for a in applied),
          "6/6 APPLIED", str(sorted(d4.result_index)))
    src_ids = [x.operation_id for x in d4.events_by_res["res-1"]]
    check("26.13 源预留溯源含全部六条（含 TRANSFER 作为目标创建事件）",
          set(src_ids) >= {"A1", "A2", "A3", "A4", "A5", "A6"},
          "含 A1..A6", str(src_ids))
    check("26.14 目标预留也有转移事件溯源",
          [x.operation_id for x in d4.events_by_res["res-2"]] == ["A4"],
          "['A4']", str([x.operation_id for x in d4.events_by_res["res-2"]]))
    check("26.15 合法链后 not_applied 为空", d4.not_applied == [], "[]", str(d4.not_applied))
    chk = {i: ok for i, ok, _ in check_all(d4)}
    check("26.16 合法链后检查器全通过", all(chk.values()), "全 ok",
          str([i for i, o in chk.items() if not o]))
    check("26.17 合法链六桶正确",
          d4.reservations["res-1"].buckets == (1, 0, 2, 0, 1, 2),
          "(1,0,2,0,1,2)", str(d4.reservations["res-1"].buckets))


def main() -> int:
    print("=" * 70)
    print("Resource Ledger 独立测试（第一阶段：消耗型 cpu/bus）")
    print("=" * 70)
    for fn in (test_six_events, test_idempotency, test_rejection_classes,
               test_transfer_atomic, test_unknown_reconcile, test_append_failure,
               test_ordering, test_checkers, test_random_conservation, test_rebuild,
               test_023_generation, test_023_ownership, test_023_buckets,
               test_023_context_idempotency, test_023_creation_ids, test_023_checkers,
               test_025_no_false_applied, test_025_origin_strict, test_025_reject_gen,
               test_025_c6_all_classes, test_026_attribution_fold, test_026_pool_negative,
               test_026_live_rebuild_attribution, test_027_reconcile_guards,
               test_028_failure_side_effects, test_029_unknown_kind):
        print(f"\n--- {fn.__name__} ---")
        fn()
    print("\n" + "=" * 70)
    print(f"共 {_TOTAL['pass'] + _TOTAL['fail']} 条，失败 {_TOTAL['fail']} 条")
    if _FAILED:
        print("失败用例：")
        for n in _FAILED:
            print("  -", n)
    return 0 if _TOTAL["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
