"""Synthetic-camera tests for scripts/gta_motion.py.

A random textured "world" is panned / zoomed / jolted; the estimator +
model must push each channel in the physically right direction, stay
neutral on garbage frames, and respect the clamp and the on/off fade.
"""
import importlib.util
import math
import pathlib
import sys

import cv2
import numpy as np
import pytest

_spec = importlib.util.spec_from_file_location(
    "gta_motion", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "gta_motion.py")
gm = importlib.util.module_from_spec(_spec)
sys.modules["gta_motion"] = gm  # dataclasses look the module up by name
_spec.loader.exec_module(gm)

W, H, DT = 320, 180, 1 / 60


def world(seed=0):
    rng = np.random.default_rng(seed)
    img = (rng.random((900, 1600)) * 255).astype(np.uint8)
    return cv2.GaussianBlur(img, (0, 0), 2.0)


def view(img, cx, cy, zoom=1.0, rot_deg=0.0):
    """Camera looking at (cx, cy) of the world image."""
    M = cv2.getRotationMatrix2D((cx, cy), rot_deg, zoom)
    M[0, 2] += W / 2 - cx
    M[1, 2] += H / 2 - cy
    return cv2.warpAffine(img, M, (W, H), borderMode=cv2.BORDER_REFLECT)


def run_frames(frames, enabled=True):
    est = gm.FlowEstimator()
    model = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.0), enabled=enabled)
    hist = []
    for f in frames:
        fm = est.step(f, model.tune["max_pan"], model.tune["min_inlier_ratio"])
        hist.append((fm, gm.Telemetry(**model.update(fm, DT).__dict__)))
    return hist


def test_pan_estimate_is_accurate():
    img = world()
    est = gm.FlowEstimator()
    est.step(view(img, 800, 450), 0.25, 0.4)
    fm = est.step(view(img, 806, 450), 0.25, 0.4)  # camera moves right 6px -> world moves left
    assert fm.trusted
    assert fm.dx == pytest.approx(-6 / W, abs=0.003)


def test_turning_right_gives_positive_yaw_and_sway():
    img = world()
    frames = [view(img, 800 + 4 * i, 450, zoom=1 + 0.004 * i) for i in range(40)]
    _, tel = run_frames(frames)[-1]
    assert tel.yaw > 0.1
    assert tel.sway > 0.05


def test_turning_left_is_mirror():
    img = world()
    frames = [view(img, 800 - 4 * i, 450, zoom=1 + 0.004 * i) for i in range(40)]
    _, tel = run_frames(frames)[-1]
    assert tel.yaw < -0.1 and tel.sway < -0.05


def test_accelerating_forward_gives_positive_surge():
    img = world()
    # expansion rate itself grows -> speed rising -> positive surge
    z, frames = 1.0, []
    for i in range(60):
        z *= 1 + 0.0005 * i
        frames.append(view(img, 800, 450, zoom=z))
    hist = run_frames(frames)
    assert hist[-1][1].speed > 0.1
    assert max(t.surge for _, t in hist[-20:]) > 0.0


def test_jolt_produces_heave_spike():
    img = world()
    ys = [450] * 20 + [450 - 12] + [450] * 10  # one-frame jump
    hist = run_frames([view(img, 800, y) for y in ys])
    assert max(abs(t.heave) for _, t in hist) > 0.3


def test_static_scene_stays_neutral():
    img = world()
    hist = run_frames([view(img, 800, 450)] * 30)
    _, tel = hist[-1]
    for k in ("surge", "sway", "heave", "yaw", "roll"):
        assert abs(getattr(tel, k)) < 0.02


def test_garbage_frames_are_untrusted_and_decay():
    img = world()
    frames = [view(img, 800 + 4 * i, 450) for i in range(30)]
    rng = np.random.default_rng(5)
    frames += [(rng.random((H, W)) * 255).astype(np.uint8) for _ in range(40)]  # "cutscene cut" noise
    hist = run_frames(frames)
    assert not hist[-1][0].trusted
    assert abs(hist[-1][1].yaw) < 0.05


def test_disabled_outputs_nothing():
    img = world()
    frames = [view(img, 800 + 4 * i, 450) for i in range(30)]
    _, tel = run_frames(frames, enabled=False)[-1]
    assert tel.yaw == 0 and tel.sway == 0


