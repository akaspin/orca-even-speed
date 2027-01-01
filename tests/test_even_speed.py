"""Even Speed core (even_speed/core/even_speed.py) on synthetic g-code.

Each layer: an outer-wall loop = long straight edges + a fine arc of short segments
(the planner cannot reach F on them → speed saw), an inner wall, an anchor run.
"""
import math
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "even_speed" / "core"))
import even_speed as es  # noqa: E402
import gcode_kinematics as gk  # noqa: E402

CFG = """; CONFIG_BLOCK_START
; filament_type = {ft}
; outer_wall_speed = 200,200
; inner_wall_speed = 200,200
; slow_down_layer_time = 12,12
; fan_min_speed = 10,10
; fan_max_speed = 60,60
; default_acceleration = 8000,8000
; outer_wall_acceleration = 3000,3000
; inner_wall_acceleration = 0,0
; machine_max_jerk_x = 9,9
; filament_max_volumetric_speed = {mv},{mv}
; enable_overhang_speed = 1,1
; overhang_2_4_speed = 50,50
; overhang_3_4_speed = 30,30
; machine_max_jerk_y = 9,9
; filament_settings_id = "Bambu ABS @BBL H2D";"Bambu ABS @BBL H2D"
; CONFIG_BLOCK_END
"""


def _loop(cx, cy, z, e_mm=0.05, f=12000):
    out = ["; FEATURE: Outer wall", "M204 S3000", "G1 X%.3f Y%.3f F%d" % (cx, cy, f)]
    x, y = cx, cy
    for dx, dy in ((40, 0), (0, 40)):                       # two long edges, reach F
        x, y = x + dx, y + dy
        out.append("G1 X%.3f Y%.3f E%.4f" % (x, y, e_mm * math.hypot(dx, dy)))
    r = 20.0                                                # quarter arc of 0.4 mm pieces
    ox, oy = x - r, y
    n = int(r * math.pi / 2 / 0.4)
    for k in range(1, n + 1):
        a = math.pi / 2 * k / n
        nx, ny = ox + r * math.cos(a), oy + r * math.sin(a)
        out.append("G1 X%.3f Y%.3f E%.4f" % (nx, ny, e_mm * math.hypot(nx - x, ny - y)))
        x, y = nx, ny
    out.append("G1 X%.3f Y%.3f E%.4f" % (cx, cy, e_mm * math.hypot(cx - x, cy - y)))
    return out


def make_gcode(ft="ABS", layers=4, wall_f=12000, mv=100):
    g = ["; HEADER_BLOCK_START", "; HEADER_BLOCK_END", "M83", "G1 Z0.2 F600"]
    for L in range(layers):
        z = 0.2 * (L + 1)
        g += ["; CHANGE_LAYER", "G1 Z%.2f F600" % z, "M106 S100"]
        wf = wall_f[L % len(wall_f)] if isinstance(wall_f, (list, tuple)) else wall_f
        g += _loop(50, 50, z, f=wf if L else 12000)
        g += ["; FEATURE: Inner wall", "G1 X60 Y60 F12000", "G1 X90 Y60 E1.5", "G1 X90 Y90 E1.5"]
        g += ["; FEATURE: Anchor", "G1 X10 Y10 F1800", "G1 X10 Y20 E0.5", "G1 X12 Y20 E0.1"]
        g += ["G1 X100 Y100 F30000"]                        # travel, F restored
    return "\n".join(g) + "\n" + CFG.format(ft=ft, mv=mv)


def eff_f(lines):
    """Effective feedrate per line index (None before the first F)."""
    f, out = None, []
    for ln in lines:
        if ln.startswith(("G0 ", "G1 ", "G2 ", "G3 ")):
            m = re.search(r"\bF(-?\d*\.?\d+)", ln.partition(";")[0])
            if m:
                f = float(m.group(1))
        out.append(f)
    return out


def _run(**kw):
    g = make_gcode()
    out, rep = es.equalize(g, **kw)
    a, b = g.splitlines(), out.splitlines()
    if b and b[0].startswith("; HEADER_BLOCK_START") and b[1].startswith("; even_speed:"):
        b = b[:1] + b[2:]
    return g, out, rep, a, b


