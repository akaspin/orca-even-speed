# Why the walls band, and the rules Even Speed applies

Even Speed does not trust the speed the preset asks for. It rebuilds what the printer really
does, segment by segment, from the sliced G-code: acceleration, deceleration and the corner
speed limit. That gives the Actual Speed of every wall segment, the same quantity Orca shows in
its Actual Speed view. All rules below were measured that way, then checked by re-slicing.

## How to read the numbers

- **Speed spread** is the coefficient of variation of the actual speed over the segments of
  one wall type: above 25 % banding is likely, 12–25 % is soft, below 12 % the wall is even.
- **Set speed is not actual speed.** `outer_wall_speed = 200` is a wish. On short segments
  (curves, arcs, small details) the planner never gets there; cooling may slow whole layers
  down. Only the actual speed tells what the nozzle did.
- **Pieces the slicer slows on purpose are left out of the spread.** Overhanging wall pieces
  and bridges get their own lower speed. A wall piece whose feedrate is well below the usual
  one of its layer is not banding, and no speed cap should chase it.

## One wall speed {#one-wall-speed}

Reference case: a large ABS plate on a Bambu H2D (walls 200 mm/s set, accelerations
4000/2000), outer wall spread 47 %, visible bands. Three fixes were sliced and measured:

| Change | Outer wall spread |
|---|---|
| keep the outer wall out of the cooling slowdown | 46.7 % |
| outer wall acceleration 2000 → 4000 | 46.6 % |
| outer wall speed 200 → 100 | **34.6 %** |

Neither the acceleration nor the cooling switch moves the spread. Only bringing the set speed
down to what the planner reaches does. Bambu's own quality presets for the H2D come to the same
answer: outer wall 60 mm/s against 200 in Standard.

The rule: give both wall types one speed, the reachable one. Even Speed picks it from the
measured curve of spread against speed cap, within the time limit if one is set. On the reference plate the
curve is smooth, with no knee:

| Cap, mm/s | Outer wall spread | Extra time |
|---|---|---|
| none | 56.5 % | 0 |
| 100 | 41.3 % | +20 min |
| 60 | 25.5 % | +59 min (9.4 %) |
| 40 | 14.7 % | +113 min |

