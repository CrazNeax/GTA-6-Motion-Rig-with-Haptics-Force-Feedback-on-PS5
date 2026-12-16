import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gta_launcher", ROOT / "launcher" / "gta_launcher.py")
gl = importlib.util.module_from_spec(spec)
sys.modules["gta_launcher"] = gl
spec.loader.exec_module(gl)


def test_motion_command_uses_sim_ip_everywhere():
    cmd = gl.build_command("motion", {"sim_ip": " 10.0.0.2 ", "source": "0", "autostart": True})
    assert "--stop-on-stdin" in cmd
    assert cmd[cmd.index("--udp") + 1] == "10.0.0.2:20801"
    assert cmd[cmd.index("--simhub") + 1] == "10.0.0.2"
    assert cmd[cmd.index("--control-from") + 1] == "10.0.0.2"
    assert cmd[cmd.index("--control-port") + 1] == "20802"


@pytest.mark.parametrize("ip", ["", "10.0.0", "999.1.1.1", "1.2.3.4; calc", "::1", "-pc", "--udp",
                                "pc name", "pc.local.", "a" * 64, "pc/../x", "pc;calc"])
def test_motion_command_rejects_bad_ip(ip):
    with pytest.raises(ValueError):
        gl.build_command("motion", {"sim_ip": ip, "source": "0", "autostart": True})


def test_motion_command_rejects_non_numeric_source():
    with pytest.raises(ValueError):
        gl.build_command("motion", {"sim_ip": "10.0.0.2", "source": "C:/x.mp4", "autostart": True})


def test_bridge_command():
    cmd = gl.build_command("bridge", gl.DEFAULTS["bridge"])
    assert cmd[-2].endswith("gta_wheel_bridge.py") and cmd[-1] == "--stop-on-stdin"


def test_parse_motion_lines():
    u, show = gl.parse_line("motion", "[stats] 59.9 fps | processing avg 1.7 ms\n")
    assert u == {"Performance": "59.9 fps"} and not show
    u, show = gl.parse_line("motion", "Wheel bridge connected.\n")
    assert u["Wheel bridge"][0] == "ok" and show
    u, _ = gl.parse_line("motion", "Lost contact with the wheel bridge: motion OFF (fail-safe).")
    assert u["Wheel bridge"][0] == "bad" and u["Driving mode"] == ("idle", "OFF")
    assert gl.parse_line("motion", "Driving mode ON (from wheel)")[0]["Driving mode"] == ("ok", "ON")
    assert gl.parse_line("motion", "Could not open source '0'.")[0]["Capture"][0] == "bad"


def test_parse_bridge_status_line():
    line = "[DRIVE ON ] steer +0.12 thr 0.50 brk 0.00 hb 0.00 btn -              telemetry ok   spd 0.40 "
    u, show = gl.parse_line("bridge", line)
    assert not show
    assert u["Driving mode"] == ("ok", "ON")
    assert u["Motion link"][0] == "ok"
    assert u["Inputs"].startswith("steer +0.12")
    u, _ = gl.parse_line("bridge", line.replace("ON ]", "off]").replace("telemetry ok", "telemetry none"))
    assert u["Driving mode"] == ("idle", "OFF") and u["Motion link"][0] == "bad"


def test_settings_roundtrip_ignores_junk(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"motion": {"sim_ip": "10.0.0.5", "source": 3, "evil": "x"}}))
    s = gl.load_settings("motion", p)
    assert s["sim_ip"] == "10.0.0.5"
    assert s["source"] == "0"          # wrong type ignored
    assert "evil" not in s
    s["autostart"] = False
    gl.save_settings("motion", s, p)
    assert gl.load_settings("motion", p)["autostart"] is False


def test_settings_survive_corrupt_file(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json")
    assert gl.load_settings("motion", p)["sim_ip"] == gl.DEFAULTS["motion"]["sim_ip"]


def _clip(path, frames=600):
    import cv2
    w, h = 320, 180
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 60, (w, h))
    rng = np.random.default_rng(1)
    base = (rng.random((h * 2, w * 2)) * 255).astype(np.uint8)
    for i in range(frames):
        g = base[i % h: i % h + h, :w]
        vw.write(cv2.cvtColor(g, cv2.COLOR_GRAY2BGR))
    vw.release()


@pytest.mark.parametrize("how", ["stop", "eof"])
def test_motion_script_stops_cleanly_from_stdin(tmp_path, how):
    clip = tmp_path / "c.avi"
    _clip(clip)
    p = subprocess.Popen([sys.executable, "-u", str(ROOT / "scripts" / "gta_motion.py"), "--source", str(clip),
                          "--dry-run", "--realtime", "--stop-on-stdin"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    first = p.stdout.readline()
    assert "open" in first
    if how == "stop":
        p.stdin.write("stop\n")
        p.stdin.flush()
    p.stdin.close()
    out, _ = p.communicate(timeout=10)
    assert p.returncode == 0
    assert "Stopping." in out
    assert "End of file" not in out   # stopped by us, not by the clip running out


@pytest.mark.parametrize("src", ["screen", "screen:2", "screen:1:0,0,1920,1080", "SCREEN:1"])
def test_screen_sources_allowed(src):
    cmd = gl.build_command("motion", {"sim_ip": "127.0.0.1", "source": src, "autostart": True})
    assert cmd[cmd.index("--source") + 1] == src


@pytest.mark.parametrize("src", ["screen:", "screen:1:0,0", "screen;calc", "screen:1:a,b,c,d", "scr"])
def test_bad_screen_sources_refused(src):
    with pytest.raises(ValueError):
        gl.build_command("motion", {"sim_ip": "127.0.0.1", "source": src, "autostart": True})


def test_one_pc_default_is_localhost():
    assert gl.DEFAULTS["motion"]["sim_ip"] == "127.0.0.1"


def test_filming_profiles_add_tuning_and_are_valid(tmp_path):
    for f in (gl.FILMING).glob("*.json"):
        path, desc = gl.load_profile(f.stem)
        assert desc
        cmd = gl.build_command("motion", {"sim_ip": "127.0.0.1", "source": "0", "autostart": True}, path)
        assert cmd[cmd.index("--tuning") + 1] == str(path)


@pytest.mark.parametrize("name", ["../x", "a/b", "A", "", "x" * 41, "first_motion.json"])
def test_bad_profile_names_refused(name):
    with pytest.raises(ValueError):
        gl.load_profile(name)


def test_missing_or_bad_profile_refused(tmp_path):
    (tmp_path / "bad.json").write_text("[1, 2]", encoding="utf-8")
    for name in ("nope", "bad"):
        with pytest.raises(ValueError):
            gl.load_profile(name, tmp_path)


def test_profiles_only_for_motion(tmp_path):
    with pytest.raises(ValueError):
        gl.build_command("bridge", {}, tmp_path / "x.json")


@pytest.mark.parametrize("name", ["SIM-PC", "sim-pc.local", "MY-GAMING-PC", "rig1"])
def test_motion_command_accepts_pc_name(name):
    cmd = gl.build_command("motion", {"sim_ip": f" {name} ", "source": "0", "autostart": True})
    assert cmd[cmd.index("--udp") + 1] == f"{name}:20801"
    assert cmd[cmd.index("--simhub") + 1] == name
    assert cmd[cmd.index("--control-from") + 1] == name


def test_cant_find_name_shows_in_status():
    u, _ = gl.parse_line("motion", "Can't find SIM-PC on the network yet (is it on? same network?). Retrying.")
    assert u["Wheel bridge"][0] == "bad"