def test_parse_config_lists_and_strings():
    cfg = es.parse_config(make_gcode())
    assert cfg["outer_wall_speed"] == ["200", "200"]
    assert cfg["filament_type"] == "ABS"
    assert es._num(cfg, "default_acceleration", 1) == 8000
    assert es._str(cfg, "filament_settings_id", 1).strip('"') == "Bambu ABS @BBL H2D"


def test_segment_line_index_points_to_source():
    g = make_gcode()
    lines = g.splitlines()
    for s in gk.parse_segments(g, es.parse_config(g))[:200]:
        assert lines[s.line].startswith(("G0 ", "G1 ", "G2 ", "G3 "))


def test_only_lowers_and_restores():
    g, out, rep, a, b = _run(max_time_increase=0.5)
    assert rep["lines_changed"] > 0
    assert len(a) == len(b)
    fa, fb = eff_f(a), eff_f(b)
    feat = None
    for i, ln in enumerate(a):
        if ln.startswith("; FEATURE:"):
            feat = ln.split(":", 1)[1].strip()
        if fa[i] is None:
            continue
        assert fb[i] <= fa[i] + 1e-9, (i, ln, fa[i], fb[i])
        if feat != "Outer wall" and ln.startswith("G1"):
            assert fb[i] == fa[i], (i, ln, feat)              # outside the wall: original F


def test_anchor_lines_untouched():
    g, out, rep, a, b = _run(max_time_increase=0.5)
    feat = None
    for x, y in zip(a, b):
        if x.startswith("; FEATURE:"):
            feat = x
        if feat == "; FEATURE: Anchor":
            assert x == y


def test_cv_drops_and_time_reported():
    g, out, rep, a, b = _run(max_time_increase=0.5)
    grp = rep["groups"]["outer/T0"]
    assert grp["cap"] and grp["cv_after"] < grp["cv_before"]
    assert rep["time_after_s"] >= rep["time_before_s"]
    assert "; even_speed:" in out.splitlines()[1]


def test_time_budget_respected():
    g, out, rep, a, b = _run(max_time_increase=0.0001)
    assert rep["lines_changed"] == 0 and out == g
    g, out, rep, a, b = _run(max_time_increase=0.05)
    assert rep["time_after_s"] - rep["time_before_s"] <= 0.05 * rep["time_before_s"] * 1.05


def test_estimate_mode_matches_verify_roughly():
    g = make_gcode()
    _, r1 = es.equalize(g, max_time_increase=0.5)
    _, r2 = es.equalize(g, max_time_increase=0.5, verify=False)
    assert abs(r1["time_after_s"] - r2["time_after_s"]) <= 0.05 * r1["time_after_s"]


def test_recommend_abs_only_and_values():
    g = make_gcode()
    cfg = es.parse_config(g)
    recs = {r["key"]: r for r in es.recommend(es.analyze(g, cfg), cfg)}
    assert recs["default_acceleration"]["value"] == "4000,4000"
    assert "speed-and-acceleration-together" in recs["outer_wall_acceleration"]["source"]
    assert recs["inner_wall_acceleration"]["scope"] == "process"
    assert all(r["source"] for r in recs.values())
    g = make_gcode("PLA")
    cfg = es.parse_config(g)
    recs = {r["key"]: r for r in es.recommend(es.analyze(g, cfg), cfg)}
    assert recs["outer_wall_speed"]["new"] == recs["inner_wall_speed"]["new"]
    assert not {"slow_down_layer_time", "fan_max_speed", "default_acceleration", "inner_wall_acceleration"} & set(recs)


def test_cooling_slowdown_on_every_layer_is_seen():
    g = make_gcode("PETG", layers=6, wall_f=3000)            # walls at 50 mm/s, config 200
    cfg = es.parse_config(g)
    a = es.analyze(g, cfg)
    o = a["groups"]["outer/T0"]
    assert o["layers_slowed"] == 5 and o["slowed_to"] == 50.0   # first layer left out
    assert a["walls_speed"]["limits"]["cooling"] == 50.0
    assert not o.get("cap")                                     # no cap at or above the set 50
    recs = {r["key"]: r for r in es.recommend(a, cfg)}
    assert recs["outer_wall_speed"]["new"] == "50" and "cooling-walls" in recs["outer_wall_speed"]["source"]


