"""gcode_settings: speeds, accelerations, cooling slowdown and fan of a sliced G-code redone with
other settings, the way Orca's CoolingBuffer would have done them."""
import math
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "even_speed" / "core"))
sys.path.insert(0, str(REPO / "tests"))
import even_speed as es  # noqa: E402
import gcode_settings as gs  # noqa: E402

CFG = {"outer_wall_speed": "200", "inner_wall_speed": "300", "slow_down_layer_time": "12",
       "slow_down_min_speed": "20", "dont_slow_down_outer_wall": "1", "slow_down_for_layer_cooling": "1",
       "filament_max_volumetric_speed": "100", "fan_min_speed": "10", "fan_max_speed": "60",
       "fan_cooling_layer_time": "30", "reduce_fan_stop_start_freq": "1", "close_fan_the_first_x_layers": "1",
       "full_fan_speed_layer": "0", "default_acceleration": "8000", "outer_wall_acceleration": "5000",
       "inner_wall_acceleration": "0", "travel_acceleration": "10000", "initial_layer_acceleration": "500",
       "filament_diameter": "1.75"}
SIDE = 100.0
E = 0.03 * SIDE                      # a 0.42 x 0.2 line: section 0.084 mm2, ~0.0349 mm of filament per mm


def _square(x0, f_set, feature):
    out = [f"; FEATURE: {feature}", f"G1 F{f_set}"]
    for x, y in ((x0 + SIDE, 0), (x0 + SIDE, SIDE), (x0, SIDE), (x0, 0)):
        out.append(f"G1 X{x:g} Y{y:g} E{E:.4f}")
    return out


def sliced(layers=4, cfg=CFG):
    """A part sliced with cfg: per layer an outer square at its speed, a travel, an inner square
    the cooling slowdown capped so the layer takes slow_down_layer_time x 1.001."""
    sdl = float(cfg["slow_down_layer_time"])
    t_outer = 4 * SIDE / float(cfg["outer_wall_speed"])
    t_travel = 10.0 / 1000.0
    f_inner = math.floor(60 * 4 * SIDE / (sdl * 1.001 - t_outer - t_travel) + 0.5)
    lines = ["; HEADER_BLOCK_START", "; model printing time: 5m 0s; total estimated time: 6m 0s",
             "; HEADER_BLOCK_END", "M73 P0 R6", "G1 X0 Y0 F60000"]
    for la in range(1, layers + 1):
        lines += ["; CHANGE_LAYER", f"G1 Z{0.2 * la:.2f} F600"]
        if la == 1:
            lines += ["M204 S500"] + _square(0, 3000, "Outer wall")
            continue
        lines += ["M106 S150", "M204 S5000", "G1 X0 Y0 F60000"] + _square(0, 12000, "Outer wall")
        lines += ["M204 S8000", "G1 X10 Y0 F60000"] + _square(10, f_inner, "Inner wall")
        lines += ["G1 X0 Y0 F60000"]
    cfg_block = ["; CONFIG_BLOCK_START"] + [f"; {k} = {v}" for k, v in cfg.items()] + ["; CONFIG_BLOCK_END"]
    return "\n".join(lines + cfg_block) + "\n", f_inner


def layer_feeds(g, feature):
    la, out, feat = 0, {}, None
    for ln in g.splitlines():
        if ln.startswith("; CHANGE_LAYER"):
            la += 1
        elif ln.startswith("; FEATURE:"):
            feat = ln.split(":", 1)[1].strip()
        elif ln.startswith("G1 F") and feat == feature:
            out[la] = float(ln[4:])
    return out


def orca_layer_time(g, la):
    units, first = gs.parse(g.splitlines(), math.pi * 1.75 ** 2 / 4)
    us = [u for u in units if u.layer == la]
    return gs._layer_time(us[us.index(units[first[la]]):], lambda u: u.f)


def test_fixture_is_slowed_like_orca():
    g, f_inner = sliced()
    assert f_inner < 60 * 300
    assert abs(orca_layer_time(g, 2) - 12 * 1.001) < 0.02


