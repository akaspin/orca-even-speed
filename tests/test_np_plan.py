"""The planners on arrays give what the loops gave."""
import math
import random
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "even_speed" / "core"))
import gcode_kinematics as gk
import gcode_time as gt
import np_plan

JERK = (9.0, 9.0, 3.0)


def segs(n, seed):
    r = random.Random(seed); out = []
    for i in range(n):
        a = r.uniform(0, 2 * math.pi); out.append(gk.Seg(x=0, y=0, z=.2, layer=i // 40, feature="Outer wall", length=r.choice([.02, .3, 5, 60]), e=.1,
                                                         v_target=r.choice([20.0, 80.0, 300.0]), accel=r.choice([500.0, 4000.0]), dir=(math.cos(a), math.sin(a), 0.0)))
    return out


@pytest.mark.parametrize("seed", range(4))
def test_one_long_run(seed):
    a, b = segs(480, seed), segs(480, seed); gk.plan(a, {}, JERK); np_plan.plan_all(b, JERK)
    for k in ("v_enter", "v_exit", "v_peak", "seg_time"):
        assert [getattr(s, k) for s in b] == pytest.approx([getattr(s, k) for s in a], rel=1e-12, abs=1e-12)


def test_many_runs_at_once():
    runs = [segs(n, n) for n in (1, 2, 7, 120)]; ent, out, pk, t = np_plan.Runs(runs).plan(60.0, 2000.0, JERK); k = 0
    for r in runs:
        for s in r:
            s.v_target, s.accel = min(s.v_target, 60.0), 2000.0
        gk.plan(r, {}, JERK)
        for s in r:
            assert (ent[k], out[k], pk[k], t[k]) == pytest.approx((s.v_enter, s.v_exit, s.v_peak, s.seg_time), rel=1e-12, abs=1e-12); k += 1


def slow_times(n_lines, li, dist, a, v, vmax, nominal, safe, last, extra):
    """The planner as it was before the arrays: one stretch between two stops after another."""
    t, v0 = [0.0] * n_lines, [0.0] * len(li); begin = 0
    for end in np.flatnonzero(last):
        v0[end] = min(vmax[end], math.sqrt(safe[end] ** 2 + 2 * a[end] * dist[end]))
        for i in range(end, begin, -1):
            v0[i - 1] = vmax[i - 1] if nominal[i - 1] else min(vmax[i - 1], math.sqrt(v0[i] ** 2 + 2 * a[i - 1] * dist[i - 1]))
        for i in range(begin, end):
            if not nominal[i] and v0[i] < v0[i + 1]:
                v0[i + 1] = min(v0[i + 1], math.sqrt(v0[i] ** 2 + 2 * a[i] * dist[i]))
        for i in range(begin, end + 1):
            if dist[i] <= 0:
                continue
            v1 = v0[i + 1] if i < end else safe[i]; d0, d1, w = max(0., (v[i] ** 2 - v0[i] ** 2) / (2 * a[i])), max(0., (v[i] ** 2 - v1 ** 2) / (2 * a[i])), v[i]
            if d0 + d1 > dist[i]:
                d0 = min(max((2 * a[i] * dist[i] - v0[i] ** 2 + v1 ** 2) / (4 * a[i]), 0.), dist[i]); d1 = dist[i] - d0; w = math.sqrt(v0[i] ** 2 + 2 * a[i] * d0)
            t[li[i]] += (math.sqrt(v0[i] ** 2 + 2 * a[i] * d0) - v0[i]) / a[i] + max(0., dist[i] - d0 - d1) / w + (w - math.sqrt(max(0., w * w - 2 * a[i] * d1))) / a[i]
        begin = end + 1
    for i, x in extra:
        t[i] += x
    return t


@pytest.mark.parametrize("seed", range(4))
def test_orca_times(seed):
    r = np.random.default_rng(seed); n = 300; li = np.sort(r.integers(0, 200, n)); a = r.choice([500., 5000.], n); dist = r.choice([0., .05, 1., 40.], n)
    v = r.choice([20., 100., 300.], n); safe = np.minimum(v, 9.0); vmax = np.minimum(v, r.uniform(5, 300, n)); vmax = np.maximum(vmax, safe); last = r.random(n) < .05; last[-1] = True
    nominal = v <= np.sqrt(safe ** 2 + 2 * a * dist); args = (200, li, dist, a, v, vmax, nominal, safe, last, [(3, 7.5)])
    assert np_plan.orca_times(*args) == pytest.approx(slow_times(*args), rel=1e-9, abs=1e-9)


def test_times_from_memory_are_the_same_times():
    """Even Time asks for the times of nearly the same file again and again."""
    def file(v):
        o = ["M83", "M204 S5000", "G1 X0 Y0 Z.2 F6000"]
        for k in range(12):
            o += ["; FEATURE: " + ("Outer wall" if k % 3 else "Prime tower"), f"G1 F{v if k == 6 else 3000}"] + [f"G1 X{10 * (i % 2) + k} Y{i} E.2" for i in range(9)]
            o += [["M400 S3"], ["T1"], ["M204 S800"], ["G92 E0"], []][k % 5]
        return "\n".join(o)
    cfg = {"machine_max_speed_x": "300", "machine_max_speed_y": "300", "filament_diameter": ["1.75", "1.75"], "machine_load_filament_time": "20"}; memo = {}
    gt.line_times(file(3000), cfg, memo); before = len(memo); got = gt.line_times(file(900), cfg, memo)
    assert got == gt.line_times(file(900), cfg) and got != gt.line_times(file(3000), cfg) and 0 < len(memo) - before < before / 2