def test_clamp_and_rate_limit():
    model = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.0, smooth_s=0.0), enabled=True)
    huge = gm.FrameMotion(dx=-0.2, trusted=True)
    first = model.update(huge, DT).yaw
    assert first <= gm.DEFAULT_TUNING["max_rate"] * DT + 1e-9  # can't jump in one frame
    for _ in range(200):
        model.update(huge, DT)
    assert model.out.yaw == pytest.approx(gm.DEFAULT_TUNING["max_g"])


# ---------------------------------------------------------------- wheel control link
class _NoSock:
    def setblocking(self, _):
        pass


def _link(allowed="", timeout=3.0):
    return gm.ControlLink(0, allowed, timeout_s=timeout, sock=_NoSock())


def test_link_follows_bridge_state():
    l = _link()
    assert l.handle(b'{"cmd": "driving_mode", "on": true, "seq": 1}', ("10.0.0.9", 1), 1.0)
    assert l.state and not l.lost(1.5)
    assert l.handle(b'{"cmd": "driving_mode", "on": false, "seq": 2}', ("10.0.0.9", 1), 2.0)
    assert not l.state


def test_link_fails_safe_when_bridge_goes_quiet():
    l = _link(timeout=3.0)
    assert l.lost(0.0)  # nothing heard yet = off
    l.handle(b'{"cmd": "driving_mode", "on": true}', ("10.0.0.9", 1), 10.0)
    assert not l.lost(12.9)
    assert l.lost(13.1)


@pytest.mark.parametrize("data", [b"junk", b"[]", b'{"cmd": "other", "on": true}',
                                  b'{"cmd": "driving_mode", "on": "yes"}',
                                  b'{"cmd": "driving_mode", "on": 1}', b"{" + b" " * 600 + b"}"])
def test_link_ignores_bad_packets(data):
    l = _link()
    assert not l.handle(data, ("10.0.0.9", 1), 1.0)
    assert l.state is False and l.last_rx is None


def test_link_sender_allowlist():
    l = _link("10.0.0.9")
    assert not l.handle(b'{"cmd": "driving_mode", "on": true}', ("10.0.0.66", 1), 1.0)
    assert l.handle(b'{"cmd": "driving_mode", "on": true}', ("10.0.0.9", 1), 1.0)


# ---------------------------------------------------------------- SimHub sender
import json
import struct

SIMDEF = pathlib.Path(__file__).resolve().parents[1] / "simhub" / "GTA6Motion.simdef"
FLOATS_AT = 55  # header length; the 7 float fields follow


class _CaptureSock:
    def __init__(self):
        self.sent = []

    def sendto(self, data, addr):
        self.sent.append((data, addr))


def _simhub(target="10.0.0.9", **tune):
    clock = iter(float(i) for i in range(1000))
    return gm.SimHubSender(target, dict(gm.DEFAULT_TUNING, **tune), sock=_CaptureSock(),
                           clock=lambda: next(clock))


def _floats(pkt):
    return struct.unpack_from("<7f", pkt, FLOATS_AT)


def test_simhub_constants_match_the_definition_file():
    d = json.loads(SIMDEF.read_text(encoding="utf-8-sig"))
    assert d["GameSignature"] == gm.SIMHUB_GAME_SIGNATURE
    assert d["TelemetrySignature"] == gm.SIMHUB_TELEMETRY_SIGNATURE
    assert d["DefaultUDPPort"] == gm.SIMHUB_DEFAULT_PORT
    assert [f["FieldType"] for f in d["TelemetryDefinition"]["Fields"]] == [
        "PitchDegrees", "RollDegrees", "YawRateDegreesPerSecond",
        "LocalSurgeMs2", "LocalSwayMs2", "LocalHeaveMs2", "SpeedKmh"]


def test_simhub_packet_header_layout():
    s = _simhub()
    pkt = s.pack(gm.Telemetry(), in_control=True)
    assert len(pkt) == 83
    game, tel_sig, major, minor, emitter = struct.unpack_from("<IIHHQ", pkt, 0)
    assert (game, tel_sig, major, minor) == (0x916EDBB8, 0xAF326B25, 1, 0)
    assert emitter == s.emitter_id != 0
    assert pkt[20] == 0                                    # PacketId
    assert struct.unpack_from("<Q", pkt, 21)[0] == 1       # PacketsCounter
    assert pkt[29] == 1 and pkt[30] == 0                   # running, not paused
    assert struct.unpack_from("<Q", pkt, 31)[0] == s.session_id
    assert tuple(pkt[39:43]) == (0, 1, 0, 0)               # replay, user, AI, spectator
    assert struct.unpack_from("<d", pkt, 43)[0] >= 0.0     # session time
    assert struct.unpack_from("<I", pkt, 51)[0] == 0       # discontinuity counter


