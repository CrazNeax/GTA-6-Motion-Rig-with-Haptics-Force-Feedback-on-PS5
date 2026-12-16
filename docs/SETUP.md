# Setup

Two pieces, which can run on one PC or two:
- **Rig side:** `gta_wheel_bridge.py` (wheel → virtual controller, force
  feedback), chiaki-ng (Remote Play), SimHub (motion rig).
- **Capture side:** `gta_motion.py` (picture → motion data).

On **one PC**, everything below goes on that PC and every IP is `127.0.0.1`.
On **two PCs**, use each PC's **name** (run `hostname`) instead of its IP: the
apps look names up again every 10 s, so a router handing out new IPs doesn't
break anything. See the README's "Connect Them by Name" section.

## 1. PS5 (once)
- Settings → System → **Remote Play** → Enable Remote Play.
- Settings → System → Power Saving → Features Available in Rest Mode → turn on
  "Stay Connected to the Internet" and "Enable Turning On PS5 from Network".
- Plug the PS5 into your router with an Ethernet cable.

## 2. Software (once)
1. **Python 3.12+** from python.org. Tick "Add python.exe to PATH".
2. In PowerShell, in this repo's folder:
   ```powershell
   python -m pip install -r requirements.txt          # one PC
   # or, two PCs:
   python -m pip install -r requirements-rig-pc.txt   # Rig PC
   python -m pip install -r requirements-capture-pc.txt  # Capture PC
   ```
   `vgamepad` pops up the **ViGEmBus** driver installer: accept it. It's the
   driver that creates the virtual controller.
3. **chiaki-ng** (Rig PC) from `github.com/streetpea/chiaki-ng/releases`.
   Register your PS5 (the PIN is on the PS5: Settings → System → Remote Play →
   Link Device). Stream settings: 1080p, 60 fps, hardware decoding. On a slower
   one-PC setup, try 720p.
4. **SimHub** (Rig PC, only for a motion rig): register the game definition,
   then restart SimHub:
   ```powershell
   powershell -ExecutionPolicy Bypass -File simhub\register_simhub.ps1
   ```
   SimHub now lists **GTA 6 Motion** and switches to it while chiaki-ng runs.

## 3. Wheel software (Pit House, Fanatec, Simucube…)
- **Steering angle: 270°** to start. GTA reads the wheel as a thumbstick, and 900° feels vague.
- **First runs:** turn the base's max torque down (around 40%). The bridge caps
  itself at 30% too, but your wheel software is the outer safety limit.
- Turn the base's own spring and damper low. The bridge supplies those.

