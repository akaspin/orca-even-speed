"""Even Speed: what is inside the recesses of a part is found and left alone."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "even_speed" / "core"))
import gcode_kinematics as gk  # noqa: E402
import gcode_settings as gs  # noqa: E402
import inside_details as idt  # noqa: E402

CFG = {"outer_wall_speed": ["100"], "inner_wall_speed": ["100"], "top_surface_speed": ["150"], "outer_wall_acceleration": ["5000"],
       "inner_wall_acceleration": ["5000"], "top_surface_acceleration": ["5000"], "default_acceleration": ["5000"], "slow_down_for_layer_cooling": ["0"],
       "filament_diameter": ["1.75"], "wall_loops": "2", "slow_down_layers": "0"}


def ring(r, x=0.0, y=0.0, f=6000):
    p = [(x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r), (x - r, y - r)]
    return [f"G1 X{p[0][0]} Y{p[0][1]} F60000", f"G1 F{f}"] + [f"G1 X{a} Y{b} E1" for a, b in p[1:]]


def tray(top=20, floor=3, wall=8.0, name="Tray", x=0.0):
    """A box of 40 mm with a pocket of (40 - 2 wall) mm above layer `floor`."""
    hole = 20 - wall
    out = {}
    for la in range(1, top + 1):
        q = [f"; printing object {name} id:0 copy 0", "M204 S5000", "; FEATURE: Outer wall"] + ring(20, x) + ["; FEATURE: Inner wall"] + ring(19.55, x)
        if la > floor:
            q += ["; FEATURE: Inner wall"] + ring(hole + .45, x) + ["; FEATURE: Outer wall"] + ring(hole, x)
        if la == floor or la == top:
            q += ["; FEATURE: Top surface", f"G1 X{x - 5} Y0 F60000", "G1 F9000", f"G1 X{x + 5} Y0 E1"] if la == floor else \
                 ["; FEATURE: Top surface", f"G1 X{x - 16} Y-10 F60000", "G1 F9000", f"G1 X{x - 16} Y10 E1"]
        out[la] = q
    return out


def gcode(*parts):
    n = max(max(p) for p in parts)
    out = ["G90", "M83"]
    for la in range(1, n + 1):
        out += ["; CHANGE_LAYER", f"; Z_HEIGHT: {la * .2:g}", "; LAYER_HEIGHT: 0.2", f"G1 Z{la * .2:g} F1200"]
        for p in parts:
            out += p.get(la, [])
    return "\n".join(out) + "\n"


def inside(g, loops=2):
    segs = gk.compute_kinematics(g, CFG)["segments"]
    num = idt.ordinals(g.splitlines())
    got = idt.find(g, segs, loops)
    return {(s.feature.lower(), round(max(abs(s.x), abs(s.y)), 2), s.layer) for s in segs if s.e > 0 and num[s.line] in got}


def test_pocket_and_its_floor():
    got = inside(gcode(tray()))
    layers = sorted({la for _, _, la in got})
    assert {r for f, r, _ in got if "wall" in f} == {12.0, 12.45}
    assert len({la for f, _, la in got if "wall" in f}) == 17
    assert [la for f, _, la in got if f == "top surface"] == [layers[0]]           # the floor, not the rim


def test_wall_backing_the_outside_stays():
    assert not {r for f, r, _ in inside(gcode(tray(wall=1.0))) if "wall" in f}


def test_shallow_floor_is_part_of_the_face():
    assert not [1 for f, _, _ in inside(gcode(tray(top=6, floor=3))) if f == "top surface"]


def test_part_inside_another_is_not_a_detail():
    small = {la: [q.replace("Tray", "Pin") for q in v] for la, v in tray(top=20, floor=20).items()}
    small = {la: [f"; printing object Pin id:1 copy 0", "; FEATURE: Outer wall"] + ring(3) for la in small}
    got = inside(gcode(tray(), small))
    assert not [r for _, r, _ in got if r == 3.0]
    assert got


@pytest.mark.parametrize("speed", ["60", "120"])
def test_never_slowed(speed):
    g = gcode(tray())
    leave = idt.find(g, gk.compute_kinematics(g, CFG)["segments"], 2)
    new = {"outer_wall_speed": [speed], "inner_wall_speed": [speed], "outer_wall_acceleration": ["2000"], "inner_wall_acceleration": ["2000"], "top_surface_speed": ["70"]}
    out, _ = gs.apply(g, CFG, new, leave=leave)
    num, seen = idt.ordinals(out.splitlines()), {}
    for s in gk.compute_kinematics(out, CFG)["segments"]:
        if s.e > 0 and s.z > .3:              # the first layer has speeds of its own
            seen.setdefault((s.feature.lower(), num[s.line] in leave), set()).add((round(s.v_target), round(s.accel)))
    v = int(speed)
    assert seen["outer wall", False] == seen["inner wall", False] == {(v, 2000)}
    assert seen["outer wall", True] == seen["inner wall", True] == {(max(v, 100), 5000)}
    assert seen["top surface", True] == {(150, 5000)}
    assert {q for q, _ in seen["top surface", False]} == {70}


def test_nothing_to_leave_changes_nothing():
    g = gcode(tray())
    new = {"outer_wall_speed": ["60"], "outer_wall_acceleration": ["2000"]}
    assert gs.apply(g, CFG, new)[0] == gs.apply(g, CFG, new, leave=frozenset())[0]
