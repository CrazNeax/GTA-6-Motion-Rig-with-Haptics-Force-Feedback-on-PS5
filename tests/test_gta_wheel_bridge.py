"""Logic tests for scripts/gta_wheel_bridge.py (no SDL / ViGEm needed)."""
import importlib.util
import json
import pathlib
import sys
import time

import pytest

_spec = importlib.util.spec_from_file_location(
    "gta_wheel_bridge", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "gta_wheel_bridge.py")
wb = importlib.util.module_from_spec(_spec)
sys.modules["gta_wheel_bridge"] = wb
_spec.loader.exec_module(wb)

SCFG = dict(wb.DEFAULT_CONFIG["steering"])
CAL = {"left": -30000, "centre": 0, "right": 30000}
CAL_INV = {"left": 30000, "centre": 100, "right": -30000}


def test_steering_centre_and_ends():
    assert wb.steering_to_stick(0, CAL, SCFG) == 0.0
    assert wb.steering_to_stick(30000, CAL, SCFG) == pytest.approx(1.0)
    assert wb.steering_to_stick(-30000, CAL, SCFG) == pytest.approx(-1.0)
    assert wb.steering_to_stick(40000, CAL, SCFG) == pytest.approx(1.0)  # past calibrated lock clamps


def test_steering_inverted_axis():
    assert wb.steering_to_stick(-30000, CAL_INV, SCFG) == pytest.approx(1.0)
    assert wb.steering_to_stick(30000, CAL_INV, SCFG) == pytest.approx(-1.0)


def test_small_input_clears_gta_deadzone_and_is_monotonic():
    small = wb.steering_to_stick(1500, CAL, SCFG)  # 5% of lock
    assert small >= SCFG["deadzone_comp"]
    vals = [wb.steering_to_stick(r, CAL, SCFG) for r in range(0, 30001, 1000)]
    assert vals == sorted(vals)


def test_sensitivity_reaches_full_lock_sooner():
    fast = dict(SCFG, sensitivity=1.3)
    half = 15000  # half of CAL's lock
    assert abs(wb.steering_to_stick(half, CAL, fast)) > abs(wb.steering_to_stick(half, CAL, SCFG))
    assert wb.steering_to_stick(int(30000 * 0.78), CAL, fast) == pytest.approx(1.0)
    assert wb.steering_to_stick(-30000, CAL, fast) == pytest.approx(-1.0)
    assert wb.steering_to_stick(0, CAL, fast) == 0.0


def test_sensitivity_does_not_shrink_the_centre_deadzone():
    cfg = dict(SCFG, inner_deadzone=0.03, sensitivity=1.3)
    assert wb.steering_to_stick(int(30000 * 0.028), CAL, cfg) == 0.0   # resting drift stays straight
    assert wb.steering_to_stick(int(30000 * 0.04), CAL, cfg) > 0.0


def test_missing_sensitivity_defaults_to_one():
    old = {k: v for k, v in SCFG.items() if k != "sensitivity"}
    assert wb.steering_to_stick(15000, CAL, old) == wb.steering_to_stick(15000, CAL, dict(old, sensitivity=1.0))


SPEED_CFG = dict(SCFG, sensitivity=1.3, sensitivity_fast=1.8, slow_speed=0.15,
                 fast_speed=0.8, speed_smooth_s=0.6)


def _settle(ss, speed, seconds=5.0, step=0.01, start=0.0):
    t = start
    while t < start + seconds:
        t += step
        ss.update(speed, t, t)  # telemetry fresh every step
    return ss.value(), t


def test_speed_sensitivity_slow_and_fast_ends():
    ss = wb.SpeedSensitivity(SPEED_CFG)
    assert ss.enabled
    assert _settle(ss, 0.0)[0] == pytest.approx(1.3)
    assert _settle(wb.SpeedSensitivity(SPEED_CFG), 0.8)[0] == pytest.approx(1.8, abs=1e-3)
    assert _settle(wb.SpeedSensitivity(SPEED_CFG), 2.5)[0] == pytest.approx(1.8)  # clamped above fast


def test_speed_sensitivity_is_monotonic_in_between():
    vals = [_settle(wb.SpeedSensitivity(SPEED_CFG), s)[0] for s in (0.1, 0.3, 0.5, 0.7, 0.9)]
    assert vals == sorted(vals) and 1.3 <= vals[0] < vals[-1] <= 1.8


