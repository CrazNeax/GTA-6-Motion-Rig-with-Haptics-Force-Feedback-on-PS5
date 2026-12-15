# How it works

GTA 6 gives a sim rig nothing to work with: no telemetry (speed, g-forces) and
no wheel support. This project gets both from what's already there: the
**picture** and a **Remote Play** connection.

## 1. Controls: your wheel becomes a controller
The PS5 doesn't accept PC wheels in GTA 6. So the game is streamed to a PC with
**PS Remote Play** (the free client **chiaki-ng**), and `scripts/gta_wheel_bridge.py`
turns your wheel, pedals and handbrake into one **virtual Xbox controller**:

- wheel → left stick, throttle → R2, brake → L2, handbrake → its button;
- speed-sensitive steering, because GTA cuts steering at speed;
- **force feedback is made up**, since the game sends none: a centring spring
  that firms up with speed and cornering, a damper, road rumble, and a kick on hits.

A **driving-mode button** on your wheel switches it all on when you get in a car
and off when you get out, so walking around with your normal controller moves nothing.

## 2. Motion: reading the car's movement off the screen
GTA uses a chase camera: your car sits in the lower middle, the world moves
around it. `scripts/gta_motion.py` tracks a couple of hundred points in the
picture with **optical flow** (OpenCV), about 2 ms per frame:

| What the picture does | What the car is doing | Rig channel |
|---|---|---|
| world pans sideways | turning | yaw, sway (cornering g) |
| world expands from the centre | moving forward; faster = more | speed, surge (accelerate / brake) |
| frame jolts up or down | bump, landing | heave |
| frame rotates | rolling | roll |
| **the car itself** bounces on screen | suspension working | heave, plus road roughness |
| the car jolts in one frame | a hit, a landing | a sharp kick |

The camera follows the car smoothly, so the car's own bounce and jolts show up
as the car moving relative to the frame.

Safety layers: everything fades in and out over half a second, is clamped and
rate-limited, and drops to neutral when the picture isn't trustworthy (menus,
cutscenes, camera cuts). GTA 6 renders 30 fps inside a 60 Hz signal, so repeated
frames are skipped rather than read as stop-start motion.

## 3. Motion data to the rig
`gta_motion.py` sends the numbers to **SimHub** in SimHub's own "external sim"
format (`simhub/GTA6Motion.simdef`, UDP 20800). SimHub then drives your
actuators through its normal motion profile, like any other game. The same
numbers go to the wheel bridge (UDP 20801) for force feedback.

## Latency
- **Controls:** Remote Play adds some input lag (typically 20-60 ms on a wired
  network). Wire the PS5 and the PC with Ethernet.
- **Motion** trails the picture by the capture time plus ~2 ms of processing.
  - **Capture card + passthrough (two PCs):** you watch the console's direct
    output, so the game itself has no added lag.
  - **Screen grab (one PC):** ~18 ms per 1080p grab; crop to the game area to
    speed it up.
  - **OBS Virtual Camera (one PC):** OBS captures the chiaki-ng window on the
    GPU, usually faster than the screen grab and easy to crop.
- Ways to cut it further: wired network everywhere, chiaki-ng hardware decoding,
  a lower stream resolution on slower PCs, and keeping other heavy apps closed.

## One PC or two?
Everything can run on one PC: the pieces talk over the network, and on one PC
they just talk to `127.0.0.1`. The catch is load: one PC then decodes the
stream, tracks motion and runs force feedback and the rig together. A mid-range
PC can stutter. Two PCs split that work, and with a capture card's passthrough
you see the game with no added lag.
