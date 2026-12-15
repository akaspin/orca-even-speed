# /// script
# requires-python = ">=3.12"
#
# [tool.orcaslicer.plugin]
# name = "Even Speed"
# description = "Even wall speed: finds where the wall speed changes along the part (cooling slowdown, unreachable speed, banding), applies the fitting wall speed, accelerations and cooling to the G-code as a slice with them would come out."
# author = "akaspin"
# version = "0.1.0"
# type = "slicing-pipeline"
# ///
"""Even Speed (slicing pipeline, psGCodePostProcess).

Rebuilds the actual speed (Actual Speed) with a motion-planner model, measures the spread of the
wall speed and, when enabled, applies the fitting settings to the G-code itself: wall speeds,
accelerations, the cooling slowdown and the fan redone as Orca would slice them, the pick repeated
on the result until it holds - the same G-code as slicing with those settings, without the second
slice. The settings page picks what may change, the time limit (checked on the result), the
evenness goal, the wall speed range, the minimum layer time and how short layers are slowed. On
Bambu printers Orca re-reads the edited file, so the Actual Speed / Actual Flow views show the
result; the print time in the G-code is updated. The presets are never changed.

The core (core/even_speed.py, core/gcode_settings.py, core/gcode_kinematics.py) is standard
library only.
"""
import contextlib
import importlib.util
import json
import os
import sys
import time
import traceback

_CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "core")
if os.path.isdir(_CORE) and _CORE not in sys.path:
    sys.path.insert(0, _CORE)

import orca


@contextlib.contextmanager
def _no_bytecode():
    """No .pyc writes: Orca sees one as opening a file with no path and asks for a permission
    mid-slice (Orca 2.5.3 on macOS crashed on that dialog)."""
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        yield
    finally:
        sys.dont_write_bytecode = old


