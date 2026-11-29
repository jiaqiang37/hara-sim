"""协议层。

两套东西，故意分开：

1. ``Msg``      —— Pi 内部模块间的逻辑消息（Python 对象，payload 是 dict）。
                   Pi 上的感知/规划/执行都在同一块板子，没必要塞进 8 字节。
2. ``Frame``    —— 跨板链路（Pi <-> ESP32 <-> STM32）的 16 字节定长帧，
                   按 V0.1 定的：magic/seq/type/len/payload/crc16 = 2+2+1+1+8+2。
                   payload 8 字节正好装四轮 int16 mm/s 速度向量。

帧只有过链路才用。故障注入的 ``corrupt`` 就打在帧上：字节被翻 → crc 不过 →
解码抛 FrameError → 上层看到的就是「这段链路没收到东西」，而不是「收到一个坏对象」。

JSON Schema 在这里只是**声明 + 极简校验**，不引第三方库。目的不是完备校验，
是让接口形状变成一份能被 C 重实现对齐的契约。
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any, Callable

MAGIC = 0xA55A

# ---------------------------------------------------------------- 消息类型
SENSOR_IMU = "SENSOR_IMU"
SENSOR_TOF = "SENSOR_TOF"
SENSOR_CAM = "SENSOR_CAM"
SENSOR_ENC = "SENSOR_ENC"

PERCEPTION = "PERCEPTION"
PERCEPTION_STALE = "PERCEPTION_STALE"

LINK_HEARTBEAT = "LINK_HEARTBEAT"
LINK_STATE = "LINK_STATE"

CLAIM = "CLAIM"
GRANT = "GRANT"
NACK = "NACK"
REVOKE = "REVOKE"
VERIFY_REQ = "VERIFY_REQ"
VERIFY_RSP = "VERIFY_RSP"

MOTION_CMD = "MOTION_CMD"
ACTUATOR_SET = "ACTUATOR_SET"

SAFETY_ALERT = "SAFETY_ALERT"
SAFETY_STATE = "SAFETY_STATE"

TELEMETRY = "TELEMETRY"

TYPE_IDS: dict[str, int] = {
    LINK_HEARTBEAT: 1,
    TELEMETRY: 2,
    MOTION_CMD: 3,
    ACTUATOR_SET: 4,
    SAFETY_ALERT: 5,
}
ID_TYPES: dict[int, str] = {v: k for k, v in TYPE_IDS.items()}

# ---------------------------------------------------------------- Msg


@dataclass
class Msg:
    """模块间逻辑消息。

    刻意不带 ``injected`` 之类的字段：被测系统没有任何通道能读到「这条是不是被注入的」。
    注入痕迹只写进 trace，不写进消息。
    """

    type: str
    src: str
    dst: str
    payload: dict[str, Any] = field(default_factory=dict)
    vt_us: int = 0          # 发出时刻（虚拟时间）
    seq: int = 0            # 全局单调序号，确定性排序的 tie-break
    ttl_us: int = 0         # 0 = 不设有效期；>0 = 超过即 STALE

    def age_us(self, now_us: int) -> int:
        return now_us - self.vt_us

    def is_stale(self, now_us: int) -> bool:
        return self.ttl_us > 0 and self.age_us(now_us) > self.ttl_us

    def __repr__(self) -> str:  # trace 里够用就行
        return f"<{self.type} {self.src}->{self.dst} vt={self.vt_us}>"


# ---------------------------------------------------------------- Frame

FRAME_STRUCT = struct.Struct(">HHBB8sH")  # magic, seq, type, len, payload, crc16
FRAME_SIZE = FRAME_STRUCT.size  # 16
assert FRAME_SIZE == 16, FRAME_SIZE


class FrameError(ValueError):
    """帧不合法：魔数错 / 长度错 / crc 错。上层一律当成「这段链路没收到」。"""


def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def encode_frame(msg_type: str, seq: int, payload: bytes) -> bytes:
    tid = TYPE_IDS.get(msg_type)
    if tid is None:
        raise FrameError(f"不可上链路的类型: {msg_type}")
    if len(payload) > 8:
        raise FrameError(f"payload 超 8 字节: {len(payload)}")
    body = FRAME_STRUCT.pack(MAGIC, seq & 0xFFFF, tid, len(payload),
                             payload.ljust(8, b"\x00"), 0)
    crc = crc16_ccitt(body[:14])
    return body[:14] + struct.pack(">H", crc)


def decode_frame(raw: bytes) -> tuple[str, int, bytes]:
    if len(raw) != FRAME_SIZE:
        raise FrameError(f"帧长 {len(raw)} != 16")
    magic, seq, tid, plen, payload, crc = FRAME_STRUCT.unpack(raw)
    if magic != MAGIC:
        raise FrameError(f"magic 错: {magic:#06x}")
    if crc16_ccitt(raw[:14]) != crc:
        raise FrameError("crc 不通过")
    if plen > 8:
        raise FrameError(f"len 字段越界: {plen}")
    msg_type = ID_TYPES.get(tid)
    if msg_type is None:
        raise FrameError(f"未知 type id: {tid}")
    return msg_type, seq, payload[:plen]


def encode_wheels(mmps: tuple[int, int, int, int], msg_type: str = MOTION_CMD,
                  seq: int = 0) -> bytes:
    return encode_frame(msg_type, seq, struct.pack(">hhhh", *mmps))


def decode_wheels(raw: bytes) -> tuple[tuple[int, int, int, int], str, int]:
    msg_type, seq, payload = decode_frame(raw)
    if len(payload) != 8:
        raise FrameError("四轮向量需要 8 字节 payload")
    return struct.unpack(">hhhh", payload), msg_type, seq


# ---------------------------------------------------------------- Schema

# 极简 JSON Schema 子集：type / required / properties / enum。
# 够把「接口形状」变成可被 C 实现对齐的文本，不做完整校验。
SCHEMAS: dict[str, dict[str, Any]] = {
    PERCEPTION: {
        "type": "object",
        "required": ["frame_seq", "source_vt_us", "obstacle_m", "confidence"],
        "properties": {
            "frame_seq": {"type": "integer"},
            "source_vt_us": {"type": "integer"},
            "obstacle_m": {"type": "number"},
            "confidence": {"type": "number"},
        },
    },
    MOTION_CMD: {
        "type": "object",
        "required": ["wheels_mmps", "perception_vt_us", "token"],
        "properties": {
            "wheels_mmps": {"type": "array"},
            "perception_vt_us": {"type": "integer"},
            "token": {"type": "object"},
        },
    },
    CLAIM: {
        "type": "object",
        "required": ["scope", "priority"],
        "properties": {
            "scope": {"type": "string", "enum": ["EXECUTE"]},
            "priority": {"type": "integer"},
            "token": {"type": "object"},
        },
    },
    ACTUATOR_SET: {
        "type": "object",
        "required": ["wheels_mmps", "reason"],
        "properties": {
            "wheels_mmps": {"type": "array"},
            "reason": {"type": "string"},
        },
    },
}

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list, tuple),
    "integer": (int,),
    "number": (int, float),
    "string": (str,),
    "boolean": (bool,),
}


def validate(msg: Msg) -> list[str]:
    """返回违约列表（空 = 通过）。只查 SCHEMAS 里声明过的类型。"""
    schema = SCHEMAS.get(msg.type)
    if schema is None:
        return []
    errors: list[str] = []
    for key in schema.get("required", []):
        if key not in msg.payload:
            errors.append(f"{msg.type}: 缺字段 {key}")
    for key, prop in schema.get("properties", {}).items():
        if key not in msg.payload:
            continue
        want = prop.get("type")
        if want and want in _JSON_TYPES and not isinstance(msg.payload[key], _JSON_TYPES[want]):
            errors.append(f"{msg.type}: {key} 类型应为 {want}")
        enum = prop.get("enum")
        if enum and msg.payload[key] not in enum:
            errors.append(f"{msg.type}: {key} 不在 {enum}")
    return errors