def test_simhub_counter_and_time_increase():
    s = _simhub()
    a, b = s.pack(gm.Telemetry(), True), s.pack(gm.Telemetry(), True)
    assert struct.unpack_from("<Q", b, 21)[0] == struct.unpack_from("<Q", a, 21)[0] + 1
    assert struct.unpack_from("<d", b, 43)[0] > struct.unpack_from("<d", a, 43)[0]


def test_simhub_units_and_signs():
    s = _simhub()
    tel = gm.Telemetry(surge=0.5, sway=-0.25, heave=0.1, yaw=0.2, roll=0.5, speed=0.6)
    pitch, roll, yaw_dps, surge, sway, heave, kmh = _floats(s.pack(tel, True))
    g = gm.DEFAULT_TUNING["simhub_g_ms2"]
    assert pitch == 0.0
    assert surge == pytest.approx(0.5 * g, rel=1e-6)      # accelerating = positive
    assert sway == pytest.approx(-0.25 * g, rel=1e-6)     # pushed left = negative
    assert heave == pytest.approx(0.1 * g, rel=1e-6)
    assert yaw_dps == pytest.approx(0.2 * gm.DEFAULT_TUNING["simhub_yaw_dps"], rel=1e-6)  # right = +
    assert roll == pytest.approx(0.5 * gm.DEFAULT_TUNING["simhub_roll_deg"], rel=1e-6)
    assert kmh == pytest.approx(0.6 * gm.DEFAULT_TUNING["simhub_speed_kmh"], rel=1e-6)


def test_simhub_roll_is_clamped_and_nan_is_zeroed():
    s = _simhub()
    pitch, roll, yaw_dps, surge, *_ = _floats(s.pack(gm.Telemetry(roll=99.0, surge=float("nan")), True))
    assert roll == pytest.approx(gm.DEFAULT_TUNING["simhub_max_roll_deg"])
    assert surge == 0.0


def test_simhub_user_in_control_follows_motion_state():
    s = _simhub()
    assert s.pack(gm.Telemetry(), in_control=False)[40] == 0
    assert s.pack(gm.Telemetry(), in_control=True)[40] == 1


def test_simhub_default_port_and_send():
    s = _simhub("10.0.0.2")
    assert s.addr == ("10.0.0.2", 20800)
    s.send(gm.Telemetry(), True)
    data, addr = s.sock.sent[0]
    assert addr == ("10.0.0.2", 20800) and len(data) == 83
    assert _simhub("10.0.0.9:30000").addr == ("10.0.0.9", 30000)


def test_model_active_covers_fade_out():
    model = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.5), enabled=True)
    for _ in range(40):
        model.update(gm.FrameMotion(trusted=True), DT)
    model.enabled = False
    model.update(gm.FrameMotion(trusted=True), DT)
    assert model.active            # still fading out
    for _ in range(60):
        model.update(gm.FrameMotion(trusted=True), DT)
    assert not model.active        # fully parked


# ---------------------------------------------------------------- 30 fps repeats
def test_repeated_frames_are_skipped_and_time_carried():
    img = world()
    est = gm.FlowEstimator()
    a, b = view(img, 800, 450), view(img, 806, 450)
    fms = [est.step(f, 0.25, 0.4, dup_diff=0.6, max_dups=3) for f in (a, a, b, b)]
    assert [fm.duplicate for fm in fms] == [False, True, False, True]
    # A still picture is processed again after max_dups repeats.
    more = [est.step(b, 0.25, 0.4, dup_diff=0.6, max_dups=3) for _ in range(3)]
    assert [fm.duplicate for fm in more] == [True, True, False]


