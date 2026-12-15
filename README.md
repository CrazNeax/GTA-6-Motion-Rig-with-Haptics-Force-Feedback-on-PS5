# GTA 6 Motion Rig with Haptics & Force Feedback on PS5

Play **GTA 6 on PS5** with a **wheel, pedals and a motion sim rig**, even though
the game has no wheel support and sends no telemetry.

- Your rig **moves with the car**: acceleration, braking, cornering, bumps,
  jumps, landings and hits.
- Your **wheel, pedals and handbrake drive the game**, with force feedback.
- It all comes **from the picture**: the game shows your car, and optical flow
  works out what the car is doing. No mods, no hacks, nothing touches the console.

> Not affiliated with Rockstar Games, Take-Two or Sony. GTA and PlayStation are
> their trademarks. This project only reads the video your console already shows.

## This is a stopgap, not the ideal way
GTA 6 doesn't send out telemetry or support wheels, so this project **estimates**
the car's motion from the picture and **passes your wheel through Remote Play**.
It works well, but it's a workaround:

- **Motion is estimated, not measured.** Real telemetry gives the game's own
  physics (exact speed, g-forces, suspension, wheel slip). Reading the picture
  can be fooled by camera moves, cutscenes and other cars.
- **It adds latency.** The picture has to be captured and analysed before the rig
  moves, and the wheel goes through Remote Play, which adds a little input lag.

If Rockstar ever adds telemetry output (as racing games like Gran Turismo 7 and
Forza do), send that straight to your motion platform instead, for more accurate
movement and less delay. If they add native wheel support with force feedback,
plug the wheel in directly and drop Remote Play too. Until then, this is the
best we've got.

## How it works (short version)
```
PS5 ──Remote Play──> PC: chiaki-ng window (game on screen)
                        ^ virtual Xbox controller        │ the picture
     wheel / pedals ──> gta_wheel_bridge.py              v
                        │ force feedback         gta_motion.py (optical flow)
                        v                                │ motion data
                     wheel base                          v
                                                SimHub ──> motion rig
```
More detail: [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md).

## Setups
| | One PC (most people) | Two PCs |
|---|---|---|
| Picture for motion | Screen capture of the Remote Play window, or OBS Virtual Camera | Capture card on the second PC |
| Pros | Nothing extra to buy | The Capture PC does the video work; the game can go through the card's passthrough with no added lag |
| Cons | The PC decodes the stream, tracks motion and runs the rig at once: a slower PC can lag or stutter | Two PCs, a capture card |

In the videos the two PCs are called the **Sim PC** (here: **Rig PC**, with the
wheel, SimHub and Remote Play) and the **Stream PC** (here: **Capture PC**, with
the capture card and the motion app).

