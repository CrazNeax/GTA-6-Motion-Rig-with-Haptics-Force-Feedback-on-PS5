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

## This Is a Stopgap, Not the Ideal Way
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

## How It Works (Short Version)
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

## What You Need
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

## Set It Up the Easy Way: Let Claude Code Do It
This project is free. **Claude Code is a paid subscription**, and it does the
work: it downloads this repo, installs what's needed and adapts everything to
your own PC, wheel and rig. You just copy and paste the prompts below.

**Before you start:** install [Claude Code](https://claude.com/claude-code),
make an empty folder (for example `C:\gta6-motion-rig`), and open Claude Code
in it (or open that folder in the Claude desktop app's **Code** tab).

### Easiest: One Prompt Does It All
Copy this, paste it into Claude Code and press Enter. Claude Code downloads the
project, asks you about your gear, sets everything up and then helps you test.
```text
Set up this project for me from start to finish: https://github.com/CrazNeax/GTA-6-Motion-Rig-with-Haptics-Force-Feedback-on-PS5
1. Download it into this folder (git clone, or the ZIP from
   https://github.com/CrazNeax/GTA-6-Motion-Rig-with-Haptics-Force-Feedback-on-PS5/archive/refs/heads/main.zip if Git isn't installed).
2. Read CLAUDE.md, README.md and docs/SETUP.md, and follow CLAUDE.md.
3. Install everything it needs, including Python 3.12+ if I don't have it.
4. Ask me about every part of my setup: PCs (CPU, GPU, RAM), PS5 or PS5 Pro,
   capture card, monitors, wheel base, rim, pedals, handbrake, shifter, wheel
   software, motion software (SimHub or other), motion rig, haptics, OBS, and
   what I want most. Then tell me what is and isn't compatible.
5. Set it up for my gear one step at a time. Tell me exactly what to click or
   press on my side (PS5, wheel software, SimHub) and test each step.
6. Then help me test in game: start with low force feedback and low motion,
   ask me what feels wrong after each drive, change one setting at a time,
   and keep every safety limit unless I clearly say yes.
```
That's it. Answer its questions as you go, accept the **ViGEmBus** driver
prompt, and allow Python on **Private** networks if Windows Firewall asks.

**Want more control?** Use these prompts one at a time instead.

### Prompt 1: Download and Get Ready
```text
Download this project into this folder: https://github.com/CrazNeax/GTA-6-Motion-Rig-with-Haptics-Force-Feedback-on-PS5
Use git clone if Git is installed; if not, download and extract the ZIP from
https://github.com/CrazNeax/GTA-6-Motion-Rig-with-Haptics-Force-Feedback-on-PS5/archive/refs/heads/main.zip
Then read CLAUDE.md, README.md and docs/SETUP.md and follow CLAUDE.md as your
instructions. Check that Python 3.12 or newer is installed and help me install
it if not. Don't change any settings yet: first ask me about my setup.
```

### Prompt 2: Tell It Everything About Your Setup
The AI only knows what you tell it, so list **every single thing** you use.
Fill in the brackets, delete lines that don't apply, and send it:
```text
Here is everything I use:
- PCs: [one or two] | for each: CPU [ ], GPU [ ], RAM [ ], Windows [10/11]
- Console: [PS5 / PS5 Pro], connected to the router by [cable / Wi-Fi]
- Capture card: [brand and model, or none]
- Monitor(s): [size and resolution], the game shows on [which one]
- Wheel base: [brand and model]   Wheel rim: [ ]
- Pedals: [ ]   Handbrake: [ or none ]   Shifter: [ or none ]
- Wheel software: [e.g. Moza Pit House, Fanatec, Simucube]
- Motion software: [SimHub version, or something else]
- Motion rig: [brand, model, number of actuators / degrees of freedom, or none]
- Haptics: [bass shakers, pedal rumble, or none]
- Other software: [OBS, anything else running while I play]
- What I want most: [e.g. strong road feel / smooth motion / lowest delay]
Check what is compatible with this project, tell me what won't work, and
set it up for my gear one step at a time. Tell me exactly what to click or
press on my side (PS5, wheel software, SimHub), and test each step before
moving on.
```
Answer its questions, accept the **ViGEmBus** driver prompt, and allow Python
on **Private** networks if Windows Firewall asks.

> This project drives motion **through SimHub**. If you use other motion
> software, Claude Code will check whether it can take this data, but it may not.

### Prompt 3: Test in Game and Tweak (Repeat This One)
Start safe: low force feedback in your wheel software, low motion intensity in
SimHub, and your e-stop within reach. Drive, then send this, describing
**exactly** what felt wrong:
```text
I just tested in game. Here's what felt wrong: [e.g. the rig leans too much
when I brake / the wheel is too heavy at high speed / bumps feel late].
Change ONE setting to fix it, tell me which one and its old value, and keep
every safety limit as it is unless I clearly say yes.
```
Drive again and repeat until it feels right. Expect a few sessions: every rig
is different.

### Prompt 4: Save Your Settings
```text
I'm happy with how it feels now. List every setting you changed from the
defaults, with the old and new values, and make sure my settings are saved
so they stay when I update this project.
```

### Later: Update to the Newest Version
```text
Update this project to the newest version from https://github.com/CrazNeax/GTA-6-Motion-Rig-with-Haptics-Force-Feedback-on-PS5
and keep all my personal settings.
```

## Set It Up Yourself, Step by Step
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
   make both). In GTA Motion, set the Rig PC (`127.0.0.1` on one PC; on two PCs,
   its name: see [Connect Them by Name](#two-pcs-connect-them-by-name-recommended)).
9. **Play:** open GTA Wheel Bridge, then GTA Motion, connect chiaki-ng, get in a
   car and press the driving-mode button (two taps = on).
10. **Tune** one setting at a time: see the tables in [docs/SETUP.md](docs/SETUP.md#tuning).

## Two PCs: Connect Them by Name (Recommended)
Your router can give your PCs new IP addresses, for example after it restarts.
If the apps are set up with IP addresses, they lose each other, and GTA Motion
says **"waiting for the wheel bridge…"**. Use each PC's **name** instead and they
find each other again by themselves.

**Set it up (once, takes 2 minutes):**
1. On **each** PC, open PowerShell, type `hostname` and press Enter. That's the
   PC's name. Write both down.
2. **Capture PC:** in the **GTA Motion** window, type the **Rig PC's name** in
   **Rig PC IP or name**.
3. **Rig PC:** open `scripts/gta_wheel_bridge.json` and change these two values
   to the **Capture PC's name** (leave everything else as it is):
   - `"allowed_sender"` (in the `"telemetry"` part)
   - `"motion_host"` (in the `"driving_mode"` part)
4. Close and reopen both apps. When it works, the log says
   **"Found (name) at (address)"** and both windows show they're connected.

Everything on one PC? Skip this and keep `127.0.0.1`.

Rather not edit files? Paste this into Claude Code on each PC:
```text
Set this project up to find my other PC by its name instead of its IP address,
as the README's "Connect Them by Name" section says. Run hostname here, ask me
for the other PC's name, change the settings, restart the app and check it connects.
```

**How it works:**
- Each app asks your network "where is this PC?" when it starts, then again
  every 10 seconds. If the router moves a PC, the apps follow it within seconds.
- If the plain name gets no answer, it tries `name.local` automatically (Windows
  answers that even when the network is set to Public).
- **Safe by design:** it only uses addresses on your home network, never internet
  or VPN addresses. It only listens to the PC with that name. Until it finds that
  PC, nothing is sent and the rig stays still.

**If it can't find the other PC:**
- Both PCs must be on the same router (same Wi-Fi or cable network).
- Try typing the name with `.local` on the end.
- Or type the IP address instead (run `ipconfig`, look for "IPv4 Address").
- Best fix of all: in your router's settings, give each PC and the PS5 a fixed
  address ("DHCP reservation"). That also keeps the PS5 easy for chiaki-ng to find.

## Tests
```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
```

## License
Free and open source under the [MIT License](LICENSE): use it, change it, share it.
