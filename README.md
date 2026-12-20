# KAT Walk for Linux

Use your **KAT Walk C2+** to walk around in VR games on Linux. Take a step
and the game responds as if you’d pushed the left stick. Turn your head
to look around while you keep walking straight.

[Quick Start](#quick-start) · [Game setup](docs/SETUP.md#game-environment) · [Calibration](docs/PLAY.md#calibrate-in-vr) · [Updates](docs/SETUP.md#updating) · [Roadmap](PLAN.md)

![Live shows a connected headset, the running game, both shoes, sensor batteries and heart rate.](docs/desktop.png)

*The dashed arrow shows where you’re facing. The solid arrow shows where
you’re going and how far you’re pushing the virtual stick (73% here).
Screenshots use simulated readings.*

## How it connects

Plug the treadmill into your PC by USB. Connect your headset and launch
games the way you normally do. KAT Walk reads the sensors directly, so
you don’t need KAT Gateway.

```mermaid
flowchart LR
    Base["C2+ treadmill"] -->|USB| App["KAT Walk"]
    App -->|Left stick| Game["VR game"]
    Launcher["Your launcher"] -->|Starts| Game
    Game <--> Runtime["OpenXR runtime"]
    Runtime <--> Headset["Headset"]
```

Tested on one C2+ (plusE) with Bazzite, WiVRn and a Quest. You can use
other OpenXR runtimes. For OpenVR games you’ll need xrizer or OpenComposite
to translate the game’s controls to OpenXR.

## Quick Start

### Install once

Download and extract the source archive or clone this repository. Keep
the folder after installation because the app runs from it. You’ll need
internet access, Python 3.10 or later and either `uv` or both `venv` and `pip`.

Open a terminal in that folder on your desktop, outside any container.
Run this as your regular user.

```sh
python3 install_desktop.py
```

1. Turn on the base and open **KAT Walk** from your desktop’s app menu.
   Click the **Setup** tab at the top of the window. If you see
   **Enable Device Access**, click it and approve the request.
2. Follow the [build instructions for your desktop](docs/SETUP.md#build-tools),
   then choose **Build and Install**. This adds the OpenXR layer that
   sends your steps to games.
3. If you use WiVRn, scroll down to **Game environment** and check **Use WiVRn**.
   Click the **Live** tab at the top of the KAT Walk window, then **Open WiVRn**.
   In your headset, open WiVRn and select your PC.
4. If you play through Proton, check [which launch settings you need](docs/SETUP.md#game-environment).

### Start playing

1. Open **KAT Walk** on your PC. Click **Live**, the first tab at the top
   of the window. If you see **Live Session**, you’re already there.
2. Connect your headset and move both shoes to wake them. Click **Start Session**
   in the upper right. If the button says **Open Setup** instead, click it
   and [finish setup](docs/SETUP.md) first.
   Wait for **Treadmill streaming** under **Live Session**.
3. For your first walk, you can open the **Tuning** tab and click
   [Calibrate in VR](docs/PLAY.md#calibrate-in-vr), or try the defaults.
4. Launch the game. Choose **smooth movement** with the **left stick**
   and **head-relative** direction if available.
5. Face forward, raise your left wrist and select **Recenter** with the
   right trigger. You can also click **Recenter** on the **Live** tab.

Closing the window keeps the session running. When you’re done, reopen
KAT Walk and click **Stop Session** on the **Live** tab.

| [Practice in VR](docs/PLAY.md#calibrate-in-vr) | [Session history](docs/PLAY.md#session-history) |
| --- | --- |
| [![Try your new settings on the practice track.](docs/practice.png)](docs/practice.png) | [![Walking speed and heart rate during a session.](docs/history.png)](docs/history.png) |
| Try walking and running before you save. | See how far you walked and when you took breaks. |

[Setup and troubleshooting](docs/SETUP.md) · [Game profiles and sprint](docs/PLAY.md#game-profiles) · [Hardware](docs/HARDWARE.md) · [How the OpenXR layer works](openxr-driver/README.md)

[GPLv3](LICENSE) · [Third-party licenses](THIRD_PARTY_LICENSES.md) · [Changelog](CHANGELOG.md)