def test_shorter_cooling_time_undoes_and_redoes_the_slowdown():
    g, f_inner = sliced()
    out, rep = gs.apply(g, CFG, {"slow_down_layer_time": "5"})
    assert rep["slowed_before"] == 3
    inner = layer_feeds(out, "Inner wall")
    assert all(f > f_inner for la, f in inner.items() if la > 1)          # faster than the old slowdown
    assert all(abs(orca_layer_time(out, la) - 5 * 1.001) < 0.02 for la in (2, 3, 4))
    assert layer_feeds(out, "Outer wall") == layer_feeds(g, "Outer wall")  # exempt from the slowdown


def test_no_cooling_needed_restores_the_set_speed():
    g, _ = sliced()
    out, _ = gs.apply(g, CFG, {"slow_down_layer_time": "1"})
    assert all(f == 60 * 300 for la, f in layer_feeds(out, "Inner wall").items() if la > 1)


def test_new_wall_speeds():
    g, _ = sliced()
    out, _ = gs.apply(g, CFG, {"slow_down_layer_time": "1", "inner_wall_speed": "100", "outer_wall_speed": "65"})
    assert all(f == 6000 for la, f in layer_feeds(out, "Inner wall").items() if la > 1)
    outer = layer_feeds(out, "Outer wall")
    assert outer[1] == 3000                                          # first layer: its own speed
    assert all(f == 3900 for la, f in outer.items() if la > 1)


def test_slowdown_never_below_min_speed():
    g, _ = sliced()
    out, _ = gs.apply(g, CFG, {"slow_down_layer_time": "100"})
    assert all(f == 1200 for la, f in layer_feeds(out, "Inner wall").items() if la > 1)


def test_accelerations_by_role():
    g, _ = sliced()
    out, rep = gs.apply(g, CFG, {"default_acceleration": "4000", "outer_wall_acceleration": "3000"})
    m204 = re.findall(r"^M204 S(\d+)", out, re.M)
    assert m204[0] == "500"                                          # first layer untouched
    assert m204[1:] == ["3000", "4000"] * 3
    assert rep["accel_changed"] == 6


def test_fan_follows_the_new_layer_time():
    g, _ = sliced()
    out, _ = gs.apply(g, CFG, {"slow_down_layer_time": "5"})
    # stretched to just above the slowdown time, old 12.012 and new 5.005: t ~ 0 -> 59% -> PWM 150 both
    assert re.findall(r"^M106 S(\d+)", out, re.M) == ["150"] * 3
    out, _ = gs.apply(g, CFG, {"slow_down_layer_time": "1"})        # 3.4 s layer, 2..30 s band
    t = (orca_layer_time(out, 2) - 1) / 29
    assert re.findall(r"^M106 S(\d+)", out, re.M) == [str(int(255.5 * int(math.floor(t * 10 + (1 - t) * 60) + 0.5) / 100))] * 3
    out, _ = gs.apply(g, CFG, {"slow_down_layer_time": "5", "fan_max_speed": "10"})
    assert re.findall(r"^M106 S(\d+)", out, re.M) == ["25"] * 3


def test_nothing_changed_nothing_written():
    g, _ = sliced()
    out, rep = gs.apply(g, CFG, {})
    assert out == g and rep["lines_changed"] == 0 and rep["accel_changed"] == 0 and rep["fan_changed"] == 0


def test_settle_reaches_the_fixed_point_of_the_recommendations():
    from test_even_speed import _dots_gcode
    g = _dots_gcode(sdl=12)
    out, rep = es.settle(g)
    assert rep["values"] and rep["rounds"]
    assert "; even_speed_settled:" in out[:2000]
    cfg = es.parse_config(out)
    assert all(es._num(cfg, k) == float(v) for k, v in rep["values"].items())   # config block says what was applied
    assert es.recommend(es.analyze(out, cfg), cfg) == []
    again, rep2 = es.settle(out)
    assert not rep2["values"]


