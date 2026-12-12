#!/usr/bin/env python3
"""Even Speed: analysis and equalization of the wall speed in sliced G-code.

Walls band for two reasons (docs/rules.md): the motion planner cannot reach the set feedrate
on short segments (a saw in Actual Speed), and the cooling slowdown changes the speed with
height. What fixes it is bringing the set speed down to the reachable one, not accelerations
or switches.

  analyze(gcode)      - Actual Speed of the walls per type, nozzle and height band: spread,
                        layers slowed by cooling, fan.
  recommend(a, cfg)   - preset changes by the rules of docs/rules.md: wall speed, flow headroom,
                        cooling slowdown and outer wall acceleration for any material; the
                        ABS/ASA ranges (cooling time, fan, accelerations) for ABS and ASA only.
  equalize(gcode)     - one feedrate per wall type and nozzle, the reachable one; only ever
                        lowered, the original feedrate is restored after the wall.

Standard library only (goes into the Orca plugin wheel next to gcode_kinematics.py).
"""
from __future__ import annotations

import dataclasses
import math
import re
import statistics

try:
    from . import gcode_kinematics as gk          # scripts/lib as a package
except ImportError:                               # plugin wheel: core/ on sys.path
    import gcode_kinematics as gk

CLASSES = {"outer wall": "outer", "inner wall": "inner"}
BAND_MM = 10.0
CV_GOAL = 12.0             # <12% = even (docs/rules.md, "How to read the numbers")
CV_SOFT = 25.0             # >25% = banding likely
SLOWED = 0.95              # layer feedrate < 95% of the usual one = slowed by cooling
FLOW_HEADROOM = 0.85       # wall flow peak above 85% of the filament's max = little margin (docs/rules.md)
ACCEL_STEP = 500.0
ACCEL_MIN = 1000.0
_NUM = re.compile(r"^-?\d*\.?\d+(?:e-?\d+)?%?$", re.I)
_F = re.compile(r"\bF(-?\d*\.?\d+)")
_CFG_LINE = re.compile(r"^; (\w+) = (.*)$")
_MOTION = ("G0 ", "G1 ", "G2 ", "G3 ")
SRC_WALLS = "docs/rules.md#one-wall-speed: only bringing the set speed down to the reachable one evens the walls"
SRC_COOL = "docs/rules.md#cooling: slow_down_layer_time 5 s (slows tiny layers only), fan_max = fan_min for ABS"
SRC_ACCEL = "docs/rules.md#abs-accelerations: default 3000-4000, outer wall 2000-2500, inner wall not 0"
SRC_FLOW = "docs/rules.md#flow-headroom: keep the wall flow peak under 85% of the filament's max volumetric speed"
SRC_COOL_WALLS = "docs/rules.md#cooling-walls: walls no faster than the cooling slowdown takes them, so it stops changing them"
SRC_OVERHANG = "docs/rules.md#overhang-speeds: the slicer uses the overhang speed instead of the wall speed even when it is faster"
OVERHANG_KEYS = ("overhang_1_4_speed", "overhang_2_4_speed", "overhang_3_4_speed",
                 "overhang_4_4_speed", "overhang_totally_speed")
SRC_ACCEL_SLICE = "docs/rules.md#acceleration-from-the-slice: no more outer wall acceleration than the wall speed needs"


# ---------------------------------------------------------------- config
def parse_config(gcode: str) -> dict:
    """The `; key = value` block of the G-code (Orca and Studio write it at the end).
    Comma-separated numeric lists -> list[str], the rest -> str."""
    cfg: dict = {}
    start = gcode.rfind("CONFIG_BLOCK_START")
    body = gcode[start:] if start >= 0 else gcode
    for line in body.splitlines():
        m = _CFG_LINE.match(line)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        parts = [p.strip() for p in v.split(",")]
        cfg[k] = parts if len(parts) > 1 and all(_NUM.match(p) for p in parts) else v
    return cfg