def test_flow_headroom_limits_wall_speed():
    g = make_gcode("PC", mv=20)
    cfg = es.parse_config(g)
    a = es.analyze(g, cfg)
    lim = a["walls_speed"]["limits"]["flow"]
    xs = a["groups"]["outer/T0"]["mm3_per_mm"]
    assert abs(lim - es.FLOW_HEADROOM * 20 / xs) < 0.01 * lim
    assert any("flow-headroom" in r["source"] for r in es.recommend(a, cfg))


def test_accel_suggestion_only_lowers_and_not_for_abs():
    g = make_gcode("PLA")
    cfg = es.parse_config(g)
    a = es.analyze(g, cfg)
    acc = a["accel"]
    assert acc["current"] == 3000
    if acc["suggest"]:
        assert acc["suggest"] <= 2000 and acc["cv_at"] <= acc["cv"] + 2.0
    g = make_gcode("ABS")
    cfg = es.parse_config(g)
    recs = es.recommend(es.analyze(g, cfg), cfg)
    assert not any("acceleration-from-the-slice" in r["source"] for r in recs)


def test_overhang_speeds_not_above_walls():
    g = make_gcode("PETG", layers=6, wall_f=1200)            # walls at 20 mm/s
    cfg = es.parse_config(g)
    recs = {r["key"]: r for r in es.recommend(es.analyze(g, cfg), cfg)}
    v = recs["outer_wall_speed"]["new"]
    assert recs["overhang_2_4_speed"]["new"] == v and recs["overhang_3_4_speed"]["new"] == v
    assert "overhang-speeds" in recs["overhang_2_4_speed"]["source"]


def test_overhang_speeds_in_percent_are_left():
    g = make_gcode("PETG", layers=6, wall_f=1200).replace("overhang_2_4_speed = 50,50", "overhang_2_4_speed = 50%,50%")
    cfg = es.parse_config(g)
    recs = {r["key"] for r in es.recommend(es.analyze(g, cfg), cfg)}
    assert "overhang_2_4_speed" not in recs and "overhang_3_4_speed" in recs


def test_equalize_evens_cooling_slowdown_by_height():
    g = make_gcode("ABS", layers=8, wall_f=[3000, 6000])     # every other layer slowed, 50 vs 100
    out, rep = es.equalize(g, walls=("outer",), max_time_increase=0.5)
    assert rep["walls_speed"] <= 50
    segs = gk.compute_kinematics(out, es.parse_config(out))["segments"]
    fs = {round(s.v_target) for s in segs if s.e > 0 and s.feature.strip() == "Outer wall" and s.layer > 1}
    assert max(fs) <= 50


def test_abs_speed_and_acceleration_picked_together():
    g = make_gcode("ABS", layers=6)
    cfg = es.parse_config(g)
    a = es.analyze(g, cfg)
    ws = a["walls_speed"]
    xs = ws["mm3_per_mm"]
    assert ws["accel"] % es.ACCEL_STEP == 0 and ws["accel"] * xs <= es.DQDT_MAX
    assert (ws["accel"] + es.ACCEL_STEP) * xs > es.DQDT_MAX        # the highest one under the limit
    assert ws["ramp"] <= es.RAMP_MAX and ws["cv"] <= ws["cv_goal"]
    recs = {r["key"]: r for r in es.recommend(a, cfg)}
    assert recs["outer_wall_acceleration"]["new"] == f"{ws['accel']:g}"
    assert recs["outer_wall_speed"]["new"] == recs["inner_wall_speed"]["new"] == f"{ws['speed']:g}"
    # a tighter flow-change limit: lower acceleration, so no faster walls
    b = es.analyze(g, cfg, dq_max=150.0)["walls_speed"]
    assert b["accel"] < ws["accel"] and b["speed"] <= ws["speed"]


def test_abs_joint_keeps_layers_above_cooling_time():
    g = make_gcode("ABS", layers=6)
    cfg = es.parse_config(g)
    ws = es.analyze(g, cfg)["walls_speed"]
    assert ws["layer_floor_s"] == es.LAYER_MARGIN * 5
    # tiny synthetic layers are short at any speed: they do not drag the speed to the minimum
    assert ws["speed"] > es.SPEED_MIN


