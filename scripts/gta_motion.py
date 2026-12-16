"""gta_motion: turn a GTA 6 capture feed into motion-rig telemetry.

GTA 6 on PS5 outputs no telemetry, so this script works out the car's motion
from the picture itself (optical flow on the Elgato capture feed) and streams
it to SimHub on the Rig PC over the LAN.

Runs on the CAPTURE PC (where the capture card is). The game itself goes
PS5 -> capture card passthrough -> monitor, so gameplay gets zero added lag;
only the rig's motion trails the picture by the capture + processing time.

Sources: a capture card (--source N), OBS Virtual Camera (--source N), a video
file, or the screen itself (--source screen) when the game runs in a Remote
Play window on the same PC.

What it estimates (third-person chase cam, car fixed in the middle):
  world pans sideways  -> yaw rate          -> sway (lateral g)
  world expands        -> forward speed     -> surge (accel / braking)
  sudden vertical jolt -> bump / crash      -> heave
  frame rotation       -> roll
  the car itself (CarBodyTracker), relative to the smoothly following camera:
  car bounces on screen     -> suspension      -> heave, + "rough" for wheel rumble
  car jolts in one frame    -> hit / landing   -> sway + heave kick, + "impact"

Usage:
  python scripts/gta_motion.py --list-devices
  python scripts/gta_motion.py --source 0 --dry-run --preview      # live card, print only
  python scripts/gta_motion.py --source clip.mp4 --dry-run --preview  # test on a recording
  python scripts/gta_motion.py --source 0 --udp <RIG-PC-IP>:20801     # send to the wheel bridge (FFB)

Keys (console window focused): m = motion on/off, q = quit.
Motion starts OFF; it fades in/out over half a second, never jumps.

With the wheel bridge (normal use), the DRIVING MODE button on the wheel
switches motion instead of `m`:
  python scripts/gta_motion.py --source 0 --udp <RIG-PC-IP>:20801 --control-port 20802 --control-from <RIG-PC-IP>
Add --simhub <RIG-PC-IP> to also drive the rig through SimHub's "GTA 6 Motion"
game (binary packets on UDP 20800; see simhub/GTA6Motion.simdef).
If the bridge goes quiet for 3 s, motion switches OFF on its own (fail-safe).
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

PROC_W = 320  # analysis width; motion doesn't need resolution, speed matters

# Gains / filters. Units out are pseudo-g. Override with --tuning file.json.
DEFAULT_TUNING = {
    "yaw_gain": 1.0,        # frame-widths/s of pan -> yaw rate units
    "speed_gain": 1.0,      # log-expansion/s -> speed units (0..~1); tuned on real GTA 6 footage
    "sway_gain": 1.2,       # yaw * speed -> lateral g
    "surge_gain": 0.6,      # d(speed)/dt -> longitudinal g
    "heave_gain": 1.5,      # high-passed vertical jolt -> vertical g
    "roll_gain": 4.0,       # rad/s of frame rotation -> roll units
    "smooth_s": 0.06,       # main smoothing time constant (lower = snappier)
    "speed_smooth_s": 0.6,  # speed is noisy; smoothed harder (surge is its derivative)
    "heave_hp_s": 0.15,     # heave high-pass window
    "jolt_threshold": 0.6,  # |heave| above this skips smoothing (crashes)
    "max_g": 1.5,           # hard clamp on every channel
    "max_rate": 8.0,        # max change per second per channel (safety)
    "jolt_max_rate": 40.0,  # faster limit for heave jolts so crashes still punch
    "fade_s": 0.5,          # on/off fade time
    "min_inlier_ratio": 0.4,  # below this the frame is untrusted (cutscene, menu)
    # GTA 6 runs at 30 fps inside a 60 Hz signal: every other frame is a repeat.
    # Repeats are skipped (their time goes to the next real frame) so rates aren't
    # alternately 0 and double. A truly still picture still updates every few frames.
    "dup_diff": 0.6,        # mean grey-level change below this = repeated frame
    "max_dup_frames": 3,
    # Car body (CarBodyTracker): how the car itself moves on screen.
    "body_heave_gain": 1.0,   # high-passed bounce of the car (frame-heights/s) -> heave
    "body_hp_s": 0.25,
    "rough_s": 0.3,           # road-roughness window (RMS of the bounce)
    "rough_gain": 4.0,        # roughness -> 0..1 (JSON "rough", wheel rumble)
    # Impacts: a sudden change in the car's on-screen velocity (a hit, a bump, a
    # landing). Kicks bypass smoothing. (A "world stopped moving" crash detector
    # was tried and dropped: drifts look exactly like that. Frontal crashes still
    # come through surge, which hits full braking.)
    "impact_jolt": 1.0,       # frame-heights/s change in one real frame to count as a hit
    "impact_min_points": 20,  # car points needed to trust a jolt
    "impact_min_speed": 0.25, # body bounce fades in up to this speed; kicks need it
    "kick_gain": 0.5,         # jolt (frame-heights/s) -> kick (pseudo-g)
    "kick_decay_s": 0.15,
    "kick_cooldown_s": 0.5,
    "max_pan": 0.25,        # pan > 25% of frame in one frame = camera snap, ignore
    # --simhub unit conversion (model units -> the SI / degree units SimHub expects)
    "simhub_g_ms2": 9.81,          # pseudo-g -> m/s^2 for surge / sway / heave
    "simhub_yaw_dps": 70.0,        # yaw unit (~frame-widths/s) -> deg/s; ~ chase-cam horizontal FOV
    "simhub_roll_deg": 8.0,        # roll unit -> degrees of body roll
    "simhub_max_roll_deg": 15.0,   # hard clamp on roll angle sent to SimHub
    "simhub_speed_kmh": 200.0,     # speed estimate (0..~1) -> km/h
}


# ---------------------------------------------------------------- capture
def list_devices() -> None:
    """Print DirectShow video devices (needs ffmpeg on PATH)."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True, text=True, timeout=15,
        ).stderr
    except FileNotFoundError:
        print("ffmpeg not found; try --source 0, 1, 2 ... until the Elgato shows up with --preview")
        return
    idx = 0
    for line in out.splitlines():
        if "(video)" in line:
            name = line.split('"')[1] if '"' in line else line
            print(f"  --source {idx}  ->  {name}")
            idx += 1
    if idx == 0:
        print(out)


