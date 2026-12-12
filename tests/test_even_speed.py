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
; machine_max_jerk_y = 9,9
; filament_settings_id = "Bambu ABS @BBL H2D";"Bambu ABS @BBL H2D"
; CONFIG_BLOCK_END
"""


def _loop(cx, cy, z, e_mm=0.05):
    out = ["; FEATURE: Outer wall", "M204 S3000", "G1 X%.3f Y%.3f F12000" % (cx, cy)]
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


def make_gcode(ft="ABS", layers=4):
    g = ["; HEADER_BLOCK_START", "; HEADER_BLOCK_END", "M83", "G1 Z0.2 F600"]
    for L in range(layers):
        z = 0.2 * (L + 1)
        g += ["; CHANGE_LAYER", "G1 Z%.2f F600" % z, "M106 S100"]
        g += _loop(50, 50, z)
        g += ["; FEATURE: Inner wall", "G1 X60 Y60 F12000", "G1 X90 Y60 E1.5", "G1 X90 Y90 E1.5"]
        g += ["; FEATURE: Anchor", "G1 X10 Y10 F1800", "G1 X10 Y20 E0.5", "G1 X12 Y20 E0.1"]
        g += ["G1 X100 Y100 F30000"]                        # travel, F restored
    return "\n".join(g) + "\n" + CFG.format(ft=ft)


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
    assert recs["outer_wall_acceleration"]["new"] == "2500"
    assert recs["inner_wall_acceleration"]["scope"] == "process"
    assert all(r["source"] for r in recs.values())
    g = make_gcode("PLA")
    cfg = es.parse_config(g)
    assert es.recommend(es.analyze(g, cfg), cfg) == []
