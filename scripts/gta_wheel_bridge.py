"""gta_wheel_bridge: drive GTA 6 (via PS Remote Play) with a Moza wheel,
pedals and handbrake, with synthesized force feedback.

Runs on the SIM-RIG PC. GTA 6 has no wheel support, so this:
  1. reads the Moza devices (wheel base, pedals, handbrake, buttons) via SDL,
  2. merges them into ONE virtual controller (ViGEm, via vgamepad) that
     chiaki-ng / PS Remote Play forwards to the PS5,
  3. invents force feedback on the wheel base, since GTA sends none:
       - centring spring + damper, computed on the base itself (no lag),
         heavier at speed;
       - road rumble, bump and crash kicks from the video-derived telemetry
         that scripts/gta_motion.py sends from the Capture PC.

First run:  python gta_wheel_bridge.py --setup       (detects your controls)
Then:       python gta_wheel_bridge.py               (runs the bridge)
FFB check:  python gta_wheel_bridge.py --ffb-test    (gentle direction test)
Rebind:     python gta_wheel_bridge.py --set-toggle  (driving-mode button only)
            python gta_wheel_bridge.py --set-button l3  (one pad button, e.g. L3 = nitrous)

DRIVING MODE (a wheel button you pick in --setup): starts OFF, so walking
around on foot moves nothing. Get in a car and press it: the rig's motion and
the road feel fade in, and the wheel taps twice. Press it again when you get
out: everything fades back to neutral, and the wheel gives one longer tap.
The wheel, pedals and wheel buttons only drive the game while driving mode is
ON; while it's OFF the virtual pad stays neutral so your normal controller
(also connected to chiaki-ng) has sole control.

Safety: FFB is capped (default 30% of what SDL can ask the base for, and Moza
Pit House's own limits still apply), fades in over 1 s, falls back to a light
spring if telemetry stops, and stops every effect on exit (Ctrl+C).
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import pathlib
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass, field

CONFIG_PATH = pathlib.Path(__file__).with_name("gta_wheel_bridge.json")

DEFAULT_CONFIG = {
    "pad": "x360",            # "x360" for chiaki-ng, "ds4" for Sony's PS Remote Play app
    "controls": {},           # filled by --setup
    "buttons": {},            # pad button name -> {"device": name, "button": idx}
    "steering": {
        "deadzone_comp": 0.12,  # pushes small wheel moves past GTA's stick deadzone
        "gamma": 1.0,           # >1 = finer control near centre, <1 = quicker off centre
        "inner_deadzone": 0.01,
        "sensitivity": 1.0,     # >1 = full stick before full wheel lock (1.3 = at 77% of lock)
        # Speed-sensitive steering: GTA cuts the steering angle at speed, so the
        # sensitivity rises from "sensitivity" at slow_speed to
        # "sensitivity_fast" at fast_speed (the Capture PC's speed estimate,
        # ~0..1). null = off. Falls back to "sensitivity" without telemetry.
        "sensitivity_fast": None,
        "slow_speed": 0.15,
        "fast_speed": 0.8,
        "speed_smooth_s": 0.6,  # how gently the sensitivity follows speed changes
    },
    "pedal_deadzone": 0.03,
    "handbrake_on": 0.30, "handbrake_off": 0.20,   # hysteresis for axis handbrakes
    "pad_buttons_for": {"handbrake": "cross"},      # GTA 6 default layout: Cross (GTA V was R1)
    "ffb": {
        "enabled": True,
        "max_strength": 0.30,   # hard cap, 0..1 of SDL full scale
        "spring_base": 0.25,    # centring at standstill
        "spring_speed": 0.55,   # extra centring at full speed
        "spring_corner": 0.25,  # extra weight under lateral load
        "spring_deadband": 0.0,  # free play around centre (0..1 of SDL deadband); 0 = none
        "spring_smooth_s": 0.0,  # ease spring changes from noisy telemetry; 0 = instant
        "damper": 0.15,
        "rumble_speed": 0.06,   # road texture at speed
        "rumble_bump": 0.0,     # per unit of heave (legacy; heave is noisy, use rumble_rough)
        "rumble_rough": 0.3,    # per unit of road roughness ("rough", 0..1)
        "kick": 0.6,            # crash kick strength
        "kick_source": "impact",  # "impact" = Capture PC's hit detector; "heave_surge" = legacy
        "impact_threshold": 0.3,  # impact (0..1) above this = kick
        "kick_threshold": 0.7,  # legacy source: |heave| or |surge| above this = impact
        "kick_ms": 120,
        "kick_min_sway": 0.15,  # below this |sway| the side is unknown: shake instead of push
        "invert": False,       # flip if --ffb-test pushes the wrong way
        "telemetry_timeout_s": 0.5,
        "fade_in_s": 1.0,
    },
    "telemetry": {
        "port": 20801,
        "allowed_sender": "",   # Capture PC's IP or PC name: ignore anyone else ("" = accept all)
    },
    "driving_mode": {
        "toggle": None,         # {"device": name, "button": idx}, set by --setup / --set-toggle
        "motion_host": "",      # Capture PC IP or PC name; gta_motion listens with --control-port
        "port": 20802,
        "start_on": False,
        "resend_s": 0.5,        # repeat the state so a lost packet or a restart re-syncs
        "confirm_ticks": True,  # wheel taps: two short = ON, one long = OFF
    },
}

PAD_BUTTONS = ["cross", "circle", "square", "triangle", "l1", "r1", "l3", "r3",
               "options", "share", "ps", "dpad_up", "dpad_down", "dpad_left", "dpad_right"]


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


# ================================================================ pure logic
def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def norm_axis(raw: int, lo: float, hi: float) -> float:
    """raw SDL axis -> 0..1 between calibrated lo and hi (either order)."""
    if hi == lo:
        return 0.0
    return clamp((raw - lo) / (hi - lo), 0.0, 1.0)


class SpeedSensitivity:
    """Steering sensitivity that rises with the car's speed.

    Speed comes from the Capture PC's telemetry. It is smoothed (so a noisy
    estimate can't make the steering jump), interpolated with a smoothstep
    between slow_speed and fast_speed, and decays back to the base
    sensitivity when telemetry stops arriving."""

    def __init__(self, scfg: dict, timeout_s: float = 0.5) -> None:
        self.base = float(scfg.get("sensitivity", 1.0))
        fast = scfg.get("sensitivity_fast")
        self.fast = self.base if fast is None else float(fast)
        self.lo = float(scfg.get("slow_speed", 0.15))
        self.hi = max(self.lo + 1e-3, float(scfg.get("fast_speed", 0.8)))
        self.tau = max(1e-3, float(scfg.get("speed_smooth_s", 0.6)))
        self.timeout_s = timeout_s
        self.speed = 0.0
        self._last = None

    @property
    def enabled(self) -> bool:
        return self.fast != self.base

    def update(self, tel_speed: float, received_at: float, now: float) -> float:
        dt = 0.0 if self._last is None else max(0.0, now - self._last)
        self._last = now
        fresh = received_at and (now - received_at) <= self.timeout_s
        target = clamp(tel_speed, 0.0, 3.0) if fresh else 0.0
        self.speed += (1.0 - math.exp(-dt / self.tau)) * (target - self.speed)
        return self.value()

    def value(self) -> float:
        x = clamp((self.speed - self.lo) / (self.hi - self.lo), 0.0, 1.0)
        x = x * x * (3 - 2 * x)  # smoothstep: no kink at either end
        return self.base + (self.fast - self.base) * x


def steering_to_stick(raw: int, cal: dict, scfg: dict, sensitivity: float | None = None) -> float:
    """Wheel axis -> left-stick X in -1..1, with centre, curve and
    anti-deadzone so tiny wheel inputs still register in GTA.
    `sensitivity` overrides scfg["sensitivity"] (speed-sensitive steering)."""
    left, centre, right = cal["left"], cal["centre"], cal["right"]
    d = raw - centre
    if d == 0 or right == centre or left == centre:
        s = 0.0
    elif (d > 0) == (right > centre):   # on the "right" side (works for inverted axes too)
        s = d / (right - centre)
    else:
        s = -d / (left - centre)
    s = clamp(s, -1.0, 1.0)
    mag = abs(s)
    if mag < scfg["inner_deadzone"]:   # judged on the real wheel position
        return 0.0
    mag = (mag - scfg["inner_deadzone"]) / (1 - scfg["inner_deadzone"])
    sens = scfg.get("sensitivity", 1.0) if sensitivity is None else sensitivity
    mag = min(1.0, mag * sens)
    mag = mag ** scfg["gamma"]
    dz = scfg["deadzone_comp"]
    return math.copysign(dz + (1 - dz) * mag, s)


def pedal(raw: int, cal: dict, deadzone: float) -> float:
    v = norm_axis(raw, cal["rest"], cal["full"])
    return 0.0 if v < deadzone else (v - deadzone) / (1 - deadzone)


@dataclass
class Hysteresis:
    on: float
    off: float
    state: bool = False

    def __call__(self, v: float) -> bool:
        if self.state and v < self.off:
            self.state = False
        elif not self.state and v > self.on:
            self.state = True
        return self.state


@dataclass
class Telemetry:
    speed: float = 0.0
    sway: float = 0.0
    surge: float = 0.0
    heave: float = 0.0
    yaw: float = 0.0
    rough: float = 0.0   # 0..1 road roughness (Capture PC, car-body tracking)
    impact: float = 0.0  # 0..1 hit / bump / landing, decays in ~0.15 s
    on: bool = False
    received_at: float = 0.0


# ================================================================ peers
_HOSTNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")


def _ipv4(text: str) -> str | None:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    return str(ip) if isinstance(ip, ipaddress.IPv4Address) else None


def resolve_lan_ipv4(name: str) -> str | None:
    """The LAN IPv4 address of a PC name ("STREAM-PC" or "STREAM-PC.local").
    Same rules as gta_motion.py: only private addresses count (no 169.254
    link-local, no VPN/CGNAT 100.64/10 (some VPNs), no public IPs), so a
    name can't send rig data off the home network. Loopback only if that is
    all the name gives (this PC)."""
    try:
        infos = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_DGRAM)
    except (OSError, UnicodeError):
        infos = []
    if not infos and "." not in name:
        # a bare PC name isn't always answered; mDNS "NAME.local" usually
        # is, even on a Public network
        return resolve_lan_ipv4(name + ".local")
    lan, loop = [], []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback:
            loop.append(str(ip))
        elif ip.is_private and not ip.is_link_local and ip not in ipaddress.ip_network("100.64.0.0/10"):
            lan.append(str(ip))
    if lan:
        lan.sort(key=lambda a: (not a.startswith("192.168."), a))  # home routers first
        return lan[0]
    return loop[0] if loop else None


class PeerAddress:
    """The Capture PC, given as an IPv4 address or a PC name.

    A fixed IPv4 never changes. A name is looked up in the background and
    again every `refresh_s` (every 3 s until first found), so a router
    handing out new addresses doesn't break the rig (routers often do that
    after a restart). A failed lookup keeps the last good address; until the first
    lookup succeeds `ip` is None: nothing is sent to that PC and no telemetry
    is accepted from it. Mirrors PeerAddress in gta_motion.py."""

    def __init__(self, host: str, refresh_s: float = 10.0, resolver=resolve_lan_ipv4,
                 background: bool = True) -> None:
        self.host = host.strip()
        self.fixed = _ipv4(self.host)
        self.valid = self.fixed is not None or bool(_HOSTNAME.match(self.host))
        self.refresh_s = refresh_s
        self.resolver = resolver
        self._ip = self.fixed
        self._stop = threading.Event()
        if not self.valid:
            print(f"{self.host!r} isn't an IPv4 address or a PC name; ignoring it.")
        elif self.fixed is None and background:
            threading.Thread(target=self._loop, name=f"lookup {self.host}", daemon=True).start()

    @property
    def ip(self) -> str | None:
        return self._ip

    def refresh(self) -> str | None:
        """Look the name up once (blocking); returns the address in use."""
        if self.fixed is not None or not self.valid:
            return self._ip
        new = self.resolver(self.host)
        if new and new != self._ip:
            old, self._ip = self._ip, new
            msg = f"Found {self.host} at {new}." if old is None else f"{self.host} moved: {old} -> {new}."
            print("\n" + msg)  # own line: the status line uses \r
            sys.stdout.flush()
        elif not new and self._ip is None:
            print(f"\nCan't find {self.host} on the network yet (is it on? same network?). Retrying.")
            sys.stdout.flush()
        return self._ip

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(self.refresh_s if self._ip else 3.0)

    def close(self) -> None:
        self._stop.set()

    def __str__(self) -> str:
        if self.fixed is not None or self._ip is None:
            return self.host
        return f"{self.host} ({self._ip})"


def make_peer(host: str, **kw) -> "PeerAddress | None":
    host = (host or "").strip()
    return PeerAddress(host, **kw) if host else None


class TelemetryReceiver:
    """Non-blocking UDP JSON receiver for gta_motion.py packets.
    Values are clamped; malformed / oversized / foreign packets are dropped."""

    FIELDS = ("speed", "sway", "surge", "heave", "yaw", "rough", "impact")

    def __init__(self, port: int, allowed_sender="", bind: str = "0.0.0.0", sock=None):
        # an IPv4, a PC name, a PeerAddress, or "" / None = accept any sender
        self.allowed = allowed_sender if isinstance(allowed_sender, PeerAddress) else make_peer(allowed_sender)
        self.latest = Telemetry()
        if sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind((bind, port))
        sock.setblocking(False)
        self.sock = sock

    def handle(self, data: bytes, addr: tuple, now: float) -> bool:
        if self.allowed is not None and (self.allowed.ip is None or addr[0] != self.allowed.ip):
            return False  # not the Capture PC's current address (or not found yet)
        if len(data) > 2048:
            return False
        try:
            pkt = json.loads(data.decode("utf-8"))
            raw = {k: float(pkt.get(k, 0.0)) for k in self.FIELDS}
            if not all(math.isfinite(v) for v in raw.values()):
                return False
            vals = {k: clamp(v, -3.0, 3.0) for k, v in raw.items()}
            vals["rough"] = clamp(vals["rough"], 0.0, 1.0)
            vals["impact"] = clamp(vals["impact"], 0.0, 1.0)
        except (ValueError, TypeError, AttributeError, UnicodeDecodeError):
            return False
        self.latest = Telemetry(**vals, on=bool(pkt.get("on", False)), received_at=now)
        return True

    def poll(self, now: float) -> Telemetry:
        while True:
            try:
                data, addr = self.sock.recvfrom(4096)
            except (BlockingIOError, ConnectionResetError, OSError):
                break
            self.handle(data, addr, now)
        return self.latest


@dataclass
class FfbOut:
    spring: float = 0.0   # 0..1 coefficient
    damper: float = 0.0   # 0..1
    rumble: float = 0.0   # 0..1 sine magnitude
    constant: float = 0.0  # -1..1 (kick)


@dataclass
class FfbModel:
    cfg: dict
    started: float = 0.0
    kick_until: float = 0.0
    kick_dir: float = 0.0
    _last_kick: float = 0.0
    _spring: float | None = None  # smoothed spring (before cap/fade)
    _spring_t: float = 0.0
    pulses: list = field(default_factory=list)  # (start, end, level) confirmation taps

    def confirm(self, now: float, on: bool) -> None:
        """Haptic confirmation of a driving-mode change: two short taps = ON,
        one longer tap = OFF. Gentle (half the cap) and direction-neutral."""
        if on:
            self.pulses = [(now, now + 0.06, 0.5), (now + 0.14, now + 0.20, 0.5)]
        else:
            self.pulses = [(now, now + 0.18, 0.5)]

    def compute(self, tel: Telemetry, now: float, driving: bool = True) -> FfbOut:
        c = self.cfg
        cap = clamp(c["max_strength"], 0.0, 1.0)
        fade = clamp((now - self.started) / max(c["fade_in_s"], 1e-3), 0.0, 1.0)
        # outside driving mode only the plain centring spring + damper remain
        fresh = driving and tel.on and (now - tel.received_at) <= c["telemetry_timeout_s"]
        speed = clamp(tel.speed, 0.0, 1.0) if fresh else 0.0

        spring = c["spring_base"] + c["spring_speed"] * speed
        out = FfbOut(damper=c["damper"])
        if fresh:
            spring += c["spring_corner"] * clamp(abs(tel.sway), 0.0, 1.0)
            out.rumble = (c["rumble_speed"] * speed
                          + c["rumble_bump"] * clamp(abs(tel.heave), 0.0, 1.0)
                          + c.get("rumble_rough", 0.0) * tel.rough)
            if c.get("kick_source", "impact") == "impact":
                # the Capture PC's hit detector: ~1 per minute, 0..1
                impact, threshold = tel.impact, c.get("impact_threshold", 0.3)
            else:  # legacy: raw heave / surge spikes (fired far too often)
                impact, threshold = max(abs(tel.heave), abs(tel.surge)), c["kick_threshold"]
            if impact > threshold and now - self._last_kick > 0.4:
                self._last_kick = now
                self.kick_until = now + c["kick_ms"] / 1000
                # kick away from the direction of travel through the corner; going
                # straight there is no side to pick, so it becomes a shake (0)
                if abs(tel.sway) >= c.get("kick_min_sway", 0.15):
                    self.kick_dir = -1.0 if tel.sway > 0 else 1.0
                else:
                    self.kick_dir = 0.0
        if now < self.kick_until:
            if self.kick_dir:
                out.constant = self.kick_dir * c["kick"]
            else:
                out.rumble = max(out.rumble, c["kick"])

        tau = c.get("spring_smooth_s", 0.0)
        if tau > 0 and self._spring is not None:
            a = 1.0 - math.exp(-max(0.0, now - self._spring_t) / tau)
            spring = self._spring + (spring - self._spring) * a
        self._spring, self._spring_t = spring, now

        scale = cap * fade
        out.spring = clamp(spring, 0.0, 1.0) * scale
        out.damper = clamp(out.damper, 0.0, 1.0) * scale
        out.rumble = clamp(out.rumble, 0.0, 1.0) * scale
        out.constant = clamp(out.constant, -1.0, 1.0) * scale * (-1 if c["invert"] else 1)
        self.pulses = [p for p in self.pulses if p[1] > now]
        for start, end, level in self.pulses:
            if start <= now:
                # a tap is a short rumble burst: no net push, so no direction to get wrong
                out.rumble = max(out.rumble, level * cap)
        return out


@dataclass
class DrivingMode:
    """Wheel-button toggle with edge detection and debounce."""
    on: bool = False
    debounce_s: float = 0.3
    _prev: bool = False
    _last_flip: float = -1e9

    def update(self, pressed: bool, now: float) -> bool:
        """Feed the raw button state; returns True on the frame the mode flips."""
        flipped = False
        if pressed and not self._prev and now - self._last_flip >= self.debounce_s:
            self.on = not self.on
            self._last_flip = now
            flipped = True
        self._prev = pressed
        return flipped


class ModeAnnouncer:
    """Tells gta_motion on the Capture PC whether driving mode is on.
    Sends immediately on change and repeats every resend_s, so a dropped packet
    or a restart on either side re-syncs within half a second."""

    def __init__(self, host, port: int, resend_s: float = 0.5, sock=None) -> None:
        # host: an IPv4, a PC name (looked up and re-checked), a PeerAddress, or "" = off
        self.peer = host if isinstance(host, PeerAddress) else make_peer(host)
        self.port = port
        self.resend_s = resend_s
        self.sock = sock or (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if self.peer else None)
        self.seq = 0
        self._last = -1e9

    def packet(self, on: bool) -> bytes:
        return json.dumps({"cmd": "driving_mode", "on": bool(on), "seq": self.seq}).encode()

    @property
    def addr(self) -> tuple | None:
        ip = self.peer.ip if self.peer else None
        return (ip, self.port) if ip else None

    def tick(self, on: bool, now: float, changed: bool = False) -> bool:
        addr = self.addr
        if not addr or (not changed and now - self._last < self.resend_s):
            return False  # no target yet (name not found): the next tick retries
        self.seq += 1
        self._last = now
        try:
            self.sock.sendto(self.packet(on), addr)
        except OSError:
            return False  # network blip: the next tick retries
        return True


# ================================================================ hardware
class Sdl:
    """Thin wrapper over pysdl2 joystick + haptic."""

    def __init__(self) -> None:
        import sdl2
        self.sdl2 = sdl2
        sdl2.SDL_SetHint(sdl2.SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS, b"1")
        if sdl2.SDL_Init(sdl2.SDL_INIT_JOYSTICK | sdl2.SDL_INIT_HAPTIC) != 0:
            sys.exit(f"SDL init failed: {sdl2.SDL_GetError().decode()}")
        self.joys = {}
        for i in range(sdl2.SDL_NumJoysticks()):
            j = sdl2.SDL_JoystickOpen(i)
            if not j:
                continue
            name = (sdl2.SDL_JoystickName(j) or b"?").decode(errors="replace")
            if "virtual" in name.lower() or "xbox 360" in name.lower():
                continue  # never read back our own virtual pad
            key = name if name not in self.joys else f"{name} #{i}"
            self.joys[key] = j

    def update(self) -> None:
        self.sdl2.SDL_JoystickUpdate()

    def axes(self, name: str) -> list[int]:
        j = self.joys[name]
        return [self.sdl2.SDL_JoystickGetAxis(j, a) for a in range(self.sdl2.SDL_JoystickNumAxes(j))]

    def buttons(self, name: str) -> list[int]:
        j = self.joys[name]
        return [self.sdl2.SDL_JoystickGetButton(j, b) for b in range(self.sdl2.SDL_JoystickNumButtons(j))]

    def axis(self, name: str, idx: int) -> int:
        return self.sdl2.SDL_JoystickGetAxis(self.joys[name], idx)

    def button(self, name: str, idx: int) -> bool:
        return bool(self.sdl2.SDL_JoystickGetButton(self.joys[name], idx))


class Haptics:
    """Spring + damper + sine rumble + constant kick on the wheel base."""

    def __init__(self, sdl: Sdl, device: str, spring_deadband: float = 0.0) -> None:
        s = sdl.sdl2
        self.s = s
        self.spring_deadband = clamp(spring_deadband, 0.0, 1.0)
        j = sdl.joys[device]
        if not s.SDL_JoystickIsHaptic(j):
            raise RuntimeError(f"{device} does not expose force feedback to SDL")
        self.h = s.SDL_HapticOpenFromJoystick(j)
        if not self.h:
            raise RuntimeError(f"Could not open FFB: {s.SDL_GetError().decode()}")
        caps = s.SDL_HapticQuery(self.h)
        if caps & s.SDL_HAPTIC_GAIN:
            s.SDL_HapticSetGain(self.h, 100)
        if caps & s.SDL_HAPTIC_AUTOCENTER:
            s.SDL_HapticSetAutocenter(self.h, 0)
        self.ids = {}
        self.effects = {}
        if caps & s.SDL_HAPTIC_SPRING:
            e = self._condition(s.SDL_HAPTIC_SPRING)
            # free play around centre so small corrections don't meet resistance
            e.condition.deadband[0] = int(self.spring_deadband * 0xFFFF)
            self._new("spring", e)
        if caps & s.SDL_HAPTIC_DAMPER:
            self._new("damper", self._condition(s.SDL_HAPTIC_DAMPER))
        if caps & s.SDL_HAPTIC_SINE:
            e = s.SDL_HapticEffect()
            e.type = s.SDL_HAPTIC_SINE
            e.periodic.type = s.SDL_HAPTIC_SINE
            e.periodic.direction.type = s.SDL_HAPTIC_CARTESIAN
            e.periodic.direction.dir[0] = 1
            e.periodic.length = s.SDL_HAPTIC_INFINITY
            e.periodic.period = 35
            e.periodic.magnitude = 0
            self._new("rumble", e)
        if caps & s.SDL_HAPTIC_CONSTANT:
            e = s.SDL_HapticEffect()
            e.type = s.SDL_HAPTIC_CONSTANT
            e.constant.type = s.SDL_HAPTIC_CONSTANT
            e.constant.direction.type = s.SDL_HAPTIC_CARTESIAN
            e.constant.direction.dir[0] = 1
            e.constant.length = s.SDL_HAPTIC_INFINITY
            e.constant.level = 0
            self._new("constant", e)
        if not self.ids:
            raise RuntimeError("Wheel base reports no usable FFB effects")

    def _condition(self, kind):
        s = self.s
        e = s.SDL_HapticEffect()
        e.type = kind
        e.condition.type = kind
        e.condition.direction.type = s.SDL_HAPTIC_CARTESIAN
        e.condition.direction.dir[0] = 1
        e.condition.length = s.SDL_HAPTIC_INFINITY
        e.condition.right_sat[0] = e.condition.left_sat[0] = 0xFFFF
        e.condition.right_coeff[0] = e.condition.left_coeff[0] = 0
        return e

    def _new(self, name, e) -> None:
        eid = self.s.SDL_HapticNewEffect(self.h, e)
        if eid >= 0:
            self.ids[name], self.effects[name] = eid, e
            self.s.SDL_HapticRunEffect(self.h, eid, 1)

    def apply(self, o: FfbOut) -> None:
        """Send only the effects whose value changed: each update can block for
        2-3 ms on a Moza base (DirectInput), so unchanged ones are skipped."""
        s = self.s
        sent = getattr(self, "_sent", {})
        self._sent = sent

        def push(name, value, write):
            if name in self.ids and sent.get(name) != value:
                write(self.effects[name], value)
                s.SDL_HapticUpdateEffect(self.h, self.ids[name], self.effects[name])
                sent[name] = value

        def cond(e, c):
            e.condition.right_coeff[0] = e.condition.left_coeff[0] = c

        def mag(e, m):
            e.periodic.magnitude = m

        def lvl(e, l):
            e.constant.level = l

        push("spring", int(clamp(o.spring, 0, 1) * 32767), cond)
        push("damper", int(clamp(o.damper, 0, 1) * 32767), cond)
        push("rumble", int(clamp(o.rumble, 0, 1) * 32767), mag)
        push("constant", int(clamp(o.constant, -1, 1) * 32767), lvl)

    def close(self) -> None:
        try:
            self.s.SDL_HapticStopAll(self.h)
            self.s.SDL_HapticClose(self.h)
        except Exception:
            pass


class FfbWorker:
    """Runs Haptics.apply on its own thread at 60 Hz.

    The input loop only hands over the latest FfbOut (no waiting), so the
    wheel and pedals keep being read and forwarded while the base is busy
    taking an effect update (ctypes releases the GIL during the SDL call)."""

    def __init__(self, hap: Haptics, rate_hz: float = 60.0) -> None:
        import threading
        self.hap, self.period = hap, 1.0 / rate_hz
        self._latest = FfbOut()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="ffb", daemon=True)
        self._thread.start()

    def submit(self, out: FfbOut) -> None:
        self._latest = out  # atomic reference swap; the worker reads the newest

    def _loop(self) -> None:
        while not self._stop.is_set():
            t = time.perf_counter()
            try:
                self.hap.apply(self._latest)
            except Exception as e:  # never let FFB take the bridge down
                print(f"\nFFB update failed: {e}")
            self._stop.wait(max(0.0, self.period - (time.perf_counter() - t)))

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        try:
            self.hap.apply(FfbOut())
        except Exception:
            pass
        self.hap.close()


class VirtualPad:
    """One virtual controller for Remote Play. Button names are PlayStation-style."""

    def __init__(self, kind: str) -> None:
        import vgamepad as vg
        self.vg, self.kind = vg, kind
        if kind == "ds4":
            self.pad = vg.VDS4Gamepad()
            B = vg.DS4_BUTTONS
            self.map = {"cross": B.DS4_BUTTON_CROSS, "circle": B.DS4_BUTTON_CIRCLE,
                        "square": B.DS4_BUTTON_SQUARE, "triangle": B.DS4_BUTTON_TRIANGLE,
                        "l1": B.DS4_BUTTON_SHOULDER_LEFT, "r1": B.DS4_BUTTON_SHOULDER_RIGHT,
                        "l3": B.DS4_BUTTON_THUMB_LEFT, "r3": B.DS4_BUTTON_THUMB_RIGHT,
                        "options": B.DS4_BUTTON_OPTIONS, "share": B.DS4_BUTTON_SHARE}
        else:
            self.pad = vg.VX360Gamepad()
            X = vg.XUSB_BUTTON
            self.map = {"cross": X.XUSB_GAMEPAD_A, "circle": X.XUSB_GAMEPAD_B,
                        "square": X.XUSB_GAMEPAD_X, "triangle": X.XUSB_GAMEPAD_Y,
                        "l1": X.XUSB_GAMEPAD_LEFT_SHOULDER, "r1": X.XUSB_GAMEPAD_RIGHT_SHOULDER,
                        "l3": X.XUSB_GAMEPAD_LEFT_THUMB, "r3": X.XUSB_GAMEPAD_RIGHT_THUMB,
                        "options": X.XUSB_GAMEPAD_START, "share": X.XUSB_GAMEPAD_BACK,
                        "ps": X.XUSB_GAMEPAD_GUIDE,
                        "dpad_up": X.XUSB_GAMEPAD_DPAD_UP, "dpad_down": X.XUSB_GAMEPAD_DPAD_DOWN,
                        "dpad_left": X.XUSB_GAMEPAD_DPAD_LEFT, "dpad_right": X.XUSB_GAMEPAD_DPAD_RIGHT}

    def set(self, steer: float, throttle: float, brake: float, pressed: set[str]) -> None:
        state = (round(steer, 4), round(throttle, 4), round(brake, 4), frozenset(pressed))
        if state == getattr(self, "_last", None):
            return  # nothing changed: skip the driver round trip
        self._last = state
        p = self.pad
        p.left_joystick_float(x_value_float=clamp(steer, -1, 1), y_value_float=0.0)
        p.right_trigger_float(value_float=clamp(throttle, 0, 1))
        p.left_trigger_float(value_float=clamp(brake, 0, 1))
        for name, btn in self.map.items():
            (p.press_button if name in pressed else p.release_button)(button=btn)
        if self.kind == "ds4":
            D = self.vg.DS4_DPAD_DIRECTIONS
            d = D.DS4_BUTTON_DPAD_NONE
            for name, val in (("dpad_up", D.DS4_BUTTON_DPAD_NORTH), ("dpad_down", D.DS4_BUTTON_DPAD_SOUTH),
                              ("dpad_left", D.DS4_BUTTON_DPAD_WEST), ("dpad_right", D.DS4_BUTTON_DPAD_EAST)):
                if name in pressed:
                    d = val
            p.directional_pad(direction=d)
            if "ps" in pressed:
                p.press_special_button(special_button=self.vg.DS4_SPECIAL_BUTTONS.DS4_SPECIAL_BUTTON_PS)
            else:
                p.release_special_button(special_button=self.vg.DS4_SPECIAL_BUTTONS.DS4_SPECIAL_BUTTON_PS)
        p.update()

    def neutral(self) -> None:
        self.set(0.0, 0.0, 0.0, set())


# ================================================================ setup wizard
def _snapshot(sdl: Sdl) -> dict:
    sdl.update()
    return {n: sdl.axes(n) for n in sdl.joys}


def _wait_axis_move(sdl: Sdl, prompt: str, base: dict, min_delta=12000, timeout=20.0):
    """Ask the user to move one control; return (device, axis, raw_value)."""
    input(f"\n{prompt}\n  Hold it there, then press Enter...")
    now = _snapshot(sdl)
    best = None
    for dev, vals in now.items():
        for i, v in enumerate(vals):
            d = abs(v - base[dev][i])
            if d >= min_delta and (best is None or d > best[3]):
                best = (dev, i, v, d)
    if best is None:
        print("  Didn't see any axis move enough. Try again.")
        return _wait_axis_move(sdl, prompt, base, min_delta, timeout)
    print(f"  -> {best[0]} axis {best[1]}")
    return best[0], best[1], best[2]


def _wait_button(sdl: Sdl, prompt: str, timeout=10.0):
    print(f"\n{prompt}  (press it now, or wait {int(timeout)} s to skip)")
    sdl.update()
    before = {n: sdl.buttons(n) for n in sdl.joys}
    end = time.time() + timeout
    while time.time() < end:
        sdl.update()
        for n in sdl.joys:
            for i, v in enumerate(sdl.buttons(n)):
                if v and not before[n][i]:
                    print(f"  -> {n} button {i}")
                    time.sleep(0.4)
                    return {"device": n, "button": i}
        time.sleep(0.01)
    print("  skipped")
    return None


def setup_wizard() -> None:
    sdl = Sdl()
    if not sdl.joys:
        sys.exit("No controllers found. Is Moza Pit House showing the devices?")
    print("Found devices:")
    for n in sdl.joys:
        print(f"  - {n}  ({len(sdl.axes(n))} axes, {len(sdl.buttons(n))} buttons)")
    print("\nFirst set the steering angle in Moza Pit House (270 degrees is a good start).")
    print("Keep hands and feet off everything.")
    input("Press Enter when ready...")
    rest = _snapshot(sdl)
    cfg = load_config()
    ctl = {}

    dev, ax, left = _wait_axis_move(sdl, "Turn the wheel FULLY LEFT.", rest)
    _, _, right = _wait_axis_move(sdl, "Turn the wheel FULLY RIGHT.", rest)
    input("\nCentre the wheel and let go, then press Enter...")
    centre = _snapshot(sdl)[dev][ax]
    ctl["steering"] = {"device": dev, "axis": ax, "left": left, "centre": centre, "right": right}

    for name, prompt in (("throttle", "Press the THROTTLE pedal fully."),
                         ("brake", "Press the BRAKE pedal fully."),
                         ("handbrake", "Pull the HANDBRAKE fully.")):
        dev, ax, full = _wait_axis_move(sdl, prompt, rest)
        ctl[name] = {"device": dev, "axis": ax, "rest": rest[dev][ax], "full": full}

    print("\nNow optional wheel buttons for the GTA controls you'll want while driving.")
    buttons = {}
    for b in ("cross", "circle", "square", "triangle", "l1", "r1", "l3", "r3",
              "options", "dpad_up", "dpad_down", "dpad_left", "dpad_right"):
        got = _wait_button(sdl, f"Wheel button for {b.upper()}?")
        if got:
            buttons[b] = got

    cfg["controls"], cfg["buttons"] = ctl, buttons
    cfg["ffb"]["device"] = ctl["steering"]["device"]
    cfg["driving_mode"]["toggle"] = ask_toggle(sdl, buttons)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"\nSaved {CONFIG_PATH}. Run: python {pathlib.Path(__file__).name}")


def ask_toggle(sdl: Sdl, used: dict):
    """Pick the DRIVING MODE wheel button; refuses one already mapped to the pad."""
    taken = {(m["device"], m["button"]) for m in used.values()}
    print("\nDRIVING MODE button: press it when you get in a car to turn motion and road")
    print("feel on, and again when you get out. Pick a button you won't use for anything else.")
    while True:
        got = _wait_button(sdl, "Press the wheel button for DRIVING MODE.", timeout=30)
        if got is None:
            print("  No driving-mode button set. Motion will stay off until you add one "
                  "(python gta_wheel_bridge.py --set-toggle).")
            return None
        if (got["device"], got["button"]) in taken:
            print("  That button is already mapped to a controller button. Pick another one.")
            continue
        return got


def set_button(pad_button: str) -> None:
    """Rebind one pad button (e.g. l3 = GTA 6 nitrous) to a wheel button."""
    if pad_button not in PAD_BUTTONS:
        sys.exit(f"Unknown pad button {pad_button!r}. Choose from: {', '.join(PAD_BUTTONS)}")
    cfg = load_config()
    sdl = Sdl()
    toggle = cfg["driving_mode"].get("toggle")
    while True:
        got = _wait_button(sdl, f"Press the wheel button for {pad_button.upper()}.", timeout=30)
        if got is None:
            sys.exit("Nothing pressed; mapping unchanged.")
        if toggle and (got["device"], got["button"]) == (toggle["device"], toggle["button"]):
            print("  That's the DRIVING MODE button. Pick another one.")
            continue
        break
    for other, m in list(cfg["buttons"].items()):
        if other != pad_button and (m["device"], m["button"]) == (got["device"], got["button"]):
            print(f"  (it was {other.upper()}; that one is now unmapped)")
            del cfg["buttons"][other]
    cfg["buttons"][pad_button] = got
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"Saved: {pad_button.upper()} = {got['device'].strip()} button {got['button']}. "
          "Restart the bridge to use it.")


def set_toggle_only() -> None:
    cfg = load_config()
    sdl = Sdl()
    cfg["driving_mode"]["toggle"] = ask_toggle(sdl, cfg["buttons"])
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"Saved {CONFIG_PATH}.")


# ================================================================ run
def ffb_test(cfg: dict) -> None:
    sdl = Sdl()
    dev = cfg["ffb"].get("device") or cfg["controls"].get("steering", {}).get("device")
    if not dev:
        sys.exit("Run --setup first.")
    hap = Haptics(sdl, dev)
    level = 0.15 * (-1 if cfg["ffb"]["invert"] else 1)
    print("Hold the wheel lightly. In 2 s it will push gently for 1 s.")
    time.sleep(2)
    hap.apply(FfbOut(constant=level))
    time.sleep(1)
    hap.apply(FfbOut())
    hap.close()
    print("It should have pushed to the RIGHT. If it went left, set \"invert\": true "
          "under \"ffb\" in gta_wheel_bridge.json.")


def watch_stdin_for_stop():
    """Used by the launcher app: a line "stop" on stdin, or stdin closing (the
    app quit or crashed), stops the bridge through its normal clean shutdown."""
    import threading
    ev = threading.Event()

    def loop() -> None:
        try:
            for line in sys.stdin:
                if line.strip().lower() in ("stop", "q", "quit"):
                    break
        except (OSError, ValueError):
            pass
        ev.set()

    threading.Thread(target=loop, name="stdin-stop", daemon=True).start()
    return ev


def run(cfg: dict, stop=None, log_path: str | None = None) -> None:
    ctl = cfg["controls"]
    for need in ("steering", "throttle", "brake"):
        if need not in ctl:
            sys.exit("Run --setup first.")
    sdl = Sdl()
    missing = {c["device"] for c in ctl.values()} - set(sdl.joys)
    if missing:
        sys.exit(f"Not connected: {', '.join(missing)}")
    pad = VirtualPad(cfg["pad"])
    hap = None
    if cfg["ffb"]["enabled"]:
        try:
            hap = FfbWorker(Haptics(sdl, ctl["steering"]["device"],
                                    cfg["ffb"].get("spring_deadband", 0.0)))
        except RuntimeError as e:
            print(f"FFB off: {e}")
    dm_cfg = cfg["driving_mode"]
    motion_peer = make_peer(dm_cfg["motion_host"])
    allowed = (cfg["telemetry"]["allowed_sender"] or "").strip()
    sender_peer = motion_peer if motion_peer and allowed == motion_peer.host else make_peer(allowed)
    rx = TelemetryReceiver(cfg["telemetry"]["port"], sender_peer)
    model = FfbModel(cfg["ffb"], started=time.perf_counter())
    hb = Hysteresis(cfg["handbrake_on"], cfg["handbrake_off"])
    hb_button = cfg["pad_buttons_for"].get("handbrake", "cross")

    toggle = dm_cfg.get("toggle")
    if toggle and toggle["device"] not in sdl.joys:
        print(f"Driving-mode button's device not connected ({toggle['device']}); toggle disabled.")
        toggle = None
    mode = DrivingMode(on=bool(dm_cfg["start_on"]))
    announcer = ModeAnnouncer(motion_peer or "", dm_cfg["port"], dm_cfg["resend_s"])
    if motion_peer and motion_peer.fixed is None:
        print(f"Capture PC: looking up {motion_peer.host} by name (re-checked every 10 s).")
    if not toggle:
        print("No driving-mode button: motion stays OFF. Set one with --set-toggle.")
    if not dm_cfg["motion_host"]:
        print("driving_mode.motion_host not set: the rig's motion can't be switched from the wheel.")

    speed_sens = SpeedSensitivity(cfg["steering"], cfg["ffb"]["telemetry_timeout_s"])
    if speed_sens.enabled:
        print(f"Speed-sensitive steering: sensitivity {speed_sens.base:g} slow -> "
              f"{speed_sens.fast:g} at speed {speed_sens.hi:g}.")
    print(f"Bridge running ({cfg['pad']} pad). Telemetry on UDP {cfg['telemetry']['port']}. "
          f"Driving mode {'ON' if mode.on else 'OFF'}. Ctrl+C to stop.")
    last_ffb = last_print = 0.0
    ffb_out = FfbOut()
    log = None
    if log_path:
        log = open(log_path, "w", encoding="utf-8")
        log.write("t,drive,wheel,steer,thr,brk,spd,sway,heave,surge,tel_age,sens,"
                  "ffb_spring,ffb_damper,ffb_rumble,ffb_const\n")
        print(f"Logging to {log_path}")
    t0 = time.perf_counter()
    try:
        while True:
            if stop is not None and stop.is_set():
                raise KeyboardInterrupt  # same clean shutdown as Ctrl+C
            now = time.perf_counter()
            sdl.update()
            tel = rx.poll(now)  # first, so steering uses the newest speed
            sens = speed_sens.update(tel.speed, tel.received_at, now)
            s = ctl["steering"]
            wheel_raw = sdl.axis(s["device"], s["axis"])
            steer = steering_to_stick(wheel_raw, s, cfg["steering"], sens)
            thr = pedal(sdl.axis(ctl["throttle"]["device"], ctl["throttle"]["axis"]), ctl["throttle"], cfg["pedal_deadzone"])
            brk = pedal(sdl.axis(ctl["brake"]["device"], ctl["brake"]["axis"]), ctl["brake"], cfg["pedal_deadzone"])
            pressed = {b for b, m in cfg["buttons"].items() if sdl.button(m["device"], m["button"])}
            hb_val = 0.0
            if "handbrake" in ctl:
                h = ctl["handbrake"]
                hb_val = norm_axis(sdl.axis(h["device"], h["axis"]), h["rest"], h["full"])
                if hb(hb_val):
                    pressed.add(hb_button)
            changed = bool(toggle) and mode.update(sdl.button(toggle["device"], toggle["button"]), now)
            if changed:
                print(f"\nDriving mode {'ON' if mode.on else 'OFF'}")
                if dm_cfg["confirm_ticks"]:
                    model.confirm(now, mode.on)
            announcer.tick(mode.on, now, changed)

            # The rig only drives the game in driving mode. Outside it the virtual
            # pad sits at neutral, and since chiaki-ng merges every controller
            # (largest stick value wins, buttons OR'd), your normal controller
            # alone is in charge while you're on foot.
            if mode.on:
                pad.set(steer, thr, brk, pressed)
            elif changed:
                pad.neutral()

            if hap and now - last_ffb >= 1 / 60:
                last_ffb = now
                ffb_out = model.compute(tel, now, driving=mode.on)
                hap.submit(ffb_out)  # never blocks input
                if log:
                    wheel = norm_axis(wheel_raw, s["centre"], s["right"]) if wheel_raw >= s["centre"] \
                        else -norm_axis(wheel_raw, s["centre"], s["left"])
                    age = now - tel.received_at if tel.received_at else -1
                    log.write(f"{now - t0:.3f},{int(mode.on)},{wheel:+.4f},{steer:+.4f},{thr:.3f},{brk:.3f},"
                              f"{tel.speed:.3f},{tel.sway:+.3f},{tel.heave:+.3f},{tel.surge:+.3f},{age:.3f},"
                              f"{sens:.2f},{ffb_out.spring:.3f},{ffb_out.damper:.3f},"
                              f"{ffb_out.rumble:.3f},{ffb_out.constant:+.3f}\n")
            if now - last_print >= 0.2:
                last_print = now
                age = now - tel.received_at if tel.received_at else float("inf")
                link = "ok" if age < cfg["ffb"]["telemetry_timeout_s"] else "none"
                sys.stdout.write(f"\r[DRIVE {'ON ' if mode.on else 'off'}] steer {steer:+.2f} thr {thr:.2f} "
                                 f"brk {brk:.2f} hb {hb_val:.2f} btn {','.join(sorted(pressed)) or '-':<14} "
                                 f"telemetry {link:<4} spd {tel.speed:.2f} sens {sens:.2f} "
                                 f"ffb sp {ffb_out.spring:.2f} kick {ffb_out.constant:+.2f} ")
                sys.stdout.flush()
            time.sleep(0.002)  # ~250-500 Hz input loop
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        announcer.tick(False, time.perf_counter(), changed=True)  # tell the rig to stand down
        if hap:
            hap.close()
        pad.neutral()
        if log:
            log.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true", help="detect wheel/pedals/handbrake/buttons")
    ap.add_argument("--ffb-test", action="store_true", help="gentle FFB direction check")
    ap.add_argument("--list", action="store_true", help="list game controllers SDL can see")
    ap.add_argument("--set-toggle", action="store_true", help="(re)pick only the driving-mode button")
    ap.add_argument("--set-button", metavar="PAD_BUTTON",
                    help="map one pad button to a wheel button, e.g. --set-button l3 (GTA 6 nitrous)")
    ap.add_argument("--log", metavar="CSV",
                    help="record wheel, telemetry and FFB at 60 Hz to a CSV file for tuning")
    ap.add_argument("--stop-on-stdin", action="store_true",
                    help="stop cleanly on a \"stop\" line or when stdin closes (used by the launcher app)")
    args = ap.parse_args()
    if args.set_button:
        set_button(args.set_button.lower())
        return
    if args.set_toggle:
        set_toggle_only()
        return
    if args.list:
        sdl = Sdl()
        for n in sdl.joys:
            print(f"{n}: {len(sdl.axes(n))} axes, {len(sdl.buttons(n))} buttons")
        return
    if args.setup:
        setup_wizard()
        return
    cfg = load_config()
    if args.ffb_test:
        ffb_test(cfg)
        return
    run(cfg, watch_stdin_for_stop() if args.stop_on_stdin else None, args.log)


if __name__ == "__main__":
    main()
