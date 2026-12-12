# Even Speed

An OrcaSlicer plugin against banding on walls.

Bands on a wall come from the speed changing along it. The set wall speed is often higher than
what the printer reaches on short segments: it speeds up on a straight, brakes at every corner
and never gets to the set value, so the speed saws up and down. Slowing layers down for cooling
adds steps in speed and fan along the height.

The plugin rebuilds the speed the printer really prints at from the G-code (accelerations,
corners, junction speed), measures how much it jumps along each wall and evens it out.

| Before | After |
|---|---|
| ![Before](docs/img/es-before.png) | ![After](docs/img/es-after.png) |

OrcaSlicer's Actual Speed view of an ABS part with a wavy wall, Bambu Lab H2D, stock
"0.20mm Standard" process. Before: outer wall set to 200 mm/s, prints at 104 mm/s on average,
speed spread 30 %. After: capped at 60 mm/s, speed spread 11 %, 2 minutes longer.

## Two parts

**Even Speed**, a slicing pipeline step. After the G-code is written it measures, for every
wall type, the set and the actual speed and the speed spread (how much the actual speed varies
from segment to segment): over 25 % banding is likely, 12-25 % soft, under 12 % even. When
evening out is on, it gives every loop of the outer wall (and, if you pick it, of the inner
wall) one feedrate: the one the printer really reaches there. The feedrate is only ever
lowered; after the wall the original one comes back; other lines are left alone. The extra time
is capped (10 % by default). A line `; even_speed: ...` at the top of the G-code sums it up. On
Bambu printers OrcaSlicer re-reads the edited file, so the Actual Speed and Actual Flow views
show the result; the total print time in the preview is not recomputed.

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

Slice again with the suggested settings and run it once more: the second pass works from a slice
without the cooling slowdown and settles the speed.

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
| Even out the speed | on | edit the G-code; off = analysis only |
| Walls | outer | outer, or outer and inner |
| Max extra print time | 10 % | how much time the slowdown may cost |
| Max flow change (ABS/ASA) | 300 mm³/s² | how fast the outer wall flow may change; sets the suggested outer wall acceleration |

## Tests

    python3 -m pytest tests
