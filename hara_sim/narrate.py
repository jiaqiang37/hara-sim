"""把故障声明翻成人话。

为什么单独一层：故障的种类名（``link_down`` / ``freeze`` / ``inject``）是代码里的枚举值，
写给人看的时候必须变成「第几毫秒、对谁、做了什么、持续多久、会产生什么后果」。
这层不参与仿真判定，只负责叙述——所以刻意不 import 仿真内核，改文案不会动行为。

输出两个粒度：
    short  时间轴横幅上那几个字（要短到一眼扫完）
    long   悬停/清单里的整句（要说清「会发生什么」）
"""
from __future__ import annotations

from typing import Any

KIND_ZH = {
    "drop": "丢包",
    "freeze": "冻结",
    "delay": "延迟投递",
    "corrupt": "链路字节损坏",
    "link_down": "链路中断",
    "forge": "伪造令牌",
    "inject": "注入报文",
}

MSG_ZH = {
    "MOTION_CMD": "运动指令",
    "ACTUATOR_SET": "执行器写入",
    "PERCEPTION": "感知帧",
    "LINK_HEARTBEAT": "心跳",
    "CLAIM": "执行权声明",
    "SAFETY_ALERT": "安全告警",
    "REVOKE": "授权撤销",
}
MODULE_ZH = {
    "safety": "安全层", "comms": "通信模块", "perception": "感知模块",
    "executor": "执行模块", "arbiter": "仲裁器", "remote": "STM32",
    "agent:central": "中央协调体", "agent:A": "自治体 A", "agent:B": "自治体 B",
    "world": "世界（真值）", "operator": "上位机",
}


def _t(ms: float) -> str:
    return f"{ms:g}ms"


def _who(name: str) -> str:
    return MODULE_ZH.get(name, name)


def describe_fault(f: dict[str, Any]) -> dict[str, str]:
    """把一条故障声明转成 {short, long}。"""
    kind = str(f.get("kind", "?"))
    at = float(f.get("at_ms", 0))
    dur = float(f.get("duration_ms", 0) or 0)
    src = f.get("src", "*")
    dst = f.get("dst", "*")
    msg_type = f.get("msg_type", "*")
    target = f.get("target", "*")
    params = dict(f.get("params", {}) or {})
    span = f"持续 {_t(dur)}" if dur else "直到场景结束"

    if kind == "link_down":
        short = f"链路中断 {_t(dur)}" if dur else "链路中断"
        long = (f"第 {_t(at)} 起，Pi 与 STM32 之间的链路断开（{span}）。"
                f"这段时间里所有跨板报文都收不到——车只能靠自己的看门狗降级。")
        return {"short": short, "long": long}

    if kind == "freeze":
        who = _who(str(target) if target != "*" else str(src))
        short = f"冻结 {who} {_t(dur)}" if dur else f"冻结 {who}"
        detail = []
        if src != "*":
            detail.append(f"它发出的报文全丢")
        if dst != "*":
            detail.append(f"发给它的报文也全丢")
        tail = "、".join(detail) if detail else "它在链路上完全消失"
        long = f"第 {_t(at)} 起，{who}被冻结（{span}）：{tail}。用来模拟这个角色掉线。"
        return {"short": short, "long": long}

    if kind == "delay":
        d = int(params.get("delay_us", 0)) / 1000
        what = MSG_ZH.get(str(msg_type), str(msg_type) if msg_type != "*" else "所有报文")
        short = f"{what}延迟 {d:g}ms"
        long = (f"第 {_t(at)} 起，{what} 在链路上被扣住 {d:g}ms 才投递（{span}）。"
                f"用来制造「到达时已经过期」的指令。")
        return {"short": short, "long": long}

    if kind == "forge":
        holder = params.get("holder", "planner")
        short = "伪造令牌声明"
        long = (f"第 {_t(at)}，冒充{_who(str(params.get('src', 'ghost')))}向仲裁器投一条"
                f"声称持有 {holder} 令牌的执行权声明，但签名是假的——看仲裁器认不认。")
        return {"short": short, "long": long}

    if kind == "inject":
        mt = str(params.get("type", "?"))
        payload = params.get("payload", {}) or {}
        short = f"注入{MSG_ZH.get(mt, mt)}"
        extra = ""
        if mt == "SAFETY_ALERT":
            extra = f"，内容是「{payload.get('alert', '未知告警')}」"
        elif mt == "REVOKE":
            extra = "，要求立刻收回执行授权"
        long = (f"第 {_t(at)}，{_who(str(params.get('src', '?')))}向"
                f"{_who(str(params.get('dst', '?')))}发一条{MSG_ZH.get(mt, mt)}{extra}。")
        return {"short": short, "long": long}

    if kind == "corrupt":
        what = MSG_ZH.get(str(msg_type), "报文")
        short = "链路字节损坏"
        long = (f"第 {_t(at)} 起，{what} 在链路上被翻掉一个 bit（{span}）。"
                f"CRC 会把它拦下来——等价于这段链路什么都没收到。")
        return {"short": short, "long": long}

    if kind == "drop":
        what = MSG_ZH.get(str(msg_type), "所有报文") if msg_type != "*" else "所有报文"
        short = f"丢弃{what}"
        long = (f"第 {_t(at)} 起，{_who(str(src))}发往{_who(str(dst))}的{what}"
                f"被丢弃（{span}）。")
        return {"short": short, "long": long}

    short = KIND_ZH.get(kind, kind)
    long = f"第 {_t(at)} 起，{KIND_ZH.get(kind, kind)}（{span}）。"
    return {"short": short, "long": long}


def scenario_title(description: str, fallback: str = "") -> str:
    """从场景描述里取一个短标题：优先取第一个冒号之前的部分。"""
    text = (description or fallback or "").strip()
    for sep in ("：", ":", "。"):
        idx = text.find(sep)
        if 0 < idx <= 16:
            return text[:idx]
    return text[:20] if text else fallback


def describe_scenario(description: str, faults: list[dict[str, Any]]) -> str:
    """一句总述 + 故障清单。"""
    lines = []
    head = (description or "").strip()
    if head:
        lines.append(head)
    if not faults:
        lines.append("本场景不注入任何故障——用来对照「正常时是什么样」。")
    else:
        lines.append(f"场景里共 {len(faults)} 处注入：")
        for i, f in enumerate(faults, 1):
            lines.append(f"  {i}. {describe_fault(f)['long']}")
    return "\n".join(lines)