def test_wcv_ignores_how_the_wall_is_cut():
    whole = [(100.0, 10.0), (50.0, 10.0)]
    cut = [(100.0, 1.0)] * 10 + [(50.0, 10.0)]
    assert abs(es._wcv(whole) - es._wcv(cut)) < 1e-9


def test_slow_layer_far_from_cooling_time_is_not_cooling():
    # every other layer at 100 mm/s instead of 200: with the layers near slow_down_layer_time it is
    # the cooling slowdown; with layers far longer than it (here 1 s) it is the slicer's own
    # slowdown (overhangs, speed transitions) and no cooling limit comes from it
    g = make_gcode("PETG", layers=8, wall_f=[6000, 12000])
    a = es.analyze(g, es.parse_config(g))
    assert a["groups"]["outer/T0"]["layers_slowed"] > 0 and "cooling" in a["walls_speed"]["limits"]
    g = g.replace("; slow_down_layer_time = 12,12", "; slow_down_layer_time = 1,1")
    a = es.analyze(g, es.parse_config(g))
    assert a["groups"]["outer/T0"]["layers_slowed"] == 0
    assert "cooling" not in a.get("walls_speed", {}).get("limits", {})


def test_nozzle_values_follow_filament_map():
    """H2D: process speeds and accelerations are one per nozzle; the part's nozzle is filament_map,
    not the T number (T0 on the right nozzle reads index 1)."""
    g = make_gcode().replace("; outer_wall_speed = 200,200", "; outer_wall_speed = 500,200") \
        .replace("; default_acceleration = 8000,8000", "; default_acceleration = 10000,8000") \
        .replace("; CONFIG_BLOCK_END", "; extruder_type = Direct Drive,Direct Drive\n"
                 "; nozzle_volume_type = High Flow,Standard\n; filament_map = 2\n; CONFIG_BLOCK_END")
    cfg = es.parse_config(g)
    a = es.analyze(g, cfg)
    assert a["nozzles"] == [{"extruder": 2, "variant": "Direct Drive Standard"}]
    assert a["groups"]["outer/T0"]["config_speed"] == 200
    recs = {r["key"]: r for r in es.recommend(a, cfg)}
    assert recs["outer_wall_speed"]["old"] == "200"
    assert recs["default_acceleration"]["old"] == "8000" and recs["default_acceleration"]["value"] == "4000"


def test_preset_value_writes_only_the_parts_nozzle():
    ids = ["1", "1", "1", "2", "2", "2", "2"]
    names = ["Direct Drive Standard", "Direct Drive High Flow", "Direct Drive E3D High Flow",
             "Direct Drive Standard", "Direct Drive High Flow", "Direct Drive TPU High Flow",
             "Direct Drive E3D High Flow"]
    cur = "200,500,500,200,500,500,500"
    got = es.preset_value(cur, "65", list(zip(ids, names)), {("2", "Direct Drive Standard")})
    assert got == "200,500,500,65,500,500,500"
    assert es.preset_value("12", "5", [], set()) == "5"
    assert es.preset_value(cur, "65") == ",".join(["65"] * 7)          # no variant list: all
    fv = es.preset_list('"Direct Drive Standard";"Direct Drive High Flow";"Direct Drive E3D High Flow"')
    assert es.preset_value("12,12,12", "5", fv, {"Direct Drive Standard"}) == "5,12,12"


def _dots_gcode(sdl=5, top_len=100):
    """make_gcode plus two tiny top layers (a 10 mm square of outer wall at full speed, the outer
    wall exempt from the cooling slowdown) whose top surface the slicer slowed to 20 mm/s to
    stretch the layer: marker dots on top of a part."""
    g = make_gcode("ABS", layers=6)
    body, cfg = g.split("; CONFIG_BLOCK_START")
    for L in (6, 7):
        z = 0.2 * (L + 1)
        sq = ["; FEATURE: Outer wall", "G1 X50 Y50 F12000"]
        for x, y in ((60, 50), (60, 60), (50, 60), (50, 50)):
            sq.append("G1 X%d Y%d E0.5" % (x, y))
        body += "\n".join(["; CHANGE_LAYER", "G1 Z%.2f F600" % z] + sq +
                          ["; FEATURE: Top surface", "G1 X51 Y51 F1200",
                           "G1 X%.1f Y51 E%.3f" % (51 + top_len, top_len * 0.03)]) + "\n"
    cfg = cfg.replace("; slow_down_layer_time = 12,12", f"; slow_down_layer_time = {sdl},{sdl}")
    return body + "; CONFIG_BLOCK_START" + cfg.replace("; CONFIG_BLOCK_END", "; top_surface_speed = 200,200\n; CONFIG_BLOCK_END")


