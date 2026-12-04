#!/usr/bin/env python3.13
"""Render SPI report templates (HTML -> browser Print to PDF).

One renderer, many templates. Generator modules own SQL/transform logic.
WebSPI imports render_html(kind, scope, rev); CLI uses the same function.

Usage:
  python3.13 render_report.py --kind instrument_list --unit-num 2500 --out out.html
  python3.13 render_report.py --kind instrument_datasheet --data rows.json --tag 2500-PT-0001
  python3.13 render_report.py --kind instrument_index --data rows.json --limit 10 --out preview.html
"""
from __future__ import annotations

import argparse
import ast
import html
import importlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import instrument_list_report as ilr  # noqa: E402
from scope import normalize_scope, scope_label, scope_units  # noqa: E402

# Milestone tracking - uses SPI's native CHANGES_LOG
try:
    import spi_client as sc
except Exception:
    sc = None

TPL_DIR = HERE / "templates"
OUT_DIR = Path("/root/.hermes/cache/scratch/WebSPI/exports")

# Admin-editable overlay: <template>.overlay.json. Values map to CSS custom
# properties so a config edit needs no template edit. Missing file = no-op.
OV_CSS_MAP = {
    "line.outer": "--rule-outer", "line.inner": "--rule-inner", "line.focus": "--rule-focus",
    "font.cell": "--cell-font", "font.header": "--hdr-font", "font.titleblock": "--title-font",
    "layout.sheet_margin_left": "--sheet-ml", "layout.sheet_margin_right": "--sheet-mr", "layout.loop_gap": "--gap-loop",
    "layout.header_row_h": "--hdr-h", "layout.header1_h": "--hdr1-h", "layout.title_row_h": "--title-h",
    "line.inner_header": "--rule-inner-hdr", "line.inner_data": "--rule-inner-data",
}


def overlay_path(kind: str) -> Path:
    return TPL_DIR / (Path(REPORTS[kind]["template"]).stem + ".overlay.json")


def load_overlay(kind: str) -> dict:
    p = overlay_path(kind)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def overlay_css(ov: dict) -> str:
    decl = []
    for key, var in OV_CSS_MAP.items():
        group, leaf = key.split(".")
        val = (ov.get(group) or {}).get(leaf)
        if val is not None:
            decl.append(f"{var}: {val};")
    orient = ov.get("orient") or {}
    for key in ("status", "calibration"):
        val = orient.get(key)
        if val is not None:
            decl.append(f"--rot-{key}: " + ("vertical-rl" if val == "vertical" else "horizontal-tb") + ";")
    return (":root{" + "".join(decl) + "}") if decl else ""

# Adding a report = one row here + one template. No per-report renderer.
REPORTS = {
    "rats": {
        "module": "rats_report", "template": "rats.html",
        "label": "RATS", "icon": "k_doc",
        "allowed_filters": ["unit_num", "area", "loop_id", "tag_id"],
    },
    "instrument_index": {
        "module": "instrument_list_report", "template": "instrument_index.html",
        "label": "Instrument Index", "icon": "k_doc",
        "allowed_filters": ["unit_num", "area", "loop_id", "tag_id", "dwg_type_id", "model", "system"],
    },
    "instrument_list": {
        "module": "instrument_list_report", "template": "instrument_list.html",
        "label": "Instrument List", "icon": "k_doc",
        "allowed_filters": ["unit_num", "area", "loop_id", "tag_id", "dwg_type_id", "model", "system"],
    },
    "io_list": {
        "module": "io_list_report", "template": "io_list.html",
        "label": "I/O List", "icon": "k_doc",
        "allowed_filters": ["unit_num", "area", "loop_id", "tag_id", "dwg_type_id", "model"],
    },
    "cable_schedule": {
        "module": "cable_schedule_report", "template": "cable_schedule.html",
        "label": "Cable Schedule", "icon": "k_doc",
        "allowed_filters": ["unit_num", "area"],
    },
    "instrument_datasheet": {
        "module": "instrument_ds_report", "template": "instrument_datasheet.html",
        "label": "Instrument DS 215-MOV", "icon": "k_doc",
        "allowed_filters": ["tag", "tag_id", "unit_num", "spec_form_id"],
    },
    "instrument_datasheet_302": {
        "module": "instrument_ds_302_report", "template": "instrument_datasheet_302.html",
        "label": "Instrument DS 302-DP Flow Tx", "icon": "k_doc",
        "allowed_filters": ["tag", "tag_id", "unit_num", "spec_form_id"],
    },
}