def test_model_holds_on_repeat_and_uses_its_time_next():
    tune = dict(gm.DEFAULT_TUNING, fade_s=0.0, smooth_s=0.0, max_rate=1e9)
    m1 = gm.MotionModel(dict(tune), enabled=True)
    m2 = gm.MotionModel(dict(tune), enabled=True)
    pan = gm.FrameMotion(dx=-0.01, trusted=True)
    for _ in range(10):                       # 30 fps game in a 60 Hz feed
        m1.update(gm.FrameMotion(duplicate=True), DT)
        y1 = m1.update(pan, DT).yaw
        y2 = m2.update(pan, 2 * DT).yaw       # the same motion at a true 30 fps
    assert y1 == pytest.approx(y2)


# ---------------------------------------------------------------- car body
def car_scene(img, zoom, car_y):
    """World seen from a chase cam moving forward (zoom), with a textured car
    patch fixed in the car box at height car_y."""
    f = view(img, 800, 450, zoom=zoom)
    car = (np.random.default_rng(7).random((40, 70)) * 255).astype(np.uint8)
    car = cv2.GaussianBlur(car, (0, 0), 1.5)
    x0 = W // 2 - 35
    f[car_y:car_y + 40, x0:x0 + 70] = car
    return f


def test_car_body_tracker_follows_the_car_not_the_road():
    img = world()
    est, trk = gm.FlowEstimator(), gm.CarBodyTracker()
    zooms = [1.0 + 0.02 * i for i in range(6)]
    ys = [110, 110, 110, 110, 104, 104]           # car jumps 6 px up on frame 5
    bms = []
    for z, y in zip(zooms, ys):
        fm = est.step(car_scene(img, z, y), 0.25, 0.4)
        bms.append(trk.step(est, fm))
    assert all(bm.ok for bm in bms[1:])
    assert abs(bms[2].dy) < 0.01                  # car still while the road streams past
    assert bms[4].dy == pytest.approx(-6 / H, abs=0.01)


def _drive(model, bms, fm=None):
    fm = fm or gm.FrameMotion(log_scale=0.02, trusted=True)   # moving forward
    return [gm.Telemetry(**model.update(fm, 1 / 30, bm).__dict__) for bm in bms]


def test_car_jolt_up_gives_heave_kick_and_impact():
    m = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.0), enabled=True)
    still = gm.BodyMotion(points=60, ok=True)
    jump = gm.BodyMotion(dy=-0.06, points=60, ok=True)     # car shoots up on screen
    tels = _drive(m, [still] * 30 + [jump] + [still] * 5)
    assert max(t.heave for t in tels[30:]) > 0.5
    assert max(t.impact for t in tels[30:]) > 0.2
    assert tels[-1].impact < max(t.impact for t in tels[30:])   # decays


def test_side_hit_kicks_sway_away_from_the_hit():
    m = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.0), enabled=True)
    still = gm.BodyMotion(points=60, ok=True)
    shove = gm.BodyMotion(dx=0.06, points=60, ok=True)     # car shoved right
    tels = _drive(m, [still] * 30 + [shove] + [still] * 3)
    assert min(t.sway for t in tels[30:]) < -0.3          # you're thrown left


def test_no_body_motion_or_kicks_when_parked():
    m = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.0), enabled=True)
    parked = gm.FrameMotion(trusted=True)                  # world not moving
    swing = [gm.BodyMotion(dy=0.05 * (-1) ** i, dx=0.05, points=60, ok=True) for i in range(20)]
    tels = _drive(m, swing, parked)                        # camera turned around the car
    assert max(abs(t.heave) for t in tels) < 0.05
    assert max(t.impact for t in tels) == 0.0


def test_bumpy_road_raises_rough():
    def rough(amp):
        m = gm.MotionModel(dict(gm.DEFAULT_TUNING, fade_s=0.0), enabled=True)
        bms = [gm.BodyMotion(dy=amp * (-1) ** i, points=60, ok=True) for i in range(60)]
        return _drive(m, bms)[-1].rough
    assert rough(0.0) == 0.0
    assert rough(0.004) > 2 * rough(0.001)


def test_json_packet_carries_rough_and_impact():
    d = gm.Telemetry(rough=0.5, impact=0.25).as_dict()
    assert d["rough"] == 0.5 and d["impact"] == 0.25


