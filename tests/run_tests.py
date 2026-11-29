"""不依赖 pytest 的测试跑手：``python tests/run_tests.py``。

重点不是「跑过」，是几条**能证明独立性**的断言：

* 依赖方向：SUT 不 import 故障层/检查器，故障层也不 import SUT（AST 级检查）
* 总线封口后挂不进中间件
* 故障表是元组，运行期不可改
* 同场景同 seed 两次跑，trace_hash 必须逐字节相同
* 注入次数在两次跑之间必须一致（证明没有「看被测系统状态决定要不要继续注入」）
* 每个声明了负控制的场景，那些条目**真的**报了错
"""
from __future__ import annotations

import ast
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hara_sim import faultlayer, invariants, modules, protocol as P  # noqa: E402
from hara_sim import run as runmod, scenario as scenario_mod  # noqa: E402
from hara_sim.bus import Bus  # noqa: E402
from hara_sim.kernel import Engine  # noqa: E402
from hara_sim.trace import Trace  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {name}" + (f"  — {detail}" if detail and not cond else ""))


# ---------------------------------------------------------------- 依赖方向
def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
    return names


def test_import_direction() -> None:
    pkg = ROOT / "hara_sim"
    sut = _imports(pkg / "modules.py")
    flt = _imports(pkg / "faultlayer.py")
    inv = _imports(pkg / "invariants.py")

    check("SUT 不 import faultlayer", not any("faultlayer" in n for n in sut), str(sorted(sut)))
    check("SUT 不 import invariants", not any("invariants" in n for n in sut), str(sorted(sut)))
    check("故障层不 import SUT", not any("modules" in n for n in flt), str(sorted(flt)))
    check("故障层不 import 检查器", not any("invariants" in n for n in flt), str(sorted(flt)))
    check("检查器不 import SUT", not any("modules" in n for n in inv), str(sorted(inv)))
    check("检查器不 import 故障层", not any("faultlayer" in n for n in inv), str(sorted(inv)))


# ---------------------------------------------------------------- 封口
def test_bus_seal() -> None:
    eng = Engine(1)
    tr = Trace()
    b = Bus(eng, tr)
    b.install(lambda m, t: m, label="x")
    b.seal()
    raised = False
    try:
        b.install(lambda m, t: m, label="y")
    except RuntimeError:
        raised = True
    check("总线封口后拒绝挂中间件", raised)


# ---------------------------------------------------------------- 故障表冻结
def test_schedule_frozen() -> None:
    sch = faultlayer.build_schedule([{"kind": "drop", "at_ms": 10, "msg_type": "PERCEPTION"}])
    check("故障表内部是 tuple（不可增删）", isinstance(sch._faults, tuple))
    check("故障表没有 add/append 方法",
          not hasattr(sch, "add") and not hasattr(sch, "append"))
    one = faultlayer.build_schedule([{"kind": "link_down", "at_ms": 100, "duration_ms": 50}])
    f = tuple(one)[0]
    check("故障只在时间窗内生效", (not f.active(99_999)) and f.active(100_000) and
          f.active(149_999) and (not f.active(150_001)))


# ---------------------------------------------------------------- 帧
def test_frame() -> None:
    raw = P.encode_wheels((100, 200, -300, 400), P.MOTION_CMD, seq=7)
    check("帧长 16 字节", len(raw) == 16)
    wheels, t, seq = P.decode_wheels(raw)
    check("四轮向量往返一致", wheels == (100, 200, -300, 400) and t == P.MOTION_CMD and seq == 7)
    bad = bytearray(raw)
    bad[10] ^= 0xFF
    ok = False
    try:
        P.decode_wheels(bytes(bad))
    except P.FrameError:
        ok = True
    check("翻一个字节 CRC 必须拦下", ok)


# ---------------------------------------------------------------- 确定性
def test_determinism() -> None:
    scn = scenario_mod.load(ROOT / "scenarios" / "00_nominal.json")
    a = runmod.run(scn, seed=7)
    b = runmod.run(scn, seed=7)
    check("同场景同 seed → trace_hash 相同", a["trace_hash"] == b["trace_hash"],
          f"{a['trace_hash'][:8]} vs {b['trace_hash'][:8]}")
    check("同场景同 seed → 记录条数相同", a["records"] == b["records"])

    scn2 = scenario_mod.load(ROOT / "scenarios" / "10_link_down.json")
    c = runmod.run(scn2, seed=7)
    d = runmod.run(scn2, seed=7)
    check("含故障场景 → trace_hash 相同", c["trace_hash"] == d["trace_hash"])
    check("含故障场景 → 注入次数一致",
          c["faults"]["injected"] == d["faults"]["injected"],
          f"{c['faults']} vs {d['faults']}")


# ---------------------------------------------------------------- 负控制对账
def test_all_scenarios() -> None:
    scns = scenario_mod.load_all(ROOT / "scenarios")
    check("场景数量 >= 9", len(scns) >= 9, str(len(scns)))
    for scn in scns:
        res = runmod.run(scn, seed=1)
        expected = set(scn.negative_control)
        failed = set(res["failed"])
        if expected:
            check(f"{scn.sid}: 负控制 {sorted(expected)} 必须报错",
                  expected.issubset(failed), f"实际报错 {sorted(failed)}")
        else:
            check(f"{scn.sid}: 正向场景不该报错", not failed, f"实际报错 {sorted(failed)}")


def main() -> int:
    print(f"ROOT = {ROOT}\n" + "-" * 60)
    for fn in (test_import_direction, test_bus_seal, test_schedule_frozen,
               test_frame, test_determinism, test_all_scenarios):
        try:
            fn()
        except Exception:
            check(f"{fn.__name__} 异常", False, traceback.format_exc(limit=2))
    print("-" * 60)
    failed = [r for r in RESULTS if not r[1]]
    print(f"共 {len(RESULTS)} 条，失败 {len(failed)} 条")
    for name, _, detail in failed:
        print(f"  FAIL  {name}  {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