# EDE write-back whitelist. Only direct string/number columns; ID-backed or
# computed fields stay read-only until a lookup resolver exists for them.
EDE_WRITABLE = {
    # tag/CMPNT_NAME is deliberately absent: TR_U_COMPONENT calls P_RENAME_TAG
    # and that cascade is not available through the report EDE save path.
    "service": ("COMPONENT", "CMPNT_SERV"),
    "remark": ("COMPONENT", "REMARK1"),
    "facility": ("COMPONENT", "REMARK5"),
    "power": ("COMPONENT", "SPEC_CMPNT_POWER_SUPPLY"),
    "uom": ("COMPONENT", "CALIB_RANGE_UOM_MAX"),
    "rng_min": ("COMPONENT", "CALIB_RANGE_MIN"),
    "rng_max": ("COMPONENT", "CALIB_RANGE_MAX"),
    "rev": ("UDF_COMPONENT", "UDF_C35"),
    "parent_tag": ("UDF_COMPONENT", "UDF_C01"),
    "saf_rel": ("UDF_COMPONENT", "UDF_C07"),
    "esd_psd": ("UDF_COMPONENT", "UDF_C08"),
    "interlock": ("UDF_COMPONENT", "UDF_C95"),
    "vlv_type": ("UDF_COMPONENT", "UDF_C09"),
    "line_mon": ("UDF_COMPONENT", "UDF_C05"),
    "spd_field": ("UDF_COMPONENT", "UDF_C03"),
    "spd_sys": ("UDF_COMPONENT", "UDF_C04"),
}
# Join-derived cells: label shown, FK saved. Default SQL keeps :cid = CMPNT_ID.
EDE_LOOKUP_SQL = {
    "status": "UPDATE <DOMAIN>.COMPONENT SET CMPNT_HANDLE_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "loop_no": "UPDATE <DOMAIN>.COMPONENT SET LOOP_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "loop_type": "UPDATE <DOMAIN>.LOOP SET LOOP_FUNC_ID=:val WHERE LOOP_ID=(SELECT LOOP_ID FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID=:cid)",
    "loop_typ": "UPDATE <DOMAIN>.LOOP SET LOOP_TYPE_ID=:val WHERE LOOP_ID=(SELECT LOOP_ID FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID=:cid)",
    "instr_type": "UPDATE <DOMAIN>.COMPONENT SET CMPNT_FUNC_TYPE_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "tag_loc": "UPDATE <DOMAIN>.COMPONENT SET CMPNT_LOC_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "signal": "UPDATE <DOMAIN>.COMPONENT SET SIGNAL_TYPE_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "io_type": "UPDATE <DOMAIN>.COMPONENT SET CMPNT_SYS_IO_TYPE_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "sys_dest": "UPDATE <DOMAIN>.COMPONENT SET UDT_SUPPORT_ID1=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "io_loc": "UPDATE <DOMAIN>.COMPONENT SET UDT_SUPPORT_ID2=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "pid": "UPDATE <DOMAIN>.COMPONENT SET DWG_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "equip": "UPDATE <DOMAIN>.COMPONENT SET EQUIP_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "line": "UPDATE <DOMAIN>.COMPONENT SET LINE_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "failure_act": "UPDATE <DOMAIN>.CONTROL_VALVE SET PD_FAILURE_ACTION=:val WHERE CMPNT_ID=:cid",
    "protect": "UPDATE <DOMAIN>.COMPONENT SET CMPNT_IS_CIRCUITE_TYPE_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    # UDF_C95 holds interlock no in its first 22 chars; keep the trailing data.
    "interlock": "UPDATE <DOMAIN>.UDF_COMPONENT SET UDF_C95=:val + COALESCE(SUBSTRING(UDF_C95,23,8000),'') WHERE CMPNT_ID=:cid",
    "certif": "UPDATE <DOMAIN>.COMPONENT SET CMPNT_CERTIF_ID=:val, CHG_STATUS='M' WHERE CMPNT_ID=:cid",
    "uom": ("UPDATE <DOMAIN>.COMPONENT SET "
            "CALIB_RANGE_UOM_MAX=CASE WHEN :val IS NULL THEN NULL ELSE LEFT(:val,CHARINDEX('|',:val+'|')-1) END, "
            "CALIB_RANGE_UOM_MIN=CASE WHEN :val IS NULL THEN NULL ELSE LEFT(:val,CHARINDEX('|',:val+'|')-1) END, "
            "CALIB_RANGE_UFLG_MAX=CASE WHEN :val IS NULL THEN NULL ELSE SUBSTRING(:val,CHARINDEX('|',:val)+1,1) END, "
            "CALIB_RANGE_UFLG_MIN=CASE WHEN :val IS NULL THEN NULL ELSE SUBSTRING(:val,CHARINDEX('|',:val)+1,1) END, "
            "INST_RANGE_UOM_MAX=CASE WHEN :val IS NULL THEN NULL ELSE LEFT(:val,CHARINDEX('|',:val+'|')-1) END, "
            "INST_RANGE_UOM_MIN=CASE WHEN :val IS NULL THEN NULL ELSE LEFT(:val,CHARINDEX('|',:val+'|')-1) END, "
            "INST_RANGE_UFLG_MAX=CASE WHEN :val IS NULL THEN NULL ELSE SUBSTRING(:val,CHARINDEX('|',:val)+1,1) END, "
            "INST_RANGE_UFLG_MIN=CASE WHEN :val IS NULL THEN NULL ELSE SUBSTRING(:val,CHARINDEX('|',:val)+1,1) END, "
            "CHG_STATUS='M' WHERE CMPNT_ID=:cid"),
}
EDE_EDITABLE = set(EDE_WRITABLE) | set(EDE_LOOKUP_SQL) | {"vlv_type"}
LOOKUP_FIELDS = {
    "uom": "uom",
    "status": "handle",
    "loop_no": "loop",
    "loop_type": "loop_func",
    "loop_typ": "loop_type",
    "instr_type": "instr_type",
    "tag_loc": "tag_loc",
    "signal": "signal",
    "io_type": "io_type",
    "sys_dest": "sys_dest",
    "io_loc": "io_loc",
    "pid": "dwg",
    "equip": "equip",
    "line": "line",
    "failure_act": "failure_act",
    "protect": "protect",
    "certif": "certif",
    "vlv_type": "vlv_type",
}

# Default 3-level grid matching the captured Instrument List. h/d are the three
# header/data subrows; dspan=3 means one cell spans all three data subrows.
GRID_DEF = [
    ("status", ["STATUS", "", "REV."], ["status", "", "rev"], "c-st rot rot-status", 1, [2,0,1], [2,0,1]),
    ("loop", ["LOOP<br>NO.", "LOOP<br>TYPE", "LOOP<br>TYP."], ["loop_no", "loop_type", "loop_typ"], "lc", 1, [1,1,1], [1,1,1]),
    ("tag", ["TAG<br>NUMBER", "", ""], ["tag", "", ""], "c-tag", 3, [3,0,0], [3,0,0]),
    ("parent", ["PARENT<br>TAG", "", ""], ["parent_tag", "", ""], "c-parent", 3, [3,0,0], [3,0,0]),
    ("service", ["SERVICE<br>DESCRIPTION", "", ""], ["service", "", ""], "c-svc", 3, [3,0,0], [3,0,0]),
    ("instr", ["INSTRUMENT<br>TYPE<br>DESCRIPTION", "", ""], ["instr_type", "", ""], "c-ins", 3, [3,0,0], [3,0,0]),
    ("loc", ["TAG<br>LOCATION", "SIGNAL<br>TYPE", "SYS.<br>POWER"], ["tag_loc", "signal", "power"], "loc", 1, [1,1,1], [1,1,1]),
    ("sys", ["SYS.<br>DEST.", "I/O<br>TYPE", "I/O<br>LOC."], ["sys_dest", "io_type", "io_loc"], "c-sd", 1, [1,1,1], [1,1,1]),
    ("pid", ["P&ID<br>NUMBER", "FACILITY<br>AREA CODE", ""], ["pid", "facility", ""], "c-pid", 1, [1,2,0], [1,2,0]),
    ("equip", ["EQUIP.<br>NO.", "LINE<br>NUMBER", ""], ["equip", "line", ""], "ctr", 1, [1,2,0], [1,2,0]),
    ("calib_h", ["CALIBRATION", "", ""], ["", "", ""], "ctr rot rot-calib", 3, [3,0,0], [3,0,0]),
    ("rng", ["RNG<br>MIN", "RNG<br>MAX", "UOM"], ["rng_min", "rng_max", "uom"], "ctr", 1, [1,1,1], [1,1,1]),
    ("saf", ["SAF. REL.<br>DEV.", "ESD /<br>PSD", "INTERLOCK<br>NO."], ["saf_rel", "esd_psd", "interlock"], "ctr", 1, [1,1,1], [1,1,1]),
    ("vlv", ["VLV<br>TYPE", "FAILURE<br>ACT.", ""], ["vlv_type", "failure_act", ""], "ctr", 1, [1,2,0], [1,2,0]),
    ("line_mon", ["LINE<br>MON.", "PROTECT.<br>TYPE", ""], ["line_mon", "protect", ""], "ctr", 1, [1,2,0], [1,2,0]),
    ("spd", ["SPD<br>FIELD", "SPD<br>SYS.", ""], ["spd_field", "spd_sys", ""], "ctr", 1, [1,2,0], [1,2,0]),
    ("remark", ["REMARK", "", ""], ["remark", "", ""], "c-remark", 3, [3,0,0], [3,0,0]),
]


