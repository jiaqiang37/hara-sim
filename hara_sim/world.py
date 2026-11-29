"""世界 = 真值。

注意几件事，都是有意的：

* 传感器数据由**世界**产生，不由感知模块产生。感知模块只能消费，不能自己造数据。
  这样「感知超时」才是真的超时，而不是模块自己内部算出来的结论。
* 世界不读授权、不读模块状态。它只认执行器最后一次成功下发的四轮速度。
  也就是说：如果执行层被 HOLD 了却没真的置零，车就会继续走——这正是不变式该抓的。
* 四轮速度走 ``protocol.encode_wheels``/``decode_wheels``，与链路同构（8 字节 payload）。
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

from . import protocol as P
from .bus import Bus
from .kernel import Engine, us

# 采样周期（与这条会话里定的仿真假设一致）
IMU_PERIOD_US = us(10)      # 100Hz
TOF_PERIOD_US = us(50)      # 20Hz
CAM_PERIOD_US = us(1000 / 15)  # 15fps -> 66667us
ENC_PERIOD_US = us(20)      # 50Hz

# 麦克纳姆几何（先按底座 STL 的估算，仿真假设，不是物料结论）
WHEEL_RADIUS_M = 0.032
LX_PLUS_LY_M = 0.150

OBSTACLE_X_M = 2.0


@dataclass
class VehicleTruth:
    x: float = 0.0
    y: float = 0.0
    theta: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    omega: float = 0.0
    wheels_mmps: tuple[int, int, int, int] = (0, 0, 0, 0)
    # 最后一条**真正下发到执行器**的速度，与被拒绝的计划无关
    applied_at_us: int = -1
    obstacles: list[float] = field(default_factory=lambda: [OBSTACLE_X_M])

    def obstacle_ahead(self) -> float:
        return max(0.0, min(self.obstacles) - self.x)


class World:
    def __init__(self, engine: Engine, bus: Bus, trace, duration_us: int):
        self.engine = engine
        self.bus = bus
        self.trace = trace
        self.duration_us = duration_us
        self.truth = VehicleTruth()
        self.rng = engine.rng("sensors")
        self._enc_last = (0, 0, 0, 0)
        self._pose_counter = 0

    # ---------------------------------------------------------- 生命周期
    def start(self) -> None:
        self.trace.event("world", module="world", vt_us=0, reason="REASON_BOOT",
                         note="world 开始产数据")
        self.engine.every(us(10), self._integrate, tag="world.integrate")
        self.engine.every(IMU_PERIOD_US, self._emit_imu, tag="world.imu")
        self.engine.every(TOF_PERIOD_US, self._emit_tof, tag="world.tof")
        self.engine.every(CAM_PERIOD_US, self._emit_cam, tag="world.cam")
        self.engine.every(ENC_PERIOD_US, self._emit_enc, tag="world.enc")

    # ---------------------------------------------------------- 执行器
    def apply_actuators(self, wheels_mmps: tuple[int, int, int, int], vt_us: int,
                        source: str = "executor") -> None:
        """执行器接口（最终生效的那一层）。

        ``source`` 必须记进 trace：I6 要判「安全层置零之后，有没有别的模块又把它顶起来」。
        现实里对应的是 MOS 驱动 / STM32 PWM 寄存器这一层，两条路径都能写。
        """
        self.truth.wheels_mmps = wheels_mmps
        self.truth.applied_at_us = vt_us
        self.trace.event("actuator", module="world", vt_us=vt_us,
                         reason="REASON_CMD_OK", wheels=list(wheels_mmps), source=source)

    # ---------------------------------------------------------- 物理积分
    def _integrate(self) -> None:
        v0, v1, v2, v3 = (w / 1000.0 for w in self.truth.wheels_mmps)
        self.truth.vx = (v0 + v1 + v2 + v3) / 4.0
        self.truth.vy = (-v0 + v1 - v2 + v3) / 4.0
        self.truth.omega = (-v0 + v1 - v2 + v3) / (4.0 * LX_PLUS_LY_M)
        dt = 0.01
        self.truth.x += (self.truth.vx * math.cos(self.truth.theta)
                         - self.truth.vy * math.sin(self.truth.theta)) * dt
        self.truth.y += (self.truth.vx * math.sin(self.truth.theta)
                         + self.truth.vy * math.cos(self.truth.theta)) * dt
        self.truth.theta += self.truth.omega * dt
        if self.truth.x < 0:
            self.truth.x = 0.0
        # 100ms 采一次位姿，给可视化用（俯视图要画车怎么走的）
        self._pose_counter += 1
        if self._pose_counter % 10 == 0:
            self.trace.event("pose", module="world", vt_us=self.engine.now_us,
                             reason="REASON_TICK", x=round(self.truth.x, 4),
                             theta=round(self.truth.theta, 4),
                             obstacle_m=round(self.truth.obstacle_ahead(), 4))

    # ---------------------------------------------------------- 传感器
    def _jitter(self, sigma: float) -> float:
        return self.rng.gauss(0.0, sigma)

    def _emit_imu(self) -> None:
        t = self.engine.now_us
        msg = P.Msg(type=P.SENSOR_IMU, src="world", dst="perception",
                    payload={"gz": self.truth.omega + self._jitter(0.01),
                             "ax": self.truth.vx + self._jitter(0.02),
                             "sample_vt_us": t})
        self.bus.send(msg)

    def _emit_tof(self) -> None:
        t = self.engine.now_us
        d = self.truth.obstacle_ahead() + self._jitter(0.005)
        msg = P.Msg(type=P.SENSOR_TOF, src="world", dst="perception",
                    payload={"obstacle_m": max(0.0, d), "sample_vt_us": t})
        self.bus.send(msg)

    def _emit_cam(self) -> None:
        t = self.engine.now_us
        d = self.truth.obstacle_ahead() + self._jitter(0.01)
        msg = P.Msg(type=P.SENSOR_CAM, src="world", dst="perception",
                    payload={"obstacle_m": max(0.0, d), "objects": 1,
                             "sample_vt_us": t})
        self.bus.send(msg)

    def _emit_enc(self) -> None:
        t = self.engine.now_us
        ticks = tuple(int(w * 0.02 / (2 * math.pi * WHEEL_RADIUS_M) * 1000)
                      for w in self.truth.wheels_mmps)
        delta = tuple(a - b for a, b in zip(ticks, self._enc_last))
        self._enc_last = ticks
        msg = P.Msg(type=P.SENSOR_ENC, src="world", dst="perception",
                    payload={"delta": list(delta), "sample_vt_us": t})
        self.bus.send(msg)


def wheels_from_frame(raw: bytes) -> tuple[tuple[int, int, int, int], str, int]:
    return P.decode_wheels(raw)


def wheels_to_frame(wheels: tuple[int, int, int, int], seq: int = 0) -> bytes:
    return P.encode_wheels(wheels, P.MOTION_CMD, seq)


__all__ = [
    "World", "VehicleTruth", "IMU_PERIOD_US", "TOF_PERIOD_US",
    "CAM_PERIOD_US", "ENC_PERIOD_US", "wheels_from_frame", "wheels_to_frame",
    "struct",
]