def test_layers_stretched_without_slowing_the_walls_do_not_hold_them_down():
    # the 30 mm cube with marker dots on top (Orca, dont_slow_down_outer_wall = 1): the dot layers
    # are stretched for cooling in their other lines and stay short at any wall speed once those
    # lines run unslowed; their stretched time is not the layer's own, so they must not drag the
    # wall speed down
    sdl = 5
    g = _dots_gcode(sdl)
    cfg = es.parse_config(g)
    kin = es.gk.compute_kinematics(g, cfg)
    top = max(kin["layer_times"])
    assert sdl < kin["layer_times"][top] < es.COOL_BAND * sdl      # stretched to near the threshold
    ws = es.analyze(g, cfg, kin)["walls_speed"]
    assert ws["speed"] >= 100                                       # the code before: 40


# ---- several filaments, progress, time limit (2026-12-21)

CFG_TWO = (CFG.replace("; filament_type = {ft}", '; filament_type = "PLA";"TPU"')
           .replace("; filament_max_volumetric_speed = {mv},{mv}",
                    "; filament_max_volumetric_speed = 21,3.6\n; filament_map = 1,2\n"
                    "; extruder_type = Direct Drive,Direct Drive\n; slow_down_min_speed = 10,10")
           .replace('"Bambu ABS @BBL H2D";"Bambu ABS @BBL H2D"', '"Bambu PLA Basic @BBL H2D";"Bambu TPU 95A HF @BBL H2D"'))


def _part(cx, cy, z):
    """A wall loop and an inner wall with the feedrate on its own line, as Orca writes it."""
    out = _loop(cx, cy, z)
    out[2] = "G1 X%.3f Y%.3f" % (cx, cy)
    out.insert(2, "G1 F12000")
    return out + ["; FEATURE: Inner wall", "G1 X%d Y60" % (cx + 10), "G1 F12000",
                  "G1 X%d Y60 E1.5" % (cx + 40), "G1 X%d Y90 E1.5" % (cx + 40)]


def make_two(layers=6, tools=(0, 1), tool_line="T%d"):
    g = ["; HEADER_BLOCK_START", "; HEADER_BLOCK_END", "M83", "G1 Z0.2 F600"]
    for L in range(layers):
        z = 0.2 * (L + 1)
        g += ["; CHANGE_LAYER", "G1 Z%.2f F600" % z, "M106 S100"]
        for t in tools:
            g += [tool_line % t] + _part(50 + 100 * t, 50, z)
    return "\n".join(g) + "\n" + CFG_TWO


def wall_feeds(gcode):
    """{tool: set of wall feedrates}, above the first layer (it keeps its own speeds)."""
    tool, feat, out, layer = 0, None, {}, 0
    for ln in gcode.splitlines():
        if ln.startswith("; CHANGE_LAYER"):
            layer += 1
        if layer < 2:
            continue
        if ln.split(" ")[0] in ("T0", "T1"):
            tool = int(ln[1])
        elif ln.startswith("; FEATURE:"):
            feat = ln[10:].strip()
        elif ln.startswith("G1 F") and feat in ("Outer wall", "Inner wall"):
            out.setdefault(tool, set()).add(float(ln[4:]))
    return out


import pytest  # noqa: E402