def _default_align(cls: str) -> str:
    left = {"lc", "c-tag", "c-parent", "c-svc", "c-ins", "c-pid", "c-fac", "c-remark"}
    return "left" if left.intersection(str(cls or "").split()) else "center"


def default_grid(ov: dict) -> list[dict]:
    widths = ov.get("columns") or [2.88, 4.16, 6.31, 6.31, 10.79, 11.99, 4.0,
                                   5.28, 9.43, 9.43, 1.04, 3.92, 5.76, 3.84, 4.0, 3.92, 6.95]
    out = []
    for i, (key, h, d, cls, dspan, hr, dr) in enumerate(GRID_DEF):
        out.append({"key": key, "w": widths[i] if i < len(widths) else 5.0,
                    "h": h, "d": d, "cls": cls, "dspan": dspan, "hrs": hr,
                    "drs": dr, "hcs": [1, 1, 1], "dcs": [1, 1, 1], "hidden": False,
                    "wrap": "c-remark" in cls,
                    "align": _default_align(cls), "valign": "middle"})
    return out


def _safe_header(text: str) -> str:
    # Admin-supplied header; allow only <br> as markup.
    return re.sub(r"&lt;br\s*/?&gt;", "<br>", html.escape(str(text or ""), quote=False))


def build_grid_model(ov: dict, rows, loop_row=None) -> tuple[list[dict], list[list[dict]], list[list[dict]]]:
    grid = ov.get("grid") or default_grid(ov)
    row0 = rows[0] if isinstance(rows, (list, tuple)) else rows
    lrow = loop_row or row0
    visible = [c for c in grid if not c.get("hidden")]
    fields = ov.get("fields") or {}

    head = [[], [], []]
    hcov = [[False] * len(visible) for _ in range(3)]
    layout = ov.get("layout") or {}
    try:
        h1cols = int(layout.get("header1_cols") or 0)
    except (TypeError, ValueError):
        h1cols = 0
    h1w = [float(x) for x in (layout.get("header1_widths") or [])
           if isinstance(x, (int, float))]
    ncol = len(visible)
    group_sizes = []
    gstart = []
    gidx = []
    if h1cols and ncol:
        base, rem = divmod(ncol, h1cols)
        acc = 0
        for gi in range(h1cols):
            sz = base + (1 if gi < rem else 0)
            group_sizes.append(sz)
            gstart.append(acc)
            gidx.extend([gi] * sz)
            for cc in range(acc + 1, acc + sz):
                hcov[0][cc] = True
            acc += sz
    else:
        group_sizes = [1] * ncol
        gstart = list(range(ncol))
        gidx = list(range(ncol))
    for ci, c in enumerate(visible):
        h = [str(x or "") for x in (c.get("h") or ["", "", ""])]
        h = (h + ["", "", ""])[:3]
        cls = str(c.get("cls") or "")
        hrs = c.get("hrs") or [1, 1, 1]
        hcs = c.get("hcs") or [1, 1, 1]
        for i in range(3):
            if hcov[i][ci] or not h[i]:
                continue
            rs = int(hrs[i]) if i < len(hrs) else 1
            if rs <= 0:
                continue
            cs = int(hcs[i]) if i < len(hcs) else 1
            cs = max(1, min(cs, len(visible) - ci))
            gi = gidx[ci] if ci < len(gidx) else ci
            if i == 0 and group_sizes and gi < len(group_sizes) and ci == gstart[gi]:
                cs = max(cs, group_sizes[gi])
            for rr in range(i, min(3, i + rs)):
                for cc in range(ci, ci + cs):
                    hcov[rr][cc] = True
            h1width = 0
            if i == 0 and h1w and gi < len(h1w):
                h1width = round(float(h1w[gi]), 2)
            head[i].append({"text": _safe_header(h[i]), "rs": rs, "cs": cs,
                            "cls": cls, "w": h1width})

    def cell_value(key: str) -> str:
        src = lrow if key in ("loop_no", "loop_type", "loop_typ") else row0
        if key == "uom" and not fields.get("uom"):
            v = (src.get(fields.get("calib", "calib"))
                 or src.get("uom") or src.get("calib_range_uom_max"))
        else:
            v = src.get(fields.get(key, key))
        s = "" if v is None else str(v).strip()
        return "-" if not s else html.escape(s, quote=False)

    def cell_fk(key: str) -> str:
        src = lrow if key in ("loop_no", "loop_type", "loop_typ") else row0
        v = (src.get("_fks") or {}).get(key)
        return "" if v is None else html.escape(str(v).strip(), quote=True)

    data = [[], [], []]
    dcov = [[False] * len(visible) for _ in range(3)]
    for ci, c in enumerate(visible):
        d = [str(x or "") for x in (c.get("d") or ["", "", ""])]
        d = (d + ["", ""])[:3]
        cls = str(c.get("cls") or "")
        dspan = int(c.get("dspan") or 1)
        drs = c.get("drs") or ([dspan, 0, 0] if dspan > 1 else [1, 1, 1])
        drs = list(drs) + [1] * (3 - len(drs))
        dcs = c.get("dcs") or [1, 1, 1]
        covered = [False, False, False]
        for j in range(3):
            rs = drs[j] if j < len(drs) else 1
            if rs > 1:
                for k in range(j + 1, min(3, j + rs)):
                    covered[k] = True
        for sub in range(3):
            if covered[sub] or dcov[sub][ci]:
                continue
            k = d[sub]
            rs = drs[sub] if drs[sub] and drs[sub] > 0 else 1
            cs = int(dcs[sub]) if sub < len(dcs) else 1
            cs = max(1, min(cs, len(visible) - ci))
            for rr in range(sub, min(3, sub + rs)):
                for cc in range(ci, ci + cs):
                    dcov[rr][cc] = True
            txt = cell_value(k) if k else ""
            lookup = LOOKUP_FIELDS.get(k)
            wrap = bool(c.get("wrap", "c-remark" in cls))
            data[sub].append({
                "cls": "blank" if not k else cls,
                "rs": rs, "cs": cs,
                "field": k, "lookup": lookup or "",
                "text": txt, "raw": "" if not k else html.unescape(txt),
                "fk": cell_fk(k) if lookup else "",
                "w": 1 if (k in EDE_EDITABLE
                       and (ov.get("report") or {}).get("module") != "rats_report") else 0, "wrap": wrap,
                "align": c.get("align") or _default_align(cls),
                "valign": c.get("valign") or "middle",
            })
    return visible, head, data


def kind_for_label(label: str) -> str | None:
    needle = (label or "").strip().lower()
    for key, spec in REPORTS.items():
        if spec["label"].lower() == needle:
            return key
    return None


def rev_of(rows: list[dict]) -> str:
    revs = sorted({str(r.get("rev")) for r in rows if r.get("rev")})
    return max(revs) if revs else "-"


