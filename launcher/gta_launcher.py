"""One-click launcher window for the GTA 6 motion rig.

    Capture PC:  pythonw launcher/gta_launcher.py motion
    Rig PC:        pythonw launcher/gta_launcher.py bridge

(launcher/make_shortcut.ps1 puts a desktop icon that runs exactly that.)

The window starts the script as a hidden child process and shows its status.
Stop asks the script to finish through its own clean shutdown (driving mode
OFF, FFB released, virtual pad neutral, rig parked): it writes "stop" to the
child's stdin. If this window is closed or crashes, the pipe closes and the
child stops the same way. Only if a child ignores that for 5 s is it killed.
"""
from __future__ import annotations

import ipaddress
import json
import os
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
SETTINGS = Path(__file__).resolve().parent / "launcher_settings.json"
# Filming profiles: motion tuning files that recreate earlier stages of the
# build for videos. Only used when the launcher is opened with a profile name
# (a separate "FILM" desktop icon); the normal icon never touches them.
FILMING = ROOT / "filming"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)

ROLES = {
    "motion": {
        "title": "GTA Motion (Capture PC)",
        "script": "gta_motion.py",
        "rows": ["Capture", "Wheel bridge", "Driving mode", "Performance"],
    },
    "bridge": {
        "title": "GTA Wheel Bridge (Rig PC)",
        "script": "gta_wheel_bridge.py",
        "rows": ["Bridge", "Driving mode", "Motion link", "Inputs"],
    },
}

CHIAKI_GUESSES = [
    r"%ProgramFiles%\chiaki-ng\chiaki.exe",
    r"%LOCALAPPDATA%\Programs\chiaki-ng\chiaki.exe",
    r"%ProgramFiles(x86)%\chiaki-ng\chiaki.exe",
]
SIMHUB_GUESSES = [
    r"%ProgramFiles(x86)%\SimHub\SimHubWPF.exe",
    r"%ProgramFiles%\SimHub\SimHubWPF.exe",
]


def _first_existing(paths: list[str]) -> str:
    for p in paths:
        q = os.path.expandvars(p)
        if os.path.isfile(q):
            return q
    return ""


DEFAULTS = {
    # sim_ip 127.0.0.1 = everything on one PC; set the Rig PC's IP for a two-PC setup.
    "motion": {"sim_ip": "127.0.0.1", "source": "0", "autostart": True},
    "bridge": {"autostart": True, "open_simhub": True, "open_chiaki": True,
               "simhub_path": "", "chiaki_path": ""},
}


# ------------------------------------------------------------ pure helpers
def load_settings(role: str, path: Path = SETTINGS) -> dict:
    s = dict(DEFAULTS[role])
    try:
        saved = json.loads(path.read_text(encoding="utf-8")).get(role, {})
        s.update({k: v for k, v in saved.items() if k in s and isinstance(v, type(s[k]))})
    except (OSError, ValueError, AttributeError):
        pass
    if role == "bridge":
        s["simhub_path"] = s["simhub_path"] or _first_existing(SIMHUB_GUESSES)
        s["chiaki_path"] = s["chiaki_path"] or _first_existing(CHIAKI_GUESSES)
    return s


def save_settings(role: str, s: dict, path: Path = SETTINGS) -> None:
    try:
        allv = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(allv, dict):
            allv = {}
    except (OSError, ValueError):
        allv = {}
    allv[role] = s
    path.write_text(json.dumps(allv, indent=2), encoding="utf-8")


def valid_ipv4(text: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(text.strip()), ipaddress.IPv4Address)
    except ValueError:
        return False


def valid_host(text: str) -> bool:
    """An IPv4 address, or a PC name like SIM-PC / sim-pc.local (letters,
    digits and hyphens per label, no leading hyphen, so it can't be read as
    a command-line option). Digits-and-dots must be a real IPv4."""
    t = text.strip()
    if re.fullmatch(r"[\d.]+", t):
        return valid_ipv4(t)
    if len(t) > 253:
        return False
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    return re.fullmatch(rf"{label}(?:\.{label})*", t) is not None