# ---------------------------------------------------------------- the plugin's settings (Tune)
def _abs_sliced():
    cfg = dict(CFG, filament_type="ABS", slow_down_layer_time="5", inner_wall_speed="200")
    return sliced(layers=8, cfg=cfg)[0]


def test_plugin_defaults_are_the_core_defaults():
    # the settings page's defaults must give exactly what settle() gives without a Tune
    import ast
    src = (REPO / "even_speed" / "__init__.py").read_text()
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "_DEFAULTS")
    defaults = ast.literal_eval(node.value)
    assert es.Tune.from_config(defaults) == es.Tune()
    assert es.Tune.from_config({}) == es.Tune()
    g = _abs_sliced()
    assert es.settle(g)[0] == es.settle(g, tune=es.Tune.from_config(defaults))[0]


def test_tune_from_config_survives_bad_values():
    t = es.Tune.from_config({"cv_goal": "x", "speed_min": 80, "speed_max": 40, "max_time_increase": -5,
                             "apply_accel": False, "cooling": "nonsense"})
    assert t.cv_goal == es.CV_GOAL and t.speed_min == 80 and t.speed_max == 80
    assert t.max_time_increase == float("inf") and t.apply == ("speed", "cooling") and t.cooling == "orca"


def test_time_limit_checked_on_the_result():
    g = _abs_sliced()
    free = es.settle(g, tune=es.Tune(max_time_increase=0.5))[1]
    assert free["time_after_s"] > free["time_before_s"] * 1.10        # the pick alone costs more than 10 %
    out, rep = es.settle(g, tune=es.Tune(max_time_increase=0.10))
    assert rep["time_after_s"] <= rep["time_before_s"] * 1.10
    assert float(rep["values"]["outer_wall_speed"]) > float(free["values"]["outer_wall_speed"])
    assert rep["time_limit"]["speed"] == float(rep["values"]["outer_wall_speed"])
    assert "raised from" in {r["key"]: r for r in rep["recs"]}["outer_wall_speed"]["why"]


def test_unreachable_time_limit_leaves_the_gcode():
    g = _abs_sliced()
    out, rep = es.settle(g, tune=es.Tune(max_time_increase=0.0))
    assert out == g and not rep["values"] and rep["time_limit"]["applied"] is False
    assert "nothing applied" in es.settle_summary(rep)


def test_what_to_change_limits_the_keys():
    g = _abs_sliced()
    for apply in (("speed", "accel"), ("accel", "cooling"), ("cooling",)):
        rep = es.settle(g, tune=es.Tune(apply=apply))[1]
        assert {es._group_of(k) for k in rep.get("values", {})} <= set(apply)
    out, rep = es.settle(g, tune=es.Tune(apply=("speed", "cooling")))
    assert re.findall(r"^M204 S\d+", out, re.M) == re.findall(r"^M204 S\d+", g, re.M)   # accelerations as sliced


def test_wall_speed_range():
    g = _abs_sliced()
    assert float(es.settle(g, tune=es.Tune(speed_max=60, max_time_increase=5))[1]["values"]["outer_wall_speed"]) <= 60
    from test_even_speed import _dots_gcode
    d = _dots_gcode(sdl=12)
    assert float(es.settle(d, tune=es.Tune(speed_min=150, max_time_increase=5))[1]["values"]["outer_wall_speed"]) >= 150


def test_min_layer_time_setting_goes_into_the_preset():
    rep = es.settle(_abs_sliced(), tune=es.Tune(min_layer_time=8, max_time_increase=5))[1]
    assert rep["values"]["slow_down_layer_time"] == "8"
    assert {r["key"]: r for r in rep["recs"]}["slow_down_layer_time"]["old"] == "5"


def test_recs_for_the_button_keep_the_sliced_values_as_old():
    out, rep = es.settle(_abs_sliced())
    cfg = es.parse_config(_abs_sliced())
    for r in rep["recs"]:
        assert float(r["old"]) == es._num(cfg, r["key"]) and str(r["new"]) == str(rep["values"][r["key"]])


