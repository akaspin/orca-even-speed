# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy"]
#
# [tool.orcaslicer.plugin]
# name = "Even Speed"
# description = "Even wall and top surface speed: finds where the speed changes along the part (cooling slowdown, unreachable speed, banding), applies the fitting speeds, accelerations and cooling to the G-code as a slice with them would come out."
# author = "akaspin"
# version = "0.2.12"
# type = "slicing-pipeline"
# ///
"""Even Speed (slicing pipeline, psGCodePostProcess).

Rebuilds the actual speed (Actual Speed) with a motion-planner model, measures the spread of the
wall and top surface speed and applies the fitting settings to the G-code itself, for each filament
of the plate by its own rules: wall and top surface speeds, accelerations, the cooling slowdown and the fan redone as Orca would
slice them, the pick repeated on the result until it holds - the same G-code as slicing with those
settings, without the second slice. Everything is Auto by default and there is no time limit; the
settings page can set a limit and override the Auto values. A panel under the 3D view shows the
progress and the result (wall speed, print time before and after: Orca keeps showing the time it
estimated before the plugin), a notification repeats the result after slicing. The presets are
never changed.

The core (core/even_speed.py, core/gcode_settings.py, core/gcode_kinematics.py,
core/gcode_time.py, core/np_plan.py) needs numpy only.
"""
import contextlib
import gc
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


@contextlib.contextmanager
def _no_gc():
    """No cycle collector: with a million segments alive it walks them all again and again and finds nothing."""
    on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if on:
            gc.enable()


