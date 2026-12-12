# /// script
# requires-python = ">=3.12"
#
# [tool.orcaslicer.plugin]
# name = "Even Speed"
# description = "Even wall speed: finds where the wall speed changes along the part (cooling slowdown, unreachable speed, banding), applies the fitting wall speed, accelerations and cooling to the G-code as a slice with them would come out, and offers the same preset changes."
# author = "akaspin"
# version = "0.1.0"
# type = "slicing-pipeline"
# ///
"""Even Speed: two capabilities in one package.

  Even Speed (slicing pipeline, psGCodePostProcess)
      Rebuilds the actual speed (Actual Speed) with a motion-planner model, measures the spread
      of the wall speed and keeps the analysis with recommendations for the button. When
      enabled, applies the recommendations to the G-code itself (mode "settings"): wall speeds,
      accelerations, the cooling slowdown and the fan redone as Orca would slice them, the pick
      repeated on the result until it holds - the same G-code as slicing with the recommended
      preset, without the second slice. Mode "cap" only lowers the wall feedrate to the
      reachable one. On Bambu printers Orca re-reads the edited file, so the Actual Speed /
      Actual Flow views show the result; the print time in the file is updated.
  Optimize settings (script)
      Shows the recommendations from the last slice: key, old -> new, why; writes the picked
      ones into the process and filament presets. The presets are left unsaved.

The core (core/even_speed.py, core/gcode_settings.py, core/gcode_kinematics.py) is standard
library only.
"""
import contextlib
import importlib.util
import json
import os
import queue
import re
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


_DEFAULTS = {"equalize": True,            # change the G-code
             "mode": "settings",          # "settings": recommendations applied; "cap": wall feedrate capped
             "walls": "outer,inner",      # cap mode: "outer" or "outer,inner"
             "max_time_increase": 10.0,   # %, budget for the slowdown
             "max_flow_change": 300.0}    # mm3/s2, ABS/ASA: outer wall acceleration x line section
_LAST = {}                                # last analysis in this session (also on disk)


def _cfg(self):
    try:
        c = json.loads(self.get_config() or "{}")
    except (TypeError, ValueError):
        c = {}
    return {**_DEFAULTS, **(c if isinstance(c, dict) else {})}


def _store():
    try:
        return os.path.join(orca.host.plugin.storage(), "last_analysis.json")
    except Exception:
        return None