def test_speed_sensitivity_is_smoothed_not_instant():
    ss = wb.SpeedSensitivity(SPEED_CFG)
    ss.update(0.0, 0.0, 0.0)
    jumped = ss.update(1.0, 0.05, 0.05)  # 50 ms after a sudden speed jump
    assert jumped < 1.35


def test_speed_sensitivity_falls_back_without_telemetry():
    ss = wb.SpeedSensitivity(SPEED_CFG, timeout_s=0.5)
    _, t = _settle(ss, 1.0)
    assert ss.value() > 1.75
    last_rx = t
    for _ in range(500):  # 5 s of no packets
        t += 0.01
        ss.update(1.0, last_rx, t)
    assert ss.value() == pytest.approx(1.3, abs=0.01)


def test_speed_sensitivity_off_by_default():
    ss = wb.SpeedSensitivity(dict(SCFG, sensitivity=1.3))
    assert not ss.enabled
    assert _settle(ss, 1.0)[0] == pytest.approx(1.3)


def test_steering_sensitivity_override_argument():
    assert abs(wb.steering_to_stick(9000, CAL, SCFG, 1.8)) > abs(wb.steering_to_stick(9000, CAL, SCFG, 1.3))
    assert wb.steering_to_stick(9000, CAL, SCFG, None) == wb.steering_to_stick(9000, CAL, SCFG)


class _FakeSdlHaptic:
    def __init__(self):
        self.updates = []

    def SDL_HapticUpdateEffect(self, h, eid, e):
        self.updates.append(eid)


def _fake_haptics():
    hap = wb.Haptics.__new__(wb.Haptics)
    hap.s, hap.h = _FakeSdlHaptic(), object()
    hap.ids = {"spring": 0, "damper": 1, "rumble": 2, "constant": 3}

    class E:  # minimal stand-in for SDL_HapticEffect
        def __init__(self):
            self.condition = type("C", (), {"right_coeff": [0], "left_coeff": [0]})()
            self.periodic = type("P", (), {"magnitude": 0})()
            self.constant = type("K", (), {"level": 0})()

    hap.effects = {k: E() for k in hap.ids}
    return hap


def test_haptics_only_sends_changed_effects():
    hap = _fake_haptics()
    hap.apply(wb.FfbOut(spring=0.2, damper=0.1))
    assert len(hap.s.updates) == 4          # first call sends everything
    hap.apply(wb.FfbOut(spring=0.2, damper=0.1))
    assert len(hap.s.updates) == 4          # identical: nothing sent
    hap.apply(wb.FfbOut(spring=0.3, damper=0.1))
    assert hap.s.updates[-1] == 0 and len(hap.s.updates) == 5  # only the spring
    assert hap.effects["spring"].condition.left_coeff[0] == int(0.3 * 32767)


def test_ffb_worker_applies_latest_without_blocking():
    hap = _fake_haptics()
    hap.close = lambda: None
    w = wb.FfbWorker(hap, rate_hz=200)
    w.submit(wb.FfbOut(spring=0.5))
    time.sleep(0.05)
    w.close()
    assert hap.effects["spring"].condition.left_coeff[0] == 0  # close() parks the wheel
    assert 0 in hap.s.updates


def test_pedals_both_directions_and_deadzone():
    assert wb.pedal(-32768, {"rest": -32768, "full": 32767}, 0.03) == 0.0
    assert wb.pedal(32767, {"rest": -32768, "full": 32767}, 0.03) == pytest.approx(1.0)
    assert wb.pedal(32767, {"rest": 32767, "full": -32768}, 0.03) == 0.0  # inverted pedal at rest
    assert wb.pedal(-31000, {"rest": -32768, "full": 32767}, 0.03) == 0.0  # 2.7% travel: inside deadzone
    assert wb.pedal(-29000, {"rest": -32768, "full": 32767}, 0.03) > 0.0   # 5.7% travel: registers


def test_handbrake_hysteresis():
    h = wb.Hysteresis(0.3, 0.2)
    assert [h(v) for v in (0.1, 0.31, 0.25, 0.21, 0.19, 0.25)] == [False, True, True, True, False, False]


class FakeSock:
    def setblocking(self, _):
        pass


def rx(allowed=""):
    return wb.TelemetryReceiver(0, allowed, sock=FakeSock())