@pytest.mark.parametrize("tool_line", ["T%d", "T%d H-1"])     # H2D writes "T2 H-1"
def test_each_filament_gets_its_own_wall_speed(tool_line):
    g = make_two(tool_line=tool_line)
    out, rep = es.settle(g, tune=es.Tune())
    f = wall_feeds(out)
    assert set(rep["filaments"]) == {1, 2}
    tpu = float(rep["filaments"][2]["values"]["outer_wall_speed"])
    pla = float(rep["filaments"][1]["values"]["outer_wall_speed"])
    assert tpu < pla
    assert max(f[1]) <= 60 * tpu + 1                       # TPU walls at the TPU pick
    assert max(f[0]) > 60 * tpu + 1                         # PLA walls not pulled down to it
    ext = es.analyze(out, es.parse_config(out))["groups"]["outer/T1"]
    assert ext["flow_p95"] <= 3.6 + 1e-6                    # TPU within its max volumetric speed


def test_one_filament_restricted_apply_is_the_plain_one():
    g = make_two(tools=(0,))
    cfg = es.for_nozzle(es.parse_config(g), 0)
    v = {"outer_wall_speed": "120", "inner_wall_speed": "120"}
    assert es.gs.apply(g, cfg, v, "orca", 0) == es.gs.apply(g, cfg, v, "orca", None)


def test_settle_reports_growing_progress_to_the_end():
    seen = []
    es.settle(make_two(), tune=es.Tune(), progress=lambda p, text: seen.append(p))
    assert seen[0] == 0.0 and seen[-1] == 1.0
    assert all(b >= a for a, b in zip(seen, seen[1:]))


def test_progress_callback_cancels_the_settle():
    class Stop(Exception):
        pass

    def cancel(p, text):
        if p > 0.3:
            raise Stop

    with pytest.raises(Stop):
        es.settle(make_two(), tune=es.Tune(), progress=cancel)


def test_no_time_limit_unless_set():
    assert math.isinf(es.Tune().max_time_increase)
    assert math.isinf(es.Tune.from_config({}).max_time_increase)
    assert math.isinf(es.Tune.from_config({"max_time_increase": ""}).max_time_increase)
    assert es.Tune.from_config({"max_time_increase": 10}).max_time_increase == 0.1


def _line(length, share, z0=1.0, z=1.0):
    s = gk.Seg(length, 0, z, 5, "Outer wall", length, share, 100, 5000, (1, 0, 0), z0=z0)
    s.v_peak, s.flow = 100.0, 7.2 * share
    return s


def test_a_scarf_seam_does_not_thin_the_wall():
    """Its short pieces outnumber the wall's own lines: the section halved, the outer wall got 7000 mm/s2 in place of 4000."""
    wall = [_line(20, 1.0) for _ in range(4)]
    scarf = [_line(1.5, k / 10, 1 + k / 50, 1 + (k + 1) / 50) for k in range(1, 10)] + [_line(1.5, 1 - k / 10) for k in range(1, 10)]
    assert abs(es._mm3_per_mm(wall) - 0.072) < 1e-9 and abs(es._mm3_per_mm(wall + scarf) - 0.072) < 1e-9
    assert abs(es._mm3_per_mm([_line(3, 1.0, 1, 1.01)] * 20) - 0.072) < 1e-9               # a vase: every line climbs


# ---- top surfaces: the lines next to a hole are shorter and run slower than their neighbours

