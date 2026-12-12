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
measured curve of spread against speed cap within the time budget. On the reference plate the
curve is smooth, with no knee:

| Cap, mm/s | Outer wall spread | Extra time |
|---|---|---|
| none | 56.5 % | 0 |
| 100 | 41.3 % | +20 min |
| 60 | 25.5 % | +59 min (9.4 %) |
| 40 | 14.7 % | +113 min |

90 % of the outer wall segments there are shorter than 1 mm, so no per-segment trick helps:
only a common cap does. In the G-code Even Speed applies that cap to each wall line (the
feedrate is only ever lowered, and restored after the wall); in the preset it recommends it as
`outer_wall_speed` = `inner_wall_speed`.

## Cooling {#cooling}

The cooling slowdown (`slow_down_layer_time`) stretches every layer shorter than the threshold.
With ABS profiles at 12 s, large plates get layers that are slowed and layers that are not: the
wall speed changes with height, which bands as well. The rule: lower the threshold until it
catches only tiny layers (5 s; Bambu's generic ABS uses 3 s). The part-cooling fan does the same
through the fan range: for ABS keep `fan_max_speed` = `fan_min_speed`, so the fan does not change
with layer time.

These two settings are recommended only for ABS and ASA: the values come from ABS work. For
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
rule, for any material: no faster walls than the speed the slowdown takes them to. Then the
slowdown has nothing to cut on the walls, and the wall speed stays the same from bottom to top.
The cooling time itself stays as the filament preset has it.

The G-code step applies the same rule: it caps both walls at one speed, no faster than the
slowest layer the slowdown made. It cannot make the slowed layers faster, so it brings the rest
down to them. On the cube, Bambu ABS: walls 39-199 mm/s by height as sliced, 39 on every layer
after the step (+3.1 min). The preset change does better for ABS (cooling time 5 s, walls 45,
27.8 min instead of 34.0), because only the slicer can stop the slowdown itself.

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

The rule: no overhang speed above the wall speed.

## Acceleration from the slice {#acceleration-from-the-slice}

For materials without measured acceleration ranges, Even Speed does not guess them. Once the
wall speed is known, it re-runs the motion model on the outer wall with lower accelerations
(steps of 500 mm/s², from 1000) and suggests the lowest one at which the wall stays as even as
now (speed spread within 2 points) and the time stays within 2 % of the print. A lower
acceleration means the flow in the nozzle changes more slowly when the head speeds up and
slows down. It is suggested only when it saves at least 1000 mm/s². The model plans the wall
lines without their joins to other lines, so the result is an estimate.

## Accelerations for ABS {#abs-accelerations}

- `default_acceleration` 3000–4000 (H2D Standard: 8000). It covers most moves in the G-code,
  so it matters more than the outer wall value.
- `outer_wall_acceleration` 2000–2500 (H2D Standard: 5000; Bambu's Balanced Strength: 2000).
  Below 2000 it only costs time: input shaping already removes ringing.
- `inner_wall_acceleration` not 0: 0 means "same as the default".