def test_receiver_accepts_and_clamps():
    r = rx()
    assert r.handle(json.dumps({"speed": 0.5, "sway": 99, "on": True}).encode(), ("10.0.0.2", 1), 5.0)
    assert r.latest.speed == 0.5 and r.latest.sway == 3.0 and r.latest.on


@pytest.mark.parametrize("data", [b"not json", b"[1,2]", b'{"speed": "nan"}',
                                  b'{"speed": Infinity}', b'{"speed": "abc"}', b"x" * 3000])
def test_receiver_rejects_garbage(data):
    r = rx()
    assert not r.handle(data, ("10.0.0.2", 1), 1.0)
    assert r.latest.speed == 0.0


def test_receiver_sender_allowlist():
    r = rx("10.0.0.2")
    assert not r.handle(b'{"speed": 0.9, "on": true}', ("10.0.0.99", 1), 1.0)
    assert r.handle(b'{"speed": 0.9, "on": true}', ("10.0.0.2", 1), 1.0)


def ffb(**over):
    cfg = dict(wb.DEFAULT_CONFIG["ffb"], **over)
    return wb.FfbModel(cfg, started=0.0)


def tel(now, **kw):
    return wb.Telemetry(on=True, received_at=now, **kw)


def test_ffb_heavier_at_speed_and_capped():
    m = ffb()
    slow = m.compute(tel(10, speed=0.0), 10)
    fast = m.compute(tel(10, speed=1.0, sway=1.0), 10)
    assert fast.spring > slow.spring
    cap = wb.DEFAULT_CONFIG["ffb"]["max_strength"]
    for o in (slow, fast):
        assert o.spring <= cap and o.damper <= cap and o.rumble <= cap and abs(o.constant) <= cap


def test_ffb_fades_in():
    m = ffb()
    assert m.compute(tel(0, speed=1), 0.0).spring == 0.0
    assert m.compute(tel(0.5, speed=1), 0.5).spring < m.compute(tel(2, speed=1), 2.0).spring


def test_ffb_stale_telemetry_falls_back_to_base_spring():
    m = ffb()
    stale = m.compute(wb.Telemetry(speed=1.0, heave=1.0, on=True, received_at=1.0), 5.0)
    base = m.compute(tel(5, speed=0.0), 5.0)
    assert stale.spring == pytest.approx(base.spring)
    assert stale.rumble == 0.0 and stale.constant == 0.0


def test_ffb_kick_on_impact_then_expires_and_respects_invert():
    m = ffb()
    hit = m.compute(tel(10, speed=0.5, impact=0.8, sway=0.5), 10.0)
    assert hit.constant < 0  # sway right -> kick left
    assert m.compute(tel(10.5, speed=0.5), 10.5).constant == 0.0
    mi = ffb(invert=True)
    assert mi.compute(tel(10, impact=0.8, sway=0.5), 10.0).constant > 0


def test_ffb_kick_ignores_heave_spikes_by_default():
    m = ffb()
    assert m.compute(tel(10, speed=0.5, heave=1.5, surge=1.5, sway=0.5), 10.0).constant == 0.0
    assert m.compute(tel(11, speed=0.5, impact=0.2, sway=0.5), 11.0).constant == 0.0  # below threshold


def test_ffb_legacy_heave_surge_kick_source():
    m = ffb(kick_source="heave_surge")
    assert m.compute(tel(10, speed=0.5, heave=1.0, sway=0.5), 10.0).constant < 0


def test_ffb_rumble_follows_road_roughness():
    m = ffb()
    smooth = m.compute(tel(10, speed=0.5, rough=0.0), 10.0).rumble
    rough = m.compute(tel(11, speed=0.5, rough=0.8), 11.0).rumble
    assert rough > smooth
    assert m.compute(tel(12, speed=0.5, heave=1.5), 12.0).rumble == pytest.approx(smooth)


def test_receiver_reads_rough_and_impact_clamped():
    r = rx()
    assert r.handle(json.dumps({"speed": 0.5, "rough": 2.0, "impact": -1, "on": True}).encode(),
                    ("10.0.0.2", 1), 5.0)
    assert r.latest.rough == 1.0 and r.latest.impact == 0.0
    assert r.handle(b'{"speed": 0.5, "on": true}', ("10.0.0.2", 1), 6.0)  # older sender: fields default 0
    assert r.latest.rough == 0.0 and r.latest.impact == 0.0