class ScreenSource:
    """Grabs a monitor (or part of it) as the video source, for a one-PC setup
    where the game is on screen in chiaki-ng / PS Remote Play. Same read() /
    release() / isOpened() / get() shape as cv2.VideoCapture.

    ~18 ms per 1080p grab, so it suits a 30 fps game; for big ultrawides crop
    to the game with a region, or use OBS Virtual Camera (--source N) instead."""

    def __init__(self, monitor: int = 1, region: tuple[int, int, int, int] | None = None) -> None:
        try:
            import mss  # optional: only needed for --source screen
        except ImportError:
            raise SystemExit("--source screen needs the mss package: python -m pip install mss")
        self._sct = (getattr(mss, "MSS", None) or mss.mss)()
        mons = self._sct.monitors
        if not 1 <= monitor < len(mons):
            raise SystemExit(f"Monitor {monitor} not found; this PC has monitors 1..{len(mons) - 1}.")
        m = mons[monitor]
        if region:
            x, y, w, h = region
            self.box = {"left": m["left"] + x, "top": m["top"] + y, "width": w, "height": h}
        else:
            self.box = dict(left=m["left"], top=m["top"], width=m["width"], height=m["height"])

    def isOpened(self) -> bool:
        return True

    def read(self) -> tuple[bool, np.ndarray | None]:
        try:
            return True, np.ascontiguousarray(np.asarray(self._sct.grab(self.box))[:, :, :3])
        except Exception:
            return False, None

    def get(self, prop: int) -> float:
        return 0.0

    def release(self) -> None:
        self._sct.close()


def parse_screen_source(src: str) -> tuple[int, tuple[int, int, int, int] | None] | None:
    """'screen', 'screen:2' or 'screen:1:x,y,w,h' -> (monitor, region); else None."""
    parts = src.strip().lower().split(":")
    if parts[0] != "screen" or len(parts) > 3:
        return None
    try:
        mon = int(parts[1]) if len(parts) > 1 and parts[1] else 1
        region = None
        if len(parts) == 3:
            x, y, w, h = (int(v) for v in parts[2].split(","))
            if w < 64 or h < 64 or x < 0 or y < 0:
                return None
            region = (x, y, w, h)
    except ValueError:
        return None
    return mon, region


