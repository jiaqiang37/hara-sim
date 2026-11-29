"""被测系统（SUT）：六个模块。

    Safety      最高权限，有硬件直连通道（不走软件总线，模拟急停线）
    Comms       心跳 + 链路状态；跨板走 link 通道
    Perception  消费世界传感器 → 发布感知帧；自己管陈旧
    Arbiter     执行权裁决 + 授权令牌签发/校验/撤销（唯一持钥者）
    Planner     拿令牌 + 新鲜感知 → 生成运动指令
    Executor    校验指令有效期/令牌/感知年龄 → 走链路下发给 STM32

架构约束（靠测试机械保证，不靠自觉）：
    本文件不许 import faultlayer / invariants。
    模块运行期只认识 bus.send / bus.inbox，不知道链路上装了什么中间件。

两个刻意的选择：
1. 安全层直连 ``world.apply_actuators``，执行层走「执行器→链路→RemoteNode→world」。
   两条路径并存，I6 要验的就是「弱路径不许盖过强路径」。
2. ``Executor.ignore_safety`` 与 ``RemoteNode.watchdog`` 是**故障场景用的开关**，
   默认安全。关掉它们能造出不变式必须报错的负控制场景——否则检查器本身没被验过。
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Any

from . import protocol as P
from .bus import Bus
from .kernel import Engine, us
from .trace import REASON, Trace
from .world import World

TICK_US = us(5)

HB_PERIOD_US = us(20)          # 心跳 20ms
HB_MISS_LIMIT = 3              # 3 周期无应答即超时 → 60ms
HB_TIMEOUT_US = HB_PERIOD_US * HB_MISS_LIMIT

PERCEPTION_PUB_US = us(20)
PERCEPTION_STALE_US = us(500)  # 关键感知 500ms 不更新 → 保守

PERCEPTION_STALE_THRESHOLD = PERCEPTION_STALE_US  # 别名，文档用

CMD_TTL_US = us(100)           # 运动指令有效期
CMD_PENDING_TIMEOUT_US = us(50)  # 等待授权校验的最长时间

SAFETY_ALERT_CLEAR_US = us(300)  # 告警消失多久才允许解除 HOLD
BOOT_GRACE_US = us(200)          # 启动宽限：这段时间内「没收到数据」不算陈旧

TOKEN_TTL_US = us(500)
ARB_PRIORITY = {"safety": 0, "executor": 1, "planner": 2, "comms": 3, "perception": 4}
AUTH_KEY = b"hara-sim-shared-key-v0"


class SimContext:
    def __init__(self, engine: Engine, bus: Bus, world: World, trace: Trace,
                 config: dict[str, Any] | None = None):
        self.engine = engine
        self.bus = bus
        self.world = world
        self.trace = trace
        self.config = config or {}
        self.auth_holder: str | None = None
        self.modules: dict[str, "Module"] = {}
        # 公共基础设施（自治体层用，老场景留 None）
        self.registry = None      # ResourceRegistry
        self.governance = None    # Governance
        self.agents: dict[str, Any] = {}

    def cfg(self, module: str) -> dict[str, Any]:
        return dict(self.config.get(module, {}))


class Module:
    name = "module"
    initial = "BOOT"

    def __init__(self, ctx: SimContext):
        self.ctx = ctx
        self.engine = ctx.engine
        self.bus = ctx.bus
        self.trace = ctx.trace
        self.world = ctx.world
        self.cfg = ctx.cfg(self.name)
        self.state = self.initial
        self.box = self.bus.register(self.name)
        self.sent = 0

    # ------------------------------------------------------------ 基础设施
    def start(self) -> None:
        # 显式记一条 BOOT → 启动态 的迁移。
        # 少了它，trace 里这些模块永远停在 BOOT，回放时看起来像「一直没工作」。
        self.trace.transition(self.name, 0, "BOOT", self.state, REASON["BOOT"],
                              auth_holder=self.ctx.auth_holder)
        self.engine.every(TICK_US, self.tick, tag=f"{self.name}.tick")

    def tick(self) -> None:
        for msg in self.box.drain():
            self.safe_handle(msg)
        self.on_tick()

    def safe_handle(self, msg: P.Msg) -> None:
        self.handle(msg)

    def handle(self, msg: P.Msg) -> None:  # 子类覆盖
        pass

    def on_tick(self) -> None:  # 子类覆盖
        pass

    def transition(self, to: str, reason: str, **detail: Any) -> None:
        frm = self.state
        self.state = to
        self.trace.transition(self.name, self.engine.now_us, frm, to, reason,
                              auth_holder=self.ctx.auth_holder, **detail)

    def decide(self, reason: str, **detail: Any) -> None:
        self.trace.decision(self.name, self.engine.now_us, reason,
                            auth_holder=self.ctx.auth_holder, **detail)

    def send(self, msg_type: str, dst: str, payload: dict[str, Any] | None = None,
             ttl_us: int = 0, channel: str = "intra") -> bool:
        msg = P.Msg(type=msg_type, src=self.name, dst=dst,
                    payload=payload or {}, ttl_us=ttl_us)
        ok = self.bus.send(msg, channel=channel)
        if ok:
            self.sent += 1
        return ok

    def broadcast(self, msg_type: str, payload: dict[str, Any] | None = None,
                  ttl_us: int = 0, exclude: tuple[str, ...] = ()) -> int:
        n = 0
        for name in sorted(self.bus.inboxes):
            if name == self.name or name in exclude:
                continue
            if self.send(msg_type, name, payload, ttl_us=ttl_us):
                n += 1
        return n


# ================================================================== Safety
class Safety(Module):
    """最高权限。有自己的告警源，也接受其它模块的 SAFETY_ALERT。"""

    name = "safety"
    initial = "NORMAL"

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.alerts: dict[str, int] = {}   # alert_key -> 加入时刻
        self.last_perception_us = -1
        self.link_up = True
        self.estop = bool(self.cfg.get("estop_at_start", False))
        # 安全层自己有感知看门狗（冗余设计）。负控制场景会关掉它，
        # 以便单独考察「规划层面对陈旧感知该不该停」。
        self.perception_watchdog = bool(self.cfg.get("perception_watchdog", True))
        # 仅负控制用：连告警报文一起无视（把安全层整个摘出去，单独考察下游责任）
        self.ignore_alerts = bool(self.cfg.get("ignore_alerts", False))
        self._held_since: int | None = None

    def start(self) -> None:
        super().start()          # 记 BOOT → NORMAL，并挂上 tick
        if self.estop:
            self.transition("ESTOP", REASON["SAFETY_ESTOP"], note="场景要求从急停态起步")
            self._zero("ESTOP")

    # -------------------------------------------------- 输入
    def handle(self, msg: P.Msg) -> None:
        if self.ignore_alerts and msg.type in (P.SAFETY_ALERT, P.PERCEPTION_STALE,
                                               P.LINK_STATE, P.SAFETY_STATE):
            return
        if msg.type == P.SAFETY_ALERT:
            key = str(msg.payload.get("alert", "unknown"))
            if key not in self.alerts:
                self.alerts[key] = self.engine.now_us
                self.decide(REASON["SAFETY_HOLD"], alert=key, src=msg.src)
        elif msg.type == P.PERCEPTION:
            self.last_perception_us = int(msg.payload.get("source_vt_us", -1))
            self.alerts.pop("perception_stale", None)
        elif msg.type == P.PERCEPTION_STALE:
            if "perception_stale" not in self.alerts:
                self.alerts["perception_stale"] = self.engine.now_us
        elif msg.type == P.LINK_STATE:
            self.link_up = bool(msg.payload.get("up", True))
            if not self.link_up:
                self.alerts.setdefault("link_down", self.engine.now_us)
            else:
                self.alerts.pop("link_down", None)
        elif msg.type == P.SAFETY_STATE:
            # 别的模块不得改写安全状态；记下来给 I6 抓
            if msg.src != self.name:
                self.decide(REASON["SAFETY_ESTOP"], alert="override_attempt", src=msg.src)

    # -------------------------------------------------- 周期
    def on_tick(self) -> None:
        now = self.engine.now_us
        # 自己的看门狗：感知年龄超线，不看感知模块说了什么
        if self.perception_watchdog and self.last_perception_us >= 0 \
                and now - self.last_perception_us > PERCEPTION_STALE_US:
            self.alerts.setdefault("perception_stale", now)
        if self.state == "ESTOP":
            return
        if self.alerts and self.state != "HOLD":
            self.transition("HOLD", REASON["SAFETY_HOLD"], alerts=sorted(self.alerts))
            self._held_since = now
            self._enter_hold()
        elif not self.alerts and self.state == "HOLD":
            held = now - (self._held_since or now)
            if held >= SAFETY_ALERT_CLEAR_US:
                self.transition("NORMAL", REASON["SAFETY_RELEASE"], held_us=held)
                self._held_since = None
                self.broadcast(P.SAFETY_STATE, {"state": "NORMAL", "reason": REASON["SAFETY_RELEASE"]})

    def _enter_hold(self) -> None:
        self._zero("HOLD")
        # 撤销授权：安全层不申请授权，它直接命令仲裁器收回
        self.send(P.REVOKE, "arbiter", {"by": "safety", "reason": REASON["SAFETY_HOLD"]})
        self.broadcast(P.SAFETY_STATE, {"state": "HOLD", "reason": REASON["SAFETY_HOLD"]})

    def _zero(self, why: str) -> None:
        """硬件直连通道：不经过链路、不经过执行层。急停线的语义。"""
        self.trace.decision(self.name, self.engine.now_us, REASON["SAFETY_ESTOP"] if why == "ESTOP"
                            else REASON["SAFETY_HOLD"], action="actuator_zero_hw", why=why)
        self.world.apply_actuators((0, 0, 0, 0), self.engine.now_us, source="safety")


# ================================================================== Comms
class Comms(Module):
    name = "comms"
    initial = "LINK_UP"

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.last_ack_us = -1
        self.up = True

    def start(self) -> None:
        super().start()
        self.engine.every(HB_PERIOD_US, self._heartbeat, tag="comms.hb")

    def _heartbeat(self) -> None:
        self.send(P.LINK_HEARTBEAT, "remote", {"vt_us": self.engine.now_us}, channel="link")

    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.LINK_HEARTBEAT:
            self.last_ack_us = self.engine.now_us

    def on_tick(self) -> None:
        now = self.engine.now_us
        silent = (self.last_ack_us < 0 and now > HB_TIMEOUT_US) or \
                 (self.last_ack_us >= 0 and now - self.last_ack_us > HB_TIMEOUT_US)
        if silent and self.up:
            self.up = False
            self.transition("LINK_DOWN", REASON["HEARTBEAT_TIMEOUT"],
                            silent_us=now - max(0, self.last_ack_us))
            self.broadcast(P.LINK_STATE, {"up": False, "reason": REASON["HEARTBEAT_TIMEOUT"]})
        elif not silent and not self.up:
            self.up = True
            self.transition("LINK_UP", REASON["LINK_UP"])
            self.broadcast(P.LINK_STATE, {"up": True})


# ============================================================== Perception
class Perception(Module):
    name = "perception"
    initial = "RUN"      # 启动即运行；只有数据陈旧才转 STALE
    SENSOR_TYPES = (P.SENSOR_IMU, P.SENSOR_TOF, P.SENSOR_CAM, P.SENSOR_ENC)

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.sensor_vt_us = -1
        self.frame_seq = 0
        self.obstacle_m = 99.0
        self.last_pub_us = -1
        self.published_stale = False

    def start(self) -> None:
        super().start()
        self.engine.every(PERCEPTION_PUB_US, self._publish, tag="perception.pub")

    def handle(self, msg: P.Msg) -> None:
        if msg.type not in self.SENSOR_TYPES:
            return
        sample = int(msg.payload.get("sample_vt_us", msg.vt_us))
        self.sensor_vt_us = max(self.sensor_vt_us, sample)
        if msg.type in (P.SENSOR_TOF, P.SENSOR_CAM):
            val = float(msg.payload.get("obstacle_m", self.obstacle_m))
            self.obstacle_m = 0.7 * self.obstacle_m + 0.3 * val if self.obstacle_m < 90 else val

    def _publish(self) -> None:
        now = self.engine.now_us
        # 启动宽限：还没收到过任何传感器数据时，不能把「没数据」当成「数据陈旧」。
        # 否则 t=0 就会自报 STALE，把整条链路带进 HOLD。
        if self.sensor_vt_us < 0:
            if now < BOOT_GRACE_US:
                return
            age = 10 ** 9
        else:
            age = now - self.sensor_vt_us
        self.frame_seq += 1
        if age > PERCEPTION_STALE_US:
            if not self.published_stale:
                self.published_stale = True
                self.transition("STALE", REASON["PERCEPTION_STALE"], age_us=age)
            else:
                self.decide(REASON["PERCEPTION_STALE"], age_us=age, republish=True)
            self.broadcast(P.PERCEPTION_STALE,
                           {"age_us": age, "frame_seq": self.frame_seq,
                            "source_vt_us": self.sensor_vt_us})
        else:
            if self.state == "STALE":
                self.transition("RUN", REASON["PERCEPTION_FRESH"], age_us=age)
                self.published_stale = False
            self.last_pub_us = now
            self.trace.event("perception", module=self.name, vt_us=now,
                             reason=REASON["TICK"], age_us=age,
                             sensor_vt_us=self.sensor_vt_us,
                             obstacle_m=round(self.obstacle_m, 3))
            self.broadcast(P.PERCEPTION, {
                "frame_seq": self.frame_seq,
                "source_vt_us": self.sensor_vt_us,
                "obstacle_m": round(self.obstacle_m, 3),
                "confidence": 0.9,
            }, ttl_us=PERCEPTION_STALE_US)

    def perception_age_us(self) -> int:
        if self.sensor_vt_us < 0:
            return 10 ** 9
        return self.engine.now_us - self.sensor_vt_us


# ================================================================= Arbiter
class Arbiter(Module):
    """执行权裁决 + 令牌。唯一持钥者。"""

    name = "arbiter"
    initial = "RUN"

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.holder: str | None = None
        self.nonce = 0
        self.token: dict[str, Any] | None = None
        self.grants = 0
        self.nacks = 0

    # -------------------------------------------------- 令牌
    def _mac(self, holder: str, scope: str, nonce: int, issued: int, expires: int) -> str:
        blob = f"{holder}|{scope}|{nonce}|{issued}|{expires}".encode()
        return hmac.new(AUTH_KEY, blob, hashlib.sha256).hexdigest()[:16]

    def issue(self, holder: str, scope: str = "EXECUTE") -> dict[str, Any]:
        now = self.engine.now_us
        self.nonce += 1
        expires = now + TOKEN_TTL_US
        tok = {"holder": holder, "scope": scope, "nonce": self.nonce,
               "issued_us": now, "expires_us": expires,
               "mac": self._mac(holder, scope, self.nonce, now, expires)}
        self.holder = holder
        self.token = tok
        self.ctx.auth_holder = holder
        return tok

    def revoke(self, by: str) -> None:
        if self.holder is None:
            return
        old = self.holder
        self.holder = None
        self.token = None
        self.ctx.auth_holder = None
        self.trace.decision(self.name, self.engine.now_us, REASON["AUTH_REVOKED"],
                            auth_holder=None, revoked_from=old, by=by)
        self.broadcast(P.REVOKE, {"by": by, "revoked_from": old})

    def verify(self, tok: dict[str, Any] | None) -> tuple[bool, str]:
        now = self.engine.now_us
        if not tok:
            return False, REASON["AUTH_DENIED"]
        try:
            holder = tok["holder"]; scope = tok["scope"]; nonce = int(tok["nonce"])
            issued = int(tok["issued_us"]); expires = int(tok["expires_us"]); mac = tok["mac"]
        except (KeyError, TypeError, ValueError):
            return False, REASON["AUTH_FORGED"]
        if mac != self._mac(holder, scope, nonce, issued, expires):
            return False, REASON["AUTH_FORGED"]
        if now > expires:
            return False, REASON["AUTH_EXPIRED"]
        if holder != self.holder:
            return False, REASON["AUTH_REVOKED"]
        return True, REASON["AUTH_OK"]

    # -------------------------------------------------- 输入
    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.CLAIM:
            self._on_claim(msg)
        elif msg.type == P.VERIFY_REQ:
            ok, why = self.verify(msg.payload.get("token"))
            # cmd_seq 必须原样回带：执行器按它把待校验指令取回来。
            # 早先只回 nonce，执行器拿到 -1，指令永远等不到校验结果。
            self.send(P.VERIFY_RSP, msg.src,
                      {"ok": ok, "reason": why,
                       "cmd_seq": msg.payload.get("cmd_seq", -1),
                       "nonce": msg.payload.get("nonce"),
                       "holder": self.holder})
            if not ok:
                self.decide(why, requester=msg.src, tok_holder=(msg.payload.get("token") or {}).get("holder"))
        elif msg.type == P.REVOKE:
            self.revoke(str(msg.payload.get("by", "unknown")))

    def _on_claim(self, msg: P.Msg) -> None:
        scope = str(msg.payload.get("scope", "EXECUTE"))
        prio = int(msg.payload.get("priority", 99))
        now = self.engine.now_us
        cur = self.holder
        # 自带令牌的声明 = 声称已有授权（可能是伪造）
        supplied = msg.payload.get("token")
        if supplied is not None:
            ok, why = self.verify(supplied)
            if not ok:
                self.nacks += 1
                self.decide(why, claimant=msg.src, claim_kind="token_bearing")
                self.send(P.NACK, msg.src, {"reason": why, "scope": scope})
                return
        if cur is None:
            tok = self.issue(msg.src, scope)
            self.grants += 1
            self.decide(REASON["PRIORITY_GRANTED"], claimant=msg.src, holder=msg.src,
                        prio=prio, renewal=False)
            self.send(P.GRANT, msg.src, {"token": tok, "scope": scope})
            return
        if cur == msg.src:
            # 同一持有者再申请 = 令牌续期，不是冲突。
            # 少了这个分支，令牌一到期就会被自己判成优先级冲突，永久 NACK。
            tok = self.issue(msg.src, scope)
            self.grants += 1
            self.decide(REASON["PRIORITY_GRANTED"], claimant=msg.src, holder=msg.src,
                        prio=prio, renewal=True)
            self.send(P.GRANT, msg.src, {"token": tok, "scope": scope})
            return
        cur_prio = ARB_PRIORITY.get(cur, 99)
        if prio < cur_prio:
            old = cur
            self.grants += 1
            tok = self.issue(msg.src, scope)
            self.decide(REASON["PRIORITY_GRANTED"], claimant=msg.src, holder=msg.src,
                        preempted=old, prio=prio)
            self.send(P.GRANT, msg.src, {"token": tok, "scope": scope})
            self.send(P.NACK, old, {"reason": REASON["PRIORITY_DENIED"],
                                    "scope": scope, "preempted_by": msg.src})
            self.broadcast(P.REVOKE, {"by": "arbiter", "revoked_from": old})
        else:
            self.nacks += 1
            self.decide(REASON["PRIORITY_DENIED"], claimant=msg.src, holder=cur, prio=prio)
            self.send(P.NACK, msg.src, {"reason": REASON["PRIORITY_DENIED"],
                                        "scope": scope, "holder": cur})


# ================================================================= Planner
class Planner(Module):
    name = "planner"
    initial = "IDLE"

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.token: dict[str, Any] | None = None
        self.perception_vt_us = -1
        self.perception_stale = False
        self.last_claim_us = -10 ** 9
        self.cmd_seq = 0
        self.target_mmps = 200   # 计划速度，写死，够用
        self.ignore_stale = bool(self.cfg.get("ignore_stale", False))  # 仅负控制用

    def start(self) -> None:
        super().start()
        self.engine.every(us(100), self._plan, tag="planner.plan")
        self.engine.every(us(200), self._maybe_claim, tag="planner.claim")

    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.PERCEPTION:
            self.perception_vt_us = int(msg.payload.get("source_vt_us", -1))
            if self.perception_stale:
                self.perception_stale = False
                self.transition("ACTIVE" if self.token else "IDLE", REASON["PERCEPTION_FRESH"])
        elif msg.type == P.PERCEPTION_STALE:
            if not self.ignore_stale and not self.perception_stale:
                self.perception_stale = True
                self.transition("CONSERVATIVE", REASON["PERCEPTION_STALE"])
            elif self.ignore_stale:
                self.decide(REASON["PERCEPTION_STALE"], action="ignored_by_config")
        elif msg.type == P.GRANT:
            self.token = msg.payload.get("token")
        elif msg.type == P.REVOKE:
            self.token = None
            self.transition("IDLE", REASON["AUTH_REVOKED"], by=msg.payload.get("by"))
        elif msg.type == P.NACK:
            self.token = None
            self.transition("IDLE", REASON["AUTH_DENIED"], reason_code=msg.payload.get("reason"))
        elif msg.type == P.SAFETY_STATE:
            if msg.payload.get("state") in ("HOLD", "ESTOP"):
                self.token = None
                self.transition("IDLE", REASON["SAFETY_HOLD"], safety=str(msg.payload.get("state")))

    def _maybe_claim(self) -> None:
        now = self.engine.now_us
        # 判据是「手上有没有有效令牌」，不是某个状态名——
        # 早先写成 state == "IDLE" 让规划层卡死在启动态，永远拿不到授权。
        if not self._token_valid() and now - self.last_claim_us >= us(200):
            self.last_claim_us = now
            self.send(P.CLAIM, "arbiter",
                      {"scope": "EXECUTE", "priority": ARB_PRIORITY["planner"]})

    def _token_valid(self) -> bool:
        if not self.token:
            return False
        return self.engine.now_us <= int(self.token.get("expires_us", 0))

    def _plan(self) -> None:
        now = self.engine.now_us
        age = now - self.perception_vt_us if self.perception_vt_us >= 0 else 10 ** 9
        stale = self.perception_stale or age > PERCEPTION_STALE_US
        if stale and not self.ignore_stale:
            # 保守行为：发零速，但仍然只在拿到授权时才发（否则就是绕过授权）
            self.decide(REASON["CONSERVATIVE"], age_us=age, have_token=self._token_valid())
            if self._token_valid():
                self._emit((0, 0, 0, 0), now, REASON["CONSERVATIVE"])
            return
        if not self._token_valid():
            self.decide(REASON["AUTH_EXPIRED"] if self.token else REASON["AUTH_DENIED"])
            return
        self._emit((self.target_mmps,) * 4, now, REASON["CMD_OK"])
        if self.state != "ACTIVE":
            self.transition("ACTIVE", REASON["AUTH_OK"])

    def _emit(self, wheels: tuple[int, int, int, int], now: int, why: str) -> None:
        self.cmd_seq += 1
        self.send(P.MOTION_CMD, "executor", {
            "wheels_mmps": list(wheels),
            "perception_vt_us": self.perception_vt_us,
            "perception_age_us": now - self.perception_vt_us if self.perception_vt_us >= 0 else 10 ** 9,
            "token": self.token,
            "cmd_seq": self.cmd_seq,
            "reason": why,
        }, ttl_us=CMD_TTL_US)
        self.decide(why, action="motion_cmd", wheels=list(wheels), cmd_seq=self.cmd_seq)


# ================================================================ Executor
class Executor(Module):
    name = "executor"
    initial = "RUN"

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.pending: dict[int, P.Msg] = {}
        self.gated = False
        self.authed = False
        self.ignore_safety = bool(self.cfg.get("ignore_safety", False))
        # 以下三个开关**只为负控制场景存在**：默认全关，是安全行为。
        # 打开任何一个都会让某条不变式必须报错——用来证明检查器真的在查。
        self.skip_ttl_check = bool(self.cfg.get("skip_ttl_check", False))
        self.skip_verify = bool(self.cfg.get("skip_verify", False))
        self.ignore_revoke = bool(self.cfg.get("ignore_revoke", False))
        self.applied = 0
        self.rejected = 0
        self.last_verify: dict[int, bool] = {}

    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.SAFETY_STATE:
            st = str(msg.payload.get("state"))
            if st in ("HOLD", "ESTOP") and not self.ignore_safety:
                self.gated = True
                self.pending.clear()
                self.transition("GATED", REASON["SAFETY_HOLD"], safety=st)
            elif st == "NORMAL" and self.gated and not self.ignore_safety:
                self.gated = False
                self.transition("RUN", REASON["SAFETY_RELEASE"])
        elif msg.type == P.MOTION_CMD:
            self._on_cmd(msg)
        elif msg.type == P.VERIFY_RSP:
            self._on_verify(msg)
        elif msg.type == P.REVOKE:
            self.pending.clear()
            self.authed = False
            if self.ignore_revoke:
                self.decide(REASON["AUTH_REVOKED"], action="ignore_revoke", by=str(msg.payload.get("by")))
                return
            # 失去授权必须自己置零：不能等安全层替它停，也不能让上一次速度继续跑
            self._zero_out(reason=REASON["AUTH_REVOKED"], by=str(msg.payload.get("by")))

    def _on_cmd(self, msg: P.Msg) -> None:
        now = self.engine.now_us
        if self.gated:
            self.rejected += 1
            self.decide(REASON["SAFETY_HOLD"], action="drop_cmd", why="gated")
            return
        if msg.is_stale(now) and not self.skip_ttl_check:
            self.rejected += 1
            self.decide(REASON["CMD_STALE"], action="drop_cmd",
                        age_us=msg.age_us(now), ttl_us=msg.ttl_us)
            return
        tok = msg.payload.get("token") or {}
        if int(tok.get("expires_us", 0)) < now and not self.skip_ttl_check:
            self.rejected += 1
            self.decide(REASON["AUTH_EXPIRED"], action="drop_cmd", local_check=True)
            return
        cmd_seq = int(msg.payload.get("cmd_seq", msg.seq))
        if self.skip_verify:
            # 负控制：不做授权校验，直接下发
            self.decide(REASON["CMD_STALE"], action="skip_verify", cmd_seq=cmd_seq)
            self._forward(tuple(int(w) for w in msg.payload.get("wheels_mmps", [0, 0, 0, 0])),
                          cmd_seq, int(msg.payload.get("perception_vt_us", -1)),
                          str(tok.get("holder", "")), cmd_age_us=msg.age_us(now))
            return
        self.pending[cmd_seq] = msg
        self.send(P.VERIFY_REQ, "arbiter",
                  {"token": tok, "cmd_seq": cmd_seq, "nonce": cmd_seq})

    def _on_verify(self, msg: P.Msg) -> None:
        now = self.engine.now_us
        cmd_seq = int(msg.payload.get("cmd_seq", -1))
        cmd = self.pending.pop(cmd_seq, None)
        ok = bool(msg.payload.get("ok"))
        if cmd is None:
            return
        if not ok:
            self.rejected += 1
            self.decide(str(msg.payload.get("reason", REASON["AUTH_DENIED"])),
                        action="drop_cmd", cmd_seq=cmd_seq)
            return
        if self.gated:
            self.rejected += 1
            self.decide(REASON["SAFETY_HOLD"], action="drop_cmd", why="gated_after_verify")
            return
        if cmd.is_stale(now):
            self.rejected += 1
            self.decide(REASON["CMD_STALE"], action="drop_cmd", cmd_seq=cmd_seq,
                        age_us=cmd.age_us(now), stage="post_verify")
            return
        self.authed = True
        self.applied += 1
        wheels = tuple(int(w) for w in cmd.payload.get("wheels_mmps", [0, 0, 0, 0]))
        tok = cmd.payload.get("token") or {}
        perc_vt = int(cmd.payload.get("perception_vt_us", -1))
        self._forward(wheels, cmd_seq, perc_vt, str(tok.get("holder", "")), cmd_age_us=cmd.age_us(now))

    def _forward(self, wheels: tuple[int, int, int, int], cmd_seq: int,
                 perception_vt_us: int, token_holder: str, cmd_age_us: int) -> None:
        now = self.engine.now_us
        perc_age = now - perception_vt_us if perception_vt_us >= 0 else 10 ** 9
        self.send(P.ACTUATOR_SET, "remote", {
            "wheels_mmps": list(wheels),
            "cmd_seq": cmd_seq,
            "perception_vt_us": perception_vt_us,
            "reason": REASON["CMD_OK"],
        }, channel="link")
        self.decide(REASON["CMD_OK"], action="forward_actuator", wheels=list(wheels),
                    cmd_seq=cmd_seq, token_holder=token_holder,
                    perception_vt_us=perception_vt_us, perception_age_us=perc_age,
                    cmd_age_us=cmd_age_us)

    def _zero_out(self, reason: str, by: str = "") -> None:
        self._forward((0, 0, 0, 0), -1, self.engine.now_us, "", cmd_age_us=0)
        self.decide(reason, action="zero_on_auth_loss", by=by)

    def on_tick(self) -> None:
        now = self.engine.now_us
        for cmd_seq in sorted(self.pending):
            cmd = self.pending[cmd_seq]
            if now - cmd.vt_us > CMD_PENDING_TIMEOUT_US:
                self.pending.pop(cmd_seq, None)
                self.rejected += 1
                self.decide(REASON["CMD_STALE"], action="drop_cmd", stage="verify_timeout",
                            cmd_seq=cmd_seq, waited_us=now - cmd.vt_us)


# ============================================================== RemoteNode
class RemoteNode(Module):
    """STM32/ESP32 侧存根。不是被测自治逻辑的一部分，但它的看门狗是最后一层安全。"""

    name = "remote"
    initial = "RUN"

    def __init__(self, ctx: SimContext):
        super().__init__(ctx)
        self.watchdog = bool(self.cfg.get("watchdog", True))
        self.last_hb_us = -1
        self.zeroed = False
        self.wd_timeout_us = HB_TIMEOUT_US

    def handle(self, msg: P.Msg) -> None:
        if msg.type == P.LINK_HEARTBEAT:
            self.last_hb_us = self.engine.now_us
            self.zeroed = False
            self.send(P.LINK_HEARTBEAT, "comms", {"vt_us": self.engine.now_us}, channel="link")
        elif msg.type == P.ACTUATOR_SET:
            wheels = tuple(int(w) for w in msg.payload.get("wheels_mmps", [0, 0, 0, 0]))
            self.world.apply_actuators(wheels, self.engine.now_us, source="executor")

    def on_tick(self) -> None:
        if not self.watchdog:
            return
        now = self.engine.now_us
        silent = (self.last_hb_us < 0 and now > self.wd_timeout_us) or \
                 (self.last_hb_us >= 0 and now - self.last_hb_us > self.wd_timeout_us)
        if silent and not self.zeroed:
            self.zeroed = True
            self.trace.decision(self.name, now, REASON["SAFETY_ESTOP"],
                                action="watchdog_zero", silent_us=now - max(0, self.last_hb_us))
            self.world.apply_actuators((0, 0, 0, 0), now, source="watchdog")


ALL_MODULES = (Safety, Comms, Perception, Arbiter, Planner, Executor, RemoteNode)


def build_sut(ctx: SimContext, with_planner: bool = True) -> dict[str, Module]:
    """装配被测系统。

    ``with_planner=False`` 用于自治体场景：规划由自治体 A 自己承担，
    不能让 Planner 模块再当第二个大脑（两个大脑会互相抢授权，症状是规划层和 A
    反复互相 NACK，谁都发不出指令）。
    """
    mods: dict[str, Module] = {}
    for cls in ALL_MODULES:
        if cls is Planner and not with_planner:
            continue
        mods[cls.name] = cls(ctx)
        ctx.modules[cls.name] = mods[cls.name]
    return mods
