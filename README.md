# Even Speed

An OrcaSlicer plugin against banding on walls and stripes on top surfaces.

Bands on a wall come from the speed changing along it. The set wall speed is often higher than
what the printer reaches on short segments: it speeds up on a straight, brakes at every corner
and never gets to the set value, so the speed saws up and down. Slowing layers down for cooling
adds steps in speed and fan along the height.

The plugin rebuilds the speed the printer really prints at from the G-code (accelerations,
corners, junction speed), measures how much it jumps along each wall, picks the wall speed,
accelerations and cooling that keep it even and applies them to the G-code right after slicing:
you get what slicing again with those settings would give, without slicing again.

**Bambu Lab printers only** for now: the plugin reads the G-code OrcaSlicer writes for them. In the G-code for other
printers it does not find the walls; leave it out of the process there.

| Before | After |
|---|---|
| ![Before](docs/img/es-before.png) | ![After](docs/img/es-after.png) |

OrcaSlicer's Actual Speed view of a 30 mm test cube in Bambu ABS, Bambu Lab H2D, stock
"0.20mm Standard" process. Before: the ABS profile's 12 s minimum layer time slows some layers and
not others, so the walls print at 39 to 199 mm/s depending on the height. After (version 0.1): Even Speed set the
walls to 65 mm/s, the accelerations to 4000 and the minimum layer time to 5 s; 10.9 minutes shorter.

## Five filaments

![Five filaments](docs/img/es-filaments.png)

The same cube cut at mid-height, sliced in OrcaSlicer 2.5.3 with version 0.1 (10 % time limit).
OrcaSlicer fits the colour scale to each file, so compare the colours by the legend. OrcaSlicer
keeps the print time it estimated before the plugin edited the G-code, so its time panel is hidden
here; the times below come from the G-code.

| Filament | What Even Speed set | Print time |
|---|---|---|
| Bambu ABS | walls 65 mm/s, accelerations 4000, minimum layer time 5 s | -10.9 min |
| Generic ASA | walls 130 mm/s; accelerations kept as sliced, lowering them would go over the time limit | +0.8 min |
| Bambu PLA Basic | walls 95 mm/s, overhangs 20 mm/s | +1.4 min |
| Generic PETG HF | walls 15 mm/s, overhangs 10 mm/s, outer wall acceleration 1000 | +1.2 min |
| Bambu TPU 95A HF | walls 65 mm/s, overhangs 10 mm/s, outer wall acceleration 1000 | +2.1 min |

Measurements on six parts per filament: [docs/rules.md](docs/rules.md).

## Order of the plugins