## 4. Set up the wheel bridge (Rig PC, once)
```powershell
python scripts/gta_wheel_bridge.py --list
python scripts/gta_wheel_bridge.py --setup
python scripts/gta_wheel_bridge.py --ffb-test
```
- `--list` should show your wheel base, pedals and handbrake.
- `--setup` asks you to turn the wheel fully left and right, press each pedal,
  pull the handbrake, then press wheel buttons for Cross, Circle and so on (it
  waits 10 s for each, so skip any you don't need). Last, it asks for your
  **DRIVING MODE** button: pick one you won't use for anything else. Everything
  is saved to `scripts/gta_wheel_bridge.json`.
- `--ffb-test` gives one gentle push. If it pushes **left**, set `"invert": true`
  under `"ffb"` in the JSON.
- In the JSON, set `"driving_mode": {"motion_host": "127.0.0.1"}` on one PC, or
  the Capture PC's **name** on two PCs (or its IP). Put the same name in
  `"telemetry": {"allowed_sender": ...}` so the bridge only takes motion data
  from that PC.

GTA 6's default handbrake is **Cross** (`"pad_buttons_for": {"handbrake": "cross"}`).
If your controls screen shows another button, change it there.

## 5. Capture source (capture side)
`gta_motion.py --source …` takes any of:
- `0`, `1`, … a **capture card** or **OBS Virtual Camera**
  (`python scripts/gta_motion.py --list-devices` lists them);
- `screen` (main monitor), `screen:2` (monitor 2), or `screen:1:X,Y,W,H` (part
  of monitor 1) to **grab the screen** where chiaki-ng shows the game;
- a video file, for testing.

Tips:
- Screen grab takes ~18 ms per 1080p frame. On an ultrawide, crop to the game
  (e.g. `screen:1:1280,0,2560,1440` for a centred 16:9 picture on a 5120×1440 screen).
- **OBS Virtual Camera** is usually faster: add a Window Capture of chiaki-ng,
  crop it to the game, Start Virtual Camera, then use its device number.
- Test on a recording first, with no rig:
  ```powershell
  python scripts/gta_motion.py --source clip.mp4 --dry-run --start-on --realtime --preview
  ```
  Turning right should give positive yaw and sway; flooring it, positive surge.

## 6. Desktop apps
```powershell
powershell -ExecutionPolicy Bypass -File launcher\make_shortcut.ps1 -Role bridge   # Rig PC
powershell -ExecutionPolicy Bypass -File launcher\make_shortcut.ps1 -Role motion   # Capture PC
```
On one PC, make both. Each opens a small window with START/STOP and live status.
- **GTA Wheel Bridge:** starts the bridge, opens SimHub and chiaki-ng. Buttons for
  wheel setup, picking the driving-mode button, and an FFB test.
- **GTA Motion:** set **Rig PC IP or name** (`127.0.0.1` on one PC, the Rig PC's
  name on two) and **Capture source**.

Start the bridge app first, then the motion app. Windows Firewall: allow Python
on **Private** networks when asked (UDP 20800-20802).

## 7. Every session
1. Open **GTA Wheel Bridge**, then **GTA Motion**.
2. Connect chiaki-ng to the PS5. In its controller settings, use the virtual
   **Xbox 360** controller, not your wheel base directly.
3. Get in a car and press the driving-mode button: **two short taps** on the
   wheel = ON, the rig fades in. One longer tap = OFF.

Keep your normal controller connected: on foot it's your controller only, and
the virtual pad stays neutral. If the bridge goes quiet for 3 s, motion switches
off by itself.

## Tuning
**Motion** (`--tuning my_tune.json`, keys from `DEFAULT_TUNING` in
`scripts/gta_motion.py`), or SimHub's per-channel gains:

| Key | Does |
|---|---|
| `sway_gain`, `surge_gain`, `heave_gain`, `roll_gain` | per-channel strength |
| `body_heave_gain` | how much the car's suspension bounce moves the rig (road feel) |
| `kick_gain`, `impact_jolt` | strength of hit / landing kicks, and how big a jolt counts |
| `smooth_s` | lower = snappier but more jittery |
| `max_g`, `max_rate` | hard safety limits |

**Steering** (`"steering"` in the bridge JSON):

| Key | Does |
|---|---|
| `sensitivity` | >1 reaches full steering before full lock (1.3 = at ~78% of lock) |
| `sensitivity_fast` | sensitivity at speed (GTA cuts steering at speed; this cancels it) |
| `slow_speed` / `fast_speed` | speed where that rise starts / ends |
| `inner_deadzone` | wheel movement around centre that counts as straight |
| `deadzone_comp` | jumps small inputs past GTA's own stick deadzone |
| `gamma` | >1 finer near centre, <1 quicker off centre |

**Force feedback** (`"ffb"` in the bridge JSON):

| Key | Does |
|---|---|
| `max_strength` | hard cap for everything (default 0.30) |
| `spring_base` / `spring_speed` / `spring_corner` | centring at standstill / extra at speed / extra in corners |
| `spring_deadband` | free play around centre |
| `damper` | stops the wheel oscillating |
| `rumble_speed` / `rumble_rough` | road texture / rough-road rumble |
| `kick` / `impact_threshold` | hit kick strength / how big a hit (0..1) triggers it |

To tune force feedback, record a drive with `--log drive.csv`: it writes wheel
position, telemetry and every FFB value at 60 Hz.