def open_source(src: str, width: int, height: int, fps: int):
    """Returns (capture, is_file)."""
    screen = parse_screen_source(src)
    if screen:
        return ScreenSource(*screen), False
    if src.isdigit():
        cap = cv2.VideoCapture(int(src), cv2.CAP_DSHOW)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        cap.set(cv2.CAP_PROP_FPS, fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # newest frame, not a queue of old ones
        return cap, False
    return cv2.VideoCapture(src), True


# ---------------------------------------------------------------- estimation
def build_mask(h: int, w: int) -> np.ndarray:
    """Where to look for world motion. Excludes the player's car (stays still
    in the middle of a chase cam) and typical HUD corners (minimap, top text)."""
    m = np.full((h, w), 255, np.uint8)
    m[int(h * 0.40):, int(w * 0.28):int(w * 0.72)] = 0   # car body + shadow
    m[int(h * 0.68):, : int(w * 0.26)] = 0               # minimap
    m[: int(h * 0.08), :] = 0                            # top HUD / notifications
    m[int(h * 0.92):, :] = 0                             # subtitles strip
    return m


@dataclass
class FrameMotion:
    dx: float = 0.0       # pan, frame-widths per frame (+ = world moves right)
    dy: float = 0.0       # tilt, frame-heights per frame (+ = world moves down)
    log_scale: float = 0.0  # >0 = world expanding (moving forward)
    rot: float = 0.0      # radians per frame
    trusted: bool = False
    inliers: int = 0
    duplicate: bool = False  # repeat of the previous frame (30 fps game in a 60 Hz feed)


class FlowEstimator:
    def __init__(self) -> None:
        self.prev: np.ndarray | None = None
        self.mask: np.ndarray | None = None
        # Left for CarBodyTracker: the last frame pair and the world's affine
        # motion between them (centre-origin pixels), or None.
        self.pair: tuple[np.ndarray, np.ndarray] | None = None
        self.affine: np.ndarray | None = None
        self.dups = 0

    def step(self, gray: np.ndarray, max_pan: float, min_inlier_ratio: float,
             dup_diff: float = 0.0, max_dups: int = 3) -> FrameMotion:
        h, w = gray.shape
        if self.mask is None or self.mask.shape != gray.shape:
            self.mask = build_mask(h, w)
        if (dup_diff > 0 and self.prev is not None and self.prev.shape == gray.shape
                and self.dups < max_dups and cv2.absdiff(self.prev, gray).mean() < dup_diff):
            self.dups += 1
            self.pair, self.affine = None, None
            return FrameMotion(duplicate=True)
        self.dups = 0
        prev, self.prev = self.prev, gray
        self.pair = None if prev is None else (prev, gray)
        self.affine = None
        if prev is None:
            return FrameMotion()

        p0 = cv2.goodFeaturesToTrack(prev, maxCorners=220, qualityLevel=0.01,
                                     minDistance=6, mask=self.mask, blockSize=5)
        if p0 is None or len(p0) < 12:
            return FrameMotion()
        p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, gray, p0, None, winSize=(21, 21), maxLevel=3)
        ok = st.ravel() == 1
        if ok.sum() < 12:
            return FrameMotion()

        c = np.array([w / 2.0, h / 2.0], np.float32)
        a = p0[ok].reshape(-1, 2) - c
        b = p1[ok].reshape(-1, 2) - c
        M, inl = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=1.5)
        if M is None or inl is None:
            return FrameMotion()
        self.affine = M
        n_in = int(inl.sum())
        s = math.hypot(M[0, 0], M[1, 0])
        fm = FrameMotion(
            dx=float(M[0, 2]) / w,
            dy=float(M[1, 2]) / h,
            log_scale=math.log(max(s, 1e-6)),
            rot=math.atan2(M[1, 0], M[0, 0]),
            inliers=n_in,
        )
        fm.trusted = (n_in / len(a) >= min_inlier_ratio
                      and abs(fm.dx) <= max_pan and abs(fm.dy) <= max_pan
                      and abs(fm.log_scale) < 0.2)
        return fm


# The player's car in a chase cam: lower middle of the frame (x0, x1, y0, y1).
CAR_BOX = (0.30, 0.70, 0.42, 0.95)


@dataclass
class BodyMotion:
    """How the player's car moved on screen between two frames. The chase
    camera follows the car smoothly, so the car's own bounce, lean and jolts
    show up as motion of the car relative to the frame."""
    dx: float = 0.0     # frame-widths per frame (+ = car moves right on screen)
    dy: float = 0.0     # frame-heights per frame (+ = car moves down on screen)
    rot: float = 0.0    # radians per frame (+ = clockwise on screen)
    log_scale: float = 0.0  # >0 = car grows on screen (camera closing in: sudden stop)
    points: int = 0
    ok: bool = False


class CarBodyTracker:
    """Tracks the car body inside CAR_BOX. Points there that move like the
    world (road, verges) are dropped using the world's affine motion from
    FlowEstimator; what's left moves with the car."""

    def __init__(self, min_points: int = 6) -> None:
        self.min_points = min_points
        self.mask: np.ndarray | None = None

    def step(self, est: FlowEstimator, fm: FrameMotion) -> BodyMotion:
        if est.pair is None or not fm.trusted:
            return BodyMotion()
        prev, gray = est.pair
        h, w = gray.shape
        if self.mask is None or self.mask.shape != gray.shape:
            x0, x1, y0, y1 = CAR_BOX
            self.mask = np.zeros((h, w), np.uint8)
            self.mask[int(h * y0):int(h * y1), int(w * x0):int(w * x1)] = 255
        p0 = cv2.goodFeaturesToTrack(prev, maxCorners=80, qualityLevel=0.01,
                                     minDistance=4, mask=self.mask, blockSize=5)
        if p0 is None or len(p0) < self.min_points:
            return BodyMotion()
        p1, st, _ = cv2.calcOpticalFlowPyrLK(prev, gray, p0, None, winSize=(15, 15), maxLevel=2)
        ok = st.ravel() == 1
        if ok.sum() < self.min_points:
            return BodyMotion()
        c = np.array([w / 2.0, h / 2.0], np.float32)
        a = p0[ok].reshape(-1, 2) - c
        b = p1[ok].reshape(-1, 2) - c
        disp = b - a
        car = np.ones(len(a), bool)
        if est.affine is not None:
            pred = a @ est.affine[:, :2].T + est.affine[:, 2] - a   # where the world would move them
            pred_n = np.linalg.norm(pred, axis=1)
            if np.median(pred_n) > 1.0:  # world visibly moving: separate car from road
                resid = np.linalg.norm(disp - pred, axis=1)
                car = resid > np.maximum(1.0, 0.5 * pred_n)
        n = int(car.sum())
        if n < self.min_points:
            return BodyMotion(points=n)
        bm = BodyMotion(dx=float(np.median(disp[car, 0])) / w,
                        dy=float(np.median(disp[car, 1])) / h, points=n, ok=True)
        if n >= 8:
            M, _ = cv2.estimateAffinePartial2D(a[car], b[car], method=cv2.RANSAC,
                                               ransacReprojThreshold=1.0)
            if M is not None:
                bm.rot = math.atan2(M[1, 0], M[0, 0])
                bm.log_scale = math.log(max(math.hypot(M[0, 0], M[1, 0]), 1e-6))
        return bm


