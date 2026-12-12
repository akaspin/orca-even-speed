"""gcode_settings: speeds, accelerations, cooling slowdown and fan of a sliced G-code redone with
other settings, the way Orca's CoolingBuffer would have done them."""
import math
import re
import sys
from pathlib import Path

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