90 % of the outer wall segments there are shorter than 1 mm, so no per-segment trick helps:
only a common cap does. The pick sets it as `outer_wall_speed` = `inner_wall_speed` and applies it to
the G-code (last section). For ABS and ASA the common speed may also be higher than the set one
([Speed and acceleration together](#speed-and-acceleration-together)).

## Cooling {#cooling}

The cooling slowdown (`slow_down_layer_time`) stretches every layer shorter than the threshold.
With ABS profiles at 12 s, large plates get layers that are slowed and layers that are not: the
wall speed changes with height, which bands as well. The rule: lower the threshold until it
catches only tiny layers (5 s; Bambu's generic ABS uses 3 s). The part-cooling fan does the same
through the fan range: for ABS keep `fan_max_speed` = `fan_min_speed`, so the fan does not change
with layer time.

These two settings are changed only for ABS and ASA: the values come from ABS work. For
other materials the slowdown is handled through the wall speed (next section).

## Walls and the cooling slowdown {#cooling-walls}

On small parts the slowdown does more than stretch a few layers: it sets the wall speed on most
of them. The same part (80 x 30 x 20 mm, H2D, "0.20mm Standard", outer wall 200 mm/s) prints
its outer wall at:

| Filament preset | Layer time | Wall speed in the G-code |
|---|---|---|
| Bambu PLA Basic | 4 s | 200 mm/s |
| Generic PC | 2 s | 200 mm/s |
| Bambu ABS | 12 s | 106 mm/s, 110-118 on the top layers |
| Generic PETG HF | 25 s | 50 mm/s, 55-63 on the top layers |

Where the slowdown sets the walls, it also changes them with height as the layers change. The
rule, for any material but ABS and ASA: no faster walls than the speed the slowdown takes them to. Then the
slowdown has nothing to cut on the walls, and the wall speed stays the same from bottom to top.
The cooling time itself stays as the filament preset has it. The rule holds only where the slowed layers
have at least a quarter of the wall length: a few short layers do not slow the whole wall down.

For ABS and ASA the cooling time comes down to 5 s instead, and the G-code step undoes the old slowdown
(last section), so the walls need not follow it: the test cube in Bambu ABS goes from 39-199 mm/s by height
to 65 mm/s everywhere and prints 10.9 min faster (version 0.1).

## Flow headroom {#flow-headroom}

The slicer caps every line so its flow stays under the filament's
`filament_max_volumetric_speed` (Bambu Studio `GCode.cpp`: `speed = min(speed,
max_volumetric_speed / mm3_per_mm)`), so the G-code never asks for more. But the walls can run
right at that limit: on the same part the inner wall (300 mm/s) peaks at 96 % of the limit with
Bambu PLA Basic, 94 % with Generic PC and 100 % with TPU 95A HF. Where the speed jumps along
the wall, the flow jumps up to the limit and back.

The rule: one wall speed at which the wall flow peak stays under 85 % of the filament's
limit. 85 % is a working margin, not a measured threshold: the real limit of a spool is found
with the slicer's max volumetric speed calibration.

## Overhang speeds {#overhang-speeds}

Bambu Studio puts the overhang speed in place of the wall speed and does not cap it at the wall
speed (`GCode.cpp`, `get_overhang_degree_corr_speed`). With "0.20mm Standard" the overhang speeds
are 50 / 30 / 10 mm/s. Once the walls go below them, the overhanging pieces run faster than the
wall. Measured on a 30 mm cube with a 14 mm horizontal hole, Generic PETG HF: walls at 15 mm/s,
the top of the hole at 22-34 mm/s, outer wall spread 30.5 %; with the overhang speeds brought
down to the wall speed, 5.4 %.

The rule: no overhang speed above the wall speed. A speed given in percent is a share of the wall
speed and comes down by itself; 0 means the wall speed.

A piece of wall wholly over air (`; FEATURE: Overhang wall`) is another case: OrcaSlicer starts it
at the external bridge speed, 50 mm/s by default, whatever the walls run at (`GCode.cpp`,
`_extrude`, `erOverhangPerimeter`). On a latticed box with the walls brought to 45 mm/s, 20 m of
such pieces stayed at 50. Even Speed holds them to the wall speed in the G-code; the bridge speed
setting is not touched, so bridges print as set.

## Acceleration from the slice {#acceleration-from-the-slice}

For materials without measured acceleration ranges, Even Speed does not guess them. Once the
wall speed is known, it re-runs the motion model on the outer wall with lower accelerations
(steps of 500 mm/s², not below 1000) and picks the lowest one at which the wall stays as even as
now (speed spread within 2 points) and the time stays within 2 % of the print. A lower
acceleration means the flow in the nozzle changes more slowly when the head speeds up and
slows down. It is lowered only when it saves at least 1000 mm/s². The model plans the wall
lines without their joins to other lines, so the result is an estimate.

## Speed and acceleration together (ABS, ASA) {#speed-and-acceleration-together}

The wall speed, the outer wall acceleration and the flow are tied together:

- **Flow = speed × line section.** The section of a wall line is fixed, so the flow follows the
  speed: wherever the speed drops at a corner or a wave, the flow drops with it.
- **Acceleration sets how fast the flow changes:** acceleration × section, mm³/s². A lower
  acceleration changes the feed more gently, but the speed-up and slow-down stretches get
  longer (speed² / 2 × acceleration), and on a wavy wall the speed never settles.
- **Speed sets the layer time.** A layer shorter than `slow_down_layer_time` gets stretched by
  the slicer, which slows everything on it, and the wall changes speed with height again.

So for ABS and ASA the two are picked together, by re-running the motion model on the walls of
the slice:

1. Acceleration: the highest one, in steps of 500, at which the outer wall flow changes no
   faster than the limit (setting "Max flow change", default 300 mm³/s²). For a 0.4 mm nozzle,
   0.2 mm layer (section 0.0716 mm³/mm) that is 4000 mm/s².
2. Speed: the highest one, in steps of 5, between 20 and 300 mm/s, at which, at that acceleration:
   - the outer wall stays even: speed spread by length within 12 % (or 1 point above what the
     geometry gives at 20 mm/s);
   - at most 20 % of the outer wall length is spent speeding up or slowing down;
   - no layer gets shorter than 1.3 × 5 s = 6.5 s by the motion model, except layers that are
     that short at any speed. A layer the cooling slowdown already stretched counts with its
     other lines back at their configured speed, also when its walls kept theirs (the outer wall
     exempt from the slowdown, `dont_slow_down_outer_wall`): otherwise marker dots on top of a
     cube, slowed to the minimum speed in every other line, held its walls at 20 mm/s. The
     slicer's own layer time runs about
     20 % shorter than the model's: on the 30 mm cube Bambu Studio started slowing layers at
     a model time of 6.2 s. Layers with 1 % of the outer wall or less between them do not hold the
     rest back, the cooling slowdown takes care of them: one layer at the tips of eight posts, 0.02 %
     of the wall, held a plate of 20 parts at 25 mm/s and 18.5 hours instead of 55 mm/s and 12.
   - the flow peak stays under 85 % of the filament's max.

The wall speed may go up as well as down. Spread by length, not by piece: the same wall cut
into more pieces gives the same number, so the pick does not depend on how the slicer split
the lines.

Measured on two ABS parts (H2D, 0.20mm Standard, Bambu ABS), checked by slicing in Bambu Studio:

| Part | Stock | Picked | Real slice at the pick |
|---|---|---|---|
| 30 mm cube, Ø14 hole | 200 / 5000, 34.0 min, 148 of 149 layers slowed | 1st pass 60 / 4000 (24.3 min, 0 slowed), 2nd pass 70 / 4000 | 70 / 4000: 22.8 min, 0 slowed, 5 % ramping |
| 78 mm oval with a wave | 200 / 5000, 30.0 min, spread 32 % | 55 / 4000 from any slice | 33.2 min, spread by length 6 %, 17 % ramping, 0 slowed |

Seven ABS parts, sliced in Bambu Studio three times each (stock, with the first and with the
second pass of the pick). The spread the pick predicts and the real slice at the pick agree on
every part (spread by length, the slicer's own slowdowns left out):

| Part | Stock: walls, time, spread | Picked (2nd pass) | Time | Spread predicted / real |
|---|---|---|---|---|
| 30 mm cube, Ø14 hole | 200 / 5000, 34.0 min, 28 % | 70 / 4000 | 22.9 min | 0.5 / 0.5 % |
| 78 mm oval with a wave | 200 / 5000, 30.0 min, 24 % | 55 / 4000 | 33.2 min | 6.2 / 6.1 % |
| 15 mm PTFE tube holder, 5 mm tall | 200 / 5000, 5.7 min, 4 % | 50 / 4000 | 3.7 min | 3.6 / 3.6 % |
| 48 mm brake bleed spacer | 200 / 5000, 27.5 min, 9 % | 45 / 4000 | 17.9 min | 2.9 / 2.9 % |
| 100 mm rounded body | 200 / 5000, 27.1 min, 22 % | 110 / 4000 | 29.0 min | 8.2 / 7.8 % |
| 84×126 mm thin grid plate, 4 mm | 200 / 5000, 11.6 min, 12 % | 175 / 4000 | 13.2 min | 11.9 / 11.9 % |
| 92 mm spool adapter, 60 mm tall | 200 / 5000, 80.3 min, 13 % | 100 / 4000 | 95.4 min | 11.4 / 11.4 % |

The same parts in OrcaSlicer 2.5.3 (filament with `dont_slow_down_outer_wall` on), first pass
from the stock slice, spread by length predicted at the pick and measured in the second-pass slice:

| Part | Stock spread | Pick | Predicted / real | Time |
|---|---|---|---|---|
| 30 mm cube, Ø14 hole | 26.3 % | 75 / 4000 | 0.0 / 0.0 % | 23.2 min |
| same cube with marker dots on top | 1.6 % | 65 / 4000 | 0.4 / 0.3 % | 22.2 min |
| 48 mm brake bleed spacer | 20.7 % | 45 / 4000 | 2.1 / 1.4 % | 17.3 min |
| 15 mm PTFE tube holder | 24.4 % | 55 / 4000 | 3.8 / 2.5 % | 3.2 min |
| 84×126 mm thin grid plate | 7.9 % | 210 / 4000 | 9.0 / 8.6 % | 11.0 min |
| 100 mm rounded body | 17.5 % | 130 / 4000 | 8.7 / 7.5 % | 25.2 min |
| 92 mm spool adapter | 15.7 % | 110 / 4000 | 6.2 / 5.5 % | 89.7 min |

A pass here is a new slice with the picked values; the G-code step makes the passes itself, without slicing.
Every part settles by the second pass, with no layer slowed for cooling. The time goes down where
the stock slice was slowed for cooling and up where the walls had to slow down to stay even
(the default acceleration 8000 → 4000 costs time too). Run time of the pick: under 1 s for small
parts, 6 s for the oval, 15 s for the 296-layer spool adapter.

"Max flow change" 150 / 300 / 600 mm³/s² gives the outer wall acceleration 2000 / 4000 / 8000
and, mostly, slower / faster walls: the oval 45 / 55 / 70, the spool adapter 70 / 100 / 130,
the grid plate 135 / 175 / 205 mm/s.

**A slow layer is not always the cooling slowdown.** The slicer slows the wall pieces over
overhangs (`overhang_N_4_speed`); Bambu Studio also smooths the speed around them
(`smooth_speed_discontinuity_area`, on by default; OrcaSlicer 2.5 has no such setting, and its
`slowdown_for_curled_perimeters` is off by default): on the rounded body's underside 52 % of the outer
wall runs at 36–86 mm/s while the wall speed is 110, with the same feedrates when the cooling
slowdown is off. Even Speed counts a layer as slowed for cooling only when its time sits near
`slow_down_layer_time` (within 1.35×); on any other slow layer the slow pieces count as slowed
on purpose, and the wall speed is not dragged down to them.

The first pass works from a slice slowed by cooling and guesses the unslowed layer time from
the configured line speeds; it lands below the threshold. The next pass moves the speed up to where it
settles (the cube: 200 → 60 → 70 → 70).

What the slice cannot tell: how fast a change of flow the filament takes on this printer without
a mark on the wall. The H2D calibrates pressure advance itself; the G-code carries 0.02 for every
filament. 300 mm³/s² is a starting point, not a measurement: a test print settles it.

## Top surfaces {#top-surfaces}

A top surface line runs from edge to edge. Next to a hole it is cut in two, and a short line does not
reach a high set speed. With "0.20mm Standard" (H2D: 200 mm/s, 2000 mm/s²) speeding up takes 10 mm at each end, so
the lines beside a hole run slower than their neighbours along their whole length: a stripe across the part,
as wide as the hole, with sharp borders. Measured on an 80 x 60 mm plate with a 20 mm hole, Bambu ABS,
OrcaSlicer 2.5.5, by the average speed of the strips of lines:

| Top surface speed / acceleration | Beside the hole / next to it | Step | Top layer |
|---|---|---|---|
| 200 / 2000 (as sliced) | 130 / 163 mm/s | 21 % | 86 s |
| 200 / 4000 | 159 / 181 mm/s | 12 % | 72 s |
| 100 / 2000 | 90 / 95 mm/s | 6 % | 129 s |
| 115 / 4000 (picked) | 107 / 112 mm/s | 4 % | 108 s |

The rule: the highest speed, in steps of 5 and never above the set one, at which the speed along the
lines is even (spread by length within the goal, 12 %) and at most 20 % of their length is spent
speeding up or slowing down. The spread is taken over every point of the line, not over the peaks: a
long line peaks at the set speed and still runs a third of its length below it. ABS and ASA get the
acceleration of the flow change limit, like the outer wall; for other materials it stays as set and only
the speed comes down.

Only lines of 10 mm and longer count. A narrow rim shows no stripe, and its 1-4 mm lines would pull
the speed down to 20 mm/s: a spool shield with 28 layers of such rims took 7 minutes longer of 120. A
part with narrow rims only keeps its top surfaces as sliced. On 14 slices of real parts the rule adds 0 to 2 %
of the print time.

What it does not change: the slicer prints the pieces on the two sides of a hole one after the other,
so along the line that touches the hole the neighbours are laid 13-16 s apart instead of 0.3 s. That
is the order of the lines, not their speed.

## First layer {#first-layer}

The first layer has speeds of its own: "Initial layer infill" for the surface, "Initial layer" for the rest, and a slow
acceleration for the sake of the bed. At 500 mm/s2 a line needs 11 mm to reach 105 mm/s and as much to brake, so
the surface is never even at the stock speed. The rule is the one of the top surfaces: the highest speed at which the
spread along the lines of 10 mm and longer is within 12 % and at most 20 % of the length is spent speeding up or slowing
down. Two differences: the speeds only go down, never below 30 mm/s, and the acceleration is not touched, a first layer
that does not stick is worse than a stripe.

| Plate 80 x 60 mm with a 20 mm hole, H2D "0.20mm Standard" | Surface speed | Spread | Whole print |
|---|---|---|---|
| Bambu ABS, as sliced / picked | 105 / 40 mm/s | 32 / 11 % | +1.8 min of 38 |
| Bambu PLA Basic, as sliced / picked | 105 / 40 mm/s | 32 / 11 % | +1.7 min of 24 |

Calculated from the G-code, not measured on prints.

The first layer never counts for the speeds of the rest. Nor do the layers of "Number of slow layers", on which the
slicer climbs from the first layer's speed to the full one: they climb to the new speed instead. With parts printed one
after another every part has its own first layer.

## Speeds of a height range {#height-range}

A height range modifier can give a part another wall speed between two heights. The G-code does not name it; the plugin
takes a layer for one when 60 % of its outer wall runs at one whole speed that is not the wall speed, on three layers in
a row or more, and the layer is not short enough for the cooling slowdown to have set it. A slower range stays out of the
pick and keeps its speed; a faster one comes down to the picked speed.

## Accelerations for ABS {#abs-accelerations}

- `default_acceleration` no higher than 4000 (H2D Standard: 8000). It covers most moves in the G-code,
  so it matters more than the outer wall value.
- `outer_wall_acceleration`: picked with the wall speed (see above). The fixed range 2000–2500
  (H2D Standard: 5000; Bambu's Balanced Strength: 2000) is used only when the pick cannot run.
- `inner_wall_acceleration` not 0: 0 means "same as the default".

## Settings applied to the G-code {#settings-in-gcode}

The slicing step does not stop at picking settings: it applies them to the G-code, the way
OrcaSlicer 2.5.3 would have sliced with them (`CoolingBuffer.cpp`, the cooling slowdown and the
fan of each layer):

- **Undo the old cooling slowdown.** OrcaSlicer times a layer as the sum of length / feedrate
  of each move from the layer's first extrusion, without accelerations. A layer shorter than
  `slow_down_layer_time` gets its fastest adjustable lines capped at one feedrate so the layer
  takes `slow_down_layer_time` x 1.001, never below `slow_down_min_speed`; the outer wall is not
  adjustable when `dont_slow_down_outer_wall` is on. A layer sliced that way ends at that time
  and its fastest adjustable lines share one feedrate; those go back to the speed of their line
  type, capped by the filament's max volumetric speed.
- **New speeds.** A line at its type's old speed gets the new one. A wall piece slowed for an
  overhang follows OrcaSlicer's overhang curve (the overhang speeds are blended with the wall
  speed by how far the line hangs out, `ExtrusionProcessor.hpp`): its overhang is read back
  from its old speed and its new speed taken on the curve of the new wall speed. Other slower
  pieces keep their own speed, never above the new one. A wipe gets the new speed of the line
  it ends, read the same way from its own feedrate: OrcaSlicer writes the wipe with that line's
  speed before the cooling slowdown and never slows it (`GCode.cpp`, `CoolingBuffer.cpp`).
- The machine end G-code is not part of the last layer: OrcaSlicer's cooling never sees it.
- **New cooling slowdown**, by the same rule with the new settings. The layer time is measured
  the same way, scaled by how far this measure is off OrcaSlicer's on the layers it stretched
  (0.25 % on the test cube).
- **Accelerations.** Each `M204 S` before a line gets the new value for its line type (or the
  new travel acceleration, before a travel), only where it held the old one.
- **Fan.** The part fan of a layer is recomputed from its new time: max below
  `slow_down_layer_time`, min above `fan_cooling_layer_time`, linear between. Layers whose time
  and fan settings did not change keep the slicer's value.
- **Until it holds.** The pick runs again on the result; two slices with the picked values on the
  test cube give 55, then 65 mm/s, the G-code step gets 65 in one go.
- The print time in the header and in the progress lines (`M73`) is estimated anew the way
  OrcaSlicer does it (its motion planner for Marlin firmwares), the time limit is checked with
  the same estimate; for other firmwares it is shifted by what the wall model says the change
  adds or saves. The config block gets the new values.

Checked with version 0.1 and its 10 % time limit on six parts in five filaments (Bambu Lab H2D, "0.20mm
Standard @BBL H2D"; Bambu ABS, Generic ASA, Bambu PLA Basic, Generic PETG HF, Bambu TPU 95A HF):
the G-code step against OrcaSlicer slicing again with the values the step applied.

| Filament | Extra print time, max | Outer wall spread, worst part: stock -> G-code step | Inner wall spread, worst part | Outer spread, G-code step vs OrcaSlicer | Layer time vs OrcaSlicer, 90 % of layers |
|---|---|---|---|---|---|
| ABS | 10 % | 59.1 -> 9.6 % | 59.1 -> 10.9 % | within 2.0 points | within 2.0 % |
| ASA | 10 % | 16.5 -> 10.9 % | 20.8 -> 12.3 % | within 0.1 | within 0.1 % |
| PLA | 10 % | 19.2 -> 10.0 % | 32.8 -> 9.5 % | within 0.6 | within 0.4 % |
| PETG | 10 % | 72.6 -> 10.4 % | 72.0 -> 4.9 % | within 0.2 | within 1.3 % |
| TPU | 10 % | 28.8 -> 8.1 % | 26.0 -> 4.9 % | within 0.4 | within 1.4 % |

No part went over the time limit. Where the picked walls would have cost more (PLA, PETG and
TPU parts whose layers are mostly stretched by cooling, ASA with accelerations lowered to 4000),
the walls were raised or the accelerations kept as sliced. A part already even when sliced can end
a little less even (ABS gridfinity baseplate 8.2 -> 9.6 %), still under the 12 % goal. The one
known gap with OrcaSlicer: a wall piece that the stock cooling slowdown held below its overhang
speed loses the trace of the overhang (ABS PTFE tube holder, layers 2-3: OrcaSlicer 45-47 mm/s,
the G-code step 55; same layer times).

In OrcaSlicer itself (Docker, version 0.1 in the process's pipeline) the test cube comes out at
65 mm/s, accelerations 4000, outer spread 0.4 %, header time 23 min 7 s against 23 min 11 s of a
slice with the picked values.

## What is left out: insides and marks {#insides}

Even Speed can leave walls and top surfaces out of the pick, by itself (Skip potentially inside details) or where they are
marked with a filament ([README](../README.md#marking-places-with-a-filament)). The rules are the same for both:

- **A line left out is neither measured nor slowed.** It prints at the sliced speed, or at the new wall speed if that is
  higher, with the sliced acceleration. The cooling slowdown still counts its time.
- **What backs a visible wall is not left out.** An inner wall that has a visible outer wall within the set number of walls (plus half
  a line) is evened together with it: its bumps push the outer one out. For insides a loop goes as a whole; for marks every
  half millimetre of the line is asked, square to it, on both sides.
- **Inside** is an outer wall loop that lies in another loop of the same part on the same layer. A floor is inside if the
  hole above it goes on for at least 1 mm. The first layer is never inside. The rule knows no purpose: a hole for a bolt is inside as well
  ([what to even](../README.md#what-to-even-and-what-not)).
- **A mark** is the shape of the marking filament on the layer, as OrcaSlicer cut it. Every copy of the part on the plate gets it.
  Where it takes an outer wall, or only the surface of one, it takes the inner walls square behind that spot as well.
- **A line that a mark takes in part is cut** at the edge of the mark, arcs too: the same path and the same plastic in more
  moves. Pieces shorter than 1 mm go with their neighbour. A scarf seam is not cut: it is left out only if all of it is marked.

Measured in OrcaSlicer 2.5.5 on a 60 x 40 x 12 mm box with a marked pocket (ABS, H2D): the outside at 195 mm/s all around, the
pocket as sliced, 200 and 259 mm/s; no filament change, 11.3 g as without the mark. Without the plugin the same project has
about 55 filament changes and takes 21 to 23 g.