def test_ffb_kick_going_straight_shakes_instead_of_pushing():
    m = ffb()
    hit = m.compute(tel(10, speed=0.5, impact=0.8, sway=0.02), 10.0)
    assert hit.constant == 0.0  # no side to pick: never yank the wheel one way
    assert hit.rumble > m.compute(tel(11, speed=0.5), 11.0).rumble


def test_ffb_spring_smoothing_eases_noisy_telemetry():
    m = ffb(spring_smooth_s=0.3)
    first = m.compute(tel(10, speed=0.0), 10.0).spring
    jump = m.compute(tel(10.02, speed=1.0, sway=1.0), 10.02).spring
    settled = m.compute(tel(12, speed=1.0, sway=1.0), 12.0).spring
    assert first < jump < settled  # moves toward the target, not in one step
    instant = ffb()
    instant.compute(tel(10, speed=0.0), 10.0)
    assert instant.compute(tel(10.02, speed=1.0, sway=1.0), 10.02).spring == pytest.approx(settled)


def test_zero_cap_means_no_force():
    o = ffb(max_strength=0.0).compute(tel(10, speed=1, heave=1, sway=1), 10)
    assert o.spring == o.damper == o.rumble == o.constant == 0.0


# ---------------------------------------------------------------- driving mode
def test_toggle_flips_once_per_press_with_debounce():
    m = wb.DrivingMode()
    seq = [(False, 0.0), (True, 0.1), (True, 0.2), (False, 0.22),   # press + hold -> ON once
           (True, 0.25), (False, 0.27),                             # contact bounce < 0.3 s: ignored
           (True, 1.2), (False, 1.3)]                               # second press -> OFF
    flips = [m.update(p, t) for p, t in seq]
    assert flips == [False, True, False, False, False, False, True, False]
    assert m.on is False


def test_toggle_starts_off_by_default():
    assert wb.DrivingMode().on is False
    assert wb.DEFAULT_CONFIG["driving_mode"]["start_on"] is False


class RecSock:
    def __init__(self):
        self.sent = []

    def sendto(self, data, addr):
        self.sent.append((json.loads(data), addr))


def test_announcer_sends_on_change_and_repeats():
    s = RecSock()
    a = wb.ModeAnnouncer("10.0.0.5", 20802, resend_s=0.5, sock=s)
    assert a.tick(True, 0.0, changed=True)
    assert not a.tick(True, 0.2)          # too soon to repeat
    assert a.tick(True, 0.6)              # periodic repeat
    assert a.tick(False, 0.7, changed=True)  # change goes out immediately
    assert [p["on"] for p, _ in s.sent] == [True, True, False]
    assert all(p["cmd"] == "driving_mode" and addr == ("10.0.0.5", 20802) for p, addr in s.sent)
    assert [p["seq"] for p, _ in s.sent] == [1, 2, 3]


def test_announcer_without_host_is_silent():
    a = wb.ModeAnnouncer("", 20802)
    assert not a.tick(True, 0.0, changed=True)


def test_road_feel_only_in_driving_mode():
    m = ffb()
    t = tel(10, speed=1.0, sway=1.0, heave=1.0)
    off = m.compute(t, 10, driving=False)
    base = ffb().compute(tel(10, speed=0.0), 10)
    assert off.rumble == 0.0 and off.constant == 0.0
    assert off.spring == pytest.approx(base.spring)   # plain centring only
    on = ffb().compute(t, 10, driving=True)
    assert on.rumble > 0 and on.spring > off.spring


def test_confirm_taps_two_for_on_one_for_off_and_capped():
    cap = wb.DEFAULT_CONFIG["ffb"]["max_strength"]

    def taps(on):
        m = ffb()
        m.confirm(10.0, on)
        active = [m.compute(tel(10, speed=0), 10.0 + i / 100, driving=False).rumble > 0 for i in range(40)]
        edges = sum(1 for a, b in zip([False] + active, active) if b and not a)
        return edges, max(m.compute(tel(10), 10.01, driving=False).rumble, 0), active

    on_edges, _, _ = taps(True)
    off_edges, _, off_active = taps(False)
    assert on_edges == 2 and off_edges == 1
    assert sum(off_active) > 10   # OFF tap is the long one
    m = ffb()
    m.confirm(10.0, True)
    assert m.compute(tel(10), 10.01).rumble <= cap
    assert m.compute(tel(10), 10.5).rumble < 0.05  # taps are over


