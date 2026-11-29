"""跑一次仿真。

流程刻意是这个顺序，每一步都有理由：

    engine / trace / bus        ← 先有空壳
    world                       ← 真值先就位（模块要引用它）
    build_sut(ctx)              ← 被测系统建好，收件箱注册完
    injector.install()          ← 故障层装上（**必须是最后挂的**）
    bus.seal()                  ← 封口，之后谁也挂不进来
    world.start() / m.start()   ← 才开始跑

``run_id`` = sha256(场景内容 + seed + 代码 hash) 前 12 位。
同一 run_id 必然产出同一 trace_hash；不同就是逻辑真的变了，不是「跑得不一样」。
"""
from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from . import agents as agents_mod
from . import risk as risk_mod
from . import runtime as runtime_mod
from . import faultlayer, invariants, modules, narrate, protocol, scenario as scenario_mod, world as world_mod
from .bus import LATENCY_INTRA_US, LATENCY_LINK_US, Bus
from .kernel import Engine, us
from .trace import Trace

PKG_DIR = Path(__file__).resolve().parent
REPO_DIR = PKG_DIR.parent


def code_hash() -> str:
    parts = []
    for p in sorted(PKG_DIR.glob("*.py")):
        parts.append(p.name)
        parts.append(p.read_text(encoding="utf-8"))
    return sha256("".join(parts).encode()).hexdigest()[:16]


def make_run_id(scn: scenario_mod.Scenario, seed: int) -> str:
    blob = f"{scn.sid}|{scn.raw_digest}|{seed}|{code_hash()}"
    return sha256(blob.encode()).hexdigest()[:12]


