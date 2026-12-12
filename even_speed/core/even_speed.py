#!/usr/bin/env python3
"""Even Speed: analysis and equalization of the wall speed in sliced G-code.

Walls band for two reasons (docs/rules.md): the motion planner cannot reach the set feedrate
on short segments (a saw in Actual Speed), and the cooling slowdown changes the speed with
height. What fixes it is bringing the set speed down to the reachable one, not accelerations
or switches.

  analyze(gcode)      - Actual Speed of the walls per type, nozzle and height band: spread,
                        layers slowed by cooling, fan.
  recommend(a, cfg)   - preset changes by the rules of docs/rules.md (ABS/ASA only).
  equalize(gcode)     - one feedrate per wall type and nozzle, the reachable one; only ever
                        lowered, the original feedrate is restored after the wall.

Standard library only (goes into the Orca plugin wheel next to gcode_kinematics.py).
"""
from __future__ import annotations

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
_NUM = re.compile(r"^-?\d*\.?\d+(?:e-?\d+)?%?$", re.I)
_F = re.compile(r"\bF(-?\d*\.?\d+)")
_CFG_LINE = re.compile(r"^; (\w+) = (.*)$")
_MOTION = ("G0 ", "G1 ", "G2 ", "G3 ")
SRC_WALLS = "docs/rules.md#one-wall-speed: only bringing the set speed down to the reachable one evens the walls"
SRC_COOL = "docs/rules.md#cooling: slow_down_layer_time 5 s (slows tiny layers only), fan_max = fan_min for ABS"
SRC_ACCEL = "docs/rules.md#abs-accelerations: default 3000-4000, outer wall 2000-2500, inner wall not 0"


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
    g: dict = {}
    for s in segs:
        if s.e > 0:
            k = _klass(s.feature)
            if k:
                g.setdefault((k, s.tool), []).append(s)
    return g


def _group_stats(segs, cfg_speed):
    vp = [s.v_peak for s in segs]
    by_layer: dict = {}
    for s in segs:
        by_layer.setdefault(s.layer, []).append(s.v_target)
    # a slowed layer: its median feedrate is well below the usual one of this wall (90th
    # percentile over layers; not the config: after our own edit F is below it everywhere)
    meds = sorted(statistics.median(v) for v in by_layer.values())
    ref = meds[min(len(meds) - 1, int(0.9 * len(meds)))]
    slowed = sum(1 for m in meds if m < SLOWED * ref)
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
        "layers": len(by_layer),
        "layers_slowed": slowed,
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
            max_time_increase: float = 0.10) -> dict:
    cfg = cfg if cfg is not None else parse_config(gcode)
    kin = kin if kin is not None else gk.compute_kinematics(gcode, cfg)
    segs = kin["segments"]
    groups = _groups(segs)
    slots = filament_slots(gcode) or [t + 1 for t in sorted({t for _, t in groups})]
    out = {"total_time_s": kin["summary"]["total_time_s"], "groups": {}, "bands": {},
           "filaments": {sl: _str(cfg, "filament_type", sl - 1).strip('"').upper() for sl in slots}}
    for (k, t), ss in sorted(groups.items()):
        key = f"{k}/T{t}"
        out["groups"][key] = _group_stats(ss, _num(cfg, f"{k}_wall_speed", t))
        if k == "outer":
            out["bands"][key] = _bands(ss)
            cap, cv, dt = _pick_cap(ss, out["total_time_s"] * max_time_increase)
            out["groups"][key].update(cap=cap, cap_cv=round(cv, 1), cap_dt_s=round(dt, 1))
    # cost of "one wall speed": both walls at the outer cap, estimated with the planner
    caps = [g["cap"] for k, g in out["groups"].items() if k.startswith("outer/") and g.get("cap")]
    if caps:
        v = max(20.0, math.floor(min(caps) / 10.0) * 10.0)
        out["walls_speed"] = {"speed": v, "dt_s": round(sum(
            _capped_time(s, v) - s.seg_time for ss in groups.values() for s in ss
            if s.v_peak > v or s.v_enter > v or s.v_exit > v), 1)}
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


def recommend(a: dict, cfg: dict) -> list[dict]:
    """Preset changes. process keys: speeds and accelerations; filament keys: cooling."""
    types = set(a["filaments"].values())
    if not types or not types <= {"ABS", "ASA"}:
        return []
    recs: list[dict] = []

    def add(key, scope, old, new, why, src):
        if old is None or abs(float(old) - float(new)) < 1e-6:
            return
        recs.append({"key": key, "scope": scope, "old": f"{old:g}", "new": f"{new:g}",
                     "value": _fmt_list(cfg, key, new), "why": why, "source": src})

    outer = [g for k, g in a["groups"].items() if k.startswith("outer/")]
    if outer:
        ws = a.get("walls_speed")
        if ws:
            v = ws["speed"]
            g = max(outer, key=lambda g: g["cv"])
            set_v = g["config_speed"]
            why = (f"outer wall: set {set_v:g} mm/s, speed spread {g['cv']:g}%; at {v:g} mm/s "
                   f"~{g['cap_cv']:g}%, one speed for both walls; time +{ws['dt_s'] / 60:.0f} min")
            add("outer_wall_speed", "process", _num(cfg, "outer_wall_speed"), v, why, SRC_WALLS)
            add("inner_wall_speed", "process", _num(cfg, "inner_wall_speed"), v, why, SRC_WALLS)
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
    return recs


# ---------------------------------------------------------------- equalize
def _capped_time(s, v):
    vi, vo, vp = min(s.v_enter, v), min(s.v_exit, v), min(s.v_peak, v)
    return gk._seg_time(vi, vp, vo, s.accel, s.length)


def _pick_cap(segs, budget_s):
    """The highest V at which the spread of min(v_peak, V) <= CV_GOAL within the time budget;
    if unreachable, the lowest V within the budget. None: no edit needed or none affordable."""
    base_cv = _cv(s.v_peak for s in segs)
    if base_cv <= CV_GOAL:
        return None, base_cv, 0.0
    top = max(s.v_peak for s in segs)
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
    for (k, t), ss in sorted(_groups(kin["segments"]).items(), key=lambda kv: kv[0][0] != "outer"):
        if k not in walls:
            continue
        v, cv_est, dt = _pick_cap(ss, budget)
        report["groups"][f"{k}/T{t}"] = {"cap": v, "cv_before": round(_cv(s.v_peak for s in ss), 1),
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
                g["cv_after"] = round(_cv(s.v_peak for s in ss), 1)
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