def _with_infill(cfg):
    """Per layer: an outer square at its speed (exempt), an inner square and a 100 mm infill line
    both capped by Orca at one feedrate so the layer takes slow_down_layer_time x 1.001."""
    sdl = float(cfg["slow_down_layer_time"])
    t_fixed = 4 * SIDE / float(cfg["outer_wall_speed"]) + 3 * 10.0 / 1000.0  # outer + travels, about
    f_cap = math.floor(60 * 5 * SIDE / (sdl * 1.001 - t_fixed) + 0.5)
    lines = ["G1 X0 Y0 F60000"]
    for la in range(1, 5):
        lines += ["; CHANGE_LAYER", f"G1 Z{0.2 * la:.2f} F600"]
        if la == 1:
            lines += ["M204 S500"] + _square(0, 3000, "Outer wall")
            continue
        lines += ["M106 S150", "M204 S5000", "G1 X0 Y0 F60000"] + _square(0, 12000, "Outer wall")
        lines += ["M204 S8000", "G1 X10 Y0 F60000"] + _square(10, f_cap, "Inner wall")
        lines += ["G1 X20 Y0 F60000", "; FEATURE: Sparse infill", f"G1 F{f_cap}", f"G1 X{20 + SIDE:g} Y0 E{E:.4f}"]
        lines += ["G1 X0 Y0 F60000"]
    cfg_block = ["; CONFIG_BLOCK_START"] + [f"; {k} = {v}" for k, v in cfg.items()] + ["; CONFIG_BLOCK_END"]
    return "\n".join(lines + cfg_block) + "\n"


def test_hidden_lines_slowed_before_the_walls():
    cfg = dict(CFG, sparse_infill_speed="300")
    g = _with_infill(cfg)
    orca, _ = gs.apply(g, cfg, {"inner_wall_speed": "300"})
    hid, _ = gs.apply(g, cfg, {"inner_wall_speed": "300"}, cooling="hidden_first")
    wall_orca, wall_hid = layer_feeds(orca, "Inner wall"), layer_feeds(hid, "Inner wall")
    inf_hid = layer_feeds(hid, "Sparse infill")
    for la in (2, 3, 4):
        assert wall_hid[la] > wall_orca[la]                     # the inner wall keeps more of its speed
        assert inf_hid[la] < wall_hid[la]                       # the infill took the slowdown
        assert abs(orca_layer_time(hid, la) - orca_layer_time(orca, la)) < 0.05 * orca_layer_time(orca, la)


ORCA_OVERHANGS = {"outer_wall_speed": "200", "inner_wall_speed": "300", "enable_overhang_speed": "1", "slowdown_for_curled_perimeters": "0",
                  "overhang_1_4_speed": "0", "overhang_2_4_speed": "50", "overhang_3_4_speed": "30", "overhang_4_4_speed": "10",
                  "bridge_speed": "50", "internal_bridge_speed": "150%"}


@pytest.mark.parametrize("feature, was, wall, want", [
    ("overhang wall", 50, 35, 35),        # wholly over air: the bridge speed, held to the walls
    ("overhang wall", 50, 45, 45),
    ("overhang wall", 50, 95, 50),        # slower than the walls: as set
    ("overhang wall", 33, 45, 33),        # partly held by the layer below: slower on purpose
    ("outer wall", 200, 35, 35),
    ("outer wall", 30, 45, 30),           # 50 % overhang
    ("bridge", 50, 35, 50),               # bridges are not walls
    ("internal bridge", 75, 35, 75),
])
def test_overhangs_and_bridges_against_the_new_wall_speed(feature, was, wall, want):
    new = dict(ORCA_OVERHANGS, outer_wall_speed=str(wall), inner_wall_speed=str(wall))
    for k in ("overhang_2_4_speed", "overhang_3_4_speed"):
        new[k] = str(min(float(new[k]), wall))
    assert gs._new_feed(60.0 * was, feature, None, 0, ORCA_OVERHANGS, new) == pytest.approx(60.0 * want)


