# Even Speed

An OrcaSlicer plugin against banding on walls.

Bands on a wall come from the speed changing along it. The set wall speed is often higher than
what the printer reaches on short segments: it speeds up on a straight, brakes at every corner
and never gets to the set value, so the speed saws up and down. Slowing layers down for cooling
adds steps in speed and fan along the height.

The plugin rebuilds the speed the printer really prints at from the G-code (accelerations,
corners, junction speed), measures how much it jumps along each wall, picks the wall speed,
accelerations and cooling that keep it even and applies them to the G-code right after slicing:
you get the same G-code as slicing again with those settings, without slicing again.

| Before | After |
|---|---|
| ![Before](docs/img/es-before.png) | ![After](docs/img/es-after.png) |

OrcaSlicer's Actual Speed view of a 30 mm test cube in Bambu ABS, Bambu Lab H2D, stock
"0.20mm Standard" process. Before: the ABS profile's 12 s minimum layer time slows some layers and
not others, so the walls print at 39 to 199 mm/s depending on the height. After: Even Speed set the
walls to 65 mm/s, the accelerations to 4000 and the minimum layer time to 5 s; 10.9 minutes shorter.

## Five filaments

![Five filaments](docs/img/es-filaments.png)

The same cube cut at mid-height, sliced in OrcaSlicer 2.5.3 with the plugin's default settings.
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

## Two parts

**Even Speed**, a slicing pipeline step. After the G-code is written it measures, for every
wall type, the set and the actual speed and the speed spread (how much the actual speed varies
from segment to segment): over 25 % banding is likely, 12-25 % soft, under 12 % even. When
evening out is on, it applies the settings the Optimize settings button would suggest (below)
to the G-code, the way OrcaSlicer would have sliced with them:

- wall feedrates go to the new wall speed; pieces that were slower (overhangs, small loops)
  keep theirs, never above the new speed;
- the acceleration before each line goes to the new value for its line type;
- the cooling slowdown is undone with the old settings and done again with the new ones, by
  OrcaSlicer's own rule (the fastest lines of a short layer are capped at one speed, down to
  the minimum speed, the outer wall left alone if the profile says so);
- the part fan of each layer is recomputed from the new layer time;
- the pick is made again on the result until it stops changing (two slices on the test cube:
  55, then 65 mm/s), so you get the final speed in one slice.

Geometry, extrusion, travel, retraction and wipes stay as they are. A line
`; even_speed_settled: ...` at the top of the G-code lists the applied values, the config block
at the end carries them, and the print time in the header and the progress lines is updated.
On Bambu printers OrcaSlicer re-reads the edited file, so the Actual Speed and Actual Flow views
show the result.

The time limit is checked on the result: if the applied settings make the print longer than the
limit allows, the wall speed goes up in steps of 5 mm/s until it fits; if no wall speed fits, the
accelerations stay as sliced and the walls are tried again; if that does not fit either, the
G-code stays as sliced and the summary says how much time the settings would add.

The cooling slowdown sets the wall speed only when its layers hold at least a quarter of the wall
length. A few short layers (a thin tip, marker dots on a cube) are slowed by Orca as usual and do
not pull the whole wall down to their speed.

**Optimize settings**, a button: Plugins -> even_speed -> the run icon on the Optimize settings
row. It takes the analysis of the last slice and lists preset changes: setting, old and new
value, why.

![Optimize settings](docs/img/es-optimize.png)

For any material it suggests one speed for the outer and inner walls, the lowest of:

- the speed the printer really reaches on the outer wall;
- the speed at which the wall flow stays under 85 % of the filament's max volumetric speed;
- the speed the cooling slowdown already takes the walls to, so it stops changing them with
  height.

It brings the overhang speeds down to the wall speed: the slicer uses them in place of the
wall speed, even when they are faster. For the outer wall acceleration it suggests the lowest one that keeps the wall as even, found
by re-running the motion model on the slice.

ABS and ASA get the wall speed and the outer wall acceleration picked together: the highest
acceleration at which the wall flow changes no faster than the "Max flow change" setting
(300 mm³/s² by default), and the highest speed at which, at that acceleration, the wall stays
even, does not spend more than a fifth of its length speeding up and slowing down, and no layer
gets short enough for the cooling slowdown. The speed may go up. Plus the measured ranges:

- `slow_down_layer_time` 5 s, so that only tiny layers are slowed down;
- `fan_max_speed` = `fan_min_speed`, so the fan does not change with height;
- accelerations: default 3000-4000, inner wall not 0.

With evening out on, the G-code already has these values; Apply only puts them into the presets
so the next slice starts from them.

Each rule and the measurements behind it are in [docs/rules.md](docs/rules.md). Apply writes the
ticked rows into the process and filament presets and leaves them unsaved: save them yourself
and slice again. On printers with several nozzles or nozzle types (H2D: Standard, High Flow, ...)
the presets keep one value per nozzle variant; the plugin reads the values of the nozzle the part
printed with and writes only that nozzle's entries, the other variants keep theirs.

## Requirements

OrcaSlicer 2.5 with plugin support (tested on 2.5.3). No Python dependencies.

## Install

    python3 build.py --install

Restart OrcaSlicer. Or build with `python3 build.py` and install `dist/*.whl` through
Plugins -> Install plugin.

## Use

In the process settings, Others tab, add **Even Speed** to `slicing_pipeline_plugin`. Slice, check
the Actual Speed view, then press Optimize settings if you want the presets changed too.

With [Curl Anchors](https://github.com/akaspin/orca-curl-anchors), list Curl Anchors first and
Even Speed second, so the analysis sees the anchors.

## Settings

Plugins -> even_speed -> Config, or Configure in the process's Plugin Configuration section:

![Settings](docs/img/es-settings.png)

| Setting | Default | Meaning |
|---|---|---|
| Change the G-code | on | apply the settings to the G-code right after slicing; off = analysis and the button only |
| What to change | all three | wall speed, accelerations, cooling (layer time for the slowdown and the fan); an unticked part stays as sliced and the button does not suggest it |
| Max extra print time | 10 % | checked on the result; over it, faster walls, then accelerations as sliced, otherwise nothing is applied |
| Speed spread goal | 12 % | how even the outer wall speed must be; lower = more even and slower |
| Wall speed range | 20-300 mm/s | the walls never go slower or faster than this |
| Min layer time | 0 = auto | `slow_down_layer_time`: auto = 5 s for ABS/ASA, the preset's own for other filaments; a number sets it for any filament |
| Max flow change (ABS/ASA) | 300 mm³/s² | how fast the outer wall flow may change; sets the outer wall acceleration |
| Cooling slowdown | as OrcaSlicer | how a short layer is stretched: as OrcaSlicer (its fastest lines capped at one speed), or hidden lines first (infill first, then surfaces and bridges, then inner walls, the outer wall last) |

The defaults are what the rules in [docs/rules.md](docs/rules.md) were measured with; change them
only for a reason. "Hidden lines first" is not something OrcaSlicer can slice: the G-code then
differs from any slice, and the button still suggests the preset values (OrcaSlicer's own
slowdown will apply when you slice with them).

## Tests

    python3 -m pytest tests

## License

MIT, see [LICENSE](LICENSE).