# ---------------------------------------------------------------- telemetry
def _alpha(dt: float, tau: float) -> float:
    return 1.0 if tau <= 0 else 1.0 - math.exp(-dt / tau)


@dataclass
class Telemetry:
    surge: float = 0.0  # + = accelerating (pushed back into seat)
    sway: float = 0.0   # + = pushed right
    heave: float = 0.0  # + = pushed up
    yaw: float = 0.0    # yaw rate, + = turning right
    roll: float = 0.0
    speed: float = 0.0  # 0..~1 estimate, informational
    rough: float = 0.0  # 0..1 road roughness from the car's bounce (wheel rumble)
    impact: float = 0.0  # 0..1 hit / landing / crash strength, decays in ~0.15 s (wheel kick)

    def as_dict(self) -> dict:
        return {k: round(v, 4) for k, v in self.__dict__.items()}


@dataclass
class MotionModel:
    tune: dict
    out: Telemetry = field(default_factory=Telemetry)
    _speed: float = 0.0
    _prev_speed: float = 0.0
    _dy_lp: float = 0.0
    _gain: float = 0.0   # 0..1 fade for on/off
    enabled: bool = False
    _pending_dt: float = 0.0   # time of skipped repeat frames
    _bvy_lp: float = 0.0       # car's on-screen vertical velocity, low-passed
    _bv: tuple | None = None   # car's on-screen velocity last real frame (x, y)
    _rough_sq: float = 0.0
    _kick: list = field(default_factory=lambda: [0.0, 0.0])  # sway, heave
    _impact: float = 0.0
    _cooldown: float = 0.0

    @property
    def active(self) -> bool:
        """True while motion is on or still fading out."""
        return self.enabled or self._gain > 0.0

    def update(self, fm: FrameMotion, dt: float, bm: BodyMotion | None = None) -> Telemetry:
        t = self.tune
        if fm.duplicate:
            self._pending_dt += dt   # nothing new on screen: hold, count the time
            return self.out
        dt = max(dt + self._pending_dt, 1e-3)
        self._pending_dt = 0.0
        body = self._body(fm, bm, dt)
        if fm.trusted:
            yaw = -fm.dx / dt * t["yaw_gain"]                # world pans left => turning right
            raw_speed = max(0.0, fm.log_scale / dt) * t["speed_gain"]
            self._speed += _alpha(dt, t["speed_smooth_s"]) * (raw_speed - self._speed)
            surge = (self._speed - self._prev_speed) / dt * t["surge_gain"]
            self._prev_speed = self._speed
            sway = yaw * (0.3 + min(self._speed, 1.0)) * t["sway_gain"]
            dy_rate = fm.dy / dt
            self._dy_lp += _alpha(dt, t["heave_hp_s"]) * (dy_rate - self._dy_lp)
            heave = -(dy_rate - self._dy_lp) * t["heave_gain"]  # world jumps down => car went up
            roll = fm.rot / dt * t["roll_gain"]
            heave += body
            target = Telemetry(surge, sway, heave, yaw, roll, self._speed)
        else:
            # untrusted frame (menu, cutscene, camera snap): drift back to neutral
            target = Telemetry(speed=self._speed)

        # fade gain toward enabled state
        fade_step = dt / max(t["fade_s"], 1e-3)
        self._gain = min(1.0, self._gain + fade_step) if self.enabled else max(0.0, self._gain - fade_step)

        a = _alpha(dt, t["smooth_s"])
        max_g, max_step = t["max_g"], t["max_rate"] * dt
        kicks = dict(zip(("sway", "heave"), self._kick))
        for k in ("surge", "sway", "heave", "yaw", "roll"):
            kick = kicks.get(k, 0.0) * self._gain
            want = getattr(target, k) * self._gain + kick
            cur = getattr(self.out, k)
            jolt = abs(kick) > 0.05 or (k == "heave" and abs(want) > t["jolt_threshold"])
            nxt = want if jolt else cur + a * (want - cur)
            step = t["jolt_max_rate"] * dt if jolt else max_step
            nxt = cur + max(-step, min(step, nxt - cur))   # rate limit (safety)
            setattr(self.out, k, max(-max_g, min(max_g, nxt)))
        self.out.speed = self._speed
        self.out.rough = min(1.0, math.sqrt(self._rough_sq) * t["rough_gain"]) * self._gain
        self.out.impact = self._impact * self._gain
        return self.out

    def _body(self, fm: FrameMotion, bm: BodyMotion | None, dt: float) -> float:
        """Car-body bounce, roughness and impact kicks. Returns the bounce
        (heave units) and updates self._kick / self._impact / self._rough_sq."""
        t = self.tune
        decay = math.exp(-dt / max(t["kick_decay_s"], 1e-3))
        self._kick = [k * decay for k in self._kick]
        self._impact *= decay
        self._cooldown = max(0.0, self._cooldown - dt)
        # Parked, the car only moves on screen when the camera is turned: no bounce then.
        moving = min(1.0, self._speed / max(t["impact_min_speed"], 1e-6))

        if bm is None or not bm.ok:
            self._bv = None
            self._bvy_lp *= decay
            return 0.0
        vx, vy = bm.dx / dt, bm.dy / dt
        self._bvy_lp += _alpha(dt, t["body_hp_s"]) * (vy - self._bvy_lp)
        bounce = -(vy - self._bvy_lp) * moving   # car rises on screen => heave up
        self._rough_sq += _alpha(dt, t["rough_s"]) * (bounce * bounce - self._rough_sq)

        # Hit / bump / landing: the car's on-screen velocity changes in one frame.
        if self._bv is not None and moving >= 1.0 and bm.points >= t["impact_min_points"]:
            jx, jy = vx - self._bv[0], vy - self._bv[1]
            jolt = math.hypot(jx, jy)
            if jolt >= t["impact_jolt"] and self._cooldown == 0.0:
                g = t["kick_gain"]
                self._kick[0] = -jx * g    # car shoved right => you're thrown left
                self._kick[1] = -jy * g    # car shoved up => pushed up
                self._impact = max(self._impact, min(1.0, jolt / (3 * t["impact_jolt"])))
                self._cooldown = t["kick_cooldown_s"]
        self._bv = (vx, vy)
        return bounce * t["body_heave_gain"]