def child_python() -> str:
    """python.exe next to us (the shortcut runs pythonw.exe, which has no console)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        return str(exe.with_name("python.exe"))
    return str(exe)


def _screen_source_ok(src: str) -> bool:
    """screen, screen:N or screen:N:x,y,w,h (digits only: no shell or path tricks)."""
    return re.fullmatch(r"screen(:\d{1,2}(:\d{1,5},\d{1,5},\d{1,5},\d{1,5})?)?", src.lower()) is not None


def load_profile(name: str, folder: Path = FILMING) -> tuple[Path, str]:
    """A filming profile's tuning file and its description. Names are
    lowercase letters, digits and _ only, so they can't point outside folder."""
    if not re.fullmatch(r"[a-z0-9_]{1,40}", name):
        raise ValueError(f"Bad profile name {name!r}.")
    path = folder / f"{name}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"Can't read filming profile {path.name}: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"Filming profile {path.name} isn't a JSON object.")
    return path, str(data.get("_description", ""))


def build_command(role: str, s: dict, tuning: Path | None = None) -> list[str]:
    script = str(SCRIPTS / ROLES[role]["script"])
    cmd = [child_python(), "-u", script, "--stop-on-stdin"]
    if tuning is not None:
        if role != "motion":
            raise ValueError("Filming profiles only apply to the motion app.")
        cmd += ["--tuning", str(tuning)]
    if role == "motion":
        ip = s["sim_ip"].strip()
        if not valid_host(ip):
            raise ValueError(f"Rig PC {ip!r} isn't a valid IPv4 address or PC name.")
        src = s["source"].strip()
        if not (src.isdigit() or _screen_source_ok(src)):
            raise ValueError("Capture source must be a device number (a capture card or OBS "
                             "Virtual Camera) or screen / screen:2 / screen:1:x,y,w,h.")
        cmd += ["--source", src, "--udp", f"{ip}:20801", "--simhub", ip,
                "--control-port", "20802", "--control-from", ip]
    return cmd


def parse_line(role: str, line: str) -> tuple[dict, bool]:
    """Turn one output line into status-row updates. Returns (updates, show_in_log)."""
    t = line.strip()
    u: dict = {}
    if not t:
        return u, False
    if role == "motion":
        if t.startswith("[stats]"):
            u["Performance"] = t[len("[stats]"):].split("|")[0].strip()
            return u, False
        if t.startswith("Source ") and " open" in t:
            u["Capture"] = ("ok", "capturing")
        elif t.startswith("Could not open source"):
            u["Capture"] = ("bad", "can't open the capture source")
        elif t.startswith("Can't find ") and "on the network" in t:
            u["Wheel bridge"] = ("bad", "can't find the Rig PC by name")
        elif t.startswith("Wheel bridge connected"):
            u["Wheel bridge"] = ("ok", "connected")
        elif t.startswith("Lost contact with the wheel bridge"):
            u["Wheel bridge"] = ("bad", "lost: motion OFF (fail-safe)")
            u["Driving mode"] = ("idle", "OFF")
        elif t.startswith("Driving mode ON"):
            u["Driving mode"] = ("ok", "ON")
        elif t.startswith("Driving mode OFF"):
            u["Driving mode"] = ("idle", "OFF")
    else:
        if t.startswith("[DRIVE"):
            on = t.startswith("[DRIVE ON")
            u["Driving mode"] = ("ok", "ON") if on else ("idle", "OFF")
            if "telemetry ok" in t:
                u["Motion link"] = ("ok", "receiving motion data")
            elif "telemetry none" in t:
                u["Motion link"] = ("bad", "no motion data yet")
            body = t.split("]", 1)[1] if "]" in t else t
            u["Inputs"] = body.split(" telemetry")[0].strip()
            return u, False
        if t.startswith("Bridge running"):
            u["Bridge"] = ("ok", "running")
        elif t.startswith("Driving mode ON"):
            u["Driving mode"] = ("ok", "ON")
        elif t.startswith("Driving mode OFF"):
            u["Driving mode"] = ("idle", "OFF")
        elif "Run --setup first" in t:
            u["Bridge"] = ("bad", "wheel not set up: click Wheel setup")
    return u, True


def is_running(exe_name: str) -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, creationflags=NO_WINDOW, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return exe_name.lower() in out.lower()


