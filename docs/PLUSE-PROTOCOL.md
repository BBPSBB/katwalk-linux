# KAT Walk C2+ (plusE) USB reports

This reference explains how the [Linux parser](../katwalk/core/parser.py)
reads the bytes sent by one plusE treadmill. For help connecting yours,
start with [device detection](HARDWARE.md#device-detection).

The original USBPcap recordings from 2026-06-23 show KAT Gateway talking to
the base, shoes, seat and armband. Later tests isolated individual movements
and recorded shutdown. The raw captures aren’t included in this repository.

## Devices and endpoints

The base contains a USB hub. All three KAT devices on the test unit had
vendor ID `c4f4`. The addresses below identify devices in the captures.
Linux may assign different addresses when you plug the cable back in.

| Address | Product ID | Name includes | Data |
| --- | --- | --- | --- |
| 24 | `bf12` | `position` | Seat position and battery |
| 25 | `3f12` | `receiver` | Waist ring and both shoes |
| 26 | `bf13` | `armband` | Heart rate and battery |

The PC sends commands to interrupt endpoint `0x01`. Read sensor reports
from interrupt endpoint `0x81`. The control transfers on `0x80` in the
captures read USB descriptors.

## Report layout

Commands and replies are 32 bytes long, padded with zeroes. Offsets start
at zero. Byte values below are hexadecimal unless stated otherwise.

| Offset | Meaning |
| --- | --- |
| 0–2 | Header `1f 55 aa` |
| 3 | Usually `00`. The seat uses `05` for status and `04` for an initial reply. |
| 4 | `00` |
| 5 | Report type |
| 6 | Subtype |
| 7–31 | Data specific to the report |

## Receiver

The receiver sends about 48 readings per second for each of the waist
ring, left shoe and right shoe. Battery and firmware arrive separately,
about once every five seconds.

| Type | Subtype | How to read the data |
| --- | --- | --- |
| `30` | `00` | Body orientation. Read four signed little-endian 16-bit integers at offset 7 and divide each by 16,384 to get a unit quaternion. |
| `30` | `01`, `02` | Left and right shoe respectively. See [shoe movement](#shoe-movement). |
| `32` | `00`, `01`, `02` | Direction sensor, left shoe and right shoe respectively. Byte 10 gives the battery percentage and byte 11 gives the firmware major version. |
| `05` | `00` | Receiver firmware major version at byte 7 during startup. |
| `21` | `00` | Two groups of three 32-bit floats starting at byte 7. Their meaning is still unknown. |
| `33` | `00` | Rare event with data starting `00 00 09 00 64`. Its meaning is unknown. |

The test unit reported firmware V3 for the USB receiver, V4 for the
direction sensor and V5 for both shoes. Battery readings matched Gateway
as the sensors discharged. The receiver itself draws power from USB.

### Shoe movement

Check byte 7 first. Only `01` indicates optical position. A shoe can wake
in orientation mode, in which case reading the same bytes as coordinates
can make a stationary player move.

Bytes 9–10 equal to `4e 20` mean the shoe is off the deck. The shoe is still
reporting. The `64 05` in the idle sequence `4e 20 00 64 05` is constant.
Use type `32` for battery and firmware.

Read both coordinates as signed little-endian 16-bit integers.

| Offset | Axis | Observed values in the single-axis test |
| --- | --- | --- |
| 21 | X, sideways | Roughly −500 to +500 |
| 23 | Y, forward and backward | −516 to +652 |

The shoe slides **backward** when the player walks **forward**. This gives
a positive Y reading. Sliding the shoe forward gives a negative reading.
Each landing starts near zero. The observed ranges come from one test.
Converting the readings to metres per second still requires validation
against a known distance.

The left shoe started reporting motion on subtype `01` when it came off
the charger. The right shoe followed on `02` about 23 seconds later.
In a separate test, forward slides changed only Y and sideways slides
changed only X.

## Seat

Look for type `40` with `05` at offset 3. Byte 7 distinguishes a status
report (`02`) from a wake event (`00`). In both cases byte 9 gives the
position, with `00` for down and `01` for up.

On Bazzite the seat sent about ten reports per second while awake. Moving
it down, up, down and up changed byte 9 from zero to one and back twice
while the battery reading stayed at 168. Reports stop in standby. Keep the
last position and battery until another report arrives, the USB device
disconnects or the session ends.

Byte 8 in a status report is a raw battery reading. A battery swap gave
two reference points, 156 for 54% and 180 for 60%. KAT Walk estimates
the percentage as `raw / 4 + 15`. The exact curve is unknown. A cell
that showed 99% on its charger showed 60% in Gateway.

Ignore the zero battery byte in a wake event. The initial type `02`
reply with `04` at offset 3 also contains no known battery reading.
The test seat never sent a type `32` firmware report.

## Armband

Type `40` with `00` at offset 3 carries the battery percentage in byte 7
and heart rate in beats per minute in byte 9. A zero pulse means there’s
no reading yet.

## Commands from the PC

These observations describe the Gateway captures. For the exact sequence
KAT Walk sends on Linux, see [the receiver code](../katwalk/daemon.py).

| Purpose | Device | Command |
| --- | --- | --- |
| Keep the base awake | Seat interface | Send 32 zero bytes about 3.5 times per second. |
| Start the sensor stream | Receiver | Gateway sent types `31`, `05` and `21`, then repeated `30`. |
| Set vibration | Receiver | `1f 55 aa 00 00 a1 00 02` followed by a big-endian 16-bit intensity. Zero stops vibration. |
| Enable vibration | Receiver | The capture showed `a1 01 02 00 01` starting at offset 5. |

Gateway used `00a6` for level 1 and `0341` for level 5, roughly 166 units
per level. The seat feedback pulse used `01f4`. The LED brightness command
is still unknown.

### Shutdown

Two Gateway recordings showed the same sequence.

1. Stop the keepalive and the `30` polls.
2. Send `1f 55 aa 00 00 a0 00 02 00 00` to the receiver to request sleep.
3. Send `1f 55 aa 00 00 31` once. The receiver stopped streaming about
   50 ms later.
4. Leave the USB connection open and idle for about 4.6 seconds.
   Gateway then sent `SET_IDLE` to the seat and armband and closed them.

On Linux, KAT Walk sends `a0`, waits 100 ms, sends `31` and waits five
seconds before closing the receiver. The separate [sleeper experiment](../katwalk/io/sleeper.py)
detaches `usbhid` to stop polling. KAT Walk doesn’t run it at shutdown.