# ---------------------------------------------------------------- senders
class DryRunSender:
    def __init__(self) -> None:
        self._last = 0.0

    def send(self, tel: Telemetry, enabled: bool) -> None:
        now = time.perf_counter()
        if now - self._last < 0.1:
            return
        self._last = now
        d = tel.as_dict()
        state = "ON " if enabled else "off"
        sys.stdout.write(
            f"\r[{state}] surge {d['surge']:+.2f} sway {d['sway']:+.2f} heave {d['heave']:+.2f} "
            f"yaw {d['yaw']:+.2f} roll {d['roll']:+.2f} spd {d['speed']:.2f} "
            f"rough {d['rough']:.2f} hit {d['impact']:.2f}   "
        )
        sys.stdout.flush()


def _ipv4(text: str) -> str | None:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    return str(ip) if isinstance(ip, ipaddress.IPv4Address) else None


def resolve_lan_ipv4(name: str) -> str | None:
    """The LAN IPv4 address of a PC name ("SIM-PC" or "SIM-PC.local").
    Only private addresses count: link-local (169.254.x, a cable with no
    DHCP), VPN/CGNAT ranges like 100.64.x (used by some VPNs) and public addresses are
    skipped, so a name can't send rig data off the home network. Loopback
    only if that is all the name gives (this PC). A bare name that doesn't
    resolve is retried as NAME.local (mDNS): on a Public network Windows
    answers that but not the bare name."""
    try:
        infos = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_DGRAM)
    except (OSError, UnicodeError):
        if "." in name:
            return None
        return resolve_lan_ipv4(name + ".local")
    lan, loop = [], []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback:
            loop.append(str(ip))
        elif ip.is_private and not ip.is_link_local and ip not in ipaddress.ip_network("100.64.0.0/10"):
            lan.append(str(ip))
    if lan:
        # 192.168.x first (home routers), then 10.x / 172.16-31.x
        lan.sort(key=lambda a: (not a.startswith("192.168."), a))
        return lan[0]
    return loop[0] if loop else None


class PeerAddress:
    """The other PC, given as an IPv4 address or as a PC name.

    A fixed IPv4 never changes. A name is looked up in the background, then
    again every `refresh_s`, so a router handing out new addresses doesn't
    break the rig (home routers often do that after a restart). A failed
    lookup keeps the last good address; until the first one succeeds `ip` is
    None and nothing is sent to, or accepted from, that PC."""

    def __init__(self, host: str, refresh_s: float = 10.0, resolver=resolve_lan_ipv4,
                 background: bool = True) -> None:
        self.host = host.strip()
        self.fixed = _ipv4(self.host)
        self.refresh_s = refresh_s
        self.resolver = resolver
        self._ip = self.fixed
        self._stop = threading.Event()
        if self.fixed is None and background:
            threading.Thread(target=self._loop, name=f"lookup {self.host}", daemon=True).start()

    @property
    def ip(self) -> str | None:
        return self._ip

    def refresh(self) -> str | None:
        """Look the name up once (blocking); returns the address in use."""
        if self.fixed is not None:
            return self.fixed
        new = self.resolver(self.host)
        if new and new != self._ip:
            old, self._ip = self._ip, new
            if old is None:
                print(f"Found {self.host} at {new}.")
            else:
                print(f"{self.host} moved: {old} -> {new}.")
            sys.stdout.flush()
        elif not new and self._ip is None:
            print(f"Can't find {self.host} on the network yet (is it on? same network?). Retrying.")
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


def split_target(target: str, default_port: int | None = None) -> tuple[str, int]:
    host, sep, port = target.rpartition(":")
    if not sep:
        if default_port is None:
            raise ValueError(f"{target!r} needs a :port")
        return target, default_port
    return host, int(port)