## What you need
- PS5 with Remote Play on, wired to your router.
- A Windows PC (or two). Python 3.12+.
- For the easy setup: a [Claude Code](https://claude.com/claude-code) subscription (paid), and [Git](https://git-scm.com/downloads) if you want to clone.
- [chiaki-ng](https://github.com/streetpea/chiaki-ng/releases) (free Remote Play client).
- A wheel Windows sees as a game controller (built and tested on a Moza
  direct-drive base; force feedback needs a base that supports DirectInput effects).
- For motion: a rig driven by [SimHub](https://www.simhubdash.com/) with its motion feature.

## Safety
Direct-drive wheels and motion actuators can hurt you. Force feedback is capped
at 30% by default and fades in. Motion fades in and out, and is clamped and
rate-limited. For your first runs, keep your wheel software's and SimHub's own
limits low, and keep your e-stop within reach. You use this at your own risk.

## Set it up the easy way: let Claude Code do it
This project is free. **Claude Code is a paid subscription**, and it's what reads
this repo and adapts the scripts and settings to your own PC, wheel and rig.

**1. Install** [Python 3.12+](https://www.python.org/downloads/) (tick "Add
python.exe to PATH") and [Claude Code](https://claude.com/claude-code).

**2. Get the files.** Pick one:
- **Clone it** (needs [Git](https://git-scm.com/downloads)):
  ```powershell
  git clone https://github.com/CrazNeax/GTA-6-Motion-Rig-with-Haptics-Force-Feedback-on-PS5.git gta6-motion-rig
  ```
- **No Git?** Click the green **Code** button at the top of this page →
  **Download ZIP**, extract it, and rename the folder to `gta6-motion-rig`.
- **Already have it?** Get the latest version with `git pull` in that folder.

**3. Open Claude Code in that folder:**
```powershell
cd gta6-motion-rig
claude
```
(Or open the folder in the Claude desktop app's **Code** tab.)
Claude Code reads [CLAUDE.md](CLAUDE.md) and the rest of this repo, so it knows
how everything works.

**4. Tell it everything about your setup.** The AI only knows what you tell it,
so list *every single thing* you use. Copy this, fill it in and send it:
```text
Set this up for my rig. Here is everything I use:
- PCs: one or two? For each: CPU, GPU, RAM, Windows version
- Console: PS5 or PS5 Pro? Wired to the router or Wi-Fi?
- Capture card: brand and model, or none
- Monitor(s): size and resolution, which one shows the game
- Wheel base, wheel rim, pedals, handbrake, shifter: brand and model of each
- Wheel software: e.g. Moza Pit House, Fanatec, Simucube
- Motion software: SimHub or something else (name and version)
- Motion rig: brand, model, how many actuators / degrees of freedom
- Haptics: bass shakers, pedal rumble, anything else
- Other software: OBS, anything that might clash
- What I want most: e.g. strong road feel, smooth motion, lowest delay
Check what is compatible, tell me what needs to change, and set it up for me.
```
Claude Code checks what works with your gear, installs what's needed, and
changes the scripts and settings to fit. Answer its questions, accept the
**ViGEmBus** driver prompt, and allow Python on **Private** networks if Windows
Firewall asks.

> This repo drives motion **through SimHub**. If you use other motion software,
> say so: Claude Code can check whether it can take this data, but it may not.

**5. Test in game and tweak, back and forth.** This is where the real work is.
1. Start safe: low force feedback in your wheel software, low motion intensity
   in SimHub, e-stop within reach.
2. Drive, then tell Claude Code **exactly** what feels wrong, e.g. "the rig
   leans too much when I brake", "the wheel is too heavy at high speed",
   "bumps feel late".
3. Let it change **one thing at a time**, then drive again.
4. Repeat until it feels right. Expect a few sessions; every rig is different.
   Ask Claude Code to note what it changed, so you can undo anything.

## Set it up yourself, step by step
Full details for each step are in [docs/SETUP.md](docs/SETUP.md).
1. **PS5:** turn on Remote Play, allow it in rest mode, and plug it into your
   router with a cable.
2. **Install:** Python 3.12+, then `python -m pip install -r requirements.txt`
   (one PC) or the Rig PC / Capture PC files (two PCs). Accept the ViGEmBus prompt.
3. **chiaki-ng** (Rig PC): link your PS5 with the PIN; stream 1080p, 60 fps.
4. **SimHub** (Rig PC, for motion): run
   `powershell -ExecutionPolicy Bypass -File simhub\register_simhub.ps1`, then
   restart SimHub; **GTA 6 Motion** appears.
5. **Wheel software:** steering angle 270°, max torque around 40% at first, low
   spring and damper.
6. **Wheel bridge:** `python scripts/gta_wheel_bridge.py --list`, then
   `--setup` (map wheel, pedals, buttons and your driving-mode button), then
   `--ffb-test`.
7. **Capture source:** a capture card or OBS Virtual Camera (`0`, `1`…), or
   `screen` to grab the monitor showing chiaki-ng. Test on a recording first.
8. **Desktop apps:**
   `powershell -ExecutionPolicy Bypass -File launcher\make_shortcut.ps1 -Role bridge`
   on the Rig PC, and the same with `-Role motion` on the Capture PC (on one PC,
   make both). In GTA Motion, set the Rig PC IP (`127.0.0.1` on one PC).
9. **Play:** open GTA Wheel Bridge, then GTA Motion, connect chiaki-ng, get in a
   car and press the driving-mode button (two taps = on).
10. **Tune** one setting at a time: see the tables in [docs/SETUP.md](docs/SETUP.md#tuning).

## Tests
```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
```

## License
Free and open source under the [MIT License](LICENSE): use it, change it, share it.
