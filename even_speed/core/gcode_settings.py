#!/usr/bin/env python3
"""Re-apply speed, acceleration and cooling settings to G-code that OrcaSlicer already sliced,
as if it had been sliced with them.

What a slice with other settings would change, and this module redoes line by line:
  - the feedrate of each extrusion path (`G1 F..` before it): the feature speed, capped by the
    filament's max volumetric speed as the slicer caps it;
  - the acceleration before each path (`M204 S..`);
  - the cooling slowdown: undone with the old settings, redone with the new ones, the way Orca's
    CoolingBuffer does it (src/libslic3r/GCode/CoolingBuffer.cpp @v2.5.3): a layer shorter than
    slow_down_layer_time gets its adjustable paths capped at one feedrate, fastest first, down to
    slow_down_min_speed; the outer wall stays when dont_slow_down_outer_wall;
  - the part fan per layer: max below slow_down_layer_time, min above fan_cooling_layer_time,
    linear in between (CoolingBuffer.cpp:807-821).

Orca times a cooling layer as length / feedrate of each move after the layer's first extrusion,
no acceleration (CoolingBuffer.cpp parse_layer_gcode); so does this module, to decide like Orca.
Geometry, extrusion amounts, travels, wipes and retractions stay as they are.

Standard library only (goes into the Orca plugin wheel next to even_speed.py).
"""
from __future__ import annotations

import math
import re

_F = re.compile(r"\bF(-?\d*\.?\d+)")
_S = re.compile(r"\bS(-?\d*\.?\d+)")
_AX = {a: re.compile(rf"\b{a}(-?\d*\.?\d+)") for a in "XYZEIJ"}
_MOTION = ("G0 ", "G1 ", "G2 ", "G3 ")

# feature comment (lower case) -> speed key; walls first
SPEED_KEY = {"outer wall": "outer_wall_speed", "inner wall": "inner_wall_speed",
             "overhang wall": "overhang_4_4_speed",
             "sparse infill": "sparse_infill_speed", "internal solid infill": "internal_solid_infill_speed",
             "top surface": "top_surface_speed", "bottom surface": "internal_solid_infill_speed",
             "gap infill": "gap_infill_speed", "bridge": "bridge_speed",
             "internal bridge": "internal_bridge_speed",
             "floating vertical shell": "inner_wall_speed", "support": "support_speed",
             "support interface": "support_interface_speed", "ironing": "ironing_speed"}
ACCEL_KEY = {"outer wall": "outer_wall_acceleration", "inner wall": "inner_wall_acceleration",
             "sparse infill": "sparse_infill_acceleration",
             "internal solid infill": "internal_solid_infill_acceleration",
             "top surface": "top_surface_acceleration", "bridge": "bridge_acceleration",
             "internal bridge": "bridge_acceleration"}
PART_FAN = re.compile(r"^M106(?: P1)? S(\d+)")


def _num(cfg, key, idx=0, default=None):
    v = cfg.get(key)
    if isinstance(v, list):
        v = v[idx] if idx < len(v) else (v[0] if v else None)
    if isinstance(v, str) and "," in v and not v.endswith("%"):
        v = v.split(",")[0]
    try:
        return float(str(v).rstrip("%"))
    except (TypeError, ValueError):
        return default


def _pct(cfg, key):
    v = cfg.get(key)
    if isinstance(v, list):
        v = v[0] if v else None
    return isinstance(v, str) and v.strip().endswith("%")


def speed_of(cfg, feature, xs=None, tool=0):
    """mm/s the slicer sets for a path of `feature` (None: unknown feature): the feature speed,
    a percentage of the inner wall speed where it is one (internal bridge), capped by the
    filament's max volumetric speed for a line of xs mm3/mm."""
    key = SPEED_KEY.get(feature)
    if not key:
        return None
    v = _num(cfg, key)
    if v is None:
        return None
    if _pct(cfg, key):
        base = _num(cfg, "bridge_speed" if feature == "internal bridge" else "inner_wall_speed") or 0.0
        v = base * v / 100.0
    if feature == "overhang wall" and not v:
        v = _num(cfg, "outer_wall_speed")
    mv = _num(cfg, "filament_max_volumetric_speed", tool)
    if xs and mv:
        v = min(v, mv / xs)
    return v