class JsonUdpSender:
    """JSON packets over UDP: feeds the wheel bridge's road-feel FFB.
    SimHub gets its own binary format from SimHubSender."""

    def __init__(self, target: str, peer: PeerAddress | None = None) -> None:
        host, self.port = split_target(target)
        self.peer = peer or PeerAddress(host)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.seq = 0

    def send(self, tel: Telemetry, enabled: bool) -> None:
        self.seq += 1
        ip = self.peer.ip
        if ip is None:
            return  # name not found yet
        pkt = {"seq": self.seq, "t": time.time(), "on": enabled, **tel.as_dict()}
        try:
            self.sock.sendto(json.dumps(pkt).encode(), (ip, self.port))
        except OSError:
            pass  # network blip: the next frame sends again


# SimHub "GTA 6 Motion" external-sim definition (simhub/GTA6Motion.simdef).
# These must match the definition exactly or SimHub drops every packet. If the
# definition's fields ever change, re-copy the C# demo code from SimHub's sim
# definition editor and update the signatures, the field list and the format.
SIMHUB_GAME_SIGNATURE = 0x916EDBB8
SIMHUB_TELEMETRY_SIGNATURE = 0xAF326B25
SIMHUB_LAYOUT_MAJOR, SIMHUB_LAYOUT_MINOR = 1, 0
SIMHUB_DEFAULT_PORT = 20800
# Pack=1, little-endian. Header (55 bytes) then the 7 float fields, in order:
# PitchDegrees, RollDegrees, YawRateDegreesPerSecond, LocalSurgeMs2,
# LocalSwayMs2, LocalHeaveMs2, SpeedKmh.
SIMHUB_FORMAT = struct.Struct("<IIHHQBQBBQBBBBdI7f")
SIMHUB_PACKET_LENGTH = 83
assert SIMHUB_FORMAT.size == SIMHUB_PACKET_LENGTH


def _finite(v: float) -> float:
    return v if math.isfinite(v) else 0.0


class SimHubSender:
    """Binary telemetry for SimHub's "GTA 6 Motion" game (UDP, 83 bytes).

    Packets go out every frame, as SimHub expects a continuous stream. Values
    are the model's already faded / clamped / rate-limited output, so with
    driving mode OFF they're zero; IsUserInControl is 1 only while motion is
    on or still fading out, so SimHub can park the rig the rest of the time."""

    def __init__(self, target: str, tune: dict, sock=None, clock=time.perf_counter,
                 peer: PeerAddress | None = None) -> None:
        host, self.port = split_target(target, SIMHUB_DEFAULT_PORT)
        self.peer = peer or PeerAddress(host)
        self.tune = tune
        self.sock = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.clock = clock
        self.t0 = clock()
        self.emitter_id = int.from_bytes(os.urandom(8), "little") or 1
        self.session_id = int.from_bytes(os.urandom(8), "little") or 1
        self.counter = 0
        self.errors = 0

    def pack(self, tel: Telemetry, in_control: bool) -> bytes:
        t = self.tune
        g = t["simhub_g_ms2"]
        max_roll = t["simhub_max_roll_deg"]
        roll = max(-max_roll, min(max_roll, tel.roll * t["simhub_roll_deg"]))
        self.counter += 1
        return SIMHUB_FORMAT.pack(
            SIMHUB_GAME_SIGNATURE, SIMHUB_TELEMETRY_SIGNATURE,
            SIMHUB_LAYOUT_MAJOR, SIMHUB_LAYOUT_MINOR,
            self.emitter_id,
            0,                            # PacketId: always 0
            self.counter,                 # PacketsCounter
            1,                            # IsSessionRunning
            0,                            # IsSessionPaused
            self.session_id,
            0,                            # IsReplay
            1 if in_control else 0,       # IsUserInControl
            0,                            # IsAIInControl
            0,                            # IsSpectator
            self.clock() - self.t0,       # SessionTimeSeconds
            0,                            # PhysicsDiscontinuityCounter
            0.0,                          # PitchDegrees: not estimated (surge carries braking dive)
            _finite(roll),
            _finite(tel.yaw * t["simhub_yaw_dps"]),
            _finite(tel.surge * g),
            _finite(tel.sway * g),
            _finite(tel.heave * g),
            _finite(max(0.0, tel.speed) * t["simhub_speed_kmh"]),
        )

    @property
    def addr(self) -> tuple[str, int]:
        return (self.peer.ip or self.peer.host, self.port)

    def send(self, tel: Telemetry, in_control: bool) -> None:
        if self.peer.ip is None:
            return  # name not found yet
        try:
            self.sock.sendto(self.pack(tel, in_control), (self.peer.ip, self.port))
        except OSError:
            self.errors += 1  # network blip: the next frame sends again


# ---------------------------------------------------------------- main loop
class Stats:
    def __init__(self) -> None:
        self.read, self.proc, self.trusted, self.frames, self.repeats = [], [], 0, 0, 0
        self.t0 = time.perf_counter()

    def add(self, read_ms: float, proc_ms: float, trusted: bool, repeat: bool = False) -> None:
        self.read.append(read_ms)
        self.proc.append(proc_ms)
        self.frames += 1
        self.trusted += trusted
        self.repeats += repeat

    def maybe_report(self, every_s: float = 5.0) -> None:
        el = time.perf_counter() - self.t0
        if el < every_s or not self.proc:
            return
        p = np.array(self.proc)
        r = np.array(self.read)
        print(f"\n[stats] {self.frames / el:.1f} fps | processing avg {p.mean():.1f} ms p95 "
              f"{np.percentile(p, 95):.1f} ms | frame wait avg {r.mean():.1f} ms | "
              f"trusted {100 * self.trusted / self.frames:.0f}% | "
              f"repeated frames {100 * self.repeats / self.frames:.0f}% (~50% = 30 fps game)")
        self.__init__()