def _core():
    """core/even_speed.py under its own name: the plugin package has the same one."""
    mod = sys.modules.get("even_speed_core")
    if mod is None:
        spec = importlib.util.spec_from_file_location("even_speed_core", os.path.join(_CORE, "even_speed.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["even_speed_core"] = mod
        spec.loader.exec_module(mod)
    return mod


# Stored settings: a key that is absent (or empty) is Auto - the core picks it for each filament.
_DEFAULTS = {"apply_speed": True,         # what may change: wall speed ...
             "apply_accel": True,         # ... accelerations ...
             "apply_cooling": True,       # ... layer time and fan
             "apply_top": True,           # the top surfaces too (their speed and acceleration)
             "apply_first": True,         # the first layer too (its speeds, only lower)
             "skip_inside": False}        # what is inside recesses is not slowed for looks
_NUMS = ("max_time_increase", "cv_goal", "speed_min", "speed_max", "min_layer_time", "max_flow_change")
# Defaults of 0.1.x: in settings without a rev a value equal to one of them was never chosen, it becomes Auto.
_OLD_DEFAULTS = {"max_time_increase": 10.0, "cv_goal": 12.0, "speed_min": 20.0, "speed_max": 300.0,
                 "min_layer_time": 0.0, "max_flow_change": 300.0}


def migrate(c: dict) -> dict:
    """0.1.x settings in today's form: the old defaults become Auto, the switches that are gone
    (equalize: on/off is the plugin's place in the process; cooling: always as Orca) are dropped."""
    out = {k: v for k, v in c.items() if k not in ("equalize", "cooling", "rev")}
    for k, old in _OLD_DEFAULTS.items() if "rev" not in c else ():
        try:
            if k in out and float(out[k]) == old:
                del out[k]
        except (TypeError, ValueError):
            del out[k]
    for k in _NUMS:
        if out.get(k) in ("", None):
            out.pop(k, None)
    return out


def _cfg(self):
    try:
        c = json.loads(self.get_config() or "{}")
    except (TypeError, ValueError):
        c = {}
    return {**_DEFAULTS, **migrate(c if isinstance(c, dict) else {})}


_CONFIG_UI = """
<style>
  body { font: 13px var(--orca-font, -apple-system, sans-serif); color: var(--orca-fg, #222);
         background: var(--orca-bg, #fff); margin: 0; padding: 4px 8px; }
  .row { display: grid; grid-template-columns: 190px 270px 1fr; align-items: center; gap: 10px;
         padding: 7px 0; border-bottom: 1px solid var(--orca-border, #ddd); }
  label { font-weight: 600; }
  label.more { cursor: pointer; justify-self: start; border-bottom: 1px dotted var(--orca-muted, #888); }
  label.more:hover, label.more.open { color: var(--orca-accent, #009688); border-color: currentColor; }
  label.more:focus-visible { outline: 2px solid var(--orca-accent, #009688); outline-offset: 2px; }
  .look { padding: 10px 0 14px; border-bottom: 1px solid var(--orca-border, #ddd); }
  .look img { display: block; width: 100%; max-width: 900px; border-radius: 4px; }
  .look div { margin-top: 8px; user-select: text; -webkit-user-select: text; }
  .hint { color: var(--orca-muted, #888); font-size: 12px; }
  input[type=number] { width: 96px; padding: 3px 6px; font: inherit; color: inherit;
         background: var(--orca-bg, #fff); border: 1px solid var(--orca-border, #ccc); border-radius: 4px; }
  input:disabled { opacity: .5; }
  .row > span:nth-child(2) { white-space: nowrap; }
  .row > span.checks { white-space: normal; display: flex; flex-direction: column; gap: 3px; }
  .checks label { font-weight: 400; }
  .unit { margin-left: 4px; color: var(--orca-muted, #888); }
  details { margin-top: 10px; }
  summary { cursor: pointer; font-weight: 600; padding: 4px 0; }
  .bar { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }
  button { font: inherit; padding: 6px 18px; border-radius: 4px; border: 1px solid var(--orca-border, #ccc);
           background: var(--orca-bg, #eee); color: inherit; cursor: pointer; }
  button.main { background: var(--orca-accent, #009688); color: var(--orca-accent-fg, #fff); border-color: transparent; }
  button:disabled { opacity: .45; cursor: default; }
  input.bad { border-color: #c62828; }
  #note { margin-right: auto; align-self: center; }
  #note.bad { color: #c62828; }
</style>
<div class="row"><label for="max_time_increase">Extra print time allowed</label>
  <span><input type="number" id="max_time_increase" min="0" max="1000" step="1" placeholder="No limit"><span class="unit">%</span></span>
  <span class="hint">empty = no limit: the walls get the speed that makes them even. With a limit, walls go faster until the result fits</span></div>
<div class="row"><label for="skip_inside">Skip potentially inside details</label>
  <span><input type="checkbox" id="skip_inside"></span>
  <span class="hint">floors and walls inside pockets, holes and boxes are not slowed down to look even. The outside of the part, with the walls that back it, always is. Leave it off when the inside is meant to be seen: a vase, a tray</span></div>
<details id="adv"><summary>Advanced</summary>
<div class="row"><label>What to change</label>
  <span class="checks"><label><input type="checkbox" id="apply_speed"> speed</label><label><input type="checkbox" id="apply_accel"> accelerations</label><label><input type="checkbox" id="apply_cooling"> cooling</label><label><input type="checkbox" id="apply_top"> top surfaces</label><label><input type="checkbox" id="apply_first"> first layer</label></span>
  <span class="hint">cooling: the layer time for the slowdown and the fan; top surfaces: their speed and acceleration, needs "speed" ticked; first layer: its own speeds, only ever lower, needs "speed" too; an unticked part stays as sliced</span></div>
<div class="row"><label for="cv_goal">Speed spread goal</label>
  <span><input type="number" id="cv_goal" min="1" max="50" step="1" placeholder="Auto (12)"><span class="unit">%</span></span>
  <span class="hint">how even the speed of the outer wall, the top surfaces and the first layer must be; lower = more even and slower</span></div>
<div class="row"><label for="speed_min">Wall speed range</label>
  <span><input type="number" id="speed_min" min="5" max="500" step="5" placeholder="Auto (20)"> – <input type="number" id="speed_max" min="5" max="1000" step="5" placeholder="Auto"><span class="unit">mm/s</span></span>
  <span class="hint">Auto: from 20 mm/s up to what the filament's max volumetric speed allows</span></div>
<div class="row"><label for="min_layer_time">Min layer time</label>
  <span><input type="number" id="min_layer_time" min="0" max="120" step="1" placeholder="Auto"><span class="unit">s</span></span>
  <span class="hint">Auto: 5 s for ABS/ASA, the filament preset's for others</span></div>
<div class="row"><label for="max_flow_change">Max flow change</label>
  <span><input type="number" id="max_flow_change" min="50" max="2000" step="10" placeholder="Auto (300)"><span class="unit">mm³/s²</span></span>
  <span class="hint">ABS/ASA only: how fast the outer wall flow may change; sets the outer wall acceleration</span></div>
</details>
<div class="bar">
  <span id="note" class="hint" role="status"></span>
  <button id="restore">Restore defaults</button>
  <button id="save" class="main" disabled>Save</button>
</div>
<script>
  var DEF = __DEFAULTS__;
  var OLD = __OLD__;
  var $ = function (id) { return document.getElementById(id); };
  var NUM = ["max_time_increase", "cv_goal", "speed_min", "speed_max", "min_layer_time", "max_flow_change"];
  var CHK = ["apply_speed", "apply_accel", "apply_cooling", "apply_top", "apply_first"], INS = "skip_inside";
  var saved = {};
  function read() {
    var c = {rev: 2};
    CHK.concat(INS).forEach(function (k) { c[k] = $(k).checked; });
    NUM.forEach(function (k) {
      var v = parseFloat($(k).value);
      if (isFinite(v) && v >= 0) c[k] = v;
    });
    if (c.speed_max !== undefined && c.speed_min !== undefined && c.speed_max < c.speed_min) c.speed_max = c.speed_min;
    return c;
  }
  // A decimal comma: WebKit drops it from a number field, and 0,35 became 35.
  function comma(e, t) {
    if (e.target.type !== "number" || t.indexOf(",") < 0) return;
    e.preventDefault();
    document.execCommand("insertText", false, t.trim().replace(",", "."));
  }
  document.addEventListener("keydown", function (e) { if (!e.metaKey && !e.ctrlKey) comma(e, e.key); });
  document.addEventListener("paste", function (e) { comma(e, e.clipboardData.getData("text/plain")); });
  // Save is off for a reason, and the page says which.
  var justSaved = false;
  function fault() {
    var text = "";
    document.querySelectorAll("input[type=number]").forEach(function (e) {
      var v = e.validity, own = e.min === "-1" && e.value < 0 && e.value > -1;
      var bad = !e.disabled && (v.badInput || v.rangeUnderflow || v.rangeOverflow || own);
      e.classList.toggle("bad", bad);
      if (bad && !text) text = document.querySelector("label[for=" + (e.id === "speed_max" ? "speed_min" : e.id) + "]").textContent + ": " +
        (e.min === "-1" ? "-1, or 0" : e.min) + " to " + e.max;
    });
    return text;
  }
  function note(ro, dirty) {
    var f = ro ? "" : fault(), n = document.getElementById("note");
    if (dirty) justSaved = false;
    n.className = f ? "hint bad" : "hint";
    n.textContent = ro ? "These settings are read-only" : f || (dirty ? "Not saved yet" : justSaved ? "Saved" : "Nothing changed");
    document.getElementById("save").disabled = ro || !!f || !dirty;
  }
  function dirty() { return JSON.stringify(read()) !== JSON.stringify(saved); }
  function refresh() {
    var ctx = window.orca.getContext() || {};
    var ro = ctx.readOnly === true;
    CHK.concat(NUM, INS).forEach(function (k) { $(k).disabled = ro; });
    $("min_layer_time").disabled = ro || !$("apply_cooling").checked;
    $("apply_top").disabled = $("apply_first").disabled = ro || !$("apply_speed").checked;
    note(ro, dirty());
    $("restore").disabled = ro || (ctx.scope === "preset" && !ctx.hasPresetOverride);
  }
  function show(cfg) {
    var c = Object.assign({}, cfg || {});
    delete c.equalize; delete c.cooling;
    NUM.forEach(function (k) { if (c[k] === OLD[k] && !(c.rev >= 2) || c[k] === "" || c[k] === null) delete c[k]; });
    c = Object.assign({}, DEF, c);
    CHK.forEach(function (k) { $(k).checked = c[k] !== false; });
    $(INS).checked = c[INS] === true;
    NUM.forEach(function (k) { $(k).value = c[k] === undefined ? "" : c[k]; });
    var custom = NUM.some(function (k) { return k !== "max_time_increase" && c[k] !== undefined; }) ||
                 CHK.some(function (k) { return c[k] === false; });
    $("adv").open = custom;
    saved = read();
    refresh();
  }
  CHK.concat(NUM, INS).forEach(function (k) {
    $(k).addEventListener("input", refresh);
    $(k).addEventListener("change", refresh);
  });
  $("save").addEventListener("click", function () { var c = read(); justSaved = true; window.orca.saveConfig(c); });
  $("restore").addEventListener("click", function () { window.orca.restoreDefaults(); });
  // Orca lets no link out of this page, so the name of a setting opens its picture right here.
  var GUIDE = "github.com/akaspin/orca-even-speed", PICS = "https://raw.githubusercontent.com/akaspin/orca-even-speed/main/docs/img/settings/";
  document.querySelectorAll(".row > label").forEach(function (name) {
    var slug = name.textContent.toLowerCase().replace(/ /g, "-");
    name.className = "more"; name.tabIndex = 0; name.title = "Show what it does";
    name.setAttribute("role", "button"); name.setAttribute("aria-expanded", "false");
    function toggle(e) {
      e.preventDefault();                                        // a click on a name must not switch its tick
      var was = document.querySelector(".look"), open = name.classList.contains("open");
      if (was) was.remove();
      document.querySelectorAll("label.open").forEach(function (n) { n.classList.remove("open"); n.setAttribute("aria-expanded", "false"); });
      if (open) return;
      name.classList.add("open"); name.setAttribute("aria-expanded", "true");
      var box = document.createElement("div"), img = new Image(), text = document.createElement("div");
      box.className = "look"; text.className = "hint"; img.alt = name.textContent;
      text.textContent = "All the settings with pictures: " + GUIDE + "#" + slug;
      img.onerror = function () { img.remove(); text.textContent = "The picture did not load, is there a network? It is at " + GUIDE + "#" + slug; };
      img.src = PICS + slug + ".png";
      box.append(img, text); name.parentNode.after(box);
    }
    name.addEventListener("click", toggle);
    name.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") toggle(e); });
  });
  window.orca.onConfig(show);
</script>
"""


_PANEL_HTML = """
<style>
  body { font: 13px var(--orca-font, -apple-system, sans-serif); color: var(--orca-fg, #222);
         background: var(--orca-bg, #fff); margin: 0; padding: 8px 12px; }
  .top { display: flex; justify-content: space-between; gap: 12px; }
  .text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .pct { color: var(--orca-muted, #888); }
  .bar { height: 6px; margin-top: 7px; border-radius: 3px; background: var(--orca-border, #ddd); overflow: hidden; }
  .fill { height: 100%; width: 0; background: var(--orca-accent, #009688); transition: width .2s; }
  .done .fill { background: var(--orca-muted, #888); }
</style>
<div id="box"><div class="top"><span class="text" id="text">Even Speed</span><span class="pct" id="pct"></span></div>
<div class="bar"><div class="fill" id="fill"></div></div></div>
<script>
  var timer = null;
  function show(s) {
    if (!s) return;
    document.getElementById("text").textContent = s.text || "";
    document.getElementById("pct").textContent = s.done ? "" : Math.round(100 * (s.p || 0)) + " %";
    document.getElementById("fill").style.width = (100 * (s.p || 0)) + "%";
    document.getElementById("box").className = s.done ? "done" : "";
    if (timer) { clearTimeout(timer); timer = null; }
    if (s.done) timer = setTimeout(function () { window.orca.postMessage({hide: s.run}); }, s.hold_ms || 8000);
  }
  window.orca.onMessage(show);
  window.orca.postMessage({want: "state"});
</script>
"""


class _Panel:
    """A small panel under the 3D view while Even Speed works: stage and share done, then the
    result for a few seconds. Only the non-blocking calls (create_dock_panel, post, show, hide) are
    made from the slicing step: a blocking one there can deadlock Orca (the window may be waiting
    for the slicing thread)."""

    def __init__(self):
        self.h = None
        self.state = {"p": 0.0, "text": "", "done": False, "run": 0}
        self.sent = None

    def _ui(self):
        return getattr(getattr(orca, "host", None), "ui", None)

    def _on_message(self, data):            # the UI thread
        if not isinstance(data, dict) or self.h is None:
            return
        if data.get("want"):
            self.h.post(self.state)
        elif "hide" in data and data["hide"] == self.state["run"] and self.state["done"]:
            self.h.hide()

    def _on_close(self):
        self.h = None

    def start(self):
        self.state = {"p": 0.0, "text": "Even Speed: starting", "done": False, "run": self.state["run"] + 1}
        self.sent = None
        ui = self._ui()
        if ui is None:
            return
        try:
            if self.h is not None and self.h.is_open():
                self.h.show()
                self.h.post(self.state)
            else:
                self.h = ui.create_dock_panel(_PANEL_HTML, title="Even Speed", width=420, height=70,
                                              on_message=self._on_message, on_close=self._on_close, dock="bottom")
        except Exception:
            self.h = None

    def progress(self, p, text):
        self.state.update(p=p, text="Even Speed: " + text)
        key = (int(p * 100), text)
        if self.h is not None and key != self.sent:
            self.sent = key
            try:
                self.h.post(self.state)
            except Exception:
                pass

    def finish(self, text):
        self.state.update(p=1.0, text=text, done=True)
        if self.h is not None:
            try:
                self.h.post(self.state)
            except Exception:
                pass


_PANEL = _Panel()


class _Cancelled(Exception):
    pass


def _clock(s):
    m = int(round(s / 60))
    return f"{m // 60}h{m % 60:02d}m" if m >= 60 else f"{m}m"


def _result_line(es, rep):
    """'walls 85, top 110, first layer 40 mm/s; time 3h02m -> 3h14m' or why nothing changed."""
    tl = rep.get("time_limit") or {}
    if tl.get("applied") is False:
        return f"nothing changed: it would add {tl['over_s'] / 60:.0f} min, over the time limit"
    v = rep.get("values") or {}
    if not v:
        return "nothing to change, the speed is even"
    fil = rep.get("filaments")

    def speeds(key):
        if fil:
            return ", ".join(f"filament {n} {f['values'][key]}" for n, f in sorted(fil.items())
                             if (f.get("values") or {}).get(key))
        return str(v.get(key) or "")

    parts = [f"{name} {x}" for name, x in (("walls", speeds("outer_wall_speed")), ("top", speeds("top_surface_speed")),
                                             ("first layer", speeds("initial_layer_infill_speed"))) if x]
    head = f"{', '.join(parts)} mm/s; " if parts else ""
    return f"{head}time {_clock(rep['time_before_s'])} -> {_clock(rep['time_after_s'])}"


class EvenSpeed(orca.slicing.SlicingPipelineCapabilityBase):
    def get_name(self):
        return "Even Speed"

    def get_default_config(self):
        return _DEFAULTS

    def has_config_ui(self):
        return True

    def get_config_ui(self):
        return _CONFIG_UI.replace("__DEFAULTS__", json.dumps(_DEFAULTS)).replace("__OLD__", json.dumps(_OLD_DEFAULTS))

    def execute(self, ctx):
        if ctx.step == orca.slicing.Step.posSlice and ctx.object is not None:
            try:
                return self._on_slice(ctx)
            except Exception as e:                  # no traceback: reading the source asks the user for a permission
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError, f"Even Speed failed: {e!r}")
        if ctx.step != orca.slicing.Step.psGCodePostProcess or not ctx.gcode_path:
            return orca.ExecutionResult.success()
        try:
            with _no_bytecode(), _no_gc():
                return self._on_gcode(ctx, _cfg(self))
        except Exception:
            # recoverable: without the plugin the G-code is the slicer's own, nothing half-written
            return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,
                                                "Even Speed failed:\n" + traceback.format_exc())

    def _on_slice(self, ctx):
        """Places marked with a marking filament go back into the part (core/marker_filament.py)."""
        with _no_bytecode():
            import marker_filament as mf
            said = mf.on_slice(orca, ctx, "Even Speed")
        return orca.ExecutionResult.success(f"Even Speed: {said}" if said else "")

    def _on_gcode(self, ctx, cfg):
        es = _core()
        t0 = time.time()
        with open(ctx.gcode_path, "r", encoding="utf-8", errors="surrogateescape", newline="") as f:
            gcode = f.read()
        if "; even_speed" in gcode[:4000]:         # the hook may fire again on export
            return orca.ExecutionResult.skipped("Even Speed: already applied")
        _PANEL.start()

        def progress(p, text):
            if ctx.cancelled():
                raise _Cancelled
            _PANEL.progress(p, text)

        tune = es.Tune.from_config(cfg)
        import marker_filament as mf
        marked = {k: m for k, (_, m) in mf.store().items()}
        try:
            out, rep = es.settle(gcode, tune=tune, progress=progress, marked=marked)
        except _Cancelled:
            _PANEL.finish("Even Speed: slicing cancelled, nothing changed")
            return orca.ExecutionResult.skipped("Even Speed: cancelled")
        if rep.get("values"):
            with open(ctx.gcode_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
                f.write(out)
        line = _result_line(es, rep)
        _PANEL.finish("Even Speed: " + line)
        self._last = line if rep.get("values") else None
        return orca.ExecutionResult.success(f"Even Speed: {es.settle_summary(rep)}{'; %d marked lines left out' % rep['marked_lines'] if rep.get('marked_lines') else ''}; {time.time() - t0:.1f} s")

    def on_lifecycle_event(self, event, context):
        # SlicingJobComplete comes on the UI thread: a notification is safe there (not from the step)
        ev = getattr(getattr(orca, "LifecycleEvent", None), "SlicingJobComplete", None)
        if event != ev:
            return
        line, self._last = getattr(self, "_last", None), None
        ui = getattr(getattr(orca, "host", None), "ui", None)
        if line and ui is not None and hasattr(ui, "NotificationLevel"):
            try:
                ui.push_notification(ui.NotificationLevel.RegularNotificationLevel, "Even Speed: " + line)
            except Exception:
                pass


@orca.plugin
class EvenSpeedPackage(orca.base):
    def register_capabilities(self):
        orca.register_capability(EvenSpeed)