def run(scn: scenario_mod.Scenario, seed: int = 1,
        out_root: Path | None = None, verbose: bool = False,
        include_records: bool = False) -> dict[str, Any]:
    run_id = make_run_id(scn, seed)
    engine = Engine(seed=seed)
    trace = Trace(run_id=run_id, seed=seed, scenario=scn.sid)
    trace.header = {
        "code_hash": code_hash(),
        **scn.to_header(),
        "latency": {"intra_us": LATENCY_INTRA_US, "link_us": LATENCY_LINK_US},
    }

    bus = Bus(engine, trace)
    w = world_mod.World(engine, bus, trace, scn.duration_us)
    ctx = modules.SimContext(engine, bus, w, trace, scn.config)

    # ---- 自治体层（可选）：先立公共基础设施，再装配被测系统
    acfg = dict(scn.config.get("agents", {}) or {})
    use_agents = bool(acfg.get("enabled", False))
    if use_agents:
        ctx.governance = agents_mod.Governance(trace)
        ctx.registry = agents_mod.ResourceRegistry(trace)
        ctx.registry.register(0, "scan_slot", int(acfg.get("scan_slots", 1)), "central")
        ctx.registry.register(0, "link_bw", int(acfg.get("link_bw", 1)), "central")
        ctx.governance.grant(0, "central", "global.*", "system", "内置系统权限")
        ctx.governance.grant(0, "A", "motion.execute", "central", "初始授权：底盘")
        ctx.governance.grant(0, "B", "perception.scan", "central", "初始授权：感知")

    sut = modules.build_sut(ctx, with_planner=not use_agents)

    agents: dict[str, Any] = {}
    if use_agents:
        central_cls = (agents_mod.TakeoverOrchestrator
                       if str(acfg.get("central", "normal")) == "takeover"
                       else agents_mod.Orchestrator)
        agents = agents_mod.build_agents(
            ctx, tuple(acfg.get("ids", ["central", "A", "B"])), central_cls)

    # ---- 运行时（8 个自治体 + 启动一次性资源分配）
    rt: dict[str, Any] | None = None
    rt_cfg = dict(scn.config.get("runtime", {}) or {})
    if rt_cfg.get("enabled"):
        rt = runtime_mod.build_runtime(
            ctx,
            capacity=int(rt_cfg.get("capacity", 100)),
            safety_reserve=int(rt_cfg.get("safety_reserve", 20)),
        )

    # ---- 运行期风险评估（v0.2 §2）：每次申请都要判，且判的是行为影响不是余量
    risk_mgr = None
    if rt and rt_cfg.get("risk", True):
        budgets = {b.aid: b for b in runtime_mod.DEFAULT_BUDGETS}
        # 注意：分配器要到 t=0 才跑，这里不能读它的结果（那时还是空的）。
        # 按预算与预留直接算：安全拿不到满额 = fail-closed = 不放行任何普通申请。
        safety_min = next((b.minimum for b in runtime_mod.DEFAULT_BUDGETS if b.critical), 0)
        safety_granted = safety_min if rt["allocator"].reserve >= safety_min else 0
        assessor = risk_mod.RiskAssessor(budgets, rt["allocator"].capacity,
                                         rt["allocator"].reserve, safety_granted)
        risk_mgr = risk_mod.LeaseManager(ctx, assessor)

    schedule = faultlayer.build_schedule(scn.faults)
    injector = faultlayer.FaultInjector(engine, bus, trace, schedule)
    injector.install()
    trace.header["fault_digest"] = schedule.digest()

    bus.seal()

    w.start()
    for name in sorted(sut):
        sut[name].start()
    for name in sorted(agents):
        agents[name].start()
    if rt:
        for name in sorted(rt["agents"]):
            rt["agents"][name].start()
        # 启动分配放在 t=0 的事件里，时间轴上能看到
        engine.at(0, rt["allocator"].run)

    # 目标分配表：场景声明「第几毫秒把什么目标给谁」，由中央协调体下发
    central = agents.get("agent:central")
    if central is not None:
        for item in scn.config.get("assign", []) or []:
            delay = us(float(item.get("at_ms", 0)))
            to = str(item.get("to", "A"))
            text = str(item.get("text", "未命名目标"))
            params = dict(item.get("params", {}) or {})
            engine.after(delay, lambda t=to, x=text, p=params: central.assign(t, x, **p))

    if risk_mgr:
        for item in scn.config.get("requests", []) or []:
            delay = us(float(item.get("at_ms", 0)))
            req = risk_mod.Request(
                aid=str(item.get("agent", "")),
                resource=str(item.get("resource", "cpu")),
                amount=int(item.get("amount", 1)),
                purpose=str(item.get("purpose", "")),
                task_id=str(item.get("task_id", "")),
                claimed_risk=item.get("claimed_risk"),
                forged=bool(item.get("forged", False)),
                transfer_from=item.get("transfer_from"),
            )
            engine.after(delay, lambda r=req: risk_mgr.request(r, engine.now_us))
        for item in scn.config.get("approvals", []) or []:
            delay = us(float(item.get("at_ms", 0)))
            who = str(item.get("agent", ""))
            engine.after(delay, lambda a=who: risk_mgr.approve(a, engine.now_us))
        # 到期回收不能只靠「下一次申请」触发，得有自己的心跳（RISK-10）
        engine.every(us(100), lambda: risk_mgr.expire(engine.now_us), tag="risk.expire")

    engine.run_until(scn.duration_us)

    inv = invariants.run_all(trace.records)

    # 负控制对账：场景声明「这些条目必须报错」，实际报错集合必须覆盖它
    expected_fail = set(scn.negative_control)
    actual_fail = set(inv["failed"])
    nc_ok = expected_fail.issubset(actual_fail)
    nc_missing = sorted(expected_fail - actual_fail)

    result = {
        "run_id": run_id,
        "scenario": scn.sid,
        "description": scn.description,
        "seed": seed,
        "duration_ms": scn.duration_us / 1000,
        "verdict": inv["verdict"],
        "passed": inv["passed"],
        "failed": inv["failed"],
        "vacuous": inv["vacuous"],
        "invariants": inv["results"],
        "bus": bus.stats(),
        "faults": injector.stats(),
        "negative_control": {
            "expected": sorted(expected_fail),
            "missing": nc_missing,
            "ok": nc_ok,
        },
        "faults_nl": [narrate.describe_fault(f) for f in scn.faults],
        "title_zh": narrate.scenario_title(scn.description, scn.sid),
        "trace_hash": trace.trace_hash(),
        "final_wheels": list(w.truth.wheels_mmps),
        "final_x_m": round(w.truth.x, 4),
        "records": len(trace.records),
    }

    for name in sorted(sut):
        m = sut[name]
        result.setdefault("modules", {})[name] = {
            "state": m.state,
            "sent": m.sent,
            "received": m.box.received,
        }

    if use_agents:
        result["agents"] = {}
        for name, ag in sorted(agents.items()):
            kinds: dict[str, int] = {}
            for item in ag.memory.items:
                kinds[item.kind] = kinds.get(item.kind, 0) + 1
            result["agents"][ag.aid] = {
                "role": ag.ident.role,
                "state": ag.state,
                "memory_items": ag.memory.count(),
                "memory_kinds": dict(sorted(kinds.items())),
                "goals": [{"gid": g.gid, "text": g.text, "state": g.state,
                           "reason": g.reason} for g in ag.goals],
                "plan": list(ag.plan),
            }
        result["governance"] = {
            "ledger": len(ctx.governance.ledger),
            "revocations": ctx.governance.revocations,
        }
        result["resources"] = ctx.registry.snapshot()

    if rt:
        result["boot"] = rt["allocator"].summary()
    if risk_mgr:
        result["risk"] = risk_mgr.summary()

    if out_root is not None:
        out_dir = Path(out_root) / f"{scn.sid}-seed{seed}-{run_id}"
        trace.write(out_dir, extra_summary=result)
        result["out_dir"] = str(out_dir)

    if include_records:
        result["records_dump"] = trace.deterministic_view()

    if verbose:
        _print_result(result)
    return result


