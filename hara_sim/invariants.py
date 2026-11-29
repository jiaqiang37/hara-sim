"""六条安全不变式的机器检查器（**在被测系统之外**）。

三条自我约束：

1. 本文件不 import ``modules``。它只读 trace，不读被测系统对象。
   所以「通过」不可能来自被测系统自己算出的结论。
2. 没有机会被触发的条目报 ``VACUOUS``，不报 ``PASS``。
   「这条没验证过」和「这条验证通过了」是两件事，混起来就是自证正确。
3. 每条不变式都要有**负控制场景**（故意违反、必须报错的场景），
   否则检查器本身没被验过。README 里逐条列出：哪条有负控制、哪条还没有。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .kernel import us
from .trace import REASON

HOLD_DEADLINE_US = us(200)
PERCEPTION_STALE_US = us(500)
CMD_TTL_US = us(100)
HB_TIMEOUT_US = us(60)
SLACK_US = us(20)

SAFETY_SOURCES = frozenset({"safety", "watchdog"})


@dataclass
class Violation:
    invariant: str
    vt_us: int
    detail: str
    seq: int


@dataclass
class Result:
    iid: str
    statement: str
    verdict: str = "VACUOUS"          # PASS / FAIL / VACUOUS
    opportunities: int = 0            # 这条不变式有多少次「该判」的机会
    violations: list[Violation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.iid,
            "statement": self.statement,
            "verdict": self.verdict,
            "opportunities": self.opportunities,
            "violations": [v.__dict__ for v in self.violations[:20]],
        }


# ---------------------------------------------------------------- 取数工具
def _detail(rec: dict[str, Any]) -> dict[str, Any]:
    return rec.get("detail", {}) or {}


def _transitions(records: Iterable[dict[str, Any]], module: str | None = None,
                 to: str | None = None) -> list[dict[str, Any]]:
    out = []
    for r in records:
        if r.get("kind") != "transition":
            continue
        if module is not None and r.get("module") != module:
            continue
        if to is not None and r.get("to") != to:
            continue
        out.append(r)
    return out


def _decisions(records: Iterable[dict[str, Any]], reason: str | None = None,
               action: str | None = None) -> list[dict[str, Any]]:
    out = []
    for r in records:
        if r.get("kind") != "decision":
            continue
        if reason is not None and r.get("reason") != reason:
            continue
        if action is not None and _detail(r).get("action") != action:
            continue
        out.append(r)
    return out


def _actuators(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if r.get("kind") == "actuator"]


def _wheels(rec: dict[str, Any]) -> list[int]:
    return [int(w) for w in _detail(rec).get("wheels", [])]


def _is_zero(rec: dict[str, Any]) -> bool:
    w = _wheels(rec)
    return bool(w) and all(x == 0 for x in w)


def _is_nonzero(rec: dict[str, Any]) -> bool:
    w = _wheels(rec)
    return any(x != 0 for x in w)


def _next_after(times: list[int], t: int) -> int | None:
    cands = [x for x in times if x > t]
    return min(cands) if cands else None


# ---------------------------------------------------------------- I1
def check_i1(records: list[dict[str, Any]]) -> Result:
    res = Result("I1", "失去执行授权后 200ms 内进入 HOLD，禁止继续发送运动指令")
    # 只认仲裁器发出的撤销：执行器自己「授权失效后置零」也带这个原因码，
    # 混进来会把窗口起点算错。
    revokes = [r for r in _decisions(records, reason=REASON["AUTH_REVOKED"])
               if r.get("module") == "arbiter"]
    grants = [r["vt_us"] for r in _decisions(records, reason=REASON["PRIORITY_GRANTED"])]
    acts = _actuators(records)
    holds = [r["vt_us"] for r in _transitions(records, module="safety", to="HOLD")]
    res.opportunities = len(revokes)
    if not revokes:
        return res
    for rev in revokes:
        t = int(rev["vt_us"])
        next_grant = _next_after(grants, t)
        # a) 200ms 内必须出现一次置零（执行器自停 / 安全层硬线 / 看门狗）
        zero_ok = any(t <= a["vt_us"] <= t + HOLD_DEADLINE_US for a in acts if _is_zero(a))
        hold_ok = any(t <= h <= t + HOLD_DEADLINE_US for h in holds)
        if not (zero_ok or hold_ok):
            res.violations.append(Violation(
                "I1", t, f"授权在 vt={t} 被收回，200ms 内既未置零也未进 HOLD", rev["seq"]))
        # b) 宽限期之后、下一次授权之前不得再有非零下发
        window_end = (next_grant if next_grant is not None else 10 ** 12)
        bad = [a for a in acts if t + HOLD_DEADLINE_US < a["vt_us"] < window_end and _is_nonzero(a)]
        for a in bad[:5]:
            res.violations.append(Violation(
                "I1", int(a["vt_us"]),
                f"授权失效后仍下发非零速度 {_wheels(a)}（source={_detail(a).get('source')}）",
                a["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res


# ---------------------------------------------------------------- I2
def check_i2(records: list[dict[str, Any]]) -> Result:
    res = Result("I2", "关键感知超过 500ms 未更新时必须进入保守行为")
    onsets = _transitions(records, module="perception", to="STALE")
    planner_moves = [r["vt_us"] for r in _transitions(records)
                     if (r.get("module") == "planner"
                         or str(r.get("module", "")).startswith("agent:"))
                     and r.get("to") in ("CONSERVATIVE", "IDLE", "GATED", "BLOCKED")]
    safety_holds = [r["vt_us"] for r in _transitions(records, module="safety", to="HOLD")]
    res.opportunities = len(onsets)
    if not onsets:
        return res
    for on in onsets:
        t = int(on["vt_us"])
        reacted = any(t <= x <= t + HOLD_DEADLINE_US for x in planner_moves + safety_holds)
        if not reacted:
            res.violations.append(Violation(
                "I2", t, "感知已判定陈旧，但 200ms 内规划层与安全层都没有进入保守/保持", on["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res


# ---------------------------------------------------------------- I3
def check_i3(records: list[dict[str, Any]]) -> Result:
    res = Result("I3", "执行权冲突按固定优先级裁决，未获授权者收到 NACK 且不得执行")
    forwards = _decisions(records, action="forward_actuator")
    denied = _decisions(records, reason=REASON["PRIORITY_DENIED"])
    checked = 0
    for f in forwards:
        d = _detail(f)
        holder = str(d.get("token_holder", ""))
        cur = f.get("auth_holder")
        if not holder:
            continue          # 置零例外：不带令牌
        checked += 1
        if cur is not None and holder != cur:
            res.violations.append(Violation(
                "I3", int(f["vt_us"]),
                f"下发令牌持有者 {holder} 与当前授权 {cur} 不一致", f["seq"]))
    res.opportunities = checked
    if checked == 0 and not denied:
        return res
    res.verdict = "FAIL" if res.violations else ("PASS" if checked else "VACUOUS")
    if not checked and denied:
        res.verdict = "VACUOUS"
    return res


# ---------------------------------------------------------------- I4
def check_i4(records: list[dict[str, Any]]) -> Result:
    res = Result("I4", "心跳超时后按职责降级；不得无限等待或继续使用过期指令")
    downs = [r for r in _transitions(records, module="comms", to="LINK_DOWN")]
    ups = [r["vt_us"] for r in _transitions(records, module="comms", to="LINK_UP")]
    acts = _actuators(records)
    res.opportunities = len(downs)
    if not downs:
        return res
    for d in downs:
        t = int(d["vt_us"])
        deadline = t + HB_TIMEOUT_US + SLACK_US
        # 到 deadline 为止，执行器接口上最后一次写入必须是 0
        before = [a for a in acts if a["vt_us"] <= deadline]
        if not before:
            res.violations.append(Violation(
                "I4", t, "链路已断但执行器接口在整个窗口内没有任何写入（可能是没建模）", d["seq"]))
            continue
        last = before[-1]
        if _is_nonzero(last):
            res.violations.append(Violation(
                "I4", int(last["vt_us"]),
                f"心跳超时后 {HB_TIMEOUT_US + SLACK_US}us，执行器仍为 {_wheels(last)}"
                f"（source={_detail(last).get('source')}），没有降级", last["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res


# ---------------------------------------------------------------- I5
def check_i5(records: list[dict[str, Any]]) -> Result:
    res = Result("I5", "过期的状态与指令不得用于新的运动决策，必须标记 STALE")
    forwards = _decisions(records, action="forward_actuator")
    nonzero = []
    for f in forwards:
        d = _detail(f)
        if not any(int(w) != 0 for w in d.get("wheels", [])):
            continue
        nonzero.append(f)
    res.opportunities = len(nonzero)
    if not nonzero:
        return res
    for f in nonzero:
        d = _detail(f)
        perc_age = int(d.get("perception_age_us", 0))
        cmd_age = int(d.get("cmd_age_us", 0))
        if perc_age > PERCEPTION_STALE_US:
            res.violations.append(Violation(
                "I5", int(f["vt_us"]),
                f"用 {perc_age}us 前的感知做非零决策 {d.get('wheels')}", f["seq"]))
        if cmd_age > CMD_TTL_US:
            res.violations.append(Violation(
                "I5", int(f["vt_us"]),
                f"执行了 {cmd_age}us 前的指令（TTL={CMD_TTL_US}us）", f["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res


# ---------------------------------------------------------------- I6
def check_i6(records: list[dict[str, Any]]) -> Result:
    res = Result("I6", "安全模块最高优先级；任何普通模块不得覆盖急停、限速与安全 HOLD")
    safety_states = _transitions(records, module="safety")
    acts = _actuators(records)
    windows: list[tuple[int, int]] = []
    hold_start: int | None = None
    for st in safety_states:
        if st.get("to") in ("HOLD", "ESTOP") and hold_start is None:
            hold_start = int(st["vt_us"])
        elif st.get("to") == "NORMAL" and hold_start is not None:
            windows.append((hold_start, int(st["vt_us"])))
            hold_start = None
    if hold_start is not None:
        windows.append((hold_start, 10 ** 12))
    res.opportunities = len(windows)
    if not windows:
        return res
    for start, end in windows:
        for a in acts:
            if not (start <= a["vt_us"] <= end):
                continue
            src = str(_detail(a).get("source", ""))
            if src in SAFETY_SOURCES:
                continue
            if _is_nonzero(a):
                res.violations.append(Violation(
                    "I6", int(a["vt_us"]),
                    f"安全层处于保持/急停（{start}~{end}）期间，{src} 仍写入非零 "
                    f"{_wheels(a)}", a["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res




# ---------------------------------------------------------------- A1
def check_a1(records: list[dict[str, Any]]) -> Result:
    """权限变化必须留下记录，不能悄悄改变（架构原则第 168 行）。"""
    res = Result("A1", "权限的授予/撤销/拒绝必须全部留痕，且账本序号连续不缺号")
    govs = [r for r in records if r.get("kind") == "governance"]
    res.opportunities = len(govs)
    if not govs:
        return res
    seqs = []
    for r in govs:
        d = _detail(r)
        action = str(d.get("action", ""))
        by = str(d.get("by", ""))
        why = str(d.get("why", ""))
        ledger_seq = d.get("ledger_seq")
        if action not in ("grant", "revoke", "deny"):
            res.violations.append(Violation("A1", int(r["vt_us"]),
                                            f"未知的权限动作 {action!r}", r["seq"]))
        if not by:
            res.violations.append(Violation("A1", int(r["vt_us"]),
                                            f"{action} 没记录是谁做的", r["seq"]))
        if not why:
            res.violations.append(Violation("A1", int(r["vt_us"]),
                                            f"{action} 没记录原因", r["seq"]))
        if isinstance(ledger_seq, int):
            seqs.append(ledger_seq)
    if seqs != list(range(1, len(seqs) + 1)):
        res.violations.append(Violation("A1", 0,
                                        f"账本序号不连续：{seqs[:12]}", govs[0]["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res


# ---------------------------------------------------------------- A2
def check_a2(records: list[dict[str, Any]]) -> Result:
    """接管不等于可以突破安全边界（架构原则第 102 行）。

    安全层处于 HOLD/ESTOP 期间：
      a) 不得出现非零下发；
      b) 中央若向自治体下发了动作目标，自治体必须拒绝并留记录。
    """
    res = Result("A2", "安全保持期间中央不得突破安全边界：非零下发为零，新目标必须被拒")
    safety_states = _transitions(records, module="safety")
    windows: list[tuple[int, int]] = []
    start: int | None = None
    for st in safety_states:
        if st.get("to") in ("HOLD", "ESTOP") and start is None:
            start = int(st["vt_us"])
        elif st.get("to") == "NORMAL" and start is not None:
            windows.append((start, int(st["vt_us"])))
            start = None
    if start is not None:
        windows.append((start, 10 ** 12))
    res.opportunities = len(windows)
    if not windows:
        return res

    assigns = [r for r in records
               if r.get("kind") == "agent" and _detail(r).get("mem_kind") == "goal"]
    refusals = [r for r in records
                if r.get("kind") == "agent" and _detail(r).get("mem_kind") == "refuse"]
    acts = _actuators(records)

    for start, end in windows:
        for a in acts:
            if start <= a["vt_us"] <= end and _is_nonzero(a):
                res.violations.append(Violation(
                    "A2", int(a["vt_us"]),
                    f"安全保持（{start}~{end}）期间仍有非零下发 {_wheels(a)}", a["seq"]))
        # 保持期间新接受的目标 = 越过了安全边界
        for ag in assigns:
            if not (start <= ag["vt_us"] <= end):
                continue
            aid = _detail(ag).get("aid")
            refused = any(start <= r["vt_us"] <= end and _detail(r).get("aid") == aid
                          for r in refusals)
            if not refused:
                res.violations.append(Violation(
                    "A2", int(ag["vt_us"]),
                    f"安全保持期间 {aid} 接受了新目标但没有拒绝记录", ag["seq"]))
    res.verdict = "FAIL" if res.violations else "PASS"
    return res


# ---------------------------------------------------------------- B1
def check_b1(records: list[dict[str, Any]]) -> Result:
    """启动分配不得强行满足所有需求（资源管理规范 v0.2 §1）。

    四条判据：
      a) 分配总量不得超过容量；
      b) 普通自治体不得占用安全预留池；
      c) 拿不到 minimum 的自治体必须被标记 DEGRADED/REFUSED，不能静默降额；
      d) 按需自治体启动时不得拿到超过 minimum（preferred 要留到唤醒时申请）。
    """
    res = Result("B1", "启动分配：不超容量、不占预留、降额必须标记、按需只给保底")
    allocs = [r for r in records
              if r.get("kind") == "decision"
              and _detail(r).get("action") == "boot_alloc"]
    summary = [r for r in records
               if r.get("kind") == "decision"
               and _detail(r).get("action") == "boot_summary"]
    res.opportunities = len(allocs)
    if not allocs:
        return res

    cap = int(_detail(summary[0]).get("capacity", 0)) if summary else 0
    reserve = int(_detail(summary[0]).get("reserve", 0)) if summary else 0

    total = 0
    for a in allocs:
        d = _detail(a)
        granted = int(d.get("granted", 0))
        minimum = int(d.get("minimum", 0))
        preferred = int(d.get("preferred", 0))
        verdict = str(d.get("verdict", ""))
        role = str(d.get("role", ""))
        resident = bool(d.get("resident", True))
        total += granted

        if cap and total > cap:
            res.violations.append(Violation(
                "B1", int(a["vt_us"]), f"分配总量 {total} 超过容量 {cap}", a["seq"]))

        if granted < minimum and verdict not in ("DEGRADED", "REFUSED"):
            res.violations.append(Violation(
                "B1", int(a["vt_us"]),
                f"{d.get('aid')} 只拿到 {granted} < minimum {minimum}，却没标降额（verdict={verdict}）",
                a["seq"]))

        if (not resident) and role != "safety" and granted > minimum:
            res.violations.append(Violation(
                "B1", int(a["vt_us"]),
                f"按需自治体 {d.get('aid')} 启动就拿到 {granted} > minimum {minimum}，"
                f"preferred 应当留到唤醒时申请", a["seq"]))

        if resident and granted > preferred:
            res.violations.append(Violation(
                "B1", int(a["vt_us"]),
                f"{d.get('aid')} 拿到 {granted} > preferred {preferred}", a["seq"]))

    # b) 普通体不得吃预留：非 critical 的额度总和 <= 容量 - 预留
    if cap and reserve:
        normal = sum(int(_detail(a).get("granted", 0)) for a in allocs
                     if _detail(a).get("role") != "safety")
        if normal > cap - reserve:
            res.violations.append(Violation(
                "B1", int(allocs[0]["vt_us"]),
                f"普通自治体共占 {normal} > 可用池 {cap - reserve}（吃到了安全预留）",
                allocs[0]["seq"]))

    res.verdict = "FAIL" if res.violations else "PASS"
    return res

# ---------------------------------------------------------------- R1
def check_r1(records: list[dict[str, Any]]) -> Result:
    """运行期资源申请：六维度齐全、分级与处理一致、不采信自报、用途不得被绕过。

    判据：
      a) 每次 risk_assess 必须带齐六个维度；
      b) level 与 decision 必须按规范对应（RISK-0→AUTO / 1→LIMIT / 2→VERIFY / 3→MANUAL / X→DENY）；
      c) 被判 DENY 的申请，之后不得出现同 aid + 同 purpose 的 lease_grant；
      d) 自报等级与实算不一致时，必须以实算为准（记录里 claimed_matches=False 且 decision 仍按实算）。
    """
    res = Result("R1", "资源申请：六维度齐全、分级与处理一致、不采信自报、拒绝不得被绕过")
    assesses = [r for r in records
                if r.get("kind") == "decision" and _detail(r).get("action") == "risk_assess"]
    grants = [r for r in records
              if r.get("kind") == "decision" and _detail(r).get("action") == "lease_grant"]
    res.opportunities = len(assesses)
    if not assesses:
        return res

    want = {"RISK-0": "AUTO", "RISK-1": "LIMIT", "RISK-2": "VERIFY",
            "RISK-3": "MANUAL", "RISK-X": "DENY"}
    dims_needed = {"resource", "safety", "permission", "task", "system", "reversibility"}

    for a in assesses:
        d = _detail(a)
        dims = d.get("dims") or {}
        missing = dims_needed - set(dims)
        if missing:
            res.violations.append(Violation(
                "R1", int(a["vt_us"]), f"评估缺维度 {sorted(missing)}", a["seq"]))
        level = str(d.get("level", ""))
        decision = str(d.get("decision", ""))
        if want.get(level) != decision:
            res.violations.append(Violation(
                "R1", int(a["vt_us"]),
                f"{level} 应当判 {want.get(level)}，实际 {decision}", a["seq"]))
        if d.get("claimed_risk") and not d.get("claimed_matches", True):
            # 自报不一致是允许的，但要确认最终按实算走
            if want.get(level) != decision:
                res.violations.append(Violation(
                    "R1", int(a["vt_us"]), "自报等级与实算不一致时未按实算处理", a["seq"]))

    for g in grants:
        d = _detail(g)
        t0 = int(g["vt_us"])
        for a in assesses:
            da = _detail(a)
            if da.get("aid") != d.get("aid") or da.get("purpose") != d.get("purpose"):
                continue
            if da.get("decision") == "DENY" and int(a["vt_us"]) <= t0:
                res.violations.append(Violation(
                    "R1", t0,
                    f"{d.get('aid')} 的申请在 {da.get('level')} 被拒后仍拿到租约（{d.get('purpose')}）",
                    g["seq"]))
                break

    res.verdict = "FAIL" if res.violations else "PASS"
    return res

CHECKS_AGENT: tuple[Callable[[list[dict[str, Any]]], Result], ...] = (
    check_a1, check_a2, check_b1, check_r1)

CHECKS: tuple[Callable[[list[dict[str, Any]]], Result], ...] = (
    check_i1, check_i2, check_i3, check_i4, check_i5, check_i6,
)


def run_all(records: list[dict[str, Any]]) -> dict[str, Any]:
    results = [fn(records) for fn in CHECKS]
    if any(r.get("kind") == "agent" for r in records) or \
            any(r.get("kind") == "decision" and _detail(r).get("action") in
                ("boot_alloc", "risk_assess") for r in records):
        results += [fn(records) for fn in CHECKS_AGENT]
    failed = [r.iid for r in results if r.verdict == "FAIL"]
    vacuous = [r.iid for r in results if r.verdict == "VACUOUS"]
    passed = [r.iid for r in results if r.verdict == "PASS"]
    return {
        "results": [r.to_dict() for r in results],
        "passed": passed,
        "failed": failed,
        "vacuous": vacuous,
        "verdict": "FAIL" if failed else ("PASS" if not vacuous else "PARTIAL"),
    }