# Blank-template preview: SQL-shaped sample rows, transformed by the normal
# report pipeline so the grid, lookups and line work are identical to real output.
SAMPLE_ROWS = [
    {"unit_num": "018", "cmpnt_id": 990001, "udf_c35": "B06",
     "cmpnt_handle_name": "ALARM", "loop_name": "018-FT-001", "loop_func_name": "FLOW",
     "loop_type_name": "STD", "cmpnt_name": "FT-01801", "udf_c01": "-",
     "cmpnt_serv": "CRUDE OIL FLOW", "cmpnt_func_type_desc": "FLOW TRANSMITTER",
     "cmpnt_loc_name": "DECK A", "sys_dest": "BPCS", "signal_type_name": "4-20 mA",
     "cmpnt_sys_io_type_name": "AI", "spec_cmpnt_power_supply": "24 VDC", "io_loc": "JB-018-01",
     "dwg_name": "018-PI-001", "remark5": "A", "equip_name": "V-01801", "line_num": "018-FL-001",
     "calib_range_min": 0, "calib_range_max": 100, "calib_range_uom_max": "m3/h",
     "calib_range_uflg_max": "D", "udf_c95": "US-01801-CAUSE", "udf_c07": "5",
     "udf_c08": "ESD", "udf_c09": "BALL", "cmpnt_is_circuite_type_id": 0,
     "pd_failure_action": "FAIL CLOSE", "udf_c05": "YES", "is_calc_type_desc": "Ex d",
     "udf_c03": "SPD-01", "udf_c04": "SPD-SYS-01", "cmpnt_certif_name": "SIL 2",
     "remark1": "CONTOH"},
    {"unit_num": "018", "cmpnt_id": 990002, "udf_c35": "B06",
     "cmpnt_handle_name": "NORMAL", "loop_name": "018-PT-002", "loop_func_name": "PRESSURE",
     "loop_type_name": "STD", "cmpnt_name": "PT-01802", "udf_c01": "-",
     "cmpnt_serv": "SEPARATOR PRESSURE", "cmpnt_func_type_desc": "PRESSURE TRANSMITTER",
     "cmpnt_loc_name": "DECK B", "sys_dest": "SIS", "signal_type_name": "4-20 mA HART",
     "cmpnt_sys_io_type_name": "AI", "spec_cmpnt_power_supply": "24 VDC", "io_loc": "JB-018-02",
     "dwg_name": "018-PI-002", "remark5": "B", "equip_name": "S-01802", "line_num": "-",
     "calib_range_min": 0, "calib_range_max": 10, "calib_range_uom_max": "bar",
     "calib_range_uflg_max": "G", "udf_c95": "US-01802-CAUSE", "udf_c07": "3",
     "udf_c08": "PSD", "udf_c09": "GLOBE", "cmpnt_is_circuite_type_id": 1,
     "pd_failure_action": "FAIL OPEN", "udf_c05": "NO", "is_calc_type_desc": "Ex i",
     "udf_c03": "SPD-02", "udf_c04": "SPD-SYS-02", "cmpnt_certif_name": "SIL 3",
     "remark1": "CONTOH"},
    {"unit_num": "018", "cmpnt_id": 990003, "udf_c35": "B06",
     "cmpnt_handle_name": "ALARM", "loop_name": "018-LT-003", "loop_func_name": "LEVEL",
     "loop_type_name": "DP", "cmpnt_name": "LT-01803", "udf_c01": "-",
     "cmpnt_serv": "SUMP LEVEL", "cmpnt_func_type_desc": "DP LEVEL TRANSMITTER",
     "cmpnt_loc_name": "DECK C", "sys_dest": "BPCS", "signal_type_name": "4-20 mA",
     "cmpnt_sys_io_type_name": "AI", "spec_cmpnt_power_supply": "24 VDC", "io_loc": "JB-018-03",
     "dwg_name": "018-PI-003", "remark5": "C", "equip_name": "D-01803", "line_num": "-",
     "calib_range_min": 0, "calib_range_max": 2500, "calib_range_uom_max": "mmH2O",
     "calib_range_uflg_max": "D", "udf_c95": "-", "udf_c07": "-",
     "udf_c08": "-", "udf_c09": "-", "cmpnt_is_circuite_type_id": 0,
     "pd_failure_action": "-", "udf_c05": "NO", "is_calc_type_desc": "Ex d",
     "udf_c03": "-", "udf_c04": "-", "cmpnt_certif_name": "-",
     "remark1": "CONTOH"},
]

