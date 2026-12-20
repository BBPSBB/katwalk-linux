# How KAT Walk works with OpenXR

To install or update the layer, open [Setup in the desktop app](../docs/SETUP.md).
Restart the game afterward. OpenXR loads the layer when the game starts.

## How input reaches the game

The layer runs inside the game. When the game asks for the position of the
left stick, the layer combines your steps with the position of the physical
stick. You can still use the controller while you’re on the treadmill.

```mermaid
flowchart TD
    App["KAT Walk"] -->|Stick position and sprint button| Layer["OpenXR layer inside the game"]
    Layer -->|Game name and headset direction| App
    App <-->|Readings and settings| Wrist["Wrist panel"]
    Wrist -->|Panel image| Layer
    Layer -->|Pointer and clicks| Wrist
```

- **Direction.** [The receiver code](../katwalk/daemon.py) combines shoe
  movement with the angle of the waist ring. KAT Walk then [subtracts the
  headset angle](../katwalk/core/fusion.py) so that looking around doesn’t
  change your path in a game with head-relative movement.
- **Stick input.** [The layer](src/layer.cpp) compares each axis separately.
  If you walk forward and push the stick sideways, you move diagonally.
  If both inputs affect the same axis, the larger deflection wins.
- **Sprint.** The layer waits for KAT Walk to load the game’s settings
  before it can press a button. When you stop running, a button you’re
  still holding on the controller stays pressed.
- **Wrist panel.** [The renderer](../katwalk/overlay_xr.py) draws the
  controls. The layer places them on your wrist, checks the distance to
  your headset and reports where you point and click. The panel needs
  Vulkan. The [shared data formats](src/katwalk_shm.h) describe the
  messages the app and layer exchange.

## Calibration

[Calibrate in VR](../docs/PLAY.md#calibrate-in-vr) opens a separate
[OpenXR app](src/room.h) with a [practice track](src/practice.h). During a
session, the desktop app sends it live sensor readings and pauses game
input and history. Otherwise, the calibration app reads the receiver
directly.

The calibration app requires the native Linux OpenXR loader, Vulkan and
an OpenXR runtime that supports `XR_KHR_vulkan_enable2`.

## Troubleshooting the layer

If Live still says **Ready · waiting for a game**, check the
[game’s launch settings](../docs/SETUP.md#game-environment). The game needs
to be able to read the layer and access `/tmp/katwalk`.

Setup installs `libkatwalk_xr_layer.so` and `katwalk_locomotion.json` in
`openxr/1/api_layers/implicit.d/` under your user data folder.
To test a game without the layer, set `DISABLE_KATWALK_XR_LAYER=1` in
that game’s environment and restart it.

To remove the layer for your user, close your OpenXR apps and run
`./openxr-driver/uninstall.sh` from the source folder.
