# KAT Walk roadmap

You can [set up the treadmill](README.md#quick-start), [calibrate in VR](docs/PLAY.md#calibrate-in-vr)
and [save settings for each game](docs/PLAY.md#game-profiles) from the app.
The biggest gap is testing. So far, physical tests cover one C2+ (plusE)
on Bazzite with a Quest and WiVRn.

## What needs testing

| Try this | What to look for |
| --- | --- |
| Start a session after the treadmill has been asleep. | Does Live show both shoes and your direction? If a sensor drops out, does your character stop until it wakes up? |
| Walk straight, then look left and right. | Do you stay on course? Does the waist ring follow small turns, or does the belt slip? |
| Walk slowly, then briskly. Run a few steps on the practice track. | Do small steps move you? Does the track switch to sprinting only when you run? |
| Try a game with smooth movement. | Does Live show its name? Can you recenter from your wrist? If you enabled sprint, does the game respond to the button you chose? |
| Compare the distance in History with a walk of known length. | How close is the estimate? We still need measurements from different people to check the scale. |

When reporting a problem, include your Linux distribution, headset, VR
software, launcher and game. Tell us what you did, what you expected and
what **Live** or **Setup** showed. For detection problems, include the
device name and USB product ID if available. Leave out serial numbers and
personal activity data.

## Before a release

- Test a prebuilt OpenXR layer across Linux distributions and Proton
  games so players can skip installing build tools.
- Measure how much time the graphics card spends drawing the wrist panel
  before changing how the game waits for each frame.