def filament_slots(gcode: str) -> list[int]:
    """Filament slots (1-based) the plate prints with: the header line `; filament: 2[,3]`."""
    m = re.search(r"^; filament: ([\d,\s]+)$", gcode[:20000], re.M)
    return [int(x) for x in re.findall(r"\d+", m.group(1))] if m else []


def _num(cfg: dict, key: str, idx: int = 0, default=None):
    v = cfg.get(key)
    if isinstance(v, list):
        v = v[idx] if idx < len(v) else (v[0] if v else None)
    if isinstance(v, str) and ";" in v:
        v = v.split(";")[idx] if idx < len(v.split(";")) else v.split(";")[0]
    try:
        return float(str(v).rstrip("%"))
    except (TypeError, ValueError):
        return default


def _str(cfg: dict, key: str, idx: int = 0) -> str:
    v = cfg.get(key, "")
    if isinstance(v, list):
        return v[idx] if idx < len(v) else (v[0] if v else "")
    parts = str(v).split(";")
    return parts[idx] if idx < len(parts) else parts[0]


# ---------------------------------------------------------------- metrics
def _cv(vals) -> float:
    vals = list(vals)
    if len(vals) < 2:
        return 0.0
    m = statistics.fmean(vals)
    return statistics.pstdev(vals) / m * 100.0 if m > 0 else 0.0


def _wquant(pairs, q: float) -> float:
    """Quantile q of length-weighted values: pairs = [(value, weight)]."""
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    if total <= 0:
        return 0.0
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= q * total:
            return v
    return pairs[-1][0]


def _klass(feature: str):
    return CLASSES.get(feature.strip().lower())


def _groups(segs):
    """Wall segments per (class, tool), the first wall layer left out: it is slow on purpose
    (and a purge line before the part can sit on an earlier layer index)."""
    first = min((s.layer for s in segs if s.e > 0 and _klass(s.feature)), default=None)
    g: dict = {}
    for s in segs:
        if s.e > 0 and s.layer != first:
            k = _klass(s.feature)
            if k:
                g.setdefault((k, s.tool), []).append(s)
    return g


def _layer_ref(segs) -> dict:
    """Usual feedrate of the wall on each layer: 90th percentile of F by length. The cooling
    slowdown lowers the whole layer, so it moves this; the overhang slowdown lowers only the
    overhanging pieces, so it does not."""
    by: dict = {}
    for s in segs:
        by.setdefault(s.layer, []).append((s.v_target, s.length))
    return {k: _wquant(v, 0.9) for k, v in by.items()}


def _steady(segs):
    """The wall without the pieces the slicer slows on purpose (overhangs, bridges): F well
    below the usual feedrate of their layer. Those are not banding and no cap should chase them."""
    ref = _layer_ref(segs)
    return [s for s in segs if s.v_target >= SLOWED * ref[s.layer]]


def _mm3_per_mm(segs) -> float:
    """Median cross-section of the line, mm^3 per mm (flow / speed, from the G-code's E)."""
    v = [s.flow / s.v_peak for s in segs if s.v_peak > 0 and s.flow > 0]
    return statistics.median(v) if v else 0.0