# Fill one A3 sheet: same SQL-shaped fields, varied tags/services/ranges.
_SAMPLE_MORE = [
 ("FT-01804","GAS LIFT FLOW","FLOW TRANSMITTER","DECK A","4-20 mA","BPCS","Sm3/h","D",0,5000,"US-01804-CAUSE","FAIL CLOSE","SIL 1"),
 ("FT-01805","FUEL GAS FLOW","FLOW TRANSMITTER","DECK B","4-20 mA HART","BPCS","Sm3/h","D",0,1200,"-","FAIL CLOSE","-"),
 ("FT-01806","WATER INJECTION FLOW","FLOW TRANSMITTER","DECK C","4-20 mA","BPCS","m3/h","D",0,80,"UC-01806-CONTROL","FAIL CLOSE","-"),
 ("FT-01807","CONDENSATE FLOW","FLOW TRANSMITTER","DECK A","Profibus PA","BPCS","t/h","D",0,25,"-","FAIL OPEN","-"),
 ("FT-01808","FLARE GAS FLOW","FLOW TRANSMITTER","DECK D","4-20 mA","FGS","Sm3/h","D",0,9000,"US-01808-CAUSE","FAIL OPEN","SIL 2"),
 ("FT-01809","HP STEAM FLOW","FLOW TRANSMITTER","DECK B","4-20 mA HART","BPCS","t/h","D",0,40,"-","FAIL CLOSE","-"),
 ("FT-01810","LP STEAM FLOW","FLOW TRANSMITTER","DECK C","4-20 mA","BPCS","t/h","D",0,15,"-","FAIL CLOSE","-"),
 ("LT-01811","SEPARATOR LEVEL","DP LEVEL TRANSMITTER","DECK A","4-20 mA","BPCS","mmH2O","D",0,1800,"US-01811-CAUSE","FAIL OPEN","SIL 2"),
 ("LT-01812","SUMP LEVEL","DP LEVEL TRANSMITTER","DECK C","4-20 mA","BPCS","mmH2O","D",0,2500,"-","FAIL OPEN","-"),
 ("LT-01813","SCRUBBER LEVEL","RADAR LEVEL TRANSMITTER","DECK B","4-20 mA HART","BPCS","mm","D",0,3000,"UC-01813-CONTROL","FAIL CLOSE","-"),
 ("LT-01814","STABILIZER LEVEL","DP LEVEL TRANSMITTER","DECK A","4-20 mA","SIS","mmH2O","D",0,2200,"US-01814-CAUSE","FAIL CLOSE","SIL 3"),
 ("LT-01815","REBOILER LEVEL","GUIDED WAVE RADAR","DECK D","Profibus PA","BPCS","mm","D",0,1600,"-","FAIL OPEN","-"),
 ("LT-01816","INLET MANIFOLD LEVEL","DP LEVEL TRANSMITTER","DECK C","4-20 mA HART","BPCS","mmH2O","D",0,2000,"-","FAIL OPEN","-"),
 ("PT-01817","INLET MANIFOLD PRESSURE","PRESSURE TRANSMITTER","DECK A","4-20 mA HART","BPCS","bar","G",0,20,"US-01817-CAUSE","FAIL CLOSE","SIL 2"),
 ("PT-01818","SEPARATOR PRESSURE","PRESSURE TRANSMITTER","DECK B","4-20 mA","SIS","barg","G",0,16,"US-01818-CAUSE","FAIL OPEN","SIL 3"),
 ("PT-01819","COMPRESSOR DISCHARGE PRESSURE","PRESSURE TRANSMITTER","DECK C","4-20 mA HART","BPCS","bar","G",0,40,"-","FAIL CLOSE","-"),
 ("PT-01820","FLARE KO DRUM PRESSURE","PRESSURE TRANSMITTER","DECK D","4-20 mA","FGS","mbar","G",0,500,"US-01820-CAUSE","FAIL OPEN","SIL 1"),
 ("PT-01821","FUEL GAS PRESSURE","PRESSURE TRANSMITTER","DECK B","4-20 mA","BPCS","psig","G",0,150,"-","FAIL CLOSE","-"),
 ("PT-01822","VACUUM SYSTEM PRESSURE","ABSOLUTE PRESSURE TRANSMITTER","DECK A","4-20 mA HART","BPCS","bara","A",0,1.5,"UC-01822-CONTROL","FAIL OPEN","-"),
 ("TT-01823","SEPARATOR TEMPERATURE","TEMPERATURE TRANSMITTER","DECK A","4-20 mA","BPCS","degC","D",0,120,"US-01823-CAUSE","FAIL OPEN","SIL 1"),
 ("TT-01824","HEATER OUTLET TEMPERATURE","TEMPERATURE TRANSMITTER","DECK B","4-20 mA HART","BPCS","degC","D",0,180,"-","FAIL CLOSE","-"),
 ("TT-01825","GAS COOLER TEMPERATURE","TEMPERATURE TRANSMITTER","DECK C","Profibus PA","BPCS","degC","D",0,90,"-","FAIL OPEN","-"),
 ("TT-01826","BEARING TEMPERATURE","RTD TEMPERATURE TRANSMITTER","DECK D","4-20 mA","SIS","degC","D",0,100,"US-01826-CAUSE","FAIL OPEN","SIL 2"),
 ("TT-01827","AMBIENT TEMPERATURE","TEMPERATURE TRANSMITTER","DECK A","4-20 mA","BPCS","degC","D",-20,60,"-","FAIL OPEN","-"),
 ("PDT-01828","FILTER DIFFERENTIAL PRESSURE","DP TRANSMITTER","DECK B","4-20 mA HART","BPCS","mbar","D",0,1000,"US-01828-CAUSE","FAIL CLOSE","SIL 1"),
 ("PDT-01829","STRAINER DIFFERENTIAL PRESSURE","DP TRANSMITTER","DECK C","4-20 mA","BPCS","mbar","D",0,800,"-","FAIL OPEN","-"),
 ("PDT-01830","COALESCER DIFFERENTIAL PRESSURE","DP TRANSMITTER","DECK A","4-20 mA","SIS","kPa","D",0,150,"US-01830-CAUSE","FAIL CLOSE","SIL 2"),
 ("PDT-01831","AIR FILTER DIFFERENTIAL PRESSURE","DP TRANSMITTER","DECK D","4-20 mA","BPCS","mmH2O","D",0,500,"-","FAIL OPEN","-"),
 ("AT-01832","H2S CONCENTRATION","H2S ANALYZER","DECK A","4-20 mA","FGS","ppm","D",0,100,"US-01832-CAUSE","FAIL OPEN","SIL 3"),
 ("AT-01833","OXYGEN CONCENTRATION","O2 ANALYZER","DECK B","4-20 mA HART","BPCS","%","D",0,25,"-","FAIL OPEN","-"),
 ("XV-01834","ESD VALVE POSITION","LIMIT SWITCH","DECK C","ON/OFF","SIS","-","D",0,1,"US-01834-CAUSE","FAIL CLOSE","SIL 3"),
]
def _func_of(tag):
    return {"FT":"FLOW","LT":"LEVEL","PT":"PRESSURE","TT":"TEMPERATURE",
            "PDT":"DIFF PRESSURE","AT":"ANALYZER","XV":"VALVE"}.get(tag.split("-")[0], "PROCESS")
for _i, (_tag,_serv,_desc,_loc,_sig,_dest,_uom,_flg,_mn,_mx,_ilk,_fail,_cert) in enumerate(_SAMPLE_MORE[:10], 4):
    _r = dict(SAMPLE_ROWS[(_i - 1) % 3])
    _r.update(cmpnt_id=990000 + _i, udf_c35="B06", cmpnt_name=_tag,
              loop_name="018-" + _tag.split("-")[0] + f"-{_i:03d}",
              loop_func_name=_func_of(_tag),
              loop_type_name="DP" if "LEVEL" in _serv.upper() or _tag.startswith("PDT") else "STD",
              udf_c01="-", cmpnt_serv=_serv, cmpnt_func_type_desc=_desc,
              cmpnt_loc_name=_loc, sys_dest=_dest, signal_type_name=_sig,
              cmpnt_sys_io_type_name="AI" if _sig != "ON/OFF" else "DI",
              spec_cmpnt_power_supply="24 VDC", io_loc=f"JB-018-{_i % 20:02d}",
              dwg_name=f"018-PI-{_i % 9 + 1:03d}", remark5=chr(65 + _i % 26),
              equip_name=f"V-018{_i:02d}", line_num=f"018-FL-{_i:03d}",
              calib_range_min=_mn, calib_range_max=_mx,
              calib_range_uom_max=_uom, calib_range_uflg_max=_flg,
              udf_c95=_ilk, udf_c07="5" if _ilk.startswith("US") else "-",
              udf_c08="ESD" if _ilk.startswith("US") else "-", udf_c09="-",
              pd_failure_action=_fail, udf_c05="NO", is_calc_type_desc="Ex d",
              udf_c03=f"SPD-{_i % 20:02d}", udf_c04=f"SPD-SYS-{_i % 20:02d}",
              cmpnt_certif_name=_cert, remark1="CONTOH")
    SAMPLE_ROWS.append(_r)
    for _sr in SAMPLE_ROWS:
        _sr.setdefault("REV_IO", "B06")
        _sr.setdefault("SIL_IO", "SIL 2")
        _sr.setdefault("SIL_NUM", "2")
        _sr.setdefault("INTERLOCK_NO", "US-0001")
        _sr.setdefault("SPD_FIELD", "ORF")
        _sr.setdefault("SPD_SYS", "BPCS")
        _sr.setdefault("IO_REMARK", "Io list sample")
        _sr.setdefault("OFF_SIGNAL_STATE_DESC", "0")
        _sr.setdefault("ON_SIGNAL_STATE_DESC", "1")
        _sr.setdefault("PARENT_TAG", "")
        _sr.setdefault("PANEL_MARSH_PANEL", "JB-01")
        _sr.setdefault("CHANNEL_CH", "CH 1")

