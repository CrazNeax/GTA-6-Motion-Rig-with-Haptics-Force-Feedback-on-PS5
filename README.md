# GTA 6 Motion Rig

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
| Picture for motion | screen capture of the Remote Play window, or OBS Virtual Camera | capture card on the second PC |
| Pros | nothing extra to buy | the capture PC does the video work; the game can go through the card's passthrough with no added lag |
| Cons | the PC decodes the stream, tracks motion and runs the rig at once: a slower PC can lag or stutter | two PCs, a capture card |

In the videos the two PCs are called the **Sim PC** (here: **rig PC**, with the
wheel, SimHub and Remote Play) and the **Stream PC** (here: **capture PC**, with
the capture card and the motion app).

## Quick start with Claude Code (recommended)
This project is free. Claude Code is a paid subscription, and it's what adapts
the scripts and settings to your own PC, wheel and rig.
1. Install [Python 3.12+](https://www.python.org/downloads/) (tick "Add python.exe to PATH") and [Claude Code](https://claude.com/claude-code).
2. Clone this repo and open Claude Code in it:
   ```powershell
   git clone <this repo's URL>
   cd gta-motion-rig
   claude
   ```
3. Say: **"Set this up for my rig."** Claude Code reads [CLAUDE.md](CLAUDE.md),
   asks about your PC(s), wheel and motion platform, then walks you through
   setup and adapts the settings to your gear.

Prefer to do it by hand? Follow [docs/SETUP.md](docs/SETUP.md).

## What you need
- PS5 with Remote Play on, wired to your router.
- A Windows PC (or two). Python 3.12+.
- [chiaki-ng](https://github.com/streetpea/chiaki-ng/releases) (free Remote Play client).
- A wheel Windows sees as a game controller (built and tested on a Moza
  direct-drive base; force feedback needs a base that supports DirectInput effects).
- For motion: a rig driven by [SimHub](https://www.simhubdash.com/) with its motion feature.

## Safety
Direct-drive wheels and motion actuators can hurt you. Force feedback is capped
at 30% by default and fades in. Motion fades in and out, and is clamped and
rate-limited. For your first runs, keep your wheel software's and SimHub's own
limits low, and keep your e-stop within reach. You use this at your own risk.

## Tests
```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
```

## License
Free and open source under the [MIT License](LICENSE): use it, change it, share it.