def _group_stats(segs, cfg_speed, max_vol=None, flow_ratio=1.0, edited=False):
    all_len = sum(s.length for s in segs)
    segs = _steady(segs)
    vp = [s.v_peak for s in segs]
    meds = sorted(_layer_ref(segs).values())
    xs = _mm3_per_mm(segs)
    # a slowed layer: its median feedrate is well below the speed the slicer would give the wall
    # without cooling: the config speed, cut by the filament's max volumetric speed (the slicer
    # divides by the line's section without the flow ratio, E carries it). After our own edit F is
    # below the config everywhere: then the usual feedrate of the wall (90th percentile of layers).
    ref = None
    if cfg_speed and not edited:
        ref = cfg_speed
        if max_vol and xs:
            ref = min(ref, max_vol / (xs / (flow_ratio or 1.0)))
    if ref is None:
        ref = meds[min(len(meds) - 1, int(0.9 * len(meds)))]
    slowed_meds = [m for m in meds if m < SLOWED * ref]
    slowed = len(slowed_meds)
    length = sum(s.length for s in segs)
    reach = sum(s.length for s in segs if s.v_peak >= 0.95 * s.v_target) / length if length else 0.0
    return {
        "n": len(segs),
        "length_mm": round(length, 1),
        "config_speed": cfg_speed,
        "target_median": round(statistics.median(s.v_target for s in segs), 1),
        "actual_median": round(statistics.median(vp), 1),
        "actual_wmedian": round(_wquant([(s.v_peak, s.length) for s in segs], 0.5), 1),
        "cv": round(_cv(vp), 1),
        "reach": round(reach * 100, 1),
        "layers": len(meds),
        "slowed_on_purpose_pct": round((1 - length / all_len) * 100, 1) if all_len else 0.0,
        "layers_slowed": slowed,
        "slowed_to": round(min(slowed_meds), 1) if slowed_meds else None,
        "unslowed_speed": round(ref, 1),
        "mm3_per_mm": round(xs, 4),
        "flow_p95": round(_wquant([(s.flow, s.length) for s in segs], 0.95), 2),
        "max_vol": max_vol,
        "verdict": _verdict(_cv(vp)),
    }


def _verdict(cv: float) -> str:
    return "banding likely" if cv > CV_SOFT else ("soft" if cv > CV_GOAL else "even")