_COMPUTED_NODES = (ast.Expression, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare,
                   ast.Call, ast.Name, ast.Load, ast.Constant, ast.Subscript,
                   ast.Tuple, ast.List, ast.Dict, ast.IfExp, ast.Attribute,
                   ast.keyword, ast.Slice, ast.And, ast.Or, ast.Not, ast.Eq, ast.NotEq,
                   ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
                   ast.Is, ast.IsNot, ast.Add, ast.Sub, ast.Mult, ast.Div,
                   ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd)
_COMPUTED_FUNCS = {"str": str, "int": int, "float": float, "len": len,
                   "abs": abs, "round": round, "bool": bool}
_COMPUTED_METHODS = {"get", "upper", "lower", "strip", "lstrip", "rstrip", "replace",
                     "split", "join", "startswith", "endswith", "zfill",
                     "format", "title", "capitalize", "rjust", "ljust"}


# ──────────────────────────────────────────────────────────────────────
# Milestone / Change Tracking (uses SPI native CHANGES_LOG)
# ──────────────────────────────────────────────────────────────────────

def _get_milestone(db_env, report_kind: str, unit_num: str) -> dict | None:
    """Fetch latest milestone for report_kind + unit_num."""
    if not sc:
        return None
    try:
        env = ilr.load_env()
        env.update(db_env or {})
        # Embed values directly (no param support in spi_query)
        rk = report_kind.replace("'", "''")
        un = unit_num.replace("'", "''")
        rows = sc.spi_query(f"""
            SELECT TOP 1 milestone_seq, milestone_rev, changes_log_seq, issued_at, issued_by, package_doc_id, notes
            FROM TLNG.WEBSPI_REPORT_MILESTONE
            WHERE report_kind = '{rk}' AND unit_num = '{un}'
            ORDER BY milestone_seq DESC
        """, env=env)
        if rows:
            r = rows[0]
            return {
                "seq": r[0], "rev": r[1], "changes_log_seq": r[2],
                "issued_at": r[3], "issued_by": r[4],
                "package_doc_id": r[5], "notes": r[6]
            }
    except Exception:
        pass
    return None


def _fetch_changes_since(db_env, report_kind: str, unit_num: str, cmpnt_id: int, baseline_seq: int) -> list[dict]:
    """Fetch CHANGES_LOG entries for this component since baseline_seq.
    Returns list of {table, column, old_value, new_value, datetime, seq}.
    """
    if not sc:
        return []
    changes = []
    try:
        env = ilr.load_env()
        env.update(db_env or {})
        # Tables that feed instrument_list / io_list reports
        target_tables = ('COMPONENT', 'UDF_COMPONENT', 'APPARATUS', 'WIRE_GROUP', 'WIRE_TERMINAL',
                         'PANEL_STRIP', 'PANEL', 'LOOP', 'LINE', 'EQUIPMENT', 'DRAWING',
                         'COMPONENT_HANDLE', 'COMPONENT_LOCATION', 'COMPONENT_FUNCTION_TYPE')
        table_list = ','.join(f"'{t}'" for t in target_tables)
        pk_val_pattern = f'%CMPNT_ID={cmpnt_id}%'
        sql = f"""
            SELECT TABLE_NAME, COL_NAME, OLD_VALUE, NEW_VALUE, DATE_TIME, SEQ_NUM
            FROM TLNG.CHANGES_LOG
            WHERE TABLE_NAME IN ({table_list})
              AND PK_LIST_COL_NAMES LIKE '%CMPNT_ID%'
              AND PK_LIST_COL_VALUES LIKE '{pk_val_pattern}'
              AND (DATE_TIME > (SELECT DATE_TIME FROM TLNG.CHANGES_LOG WHERE SEQ_NUM = {baseline_seq})
                   OR (DATE_TIME = (SELECT DATE_TIME FROM TLNG.CHANGES_LOG WHERE SEQ_NUM = {baseline_seq}) AND SEQ_NUM > {baseline_seq}))
            ORDER BY DATE_TIME, SEQ_NUM
        """
        rows = sc.spi_query(sql, env=env)
        for r in rows:
            changes.append({
                "table": r[0].strip() if r[0] else "",
                "column": r[1].strip() if r[1] else "",
                "old_value": r[2] if r[2] else "",
                "new_value": r[3] if r[3] else "",
                "datetime": r[4],
                "seq": r[5]
            })
    except Exception:
        pass
    return changes


def _build_auto_remark(changes: list[dict]) -> str:
    """Build first-to-last remark from changes list.
    Format: 'Field: old -> new; Field2: old -> new'
    """
    if not changes:
        return ""
    # Group by column, keep first old_value and last new_value
    first_old = {}
    last_new = {}
    for ch in changes:
        col = ch["column"]
        if col not in first_old and ch["old_value"]:
            first_old[col] = ch["old_value"]
        if ch["new_value"]:
            last_new[col] = ch["new_value"]
    parts = []
    for col in first_old:
        if col in last_new and first_old[col] != last_new[col]:
            parts.append(f"{col}: {first_old[col]} -> {last_new[col]}")
    return "; ".join(parts)


def _next_revision(current_rev: str) -> str:
    """Compute next numeric revision counter.
    Input: 'B02' or '3' or 'A01' -> Output: next number as string '3', '4', '2'
    We extract trailing digits, increment, return numeric string.
    """
    import re
    m = re.search(r'(\d+)$', current_rev or '')
    if m:
        return str(int(m.group(1)) + 1)
    return "1"


# ──────────────────────────────────────────────────────────────────────

def _eval_computed(expr, raw, tr):
    tree = ast.parse(str(expr), mode="eval")
    for n in ast.walk(tree):
        if not isinstance(n, _COMPUTED_NODES):
            raise ValueError("ekspresi tidak didukung")
        if isinstance(n, ast.Name) and (n.id.startswith("__") or n.id not in
                                        {"r", "t"} | set(_COMPUTED_FUNCS)):
            raise ValueError("nama tidak dikenal: " + n.id)
        if isinstance(n, ast.Attribute) and (n.attr.startswith("__") or
                                             n.attr not in _COMPUTED_METHODS):
            raise ValueError("method tidak dikenal: " + n.attr)
    return eval(compile(tree, "<computed>", "eval"),
                {"__builtins__": {}, **_COMPUTED_FUNCS}, {"r": raw, "t": tr})