def test_overhang_speeds_in_percent_follow_the_wall():
    old = dict(ORCA_OVERHANGS, overhang_2_4_speed="50%", overhang_3_4_speed="30%", overhang_4_4_speed="10%")
    new = dict(old, outer_wall_speed="40")
    assert gs._new_feed(60.0 * 60, "outer wall", None, 0, old, new) == pytest.approx(60.0 * 12)


def test_a_vase_goes_on_to_the_next_layer_without_a_feedrate():
    """The unit of the layer before runs on: the lookup of the layer's first unit crashed, and Orca stopped the slicing."""
    g = "; outer_wall_speed = 100\n; filament_diameter = 1.75\n; filament_type = ABS\n"
    g += "".join(f"; CHANGE_LAYER\n" + ("; FEATURE: Outer wall\nG1 F6000\n" if i == 0 else "") + "".join(f"G1 X{x} Y0 Z{.2 * i + .1:g} E1\n" for x in (20, 0)) for i in range(4))
    old = {"outer_wall_speed": ["100"], "filament_diameter": ["1.75"], "slow_down_for_layer_cooling": ["0"]}
    out, rep = gs.apply(g, old, {"outer_wall_speed": ["50"]})
    assert re.findall(r" F(\d+)", out)[0] == "6000" and " F3000" in out and sum(q.count("F") for q in out.split("CHANGE_LAYER")[3:4]) <= 1
    same, _ = gs.apply(g, old, {})
    assert same == g


def _rows(*speeds, grow=0.0):
    """One row for zones() per layer: the outer wall at that speed, the outline growing by grow a layer."""
    return {i + 2: ({v: 100.0}, (-grow * i, 0, 20 + grow * i, 20)) for i, v in enumerate(speeds)}


@pytest.mark.parametrize("rows, short, want", [
    (_rows(200, 200, 60, 60, 60, 200), (), {4: 60, 5: 60, 6: 60}),          # a height range
    (_rows(200, 60, 60, 200), (), {}),                                      # two layers are not one
    (_rows(200, 61.3, 61.3, 61.3, 200), (), {}),                            # the cooling slowdown gives odd speeds
    (_rows(200, 60, 60, 60, 60), range(9), {}),                             # as short as the layer time: may be the cooling
    (_rows(60, 60, 60, 47.1, 60, 60, 60), (5,), {i: 60 for i in range(2, 9)}),      # one cooled layer inside the range
    (_rows(200, 60, 60, 60, 60, grow=.2), (), {}),                          # leans out: overhang speed
])
def test_height_ranges_are_told_from_other_slow_layers(rows, short, want):
    assert gs.zones(rows, 200.0, 10.0, short) == want


@pytest.mark.parametrize("rank, want", [(0, 50), (1, 87.5), (2, 125), (4, 200), (9, 200)])
def test_speed_climbs_over_the_slow_layers(rank, want):
    cfg = {"outer_wall_speed": "200", "initial_layer_speed": "50", "slow_down_layers": "4"}
    assert gs.speed_of(cfg, "outer wall", None, 0, rank) == pytest.approx(want)


def test_ranks_start_anew_with_every_part():
    g = "".join(f"; CHANGE_LAYER\n; Z_HEIGHT: {z}\n" for z in (.2, .4, .6, .2, .4)).splitlines()
    assert gs.ranks(g) == {1: 0, 2: 1, 3: 2, 4: 0, 5: 1}


def test_bridge_acceleration_in_percent_is_of_the_outer_wall():
    cfg = {"default_acceleration": "8000", "outer_wall_acceleration": "5000", "bridge_acceleration": "50%", "sparse_infill_acceleration": "100%"}
    assert gs.accel_of(cfg, "bridge") == gs.accel_of(cfg, "internal bridge") == 2500 and gs.accel_of(cfg, "sparse infill") == 8000