def _bands(segs):
    out: dict = {}
    for s in segs:
        out.setdefault(int(s.z // BAND_MM), []).append(s)
    rows = []
    for b in sorted(out):
        ss = out[b]
        rows.append({"z": f"{b * BAND_MM:g}–{(b + 1) * BAND_MM:g}",
                     "actual_median": round(statistics.median(s.v_peak for s in ss), 1),
                     "fan_median": round(statistics.median(s.fan for s in ss), 1),
                     "n": len(ss)})
    return rows


def analyze(gcode: str, cfg: dict | None = None, kin: dict | None = None,
            max_time_increase: float = 0.10, preset_rules: bool = True) -> dict:
    """preset_rules=False: the G-code as it is (equalize); the ABS cooling time is not assumed
    to be lowered to 5 s, so the cooling slowdown limits the wall speed for ABS too."""
    cfg = cfg if cfg is not None else parse_config(gcode)
    kin = kin if kin is not None else gk.compute_kinematics(gcode, cfg)
    segs = kin["segments"]
    groups = _groups(segs)
    edited = "; even_speed:" in gcode[:20000]
    slots = filament_slots(gcode) or [t + 1 for t in sorted({t for _, t in groups})]
    out = {"total_time_s": kin["summary"]["total_time_s"], "groups": {}, "bands": {},
           "filaments": {sl: _str(cfg, "filament_type", sl - 1).strip('"').upper() for sl in slots}}
    for (k, t), ss in sorted(groups.items()):
        key = f"{k}/T{t}"
        out["groups"][key] = _group_stats(ss, _num(cfg, f"{k}_wall_speed", t),
                                          _num(cfg, "filament_max_volumetric_speed", t),
                                          _num(cfg, "filament_flow_ratio", t, 1.0), edited)
        if k == "outer":
            out["bands"][key] = _bands(ss)
            st = _steady(ss)
            cap, cv, dt = _pick_cap(st, out["total_time_s"] * max_time_increase,
                                    statistics.median(s.v_target for s in st))
            out["groups"][key].update(cap=cap, cap_cv=round(cv, 1), cap_dt_s=round(dt, 1))
    # one speed for both walls: the lowest of what the reachable speed, the flow headroom and
    # the cooling slowdown allow; its cost estimated with the planner
    gs = out["groups"]
    limits = {}
    caps = [g["cap"] for k, g in gs.items() if k.startswith("outer/") and g.get("cap")]
    if caps:
        limits["reach"] = min(caps)
    for k, g in gs.items():
        if g["max_vol"] and g["mm3_per_mm"] and g["flow_p95"] > FLOW_HEADROOM * g["max_vol"]:
            v = FLOW_HEADROOM * g["max_vol"] / g["mm3_per_mm"]
            limits["flow"] = min(limits.get("flow", v), v)
        # ABS/ASA get slow_down_layer_time 5 (recommend): the slowdown will stop at these layers
        if k.startswith("outer/") and g["slowed_to"] and not edited and not (
                preset_rules and _abs_like(out["filaments"]) and (_num(cfg, "slow_down_layer_time") or 0) > 5):
            limits["cooling"] = min(limits.get("cooling", g["slowed_to"]), g["slowed_to"])
    if limits:
        lo = min(limits.values())
        step = 10.0 if lo >= 100 else (5.0 if lo >= 40 else 1.0)
        v = max(10.0, math.floor(lo / step) * step)
        out["walls_speed"] = {"speed": v, "limits": {k: round(x, 1) for k, x in limits.items()},
                              "dt_s": round(sum(
            _capped_time(s, v) - s.seg_time for ss in groups.values() for s in ss
            if s.v_peak > v or s.v_enter > v or s.v_exit > v), 1)}
    outer = [ss for (k, _), ss in groups.items() if k == "outer"]
    if outer:
        v = out.get("walls_speed", {}).get("speed") or max(s.v_target for ss in outer for s in ss)
        out["accel"] = _accel_for([s for ss in outer for s in _steady(ss)], v, cfg,
                                   out["total_time_s"] * 0.02)
    lt = sorted(kin["layer_times"].values())
    out["layer_time"] = {"min": round(lt[0], 1) if lt else 0, "median": round(lt[len(lt) // 2], 1) if lt else 0}
    return out


# ---------------------------------------------------------------- recommend
def _fmt_list(cfg: dict, key: str, value) -> str:
    """The value shaped like the config key: a numeric list keeps its length."""
    v = cfg.get(key)
    sv = f"{value:g}" if isinstance(value, (int, float)) else str(value)
    if isinstance(v, list):
        return ",".join([sv] * len(v))
    return sv


def _abs_like(filaments: dict) -> bool:
    types = set(filaments.values())
    return bool(types) and types <= {"ABS", "ASA"}


def recommend(a: dict, cfg: dict) -> list[dict]:
    """Preset changes. process keys: speeds and accelerations; filament keys: cooling.
    Wall speed and outer wall acceleration for any material, from the slice itself; the ABS/ASA
    ranges (cooling time, fan, accelerations) only for ABS and ASA."""
    abs_like = _abs_like(a["filaments"])
    recs: list[dict] = []

    def add(key, scope, old, new, why, src):
        if old is None or abs(float(old) - float(new)) < 1e-6:
            return
        recs.append({"key": key, "scope": scope, "old": f"{old:g}", "new": f"{new:g}",
                     "value": _fmt_list(cfg, key, new), "why": why, "source": src})

    outer = [g for k, g in a["groups"].items() if k.startswith("outer/")]
    ws = a.get("walls_speed")
    if outer and ws:
        v = ws["speed"]
        lim = {k: x for k, x in ws["limits"].items() if x < v + 10}   # the ones that set v
        g = max(outer, key=lambda g: g["cv"])
        why, src = [], []
        if "reach" in lim:
            why.append(f"outer wall: set {g['target_median']:g} mm/s, speed spread {g['cv']:g}%; "
                       f"at {g['cap']:g} mm/s ~{g['cap_cv']:g}%")
            src.append(SRC_WALLS)
        if "flow" in lim:
            fk, f = max(((k, x) for k, x in a["groups"].items() if x["max_vol"]),
                        key=lambda kx: kx[1]["flow_p95"] / kx[1]["max_vol"])
            why.append(f"{fk.split('/')[0]} wall flow peaks at {f['flow_p95']:g} mm3/s, "
                       f"{f['flow_p95'] / f['max_vol'] * 100:.0f}% of the filament's max {f['max_vol']:g}")
            src.append(SRC_FLOW)
        if "cooling" in lim:
            why.append(f"the cooling slowdown takes the outer wall to {g['slowed_to']:g} mm/s on "
                       f"{g['layers_slowed']} layers (unslowed {g['unslowed_speed']:g})")
            src.append(SRC_COOL_WALLS)
        why = "; ".join(why) + f"; one speed for both walls; time +{ws['dt_s'] / 60:.0f} min"
        for key in ("outer_wall_speed", "inner_wall_speed"):
            old = _num(cfg, key)
            if old is not None and old > v:
                add(key, "process", old, v, why, " | ".join(src))
        if (_num(cfg, "enable_overhang_speed") or 0) > 0:
            for key in OVERHANG_KEYS:
                old = _num(cfg, key)
                if old and old > v:
                    add(key, "process", old, v,
                        f"overhanging wall pieces run at {old:g} mm/s, faster than the walls at {v:g}: "
                        f"the slicer puts the overhang speed in place of the wall speed, it does not cap it",
                        SRC_OVERHANG)
    if outer and abs_like:
        slowed = sum(g["layers_slowed"] for g in a["groups"].values())
        f0 = min(a["filaments"]) - 1
        sl = _num(cfg, "slow_down_layer_time", f0)
        if slowed and sl is not None and sl > 5:
            add("slow_down_layer_time", "filament", sl, 5,
                f"{slowed} wall layers are slowed down for cooling: the speed changes with height", SRC_COOL)
        fmin, fmax = _num(cfg, "fan_min_speed", f0), _num(cfg, "fan_max_speed", f0)
        fans = [r["fan_median"] for b in a["bands"].values() for r in b]
        if fmin is not None and fmax is not None and fmax > fmin and fans and max(fans) - min(fans) > 10:
            add("fan_max_speed", "filament", fmax, fmin,
                f"the wall fan changes with height, {min(fans):g}-{max(fans):g}%: keep it steady for ABS", SRC_COOL)

    if abs_like:
        da = _num(cfg, "default_acceleration")
        if da is not None and da > 4000:
            add("default_acceleration", "process", da, 4000, "above the ABS range 3000-4000", SRC_ACCEL)
        oa = _num(cfg, "outer_wall_acceleration")
        if oa is not None and oa > 2500:
            add("outer_wall_acceleration", "process", oa, 2500, "above the range 2000-2500", SRC_ACCEL)
        elif oa is not None and 0 < oa < 2000:
            add("outer_wall_acceleration", "process", oa, 2000, "below 2000 it only costs time, no quality gain", SRC_ACCEL)
        ia = _num(cfg, "inner_wall_acceleration")
        if ia == 0 and da:
            add("inner_wall_acceleration", "process", ia, min(da, 4000), "0 = same as the default acceleration", SRC_ACCEL)
    else:
        acc = a.get("accel") or {}
        oa = _num(cfg, "outer_wall_acceleration")
        if acc.get("suggest") and oa and acc["suggest"] < oa:
            add("outer_wall_acceleration", "process", oa, acc["suggest"],
                f"at {acc['speed']:g} mm/s the outer wall is as even at {acc['suggest']:g} mm/s2 "
                f"(speed spread {acc['cv_at']:g}% vs {acc['cv']:g}%), time +{acc['dt_s'] / 60:.1f} min; "
                f"lower acceleration = smaller flow jumps in the nozzle", SRC_ACCEL_SLICE)
    return recs


def _accel_for(segs, v, cfg, budget_s):
    """The lowest outer wall acceleration (steps of 500 from 1000) at which the wall, capped at v,
    is as even as at the current one (spread within +1 point) and the time grows within budget_s.
    "As even": the spread stays within +2 points of the current one. Suggested
    only when it saves at least two steps. The planner is re-run on the wall runs alone (their
    joins to other lines are not planned): an estimate."""
    cur = statistics.median(s.accel for s in segs)
    runs, run = [], []
    for s in segs:
        if run and (s.layer != run[-1].layer or abs(s.x0 - run[-1].x) > 1e-3 or abs(s.y0 - run[-1].y) > 1e-3):
            runs.append(run)
            run = []
        run.append(s)
    if run:
        runs.append(run)

    def sim(acc):
        vp, t = [], 0.0
        for r in runs:
            c = [dataclasses.replace(s, accel=acc, v_target=min(s.v_target, v)) for s in r]
            gk.plan(c, cfg)
            vp += [x.v_peak for x in c]
            t += sum(x.seg_time for x in c)
        return _cv(vp), t

    cv0, t0 = sim(cur)
    out = {"current": cur, "speed": v, "cv": round(cv0, 1), "suggest": None}
    cands = [ACCEL_MIN + k * ACCEL_STEP for k in range(int((cur - ACCEL_MIN) // ACCEL_STEP) + 1)]
    cands = [c for c in cands if c <= cur - ACCEL_STEP]
    lo, hi, best = 0, len(cands) - 1, None
    while lo <= hi:                       # evenness grows with acceleration: lowest one that holds
        mid = (lo + hi) // 2
        cv, t = sim(cands[mid])
        if cv <= cv0 + 2.0 and t - t0 <= budget_s:
            best, hi = (cands[mid], cv, t - t0), mid - 1
        else:
            lo = mid + 1
    if best and best[0] <= cur - 2 * ACCEL_STEP:
        out.update(suggest=best[0], cv_at=round(best[1], 1), dt_s=round(best[2], 1))
    return out


# ---------------------------------------------------------------- equalize
def _capped_time(s, v):
    vi, vo, vp = min(s.v_enter, v), min(s.v_exit, v), min(s.v_peak, v)
    return gk._seg_time(vi, vp, vo, s.accel, s.length)


def _pick_cap(segs, budget_s, upper=None):
    """The highest V at which the spread of min(v_peak, V) <= CV_GOAL within the time budget;
    if unreachable, the lowest V within the budget. None: no edit needed or none affordable.
    upper: the set feedrate of the wall; a cap at or above it changes nothing."""
    base_cv = _cv(s.v_peak for s in segs)
    if base_cv <= CV_GOAL:
        return None, base_cv, 0.0
    top = max(s.v_peak for s in segs)
    if upper:
        top = min(top, upper - 1.0)
    best = None
    for v in range(int(top // 5) * 5, 14, -5):
        dt = sum(_capped_time(s, v) - s.seg_time for s in segs if s.v_peak > v or s.v_enter > v or s.v_exit > v)
        if dt > budget_s:
            break
        cv = _cv(min(s.v_peak, v) for s in segs)
        best = (v, cv, dt)
        if cv <= CV_GOAL:
            break
    if best is None or base_cv - best[1] < 2.0:
        return None, base_cv, 0.0
    return best


def _set_f(line: str, f: float) -> str:
    code, sep, comment = line.partition(";")
    fs = f"F{int(round(f))}"
    if _F.search(code):
        code = _F.sub(fs, code, count=1)
    else:
        code = code.rstrip() + " " + fs
    return code + sep + comment


def equalize(gcode: str, cfg: dict | None = None, kin: dict | None = None,
             walls=("outer",), max_time_increase: float = 0.10, verify: bool = True) -> tuple[str, dict]:
    """verify=False: no second kinematics pass; spread and time are estimates."""
    cfg = cfg if cfg is not None else parse_config(gcode)
    kin = kin if kin is not None else gk.compute_kinematics(gcode, cfg)
    total = kin["summary"]["total_time_s"]
    budget = total * max_time_increase
    caps: dict[int, float] = {}
    report = {"groups": {}, "time_before_s": total}
    groups = _groups(kin["segments"])
    # one speed for the walls, the one the preset rules give (reachable, flow headroom, no faster
    # than the slowest layer the cooling slowdown made): it evens the walls along and up the part
    ws = analyze(gcode, cfg, kin, max_time_increase, preset_rules=False).get("walls_speed")
    common = None
    if ws:
        common = ws["speed"]
        dt_common = sum(_capped_time(s, common) - s.seg_time for (k, _), ss in groups.items()
                        if k in walls for s in ss
                        if s.v_peak > common or s.v_enter > common or s.v_exit > common)
        if dt_common > budget:
            common = None
        report["walls_speed"] = ws["speed"]
    for (k, t), ss in sorted(groups.items(), key=lambda kv: kv[0][0] != "outer"):
        if k not in walls:
            continue
        st = _steady(ss)
        if common is not None:
            v = common if any(s.v_target > common for s in ss) else None
            dt = sum(_capped_time(s, common) - s.seg_time for s in ss
                     if s.v_peak > common or s.v_enter > common or s.v_exit > common) if v else 0.0
            cv_est = _cv(min(s.v_peak, common) for s in st)
        else:
            v, cv_est, dt = _pick_cap(st, budget, statistics.median(s.v_target for s in st))
        report["groups"][f"{k}/T{t}"] = {"cap": v, "cv_before": round(_cv(s.v_peak for s in st), 1),
                                         "cv_estimate": round(cv_est, 1)}
        if v is None:
            continue
        budget -= dt
        report["groups"][f"{k}/T{t}"]["dt_estimate_s"] = round(dt, 1)
        for s in ss:
            if s.v_target > v:
                caps[s.line] = min(caps.get(s.line, 1e9), v * 60.0)

    nl = "\r\n" if "\r\n" in gcode[:4096] else "\n"
    lines = gcode.splitlines()
    orig_f = None
    emitted = None
    changed = 0
    for i, ln in enumerate(lines):
        if not ln.startswith(_MOTION):
            continue
        m = _F.search(ln.partition(";")[0])
        if m:
            orig_f = float(m.group(1))
        if orig_f is None:
            continue
        want = min(orig_f, caps[i]) if i in caps else orig_f
        current = emitted if emitted is not None else orig_f
        if (m and float(m.group(1)) != want) or (not m and want != current):
            lines[i] = _set_f(ln, want)
            changed += 1
        emitted = want
    out = nl.join(lines) + (nl if gcode.endswith(("\n", "\r")) else "")
    report["lines_changed"] = changed
    if changed and not verify:
        report["time_after_s"] = total + sum(g.get("dt_estimate_s", 0) for g in report["groups"].values())
        for g in report["groups"].values():
            if g.get("cap"):
                g["cv_after"] = g["cv_estimate"]
        out = _stamp(out, report, nl)
    elif changed:
        kin2 = gk.compute_kinematics(out, cfg)
        report["time_after_s"] = kin2["summary"]["total_time_s"]
        for (k, t), ss in _groups(kin2["segments"]).items():
            g = report["groups"].get(f"{k}/T{t}")
            if g is not None:
                g["cv_after"] = round(_cv(s.v_peak for s in _steady(ss)), 1)
        out = _stamp(out, report, nl)
    else:
        report["time_after_s"] = total
    return out, report


def _stamp(gcode: str, report: dict, nl: str) -> str:
    parts = [f"{k} cap {g['cap']:g} mm/s CV {g['cv_before']:g}->{g.get('cv_after', g['cv_before']):g}%"
             for k, g in report["groups"].items() if g.get("cap")]
    dt = report["time_after_s"] - report["time_before_s"]
    line = f"; even_speed: {'; '.join(parts)}; time +{dt / 60:.1f} min; lines {report['lines_changed']}"
    if gcode.startswith("; HEADER_BLOCK_START"):
        i = gcode.find(nl) + len(nl)
        return gcode[:i] + line + nl + gcode[i:]
    return line + nl + gcode


def summary(report: dict) -> str:
    parts = []
    for k, g in report["groups"].items():
        if g.get("cap"):
            parts.append(f"{k}: cap {g['cap']:g} mm/s, speed spread {g['cv_before']:g}% -> {g.get('cv_after', '?')}%")
        else:
            parts.append(f"{k}: unchanged (speed spread {g['cv_before']:g}%)")
    dt = (report["time_after_s"] - report["time_before_s"]) / 60
    return "; ".join(parts) + f"; time +{dt:.1f} min; {report['lines_changed']} lines changed"