def _core():
    """core/even_speed.py under its own name: the plugin package has the same one."""
    mod = sys.modules.get("even_speed_core")
    if mod is None:
        spec = importlib.util.spec_from_file_location("even_speed_core", os.path.join(_CORE, "even_speed.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["even_speed_core"] = mod
        spec.loader.exec_module(mod)
    return mod


_DEFAULTS = {"equalize": True,            # change the G-code (off: analysis only)
             "apply_speed": True,         # what may change: wall speed ...
             "apply_accel": True,         # ... accelerations ...
             "apply_cooling": True,       # ... layer time and fan
             "max_time_increase": 10.0,   # %, of the print time
             "cv_goal": 12.0,             # %, outer wall speed spread counted as even
             "speed_min": 20.0,           # mm/s, wall speed range
             "speed_max": 300.0,
             "min_layer_time": 0.0,       # s, 0 = auto: 5 for ABS/ASA, the preset's for others
             "max_flow_change": 300.0,    # mm3/s2, ABS/ASA: outer wall acceleration x line section
             "cooling": "orca"}           # "orca" or "hidden_first"


def _cfg(self):
    try:
        c = json.loads(self.get_config() or "{}")
    except (TypeError, ValueError):
        c = {}
    return {**_DEFAULTS, **(c if isinstance(c, dict) else {})}


_CONFIG_UI = """
<style>
  body { font: 13px var(--orca-font, -apple-system, sans-serif); color: var(--orca-fg, #222);
         background: var(--orca-bg, #fff); margin: 0; padding: 4px 8px; }
  .row { display: grid; grid-template-columns: 190px 210px 1fr; align-items: center; gap: 10px;
         padding: 7px 0; border-bottom: 1px solid var(--orca-border, #ddd); }
  .row:last-of-type { border-bottom: 0; }
  label { font-weight: 600; }
  .hint { color: var(--orca-muted, #888); font-size: 12px; }
  input[type=number], select { padding: 3px 6px; font: inherit; color: inherit;
         background: var(--orca-bg, #fff); border: 1px solid var(--orca-border, #ccc); border-radius: 4px; }
  input[type=number] { width: 64px; }
  input:disabled, select:disabled { opacity: .5; }
  .row > span:nth-child(2) { white-space: nowrap; }
  .row > span.checks { white-space: normal; display: flex; flex-direction: column; gap: 3px; }
  .checks label { font-weight: 400; }
  .unit { margin-left: 4px; color: var(--orca-muted, #888); }
  .bar { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }
  button { font: inherit; padding: 6px 18px; border-radius: 4px; border: 1px solid var(--orca-border, #ccc);
           background: var(--orca-bg, #eee); color: inherit; cursor: pointer; }
  button.main { background: var(--orca-accent, #009688); color: var(--orca-accent-fg, #fff); border-color: transparent; }
  button:disabled { opacity: .45; cursor: default; }
</style>
<div class="row"><label for="equalize">Change the G-code</label>
  <span><input type="checkbox" id="equalize"></span>
  <span class="hint">apply the settings below to the G-code right after slicing, as if sliced with them; off = only the analysis, in the slicing log</span></div>
<div class="row"><label>What to change</label>
  <span class="checks"><label><input type="checkbox" id="apply_speed"> wall speed</label><label><input type="checkbox" id="apply_accel"> accelerations</label><label><input type="checkbox" id="apply_cooling"> cooling</label></span>
  <span class="hint">cooling: the layer time for the slowdown and the fan; an unticked part stays as sliced</span></div>
<div class="row"><label for="max_time_increase">Max extra print time</label>
  <span><input type="number" id="max_time_increase" min="0" max="100" step="1"><span class="unit">%</span></span>
  <span class="hint">checked on the result; over it: faster walls, then accelerations as sliced, otherwise nothing is applied</span></div>
<div class="row"><label for="cv_goal">Speed spread goal</label>
  <span><input type="number" id="cv_goal" min="1" max="50" step="1"><span class="unit">%</span></span>
  <span class="hint">how even the outer wall speed must be; lower = more even and slower</span></div>
<div class="row"><label for="speed_min">Wall speed range</label>
  <span><input type="number" id="speed_min" min="5" max="500" step="5"> – <input type="number" id="speed_max" min="5" max="1000" step="5"><span class="unit">mm/s</span></span>
  <span class="hint">the walls never go slower or faster than this</span></div>
<div class="row"><label for="min_layer_time">Min layer time</label>
  <span><input type="number" id="min_layer_time" min="0" max="120" step="1"><span class="unit">s</span></span>
  <span class="hint">slow_down_layer_time; 0 = auto: 5 s for ABS/ASA, the preset's for other filaments</span></div>
<div class="row"><label for="max_flow_change">Max flow change (ABS/ASA)</label>
  <span><input type="number" id="max_flow_change" min="50" max="2000" step="10"><span class="unit">mm³/s²</span></span>
  <span class="hint">how fast the outer wall flow may change; sets the outer wall acceleration</span></div>
<div class="row"><label for="cooling">Cooling slowdown</label>
  <span><select id="cooling"><option value="orca">as OrcaSlicer</option><option value="hidden_first">hidden lines first</option></select></span>
  <span class="hint">hidden lines first: a short layer slows the infill and surfaces first, the walls only when that is not enough</span></div>
<div class="bar">
  <button id="restore">Restore defaults</button>
  <button id="save" class="main" disabled>Save</button>
</div>
<script>
  var DEF = __DEFAULTS__;
  var $ = function (id) { return document.getElementById(id); };
  var NUM = ["max_time_increase", "cv_goal", "speed_min", "speed_max", "min_layer_time", "max_flow_change"];
  var CHK = ["equalize", "apply_speed", "apply_accel", "apply_cooling"];
  var saved = {};
  function read() {
    var c = {};
    CHK.forEach(function (k) { c[k] = $(k).checked; });
    NUM.forEach(function (k) {
      var v = parseFloat($(k).value);
      c[k] = isFinite(v) && v >= 0 ? v : DEF[k];
    });
    if (c.speed_max < c.speed_min) c.speed_max = c.speed_min;
    c.cooling = $("cooling").value;
    return c;
  }
  function dirty() { return JSON.stringify(read()) !== JSON.stringify(saved); }
  function refresh() {
    var ctx = window.orca.getContext() || {};
    var ro = ctx.readOnly === true;
    CHK.concat(NUM, ["cooling"]).forEach(function (k) { $(k).disabled = ro; });
    $("cooling").disabled = ro || !$("apply_cooling").checked;
    $("min_layer_time").disabled = ro || !$("apply_cooling").checked;
    $("save").disabled = ro || !dirty();
    $("restore").disabled = ro || (ctx.scope === "preset" && !ctx.hasPresetOverride);
  }
  function show(cfg) {
    var c = Object.assign({}, DEF, cfg || {});
    CHK.forEach(function (k) { $(k).checked = c[k] !== false; });
    NUM.forEach(function (k) { $(k).value = c[k]; });
    $("cooling").value = c.cooling === "hidden_first" ? "hidden_first" : "orca";
    saved = read();
    refresh();
  }
  CHK.concat(NUM, ["cooling"]).forEach(function (k) {
    $(k).addEventListener("input", refresh);
    $(k).addEventListener("change", refresh);
  });
  $("save").addEventListener("click", function () { window.orca.saveConfig(read()); });
  $("restore").addEventListener("click", function () { window.orca.restoreDefaults(); });
  window.orca.onConfig(show);
</script>
"""


class EvenSpeed(orca.slicing.SlicingPipelineCapabilityBase):
    def get_name(self):
        return "Even Speed"

    def get_default_config(self):
        return _DEFAULTS

    def has_config_ui(self):
        return True

    def get_config_ui(self):
        return _CONFIG_UI.replace("__DEFAULTS__", json.dumps(_DEFAULTS))

    def execute(self, ctx):
        if ctx.step != orca.slicing.Step.psGCodePostProcess or not ctx.gcode_path:
            return orca.ExecutionResult.success()
        try:
            with _no_bytecode():
                return self._on_gcode(ctx, _cfg(self))
        except Exception:
            # recoverable: without the plugin the G-code is the slicer's own, nothing half-written
            return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,
                                                "Even Speed failed:\n" + traceback.format_exc())

    def _on_gcode(self, ctx, cfg):
        es = _core()
        t0 = time.time()
        with open(ctx.gcode_path, "r", encoding="utf-8", errors="surrogateescape", newline="") as f:
            gcode = f.read()
        if "; even_speed" in gcode[:4000]:         # the hook may fire again on export
            return orca.ExecutionResult.skipped("Even Speed: already applied")
        gc = es.parse_config(gcode)
        kin = es.gk.compute_kinematics(gcode, gc)
        tune = es.Tune.from_config(cfg)
        an = es.analyze(gcode, gc, kin, tune=tune)
        msg = "Even Speed: " + "; ".join(f"{k} speed spread {g['cv']:g}%" for k, g in an["groups"].items())
        if cfg.get("equalize", True) and tune.apply:
            out, rep = es.settle(gcode, gc, kin, tune=tune)
            if rep.get("values"):
                with open(ctx.gcode_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
                    f.write(out)
            msg = "Even Speed: " + es.settle_summary(rep)
        return orca.ExecutionResult.success(f"{msg}; {time.time() - t0:.1f} s")


@orca.plugin
class EvenSpeedPackage(orca.base):
    def register_capabilities(self):
        orca.register_capability(EvenSpeed)