def accel_of(cfg, feature, first_layer=False):
    """mm/s2 the slicer sets before a path of `feature` (None: travel)."""
    default = _num(cfg, "default_acceleration") or 0.0
    if first_layer:
        return _num(cfg, "initial_layer_acceleration") or default
    if feature is None:
        return _num(cfg, "travel_acceleration") or default
    key = ACCEL_KEY.get(feature)
    v = _num(cfg, key) if key else None
    if v is None or v == 0:
        return default
    if _pct(cfg, key):
        return default * v / 100.0
    return v


def fan_of(cfg, layer_time, tool=0):
    """Part fan % for a layer of this time (CoolingBuffer.cpp:807-821)."""
    lo, hi = _num(cfg, "fan_min_speed", tool) or 0.0, _num(cfg, "fan_max_speed", tool) or 0.0
    sdl = _num(cfg, "slow_down_layer_time", tool) or 0.0
    fct = _num(cfg, "fan_cooling_layer_time", tool) or 0.0
    fan = lo if _num(cfg, "reduce_fan_stop_start_freq", tool) else 0.0
    if layer_time < sdl:
        fan = hi
    elif layer_time < fct:
        t = (layer_time - sdl) / (fct - sdl)
        fan = int(math.floor(t * lo + (1.0 - t) * hi) + 0.5)
    return fan


def _pwm(pct):
    return int(255.5 * pct / 100.0)


class _Unit:
    """One feedrate: the line that sets it and the moves that run at it."""
    __slots__ = ("line", "f", "feature", "extrude", "wipe", "inline", "length", "e", "layer", "tool",
                 "f_new", "xs")

    def __init__(self, line, f, feature, wipe, inline, layer, tool):
        self.line, self.f, self.feature, self.wipe, self.inline = line, f, feature, wipe, inline
        self.layer, self.tool = layer, tool
        self.extrude, self.length, self.e, self.f_new, self.xs = False, 0.0, 0.0, f, None

    def time(self, f=None):
        f = f if f is not None else self.f_new
        return self.length / (f / 60.0) if f > 0 else 0.0


def _arc_len(x0, y0, x1, y1, i, j, cw):
    cx, cy = x0 + i, y0 + j
    r = math.hypot(i, j)
    a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
    d = a0 - a1 if cw else a1 - a0
    while d <= 0:
        d += 2 * math.pi
    return r * d


