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

These are recommended only for ABS and ASA. Other materials get the analysis without preset
changes.

## Accelerations for ABS {#abs-accelerations}

- `default_acceleration` 3000–4000 (H2D Standard: 8000). It covers most moves in the G-code,
  so it matters more than the outer wall value.
- `outer_wall_acceleration` 2000–2500 (H2D Standard: 5000; Bambu's Balanced Strength: 2000).
  Below 2000 it only costs time: input shaping already removes ringing.
- `inner_wall_acceleration` not 0: 0 means "same as the default".