# ---------------------------------------------------------------- Capture PC by name
def _fake_getaddrinfo(ips):
    return lambda name, *a, **k: [(2, 2, 17, "", (ip, 0)) for ip in ips]


@pytest.mark.parametrize("ips, want", [
    (["192.168.50.21"], "192.168.50.21"),
    (["100.101.1.2", "192.168.50.21"], "192.168.50.21"),   # VPN range skipped
    (["169.254.3.4", "10.0.0.9"], "10.0.0.9"),            # link-local skipped
    (["8.8.8.8"], None),                                  # public: never
    (["127.0.0.1"], "127.0.0.1"),                         # this PC only
    (["10.0.0.9", "192.168.50.21"], "192.168.50.21"),       # home router range first
])
def test_resolver_keeps_only_lan_ipv4(monkeypatch, ips, want):
    monkeypatch.setattr(wb.socket, "getaddrinfo", _fake_getaddrinfo(ips))
    assert wb.resolve_lan_ipv4("CAPTURE-PC") == want


def test_resolver_tries_local_when_a_bare_name_fails(monkeypatch):
    asked = []

    def gai(name, *a, **k):
        asked.append(name)
        if name.endswith(".local"):
            return [(2, 2, 17, "", ("192.168.50.21", 0))]
        raise OSError("not found")
    monkeypatch.setattr(wb.socket, "getaddrinfo", gai)
    assert wb.resolve_lan_ipv4("CAPTURE-PC") == "192.168.50.21"
    assert asked == ["CAPTURE-PC", "CAPTURE-PC.local"]


def test_resolver_failure_is_none(monkeypatch):
    def boom(*a, **k):
        raise OSError("no such host")
    monkeypatch.setattr(wb.socket, "getaddrinfo", boom)
    assert wb.resolve_lan_ipv4("NOPE") is None


def peer(answers, host="CAPTURE-PC"):
    seq = iter(answers)
    return wb.PeerAddress(host, resolver=lambda _n: next(seq), background=False)


def test_peer_follows_ip_changes_and_keeps_last_good():
    p = peer(["192.168.50.11", None, "192.168.50.21"])
    assert p.ip is None                      # nothing until the first lookup
    assert p.refresh() == "192.168.50.11"
    assert p.refresh() == "192.168.50.11"     # lookup failed: keep the last good IP
    assert p.refresh() == "192.168.50.21"     # router moved it


def test_peer_fixed_ip_and_bad_names():
    assert wb.PeerAddress("192.168.50.21", background=False).ip == "192.168.50.21"
    bad = wb.PeerAddress("-rf; evil", resolver=lambda n: "192.168.50.99", background=False)
    assert not bad.valid and bad.refresh() is None and bad.ip is None


def test_receiver_by_name_trusts_only_the_current_address():
    p = peer(["192.168.50.11", "192.168.50.21"])
    r = wb.TelemetryReceiver(0, p, sock=FakeSock())
    pkt = b'{"speed": 0.5, "on": true}'
    assert not r.handle(pkt, ("192.168.50.11", 1), 1.0)   # not looked up yet: accept nothing
    p.refresh()
    assert r.handle(pkt, ("192.168.50.11", 1), 2.0)
    p.refresh()                                         # router moved it
    assert not r.handle(pkt, ("192.168.50.11", 1), 3.0)  # old address no longer trusted
    assert r.handle(pkt, ("192.168.50.21", 1), 4.0)


def test_announcer_by_name_waits_then_follows():
    p = peer(["192.168.50.11", "192.168.50.21"])
    s = RecSock()
    a = wb.ModeAnnouncer(p, 20802, resend_s=0.5, sock=s)
    assert not a.tick(True, 0.0, changed=True)   # name not found yet: nothing sent
    p.refresh()
    assert a.tick(True, 1.0, changed=True)
    p.refresh()
    assert a.tick(True, 2.0)
    assert [addr for _, addr in s.sent] == [("192.168.50.11", 20802), ("192.168.50.21", 20802)]


def test_announcer_and_receiver_still_take_plain_strings():
    assert wb.ModeAnnouncer("10.0.0.5", 20802, sock=RecSock()).addr == ("10.0.0.5", 20802)
    assert wb.TelemetryReceiver(0, "", sock=FakeSock()).allowed is None
