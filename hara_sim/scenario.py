"""场景加载。

场景文件是一份**声明**，不是脚本：它只说明跑多久、配置什么、在什么时刻注入什么故障。
被测系统不会读场景文件，也不会读 ``negative_control``——那一栏是给跑测的人对账用的。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from .kernel import us

REQUIRED_KEYS = ("id", "duration_ms")


@dataclass
class Scenario:
    sid: str
    description: str
    duration_us: int
    config: dict[str, Any] = field(default_factory=dict)
    faults: list[dict[str, Any]] = field(default_factory=list)
    negative_control: list[str] = field(default_factory=list)
    source_path: str = ""
    raw_digest: str = ""

    def to_header(self) -> dict[str, Any]:
        return {
            "scenario_id": self.sid,
            "scenario_digest": self.raw_digest,
            "duration_us": self.duration_us,
            "negative_control": list(self.negative_control),
            "faults": len(self.faults),
        }


def load(path: str | Path) -> Scenario:
    p = Path(path)
    raw_text = p.read_text(encoding="utf-8")
    data = json.loads(raw_text)
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise ValueError(f"{p.name} 缺字段: {missing}")
    return Scenario(
        sid=str(data["id"]),
        description=str(data.get("description", "")),
        duration_us=us(float(data["duration_ms"])),
        config=dict(data.get("config", {})),
        faults=list(data.get("faults", [])),
        negative_control=[str(x) for x in data.get("negative_control", [])],
        source_path=str(p),
        raw_digest=sha256(raw_text.encode()).hexdigest()[:16],
    )


def load_all(directory: str | Path) -> list[Scenario]:
    d = Path(directory)
    return [load(p) for p in sorted(d.glob("*.json"))]