_CONFIG_UI = """
<style>
  body { font: 13px var(--orca-font, -apple-system, sans-serif); color: var(--orca-fg, #222);
         background: var(--orca-bg, #fff); margin: 0; padding: 4px 8px; }
  .row { display: grid; grid-template-columns: 170px 150px 1fr; align-items: center; gap: 10px;
         padding: 8px 0; border-bottom: 1px solid var(--orca-border, #ddd); }
  .row:last-of-type { border-bottom: 0; }
  label { font-weight: 600; }
  .hint { color: var(--orca-muted, #888); font-size: 12px; }
  input[type=number], select { padding: 3px 6px; font: inherit; color: inherit;
         background: var(--orca-bg, #fff); border: 1px solid var(--orca-border, #ccc); border-radius: 4px; }
  input[type=number] { width: 70px; }
  input:disabled, select:disabled { opacity: .5; }
  .row > span:nth-child(2) { white-space: nowrap; }
  .unit { margin-left: 4px; color: var(--orca-muted, #888); }
  .bar { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }
  button { font: inherit; padding: 6px 18px; border-radius: 4px; border: 1px solid var(--orca-border, #ccc);
           background: var(--orca-bg, #eee); color: inherit; cursor: pointer; }
  button.main { background: var(--orca-accent, #009688); color: var(--orca-accent-fg, #fff); border-color: transparent; }
  button:disabled { opacity: .45; cursor: default; }
</style>
<div class="row"><label for="equalize">Even out the speed</label>
  <span><input type="checkbox" id="equalize"></span>
  <span class="hint">change the G-code right after slicing</span></div>
<div class="row"><label for="mode">How</label>
  <span><select id="mode"><option value="settings">apply the settings</option><option value="cap">cap the walls</option></select></span>
  <span class="hint">settings: wall speed, accelerations and cooling as the button suggests, as if sliced with them; cap: only lower the wall feedrate</span></div>
<div class="row"><label for="walls">Walls (cap)</label>
  <span><select id="walls"><option value="outer">outer</option><option value="outer,inner">outer and inner</option></select></span>
  <span class="hint">banding shows on the outer wall</span></div>
<div class="row"><label for="max_time_increase">Max extra print time</label>
  <span><input type="number" id="max_time_increase" min="0" max="100" step="1"><span class="unit">%</span></span>
  <span class="hint">how much print time the slowdown may cost</span></div>
<div class="row"><label for="max_flow_change">Max flow change (ABS/ASA)</label>
  <span><input type="number" id="max_flow_change" min="50" max="2000" step="10"><span class="unit">mm³/s²</span></span>
  <span class="hint">how fast the outer wall flow may change; sets the outer wall acceleration the settings suggest</span></div>
<div class="bar">
  <button id="restore">Restore defaults</button>
  <button id="save" class="main" disabled>Save</button>
</div>
<script>
  var DEF = __DEFAULTS__;
  var $ = function (id) { return document.getElementById(id); };
  var saved = {};
  function read() {
    var t = parseFloat($("max_time_increase").value);
    var q = parseFloat($("max_flow_change").value);
    return { equalize: $("equalize").checked, mode: $("mode").value, walls: $("walls").value,
             max_time_increase: isFinite(t) && t >= 0 ? t : DEF.max_time_increase,
             max_flow_change: isFinite(q) && q > 0 ? q : DEF.max_flow_change };
  }
  function dirty() { return JSON.stringify(read()) !== JSON.stringify(saved); }
  function refresh() {
    var ctx = window.orca.getContext() || {};
    var ro = ctx.readOnly === true;
    $("equalize").disabled = ro;
    $("mode").disabled = ro || !$("equalize").checked;
    $("walls").disabled = ro || !$("equalize").checked || $("mode").value !== "cap";
    $("max_time_increase").disabled = ro || !$("equalize").checked;
    $("max_flow_change").disabled = ro;
    $("save").disabled = ro || !dirty();
    $("restore").disabled = ro || (ctx.scope === "preset" && !ctx.hasPresetOverride);
  }
  function show(cfg) {
    var c = Object.assign({}, DEF, cfg || {});
    $("equalize").checked = c.equalize !== false;
    $("mode").value = c.mode === "cap" ? "cap" : "settings";
    $("walls").value = c.walls === "outer,inner" ? "outer,inner" : "outer";
    $("max_time_increase").value = c.max_time_increase;
    $("max_flow_change").value = c.max_flow_change;
    saved = read();
    refresh();
  }
  ["equalize", "mode", "walls", "max_time_increase", "max_flow_change"].forEach(function (k) {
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
        budget = max(0.0, float(cfg["max_time_increase"])) / 100.0
        dq = float(cfg.get("max_flow_change") or _DEFAULTS["max_flow_change"])
        an = es.analyze(gcode, gc, kin, max_time_increase=budget, dq_max=dq)
        recs = es.recommend(an, gc)
        last = {"time": time.strftime("%H:%M"), "output": ctx.output_name or "",
                "analysis": an, "recommendations": recs, "applied": None}
        msg = "Even Speed: " + "; ".join(f"{k} speed spread {g['cv']:g}%" for k, g in an["groups"].items())
        if cfg["equalize"] and cfg.get("mode") != "cap":
            out, rep = es.settle(gcode, gc, kin, max_time_increase=budget, dq_max=dq)
            if rep.get("values"):
                with open(ctx.gcode_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
                    f.write(out)
            last["applied"] = {k: v for k, v in rep.items() if k != "apply"}
            msg = "Even Speed: " + es.settle_summary(rep)
        elif cfg["equalize"]:
            walls = tuple(w for w in str(cfg["walls"]).split(",") if w in ("outer", "inner")) or ("outer",)
            out, rep = es.equalize(gcode, gc, kin, walls=walls, max_time_increase=budget, verify=False)
            if rep["lines_changed"]:
                with open(ctx.gcode_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
                    f.write(out)
            last["applied"] = rep
            msg = "Even Speed: " + es.summary(rep)
        _LAST.clear()
        _LAST.update(last)
        path = _store()
        if path:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(last, f, ensure_ascii=False)
        return orca.ExecutionResult.success(f"{msg}; {time.time() - t0:.1f} s")


_WINDOW = """<!doctype html><html><head><meta charset="utf-8"><style>
 body { font: 13px var(--orca-font, -apple-system, sans-serif); color: var(--orca-fg, #222);
        background: var(--orca-bg, #fff); margin: 0; padding: 12px 16px; }
 h1 { font-size: 15px; margin: 0 0 4px; } .muted { color: var(--orca-muted, #888); }
 table { border-collapse: collapse; width: 100%; margin-top: 10px; }
 td, th { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--orca-border, #ddd); vertical-align: top; }
 th { font-weight: 600; } td.v { white-space: nowrap; font-variant-numeric: tabular-nums; }
 .why { color: var(--orca-muted, #888); font-size: 12px; }
 .bar { display: flex; justify-content: flex-end; gap: 10px; margin-top: 16px; }
 button { font: inherit; padding: 6px 18px; border-radius: 4px; border: 1px solid var(--orca-border, #ccc);
          background: var(--orca-bg, #eee); color: inherit; cursor: pointer; }
 button.main { background: var(--orca-accent, #009688); color: var(--orca-accent-fg, #fff); border-color: transparent; }
 button:disabled { opacity: .45; cursor: default; } #status { margin-top: 10px; }
</style></head><body>
<h1>Optimize settings</h1><div class="muted" id="head"></div><div id="groups" class="muted"></div>
<table><thead><tr><th></th><th>Setting</th><th>Old → new</th><th>Why</th></tr></thead><tbody id="rows"></tbody></table>
<div id="status" class="muted"></div>
<div class="bar"><button id="close">Close</button><button id="apply" class="main">Apply</button></div>
<script>
 var D = __DATA__;
 var $ = function (id) { return document.getElementById(id); };
 function esc(x) { return String(x).replace(/[&<>"]/g, function (c) { return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }
 $("head").textContent = "from the slice at " + D.time + "; Apply leaves the presets unsaved: save them yourself";
 $("groups").innerHTML = Object.keys(D.analysis.groups).map(function (k) {
   var g = D.analysis.groups[k]; return esc(k) + ": actual " + g.actual_wmedian + " mm/s, speed spread " + g.cv + "% (" + esc(g.verdict) + ")"; }).join("<br>");
 $("rows").innerHTML = D.recommendations.map(function (r, i) {
   return '<tr><td><input type="checkbox" id="r' + i + '" checked></td><td>' + esc(r.key) + '<div class="why">' +
     (r.scope === "process" ? "process" : "filament") + '</div></td><td class="v">' + esc(r.old) + " → " + esc(r["new"]) +
     '</td><td>' + esc(r.why) + '<div class="why">' + esc(r.source) + '</div></td></tr>'; }).join("") ||
   '<tr><td colspan="4" class="muted">no recommendations</td></tr>';
 function picked() { return D.recommendations.map(function (r, i) { return $("r" + i).checked ? i : -1; }).filter(function (i) { return i >= 0; }); }
 function sync() { $("apply").disabled = picked().length === 0; }
 D.recommendations.forEach(function (r, i) { $("r" + i).addEventListener("change", sync); }); sync();
 $("apply").addEventListener("click", function () { $("apply").disabled = true; $("status").textContent = "writing…";
   orca.postMessage({ command: "apply", picked: picked() }); });
 $("close").addEventListener("click", function () { orca.close(); });
 orca.onMessage(function (m) { $("status").textContent = m.message || m.error || ""; if (m.error) sync(); });
</script></body></html>"""


def _list(v):
    return _core().preset_list(v)


def _val(preset, key):
    try:
        return preset.config_value(key) if preset is not None else None
    except Exception:
        return None


def _shape(current, new, variants=None, want=None):
    return _core().preset_value(current, new, variants, want)


class OptimizeSettings(orca.script.ScriptPluginCapabilityBase):
    _commands = None
    _cancelled = False
    window = None

    def get_name(self):
        return "Optimize settings"

    def execute(self):
        last = dict(_LAST)
        path = _store()
        if not last and path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                last = json.load(f)
        if not last:
            orca.host.ui.message("Slice a part with Even Speed in the process's slicing plugins first.", title="Even Speed")
            return orca.ExecutionResult.skipped("no analysis yet")
        self._last = last
        commands = queue.Queue()
        self._commands = commands
        try:
            html = _WINDOW.replace("__DATA__", json.dumps(last, ensure_ascii=False).replace("</", "<\\/"))
            self.window = orca.host.ui.create_window(html=html, title="Even Speed", width=860, height=560,
                                                     on_message=self._on_message, on_close=self._on_close)
            while True:
                m = commands.get()
                if self._cancelled or m.get("command") == "close":
                    return orca.ExecutionResult.success("Even Speed: window closed")
                try:
                    reply = {"message": self._apply(m)}
                except Exception as e:
                    reply = {"error": f"not written: {e}"}
                if self.window is not None and self.window.is_open():
                    self.window.post(reply)
        finally:
            if self._commands is commands:
                self._commands = None
            self.window = None

    # UI thread: snapshot of the current preset values the picked keys will be shaped after
    def _on_message(self, m):
        m = dict(m) if isinstance(m, dict) else {}
        if m.get("command") != "apply":
            return
        recs = [self._last["recommendations"][i] for i in m.get("picked", [])
                if isinstance(i, int) and 0 <= i < len(self._last["recommendations"])]
        bundle = orca.host.preset_bundle()
        proc = bundle.current_process_preset()
        fils = list(bundle.current_filament_presets())
        slots = sorted(int(s) for s in self._last["analysis"].get("filaments", {}) or {"1": ""})
        plan = {"process": {}, "filament": {s: {} for s in slots}}
        noz = self._last["analysis"].get("nozzles") or []
        want_p = {(str(n["extruder"]), n["variant"]) for n in noz}
        want_f = {n["variant"] for n in noz}
        pv = list(zip(_list(_val(proc, "print_extruder_id")), _list(_val(proc, "print_extruder_variant"))))
        for r in recs:
            if r["scope"] == "process":
                cur = proc.config_value(r["key"]) if proc is not None else None
                plan["process"][r["key"]] = _shape(cur, r["new"], pv, want_p)
            else:
                for s in slots:
                    p = fils[s - 1] if 0 < s <= len(fils) else None
                    cur = p.config_value(r["key"]) if p is not None else None
                    fv = _list(_val(p, "filament_extruder_variant"))
                    plan["filament"][s][r["key"]] = _shape(cur, r["new"], fv, want_f)
        self._enqueue({"command": "apply", "plan": plan})

    def _apply(self, m):
        plan, done = m["plan"], []
        if plan["process"]:
            tx = orca.host.preset.process.begin_update()
            for k, v in plan["process"].items():
                tx.set(k, v)
            res = tx.commit()
            done.append(f"process \"{res.target_name}\": {', '.join(plan['process'])}")
        for s, kv in plan["filament"].items():
            if not kv:
                continue
            tx = orca.host.preset.filament.begin_update(int(s))
            for k, v in kv.items():
                tx.set(k, v)
            res = tx.commit()
            done.append(f"filament slot {s} \"{res.target_name}\": {', '.join(kv)}")
        return ("Written: " + "; ".join(done) + ". The presets are not saved: save them and slice again."
                if done else "nothing to write")

    def _on_close(self):
        self._enqueue({"command": "close"})

    def on_cancelled(self):
        self._cancelled = True
        self._enqueue({"command": "close"})

    def _enqueue(self, m):
        c = self._commands
        if c is not None:
            c.put(m)


@orca.plugin
class EvenSpeedPackage(orca.base):
    def register_capabilities(self):
        orca.register_capability(EvenSpeed)
        orca.register_capability(OptimizeSettings)