def _top_gcode(ft="ABS", hole=True, width=60.0, speed=200, accel=2000):
    """Walls and, on the last layer, a top surface of straight lines `width` long; hole: the middle third cut in two."""
    g = make_gcode(ft=ft).split("; CONFIG_BLOCK_START")
    top = ["; FEATURE: Top surface", f"M204 S{accel}"]
    n = 90
    third = range(n // 3, 2 * n // 3) if hole else range(0)
    lines = [(0, width, i) for i in range(n) if i not in third]
    lines += [(0, width / 3, i) for i in third] + [(2 * width / 3, width, i) for i in third]    # one side, then the other
    for a, b, i in lines:
        y = 100 + 0.42 * i
        top += [f"G1 X{100 + a:.3f} Y{y:.3f} F30000", f"G1 F{60 * speed}", f"G1 X{100 + b:.3f} Y{y:.3f} E{0.03 * (b - a):.4f}"]
    cfg = f"; CONFIG_BLOCK_START\n; top_surface_speed = {speed},{speed}\n; top_surface_acceleration = {accel},{accel}"
    return g[0] + "\n".join(top) + "\n" + cfg + g[1]


def _line_speeds(gcode):
    segs = gk.compute_kinematics(gcode, es.parse_config(gcode))["segments"]
    return [s.length / s.seg_time for s in segs if s.feature == "Top surface" and s.e > 0]


def test_top_surface_lines_next_to_a_hole_run_as_fast_as_the_others():
    g = _top_gcode()
    out, rep = es.settle(g)
    v = float(rep["values"]["top_surface_speed"])
    assert 60 <= v < 200 and float(rep["values"]["top_surface_acceleration"]) == 4000
    was, now = _line_speeds(g), _line_speeds(out)
    assert 1 - min(was) / max(was) > 0.25 and 1 - min(now) / max(now) < 0.12
    assert es._num(es.parse_config(out), "top_surface_speed") == v
    assert not es.settle(out)[1]["values"]                     # holds on its own result


def test_top_surface_of_other_materials_keeps_its_acceleration():
    v = es.settle(_top_gcode(ft="PLA"))[1]["values"]
    assert float(v["top_surface_speed"]) < 200 and "top_surface_acceleration" not in v


def test_top_surface_never_gets_faster_than_set():
    v = es.settle(_top_gcode(speed=40))[1]["values"]
    assert "top_surface_speed" not in v


@pytest.mark.parametrize("tune", [es.Tune(top=False), es.Tune(apply=("accel", "cooling"))])
def test_top_surface_left_alone_when_unticked(tune):
    assert not [k for k in es.settle(_top_gcode(), tune=tune)[1]["values"] if k.startswith("top_")]


def test_narrow_tops_stay_as_sliced():
    assert not [k for k in es.settle(_top_gcode(hole=False, width=6))[1]["values"] if k.startswith("top_")]


def test_time_limit_gives_up_the_top_surface_before_the_walls():
    g = _top_gcode(ft="PLA")            # the acceleration stays, so a slower top surface costs time
    walls = es.settle(g, tune=es.Tune(top=False))[1]
    both = es.settle(g)[1]
    assert both["time_after_s"] > walls["time_after_s"] + 1
    for share in (0.02, 0.5):
        t = walls["time_after_s"] + share * (both["time_after_s"] - walls["time_after_s"])
        lim = t / walls["time_before_s"] - 1
        rep = es.settle(g, tune=es.Tune(max_time_increase=lim))[1]
        alone = es.settle(g, tune=es.Tune(max_time_increase=lim, top=False))[1]["values"]       # the limit steers the wall pick too
        assert rep["time_after_s"] <= t + 0.01
        assert float(rep["values"]["outer_wall_speed"]) <= float(alone["outer_wall_speed"])      # not raised for the top's sake
        assert float(rep["values"].get("top_surface_speed", 200)) > float(both["values"]["top_surface_speed"])


@pytest.mark.parametrize("ft", ["ABS", "PLA"])
def test_the_top_surface_does_not_move_the_walls(ft):
    """A short last layer: with a slower top surface it is no longer short at any wall speed, and the
    layer floor held the walls of the whole part down for it (45 -> 35 mm/s in the plugin sweep)."""
    for n in (4, 12):
        g = _top_gcode(ft=ft, width=12.0 * n / 4)
        a, b = es.settle(g, tune=es.Tune(top=False))[1]["values"], es.settle(g)[1]["values"]
        assert {k: v for k, v in b.items() if not k.startswith("top_")} == a
        assert not es.settle(es.settle(g)[0])[1]["values"]


# ---- the first layer: no yardstick for the rest, and evened on its own

def _first(gcode, kind="surface"):
    """The top surface test plate with that surface on the first layer."""
    g = gcode.replace("; FEATURE: Top surface", "; FEATURE: Bottom surface")
    head, *layers = g.split("; CHANGE_LAYER")
    last, cfg = layers[-1].split("; CONFIG_BLOCK_START")
    i = last.index("; FEATURE: Bottom surface")
    layers[0] += last[i:]
    layers[-1] = last[:i] + "; CONFIG_BLOCK_START\n; initial_layer_speed = 50\n; initial_layer_infill_speed = 105\n; initial_layer_acceleration = 500" + cfg
    return "; CHANGE_LAYER".join([head] + layers)


def test_first_layer_surface_is_evened_by_speed_alone():
    g = _first(_top_gcode(speed=105, accel=500))
    out, rep = es.settle(g)
    v = rep["values"]
    assert es.FIRST_MIN <= float(v["initial_layer_infill_speed"]) < 105 and "initial_layer_acceleration" not in v
    f = [s.v_target for s in gk.parse_segments(out, es.parse_config(out)) if s.feature == "Bottom surface" and s.e > 0]
    assert max(f) == pytest.approx(float(v["initial_layer_infill_speed"]))
    assert not es.settle(out)[1]["values"]


def test_first_layer_does_not_move_the_rest_and_can_be_switched_off():
    g = _first(_top_gcode(speed=105, accel=500))
    a, b = es.settle(g)[1]["values"], es.settle(g, tune=es.Tune(first=False))[1]["values"]
    assert {k: v for k, v in a.items() if not k.startswith("initial_")} == b and a != b


def test_first_layer_of_every_part_printed_one_after_another():
    class S:
        def __init__(s, layer, z):
            s.layer, s.z, s.e, s.feature = layer, z, 1, "Outer wall"
    assert es._beds([S(2, .2), S(3, .4), S(4, .6), S(5, .2), S(6, .4)]) == {2, 5}


def test_a_layer_at_the_tip_does_not_hold_the_whole_part(monkeypatch):
    """One short layer (its time crosses the floor between 25 and 30 mm/s) in 60 tall ones."""
    def ring(la, side):
        out = []
        for a, b, c, d in ((0, 0, 1, 0), (1, 0, 1, 1), (1, 1, 0, 1), (0, 1, 0, 0)):
            out.append(gk.Seg(c * side, d * side, .2 * la, la, "Outer wall", side, side * .03, 60.0, 2000.0, (c - a, d - b, 0),
                              x0=a * side, y0=b * side, z0=.2 * la))
        return out
    segs = [s for la in range(2, 62) for s in ring(la, 100)] + ring(62, 44)
    cfg = {"default_acceleration": "4000", "filament_max_volumetric_speed": ["20"], "filament_diameter": ["1.75"]}
    gk.plan(segs, cfg)
    for x in segs:
        x.flow = .072 * x.v_peak
    lts = {la: sum(s.seg_time for s in segs if s.layer == la) for la in range(2, 63)}
    pick = lambda: es._joint_for(segs, [], lts, cfg, 100.0, 300.0, 6.5)["speed"]
    free = pick()
    monkeypatch.setattr(es, "LAYER_SHARE", 0.0)
    assert pick() == 25 and free >= 50


def test_a_little_more_layer_time_does_not_turn_the_walls_around(monkeypatch):
    """A square column whose layer time at the lowest speed passes the floor, 0.1 s more at a time:
    all or nothing there took the walls from 100 to 20 mm/s at once."""
    segs = [gk.Seg(c * 30, d * 30, .2 * la, la, "Outer wall", 30, .9, 60.0, 2000.0, (c - a, d - b, 0), x0=a * 30, y0=b * 30, z0=.2 * la)
            for la in range(2, 22) for a, b, c, d in ((0, 0, 1, 0), (1, 0, 1, 1), (1, 1, 0, 1), (0, 1, 0, 0))]
    cfg = {"default_acceleration": "4000", "filament_max_volumetric_speed": ["20"], "filament_diameter": ["1.75"]}
    gk.plan(segs, cfg)
    for x in segs:
        x.flow = .072 * x.v_peak
    lts = {la: sum(s.seg_time for s in segs if s.layer == la) for la in range(2, 22)}

    def pick(d):
        return es._joint_for(segs, [], {la: t + d for la, t in lts.items()}, cfg, 100.0, 300.0, 6.5)["speed"]
    near = [pick(k / 10) for k in range(0, 21)]
    assert near[0] == pick(9) == 100 and min(near) < 50                  # far from the floor: free; above it: held
    assert max(a / b for a, b in zip(near, near[1:])) < 2, near
    monkeypatch.setattr(es, "LAYER_HOLD", 1e-9)
    hard = [pick(k / 10) for k in range(0, 21)]
    assert max(a / b for a, b in zip(hard, hard[1:])) == 5