In the Slicing Pipeline Plugin list (process, Others) Even Speed goes after [Curl Anchors](https://github.com/akaspin/orca-curl-anchors),
so that it sees the anchors, and before [Even Time](https://github.com/akaspin/orca-even-time), which fills up the layer times it sees and has to be the last one.

## How it works

Even Speed is a slicing pipeline step. After the G-code is written it measures, for every
wall type, the set and the actual speed and the speed spread (how much the actual speed varies
from segment to segment): over 25 % banding is likely, 12-25 % soft, under 12 % even. Then it
picks the settings that keep the walls even (below) and applies them to the G-code, the way
OrcaSlicer would have sliced with them:

- wall feedrates go to the new wall speed; pieces that were slower (overhangs, small loops)
  keep theirs, never above the new speed;
- the acceleration before each line goes to the new value for its line type;
- the cooling slowdown is undone with the old settings and done again with the new ones, by
  OrcaSlicer's own rule (the fastest lines of a short layer are capped at one speed, down to
  the minimum speed, the outer wall left alone if the profile says so);
- the part fan of each layer is recomputed from the new layer time;
- the pick is made again on the result until it stops changing (two slices on the test cube:
  55, then 65 mm/s), so you get the final speed in one slice.

On a plate with several filaments (ABS and TPU, two nozzles) each filament gets its own pick by
its own rules: the wall speed of the TPU part never follows the ABS part, and the config block at
the end carries one value per nozzle.

Geometry, extrusion, travel and retraction stay as they are; a wipe takes the new speed of the line it ends. A line
`; even_speed_settled: ...` at the top of the G-code lists the applied values, the config block
at the end carries them, and the print time in the header and the progress lines is updated.
OrcaSlicer re-reads the edited file, so the Actual Speed and Actual Flow views
show the result.

While it works, a small panel under the 3D view shows the step and the progress; at the end it
shows the result and hides itself, and a notification repeats it:

![Progress and result](docs/img/es-progress.png)

OrcaSlicer keeps showing the print time it estimated before the plugin, so the real time is the
one in the panel ("time 37m -> 46m"); the printer shows the real time too. Cancelling the slice
stops the plugin and leaves the G-code as sliced.

There is no time limit by default: the walls get the speed that makes them even. A limit can be
set in the settings; it is checked on the result: if the applied settings make the print longer
than the limit allows, the first layer stays as sliced and the top surfaces go faster first, then stay as sliced; then the wall speed goes up in steps of 5 mm/s until it fits; if no wall speed fits, the
accelerations stay as sliced and the walls are tried again; if that does not fit either, the
G-code stays as sliced and the summary says how much time the settings would add.

The cooling slowdown sets the wall speed only when its layers hold at least a quarter of the wall
length. A few short layers (a thin tip, marker dots on a cube) are slowed as usual and do
not pull the whole wall down to their speed.

The presets are never changed: the settings live only in the G-code.

## How the settings are picked

For any material but ABS and ASA: one speed for the outer and inner walls, no higher than set, the lowest of:

- the speed the printer really reaches on the outer wall;
- the speed at which the wall flow stays under 85 % of the filament's max volumetric speed;
- the speed the cooling slowdown already takes the walls to, so it stops changing them with
  height.

Top surfaces get their own speed, for any material: the highest one, not above the set one, at which the
speed along their lines stays even. The lines next to a hole are shorter and never reach a high set
speed, so they leave a stripe across the part as wide as the hole. ABS and ASA also get the top surface
acceleration of the outer wall rule below; for other materials it stays as set. Narrow tops (no line of 10 mm)
stay as sliced.

For ABS and ASA the walls also go no faster than keeps the layers a little above the minimum layer time, so that the cooling
slowdown does not change their speed from layer to layer. A layer too short for that even at the lowest speed is
left to the slowdown, and one that only just makes it holds the walls in part: on a small part a little more or less
time in a layer moves the speed a little, not from one end to the other.

The first layer is slow for the sake of the bed, so it says nothing about the speed of the rest and the pick leaves
it out; the same goes for the layers of "Number of slow layers" and, with parts printed one after another, for the
first layer of every part. The first layer itself is evened too: its surface and wall speeds go down, not below 30 mm/s,
until its lines run evenly. They never go up, and its acceleration stays.

A part with its own wall speed for a range of heights keeps it: the plugin reads it from the G-code, picks the speed of
the rest without it and lowers it only where it is above the picked one. In the G-code such a range cannot be told from
the cooling slowdown where its layers are as short as the minimum layer time.

For every material the overhang speeds come down to the wall speed: the slicer uses them in place of the wall
speed, even when they are faster. Pieces of wall wholly over air, which the slicer prints at the
external bridge speed, are held to the wall speed as well; the bridges keep theirs. The outer wall acceleration is
the lowest one that keeps the wall as even (ABS and ASA: see below), found by re-running the motion model on the slice.

ABS and ASA get the wall speed and the outer wall acceleration picked together: the highest
acceleration at which the wall flow changes no faster than the "Max flow change" setting
(300 mm³/s² by default), and the highest speed at which, at that acceleration, the wall stays
even, does not spend more than a fifth of its length speeding up and slowing down, and no layer
but the odd one at a thin tip gets short enough for the cooling slowdown. Both walls get it; the speed may go up as well. Plus:

- `slow_down_layer_time` comes down to 5 s where it slows walls, so that only tiny layers are slowed down;
- `fan_max_speed` = `fan_min_speed` where the fan changes with height;
- the default acceleration is no higher than 4000, the inner wall gets one of its own instead of 0.

Each rule and the measurements behind it are in [docs/rules.md](docs/rules.md). On printers with
several nozzles or nozzle types (H2D: Standard, High Flow, ...) the plugin reads the settings of
the nozzle the part prints with.

Put the plugin on a stock slice. Copying its values into your presets and running it again is
not needed: it measures the new slice from scratch and may pick a few mm/s differently.

## Requirements

OrcaSlicer 2.5 or newer (tested on 2.5.3 and 2.5.4) and a Bambu Lab printer. Nothing else: OrcaSlicer runs the plugin
itself, nothing to install besides it, no internet needed.

## Install

From Orca Cloud: subscribe to [Even Speed](https://cloud.orcaslicer.com/app/plugins/plugin-hub/3d07405a-b2ca-4c34-a8df-91e220b78946),
sign in to OrcaSlicer with the same account, File -> Plugins -> activate Even Speed, then step 3 below.

From a file:

1. Download `even_speed.whl` from the
   [latest release](https://github.com/akaspin/orca-even-speed/releases/latest).
2. In OrcaSlicer: **File -> Plugins -> Install local plugin**, pick `even_speed.whl`.
3. Process settings, **Others** tab, **Slicing Pipeline Plugin -> Add plugin -> Even Speed**.

Slice: the panel under the 3D view shows the progress and the result. To turn the plugin off,
remove it from the process again.

Building from the source: `python3 build.py` (the wheel goes to `dist/`), `python3 build.py --install`
puts it straight into OrcaSlicer's plugin folder (close OrcaSlicer first).

## Settings

Nothing needs to be set: everything is Auto, picked for each filament on the plate. To change it:
File -> Plugins -> Even Speed -> Config, or Configure in the process's Plugin Configuration section.

![Settings](docs/img/es-settings.png)

The names in the settings window open the same pictures.

| Setting | Default | What it is |
|---|---|---|
| [Extra print time allowed](#extra-print-time-allowed) | no limit | how much longer the print may get |
| [Skip potentially inside details](#skip-potentially-inside-details) | off | walls and floors inside recesses are not slowed |
| [What to change](#what-to-change) | all | speed, accelerations, cooling, top surfaces, first layer (Advanced) |
| [Speed spread goal](#speed-spread-goal) | Auto, 12 % | how even the speed must be (Advanced) |
| [Wall speed range](#wall-speed-range) | Auto | the lowest and the highest wall speed to pick from (Advanced) |
| [Min layer time](#min-layer-time) | Auto | from what layer time the cooling slowdown works (Advanced) |
| [Max flow change](#max-flow-change) | Auto, 300 mm³/s² | ABS and ASA only: how hard the outer wall speeds up and brakes (Advanced) |

The pictures are OrcaSlicer's Actual Speed view of small ABS parts on a Bambu Lab H2D, stock "0.20mm Standard" process: one color = one speed. The minutes are the whole print.

### Extra print time allowed

A percent of the sliced time; empty = no limit, the walls get the speed that makes them even. Over the limit the top surfaces give way first, then the walls go faster, then the accelerations stay as sliced; if
nothing fits, nothing is applied. Here 3 % leaves the top as it was and the walls nearly even.

![Extra print time allowed](docs/img/settings/extra-print-time-allowed.png)

### Skip potentially inside details

With this box ticked the plugin finds the inside of recesses by itself: walls and floors of pockets, holes and boxes that have
the part all around them. They are not slowed for the sake of looks. The outer wall and the inner walls that back it are evened
as before. The plugin cannot tell the bottom of a pocket from the bottom of a vase, so the box is off by default and holds for the
whole plate: tick it when nothing inside is seen. For single places mark them with a filament, below. Recesses less than 1 mm deep
(engraved text) and the first layer do not count.

A 7.7 hour disc with deep pockets: 461 minutes with the box off, 443 with it on, the outside at 85 mm/s in both.

**It takes holes too, also those that something has to fit into.** On the disc below it lets go of every bayonet and bolt hole.
If the part has such holes, leave the box off and mark the pockets one by one.

![Skip potentially inside details](docs/img/settings/skip-potentially-inside-details.png)

### What to change

Speed, accelerations, cooling (the layer time for the slowdown and the fan), top surfaces (their speed and acceleration, only with speed ticked), first layer (its speeds, only lower, only with speed ticked). An unticked part
stays as sliced.

![What to change](docs/img/settings/what-to-change.png)

### Speed spread goal

How much the speed of the outer wall, the top surfaces and the first layer may vary from one piece of a line to the next. Lower = more even and slower. Auto is 12 %: above it bands begin to show.

![Speed spread goal](docs/img/settings/speed-spread-goal.png)

### Wall speed range

The wall speed is picked between these two. Auto: from 20 mm/s for ABS and ASA, 10 for others, up to what the filament's max volumetric speed allows.

![Wall speed range](docs/img/settings/wall-speed-range.png)

### Min layer time

Layers shorter than this are slowed down for cooling (`slow_down_layer_time`). Auto: 5 s for ABS and ASA, the filament preset's own for others. Higher = the walls are picked slower, so that the slowdown does not change them
from layer to layer.

![Min layer time](docs/img/settings/min-layer-time.png)

### Max flow change

ABS and ASA only: how fast the flow of the outer wall may change, and with it the outer wall acceleration. Lower = softer corners, longer stretches of speeding up and a slower wall; higher = sharper.

![Max flow change](docs/img/settings/max-flow-change.png)

The settings are the same for every filament: OrcaSlicer 2.5 keeps no plugin settings in filament
presets. Settings saved by version 0.1 that equal its defaults turn into Auto.

## What to even, and what not

Even walls cost time, so decide by what each surface is for:

| Surface | Even it |
|---|---|
| The outside that is looked at, walls and tops | yes |
| Where parts fit together: holes for bolts, bayonets, pins and bearings, threads, slides, faces that bear on something | yes: the fit depends on it |
| Recesses around those holes, pockets that save plastic, ducts: walls and floors | no: mark them, [below](#marking-places-with-a-filament) |

Example, a disc with 14 bayonet holes, 4 bolt holes and 20 pockets between its ribs: the rim and the 18 holes stay even, the
pockets are marked.

## Marking places with a filament

Where nobody looks and nothing fits (the inside of a pocket, a duct, the back of a part) you can tell the plugins so, place by
place. OrcaSlicer 2.5 has no plugin settings for a place on the part, so a copy of the filament stands in for them. It
works the same in Even Speed and [Even Time](https://github.com/akaspin/orca-even-time).

1. **Copy the filament.** Take the filament the part prints with, save it as a user preset under another name (for
   example `ABS - unseen`) and write in its **Notes** tab, a line for each plugin to switch off:

       even_speed: off
       even_time: off

2. **Add it to the project** as one more filament. Give it a colour you see well on the part, and on a printer with two
   nozzles the same nozzle as the filament of the part.
3. **Mark the places** with it, either way:
   - **a modifier**: right click the part, Add Modifier, a box or any other shape around the place, and choose the marking filament for it
     in the object list. Best for pockets and whole regions, easy to move, and the part keeps its XY size compensation;
   - **colour painting** (the brush in the toolbar) for faces a box does not fit. OrcaSlicer switches the XY hole and contour
     compensation off for a painted part.
4. **Slice.** The plugin has to be in the Slicing Pipeline Plugin list. The preview shows one filament and no filament changes.

The marking filament never prints: right after the part is cut into layers the plugin puts the marked places back into
it, and OrcaSlicer builds the walls as if nothing had been marked. No filament change, no purging, no seam inside the
wall. It must not be the filament of a whole part.

| Note | What the plugin does in the marked places |
|---|---|
| `even_speed: off` | Even Speed does not slow them down and does not measure them: they print at the speed they were sliced with, or at the new one if that is faster |
| `even_time: off` | Even Time slows them first, down to 10 mm/s, where a layer is short of time; the tower takes only what is left. Often none is needed |

**A mark goes straight through the walls.** A spot on the outer wall takes the inner walls behind it too, square to the wall,
down to the innermost one, however thin the modifier or the paint is. It ends where the spot ends: a line that runs on past it is cut
there, and the rest is evened as before. An inner wall that also backs a visible outer wall (a thin rib marked on one side) is
evened: its bumps show through. Spots and gaps shorter than 1 mm along the line are passed over.

**Without the plugin such a project prints with real filament changes and a purge tower.** If you remove the plugins
from the process, take the marks off too. The preview tells: with the plugins working the second filament uses 0 g.

## Tests

    python3 -m pytest tests

## License

MIT, see [LICENSE](LICENSE).
