#!/usr/bin/env python3
"""
ppi_sim_gui.py  --  GUI front-end for the PPI scope simulation tool
===================================================================

A single-window PyQt5 application that lets you:

  1. Edit every field of config.json through form controls (toggles, numbers,
     dropdowns, file pickers) instead of hand-editing JSON.
  2. Run the three processing phases (ph1 -> ph2 -> ph3) with one click, with a
     live log, instead of typing `python run.py phX --config ...` in a terminal.
  3. See the resulting simulated PPI scope embedded right in the GUI.

HOW IT RUNS THE TOOL
--------------------
ph1 and ph2 are launched as SUBPROCESSES of the tool's own `run.py`
(`python run.py ph1 --config <cfg>`), exactly as the terminal workflow does.
This is deliberate: ph1 and ph2 each ship their own `iqtools` package, so they
cannot safely share one Python interpreter -- a subprocess per phase gives each
a clean import path (and streams its log live). ph3 (the PPI display) is reused
in-process from the tool's real display classes so it can be embedded in a tab;
if that import fails for any reason, a one-click fallback opens the tool's own
PPI window via `python run.py ph3`.

Drop this file in the tool's root directory (next to run.py) and launch:

    python ppi_sim_gui.py

Requires the same environment as the tool (PyQt5, pyqtgraph, h5py, matplotlib,
numpy, pandas, scipy).
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import QProcess, Qt


# --------------------------------------------------------------------------- #
#  Config schema: the single source of truth for which fields the GUI exposes. #
#  Each field = (path, label, kind, default, unit, help).                      #
#  'path' is the nested key path inside config.json.                           #
#  'kind' is one of: bool, int, float, text, choice, file, file_save, dir.     #
# --------------------------------------------------------------------------- #

LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

# Sections are rendered as group boxes in the order given.
SCHEMA = [
    ("General", [
        (["classification"], "Classification", "text", "unclassified", "", "Free-text classification label written into outputs."),
        (["scenario_name"], "Scenario name", "text", "testing", "", "Name of this scenario."),
        (["log_level"], "Log level", "choice", "INFO", "", "Logging verbosity.", LOG_LEVELS),
    ]),
    ("Files", [
        (["files", "radar_iq"], "Radar IQ file", "file", "example-data/signal.iq", "",
         "The .iq recording (its .xml sidecar must sit beside it)."),
        (["files", "jammer_iq"], "Jammer IQ file", "file", "example-data/signal.iq", "",
         "IQ file used as the jammer source (often the same as the radar IQ)."),
        (["files", "antenna_file"], "Antenna pattern", "file", "antenna_patterns/generic-40db.csv", "",
         "Antenna gain pattern CSV."),
        (["files", "output_folder"], "Output folder", "dir", "output", "",
         "Where all phase outputs (HDF5, returns.csv, plots) are written."),
        (["files", "output_returns"], "Returns filename", "text", "returns.csv", "",
         "Name of the ph2 matched-filter output CSV (feeds the PPI display)."),
        (["files", "block_size_samples"], "Block size", "int", 1000000, "samples",
         "IQ samples processed per block."),
        (["files", "blocks_to_read"], "Blocks to read", "int", 0, "blocks",
         "How many blocks to process. 0 = process the entire file."),
        (["files", "block_delay"], "Block delay", "int", 0, "blocks",
         "Number of leading blocks to skip."),
        (["files", "block_offset"], "Block offset", "int", 0, "samples",
         "Extra sample offset applied before reading (optional; 0 = none)."),
    ]),
    ("Phase 1 - Actions", [
        (["ph1_settings", "actions", "bandpassfilter"], "Band-pass filter", "bool", False, "",
         "Apply the band-pass filter defined below before detection."),
        (["ph1_settings", "actions", "windowfilter"], "Window filter", "bool", False, "",
         "Apply the moving-average window filter defined below."),
        (["ph1_settings", "actions", "range_loss"], "Range loss", "bool", False, "",
         "Apply 1/R^4 style range attenuation."),
        (["ph1_settings", "actions", "range_delay"], "Range delay", "bool", True, "",
         "Apply propagation time delay for target range."),
        (["ph1_settings", "actions", "antenna_effects"], "Antenna effects", "bool", True, "",
         "Apply the antenna gain pattern across the scan."),
        (["ph1_settings", "actions", "skin_return"], "Skin return", "bool", True, "",
         "Synthesize the target skin (reflected) return."),
        (["ph1_settings", "actions", "signal_plotting"], "Signal plotting", "bool", True, "",
         "Save diagnostic power/spectrogram PNGs during ph1."),
    ]),
    ("Phase 1 - Pulse detection", [
        (["ph1_settings", "pulse_detection", "trigger_level_dBm"], "Trigger level", "float", -30.0, "dBm",
         "Pulses are samples above this power. Must sit between the noise floor "
         "and the pulse peak, or no pulses are detected."),
    ]),
    ("Phase 1 - Radar", [
        (["ph1_settings", "radar", "antenna_azimuth_calibration_offset"], "Az calibration offset", "float", 0, "deg",
         "Azimuth calibration offset added to every beam angle."),
        (["ph1_settings", "radar", "antenna_az_block_size_deg"], "Az block size", "int", 3, "deg",
         "Beam advance per azimuth block."),
        (["ph1_settings", "radar", "az_stare_time_us"], "Az stare time", "int", 2000, "us",
         "Dwell time the beam stares at each azimuth block."),
        (["ph1_settings", "radar", "min_dwell_length_us"], "Min dwell length", "float", 950, "us",
         "Minimum dwell window; pulses closer than this merge into one dwell."),
        (["ph1_settings", "radar", "max_dwell_length_us"], "Max dwell length", "float", 1050, "us",
         "Maximum dwell window; caps PRI used for each dwell."),
    ]),
    ("Phase 1 - Scenario", [
        (["ph1_settings", "scenario", "skin_rcs"], "Skin RCS", "float", -20, "dBsm",
         "Target radar cross-section."),
        (["ph1_settings", "scenario", "skin_range"], "Skin range", "float", 100000, "m",
         "Target range from the radar."),
        (["ph1_settings", "scenario", "skin_azimuth_deg"], "Skin azimuth", "float", 0, "deg",
         "Target bearing."),
        (["ph1_settings", "scenario", "skin_calibration_power_offset"], "Skin power offset", "float", 0, "dB",
         "Calibration offset applied to the skin return power."),
        (["ph1_settings", "scenario", "jammer_range"], "Jammer range", "float", 50000, "m",
         "Jammer range from the radar."),
        (["ph1_settings", "scenario", "jammer_azimuth_deg"], "Jammer azimuth", "float", 45, "deg",
         "Jammer bearing."),
        (["ph1_settings", "scenario", "jammer_calibration_power_offset"], "Jammer power offset", "float", 0, "dB",
         "Calibration offset applied to the jammer power."),
    ]),
    ("Phase 1 - Band-pass filter (used if enabled above)", [
        (["ph1_settings", "bandpassfilter", "frequency"], "Center frequency", "int", 3025000000, "Hz",
         "Band-pass center frequency."),
        (["ph1_settings", "bandpassfilter", "bandwidth"], "Bandwidth", "int", 15000000, "Hz",
         "Band-pass bandwidth."),
    ]),
    ("Phase 1 - Window filter (used if enabled above)", [
        (["ph1_settings", "windowfilter", "type"], "Type", "choice", "MovingAverage", "",
         "Window filter type.", ["MovingAverage"]),
        (["ph1_settings", "windowfilter", "length"], "Length", "int", 3, "samples",
         "Window length."),
    ]),
    ("Phase 2 - Matched filter", [
        (["ph2_settings", "process"], "Process", "choice", "MatchedFilter", "",
         "Phase 2 processing mode.", ["MatchedFilter"]),
        (["ph2_settings", "num_range_bins"], "Range bins", "int", 1000, "bins",
         "Number of range bins in the matched-filter output."),
        (["ph2_settings", "scan_azimuth_offset"], "Scan azimuth offset", "float", 0, "deg",
         "Azimuth offset applied when assembling the scan."),
    ]),
]

# Optional advanced radar groups (only written when their group is enabled).
ADV_DOUBLET = [
    (["ph1_settings", "radar", "offset_pw_us"], "Offset PW", "float", 20, "us",
     "Pulse-pair (doublet) offset pulse width."),
    (["ph1_settings", "radar", "main_pw_us"], "Main PW", "float", 230, "us",
     "Pulse-pair (doublet) main pulse width."),
]
ADV_PWGATE = [
    (["ph1_settings", "radar", "min_pw_us"], "Min PW", "float", 0.0, "us",
     "Reject detected pulses narrower than this."),
    (["ph1_settings", "radar", "max_pw_us"], "Max PW", "float", 1000.0, "us",
     "Reject detected pulses wider than this."),
]


# --------------------------------------------------------------------------- #
#  Small helpers for nested dict access                                        #
# --------------------------------------------------------------------------- #

def get_in(d, path, default=None):
    cur = d
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def set_in(d, path, value):
    cur = d
    for k in path[:-1]:
        cur = cur.setdefault(k, {})
    cur[path[-1]] = value


def del_in(d, path):
    cur = d
    for k in path[:-1]:
        if not isinstance(cur, dict) or k not in cur:
            return
        cur = cur[k]
    cur.pop(path[-1], None)


# --------------------------------------------------------------------------- #
#  Field widget wrapper                                                        #
# --------------------------------------------------------------------------- #

class Field:
    """Binds one schema entry to a widget with get()/set()."""

    def __init__(self, spec, browse_cb=None):
        self.path = spec[0]
        self.label = spec[1]
        self.kind = spec[2]
        self.default = spec[3]
        self.unit = spec[4]
        self.help = spec[5]
        self.choices = spec[6] if len(spec) > 6 else None
        self.browse_cb = browse_cb
        self.widget = None
        self.container = None
        self._build()

    def _build(self):
        k = self.kind
        if k == "bool":
            self.widget = QtWidgets.QCheckBox()
            self.widget.setChecked(bool(self.default))
        elif k == "choice":
            self.widget = QtWidgets.QComboBox()
            self.widget.addItems(self.choices or [])
            idx = self.widget.findText(str(self.default))
            if idx >= 0:
                self.widget.setCurrentIndex(idx)
        elif k in ("int", "float"):
            self.widget = QtWidgets.QLineEdit(str(self.default))
            if k == "int":
                self.widget.setValidator(QtGui.QIntValidator(-2_147_483_648, 2_147_483_647))
            else:
                v = QtGui.QDoubleValidator()
                v.setNotation(QtGui.QDoubleValidator.StandardNotation)
                self.widget.setValidator(v)
            self.widget.setMaximumWidth(220)
        elif k in ("file", "file_save", "dir", "text"):
            self.widget = QtWidgets.QLineEdit(str(self.default))
        else:
            raise ValueError(f"unknown field kind {k!r}")

        if self.help:
            self.widget.setToolTip(self.help)

        # For path kinds, wrap the line edit with a Browse button.
        if k in ("file", "file_save", "dir"):
            self.container = QtWidgets.QWidget()
            lay = QtWidgets.QHBoxLayout(self.container)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self.widget, 1)
            btn = QtWidgets.QPushButton("Browse...")
            btn.setMaximumWidth(90)
            btn.clicked.connect(lambda: self.browse_cb(self))
            lay.addWidget(btn)
        else:
            self.container = self.widget

    def get(self):
        k = self.kind
        if k == "bool":
            return self.widget.isChecked()
        if k == "choice":
            return self.widget.currentText()
        if k == "int":
            t = self.widget.text().strip()
            return int(float(t)) if t not in ("", "-", "+") else 0
        if k == "float":
            t = self.widget.text().strip()
            try:
                return float(t)
            except ValueError:
                return 0.0
        return self.widget.text()

    def set(self, value):
        if value is None:
            return
        k = self.kind
        if k == "bool":
            self.widget.setChecked(bool(value))
        elif k == "choice":
            idx = self.widget.findText(str(value))
            if idx < 0:
                self.widget.addItem(str(value))
                idx = self.widget.findText(str(value))
            self.widget.setCurrentIndex(idx)
        elif k in ("int", "float"):
            self.widget.setText(str(value))
        else:
            self.widget.setText(str(value))


# --------------------------------------------------------------------------- #
#  Main window                                                                 #
# --------------------------------------------------------------------------- #

class PpiSimGui(QtWidgets.QMainWindow):

    def __init__(self, project_dir: str):
        super().__init__()
        self.project_dir = os.path.abspath(project_dir)
        self.loaded_config = {}          # last loaded/known config (preserves unknown keys)
        self.fields: list[Field] = []
        self.adv_doublet_fields: list[Field] = []
        self.adv_pwgate_fields: list[Field] = []
        self.proc: QProcess | None = None
        self.phase_queue: list[str] = []
        self.working_cfg_path = os.path.join(self.project_dir, "gui_run_config.json")

        # embedded ph3 state
        self.ppi_window = None
        self.ppi_tc = None

        self.setWindowTitle("PPI Scope Simulation")
        self.resize(1180, 820)
        self._build_ui()
        self._load_initial_config()

    # ---- UI construction --------------------------------------------------- #

    def _build_ui(self):
        self.tabs = QtWidgets.QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(self._build_config_tab(), "Configuration")
        self.tabs.addTab(self._build_run_tab(), "Run")
        self.tabs.addTab(self._build_ppi_tab(), "PPI Scope")
        self.statusBar().showMessage(f"Project: {self.project_dir}")

    def _build_config_tab(self):
        outer = QtWidgets.QWidget()
        ol = QtWidgets.QVBoxLayout(outer)

        # top toolbar
        bar = QtWidgets.QHBoxLayout()
        b_load = QtWidgets.QPushButton("Load config...")
        b_save = QtWidgets.QPushButton("Save config as...")
        b_reset = QtWidgets.QPushButton("Reset to defaults")
        b_load.clicked.connect(self.on_load_config)
        b_save.clicked.connect(self.on_save_config)
        b_reset.clicked.connect(self.on_reset_defaults)
        bar.addWidget(b_load)
        bar.addWidget(b_save)
        bar.addWidget(b_reset)
        bar.addStretch(1)
        ol.addLayout(bar)

        # scroll area holding the grouped form
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QtWidgets.QWidget()
        form_layout = QtWidgets.QVBoxLayout(inner)

        for section_title, specs in SCHEMA:
            gb = QtWidgets.QGroupBox(section_title)
            grid = QtWidgets.QGridLayout(gb)
            grid.setColumnStretch(1, 1)
            for row, spec in enumerate(specs):
                f = Field(spec, browse_cb=self._browse_for_field)
                self.fields.append(f)
                lbl = QtWidgets.QLabel(f.label + (f" ({f.unit})" if f.unit else ""))
                lbl.setToolTip(f.help)
                grid.addWidget(lbl, row, 0)
                grid.addWidget(f.container, row, 1)
            form_layout.addWidget(gb)

        # optional advanced groups (checkable)
        self.gb_doublet = QtWidgets.QGroupBox("Phase 1 - Pulse pair / doublet (advanced, optional)")
        self.gb_doublet.setCheckable(True)
        self.gb_doublet.setChecked(False)
        dg = QtWidgets.QGridLayout(self.gb_doublet)
        dg.setColumnStretch(1, 1)
        for row, spec in enumerate(ADV_DOUBLET):
            f = Field(spec)
            self.adv_doublet_fields.append(f)
            dg.addWidget(QtWidgets.QLabel(f.label + (f" ({f.unit})" if f.unit else "")), row, 0)
            dg.addWidget(f.container, row, 1)
        form_layout.addWidget(self.gb_doublet)

        self.gb_pwgate = QtWidgets.QGroupBox("Phase 1 - Pulse-width gating (advanced, optional)")
        self.gb_pwgate.setCheckable(True)
        self.gb_pwgate.setChecked(False)
        pg = QtWidgets.QGridLayout(self.gb_pwgate)
        pg.setColumnStretch(1, 1)
        for row, spec in enumerate(ADV_PWGATE):
            f = Field(spec)
            self.adv_pwgate_fields.append(f)
            pg.addWidget(QtWidgets.QLabel(f.label + (f" ({f.unit})" if f.unit else "")), row, 0)
            pg.addWidget(f.container, row, 1)
        form_layout.addWidget(self.gb_pwgate)

        form_layout.addStretch(1)
        scroll.setWidget(inner)
        ol.addWidget(scroll, 1)
        return outer

    def _build_run_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)

        # project dir
        proj_row = QtWidgets.QHBoxLayout()
        proj_row.addWidget(QtWidgets.QLabel("Project directory (contains run.py):"))
        self.le_project = QtWidgets.QLineEdit(self.project_dir)
        proj_row.addWidget(self.le_project, 1)
        b_proj = QtWidgets.QPushButton("Browse...")
        b_proj.clicked.connect(self._browse_project)
        proj_row.addWidget(b_proj)
        lay.addLayout(proj_row)

        # phase selection
        phase_row = QtWidgets.QHBoxLayout()
        self.cb_ph1 = QtWidgets.QCheckBox("Phase 1 (IQ analysis)")
        self.cb_ph2 = QtWidgets.QCheckBox("Phase 2 (matched filter)")
        self.cb_ph3 = QtWidgets.QCheckBox("Phase 3 (PPI display)")
        for cb in (self.cb_ph1, self.cb_ph2, self.cb_ph3):
            cb.setChecked(True)
        self.cb_embed = QtWidgets.QCheckBox("Show PPI inside this window")
        self.cb_embed.setChecked(True)
        self.cb_embed.setToolTip("If off, Phase 3 opens the tool's own PPI window as a separate process.")
        phase_row.addWidget(self.cb_ph1)
        phase_row.addWidget(self.cb_ph2)
        phase_row.addWidget(self.cb_ph3)
        phase_row.addSpacing(20)
        phase_row.addWidget(self.cb_embed)
        phase_row.addStretch(1)
        lay.addLayout(phase_row)

        # run / stop buttons + status
        btn_row = QtWidgets.QHBoxLayout()
        self.b_run = QtWidgets.QPushButton("Run Pipeline")
        self.b_run.setStyleSheet("font-weight:bold; padding:6px 18px;")
        self.b_run.clicked.connect(self.on_run)
        self.b_stop = QtWidgets.QPushButton("Stop")
        self.b_stop.setEnabled(False)
        self.b_stop.clicked.connect(self.on_stop)
        self.lbl_status = QtWidgets.QLabel("Idle.")
        btn_row.addWidget(self.b_run)
        btn_row.addWidget(self.b_stop)
        btn_row.addWidget(self.lbl_status)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        # log pane
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setStyleSheet("font-family: monospace; font-size: 11px;")
        lay.addWidget(self.log, 1)
        return w

    def _build_ppi_tab(self):
        self.ppi_tab = QtWidgets.QWidget()
        self.ppi_layout = QtWidgets.QVBoxLayout(self.ppi_tab)
        self.ppi_placeholder = QtWidgets.QLabel(
            "The PPI scope appears here after Phase 2 produces returns.csv.\n\n"
            "Run the pipeline from the Run tab, or click below to load an existing returns.csv.")
        self.ppi_placeholder.setAlignment(Qt.AlignCenter)
        self.ppi_placeholder.setStyleSheet("color:#666;")
        self.ppi_layout.addWidget(self.ppi_placeholder, 1)

        row = QtWidgets.QHBoxLayout()
        b_load_csv = QtWidgets.QPushButton("Load returns.csv into PPI...")
        b_load_csv.clicked.connect(self.on_load_returns_manual)
        b_ext = QtWidgets.QPushButton("Open PPI in external window")
        b_ext.clicked.connect(self.launch_ph3_external)
        row.addWidget(b_load_csv)
        row.addWidget(b_ext)
        row.addStretch(1)
        self.ppi_layout.addLayout(row)
        return self.ppi_tab

    # ---- config load / save ------------------------------------------------ #

    def _load_initial_config(self):
        for name in ("config.json", "config_adv.json"):
            p = os.path.join(self.project_dir, name)
            if os.path.exists(p):
                self.load_config_file(p)
                return
        # nothing found: leave defaults
        self.loaded_config = self._collect_config()

    def load_config_file(self, path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Load error", f"Could not read {path}:\n{e}")
            return
        self.loaded_config = cfg
        self._apply_config_to_widgets(cfg)
        self.statusBar().showMessage(f"Loaded {path}")

    def _apply_config_to_widgets(self, cfg):
        for f in self.fields:
            val = get_in(cfg, f.path)
            if val is not None:
                f.set(val)
        # advanced groups: enable if present in the config
        has_doublet = all(get_in(cfg, f.path) is not None for f in self.adv_doublet_fields)
        self.gb_doublet.setChecked(has_doublet)
        for f in self.adv_doublet_fields:
            v = get_in(cfg, f.path)
            if v is not None:
                f.set(v)
        has_pw = all(get_in(cfg, f.path) is not None for f in self.adv_pwgate_fields)
        self.gb_pwgate.setChecked(has_pw)
        for f in self.adv_pwgate_fields:
            v = get_in(cfg, f.path)
            if v is not None:
                f.set(v)

    def _collect_config(self):
        """Build a config dict from widgets, preserving unknown keys already loaded."""
        cfg = copy.deepcopy(self.loaded_config) if isinstance(self.loaded_config, dict) else {}
        for f in self.fields:
            set_in(cfg, f.path, f.get())
        # advanced doublet
        if self.gb_doublet.isChecked():
            for f in self.adv_doublet_fields:
                set_in(cfg, f.path, f.get())
        else:
            for f in self.adv_doublet_fields:
                del_in(cfg, f.path)
        # advanced pw gate
        if self.gb_pwgate.isChecked():
            for f in self.adv_pwgate_fields:
                set_in(cfg, f.path, f.get())
        else:
            for f in self.adv_pwgate_fields:
                del_in(cfg, f.path)
        return cfg

    def on_load_config(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load config", self.project_dir, "JSON (*.json)")
        if path:
            self.load_config_file(path)

    def on_save_config(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save config", os.path.join(self.project_dir, "config.json"), "JSON (*.json)")
        if not path:
            return
        cfg = self._collect_config()
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=4)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Save error", str(e))
            return
        self.loaded_config = cfg
        self.statusBar().showMessage(f"Saved {path}")

    def on_reset_defaults(self):
        if QtWidgets.QMessageBox.question(
                self, "Reset", "Reset all fields to defaults?") != QtWidgets.QMessageBox.Yes:
            return
        self.loaded_config = {}
        for f in self.fields:
            f.set(f.default)
        self.gb_doublet.setChecked(False)
        self.gb_pwgate.setChecked(False)
        for f in self.adv_doublet_fields + self.adv_pwgate_fields:
            f.set(f.default)

    # ---- browse helpers ---------------------------------------------------- #

    def _browse_for_field(self, field: Field):
        start = self.project_dir
        cur = field.get()
        if cur:
            c = cur if os.path.isabs(cur) else os.path.join(self.project_dir, cur)
            start = os.path.dirname(c) or self.project_dir
        if field.kind == "dir":
            path = QtWidgets.QFileDialog.getExistingDirectory(self, f"Select {field.label}", start)
        elif field.kind == "file_save":
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, f"Select {field.label}", start)
        else:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, f"Select {field.label}", start)
        if path:
            # store relative to project dir when inside it, else absolute
            try:
                rel = os.path.relpath(path, self.project_dir)
                field.set(rel if not rel.startswith("..") else path)
            except ValueError:
                field.set(path)

    def _browse_project(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Project directory", self.project_dir)
        if path:
            self.project_dir = path
            self.le_project.setText(path)
            self.working_cfg_path = os.path.join(self.project_dir, "gui_run_config.json")
            self.statusBar().showMessage(f"Project: {self.project_dir}")

    # ---- running phases ---------------------------------------------------- #

    def append_log(self, text):
        self.log.moveCursor(QtGui.QTextCursor.End)
        self.log.insertPlainText(text)
        self.log.moveCursor(QtGui.QTextCursor.End)

    def on_run(self):
        self.project_dir = self.le_project.text().strip() or self.project_dir
        run_py = os.path.join(self.project_dir, "run.py")
        if not os.path.exists(run_py):
            QtWidgets.QMessageBox.critical(
                self, "run.py not found",
                f"No run.py in:\n{self.project_dir}\n\nSet the project directory to the tool root.")
            return

        # write the working config
        cfg = self._collect_config()
        try:
            with open(self.working_cfg_path, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=4)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Config write error", str(e))
            return

        # validate radar_iq existence (helpful early failure)
        radar_iq = cfg["files"]["radar_iq"]
        radar_iq_abs = radar_iq if os.path.isabs(radar_iq) else os.path.join(self.project_dir, radar_iq)
        if not os.path.exists(radar_iq_abs):
            if QtWidgets.QMessageBox.warning(
                    self, "IQ file missing",
                    f"Radar IQ file not found:\n{radar_iq_abs}\n\nRun anyway?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
                return

        # build the phase queue (ph3 handled specially if embedded)
        self.phase_queue = []
        if self.cb_ph1.isChecked():
            self.phase_queue.append("ph1")
        if self.cb_ph2.isChecked():
            self.phase_queue.append("ph2")
        self._run_ph3_after = self.cb_ph3.isChecked()
        self._embed_ph3 = self.cb_embed.isChecked()

        if not self.phase_queue and not self._run_ph3_after:
            QtWidgets.QMessageBox.information(self, "Nothing to run", "Select at least one phase.")
            return

        self.log.clear()
        self.append_log(f"Working config: {self.working_cfg_path}\n")
        self.b_run.setEnabled(False)
        self.b_stop.setEnabled(True)
        self._start_next_phase()

    def _start_next_phase(self):
        if not self.phase_queue:
            # all headless phases done -> ph3
            self._finish_run_then_ph3()
            return
        phase = self.phase_queue.pop(0)
        self.lbl_status.setText(f"Running {phase}...")
        self.append_log(f"\n===== {phase} =====\n")

        self.proc = QProcess(self)
        self.proc.setProgram(sys.executable)
        self.proc.setArguments(["run.py", phase, "--config", self.working_cfg_path])
        self.proc.setWorkingDirectory(self.project_dir)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        # Force a non-interactive matplotlib backend so ph1/ph2 never try to pop a window.
        env = QtCore.QProcessEnvironment.systemEnvironment()
        env.insert("MPLBACKEND", "Agg")
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._on_proc_output)
        self.proc.finished.connect(lambda code, status, ph=phase: self._on_phase_finished(ph, code))
        self.proc.errorOccurred.connect(self._on_proc_error)
        self.proc.start()

    def _on_proc_output(self):
        if self.proc:
            data = bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
            self.append_log(data)

    def _on_proc_error(self, err):
        self.append_log(f"\n[process error: {err}]\n")

    def _on_phase_finished(self, phase, code):
        self.append_log(f"\n----- {phase} finished (exit {code}) -----\n")
        self.proc = None
        if code != 0:
            self.lbl_status.setText(f"{phase} failed (exit {code}).")
            self._end_run()
            QtWidgets.QMessageBox.critical(
                self, f"{phase} failed",
                f"{phase} exited with code {code}. See the log for details.")
            return
        self._start_next_phase()

    def _finish_run_then_ph3(self):
        if not self._run_ph3_after:
            self.lbl_status.setText("Done.")
            self._end_run()
            return
        returns_csv = self._returns_csv_path()
        if not os.path.exists(returns_csv):
            self.lbl_status.setText("Done (no returns.csv for PPI).")
            self._end_run()
            QtWidgets.QMessageBox.warning(
                self, "No PPI data",
                f"Phase 3 needs returns.csv but it was not found:\n{returns_csv}")
            return
        self.lbl_status.setText("Launching PPI...")
        self._end_run()
        if self._embed_ph3:
            self.load_ppi_embedded(returns_csv)
        else:
            self.launch_ph3_external()

    def _end_run(self):
        self.b_run.setEnabled(True)
        self.b_stop.setEnabled(False)

    def on_stop(self):
        if self.proc:
            self.proc.kill()
            self.append_log("\n[stopped by user]\n")
        self.phase_queue = []
        self._run_ph3_after = False
        self.lbl_status.setText("Stopped.")
        self._end_run()

    def _returns_csv_path(self):
        cfg = self._collect_config()
        out = cfg["files"]["output_folder"]
        out_abs = out if os.path.isabs(out) else os.path.join(self.project_dir, out)
        return os.path.join(out_abs, cfg["files"].get("output_returns", "returns.csv"))

    def _az_scan_rate(self):
        cfg = self._collect_config()
        block = cfg["ph1_settings"]["radar"]["antenna_az_block_size_deg"]
        stare = cfg["ph1_settings"]["radar"]["az_stare_time_us"] / 1e6
        return 360 / block * stare

    # ---- ph3: embedded ----------------------------------------------------- #

    def load_ppi_embedded(self, returns_csv):
        """Embed the tool's real PPI display, auto-load returns.csv and auto-play."""
        try:
            self._ensure_ph3_on_path()
            from gui.ppi_gui import Ui_ppi_gui
            from controllers.track_controller import TrackController
            from data.ppi_data_manager import PPIData
        except Exception as e:
            self.append_log(f"\n[embedded PPI unavailable: {e}; opening external window]\n")
            self.launch_ph3_external()
            return

        try:
            # tear down any previous embed
            if self.ppi_window is not None:
                self.ppi_window.setParent(None)
                self.ppi_window = None
                self.ppi_tc = None

            az_scan_rate = self._az_scan_rate()
            # Replicate the tool's own MainController pattern: the window must
            # subclass both QMainWindow and Ui_ppi_gui so setupUi binds the
            # widgets (pb_load_scenario, widget_ppi_plot, ...) onto the window.
            Embedded = type("EmbeddedPPI", (QtWidgets.QMainWindow, Ui_ppi_gui), {})
            win = Embedded()
            win.setupUi(win)
            tc = TrackController(win, az_scan_rate)

            data = PPIData()
            data.file = returns_csv
            data.import_data()
            tc.ppi_data = data

            win.le_selected_file.setText(returns_csv)
            try:
                win.le_scenario_length.setText(str(round(data.timestamp_array[-1], 2)))
                win.le_az_resolution.setText(str(round(data.azimuth_step_size, 2)))
                win.le_range_bin_size.setText(str(round(data.range_bin_size, 2)))
                win.le_max_range.setText(str(round(data.max_range, 2)))
            except Exception:
                pass
            tc.reset_ppi_display()

            self.ppi_window = win
            self.ppi_tc = tc

            # swap placeholder for the real display
            self.ppi_placeholder.hide()
            self.ppi_layout.insertWidget(0, win, 1)
            self.tabs.setCurrentWidget(self.ppi_tab)
            self.append_log(f"\n[PPI loaded from {returns_csv}]\n")

            # auto-play shortly after it is shown
            QtCore.QTimer.singleShot(300, tc.play_scenario)
        except Exception as e:
            self.append_log(f"\n[embedded PPI failed: {e}; opening external window]\n")
            self.launch_ph3_external()

    def _ensure_ph3_on_path(self):
        ph3 = os.path.join(self.project_dir, "ph3_ppi_display")
        if ph3 not in sys.path:
            sys.path.insert(0, ph3)

    def on_load_returns_manual(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load returns.csv", self.project_dir, "CSV (*.csv)")
        if path:
            self.load_ppi_embedded(path)

    # ---- ph3: external window ---------------------------------------------- #

    def launch_ph3_external(self):
        run_py = os.path.join(self.project_dir, "run.py")
        if not os.path.exists(run_py):
            QtWidgets.QMessageBox.critical(self, "run.py not found", self.project_dir)
            return
        # make sure a config exists for ph3 (it reads az params from it)
        if not os.path.exists(self.working_cfg_path):
            with open(self.working_cfg_path, "w", encoding="utf-8") as fh:
                json.dump(self._collect_config(), fh, indent=4)
        p = QProcess(self)
        p.setProgram(sys.executable)
        p.setArguments(["run.py", "ph3", "--config", self.working_cfg_path])
        p.setWorkingDirectory(self.project_dir)
        p.start()
        self._ext_ph3 = p  # keep a reference
        self.append_log("\n[opened external PPI window via run.py ph3]\n")


def main():
    # project dir defaults to this script's location (expected to be the tool root)
    project_dir = os.path.dirname(os.path.abspath(__file__))
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    gui = PpiSimGui(project_dir)
    gui.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