def parse(lines, area):
    """Feedrate units and the layer of each line. Layer n starts at its `; CHANGE_LAYER`
    (0 = before the first one). Returns units, {layer: index of its first extruding unit}."""
    units, cur = [], None
    feature, wipe, layer, tool = None, False, 0, 0
    x = y = z = 0.0
    first = {}
    for i, ln in enumerate(lines):
        if ln.startswith(";"):
            if ln.startswith("; CHANGE_LAYER"):
                layer += 1
            elif ln.startswith("; FEATURE:"):
                feature = ln.split(":", 1)[1].strip().lower()
            elif ln.startswith("; WIPE_START"):
                wipe = True
            elif ln.startswith("; WIPE_END"):
                wipe = False
            continue
        if ln.startswith("T") and ln[1:2].isdigit():
            try:
                tool = int(ln[1:].split()[0]) if int(ln[1:].split()[0]) < 100 else tool
            except ValueError:
                pass
            continue
        if not ln.startswith(_MOTION):
            continue
        code = ln.split(";", 1)[0]
        mf = _F.search(code)
        has_xyz = any(_AX[a].search(code) for a in "XYZ")
        has_e = _AX["E"].search(code)
        if mf:
            only_f = not has_xyz and not has_e
            cur = _Unit(i, float(mf.group(1)), feature, wipe, not only_f, layer, tool)
            units.append(cur)
            if only_f:
                continue
        if cur is None:
            continue
        nx = float(_AX["X"].search(code).group(1)) if _AX["X"].search(code) else x
        ny = float(_AX["Y"].search(code).group(1)) if _AX["Y"].search(code) else y
        nz = float(_AX["Z"].search(code).group(1)) if _AX["Z"].search(code) else z
        e = float(has_e.group(1)) if has_e else 0.0
        if ln.startswith(("G2 ", "G3 ")) and _AX["I"].search(code):
            ii = float(_AX["I"].search(code).group(1))
            jj = float(_AX["J"].search(code).group(1)) if _AX["J"].search(code) else 0.0
            d = _arc_len(x, y, nx, ny, ii, jj, ln.startswith("G2 "))
            d = math.hypot(d, nz - z)
        else:
            d = math.sqrt((nx - x) ** 2 + (ny - y) ** 2 + (nz - z) ** 2)
        if d == 0.0:
            d = abs(e)                    # retraction: Orca times it by the E distance
        cur.length += d
        if e > 0 and d > 0 and has_xyz and not cur.wipe and not cur.inline:
            cur.extrude = True
            cur.e += e
            if layer not in first:
                first[layer] = len(units) - 1
        x, y, z = nx, ny, nz
    for u in units:
        if u.extrude and u.length > 0:
            u.xs = u.e * area / u.length
    return units, first


def _layer_time(units, f=lambda u: u.f_new):
    return sum(u.length / (f(u) / 60.0) for u in units if f(u) > 0)


def _adjustable(u, cfg):
    return u.extrude and not (u.feature == "outer wall" and _num(cfg, "dont_slow_down_outer_wall", u.tool))


def slow_down(units, cfg, target):
    """Orca's non-proportional slowdown (CoolingBuffer.cpp extruder_range_slow_down_non_proportional):
    cap the adjustable units at one feedrate so the layer takes `target` s, never below
    slow_down_min_speed; units already slower keep theirs. Sets f_new."""
    adj = [u for u in units if _adjustable(u, cfg)]
    if not adj:
        return
    vmin = 60.0 * (_num(cfg, "slow_down_min_speed", adj[0].tool) or 0.0)
    fixed = _layer_time([u for u in units if u not in adj])

    def total(cap):
        return fixed + sum(u.time(min(u.f_new, max(cap, vmin)) if u.f_new > vmin else u.f_new) for u in adj)

    if total(vmin) <= target:             # even all at the minimum is not enough
        cap = vmin
    else:
        lo, hi = vmin, max(u.f_new for u in adj)
        for _ in range(60):
            mid = (lo + hi) / 2
            if total(mid) > target:
                lo = mid
            else:
                hi = mid
        cap = lo
    for u in adj:
        if u.f_new > vmin and u.f_new > cap:
            u.f_new = math.floor(max(cap, vmin) + 0.5)


def _cooling_on(cfg, tool):
    return bool(_num(cfg, "slow_down_for_layer_cooling", tool, 1)) and (_num(cfg, "slow_down_layer_time", tool) or 0) > 0