# ------------------------------------------------------------ the window
class App:
    COLORS = {"ok": "#2e9e4f", "bad": "#c0392b", "idle": "#888888", "": "#888888"}

    def __init__(self, role: str, profile: str | None = None) -> None:
        import tkinter as tk
        from tkinter import scrolledtext
        self.tk = tk
        self.role = role
        self.profile = profile
        self.tuning, desc = load_profile(profile) if profile else (None, "")
        self.cfg = load_settings(role)
        self.proc: subprocess.Popen | None = None
        self.lines: "queue.Queue[str | None]" = queue.Queue()

        self.root = root = tk.Tk()
        title = ROLES[role]["title"] + (f"  [FILMING: {profile}]" if profile else "")
        root.title(title)
        root.geometry("640x560")
        root.minsize(520, 420)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        tk.Label(root, text=ROLES[role]["title"], font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        if profile:
            tk.Label(root, text=f"FILMING PROFILE: {profile}. Not your normal setup.\n{desc}",
                     bg="#c0392b", fg="white", font=("Segoe UI", 10, "bold"), justify="left",
                     wraplength=600, anchor="w").pack(fill="x", padx=12, pady=(0, 6))

        top = tk.Frame(root)
        top.pack(fill="x", padx=12)
        self.btn = tk.Button(top, text="START", width=14, font=("Segoe UI", 13, "bold"),
                             bg="#2e9e4f", fg="white", activebackground="#27863f", command=self.toggle)
        self.btn.pack(side="left")
        if role == "bridge":
            self.extra = [
                tk.Button(top, text="Wheel setup…", command=lambda: self.console("--setup")),
                tk.Button(top, text="Pick driving-mode button…", command=lambda: self.console("--set-toggle")),
                tk.Button(top, text="FFB test…", command=lambda: self.console("--ffb-test")),
            ]
            for b in self.extra:
                b.pack(side="left", padx=(8, 0))

        stat = tk.LabelFrame(root, text="Status")
        stat.pack(fill="x", padx=12, pady=8)
        self.rows: dict[str, tk.Label] = {}
        for i, name in enumerate(ROLES[role]["rows"]):
            tk.Label(stat, text=name + ":", width=14, anchor="w").grid(row=i, column=0, sticky="w", padx=6)
            lab = tk.Label(stat, text="–", anchor="w", fg=self.COLORS[""], font=("Segoe UI", 10, "bold"))
            lab.grid(row=i, column=1, sticky="w")
            self.rows[name] = lab

        sett = tk.LabelFrame(root, text="Settings")
        sett.pack(fill="x", padx=12)
        self.vars: dict = {}
        if role == "motion":
            self._entry(sett, 0, "Rig PC IP or name (127.0.0.1 = this PC)", "sim_ip")
            self._entry(sett, 1, "Capture source (0, 1… or screen)", "source", width=22)
        else:
            self._path(sett, 0, "SimHub", "simhub_path", "open_simhub")
            self._path(sett, 1, "chiaki-ng", "chiaki_path", "open_chiaki")
        self.vars["autostart"] = v = tk.BooleanVar(value=self.cfg["autostart"])
        tk.Checkbutton(sett, text="Start automatically when this window opens", variable=v,
                       command=self.save).grid(row=5, column=0, columnspan=4, sticky="w", padx=4)

        self.log = scrolledtext.ScrolledText(root, height=10, state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, padx=12, pady=(8, 12))

        self.set_idle()
        root.after(50, self.pump)
        if self.cfg["autostart"]:
            root.after(300, self.start)

    # --- settings widgets
    def _entry(self, parent, row, label, key, width=18):
        tk = self.tk
        tk.Label(parent, text=label, width=14, anchor="w").grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.vars[key] = v = tk.StringVar(value=self.cfg[key])
        tk.Entry(parent, textvariable=v, width=width).grid(row=row, column=1, sticky="w")

    def _path(self, parent, row, label, key, open_key):
        tk = self.tk
        from tkinter import filedialog
        self.vars[open_key] = ov = tk.BooleanVar(value=self.cfg[open_key])
        tk.Checkbutton(parent, text=f"Open {label}", variable=ov, width=14, anchor="w",
                       command=self.save).grid(row=row, column=0, sticky="w", padx=4)
        self.vars[key] = v = tk.StringVar(value=self.cfg[key])
        tk.Entry(parent, textvariable=v, width=48).grid(row=row, column=1, sticky="we")

        def browse():
            p = filedialog.askopenfilename(title=f"Find {label}", filetypes=[("Programs", "*.exe")])
            if p:
                v.set(os.path.normpath(p))
                self.save()
        tk.Button(parent, text="Browse…", command=browse).grid(row=row, column=2, padx=4)

    def save(self) -> None:
        for k, v in self.vars.items():
            self.cfg[k] = v.get()
        try:
            save_settings(self.role, self.cfg)
        except OSError as e:
            self.write(f"Couldn't save settings: {e}")

    # --- status / log
    def set_row(self, name: str, val) -> None:
        state, text = val if isinstance(val, tuple) else ("", val)
        self.rows[name].config(text=text, fg=self.COLORS.get(state, "#000"))

    def set_idle(self) -> None:
        for name in self.rows:
            self.set_row(name, ("idle", "–"))
        self.btn.config(text="START", bg="#2e9e4f", activebackground="#27863f", state="normal")
        for b in getattr(self, "extra", []):
            b.config(state="normal")

    def write(self, text: str) -> None:
        self.log.config(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        n = int(self.log.index("end-1c").split(".")[0])
        if n > 2000:
            self.log.delete("1.0", f"{n - 2000}.0")
        self.log.see("end")
        self.log.config(state="disabled")

    # --- process control
    def toggle(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        self.save()
        try:
            cmd = build_command(self.role, self.cfg, self.tuning)
        except ValueError as e:
            self.write(str(e))
            return
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        try:
            self.proc = subprocess.Popen(cmd, cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                         errors="replace", bufsize=1, env=env, creationflags=NO_WINDOW)
        except OSError as e:
            self.write(f"Couldn't start: {e}")
            return
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self.write("Started.")
        self.btn.config(text="STOP", bg="#c0392b", activebackground="#a93226")
        for b in getattr(self, "extra", []):
            b.config(state="disabled")
        if self.role == "bridge":
            self.set_row("Bridge", ("idle", "starting…"))
            # chiaki-ng after the virtual pad exists, so it picks it up
            self.root.after(1500, self.open_apps)
        else:
            self.set_row("Capture", ("idle", "opening…"))
            self.set_row("Wheel bridge", ("idle", "waiting for the wheel bridge…"))
            self.set_row("Driving mode", ("idle", "OFF"))

    def open_apps(self) -> None:
        if not (self.proc and self.proc.poll() is None):
            return
        for open_key, path_key, label in (("open_simhub", "simhub_path", "SimHub"),
                                          ("open_chiaki", "chiaki_path", "chiaki-ng")):
            if not self.cfg[open_key]:
                continue
            path = self.cfg[path_key]
            if not path or not os.path.isfile(path):
                self.write(f"{label}: path not set. Click Browse… next to it.")
                continue
            if is_running(os.path.basename(path)):
                self.write(f"{label} is already running.")
                continue
            try:
                subprocess.Popen([path], cwd=os.path.dirname(path))
                self.write(f"Opened {label}.")
            except OSError:
                try:  # e.g. the app asks for admin rights: let Windows show its prompt
                    os.startfile(path)
                    self.write(f"Opened {label}.")
                except OSError as e:
                    self.write(f"Couldn't open {label}: {e}")

    def stop(self, then=None) -> None:
        p = self.proc
        if not p or p.poll() is not None:
            if then:
                then()
            return
        self.btn.config(text="Stopping…", state="disabled")
        self.write("Stopping (parking the rig)…")
        try:
            p.stdin.write("stop\n")
            p.stdin.flush()
            p.stdin.close()
        except (OSError, ValueError):
            pass

        def wait():
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                self.lines.put("Didn't stop in 5 s: killed.")
            if then:
                self.root.after(0, then)
        threading.Thread(target=wait, daemon=True).start()

    def _reader(self, p: subprocess.Popen) -> None:
        for line in p.stdout:
            self.lines.put(line)
        p.wait()
        self.lines.put(None)

    def pump(self) -> None:
        try:
            while True:
                line = self.lines.get_nowait()
                if line is None:
                    code = self.proc.returncode if self.proc else None
                    self.write(f"Stopped{'' if not code else f' (exit code {code})'}.")
                    self.set_idle()
                    continue
                upd, show = parse_line(self.role, line)
                for k, v in upd.items():
                    self.set_row(k, v)
                if show:
                    self.write(line)
        except queue.Empty:
            pass
        self.root.after(50, self.pump)

    def console(self, flag: str) -> None:
        """Interactive tools (setup wizard etc.) need a real console window."""
        if self.proc and self.proc.poll() is None:
            self.write("Stop the bridge first.")
            return
        script = str(SCRIPTS / ROLES[self.role]["script"])
        try:
            subprocess.Popen([child_python(), script, flag], cwd=str(ROOT), creationflags=NEW_CONSOLE)
        except OSError as e:
            self.write(f"Couldn't open: {e}")

    def on_close(self) -> None:
        self.save()
        self.stop(then=self.root.destroy)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    role = sys.argv[1] if len(sys.argv) > 1 else ""
    profile = sys.argv[2] if len(sys.argv) > 2 else None
    if role not in ROLES or len(sys.argv) > 3:
        sys.exit("usage: gta_launcher.py motion|bridge [FILMING_PROFILE]")
    App(role, profile).run()


if __name__ == "__main__":
    main()