def draw_preview(frame: np.ndarray, tel: Telemetry, enabled: bool, fm: FrameMotion) -> None:
    h, w = frame.shape[:2]
    vis = frame.copy()
    mask = build_mask(h, w)
    vis[mask == 0] = (vis[mask == 0] * 0.4).astype(np.uint8)  # dim ignored regions
    y = 22
    for name in ("surge", "sway", "heave", "yaw", "roll"):
        v = getattr(tel, name)
        cx = 120
        cv2.putText(vis, name, (8, y + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
        cv2.line(vis, (cx, y), (cx + int(v * 60), y), (0, 220, 255), 6)
        y += 20
    col = (0, 255, 0) if enabled else (0, 0, 255)
    cv2.putText(vis, f"MOTION {'ON' if enabled else 'OFF'}  trusted={fm.trusted} inl={fm.inliers}",
                (8, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45, col, 1)
    cv2.imshow("gta_motion (m = toggle, q = quit)", vis)


class ControlLink:
    """Receives driving-mode on/off from the wheel bridge on the Rig PC.

    The bridge repeats its state every 0.5 s. If nothing valid arrives for
    `timeout_s` (bridge closed, PC asleep, cable out) the link reports lost and
    motion is switched OFF: the rig must never keep moving without the wheel
    side being alive. Malformed, oversized or foreign packets are ignored.
    allowed_sender (an IPv4, a PC name or a PeerAddress) is the only PC
    packets are taken from; while a name isn't found yet, none are."""

    def __init__(self, port: int, allowed_sender: "str | PeerAddress" = "", timeout_s: float = 3.0,
                 bind: str = "0.0.0.0", sock=None) -> None:
        if isinstance(allowed_sender, PeerAddress):
            self.allowed = allowed_sender
        else:
            self.allowed = PeerAddress(allowed_sender) if allowed_sender.strip() else None
        self.timeout_s = timeout_s
        self.last_rx = None
        self.state = False
        if sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind((bind, port))
        sock.setblocking(False)
        self.sock = sock

    def handle(self, data: bytes, addr: tuple, now: float) -> bool:
        if self.allowed is not None:
            ip = self.allowed.ip
            if ip is None or addr[0] != ip:
                return False
        if len(data) > 512:
            return False
        try:
            pkt = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return False
        if not isinstance(pkt, dict) or pkt.get("cmd") != "driving_mode" or not isinstance(pkt.get("on"), bool):
            return False
        self.state, self.last_rx = pkt["on"], now
        return True

    def lost(self, now: float) -> bool:
        return self.last_rx is None or now - self.last_rx > self.timeout_s

    def poll(self, now: float) -> bool:
        """Returns the driving-mode state the rig should be in right now."""
        while True:
            try:
                data, addr = self.sock.recvfrom(1024)
            except (BlockingIOError, ConnectionResetError, OSError):
                break
            self.handle(data, addr, now)
        return self.state and not self.lost(now)


def watch_stdin_for_stop() -> "threading.Event":
    """Used by the launcher app: a line "stop" on stdin, or stdin closing (the
    app quit or crashed), asks the main loop to finish cleanly."""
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


def poll_key(preview: bool) -> str:
    k = ""
    if preview:
        c = cv2.waitKey(1) & 0xFF
        if c != 255:
            k = chr(c)
    try:
        import msvcrt
        if msvcrt.kbhit():
            k = msvcrt.getwch()
    except ImportError:
        pass
    return k.lower()


def run(args: argparse.Namespace) -> None:
    tune = dict(DEFAULT_TUNING)
    if args.tuning:
        with open(args.tuning, encoding="utf-8") as f:
            tune.update(json.load(f))

    if args.preview:
        try:
            cv2.namedWindow("gta_motion (m = toggle, q = quit)")
        except cv2.error:
            sys.exit("--preview needs the full OpenCV build (this one is headless). Drop --preview, "
                     "or: python -m pip install opencv-python")

    cap, is_file = open_source(args.source, args.width, args.height, args.fps)
    if not cap.isOpened():
        sys.exit(f"Could not open source {args.source!r}. Is OBS holding the card? Try --list-devices.")
    file_dt = 1.0 / (cap.get(cv2.CAP_PROP_FPS) or 60.0) if is_file else 0.0

    peers: dict[str, PeerAddress] = {}

    def peer(host: str) -> PeerAddress:
        """One shared lookup per PC name, for all its streams."""
        host = host.strip()
        if host.lower() not in peers:
            peers[host.lower()] = PeerAddress(host)
        return peers[host.lower()]

    senders = []
    if args.dry_run or not (args.udp or args.simhub):
        senders.append(DryRunSender())
    for target in args.udp:
        senders.append(JsonUdpSender(target, peer(split_target(target)[0])))
    simhub = None
    if args.simhub and args.dry_run:
        print("--dry-run: SimHub output disabled (nothing will move the rig).")
    elif args.simhub:
        simhub = SimHubSender(args.simhub, tune,
                              peer=peer(split_target(args.simhub, SIMHUB_DEFAULT_PORT)[0]))
        print(f"SimHub telemetry -> {simhub.peer}:{simhub.port} "
              f"({SIMHUB_PACKET_LENGTH}-byte 'GTA 6 Motion' packets)")

    est = FlowEstimator()
    body = CarBodyTracker()
    link = None
    if args.control_port:
        link = ControlLink(args.control_port, peer(args.control_from) if args.control_from else "")
        if args.start_on:
            print("--start-on ignored: the wheel's driving-mode button is in charge.")
    model = MotionModel(tune, enabled=args.start_on and not link)
    stats = Stats()
    last_t = None
    link_was_lost = True
    if link:
        print(f"Source {args.source} open. Motion follows the wheel's DRIVING MODE button "
              f"(listening on UDP {args.control_port}). q quits.")
    else:
        print(f"Source {args.source} open. Motion {'ON' if model.enabled else 'OFF'} (press m). q quits.")

    stop = watch_stdin_for_stop() if args.stop_on_stdin else None
    while True:
        if stop is not None and stop.is_set():
            print("\nStopping.")
            break
        t_read0 = time.perf_counter()
        ok, frame = cap.read()
        t_read1 = time.perf_counter()
        if not ok:
            if is_file:
                print("\nEnd of file.")
                break
            continue

        small = cv2.resize(frame, (PROC_W, int(frame.shape[0] * PROC_W / frame.shape[1])),
                           interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        now = t_read1
        dt = file_dt if is_file else (now - last_t if last_t else 1 / 60)
        last_t = now

        if link:
            want = link.poll(now)
            lost = link.lost(now)
            if lost and not link_was_lost and link.last_rx is not None:
                print("\nLost contact with the wheel bridge: motion OFF (fail-safe).")
            elif not lost and link_was_lost:
                print("\nWheel bridge connected.")
            link_was_lost = lost
            if want != model.enabled:
                model.enabled = want
                if not lost:  # a fail-safe switch-off was already announced above
                    print(f"\nDriving mode {'ON' if want else 'OFF'} (from wheel)")

        fm = est.step(gray, tune["max_pan"], tune["min_inlier_ratio"],
                      tune["dup_diff"], int(tune["max_dup_frames"]))
        tel = model.update(fm, dt, body.step(est, fm))
        for s in senders:
            s.send(tel, model.enabled)
        if simhub:
            simhub.send(tel, model.active)
        t_done = time.perf_counter()

        stats.add((t_read1 - t_read0) * 1000, (t_done - t_read1) * 1000,
                  fm.trusted or fm.duplicate, fm.duplicate)
        stats.maybe_report()

        if args.preview:
            draw_preview(small, tel, model.enabled, fm)
        key = "" if stop is not None else poll_key(args.preview)
        if key == "m":
            if link:
                print("\nThe wheel's DRIVING MODE button controls motion (m is disabled with --control-port).")
            else:
                model.enabled = not model.enabled
                print(f"\nMotion {'ON' if model.enabled else 'OFF'}")
        elif key == "q":
            break
        if is_file and args.realtime:
            spare = file_dt - (time.perf_counter() - t_read0)
            if spare > 0:
                time.sleep(spare)

    # Leave the rig parked: neutral values, user not in control.
    for _ in range(5):
        for snd in senders:
            snd.send(Telemetry(), False)
        if simhub:
            simhub.send(Telemetry(), False)
        time.sleep(0.02)
    stats.maybe_report(every_s=0)
    cap.release()
    if args.preview:
        cv2.destroyAllWindows()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="0",
                    help="capture device index (a capture card or OBS Virtual Camera), a video file, "
                         "or screen[:MONITOR[:X,Y,W,H]] to grab the screen (one-PC setup)")
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--width", type=int, default=1280, help="capture width requested from the card")
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--udp", action="append", default=[],
                    help="send JSON telemetry to host:port; repeat for several targets "
                         "(e.g. the wheel bridge on the Rig PC)")
    ap.add_argument("--simhub", metavar="HOST[:PORT]",
                    help="send SimHub 'GTA 6 Motion' binary telemetry to the Rig PC "
                         f"(default port {SIMHUB_DEFAULT_PORT})")
    ap.add_argument("--dry-run", action="store_true",
                    help="print values to the console; also disables --simhub so the rig can't move")
    ap.add_argument("--preview", action="store_true", help="show analysis window (adds a little lag)")
    ap.add_argument("--start-on", action="store_true", help="start with motion enabled (no wheel toggle)")
    ap.add_argument("--control-port", type=int, default=0,
                    help="listen for the wheel bridge's DRIVING MODE button on this UDP port (e.g. 20802)")
    ap.add_argument("--control-from", help="only accept driving-mode packets from this PC (its IP, or its name, "
                         "e.g. SIM-PC or SIM-PC.local, looked up again if the router changes it)")
    ap.add_argument("--realtime", action="store_true", help="play files at their real speed")
    ap.add_argument("--tuning", help="JSON file overriding DEFAULT_TUNING keys")
    ap.add_argument("--stop-on-stdin", action="store_true",
                    help="stop cleanly on a \"stop\" line or when stdin closes (used by the launcher app)")
    args = ap.parse_args()
    if args.list_devices:
        list_devices()
        return
    run(args)


if __name__ == "__main__":
    main()
