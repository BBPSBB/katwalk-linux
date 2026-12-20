# Set up KAT Walk

[Install the app](../README.md#quick-start) · [Game settings](#game-environment) · [Troubleshooting](#troubleshooting) · [Updates](#updating)

Open KAT Walk on your PC and click the **Setup** tab at the top of the
window. If all three checks say **Ready**, skip to [game settings](#game-environment).

## Connect the treadmill

1. Plug the base into your PC, turn it on and choose **Check Again**.
   KAT Walk normally recognizes the receiver, seat and armband on its own.
2. If you see **Enable Device Access**, select it and approve the request
   to install the [USB rules](../udev/70-katvr.rules).
   Unplug and reconnect the USB cable if Setup asks you to.
3. If KAT Walk can’t recognize a part, choose [Identify device…](HARDWARE.md#device-detection).

## Build tools

The OpenXR layer is the part of KAT Walk that runs inside a game. Setup
builds it on your PC. Choose the option that fits your desktop.

### Bazzite and other desktops with Distrobox

If you already have a Distrobox with the tools listed below, enter its
name in **Distrobox name** and choose **Build and Install**.

To create one, open a terminal on your desktop and run these two commands.
The first creates a container called `katwalk-build`. The second finishes
setting it up and prints the version of Make.

```sh
distrobox create --name katwalk-build --image docker.io/library/debian:stable --additional-packages "build-essential libvulkan-dev"
distrobox enter --name katwalk-build -- make --version
```

Enter `katwalk-build` in **Setup** and choose **Build and Install**.
KAT Walk remembers the name for updates. You won’t need to open a terminal
or enter the container to play.

### Desktops with the tools already installed

If your desktop has `make`, `g++`, Vulkan headers and the static libraries
for `libstdc++` and `libgcc`, leave **Distrobox name** empty and choose
**Build and Install**.

[![Setup with katwalk-build entered and WiVRn enabled. The paths in this example depend on where WiVRn is installed.](setup.png)](setup.png)

## Game environment

**Does your game need launch settings?**

- **Native Linux OpenXR games** usually work as soon as the layer is installed.
- **Proton games that use the Steam Linux Runtime** need the settings below.
  This can include games you launch through Heroic.
- **OpenVR games** need xrizer or OpenComposite to work with OpenXR.
  If the game also runs through Proton, check the Proton settings too.

### Copy the settings for a Proton game

1. On the **Setup** tab, scroll down to **Game environment**. If you use
   WiVRn, check **Use WiVRn**. Click the **Live** tab at the top of the
   KAT Walk window, then click **Open WiVRn**. In the headset, open WiVRn
   and select your PC. Wait for **Headset connected** on the **Live** tab,
   then return to **Setup**.
   **WiVRn settings included** means you can copy everything from KAT Walk.
2. Use the values on your own screen. Your paths may differ from the screenshot.
   If your game already has a `PRESSURE_VESSEL_FILESYSTEMS_RW` entry,
   paste its value into **Existing paths** first. This keeps the game’s
   current folders and adds the ones KAT Walk needs.
3. Choose the format for your launcher, save the settings there and restart
   the game.

| Launcher | What to copy |
| --- | --- |
| Steam | Choose **Steam launch options** and paste the line into the game’s launch options. Keep any unrelated flags and use `%command%` only once. |
| Heroic or another launcher with separate fields | Choose **Environment variables**. Enter each name as shown. Use **Copy Value** for the matching value. If a name already exists, update it. |

If you installed your launcher through **Flatpak**, check that its permissions
allow it to read the OpenXR runtime and layer files and read and write
`/tmp/katwalk`. Launch options can’t grant those permissions.

[Start a session and check movement](../README.md#start-playing)

## Troubleshooting

### The treadmill won’t connect

| What you see | What to do |
| --- | --- |
| **Treadmill** needs attention | Check base power and USB, then select **Check Again**. If a device needs identification, [choose its role](HARDWARE.md#device-detection). |
| **No signal** | Move the named sensor to wake it. A shoe can be asleep even when its battery is charged. |
| **Invalid data** | The sensor is sending readings KAT Walk can’t use. If they persist, the app tries to reconnect the receiver once. Choose **Reconnect receiver** to try again. If you identified the receiver yourself, reconnect its USB cable. |

If either shoe or the direction sensor stops reporting, KAT Walk stops
moving your character and cancels auto-walk. Movement resumes when all
three report again.

### I can’t start calibration

Read the message above **Calibrate in VR** on **Tuning**. Close any running
game, finish motion capture and check the three rows in **Setup**.
With WiVRn enabled, wait for **Headset connected** on **Live**.
If the room still won’t open, check the [VR requirements](../openxr-driver/README.md#calibration).

### My game opens on the monitor

Check that the headset is connected and the game is set to VR mode.
If it uses Proton, recheck the [launch settings](#game-environment) and
the launcher’s Flatpak permissions.

### My game opens in VR but I can’t walk

- **Live still says Ready · waiting for a game.** Check **Setup → OpenXR
  layer** and restart the game. For an OpenVR game, check that xrizer
  or OpenComposite is running it through OpenXR.
- **Live shows the game.** Walk a few steps and look for the solid arrow.
  If it moves, try walking with the physical left stick. If that doesn’t
  work either, enable smooth movement in the game.

### I can’t see the wrist panel

Turn your left wrist toward your face and bring it closer. If the panel
appears, increase **Wrist hide distance** in **Setup**. The wrist panel
requires a Vulkan OpenXR session. You can still recenter from **Live**.

### WiVRn stays minimized

Use the window switcher or system tray. To bring the dashboard back from
**Live**, KAT Walk uses `xdotool` on X11 or `kdotool` on Plasma Wayland
when available.

### My profiles won’t load

KAT Walk keeps a backup in `~/.config/katwalk/profile-backups/` by default.
If the settings file is damaged, the app keeps a copy with `.damaged-` in
its name and restores the backup. Without a backup, it loads the defaults.
If both files are damaged, you’ll need to repair the settings file before
you can save again.

## Updating

1. Close the game, choose **Stop Session**, then **Quit**.
2. Update the folder you installed from. If you cloned the repository,
   run `git pull --ff-only` there. Run `python3 install_desktop.py` again.
3. Reopen **Setup**. Choose **Update Layer** or **Repair Layer** if offered.
   Setup keeps a copy of the previous library in `katwalk/layer-backups/`
   under your user data folder.

To remove the app menu entry, run `python3 install_desktop.py --uninstall`
from the original folder. Your profiles, history, Python environment, USB
rules and [OpenXR layer](../openxr-driver/README.md) stay in place.