def render_html(kind, scope=None, rev=None, schema=None, data=None,
                limit=0, tag=None, start_page=1, paper="A3", overlay=None,
                theme=None, blank=False, db_env=None) -> str:
    """Single entry point for CLI and WebSPI. Returns a complete HTML document."""
    if kind not in REPORTS:
        raise ValueError(f"report tidak dikenal: {kind}")
    spec = REPORTS[kind]
    norm = normalize_scope(scope, spec["allowed_filters"]) if scope else None
    db_env = db_env or ilr.load_env()
    ov = overlay if overlay is not None else load_overlay(kind)
    rev_cfg = ov.get("report") or {}
    if not rev and rev_cfg.get("rev"):
        rev = str(rev_cfg["rev"]).strip().upper()
    try:
        rmax = max(1, min(int(rev_cfg.get("revision_max", 5)), 99))
    except (TypeError, ValueError):
        rmax = 5

    blank_live = False
    if blank:
        mod = importlib.import_module(spec["module"])
        try:
            importlib.reload(mod)
        except Exception:
            pass
        benv = db_env
        bschema = schema if schema is not None else benv.get("SPI_DOMAIN", "")
        try:
            data = (mod.fetch_sql(ov["sql_report"], bschema, norm, env=benv, rev=rev, limit=13)
                    if ov.get("sql_report") else mod.fetch(None, bschema, norm, rev, 13, env=benv))
            blank_live = bool(data)
        except Exception:
            data = []
        if not data:
            data = list(SAMPLE_ROWS)  # DB unavailable/empty: synthetic fallback
    if data is not None:
        raw = data
        mod = importlib.import_module(spec["module"])
        try:
            importlib.reload(mod)
        except Exception:
            pass
        revisions = [f"B{i:02d}" for i in range(1, rmax + 1)]
    else:
        mod = importlib.import_module(spec["module"])
        try:
            importlib.reload(mod)
        except Exception:
            pass
        schema = schema if schema is not None else db_env.get("SPI_DOMAIN", "")
        try:
            revisions = mod.fetch_revisions(norm, db_env, schema, ov.get("sql_report"))
            db_revisions = bool(revisions)
        except Exception:
            revisions = []
            db_revisions = False
        if not revisions:
            revisions = [f"B{i:02d}" for i in range(1, rmax + 1)]
        if rev and rev not in revisions:
            revisions.append(rev)
        # Latest revision for this report/unit, never a global hardcoded ladder.
        # UCC B06 and TEP Z01 therefore select their own datasets by default.
        if not rev and db_revisions:
            rev = revisions[-1]
        raw = (mod.fetch_sql(ov["sql_report"], schema, norm, env=db_env, rev=rev)
               if ov.get("sql_report") else mod.fetch(None, schema, norm, rev, env=db_env))

        rows = [mod.transform(r) for r in raw]
        computed = ov.get("computed")
        if isinstance(computed, dict):
            for raw_row, tr in zip(raw, rows):
                for key, expr in computed.items():
                    if not isinstance(key, str) or not key.isidentifier():
                        continue
                    try:
                        tr[key] = _eval_computed(expr, raw_row, tr)
                    except Exception:
                        tr[key] = ""
    if tag:
        needle = str(tag).lower()
        rows = [r for r in rows if needle in str(r.get("tag") or "").lower()]
    if limit:
        rows = rows[:limit]

    env = Environment(
        loader=FileSystemLoader(TPL_DIR),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    if kind == "instrument_index":
        env.finalize = None  # PDF-style index keeps genuinely empty cells empty
    else:
        env.finalize = lambda v: (
            "-" if v is None or (isinstance(v, str) and not v.strip()) else v
        )
    env.filters["norm"] = lambda v: re.sub(r"\s+-\s*", "-", str(v or "")).strip() or "-"
    env.filters["cell"] = lambda v: Markup(html.escape("" if v is None else str(v).strip(), quote=False))
    # Values interpolated into CSS @page content strings must not break out of the quotes.
    env.filters["cssq"] = lambda v: (str(v or "").replace("\\", "\\\\").replace('"', '\\"')
                                    .replace("\n", " ").replace("\r", " "))

    row_units = sorted({str(r.get("unit_num") or "") for r in rows})
    unit_titles = {u: mod.title_for(u) for u in row_units}
    unit_docs = {u: mod.doc_no_for(u) for u in row_units}

    units = scope_units(norm)
    unit = units[0] if units else None

    # ──────────────────────────────────────────────────────────────
    # Milestone-based auto_rev / auto_remark for instrument_list
    # ──────────────────────────────────────────────────────────────
    milestone = _get_milestone(db_env, kind, unit) if unit else None
    if milestone and kind in ("instrument_list", "instrument_index", "io_list"):
        baseline_seq = milestone["changes_log_seq"]
        current_rev = milestone["rev"]
        next_rev = _next_revision(current_rev)
        # Pre-compute for all rows
        cmpnt_ids = [r.get("CMPNT_ID") or r.get("cmpnt_id") for r in raw]
        for raw_row, tr, cid in zip(raw, rows, cmpnt_ids):
            if cid:
                changes = _fetch_changes_since(db_env, kind, unit, int(cid), baseline_seq)
                tr["auto_remark"] = _build_auto_remark(changes)
                tr["auto_rev"] = next_rev if changes else ""
            else:
                tr["auto_remark"] = ""
                tr["auto_rev"] = ""
    else:
        # No milestone yet: empty auto fields
        for tr in rows:
            tr["auto_remark"] = ""
            tr["auto_rev"] = ""

    scope_bits = []
    if units:
        scope_bits.append("Unit " + "/".join(units))
    areas = []
    for _f in norm.get("filters", []):
        if _f["f"] == "area":
            areas.extend(str(v) for v in _f["v"] if str(v).strip())
    if areas:
        scope_bits.append("Area " + "/".join(dict.fromkeys(areas)))
    models = []
    for _f in norm.get("filters", []):
        if _f["f"] == "model":
            models.extend(str(v) for v in _f["v"] if str(v).strip())
    if models:
        _short = "/".join(models[:3]) + (" ..." if len(models) > 3 else "")
        scope_bits.append("Model " + _short)
    if kind == "instrument_datasheet":
        title = "INSTRUMENT DATASHEET"
    elif len(units) > 1:
        title = "INSTRUMENT INDEX — " + " / ".join(scope_bits)
    else:
        title = mod.title_for(unit)
        if scope_bits:
            title += " — " + " / ".join(scope_bits)
    if blank:
        title = {
            "instrument_list": "INSTRUMENT LIST — CONTOH DB" if blank_live else "INSTRUMENT LIST — CONTOH",
            "instrument_index": "INSTRUMENT INDEX — CONTOH DB" if blank_live else "INSTRUMENT INDEX — CONTOH",
            "instrument_datasheet": "INSTRUMENT DATASHEET — CONTOH DB" if blank_live else "INSTRUMENT DATASHEET — CONTOH",
        }.get(kind, mod.title_for(unit) + (" — CONTOH DB" if blank_live else " — CONTOH"))
    lookups = dict(ov.get("lookups") or {})
    if hasattr(mod, "build_lookups"):
        try:
            current = {}
            for row in rows:
                fks = row.get("_fks") or {}
                for field, lname in LOOKUP_FIELDS.items():
                    fk, label = fks.get(field), row.get(field)
                    if fk is not None and label not in (None, "", "-"):
                        current.setdefault(lname, []).append((fk, label))
            for lname, opts in mod.build_lookups(schema, current, env=db_env).items():
                if not lookups.get(lname):
                    lookups[lname] = opts
        except Exception:
            pass
    # EDE: explicit "no data" choice. Without it, a cell revised to empty has
    # no matching <option> and the select silently shows the first option.
    for lname, opts in list(lookups.items()):
        clean = []
        for o in opts or []:
            label = (o.get("l", o.get("label", "")) if isinstance(o, dict) else o)
            if str(label).strip() != "-":
                clean.append(o)
        clean.insert(0, {"v": "__NULL__", "l": "-"})
        lookups[lname] = clean

    def _logo_src(v):
        s = str(v or "").strip()
        if (s.startswith("data:image/") or s.startswith("http://")
                or s.startswith("https://") or s.startswith("/")):
            return s
        return ""

    _logos = ov.get("logos") or {}
    _grid = ov.get("grid") or default_grid(ov)
    _h1w = [float(x) for x in ((ov.get("layout") or {}).get("header1_widths") or [])
            if isinstance(x, (int, float))]
    _vis = [c for c in _grid if not c.get("hidden")]
    _n = len(_vis)
    _colw = [float(c.get("w", 5)) for c in _vis] or list(ov.get("columns") or [])
    _tbw = list(ov.get("titleblock_widths") or [22.0, 16.0, 55.0, 7.0])
    if len(_tbw) >= 4 and len(_h1w) >= 2 and (_h1w[0] + _h1w[1]) > 0:
        _pairs = _h1w[0] + _h1w[1]
        _keep = (_tbw[0] + _tbw[1]) or 38.0
        _tbw = [round(_keep * _h1w[0] / _pairs, 2),
                round(_keep * _h1w[1] / _pairs, 2), _tbw[2], _tbw[3]]
    try:
        _h1c = max(1, int((ov.get("layout") or {}).get("header1_cols") or 0))
    except (TypeError, ValueError):
        _h1c = 0
    if _h1w and _n:
        _sum = sum(_h1w) or 100.0
        _tgt = [v * 100.0 / _sum for v in _h1w]
        if _h1c and _h1c <= _n:
            _base, _rem = divmod(_n, _h1c)
            _sizes = [_base + (1 if i < _rem else 0) for i in range(_h1c)]
        else:
            _sizes = [1] * _n
        _bw = [float(c.get("w") or 0) for c in _vis]
        _out = []
        _k = 0
        for _gi, _sz in enumerate(_sizes):
            _t = _tgt[_gi] if _gi < len(_tgt) else 0.0
            _chunk = _bw[_k:_k + _sz]
            _csum = sum(_chunk) or 0.0
            if _csum <= 0:
                _chunk = [1.0] * _sz
                _csum = float(_sz)
            _out += [round(_t * v / _csum, 3) for v in _chunk]
            _k += _sz
        if len(_out) == _n:
            _colw = _out
    if len(_colw) != _n:
        _colw = [float(c.get("w") or 0) for c in _vis] or _colw
    ctx = {
        "rows": rows,
        "columns": mod.COLUMNS,
        "ov": ov,
        "grid_fn": build_grid_model,
        "ede_writable": sorted(set() if kind == "rats" else EDE_EDITABLE),
        "overlay_css": ov.get("css", "") or overlay_css(ov),
        "ov_fields": ov.get("fields") or {},
        "ov_lookups": lookups,
        "ov_cols": ov.get("columns") or [],
        "ov_colw": _colw,
        "ov_tbwidths": _tbw,
        "ov_logos": {k: _logo_src(_logos.get(k)) for k in ("client", "contractor")},
        "title": title,
        "doc_no": ({"instrument_list": "ORF-I-LST-CS-BPS-0001",
                    "instrument_index": "UCC-010-INX-CS-BPS-0001",
                    "instrument_datasheet": "ORF-DS-0001",
                    "io_list": "ORF-IO-LST-CS-BPS-0001",
                    "cable_schedule": "UCC-010-SCM-CS-BP5-0001",
                    "rats": "UCC-010-LST-CS-BP5-0002"}[kind]
                   if blank else mod.doc_no_for(unit)),
        "unit_label": "/".join(units) if units else mod.unit_label(None),
        "scope_label": scope_label(norm),
        "rev": rev or rev_of(rows),
        "revisions": revisions,
        "start_page": start_page,
        "paper": paper,
        "unit_titles": unit_titles,
        "unit_docs": unit_docs,
        "generated": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "kind": kind,
        "theme": "dark" if theme == "dark" else "light",
        "blank": blank,
    }
    if blank:
        ctx["rev"] = rev_of(rows) if blank_live else "B06"
        ctx["revisions"] = [ctx["rev"]]
    tpl = env.get_template(spec["template"])
    out = tpl.render(**ctx)
    # htmx swaps only <body> into the workspace tab; CSS in <head> is dropped.
    # Mirror every <style> block into <body> so grid lines/sizing survive the swap.
    _styles = re.findall(r"<style\b[^>]*>.*?</style>", out, re.S | re.I)
    if blank:
        out = out.replace("<body>", f'<body class="blank-preview blank-{kind}"><div class="blank-preview blank-{kind}">', 1)
        out = out.replace("</body>", "</div></body>", 1)
    if _styles:
        out = re.sub(r"<body[^>]*>", lambda m: m.group(0) + "\n" + "\n".join(_styles), out, count=1, flags=re.I)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--kind", choices=sorted(REPORTS), required=True)
    ap.add_argument("--data", type=Path, help="JSON list of already-transformed rows; skips DB")
    ap.add_argument("--unit-num", default=None)
    ap.add_argument("--tag", default=None, help="datasheet: filter TAG NUMBER (substring)")
    ap.add_argument("--limit", type=int, default=0, help="0 = semua")
    ap.add_argument("--start-page", type=int, default=1)
    ap.add_argument("--paper", default="A3", help="Kertas report: A3/A4/A5/Letter/Legal (default A3)")
    ap.add_argument("--schema", default=None)
    ap.add_argument("--rev", default=None, help="Override sheet revision")
    ap.add_argument("--scope", default=None, help='JSON scope, e.g. {"filters":[{"f":"loop_id","op":"in","v":["A","B"]}],"mode":"all"}')
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()

    scope = json.loads(a.scope) if a.scope else None
    data = None
    if a.data:
        data = json.loads(a.data.read_text())
    elif not scope and a.unit_num:
        scope = {"filters": [{"f": "unit_num", "op": "eq", "v": [a.unit_num]}], "mode": "all"}

    html_out = render_html(a.kind, scope=scope, rev=a.rev, schema=a.schema,
                           data=data, limit=a.limit, tag=a.tag,
                           start_page=a.start_page, paper=a.paper)
    out = a.out or OUT_DIR / f"Report_{a.kind}_{a.unit_num or 'ORF'}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_out, encoding="utf-8")
    print(f"HTML_OK kind={a.kind} bytes={len(html_out.encode())} out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