def apply(gcode: str, old: dict, new: dict) -> tuple[str, dict]:
    """G-code sliced with config `old` (parse_config of its own config block), redone with the
    values of `new` (same keys, only the changed ones needed: old merged with them). Returns
    (gcode, report)."""
    new = {**old, **new}
    nl = "\r\n" if "\r\n" in gcode[:4096] else "\n"
    lines = gcode.splitlines()
    d = _num(old, "filament_diameter") or 1.75
    units, first = parse(lines, math.pi * d * d / 4.0)
    by_layer: dict[int, list] = {}
    for u in units:
        by_layer.setdefault(u.layer, []).append(u)
    rep = {"layers": {}, "restored": 0, "slowed_before": 0, "slowed_after": 0}
    lives, stretched = {}, []

    # 1. undo the old slowdown: the slowed units share the layer's highest adjustable feedrate
    for la, us in sorted(by_layer.items()):
        if la < 2 or la not in first:     # start G-code and the first layer: own speeds, never slowed here
            continue
        live = us[us.index(units[first[la]]):]  # Orca times the layer from its first extrusion
        lives[la] = live
        tool = units[first[la]].tool
        t_old = _layer_time(live, lambda u: u.f)
        adj = [u for u in live if _adjustable(u, old)]
        slowed = False
        if adj and _cooling_on(old, tool):
            sdl = _num(old, "slow_down_layer_time", tool)
            vmin = 60.0 * (_num(old, "slow_down_min_speed", tool) or 0.0)
            cap = max(u.f for u in adj)
            capped = [u for u in adj if abs(u.f - cap) <= 1.0]
            wants = [(u, speed_of(old, u.feature, u.xs, u.tool)) for u in capped]
            at_min = abs(cap - vmin) <= 1.0
            if (t_old <= sdl * 1.03 and any(w and 60.0 * w > cap * 1.02 for _, w in wants)) or \
               (at_min and t_old < sdl * 1.03):
                slowed = True
                if not at_min:
                    stretched.append(sdl * 1.001 / t_old)
                for u, w in wants:
                    if w and 60.0 * w > u.f:
                        u.f_new = 60.0 * w
                        rep["restored"] += 1
        rep["slowed_before"] += slowed
        rep["layers"][la] = {"t_old": t_old, "slowed_before": slowed, "tool": tool}
    # Orca's layer time against ours: the layers it stretched end at slow_down_layer_time x 1.001
    stretched.sort()
    k = min(1.1, max(0.9, stretched[len(stretched) // 2])) if stretched else 1.0
    rep["time_scale"] = round(k, 4)

    for la, live in lives.items():
        tool = rep["layers"][la]["tool"]
        # 2. the new speeds: a path at its feature's old speed goes to the new one; a slower
        # piece (overhang, small perimeter) keeps its own, no faster than the new feature speed
        prev = None
        for u in live:
            if u.wipe and prev is not None and abs(u.f - prev.f) <= 1.0:
                u.f_new = prev.f_new      # role_based_wipe_speed: the wipe runs at the path's speed
                continue
            if not u.extrude:
                continue
            prev = u
            so, sn = speed_of(old, u.feature, u.xs, u.tool), speed_of(new, u.feature, u.xs, u.tool)
            if not so or not sn or abs(so - sn) < 1e-6:
                continue
            if abs(u.f_new - 60.0 * so) <= max(1.0, 0.01 * u.f_new):
                u.f_new = 60.0 * sn
            else:
                u.f_new = min(u.f_new, 60.0 * sn)
        # 3. the new slowdown, at Orca's measure of the layer time
        if _cooling_on(new, tool):
            sdl_n = _num(new, "slow_down_layer_time", tool)
            if _layer_time(live) * k < sdl_n * 1.001:
                slow_down(live, new, sdl_n * 1.001 / k)
                rep["slowed_after"] += 1
                prev = None
                for u in live:            # wipes follow their path again
                    if u.extrude:
                        prev = u
                    elif u.wipe and prev is not None and abs(u.f - prev.f) <= 1.0:
                        u.f_new = prev.f_new
        r = rep["layers"][la]
        r["t_old"], r["t_new"] = round(r["t_old"] * k, 2), round(_layer_time(live) * k, 2)

    # write feedrates
    changed = 0
    for u in units:
        if abs(u.f_new - u.f) > 0.5:
            ln = lines[u.line]
            code, sep, comment = ln.partition(";")
            fv = f"{u.f_new:.0f}" if abs(u.f_new - round(u.f_new)) < 1e-6 else f"{u.f_new:.3f}".rstrip("0").rstrip(".")
            lines[u.line] = _F.sub("F" + fv, code, count=1) + sep + comment
            changed += 1

    # accelerations and fan, walking the file once
    ext_at = {u.line: (u.feature, u.layer) for u in units if u.extrude}
    nxt_ext, nxt = [None] * len(lines), None
    m204_first = [False] * len(lines)     # an M204 followed by another before any extrusion: travel
    seen_m204 = False
    for i in range(len(lines) - 1, -1, -1):
        if i in ext_at:
            nxt, seen_m204 = ext_at[i], False
        nxt_ext[i] = nxt
        if lines[i].startswith("M204 S"):
            m204_first[i] = seen_m204
            seen_m204 = True
    accel_changed = fan_changed = 0
    fan_old, st, la_seen = {}, None, set()  # the layer's fan as sliced: in effect at its first path
    for i, ln in enumerate(lines):
        m = PART_FAN.match(ln)
        if m:
            st = int(m.group(1))
        elif ln.startswith("; FEATURE:") and nxt_ext[i] and nxt_ext[i][1] not in la_seen:
            la_seen.add(nxt_ext[i][1])
            if nxt_ext[i][1] in rep["layers"] and st is not None:
                fan_old[nxt_ext[i][1]] = st
    # a layer whose time and fan settings stay keeps the slicer's own value; Orca times a layer a
    # little differently from here (up to ~0.4 s), so a recomputed value only where something changed
    fan_new = {la: _pwm(fan_of(new, r["t_new"], r["tool"])) for la, r in rep["layers"].items()
               if abs(r["t_new"] - r["t_old"]) > 0.01 * r["t_old"]
               or _pwm(fan_of(new, r["t_new"], r["tool"])) != _pwm(fan_of(old, r["t_old"], r["tool"]))}
    fan_from = max(int(_num(old, "close_fan_the_first_x_layers") or 0) + 1, int(_num(old, "full_fan_speed_layer") or 0))
    out, st_old, st_new, started = [], None, None, set()
    for i, ln in enumerate(lines):
        if ln.startswith("M204 S") and nxt_ext[i]:
            feat, la = nxt_ext[i]
            v = float(_S.search(ln).group(1))
            pairs = [((_num(old, "travel_acceleration") or 0.0), (_num(new, "travel_acceleration") or 0.0))] \
                if m204_first[i] else \
                [(accel_of(old, feat, la == 1), accel_of(new, feat, la == 1)),
                 (_num(old, "default_acceleration") or 0.0, _num(new, "default_acceleration") or 0.0)]
            for o, n_ in pairs:
                if o and abs(v - o) < 0.5:
                    if abs(n_ - o) >= 0.5:
                        ln = _S.sub(f"S{n_:g}", ln, count=1)
                        accel_changed += 1
                    break
        m = PART_FAN.match(ln)
        if m:
            v = int(m.group(1))
            st_old = v
            la = nxt_ext[i][1] if nxt_ext[i] else None
            if la in fan_old and la in fan_new and la >= fan_from and v == fan_old[la] and fan_new[la] != v:
                ln = ln.replace(f"S{v}", f"S{fan_new[la]}", 1)
                v = fan_new[la]
                fan_changed += 1
            st_new = v
        if ln.startswith("; FEATURE:") and nxt_ext[i]:
            la = nxt_ext[i][1]
            if la in fan_new and la in fan_old and la >= fan_from and la not in started:
                started.add(la)
                if st_old == fan_old[la] and st_new != fan_new[la]:
                    out.append(f"M106 S{fan_new[la]}")
                    st_new = fan_new[la]
                    fan_changed += 1
        out.append(ln)
    rep.update(lines_changed=changed, accel_changed=accel_changed, fan_changed=fan_changed)
    return nl.join(out) + (nl if gcode.endswith(("\n", "\r")) else ""), rep