@pytest.mark.parametrize("src,want", [
    ("screen", (1, None)), ("screen:2", (2, None)),
    ("screen:1:10,20,1280,720", (1, (10, 20, 1280, 720))),
    ("0", None), ("clip.mp4", None), ("screen:1:0,0,10,10", None), ("screen:x", None),
])
def test_parse_screen_source(src, want):
    assert gm.parse_screen_source(src) == want


def test_screen_source_grabs_a_frame():
    pytest.importorskip("mss")
    cap, is_file = gm.open_source("screen:1:0,0,320,180", 0, 0, 0)
    ok, frame = cap.read()
    cap.release()
    assert ok and not is_file and frame.shape == (180, 320, 3) and frame.flags["C_CONTIGUOUS"]


# ---------------------------------------------------------------- PC names (IP changes)
def _fake_getaddrinfo(table):
    def gai(name, *a, **k):
        if name not in table:
            raise OSError("not found")
        return [(2, 2, 17, "", (ip, 0)) for ip in table[name]]
    return gai


def test_resolve_prefers_home_lan_and_skips_unsafe(monkeypatch):
    monkeypatch.setattr(gm.socket, "getaddrinfo", _fake_getaddrinfo({
        "sim": ["169.254.3.4", "100.101.1.2", "8.8.8.8", "10.0.0.5", "192.168.50.20"],
        "vpn-only": ["100.101.1.2", "169.254.1.1", "1.1.1.1"],
        "me": ["127.0.0.1"],
    }))
    assert gm.resolve_lan_ipv4("sim") == "192.168.50.20"
    assert gm.resolve_lan_ipv4("vpn-only") is None  # never sends rig data off the LAN
    assert gm.resolve_lan_ipv4("me") == "127.0.0.1"
    assert gm.resolve_lan_ipv4("missing") is None


def test_peer_follows_a_changed_address_and_keeps_last_good():
    answers = ["192.168.50.10", None, "192.168.50.20"]
    p = gm.PeerAddress("SIM-PC", resolver=lambda n: answers.pop(0), background=False)
    assert p.ip is None
    assert p.refresh() == "192.168.50.10"
    assert p.refresh() == "192.168.50.10"  # lookup failed: keep the last good one
    assert p.refresh() == "192.168.50.20"


def test_fixed_ip_peer_never_looks_up():
    p = gm.PeerAddress("10.0.0.2", resolver=lambda n: pytest.fail("looked up"), background=False)
    assert p.ip == "10.0.0.2" and p.refresh() == "10.0.0.2"


def test_link_by_name_only_accepts_the_current_address():
    answers = ["192.168.50.10", "192.168.50.20"]
    peer = gm.PeerAddress("SIM-PC", resolver=lambda n: answers.pop(0), background=False)
    l = gm.ControlLink(0, peer, sock=_NoSock())
    pkt = b'{"cmd": "driving_mode", "on": true, "seq": 1}'
    assert not l.handle(pkt, ("192.168.50.10", 1), 1.0)  # name not found yet: accept nothing
    peer.refresh()
    assert l.handle(pkt, ("192.168.50.10", 1), 1.0)
    peer.refresh()
    assert not l.handle(pkt, ("192.168.50.10", 1), 2.0)  # old address no longer trusted
    assert l.handle(pkt, ("192.168.50.20", 1), 2.0)


def test_senders_wait_for_the_name_then_follow_it():
    answers = ["192.168.50.10", "192.168.50.20"]
    peer = gm.PeerAddress("SIM-PC", resolver=lambda n: answers.pop(0), background=False)
    s = gm.SimHubSender("SIM-PC", dict(gm.DEFAULT_TUNING), sock=_CaptureSock(), peer=peer)
    s.send(gm.Telemetry(), False)
    assert s.sock.sent == []
    peer.refresh()
    s.send(gm.Telemetry(), False)
    peer.refresh()
    s.send(gm.Telemetry(), False)
    assert [a for _, a in s.sock.sent] == [("192.168.50.10", 20800), ("192.168.50.20", 20800)]


def test_bare_name_falls_back_to_dot_local(monkeypatch):
    monkeypatch.setattr(gm.socket, "getaddrinfo", _fake_getaddrinfo({"SIM-PC.local": ["192.168.50.20"]}))
    assert gm.resolve_lan_ipv4("SIM-PC") == "192.168.50.20"
    assert gm.resolve_lan_ipv4("SIM-PC.lan") is None  # dotted names aren't guessed at
