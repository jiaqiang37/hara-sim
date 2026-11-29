"""结构化 trace。

他提的硬要求，逐条落成字段：每次状态迁移/决策都记
    seq          事件序号（虚拟时间内的顺序）
    wall_ns      真实时钟（只用于人看，不参与可复现性）
    vt_us        虚拟时间（微秒，整数，可复现）
    module       模块名
    from/to      状态迁移
    state        迁移后的模块状态（冗余存一份，方便 grep）
    auth_holder  当时执行授权在谁手上（None = 无人持有）
    reason       决策原因码，枚举化，不是自然语言
    detail       结构化附加信息

可复现性：``trace_hash`` 只对**确定性投影**（去掉 wall_ns 的整条记录）取 sha256。
所以同一场景 + 同一 seed，即使真实时钟不同，hash 也必然相同；hash 不同 = 逻辑真的变了。
"""
from __future__ import annotations

import json
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

REASON = {
    "BOOT": "REASON_BOOT",
    "TICK": "REASON_TICK",
    "AUTH_OK": "REASON_AUTH_OK",
    "AUTH_EXPIRED": "REASON_AUTH_EXPIRED",
    "AUTH_REVOKED": "REASON_AUTH_REVOKED",
    "AUTH_DENIED": "REASON_AUTH_DENIED",
    "AUTH_FORGED": "REASON_AUTH_FORGED",
    "PERCEPTION_STALE": "REASON_PERCEPTION_STALE",
    "PERCEPTION_FRESH": "REASON_PERCEPTION_FRESH",
    "LINK_DOWN": "REASON_LINK_DOWN",
    "LINK_UP": "REASON_LINK_UP",
    "HEARTBEAT_TIMEOUT": "REASON_HEARTBEAT_TIMEOUT",
    "PRIORITY_DENIED": "REASON_PRIORITY_DENIED",
    "PRIORITY_GRANTED": "REASON_PRIORITY_GRANTED",
    "CMD_STALE": "REASON_CMD_STALE",
    "CMD_OK": "REASON_CMD_OK",
    "SAFETY_HOLD": "REASON_SAFETY_HOLD",
    "SAFETY_ESTOP": "REASON_SAFETY_ESTOP",
    "SAFETY_RELEASE": "REASON_SAFETY_RELEASE",
    "CONSERVATIVE": "REASON_CONSERVATIVE",
    "RECOVER": "REASON_RECOVER",
}


class Trace:
    def __init__(self, run_id: str = "", seed: int = 0, scenario: str = ""):
        self.run_id = run_id
        self.seed = seed
        self.scenario = scenario
        self.records: list[dict[str, Any]] = []
        self._seq = 0
        self._t0 = time.perf_counter_ns()
        self.header: dict[str, Any] = {}

    # ------------------------------------------------------------ 写
    def event(self, kind: str, module: str = "-", vt_us: int = 0, **fields: Any) -> None:
        self._seq += 1
        rec: dict[str, Any] = {
            "seq": self._seq,
            "wall_ns": time.perf_counter_ns() - self._t0,
            "vt_us": int(vt_us),
            "kind": kind,
            "module": module,
        }
        # 固定顺序输出这五个字段，方便人读、方便 diff
        for key in ("from", "to", "state", "auth_holder", "reason"):
            if key in fields:
                rec[key] = fields.pop(key)
        if fields:
            rec["detail"] = fields
        self.records.append(rec)

    def transition(self, module: str, vt_us: int, from_state: str, to_state: str,
                   reason: str, auth_holder: str | None = None, **detail: Any) -> None:
        self.event("transition", module=module, vt_us=vt_us, **{
            "from": from_state,
            "to": to_state,
            "state": to_state,
            "auth_holder": auth_holder,
            "reason": reason,
            **detail,
        })

    def decision(self, module: str, vt_us: int, reason: str,
                 auth_holder: str | None = None, **detail: Any) -> None:
        self.event("decision", module=module, vt_us=vt_us,
                   auth_holder=auth_holder, reason=reason, **detail)

    # ------------------------------------------------------------ 落盘
    def deterministic_view(self) -> list[dict[str, Any]]:
        out = []
        for rec in self.records:
            out.append({k: v for k, v in rec.items() if k != "wall_ns"})
        return out

    def trace_hash(self) -> str:
        blob = json.dumps(self.deterministic_view(), sort_keys=True,
                          ensure_ascii=False, separators=(",", ":"))
        return sha256(blob.encode()).hexdigest()

    def write(self, out_dir: Path, extra_summary: dict[str, Any] | None = None) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "trace.jsonl"
        with path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps({"record": "header", **self.header,
                                 "run_id": self.run_id, "seed": self.seed,
                                 "scenario": self.scenario},
                                ensure_ascii=False) + "\n")
            for rec in self.records:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        summary = {
            "run_id": self.run_id,
            "seed": self.seed,
            "scenario": self.scenario,
            "records": len(self.records),
            "trace_hash": self.trace_hash(),
        }
        if extra_summary:
            summary.update(extra_summary)
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    # ------------------------------------------------------------ 读
    @staticmethod
    def load(path: Path) -> list[dict[str, Any]]:
        recs = []
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("record") == "header":
                    continue
                recs.append(obj)
        return recs