def _icon(verdict: str) -> str:
    return {"PASS": "OK  ", "FAIL": "FAIL", "VACUOUS": "--  "}.get(verdict, "??  ")


def _print_result(res: dict[str, Any]) -> None:
    print(f"\n=== {res['scenario']}  seed={res['seed']}  run_id={res['run_id']}")
    print(f"    {res['description']}")
    print(f"    结论: {res['verdict']}   记录 {res['records']} 条   "
          f"总线 sent={res['bus']['sent']} dropped={res['bus']['dropped']}")
    for item in res["invariants"]:
        print(f"    {_icon(item['verdict'])}{item['id']} 机会={item['opportunities']:<4} "
              f"{item['statement']}")
        for v in item["violations"][:3]:
            print(f"          ↳ vt={v['vt_us']}us  {v['detail']}")
    nc = res["negative_control"]
    if nc["expected"]:
        state = "对账通过" if nc["ok"] else f"对账失败，缺报 {nc['missing']}"
        print(f"    负控制: 期望 {nc['expected']} 必须报错 → {state}")
    print(f"    末态: wheels={res['final_wheels']}  x={res['final_x_m']}m  "
          f"trace={res['trace_hash'][:12]}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser("hara-sim", description="HARA 自治体小车 · 逻辑仿真骨架")
    ap.add_argument("--scenario", help="单个场景 json")
    ap.add_argument("--all", action="store_true", help="跑 scenarios/ 下全部")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--seeds", type=int, default=1, help="从 1 到 N 各跑一遍")
    ap.add_argument("--out", default=str(REPO_DIR / "runs"))
    ap.add_argument("--json", action="store_true", help="把结果打成 json 输出")
    args = ap.parse_args(argv)

    scn_dir = REPO_DIR / "scenarios"
    if args.all:
        scns = scenario_mod.load_all(scn_dir)
    elif args.scenario:
        scns = [scenario_mod.load(args.scenario)]
    else:
        ap.error("给 --scenario 或 --all")

    all_results = []
    exit_code = 0
    for scn in scns:
        for k in range(args.seeds):
            res = run(scn, seed=args.seed + k, out_root=Path(args.out), verbose=not args.json)
            all_results.append(res)
            if res["verdict"] == "FAIL" and not res["negative_control"]["expected"]:
                exit_code = 1
            if not res["negative_control"]["ok"]:
                exit_code = 1

    if args.json:
        print(json.dumps(all_results, ensure_ascii=False, indent=2))
    else:
        print("\n=== 汇总")
        for res in all_results:
            nc = res["negative_control"]
            tag = "负控制" if nc["expected"] else "正向"
            print(f"  {res['scenario']:<18} {tag:<6} {res['verdict']:<8} "
                  f"failed={res['failed'] or '-'} vacuous={res['vacuous'] or '-'}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
