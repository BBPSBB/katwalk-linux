# Walking, calibration and profiles

[Calibrate in VR](#calibrate-in-vr) · [Game profiles](#game-profiles) · [Live readings](#live-readings) · [Session history](#session-history)

## Calibrate in VR

Close your game and connect your headset. On your PC, click the **Tuning**
tab at the top of the KAT Walk window, then click **Calibrate in VR**.

Calibration works with or without a session. If you’ve already started
one, leave it running. Practice steps won’t count toward your totals.

1. Put on your headset. Stand with both feet flat and look straight ahead.
   Point your right controller at **Recenter** and squeeze the trigger.
2. Choose **Start calibration**. If you just want to try your current
   settings, choose **Practice** instead.
3. Follow the prompts in your headset. The guide moves on to the next
   pace automatically.

### How to walk during calibration

**Feet planted.** Keep your feet still while you shift your weight and
look around. This teaches KAT Walk how much you move when you’re standing still.

**Small steps.** Take a few short steps forward, as if you were edging
closer to something in the game. KAT Walk checks that both shoes register.

**Natural walk.** Walk straight ahead at your usual pace. If your toes
point out, let them. The guide measures the angle of each shoe so you
can walk straight without forcing your feet parallel.

**Brisk walk.** Walk as fast as you comfortably can without running.
This is the pace you’ll use to reach full walking speed in the game.

### Try it on the track

Walk normally, pick up the pace, then run and stop. **Game stick 100%**
means you’re pushing the virtual stick all the way forward. You can reach
100% while walking. Look for **Sprinting** to see when KAT Walk detects a run.

![The practice track panel shows Sprinting. Both green bars have passed their markers.](practice.png)

| What you notice | What to try |
| --- | --- |
| An easy walk already gives you 100% | Lower **Walking multiplier**. Raise it if you have to work too hard to reach full speed. |
| You drift while standing still | Raise **Movement filter**. Lower it if the game misses small steps. |
| You keep moving after you stop | Raise **Responsiveness**. Turn it down if movement feels jerky. Calibration leaves this setting alone. |
| A brisk walk triggers a sprint | Raise **Sprint speed** a little, then walk again. |
| You run but the panel still says **Walking** | Look at the two bars. Lower **Sprint speed** if the speed bar falls short of its mark. Lower **Sprint cadence** if the cadence bar falls short. |

When you stop, **Last stride** shows your last two steps. You can adjust
the settings and see whether those same steps would trigger a sprint.

**Saved** shows what you started with. **New** shows what you’re trying.
Choose **Save** to keep the changes and leave the room. **Cancel** lets
you start over. Choose **Exit** on the start screen to leave without saving.

### When does a sprint start?

Take two fast steps in a row, one with each foot. Both must reach
**Sprint speed**. **Sprint cadence** sets how quickly you need to take
those steps, in steps per minute.

The guide sets sprint speed just above the fastest pace you managed with
**both** feet during the brisk walk. Suppose your fastest pair was 4.4 and
8.3 km/h. Only one foot reached 8.3, so the guide suggests 4.5 km/h.
It sets cadence from the slowest part of your brisk walk.

Practice always lets you test sprinting. To use it in a game, first check
which button the game expects you to hold.

## Game profiles

Start playing with the defaults. When KAT Walk recognizes a game, its
name appears on **Live** and on your wrist. To change how that game feels,
raise your left wrist and select **Profile** with the right trigger.
You can also open **Tuning** on the desktop.

![The wrist panel shows the game name, walking multiplier, sprint controls and Recenter.](wrist.png)

1. Check the game name. Adjust **Walking multiplier** and try a few steps.
   On the desktop, the change takes effect when you release the slider.
2. If the game supports holding a button to run, select that button and
   turn on **Automatic sprint**. New games start with it off. A left stick
   click might make you run in one game and crouch in another.
3. Choose **Save** to use these settings next time, or **Revert** to undo
   your changes. To remove the game’s custom settings later, choose
   **Use shared settings**.

KAT Walk holds the sprint button between steps and releases it when you slow
down or stop. The game decides how fast you run. Raising the walking
multiplier won’t make sprinting easier to trigger.

### Which settings carry over?

| Applies to | Settings |
| --- | --- |
| The game’s profile | Walking multiplier, automatic sprint and the button to hold |
| All games | Movement filter, responsiveness, shoe angles, sprint speed and cadence |

Saving in VR calibration updates your personal settings and the walking
multiplier in your shared profile. Games with their own saved multiplier keep it.

![Tuning shows BRINK Traveler using shared settings. The virtual stick is at 73%.](tuning.png)

**Save** and **Revert** also apply to personal settings you’ve changed.
You can still select a game in **Tuning** after you close it. Quitting
KAT Walk discards unsaved changes.

KAT Walk matches games by the name they give OpenXR. Two games that report
the same name share settings. If there’s no useful name, choose a profile
yourself in **Tuning**. With the game closed, **Save As** creates a profile
with automatic sprint off. You can always return to the default profile.

## Live readings

**The dashed arrow** points where your body faces. **The solid arrow**
points where you’re moving. Halfway to the edge means half the left stick’s
range. The arrow shows what the treadmill sends before you move the stick
with your thumb.

**Locomotion speed** controls the stick. At 2.5 km/h you get half input,
and at 5 km/h you get full input. Your character’s speed depends on the game.
Select **Details** to compare each shoe with the stick. **Deck** brings
the treadmill view back.

**Shoe motion** on Tuning shows how much the faster shoe is sliding on
the deck. The number comes straight from the sensor. The first mark is
where a slide starts to move you. Until it reaches the second mark,
you keep moving in the previous direction relative to your body.
Past that mark, your foot can steer again.

**Heart rate** appears when the armband wakes up. **Waiting** means the
band is on but hasn’t sent a fresh pulse yet. Its readings disappear after
five seconds without a signal. The seat keeps its last position and battery
estimate while it sleeps.

### Recenter or move the wrist panel

If walking straight takes you sideways, face forward and select **Recenter**
on any wrist tab. To move the panel, open **Setup** on your wrist, unlock
**Drag lock**, point at the panel and hold grip. Release it where you want
the panel to sit. If it disappears too soon, increase **Wrist hide distance**
in the desktop app.

## Session history

In the KAT Walk desktop app, click the **Live** tab, then **Stop Session**.
Open the **History** tab and click **Timeline**
to see where you sped up, slowed down or paused. If you wore the armband,
you can see your heart rate at the same point in the walk.

![Walking speed and heart rate over a session, with two breaks.](history.png)

KAT Walk estimates distance and speed from your shoes. Doubling the walking
multiplier won’t double your distance in History. Active time excludes
pauses, gaps in tracking and time spent using auto-walk while standing still.

KAT Walk saves these records on your PC. The charts combine nearby readings
to save space, so a brief peak can appear in the summary without showing
up on the chart. A dash means there’s no reading for that session.

Use the trash button to delete one session. **Clear All** deletes every
session and its charts, including those on other pages. Both ask you to confirm.

## Recording sensor data

If you need to record a movement to troubleshoot it, choose **Setup →
Motion Capture → Start Capture**. Follow the countdown and movement prompts.
You can skip a movement or stop early. Recording won’t change your settings.

During a session, your movements still reach the game. Outside a session
you can record without a headset or a game. If tracking drops or you close
the recording window, KAT Walk keeps what it recorded in the
`recordings/` folder and shows you the file name.
