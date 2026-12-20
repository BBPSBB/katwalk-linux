# What the treadmill sends to your PC

One USB cable connects the base to your PC. Linux can show three devices
on that cable, even if you only own one treadmill.

| Part | What you’ll see on Live |
| --- | --- |
| Receiver | The direction you’re facing, which foot is on the deck, and the battery level of each shoe and the direction sensor |
| Seat (Vehicle Hub) | Whether the seat is up or down and roughly how much battery it has left |
| Armband | Heart rate and battery level |

The receiver handles both shoes and the sensor on the waist ring.
You never need to set up the shoes separately in the app.

## Device detection

Most people can skip this step. If KAT Walk finds a part it doesn’t
recognize, you’ll see **Identify device…** under **Setup → Treadmill**.

1. Finish calibration or stop your session, then choose **Identify device…**.
2. Select the matching part. If you’re unsure, leave it unassigned.
3. Choose **Save**. You can reopen **Identify device…** to change your choice.

In this example, KAT Walk already found the receiver and seat. It only
asks about the armband.

![Example of identifying an armband in Setup](identify.png)

KAT Walk remembers the choice by serial number. If the device has no
serial number, its USB name and product ID must be enough to tell it apart.

If you identified the receiver yourself, KAT Walk can read its sensors
but can’t verify which USB connection to reset. If you need to reconnect
it, unplug the base’s USB cable and plug it back in.

If **nothing** shows up, check the base power and the USB cable, then
choose **Check Again**. The app can only identify devices that Linux can see.

## How movement works

Slide your foot backward on the deck and your character walks forward.
The waist ring tells KAT Walk which way your body is pointing. Your headset
tells it which way you’re looking. With head-relative movement selected in
the game, you can look to the side and still walk straight ahead.

If walking straight feels off, try [calibrating your stride](PLAY.md#calibrate-in-vr).
For dropped signals, see [connection help](SETUP.md#troubleshooting).

[USB reports for developers](PLUSE-PROTOCOL.md) · [Movement calculations](../katwalk/core/locomotion.py)
