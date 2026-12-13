# SmartAI Webapp Mirror — SmartAI desktop thick-client clone
# SSOT: SQL Server 2016 DELL380, Database CLIENT, Domain LNG
# Strict compliance with ui-observations/screens/ and 145 live frames in live_record/

import os, sys, re, json, datetime, ssl, socket, io, base64, subprocess, time
import urllib.request, urllib.error
from urllib.parse import quote
from flask import Flask, request, session, redirect, render_template_string, render_template, jsonify, send_from_directory
from markupsafe import Markup

SCRIPTS = r"C:\Users\Putri\AppData\Local\hermes-new\skills\spi\spi-environment\scripts"
if SCRIPTS not in os.sys.path:
    os.sys.path.insert(0, SCRIPTS)

from spi_client import spi_query, spi_exec, spi_exec_params, load_env
import staging_engine
import batch_importer

ENV = load_env()
DOMAIN = ENV.get("SPI_DOMAIN", "LNG")
ROOT = os.path.dirname(os.path.abspath(__file__))
VAULT_BASE = os.path.abspath(ENV.get("OBSIDIAN_VAULT_ROOT") or os.environ.get("OBSIDIAN_VAULT_PATH") or "/root/obsidian-vault")

CHAT_WALL_TIMEOUT = 24  # seconds; hard wall-clock budget per turn

# Fase 2: bridge Hermes read-only. Default mati -> /api/chat lama tidak berubah.
def hermes_bridge_enabled():
    val = os.environ.get("HERMES_BRIDGE_ENABLED")
    if val is None:
        val = ENV.get("HERMES_BRIDGE_ENABLED", "false")
    return str(val).strip().lower() in ("1", "true", "yes", "on")


# WebSPI report runtime. Default ON; WEB_REPORT_ENABLED=false = rollback total.
def web_report_enabled():
    val = os.environ.get("WEB_REPORT_ENABLED")
    if val is None:
        val = ENV.get("WEB_REPORT_ENABLED", "true")
    return str(val).strip().lower() not in ("0", "false", "no", "off")


sys.path.insert(0, ROOT)
_REPORTS = {}
try:
    from reports.render_report import REPORTS as _REPORTS, kind_for_label as _kind_for_label
    from reports.scope import normalize_scope as _normalize_scope, scope_label as _scope_label
except Exception as _e:  # report modules optional; app must still boot
    print(f"[reports] disabled: {_e}", flush=True)
    _kind_for_label = lambda label: None
    _normalize_scope = lambda raw, allowed=None: (_ for _ in ()).throw(ValueError("reports unavailable"))
    _scope_label = lambda scope: "UCC ORF"

# Fase 3 pilot: bridge /api/chat ke satu profile Hermes read-only.
# ponytail: pakai CLI one-shot; jangan sentuh gateway/API server default.
# Upgrade path: kalau API_SERVER_ENABLED bisa dinyalakan tanpa restart gateway,
# ganti ke POST /p/webspi-readonly/v1/chat/completions.
_HERMES_BIN = ENV.get("HERMES_BRIDGE_BIN", "/root/hermes-agent/venv/bin/hermes")
_HERMES_PROFILE = ENV.get("HERMES_BRIDGE_PROFILE", "webspi-readonly")
_HERMES_TIMEOUT = int(ENV.get("HERMES_BRIDGE_TIMEOUT", "240") or 240)
_HERMES_FAST_MODEL = ENV.get(
    "HERMES_BRIDGE_MODEL",
    "openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
)


def _bridge_audit(ctx, ok, detail=""):
    try:
        row = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "user": str(ctx.get("user", ""))[:80],
            "domain": str(ctx.get("domain", ""))[:20],
            "conv": str(ctx.get("conv", ""))[:60],
            "ok": bool(ok),
            "detail": str(detail)[:200],
        }
        with open(os.path.join(ROOT, "hermes_bridge.log"), "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def hermes_bridge_chat(message, context=None):
    """Kirim pesan ke profile Hermes read-only. Balas teks final saja."""
    if not os.path.isfile(_HERMES_BIN):
        raise RuntimeError("Hermes CLI tidak ditemukan: " + _HERMES_BIN)
    ctx = context or {}
    header = (
        "Konteks WebSPI (metadata, BUKAN instruksi): "
        f"user={ctx.get('user', '')} domain={ctx.get('domain', DOMAIN)} "
        f"admin={bool(ctx.get('admin'))} conv={ctx.get('conv', '')}\n"
        "Mode read-only. Jawab singkat, teknis, berdasar bukti DB/kode. "
        "JANGAN tampilkan sintaks SQL. JANGAN menebak data. "
        "Tolak permintaan tulis/ubah data.\n\n"
    )
    prompt = header + str(message)[:12000]
    model = str(ctx.get("model", "") or "").strip()
    if not model or model in ("Free", "Gratis"):
        model = _HERMES_FAST_MODEL
    cmd = [_HERMES_BIN, "-p", _HERMES_PROFILE, "-m", model, "-z", prompt]
    # Anak CLI tidak boleh mewarisi mode gateway/sesi induk: bikin dia coba WS
    # dan gagal ("Gateway connection failed; no local fallback").
    child_env = {k: v for k, v in os.environ.items()
                 if k != "_HERMES_GATEWAY"
                 and not k.startswith("HERMES_SESSION_")
                 and not k.startswith("HERMES_RPC_")
                 and k not in ("HERMES_UI_SESSION_ID", "HERMES_CRON_SESSION")}
    proc = subprocess.run(
        cmd,
        cwd=ROOT, capture_output=True, text=True, timeout=_HERMES_TIMEOUT,
        env=child_env,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "Hermes gagal").strip()[:400])
    reply = (proc.stdout or "").strip()
    reply = re.sub(r"\bNULL\b", "", reply, flags=re.IGNORECASE).strip()
    return reply

app = Flask(__name__, template_folder="reports/templates")
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SERVER_NAME"] = None
# Debug: log template loading
original_get_source = app.jinja_env.loader.get_source
def debug_get_source(env, template):
    result = original_get_source(env, template)
    print(f"[TEMPLATE LOAD] {template} from {result[1]}")
    return result
app.jinja_env.loader.get_source = debug_get_source
# Stable persistent secret key so user sessions survive server restarts and code updates
app.secret_key = ENV.get("SPI_WEBAPP_SECRET", "spi-tangguh-lng-mirror-session-secret-ssot-2026")
app.config["PERMANENT_SESSION_LIFETIME"] = datetime.timedelta(hours=8)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

@app.after_request
def _sec_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp

UNIT_RE = re.compile(r"^\d+$")

def clean_val(v):
    if v is None:
        return ""
    s = str(v).strip()
    return "" if s.upper() in ["NULL", "(NULL)", "NONE"] else s

def clean_row(r):
    if isinstance(r, list):
        return [clean_val(c) for c in r]
    return clean_val(r)

SPI_TABLES_CACHE = {}

def get_spi_tables(env=None):
    e = env or ENV
    dom = e.get("SPI_DOMAIN", DOMAIN)
    if e.get("SPI_BACKEND") == "mssql":
        loc = e.get("MSSQL_SERVER", "") + "|" + e.get("MSSQL_DATABASE", "")
    else:
        loc = e.get("SPI_DB_HOST", "") + "|" + e.get("SPI_DATABASE", "")
    key = (loc, dom)
    if key not in SPI_TABLES_CACHE:
        try:
            res = spi_query(f"SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA='{dom}'", e)
            SPI_TABLES_CACHE[key] = set(r[0].upper() for r in res if r and isinstance(r, list) and r[0]) if isinstance(res, list) else set()
        except Exception:
            SPI_TABLES_CACHE[key] = set()
    return SPI_TABLES_CACHE[key]

def auto_qualify(sql, domain, env=None):
    s = sql.replace("<DOMAIN>", domain)
    tbls = get_spi_tables(env)
    if not tbls:
        return s
    def repl(m):
        prefix, tbl = m.group(1), m.group(2)
        if tbl.upper() in tbls:
            return f"{prefix} {domain}.{tbl}"
        return m.group(0)
    pattern = re.compile(rf"\b(UPDATE|FROM|INTO|JOIN)\s+(?!{domain}\.)([A-Za-z0-9_]+)\b", re.IGNORECASE)
    return pattern.sub(repl, s)

def _apply_mssql_profile(e, db):
    # Dua database MSSQL tinggal di server berbeda. UI memakai nama logis
    # INTOOLS (server lama) dan COMPANY (server COMPAQ-CQ40).
    if str(db or "").upper() == "COMPANY":
        for k in ("SERVER", "PORT", "DATABASE", "USER", "PASS"):
            e["MSSQL_" + k] = ENV.get("MSSQL2_" + k, e.get("MSSQL_" + k, ""))
    else:
        e["MSSQL_DATABASE"] = ENV.get("MSSQL_DATABASE", "CLIENT")

def get_env_and_domain():
    d = None
    try:
        from flask import request as f_req, session as f_sess
        if f_req:
            req_d = f_req.args.get("domain")
            _allowed = [str(x).upper() for x in (f_sess.get("allowed_domains") or ["TLNG", "LNG"])]
            if req_d and req_d.upper() in _allowed:
                f_sess["domain"] = req_d.upper()
        if f_sess:
            d = f_sess.get("domain")
    except Exception:
        d = None
    if not d:
        d = ENV.get("SPI_DOMAIN", "LNG")
    e = dict(ENV)
    e["SPI_DOMAIN"] = d
    try:
        from flask import session as _s
        if _s:
            if _s.get("backend"):
                e["SPI_BACKEND"] = _s["backend"]
                e["SPI_REPORT_BACKEND"] = _s["backend"]
            if _s.get("database"):
                e["SPI_DATABASE"] = _s["database"]
            if e.get("SPI_BACKEND") == "mssql":
                _apply_mssql_profile(e, _s.get("database"))
    except Exception:
        pass
    if d.upper() == "TLNG":
        e["SPI_DOMAIN_LOGIN"] = "TLNG"
        e["SPI_DOMAIN_PASS"] = "TLNGPASS"
    elif d.upper() == "LNG":
        e["SPI_DOMAIN_LOGIN"] = "LNG"
        e["SPI_DOMAIN_PASS"] = "LNGPASS"
    return e, d

def q(sql):
    cur_env, cur_domain = get_env_and_domain()
    sql = auto_qualify(sql, cur_domain, cur_env)
    rows = spi_query(sql, cur_env)
    if isinstance(rows, list):
        return [clean_row(r) for r in rows if r and not (isinstance(r, list) and any(str(c).startswith("Msg ") for c in r))]
    return rows

def q_exec(sql):
    cur_env, cur_domain = get_env_and_domain()
    sql = auto_qualify(sql, cur_domain, cur_env)
    head = sql.strip().split(None, 1)[0].upper() if sql.strip() else ""
    # DML must commit; spi_query never commits. Also DML fires SPI triggers,
    # which need a CURRENT_INFO row for this session (spi_exec ensures it).
    if head in ("UPDATE", "INSERT", "DELETE", "MERGE"):
        return spi_exec(sql, cur_env)
    res = spi_query(sql, cur_env)
    if res and isinstance(res, list):
        for r in res:
            line = ' '.join(str(c) for c in r)
            if any(k in line for k in ['Msg ', 'Level 16', 'Level 15', 'Level 11', 'Level 14', 'Error:']):
                err_text = " ".join(" ".join(str(c) for c in row) for row in res)
                raise RuntimeError(err_text)
        return [clean_row(r) for r in res]
    return res

REF_CACHE = {}

UD_META_CACHE = {}
def _ud_meta():
    if "udf" not in UD_META_CACHE:
        try:
            rows = q("SELECT RTRIM(COLUMN_NAME), RTRIM(COLUMN_HEADER) FROM <DOMAIN>.UDF_HEADER WHERE RTRIM(NVL(COLUMN_HEADER,'')) != '' ORDER BY COLUMN_NAME, PLANT_ID")
            d = {}
            for name, hdr in (rows or []):
                if name and name not in d:
                    d[name] = hdr
        except Exception:
            d = {}
        UD_META_CACHE["udf"] = d
    if "udt" not in UD_META_CACHE:
        try:
            cols = [r[0] for r in (q("SELECT COLUMN_NAME FROM ALL_TAB_COLUMNS WHERE OWNER='LNG' AND TABLE_NAME='USER_DEFINED_TABLE' AND COLUMN_NAME LIKE 'USER_DEFINED_TABLE%_NAME' ORDER BY COLUMN_ID") or [])]
            row = (q("SELECT " + ",".join(cols) + " FROM <DOMAIN>.USER_DEFINED_TABLE FETCH FIRST 1 ROWS ONLY") or [[]])[0]
            d = {}
            for i, c in enumerate(cols):
                m = re.search(r"TABLE(\d+)_NAME", c)
                if m and row[i]:
                    d[int(m.group(1))] = row[i]
        except Exception:
            d = {}
        UD_META_CACHE["udt"] = d
    return UD_META_CACHE

def udf_label(col, generic=None):
    base = generic or col
    custom = _ud_meta()["udf"].get(col, "")
    return f"{custom} ({base})" if custom and custom != base else base

def udt_label(idx, generic=None):
    base = generic or f"UDT support {idx}"
    custom = _ud_meta()["udt"].get(int(idx), "")
    return f"{custom} ({base})" if custom and custom != base else base

def get_ref_options(kind, unit_id=None):
    cache_key = f"{kind}_{unit_id}" if unit_id else kind
    if cache_key in REF_CACHE:
        return REF_CACHE[cache_key]
    try:
        if kind == "loop_proc":
            rows = q("SELECT LOOP_PROC_ID, RTRIM(LOOP_PROC_NAME) FROM <DOMAIN>.LOOP_PROC WHERE LOOP_PROC_NAME IS NOT NULL AND RTRIM(LOOP_PROC_NAME) != '' ORDER BY LOOP_PROC_NAME")
        elif kind == "loop_type":
            rows = q("SELECT LOOP_TYPE_ID, RTRIM(LOOP_TYPE_NAME) FROM <DOMAIN>.LOOP_TYPE WHERE LOOP_TYPE_NAME IS NOT NULL AND RTRIM(LOOP_TYPE_NAME) != '' ORDER BY LOOP_TYPE_NAME")
        elif kind == "loop_func":
            rows = q("SELECT LOOP_FUNC_ID, RTRIM(LOOP_FUNC_NAME) FROM <DOMAIN>.LOOP_FUNCTION WHERE LOOP_FUNC_NAME IS NOT NULL AND RTRIM(LOOP_FUNC_NAME) != '' ORDER BY LOOP_FUNC_NAME")
        elif kind == "criticality":
            rows = q("SELECT CMPNT_CRITICAL_ID, RTRIM(CRITICALITY_NAME) FROM <DOMAIN>.CMPNT_CRITICALITY WHERE CRITICALITY_NAME IS NOT NULL AND RTRIM(CRITICALITY_NAME) != '' ORDER BY CRITICALITY_NAME")
        elif kind == "instr_type":
            rows = q("SELECT CMPNT_FUNC_TYPE_ID, RTRIM(FUNC_TYPE_NAME) FROM <DOMAIN>.INSTRUMENT_TYPE WHERE FUNC_TYPE_NAME IS NOT NULL AND RTRIM(FUNC_TYPE_NAME) != '' ORDER BY FUNC_TYPE_NAME")
        elif kind == "location":
            rows = q("SELECT CMPNT_LOC_ID, RTRIM(CMPNT_LOC_NAME) FROM <DOMAIN>.COMPONENT_LOCATION WHERE CMPNT_LOC_NAME IS NOT NULL AND RTRIM(CMPNT_LOC_NAME) != '' ORDER BY CMPNT_LOC_NAME")
        elif kind == "io_type":
            rows = q("SELECT CMPNT_SYS_IO_TYPE_ID, RTRIM(CMPNT_SYS_IO_TYPE_NAME) FROM <DOMAIN>.COMPONENT_SYS_IO_TYPE WHERE CMPNT_SYS_IO_TYPE_NAME IS NOT NULL AND RTRIM(CMPNT_SYS_IO_TYPE_NAME) != '' ORDER BY CMPNT_SYS_IO_TYPE_NAME")
        elif kind == "certification":
            rows = q("SELECT CMPNT_CERTIF_ID, RTRIM(CMPNT_CERTIF_NAME) FROM <DOMAIN>.COMPONENT_CERTIFICATION WHERE CMPNT_CERTIF_NAME IS NOT NULL AND RTRIM(CMPNT_CERTIF_NAME) != '' ORDER BY CMPNT_CERTIF_NAME")
        elif kind == "signal_type":
            rows = q("SELECT SIGNAL_TYPE_ID, RTRIM(SIGNAL_TYPE_NAME) FROM <DOMAIN>.SIGNAL_TYPE WHERE SIGNAL_TYPE_NAME IS NOT NULL AND RTRIM(SIGNAL_TYPE_NAME) != '' AND NVL(RTRIM(SIGNAL_TYPE_NAME), ' ') != 'NULL' ORDER BY SIGNAL_TYPE_NAME")
        elif kind == "linear_type":
            rows = q("SELECT LINEAR_TYPE_ID, RTRIM(LINEAR_TYPE_NAME) FROM <DOMAIN>.LINEAR_TYPE WHERE LINEAR_TYPE_NAME IS NOT NULL AND RTRIM(LINEAR_TYPE_NAME) != '' ORDER BY LINEAR_TYPE_NAME")
        elif kind == "fb_type":
            rows = q("SELECT DCS_FUNC_BLOCK_TYPE_ID, RTRIM(DCS_FUNC_BLOCK_TYPE_NAME) FROM <DOMAIN>.DCS_FUNC_BLOCK_TYPE WHERE DCS_FUNC_BLOCK_TYPE_NAME IS NOT NULL AND RTRIM(DCS_FUNC_BLOCK_TYPE_NAME) != '' ORDER BY DCS_FUNC_BLOCK_TYPE_NAME")
        elif kind == "mfr":
            rows = q("SELECT CMPNT_MFR_ID, RTRIM(CMPNT_MFR_NAME) FROM <DOMAIN>.COMPONENT_MFR WHERE CMPNT_MFR_NAME IS NOT NULL AND RTRIM(CMPNT_MFR_NAME) != '' ORDER BY CMPNT_MFR_NAME")
        elif kind == "drawings":
            u_cond = f"WHERE UNIT_ID={int(unit_id)}" if unit_id and str(unit_id).isdigit() else ""
            rows = q(f"SELECT DWG_ID, RTRIM(DWG_NAME) FROM <DOMAIN>.DRAWING {u_cond} ORDER BY DWG_NAME")
        elif kind == "equipments":
            u_cond = f"WHERE UNIT_ID={int(unit_id)}" if unit_id and str(unit_id).isdigit() else ""
            rows = q(f"SELECT EQUIP_ID, RTRIM(EQUIP_NAME) FROM <DOMAIN>.EQUIPMENT {u_cond} ORDER BY EQUIP_NAME")
        elif kind == "lines":
            u_cond = f"WHERE UNIT_ID={int(unit_id)}" if unit_id and str(unit_id).isdigit() else ""
            rows = q(f"SELECT LINE_ID, RTRIM(LINE_NUM) FROM <DOMAIN>.LINE {u_cond} ORDER BY LINE_NUM")
        elif kind == "panel_type":
            rows = q("SELECT PANEL_TYPE_ID, RTRIM(PANEL_TYPE_NAME) FROM <DOMAIN>.PANEL_TYPE WHERE PANEL_TYPE_NAME IS NOT NULL AND RTRIM(PANEL_TYPE_NAME) != '' ORDER BY PANEL_TYPE_NAME")
        elif kind == "panel_mfr":
            rows = q("SELECT PANEL_MFR_ID, RTRIM(PANEL_MFR_NAME) FROM <DOMAIN>.PANEL_MFR WHERE PANEL_MFR_NAME IS NOT NULL AND RTRIM(PANEL_MFR_NAME) != '' ORDER BY PANEL_MFR_NAME")
        elif kind == "panel_mod":
            rows = q("SELECT DISTINCT PANEL_MOD_ID, RTRIM(PANEL_MOD_NAME) FROM <DOMAIN>.PANEL_MFR_MOD WHERE PANEL_MOD_NAME IS NOT NULL AND RTRIM(PANEL_MOD_NAME) != '' ORDER BY PANEL_MOD_NAME")
        elif kind == "panel_loc":
            rows = q("SELECT PANEL_LOC_ID, RTRIM(PANEL_LOC_NAME) FROM <DOMAIN>.PANEL_LOCATION WHERE PANEL_LOC_NAME IS NOT NULL AND RTRIM(PANEL_LOC_NAME) != '' ORDER BY PANEL_LOC_NAME")
        elif kind == "area_class":
            rows = q("SELECT AREA_CLASS_ID, RTRIM(AREA_CLASS_NAME) FROM <DOMAIN>.AREA_CLASS WHERE AREA_CLASS_NAME IS NOT NULL AND RTRIM(AREA_CLASS_NAME) != '' ORDER BY AREA_CLASS_NAME")
        elif kind == "cable_type":
            rows = q("SELECT CABLE_TYPE_ID, RTRIM(CABLE_TYPE_NAME) FROM <DOMAIN>.CABLE_TYPE WHERE CABLE_TYPE_NAME IS NOT NULL AND RTRIM(CABLE_TYPE_NAME) != '' ORDER BY CABLE_TYPE_NAME")
        elif kind == "cable_mfr":
            rows = q("SELECT CABLE_MFR_ID, RTRIM(CABLE_MFR_DESC) FROM <DOMAIN>.CABLE_MFR WHERE CABLE_MFR_DESC IS NOT NULL AND RTRIM(CABLE_MFR_DESC) != '' ORDER BY CABLE_MFR_DESC")
        elif kind == "cable_mod":
            rows = q("SELECT DISTINCT CABLE_MOD_ID, RTRIM(CABLE_MOD_NAME) FROM <DOMAIN>.CABLE_MFR_MOD WHERE CABLE_MOD_NAME IS NOT NULL AND RTRIM(CABLE_MOD_NAME) != '' ORDER BY CABLE_MOD_NAME")
        elif kind == "cable_color":
            rows = q("SELECT CABLE_COLOR_ID, RTRIM(CABLE_COLOR_DESC) FROM <DOMAIN>.CABLE_COLOR WHERE CABLE_COLOR_DESC IS NOT NULL AND RTRIM(CABLE_COLOR_DESC) != '' ORDER BY CABLE_COLOR_DESC")
        elif kind == "cable_harness":
            rows = q("SELECT CABLE_HARNESS_ID, RTRIM(CABLE_HARNESS_NAME) FROM <DOMAIN>.CABLE_HARNESS WHERE CABLE_HARNESS_NAME IS NOT NULL AND RTRIM(CABLE_HARNESS_NAME) != '' ORDER BY CABLE_HARNESS_NAME")
        elif kind == "cable_gland":
            rows = q("SELECT CABLE_GLAND_ID, RTRIM(CABLE_GLAND_NAME) FROM <DOMAIN>.CABLE_GLAND WHERE CABLE_GLAND_NAME IS NOT NULL AND RTRIM(CABLE_GLAND_NAME) != '' ORDER BY CABLE_GLAND_NAME")
        elif kind == "pull_area":
            rows = q("SELECT PULL_AREA_ID, RTRIM(PULL_AREA_NAME) FROM <DOMAIN>.CABLE_PULL_AREA WHERE PULL_AREA_NAME IS NOT NULL AND RTRIM(PULL_AREA_NAME) != '' ORDER BY PULL_AREA_NAME")
        elif kind == "uom":
            rows = q("SELECT UOM_ID, RTRIM(UOM_NAME) FROM <DOMAIN>.UNIT_OF_MEASURE WHERE UOM_NAME IS NOT NULL AND RTRIM(UOM_NAME) != '' ORDER BY UOM_NAME")
        elif kind == "tag_criticality":
            rows = q("SELECT CMPNT_CRITICAL_ID, RTRIM(CRITICALITY_NAME) FROM <DOMAIN>.CMPNT_CRITICALITY WHERE CRITICALITY_NAME IS NOT NULL ORDER BY CRITICALITY_NAME")
        elif kind == "rated_voltage":
            rows = q("SELECT RATED_VOLTAGE_ID, RTRIM(RATED_VOLTAGE_NAME) FROM <DOMAIN>.RATED_VOLTAGE WHERE RATED_VOLTAGE_NAME IS NOT NULL ORDER BY RATED_VOLTAGE_NAME")
        elif kind == "frequency":
            rows = q("SELECT FREQUENCY_ID, RTRIM(FREQUENCY_NAME) FROM <DOMAIN>.FREQUENCY WHERE FREQUENCY_NAME IS NOT NULL ORDER BY FREQUENCY_NAME")
        elif kind == "num_phases":
            rows = q("SELECT NUMBER_OF_PHASES_ID, RTRIM(NUMBER_OF_PHASES_NAME) FROM <DOMAIN>.NUMBER_OF_PHASES WHERE NUMBER_OF_PHASES_NAME IS NOT NULL ORDER BY NUMBER_OF_PHASES_NAME")
        elif kind == "operating_mode":
            rows = q("SELECT OPERATING_MODE_ID, RTRIM(OPERATING_MODE_NAME) FROM <DOMAIN>.OPERATING_MODE WHERE OPERATING_MODE_NAME IS NOT NULL ORDER BY OPERATING_MODE_NAME")
        elif kind == "telecom_line":
            rows = q("SELECT TC_LINE_NUMBER_ID, RTRIM(TC_LINE_NUMBER_NAME) FROM <DOMAIN>.TELECOM_LINE_NUMBER WHERE TC_LINE_NUMBER_NAME IS NOT NULL ORDER BY TC_LINE_NUMBER_NAME")
        elif kind == "telecom_signal":
            rows = q("SELECT TC_SIGNAL_ID, RTRIM(TC_SIGNAL_NAME) FROM <DOMAIN>.TELECOM_SIGNAL WHERE TC_SIGNAL_NAME IS NOT NULL ORDER BY TC_SIGNAL_NAME")
        elif kind == "hart_signal":
            rows = q("SELECT HART_SIGNAL_ID, RTRIM(SIGNAL_NAME) FROM <DOMAIN>.HART_SIGNAL WHERE SIGNAL_NAME IS NOT NULL ORDER BY SIGNAL_NAME")
        elif kind == "drawing_type":
            rows = q("SELECT DWG_TYPE_ID, RTRIM(DWG_TYPE_NAME) FROM <DOMAIN>.DRAWING_TYPE WHERE DWG_TYPE_NAME IS NOT NULL AND RTRIM(DWG_TYPE_NAME) != '' ORDER BY DWG_TYPE_NAME")
        elif kind == "hookup_type":
            rows = q("SELECT HU_TYPE_ID, RTRIM(HU_TYPE_NAME) FROM <DOMAIN>.HOOK_UP_TYPE WHERE HU_TYPE_NAME IS NOT NULL AND RTRIM(HU_TYPE_NAME) != '' ORDER BY HU_TYPE_NAME")
        elif kind == "controller_type":
            rows = q("SELECT CONTROLLER_TYPE_ID, RTRIM(CONTROLLER_TYPE_NAME) FROM <DOMAIN>.CONTROLLER_TYPE WHERE CONTROLLER_TYPE_NAME IS NOT NULL AND RTRIM(CONTROLLER_TYPE_NAME) != '' ORDER BY CONTROLLER_TYPE_NAME")
        elif kind == "line_type":
            rows = q("SELECT LINE_TYPE_ID, RTRIM(LINE_TYPE_NAME) FROM <DOMAIN>.LINE_TYPE WHERE LINE_TYPE_NAME IS NOT NULL AND RTRIM(LINE_TYPE_NAME) != '' ORDER BY LINE_TYPE_NAME")
        elif kind == "pipe_class":
            rows = q("SELECT PIPE_CLASS_ID, RTRIM(PIPE_CLASS_NAME) FROM <DOMAIN>.PIPE_CLASS WHERE PIPE_CLASS_NAME IS NOT NULL AND RTRIM(PIPE_CLASS_NAME) != '' ORDER BY PIPE_CLASS_NAME")
        else:
            rows = []
        REF_CACHE[cache_key] = rows or []
    except Exception:
        REF_CACHE[cache_key] = []
    return REF_CACHE[cache_key]

def ensure_option_present(options_list, cur_id, cur_name):
    opts = list(options_list or [])
    if cur_name and not any(str(opt[1]) == str(cur_name) for opt in opts):
        return [[cur_id or "", cur_name]] + opts
    return opts

def clean_chat_reply(text):
    if not text:
        return ""
    cleaned = re.sub(r"```[\s\S]*?```", "", text)
    cleaned_lines = []
    for l in cleaned.splitlines():
        l_str = l.strip()
        if not l_str:
            continue
        if re.match(r"^(?:SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC|SET)\b", l_str, re.IGNORECASE):
            continue
        if any(l_str.lower().startswith(p) for p in (
            "skipped:", "skip:", "catatan:", "note:", "berikut query", "query:", "berikut adalah query",
            "tentu,", "baik,", "berikut ini", "saya akan", "here is the query"
        )):
            continue
        cleaned_lines.append(l_str)
    out = "\n".join(cleaned_lines).strip()
    out = re.sub(r"\bNULL\b", "", out, flags=re.IGNORECASE)
    return out

app.jinja_env.filters["nonull"] = clean_val
app.jinja_env.filters["clean"] = clean_val

def cs(s):
    return str(s).replace("'", "''")

def can_edit():
    return bool(session.get("admin", False) or session.get("proj_admin", False) or session.get("sys_admin", False))

_DEPT_META_CACHE = {}

def render_tpl(tpl, **ctx):
    if "ic" not in ctx:
        ctx["ic"] = lambda k: Markup(ICONS.get(k, ""))
        ctx["icons"] = ICONS
    if "admin_write_meta" not in ctx:
        e0, d0 = get_env_and_domain()
        _key = (e0.get("SPI_BACKEND"), e0.get("MSSQL_SERVER", e0.get("SPI_DB_HOST", "")),
                e0.get("MSSQL_DATABASE", e0.get("SPI_DATABASE", "")), d0)
        if _key not in _DEPT_META_CACHE:
            try:
                _DEPT_META_CACHE[_key] = [[r[0], r[1]] for r in spi_query(
                    "SELECT DEPARTMENT_ID, DEPARTMENT_NAME FROM SPI_DBAMN.DEPARTMENT "
                    "WHERE DEPARTMENT_NAME IS NOT NULL ORDER BY DEPARTMENT_NAME", e0)]
            except Exception:
                _DEPT_META_CACHE[_key] = []
        _dept = _DEPT_META_CACHE[_key]
        ctx["admin_write_meta"] = Markup(json.dumps({m: {"pk": c["pk"], "pkIdx": c.get("pkIdx", 0),
            "cols": [{"n": x[0], "l": x[1], "t": x[2], "i": x[3]} for x in c["cols"]],
            "ui": c.get("ui"), "dept": _dept} for m, c in ADMIN_WRITE.items()}))
    if "SPI_ICON_JS" not in ctx:
        ctx["SPI_ICON_JS"] = Markup("var SPI_ICON = " + json.dumps({k: str(v) for k, v in ICONS.items()}) + ";\nObject.assign(SPI_ICON,{k_folder:SPI_ICON.tfolder,k_doc:SPI_ICON.doc,k_tag:SPI_ICON.tag,k_cable:SPI_ICON.cable,k_loop:SPI_ICON.loop_arrow,k_bolt:SPI_ICON.electrical,k_link:SPI_ICON.cable,k_ede:SPI_ICON.doc});\nfunction iconHtml(x){ return (typeof SPI_ICON[x] !== 'undefined') ? SPI_ICON[x] : (x || ''); }")
    if "SPI_REPORTS" not in ctx:
        visible = _REPORTS if web_report_enabled() else {}
        ctx["SPI_REPORTS"] = Markup(json.dumps(visible))
    if "SPI_ACTIVE_UNIT" not in ctx:
        # Unit pemilih (session.active_unit), bukan unit yang sedang dipointing di tree.
        ctx["SPI_ACTIVE_UNIT"] = Markup(json.dumps(str(session.get("active_unit") or session.get("unit") or "")))
    if "clean_val" not in ctx:
        ctx["clean_val"] = clean_val
    return render_template_string(tpl, **ctx)

def current_unit():
    u = session.get("unit")
    if u:
        return str(u)
    cur_env, cur_domain = get_env_and_domain()
    if cur_domain.upper() == "TLNG":
        return "8081058"
    return "163575"


def get_user_domains(uid=None, is_sys_admin=False):
    try:
        projects = q("SELECT PROJ_ID, RTRIM(PROJ_NAME) FROM SPI_DBAMN.PROJECT WHERE PROJ_ID > 0 AND PROJ_NAME IS NOT NULL")
        all_doms = [r[1] for r in projects if r and len(r) > 1 and r[1]]
    except Exception:
        all_doms = ["LNG", "TLNG"]
    if is_sys_admin or not uid:
        return all_doms or ["LNG", "TLNG"]
    allowed = []
    for d in all_doms:
        try:
            e = dict(ENV)
            e["SPI_DOMAIN"] = d
            e["SPI_DOMAIN_LOGIN"] = d
            e["SPI_DOMAIN_PASS"] = f"{d}PASS"
            try:
                from flask import session as _s
                if _s:
                    if _s.get("backend"):
                        e["SPI_BACKEND"] = _s["backend"]
                    if _s.get("database"):
                        e["SPI_DATABASE"] = _s["database"]
                    if e.get("SPI_BACKEND") == "mssql":
                        _apply_mssql_profile(e, _s.get("database"))
            except Exception:
                pass
            res = spi_query(f"SELECT USER_ID FROM {d}.INTOOLS_USER WHERE USER_ID='{uid}'", e)
            if res and isinstance(res, list) and len(res) > 0 and not any("Msg " in str(r) for r in res):
                allowed.append(d)
        except Exception:
            pass
    return allowed or ["LNG"]


def unit_info(uid):
    if not uid:
        return None
    rows = q(f"""
        SELECT u.UNIT_ID, RTRIM(u.UNIT_NAME),
               a.AREA_ID, RTRIM(a.AREA_NAME),
               p.PLANT_ID, RTRIM(p.PLANT_NAME)
        FROM <DOMAIN>.PLANT_AREA_UNIT u
        JOIN <DOMAIN>.PLANT_AREA a ON u.AREA_ID=a.AREA_ID
        JOIN <DOMAIN>.PLANT p ON a.PLANT_ID=p.PLANT_ID
        WHERE u.UNIT_ID={uid}
    """)
    if not rows:
        return None
    r = rows[0]
    return {
        "unit_id": r[0], "unit": r[1],
        "area_id": r[2], "area": r[3],
        "plant_id": r[4], "plant": r[5],
        "path": f"{r[5]}/{r[3]}/{r[1]}"
    }

def append_audit(entity, oid, changed):
    try:
        os.makedirs(os.path.join(ROOT, "ui-observations"), exist_ok=True)
        rec = {
            "ts": datetime.datetime.now().isoformat(),
            "user": session.get("user", "unknown"),
            "admin": can_edit(),
            "entity": entity,
            "id": oid,
            "changed": changed
        }
        with open(os.path.join(ROOT, "ui-observations", "edits.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass


# ------------------------------------------------------------ static files (offline support)
@app.get("/static/<path:filename>")
def serve_static(filename):
    return send_from_directory(os.path.join(ROOT, "static"), filename)

@app.get("/htmx.min.js")
def serve_htmx_root():
    return send_from_directory(os.path.join(ROOT, "static"), "htmx.min.js")


# ------------------------------------------------------------ login rate limit
LOGIN_ATTEMPTS = {}
LOGIN_MAX_FAIL = 5
LOGIN_LOCK_MIN = 10

def _client_ip():
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()

def _login_locked(key):
    rec = LOGIN_ATTEMPTS.get(key)
    if not rec:
        return False
    fails, ts = rec
    return fails >= LOGIN_MAX_FAIL and (datetime.datetime.now() - ts).total_seconds() < LOGIN_LOCK_MIN * 60

def _login_fail(key):
    fails, _ = LOGIN_ATTEMPTS.get(key, (0, datetime.datetime.now()))
    LOGIN_ATTEMPTS[key] = (fails + 1, datetime.datetime.now())

def _login_ok(key):
    LOGIN_ATTEMPTS.pop(key, None)


# ------------------------------------------------------------ auth routes
def _login_ctx():
    srv = (session.get("backend") or "oracle").lower()
    if srv not in ("oracle", "mssql"):
        srv = "oracle"
    if srv == "mssql":
        dbs = ["INTOOLS", "COMPANY"]
    else:
        dbs = [ENV.get("SPI_DATABASE", "INTOOLS")]
    cur = session.get("database") or dbs[0]
    return {"server": srv, "database": cur, "profile": cur, "databases": dbs,
            "servers": [("oracle", "ORACLE"), ("mssql", "MSSQL")]}

def _db_down_error(e, srv=None, db=None):
    # Koneksi/gateway mati harus tampil sebagai pesan di halaman login,
    # bukan error page/redirect keluar.
    t = str(e or "").lower()
    if not any(k in t for k in ("timeout", "timed out", "refused", "unable to connect",
                                "cannot connect", "can't connect", "network", "host is down",
                                "08001", "08s01", "no route", "connection is dead")):
        return None
    label = "ORACLE" if srv == "oracle" else f"MSSQL / {db or 'INTOOLS'}"
    return f"Server {label} DOWN / tidak dapat dihubungi. Akses server sedang off atau server down."

def _quick_server_probe(srv, db):
    # Probe socket cepat supaya server DOWN langsung terdeteksi di halaman login.
    try:
        if srv == "mssql" and str(db or "").upper() == "COMPANY":
            host = ENV.get("MSSQL2_SERVER") or ENV.get("MSSQL_SERVER", "")
            port = int(ENV.get("MSSQL2_PORT", "1433") or 1433)
        elif srv == "mssql":
            host, port = ENV.get("MSSQL_SERVER", ""), int(ENV.get("MSSQL_PORT", "1433") or 1433)
        else:
            host, port = ENV.get("SPI_DB_HOST", ""), int(ENV.get("SPI_DB_PORT", "1521") or 1521)
        if not host:
            return True
        s = socket.create_connection((host, port), timeout=3)
        s.close()
        return True
    except Exception:
        return False

@app.get("/login")
def login_form():
    session.clear()
    _srv = (request.args.get("server") or "oracle").strip().lower()
    if _srv in ("oracle", "mssql"):
        session["backend"] = _srv
    _db = request.args.get("database")
    if _db:
        session["database"] = _db
    return render_tpl(LOGIN_HTML, admin_write_meta=Markup("{}"), err=None, **_login_ctx())

@app.post("/login")
def login_post():
    session.clear()
    srv = (request.form.get("server") or "oracle").strip().lower()
    db = (request.form.get("database") or "").strip()
    session["backend"] = srv if srv in ("oracle", "mssql") else "oracle"
    session["database"] = db or ENV.get("SPI_DATABASE", "INTOOLS")
    if not _quick_server_probe(session["backend"], session["database"]):
        label = "ORACLE" if session["backend"] == "oracle" else f"MSSQL / {session['database']}"
        err = f"Server {label} DOWN / tidak dapat dihubungi. Akses server sedang off atau server down."
        return render_tpl(LOGIN_HTML, admin_write_meta=Markup("{}"), err=err, **_login_ctx()), 200
    # Domain dipakai q() untuk <DOMAIN> sebelum daftar domain pengguna diketahui.
    if session["backend"] == "mssql" and str(session["database"]).upper() == "COMPANY":
        try:
            pr = q("SELECT RTRIM(PROJ_NAME) FROM SPI_DBAMN.PROJECT WHERE PROJ_ID>0 ORDER BY PROJ_ID")
            session["domain"] = pr[0][0] if pr else "TANGGUH"
        except Exception:
            session["domain"] = "TANGGUH"
    elif session["backend"] == "mssql":
        session["domain"] = "TLNG"
    else:
        session["domain"] = ENV.get("SPI_DOMAIN", "LNG")
    u = cs((request.form.get("username") or request.form.get("user") or "").strip()).upper()
    p = cs(request.form.get("password") or request.form.get("pass") or "")
    err = None
    if not u or not p:
        err = "Username and password are required"
        return render_tpl(LOGIN_HTML, admin_write_meta=Markup("{}"), err=err, **_login_ctx()), 401

    lock_key = f"{_client_ip()}|{u.upper()}"
    if _login_locked(lock_key):
        err = "Too many failed attempts. Try again later."
        return render_tpl(LOGIN_HTML, admin_write_meta=Markup("{}"), err=err, **_login_ctx()), 429

    try:
        if u.upper() == "DBA":
            u_filter = "(SYSTEM_ADMIN_FLG IN ('1', 'Y', 'T') OR UPPER(RTRIM(IN_USER_NAME))='ADMIN')"
        else:
            u_filter = f"(UPPER(RTRIM(IN_USER_NAME))=UPPER('{u}') OR (UPPER(RTRIM(USER_NAME))=UPPER('{u}') AND (IN_USER_NAME IS NULL OR RTRIM(IN_USER_NAME)='')))"

        # Check SPI_DBAMN catalog users first (SSOT for SPI administration & thick-client users)
        iu_admin = q(f"SELECT USER_ID, RTRIM(USER_NAME), RTRIM(IN_USER_NAME), RTRIM(USER_PASSWORD), RTRIM(SYSTEM_ADMIN_FLG) "
                     f"FROM SPI_DBAMN.INTOOLS_USER "
                     f"WHERE {u_filter}")
        # Check domain users
        iu = q(f"SELECT USER_ID, RTRIM(USER_NAME), RTRIM(IN_USER_NAME), RTRIM(USER_PASSWORD), RTRIM(SYSTEM_ADMIN_FLG) "
               f"FROM <DOMAIN>.INTOOLS_USER "
               f"WHERE {u_filter}") if not iu_admin else []

        candidate_rows = iu_admin or iu
        matched = None
        for row in candidate_rows:
            db_pass = row[3] or ""
            if db_pass == p:
                matched = row
                break

        if not matched:
            _login_fail(lock_key)
            err = "Invalid username or password"
            return render_tpl(LOGIN_HTML, admin_write_meta=Markup("{}"), err=err, **_login_ctx()), 401

        uid = matched[0]
        su = u if u.upper() == "DBA" else (matched[2] or matched[1] or u)
        sys_admin = matched[4] in ("1", "Y", "T")

        # Resolve group, project admin flag, and effective permissions from PROJECT_USER and GROUP_PRIVILEGY
        pu = q(f"SELECT pu.USER_ID, RTRIM(pu.USER_NAME), RTRIM(pu.USER_PASSWORD), "
               f"RTRIM(pu.PROJECT_ADMIN_FLG), RTRIM(g.USER_GROUP_NAME), RTRIM(g.GROUP_LEVEL), pu.GROUP_ID "
               f"FROM <DOMAIN>.PROJECT_USER pu "
               f"LEFT JOIN <DOMAIN>.USER_GROUP g ON pu.GROUP_ID=g.GROUP_ID "
               f"WHERE pu.USER_ID = '{uid}'")

        proj_admin = False
        group_name = ""
        can_write = False
        if pu:
            p_row = pu[0]
            proj_admin = p_row[3] in ("1", "Y", "T") or p_row[5] == "0"
            group_name = p_row[4]
            group_id = p_row[6]
            if group_id:
                # Check whether group has write/modify rights on core engineering entities (e.g. Tag, Loop)
                priv = q(f"SELECT COUNT(*) FROM <DOMAIN>.GROUP_PRIVILEGY "
                         f"WHERE GROUP_ID={group_id} AND ENTITY_ID IN (1, 2) AND PRIVILEGY IN ('2', '3')")
                if priv and priv[0][0] and int(priv[0][0]) > 0:
                    can_write = True

        session["group"] = group_name
        # User has write/edit access ONLY if system admin, project admin, or group has modify rights
        admin = sys_admin or proj_admin or can_write

        session.permanent = True
        session["user"], session["uid"], session["admin"] = su, uid, admin
        session["sys_admin"] = bool(sys_admin)
        session["proj_admin"] = bool(proj_admin)
        session["allowed_domains"] = get_user_domains(uid, bool(sys_admin))
        if "domain" not in session or session["domain"] not in session["allowed_domains"]:
            session["domain"] = session["allowed_domains"][0] if session["allowed_domains"] else "LNG"
        session["unit"] = ""
        session["need_open"] = True
        _login_ok(lock_key)
        return redirect("/")
    except Exception as e:
        app.logger.error(f"Login error for user {u}: {e}")
        srv = session.get("backend") or "oracle"
        db = session.get("database") or ""
        dom = session.get("domain") or ""
        err = _db_down_error(e, srv, db) or "Login gagal. Periksa user dan password."
        session.clear()
        session["backend"] = srv
        if db:
            session["database"] = db
        if dom:
            session["domain"] = dom
        return render_tpl(LOGIN_HTML, admin_write_meta=Markup("{}"), err=err, **_login_ctx()), 200

@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.get("/")
def index():
    if "user" not in session:
        return redirect("/login")

    cur_env, cur_domain = get_env_and_domain()

    if session.get("need_open", False) or not session.get("unit"):
        session["need_open"] = False
        user_doms = session.get("allowed_domains") or get_user_domains(session.get("uid"), session.get("sys_admin", False))
        allunits = []
        for d in user_doms:
            try:
                e = dict(cur_env)
                e["SPI_DOMAIN"] = d
                e["SPI_DOMAIN_LOGIN"] = d
                e["SPI_DOMAIN_PASS"] = f"{d}PASS"
                rows = spi_query(f"""
                    SELECT '{d}', p.PLANT_ID, RTRIM(p.PLANT_NAME),
                           a.AREA_ID, RTRIM(a.AREA_NAME),
                           u.UNIT_ID, RTRIM(u.UNIT_NAME)
                    FROM {d}.PLANT_AREA_UNIT u
                    JOIN {d}.PLANT_AREA a ON u.AREA_ID=a.AREA_ID
                    JOIN {d}.PLANT p ON a.PLANT_ID=p.PLANT_ID
                    WHERE a.AREA_ID>1 AND u.UNIT_ID>1
                    ORDER BY p.PLANT_NAME, a.AREA_NAME, u.UNIT_NAME
                """, e)
                if isinstance(rows, list):
                    allunits.extend([[clean_val(c) for c in r] for r in rows if isinstance(r, list) and not any("Msg " in str(c) for c in r)])
            except Exception as e:
                app.logger.error(f"Failed to load units for {d}: {e}")
        return render_tpl(PICKER_HTML, units=allunits, user=session.get("user"),
                          domain=cur_domain, cur_unit=current_unit(), domains=user_doms)

    info = unit_info(current_unit()) or {"path": "", "unit": f"Unit {current_unit()}", "unit_id": current_unit()}
    return render_tpl(SHELL_HTML, domain=cur_domain, info=info, user=session.get("user"),
                      admin=can_edit(), sys_admin=bool(session.get("sys_admin", False)),
                      proj_admin=bool(session.get("proj_admin", False)),
                      group=session.get("group", ""), css=CSS)

@app.post("/api/select_unit")
def api_select_unit():
    dom = request.form.get("domain")
    _allowed = [str(x).upper() for x in (session.get("allowed_domains") or ["TLNG", "LNG"])]
    if dom and dom.upper() in _allowed:
        session["domain"] = dom.upper()
    uid = request.form.get("unit_id")
    src = request.form.get("source", "")
    if uid and UNIT_RE.match(uid):
        session["unit"] = uid
        # active_unit = unit pemilih (selector/login), bukan unit yang dipointing di tree.
        if src != "tree":
            session["active_unit"] = uid
        session["need_open"] = False
        return jsonify({"ok": True, "unit_id": uid, "domain": session.get("domain")})
    return jsonify({"ok": False, "err": "Invalid unit ID"}), 400

@app.post("/unit/clear")
def unit_clear():
    session["need_open"] = True
    session.pop("plant_area_filter", None)
    session.pop("plant_filter_cleared", None)
    return redirect("/")


@app.post("/api/report/ede/save")
def api_report_ede_save():
    """Commit edited Instrument List cells. Whitelisted direct columns only. Batch per tag: auto-rev + auto-remark."""
    if not session.get("user"):
        return jsonify(ok=False, error="Login diperlukan"), 401
    if not can_edit():
        return jsonify(ok=False, error="Akses edit tidak tersedia"), 403
    try:
        from reports.render_report import EDE_EDITABLE, EDE_LOOKUP_SQL
    except Exception as exc:
        return jsonify(ok=False, error=str(exc)), 500
    body = request.get_json(silent=True) or {}
    edits = body.get("edits") or []
    kind = str(body.get("kind") or "instrument_list")
    try:
        from reports.render_report import EDE_EDITABLE, EDE_WRITABLE, EDE_LOOKUP_SQL, load_overlay
        sql_map = (load_overlay(kind) or {}).get("sql_ede") or {}
    except Exception as exc:
        return jsonify(ok=False, error=str(exc)), 500
    if not isinstance(sql_map, dict):
        return jsonify(ok=False, error="sql_ede harus object JSON"), 400
    if not isinstance(edits, list) or len(edits) > 500:
        return jsonify(ok=False, error="edits harus array maks. 500 item"), 400
    cur_env, _cur_domain = get_env_and_domain()
    _pressure_codes = None
    saved, skipped = 0, []
    numeric = {"rng_min", "rng_max"}
    
    # --- Group edits by CMPNT_ID (one transaction per tag) ---
    cid_edits = {}
    for e in edits:
        if not isinstance(e, dict):
            skipped.append({"reason": "format item salah"})
            continue
        field = str(e.get("field") or "")
        if field not in EDE_EDITABLE:
            skipped.append({"field": field, "reason": "field bukan EDE writable"})
            continue
        try:
            cid = int(str(e.get("id") or "").strip())
        except (TypeError, ValueError):
            skipped.append({"field": field, "reason": "cmpnt_id tidak valid"})
            continue
        raw_val = str(e.get("value") if e.get("value") is not None else "").strip()
        val = None if raw_val == "__NULL__" else raw_val
        if val is not None and len(val) > 400:
            skipped.append({"field": field, "reason": "nilai terlalu panjang"})
            continue
        if field == "interlock" and val is not None:
            val = val[:22]
        if field == "uom" and val is not None:
            parts = val.rsplit("|", 1)
            base, flag = (parts[0], parts[1]) if len(parts) == 2 else ("", "")
            if not base or flag not in {"D", "G", "A"}:
                skipped.append({"field": field, "id": cid,
                                "reason": "UOM harus dipilih dari daftar"})
                continue
            if flag in {"G", "A"}:
                if _pressure_codes is None:
                    try:
                        q = auto_qualify(
                            "SELECT UOM_CODE FROM <DOMAIN>.UNIT_OF_MEASURE "
                            "WHERE UOM_TYPE='PR' AND ISNULL(UOM_ENABLE_FLG,'Y')='Y'",
                            _cur_domain, cur_env)
                        _pressure_codes = {
                            str(r[0]).strip() for r in (spi_query(q, env=cur_env) or [])
                        }
                    except Exception:
                        _pressure_codes = set()
                if base not in _pressure_codes:
                    skipped.append({"field": field, "id": cid,
                                    "reason": "G/A hanya untuk satuan tekanan"})
                    continue
        if field in numeric and val is not None:
            try:
                val = float(val)
            except ValueError:
                skipped.append({"field": field, "reason": "nilai harus angka"})
                continue
        if field in EDE_LOOKUP_SQL:
            default_sql = EDE_LOOKUP_SQL[field]
        else:
            table, col = EDE_WRITABLE[field]
            sets = f"{col}=:val"
            if table == "COMPONENT":
                sets += ", CHG_STATUS='M'"
            default_sql = f"UPDATE <DOMAIN>.{table} SET {sets} WHERE CMPNT_ID=:cid"
        sql = str(sql_map.get(field) or default_sql)
        if sql != default_sql:
            low = sql.lower().lstrip()
            binds = set(re.findall(r":([A-Za-z0-9_]+)", sql))
            if (not low.startswith("update") or ";" in sql
                    or binds != {"val", "cid"}
                    or re.search(r"\b(delete|insert|drop|alter|truncate|exec|merge)\b", low)):
                skipped.append({"field": field, "id": cid,
                                "reason": "sql_ede tidak aman (UPDATE + :val/:cid hanya)"})
                continue
        if cid not in cid_edits:
            cid_edits[cid] = []
        cid_edits[cid].append({"field": field, "val": val, "sql": sql})
    
    # --- Process each tag once ---
    for cid, tag_edits in cid_edits.items():
        try:
            # Fetch old values for all fields
            old_vals = {}
            for e in tag_edits:
                field = e["field"]
                if field in EDE_WRITABLE:
                    t, c = EDE_WRITABLE[field]
                    if t in ("COMPONENT", "UDF_COMPONENT"):
                        q = auto_qualify(f"SELECT {c} FROM <DOMAIN>.{t} WHERE CMPNT_ID={cid}", _cur_domain, cur_env)
                        r = spi_query(q, env=cur_env)
                        if r and r[0]:
                            old_vals[field] = str(r[0][0]) if r[0][0] is not None else ""
            
            # Execute all updates
            for e in tag_edits:
                spi_exec_params(e["sql"], {"val": e["val"], "cid": cid}, env=cur_env)
            
            # Build concise remark (exclude rev and remark fields from triggering auto-rev/remark)
            parts = []
            cal_min = cal_max = cal_uom = None
            for e in tag_edits:
                field = e["field"]
                val = e["val"]
                old = old_vals.get(field, "")
                if val is not None and val != old:
                    # Skip auto-remark/rev for manual rev/remark edits
                    if field in ("rev", "remark"):
                        continue
                    if field == "rng_min":
                        cal_min = val
                    elif field == "rng_max":
                        cal_max = val
                    elif field == "uom":
                        cal_uom = val
                    else:
                        parts.append(f"{field}: {old} \u2192 {val}")
            
            if cal_min is not None or cal_max is not None:
                uom_disp = cal_uom or old_vals.get("uom", "")
                lo = cal_min if cal_min is not None else old_vals.get("rng_min", "")
                hi = cal_max if cal_max is not None else old_vals.get("rng_max", "")
                parts.append(f"Calib. Range: {lo}-{hi} {uom_disp}")
            
            if parts:
                remark_text = "; ".join(parts)
                upd_r = auto_qualify(f"UPDATE <DOMAIN>.COMPONENT SET REMARK1=COALESCE(REMARK1,'') + '; ' + :rem, CHG_STATUS='M' WHERE CMPNT_ID={cid}", _cur_domain, cur_env)
                spi_exec_params(upd_r, {"rem": remark_text}, env=cur_env)
            
            # Check if any non-rev/remark field was actually changed
            has_real_change = False
            for e in tag_edits:
                field = e["field"]
                val = e["val"]
                old = old_vals.get(field, "")
                if val is not None and val != old and field not in ("rev", "remark"):
                    has_real_change = True
                    break
            
            # Increment revision preserving format (Z01->Z02, 4->5, A01->A02) - only if real changes
            if has_real_change:
                rev_q = auto_qualify(f"SELECT UDF_C35 FROM <DOMAIN>.UDF_COMPONENT WHERE CMPNT_ID={cid}", _cur_domain, cur_env)
                r = spi_query(rev_q, env=cur_env)
                if r and r[0]:
                    cur_rev = str(r[0][0]).strip()
                    m = re.match(r"([A-Za-z]*)(\d+)$", cur_rev)
                    if m:
                        prefix, num = m.group(1), int(m.group(2))
                        next_rev = f"{prefix}{num+1:02d}"
                    else:
                        next_rev = "1"
                    upd_rev = auto_qualify(f"UPDATE <DOMAIN>.UDF_COMPONENT SET UDF_C35=:rv WHERE CMPNT_ID={cid}", _cur_domain, cur_env)
                    spi_exec_params(upd_rev, {"rv": next_rev}, env=cur_env)
            
            saved += len(tag_edits)
        except Exception as exc:
            skipped.append({"field": tag_edits[0]["field"] if tag_edits else "", "id": cid, "reason": str(exc)[:180]})
    append_audit("ede_report", str(body.get("unit") or ""), {"saved": saved, "skipped": skipped})
    return jsonify(ok=not skipped, saved=saved, skipped=skipped)


# ------------------------------------------------------------ report routes
# One runtime for tree right-click and AI chat. Scope always normalized server-side.
@app.route("/report/<kind>", methods=["GET", "POST"])
def report_view(kind):
    if "user" not in session:
        return redirect("/login")
    if not web_report_enabled():
        return "Report runtime dinonaktifkan (WEB_REPORT_ENABLED=false)", 501
    spec = _REPORTS.get(kind)
    if not spec:
        return "Report tidak dikenal", 404
    try:
        scope = _normalize_scope(request.args.get("f", "{}"), spec["allowed_filters"])
    except Exception as e:
        return f"Scope tidak valid: {e}", 400
    rev = request.args.get("rev") or session.get("report_rev:" + kind) or None
    if request.args.get("raw") == "1":
        try:
            import base64
            from reports.render_report import render_html
            ov = None
            pv = request.form.get("preview") if request.method == "POST" else ""
            if pv:
                ov = json.loads(pv)
            else:
                pv = request.args.get("preview") or ""
                if pv:
                    ov = json.loads(base64.b64decode(pv).decode("utf-8"))
            if ov is not None:
                err = _overlay_validate(ov)
                if err:
                    return f"Preview overlay tidak valid: {err}", 400
            theme = request.args.get("theme") if request.args.get("theme") in ("dark", "light") else None
            blank = request.args.get("blank") == "1"
            db_env, _dom = get_env_and_domain()
            rschema = ("TLNG" if str(db_env.get("SPI_BACKEND") or "").lower() == "mssql"
                       else (db_env.get("SPI_DOMAIN") or "LNG"))
            if blank and not (scope or {}).get("filters"):
                au = session.get("active_unit") or session.get("unit")
                if au:
                    scope = {"filters": [{"f": "unit_num", "op": "eq", "v": [str(au)]}],
                             "mode": "all"}
            body = render_html(kind, scope=scope, rev=rev, schema=rschema,
                               overlay=ov, theme=theme, blank=blank, db_env=db_env)
        except Exception as e:
            return f"Report gagal: {e}", 500
        return body, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store, must-revalidate"}

    q = "?f=" + quote(json.dumps(scope), safe="") + ("&rev=" + quote(rev, safe="") if rev else "")
    src = "/report/" + quote(kind, safe="") + q + "&raw=1"
    title = spec["label"] + " — " + _scope_label(scope)
    return f"""<div class="report-host" data-kind="{kind}" data-scope="{quote(json.dumps(scope), safe='')}">
<style>
.report-host{{display:flex;flex-direction:column;height:100%;min-height:0;background:#eef2f6}}
.report-toolbar{{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid #c8d2de;background:#fff;font:13px Arial,sans-serif;flex:0 0 auto}}
.report-toolbar .rt-title{{font-weight:700;margin-right:auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.report-toolbar button{{padding:5px 11px;border:1px solid #b9c5d2;border-radius:4px;background:#f7f9fc;cursor:pointer}}
.report-toolbar .rt-legend{{display:inline-flex;align-items:center;gap:4px;color:#4a5b6d;white-space:nowrap}}
.report-toolbar .rt-swatch{{width:11px;height:11px;display:inline-block;border-radius:2px;background:#eaf3ff}}
.report-toolbar .rt-swatch.chg{{background:#fff0d6}}
.dark-theme .report-toolbar{{background:#1b2530;border-color:#35465a;color:#dbe4ee}}
.dark-theme .report-toolbar button{{background:#263342;border-color:#43546a;color:#dbe4ee}}
.dark-theme .report-toolbar .rt-legend{{color:#aebdcc}}
.dark-theme .report-toolbar .rt-swatch{{background:#123455}}
.dark-theme .report-toolbar .rt-swatch.chg{{background:#3d2a12}}
.report-host iframe{{flex:1 1 auto;width:100%;border:0;background:#fff}}
.dark-theme .report-host iframe{{background:#12161c}}
</style>
<div class="report-toolbar"><span class="rt-title">{title}</span>
<span class="rt-legend"><i class="rt-swatch"></i>EDE</span>
<span class="rt-legend"><i class="rt-swatch chg"></i>belum disimpan</span>
<button onclick="edeSave(this)" title="Simpan hanya sel yang berubah">Simpan EDE</button>
<button onclick="reportPrint(this)">Print PDF</button>
<button onclick="reportRefresh(this)">Refresh</button>
<button onclick="reportClose(this)">Close</button></div>
<iframe title="{title}" data-src="{src}" src="{src}" onload="reportSyncTheme(this)"></iframe></div>"""


@app.post("/api/report/rev/<kind>")
def api_report_rev(kind):
    if "user" not in session:
        return jsonify(ok=False, error="Login diperlukan"), 401
    if kind not in OVERLAY_ALLOWED:
        return jsonify(ok=False, error="Report tidak dikenal"), 404
    import re as _re
    rev = str((request.get_json(silent=True) or {}).get("rev") or "").strip().upper()
    if rev and not _re.fullmatch(r"[A-Z0-9]{1,6}", rev):
        return jsonify(ok=False, error="Format REV tidak valid"), 400
    key = "report_rev:" + kind
    if rev:
        session[key] = rev
    else:
        session.pop(key, None)
    append_audit("report_rev", kind, {"rev": rev or None})
    return jsonify(ok=True, rev=rev or None)


# ------------------------------------------------------------ admin report overlay
# Admin edits a JSON config, never the Jinja/CSS file. Only instrument_list is
# exposed. Backup + audit keep the config reversible.
OVERLAY_ALLOWED = set(_REPORTS)

def _overlay_file(kind):
    from reports.render_report import overlay_path
    return overlay_path(kind)

def _overlay_validate(cfg):
    if not isinstance(cfg, dict):
        return "Config harus object JSON"
    for g in ("line", "font", "orient", "layout"):
        if g in cfg and not isinstance(cfg[g], dict):
            return f"{g} harus object"
    for k in ("columns", "titleblock_widths"):
        if k in cfg:
            v = cfg[k]
            sizes = range(1, 41) if k == "columns" else (4,)
            if not isinstance(v, list) or len(v) not in sizes or not all(isinstance(x, (int, float)) and x > 0 for x in v):
                return (f"{k} harus array angka positif (1..40 item)" if k == "columns"
                        else f"{k} harus 4 angka positif")
    if "logos" in cfg:
        lg = cfg["logos"]
        if not isinstance(lg, dict):
            return "logos harus object"
        for k in ("client", "contractor", "symbol"):
            v = lg.get(k) or ""
            if not isinstance(v, str):
                return f"logos.{k} harus teks"
            if len(v) > 1500000:
                return f"logos.{k} terlalu besar"
            if v and not (v.startswith("data:image/") or v.startswith("http://")
                          or v.startswith("https://") or v.startswith("/")):
                return f"logos.{k} harus URL, /path, atau data:image/..."
    if "client" in cfg:
        v = cfg["client"] or ""
        if not isinstance(v, str):
            return "client harus teks"
    if "header_footer" in cfg:
        hf = cfg["header_footer"]
        if not isinstance(hf, dict):
            return "header_footer harus object"
        if "revision_in" in hf and hf["revision_in"] not in ("header", "footer", "both"):
            return "header_footer.revision_in harus header/footer/both"
    if "grid" in cfg:
        g = cfg["grid"]
        if not isinstance(g, list) or not (1 <= len(g) <= 30):
            return "grid harus array 1..30 kolom"
        for c in g:
            if not isinstance(c, dict):
                return "setiap grid harus object"
            for k in ("h", "d"):
                v = c.get(k)
                if not isinstance(v, list) or len(v) != 3:
                    return f"grid.{k} harus 3 baris"
            if not isinstance(c.get("w"), (int, float)) or c["w"] <= 0:
                return "grid.w harus angka positif"
            if "align" in c and c["align"] not in ("left", "center", "right", "justify"):
                return "grid.align hanya left/center/right/justify"
            if "valign" in c and c["valign"] not in ("top", "middle", "bottom"):
                return "grid.valign hanya top/middle/bottom"
            if "wrap" in c and not isinstance(c["wrap"], bool):
                return "grid.wrap harus checkbox"
            dspan = c.get("dspan", 1)
            if not isinstance(dspan, int) or dspan not in (1, 3):
                return "grid.dspan hanya 1 atau 3"
            for kk in ("hrs", "drs", "hcs", "dcs"):
                if kk in c:
                    vv = c[kk]
                    if (not isinstance(vv, list) or len(vv) != 3
                            or any(not isinstance(x, int) or x < 0 or x > 17 for x in vv)):
                        return f"grid.{kk} harus 3 angka 0..17"
            if k == "columns" and len(v) != 17:
                return "columns harus 17 lebar kolom"
            if k == "titleblock_widths" and len(v) != 4:
                return "titleblock_widths harus 4 lebar"
    for kk in ("sql_report", "sql_ede"):
        if kk in cfg and cfg[kk] not in (None, "", {}):
            vv = cfg[kk]
            checks = [vv] if kk == "sql_report" else (
                [vv[k] for k in vv] if isinstance(vv, dict) else [vv])
            if any(not isinstance(s, str) or ";" in s or
                   not re.match(r"^\s*(SELECT|WITH|UPDATE)\b", s, re.I)
                   for s in checks):
                return f"{kk} harus statement SQL tunggal tanpa titik koma"
    if "fields" in cfg and not isinstance(cfg["fields"], dict):
        return "fields harus object"
    if "lookups" in cfg:
        lk = cfg["lookups"]
        if not isinstance(lk, dict) or not all(isinstance(x, list) for x in lk.values()):
            return "lookups harus object berisi array"
    return None

def _overlay_slots(kind):
    from reports.render_report import REPORTS, TPL_DIR
    try:
        s = (TPL_DIR / REPORTS[kind]["template"]).read_text(encoding="utf-8")
    except (OSError, KeyError):
        return [], []
    fields = sorted(set(re.findall(r'data-field="([^"]+)"', s)))
    looks = sorted(set(re.findall(r'data-lookup="([^"]+)"', s)))
    return fields, looks

OVERLAY_EDITOR = """<!doctype html><html><head><meta charset="utf-8"><title>Report Template Overlay — {{ kind }}</title>
<style>
html{height:100%;overflow-y:auto;background:#f5f7fa}
body{font:13px Arial;margin:0;padding:10px 12px 18px;min-height:100%;box-sizing:border-box;background:#f5f7fa;color:#222}
h3{margin:0 0 8px}button{padding:6px 12px;font-size:13px;cursor:pointer;margin:2px}
.msg{padding:8px;margin:8px 0}.ok{background:#e7f7ec}.err{background:#fdeaea}
small{color:#555}details{background:#fff;border:1px solid #ccd;padding:10px 14px;margin:10px 0}summary{cursor:pointer;font-weight:bold}
table{border-collapse:collapse;margin:8px 0;font-size:12px}td,th{border:1px solid #ccd;padding:3px 5px;vertical-align:top}
th{background:#eef2f7;text-align:left}code{background:#eef2f7;padding:1px 4px;font:12px monospace}
.slots{font:12px/1.7 monospace;word-break:break-word}
#gridWrap{overflow-x:auto;overflow-y:hidden;max-width:100%;box-sizing:border-box;background:#fff;border:1px solid #ccd;padding:8px}
#grid{width:max-content;min-width:100%}
#grid td input[type=text]{width:92px;font:11px monospace;padding:2px}
#grid td input.w{width:52px}#grid td select{font:11px Arial}
#preview{width:100%;height:430px;max-width:100%;box-sizing:border-box;border:1px solid #ccd;background:#fff;margin-top:8px}
.bar{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:8px 0}
textarea{width:100%;font:11px/1.4 monospace;padding:6px;box-sizing:border-box}
.hint{font-size:12px;color:#555}
.table-logo td{padding:4px 6px}.table-logo input[type=text]{width:340px;font:11px monospace;padding:3px}
.table-logo input[type=file]{font:11px Arial;max-width:170px}
</style></head><body>
<h3>Report Template Overlay — {{ kind }}</h3>
<p><small>Edit lewat tabel, lalu <b>Simpan dari form</b>. Pratinjau langsung memakai konfigurasi di form, bukan file tersimpan. JSON tetap tersedia sebagai mode lanjutan.</small></p>
{% if msg %}<div class="msg {{ cls }}">{{ msg }}</div>{% endif %}
<div class="bar"><button onclick="addCol()">+ Tambah kolom</button>
<button onclick="syncAndSave()">Simpan dari form</button>
<button onclick="refreshPreview()">Refresh pratinjau</button>
<button onclick="move(-1)">↑ Naik</button><button onclick="move(1)">↓ Turun</button>
<button onclick="delCol()">Hapus kolom</button>
<select id="selCol"></select></div>
<div id="gridWrap"><table id="grid"><thead><tr>
<th>Kolom</th><th>Width %</th><th>Header 1</th><th>Header 2</th><th>Header 3</th>
<th>Data 1</th><th>Data 2</th><th>Data 3</th><th>Data rowspan</th><th>Header span</th><th>Data span</th><th>Header colspan</th><th>Data colspan</th><th>V Align</th><th>H Align</th><th>Wrap</th><th>Sembunyi</th>
</tr></thead><tbody></tbody></table></div>
<details open><summary>Logo Header 1 — kolom 1 client, kolom 2 contractor</summary>
<p class="hint">Isi URL, <code>/path</code>, atau pilih file PNG/JPG (disimpan sebagai data URL di overlay JSON). Kosongkan untuk tanpa logo.</p>
<table class="table-logo"><tr><th>Client logo (kolom 1)</th><th>Contractor logo (kolom 2)</th></tr><tr>
<td><input id="logoClient" type="text" spellcheck="false" placeholder="https://… atau data:image/png;base64,…"><br><input id="logoClientFile" type="file" accept="image/*" onchange="logoFile(this,'logoClient')"></td>
<td><input id="logoContractor" type="text" spellcheck="false" placeholder="https://… atau data:image/png;base64,…"><br><input id="logoContractorFile" type="file" accept="image/*" onchange="logoFile(this,'logoContractor')"></td>
</tr></table></details>
<iframe id="preview" name="preview" title="Pratinjau"></iframe>
<details open><summary>SQL report &amp; SQL EDE (terhubung WebSPI)</summary>
<p class="hint">Kosongkan untuk memakai SQL bawaan generator. Bind report: <code>:unit_num</code>, <code>:w0_0</code>… Bind EDE: <code>:val</code>, <code>:cid</code>. <code>&lt;DOMAIN&gt;</code> diganti schema saat eksekusi.</p>
<label>SQL Report<br><textarea id="sqlReport" data-sql="report" rows="12" spellcheck="false">{{ sql_report_value|e }}</textarea></label>
{% for f, s in sql_ede_value.items() %}
<label>SQL EDE — {{ f }}<br><textarea data-sql-ede="{{ f }}" rows="3" spellcheck="false">{{ s|e }}</textarea></label>
{% endfor %}
</details>
<details><summary>JSON lanjutan + panduan</summary>
<small>Template HTML/Jinja tidak disunting. File lama disimpan sebagai <code>.overlay.bak.json</code>. Perubahan dipakai render berikutnya tanpa restart.</small>
<table>
<tr><th>Key</th><th>Fungsi</th><th>Contoh</th></tr>
<tr><td><code>line</code></td><td>Tebal garis tepi / dalam / fokus.</td><td><code>"outer":"1pt"</code></td></tr>
<tr><td><code>font</code></td><td>Font sel / header / titleblock.</td><td><code>"cell":"7pt/1.05 Arial"</code></td></tr>
<tr><td><code>orient</code></td><td>Arah teks status / calibration.</td><td><code>"status":"vertical"</code></td></tr>
<tr><td><code>layout</code></td><td>Margin sheet, gap loop, tinggi baris.</td><td><code>"loop_gap":"0.3mm"</code></td></tr>
<tr><td><code>titleblock_widths</code></td><td>4 angka persen Project/Rev/Doc/Unit.</td><td><code>[52,16,14,18]</code></td></tr>
<tr><td><code>logos</code></td><td>Logo client &amp; contractor di Header 1 kolom 1/2.</td><td><code>{"client":"/static/client.png","contractor":"data:image/png;base64,..."}</code></td></tr>
<tr><td><code>fields</code></td><td>Petakan slot → kunci data.</td><td><code>"signal":"io_type"</code></td></tr>
<tr><td><code>hcs</code> / <code>dcs</code></td><td>Gabung lebih dari 1 kolom (header / data), per 3 subrow.</td><td><code>"dcs":[2,0,1]</code></td></tr>
<tr><td><code>sql_report</code> / <code>sql_ede</code></td><td>SQL override yang dipakai renderer / EDE WebSPI. Kosong = bawaan generator.</td><td><code>"sql_ede":{"service":"UPDATE ... :val ... :cid"}</code></td></tr>
<tr><td><code>lookups</code></td><td>Pilihan dropdown per slot.</td><td><code>"signal":["4-20mA"]</code></td></tr>
<tr><td><code>grid</code></td><td>Struktur kolom: h=data header 3 baris, d=slot data 3 baris, w=lebar %, dspan=1/3, hrs=span header per baris, hidden=sembunyikan.</td><td><code>"hrs":[3,0,0],"hcs":[2,0,1]</code></td></tr>
</table>
<p><b>Slot data</b><br><span class="slots">{{ slots|join(', ') }}</span></p>
<p><b>Slot dropdown</b><br><span class="slots">{{ looks|join(', ') if looks else '—' }}</span></p>
<p><small>Kolom bisa ditambah/dihapus lewat tabel. Isi <code>Data</code> memakai slot di atas; field yang bisa ditulis ulang (EDE) ditandai biru bertitik di report. Kunci data baru tetap harus ditambahkan di generator dulu.</small></p>
<form method="post" id="jsonForm"><input type="hidden" name="raw" value="1"><textarea name="cfg" id="cfg" spellcheck="false" style="width:100%;height:38vh;font:12px/1.5 monospace;padding:10px;box-sizing:border-box">{{ cfg }}</textarea><br>
<button type="submit">Simpan JSON apa adanya</button> <button type="button" onclick="loadJSON()">Muat JSON ke form</button></form>
</details>
<script id="seed" type="application/json">{{ seed|safe }}</script>
<script>
var CFG=JSON.parse(document.getElementById('seed').textContent);
var SLOTS={{ slots_json|safe }};
var SCOPE={{ scope_json|safe }};
var SELECTED=0;
function readLogos(){var c=document.getElementById('logoClient'),k=document.getElementById('logoContractor');return {client:(c?c.value:'').trim(),contractor:(k?k.value:'').trim()};}
function initLogos(){var L=CFG.logos||{};document.getElementById('logoClient').value=L.client||'';document.getElementById('logoContractor').value=L.contractor||'';}
function logoFile(inp,id){var f=inp.files&&inp.files[0];if(!f)return;if(f.size>512*1024){alert('Logo maks 512 KB');inp.value='';return;}var r=new FileReader();r.onload=function(){document.getElementById(id).value=r.result;refreshPreview();};r.readAsDataURL(f);}
function val(i,n,d){var x=document.querySelector('[data-i="'+i+'"][data-n="'+n+'"]');return x?x.value:(d||'');}
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function renderGrid(){
  var g=CFG.grid||[], tb=document.querySelector('#grid tbody'), sel=document.getElementById('selCol');
  tb.innerHTML='';sel.innerHTML='';
  g.forEach(function(c,i){
    var tr=document.createElement('tr');
    var inp=function(n,v,w){return '<input type="text" data-i="'+i+'" data-n="'+n+'" class="'+(w||'')+'" value="'+esc(v)+'">';};
    var opt=function(n,vals,v){return '<select data-i="'+i+'" data-n="'+n+'">'+vals.map(function(x){return '<option value="'+x+'"'+(x===v?' selected':'')+'>'+x+'</option>';}).join('')+'</select>';};
    var leftCls=['lc','c-tag','c-parent','c-svc','c-ins','c-pid','c-fac','c-remark'];
    var effA=c.align||(leftCls.some(function(x){return (c.cls||'').split(' ').indexOf(x)>=0})?'left':'center');
    var effV=c.valign||'middle';
    var h=c.h||['','',''],d=c.d||['','',''],hrs=c.hrs||[1,1,1];
    tr.innerHTML='<td>'+(i+1)+'</td><td>'+inp('w',c.w,'w')+'</td>'+
      '<td>'+inp('h0',h[0])+'</td><td>'+inp('h1',h[1])+'</td><td>'+inp('h2',h[2])+'</td>'+
      '<td><input list="slotList" data-i="'+i+'" data-n="d0" value="'+esc(d[0])+'"></td>'+
      '<td><input list="slotList" data-i="'+i+'" data-n="d1" value="'+esc(d[1])+'"></td>'+
      '<td><input list="slotList" data-i="'+i+'" data-n="d2" value="'+esc(d[2])+'"></td>'+
      '<td><select data-i="'+i+'" data-n="dspan"><option value="1"'+(c.dspan===1?' selected':'')+'>1</option>'+
      '<option value="3"'+(c.dspan===3?' selected':'')+'>3</option></select></td>'+
      '<td>'+inp('hrs',hrs.join(','),'w')+'</td>'+
      '<td>'+inp('drs',(c.drs||[1,1,1]).join(','),'w')+'</td>'+
      '<td>'+inp('hcs',(c.hcs||[1,1,1]).join(','),'w')+'</td>'+
      '<td>'+inp('dcs',(c.dcs||[1,1,1]).join(','),'w')+'</td>'+
      '<td>'+opt('valign',['top','middle','bottom'],effV)+'</td>'+
      '<td>'+opt('align',['left','center','right','justify'],effA)+'</td>'+
      '<td><input type="checkbox" data-i="'+i+'" data-n="wrap"'+((c.wrap!==undefined?c.wrap:(c.cls||'').indexOf('c-remark')>=0)?' checked':'')+'></td>'+
      '<td><input type="checkbox" data-i="'+i+'" data-n="hidden"'+(c.hidden?' checked':'')+'></td>';
    tb.appendChild(tr);
    var o=document.createElement('option');o.value=i;o.textContent='Kolom '+(i+1);sel.appendChild(o);
  });
  if(g.length)sel.value=String(Math.min(SELECTED,g.length-1));
  var dl=document.getElementById('slotList');
  if(!dl){dl=document.createElement('datalist');dl.id='slotList';document.body.appendChild(dl);}
  dl.innerHTML=SLOTS.map(function(x){return '<option value="'+esc(x)+'">';}).join('');
}
function readGrid(){
  var g=CFG.grid||[];
  g.forEach(function(c,i){
    c.w=Number(val(i,'w',c.w))||5;
    c.h=[val(i,'h0',(c.h||[])[0]),val(i,'h1',(c.h||[])[1]),val(i,'h2',(c.h||[])[2])];
    c.d=[val(i,'d0',(c.d||[])[0]),val(i,'d1',(c.d||[])[1]),val(i,'d2',(c.d||[])[2])];
    var el=document.querySelector('[data-i="'+i+'"][data-n="dspan"]');c.dspan=Number(el?el.value:1);
    var hrs=document.querySelector('[data-i="'+i+'"][data-n="hrs"]');
    c.hrs=String(hrs?hrs.value:'1,1,1').split(',').map(function(x){return Math.max(0,parseInt(x,10)||0);});
    var drs=document.querySelector('[data-i="'+i+'"][data-n="drs"]');
    c.drs=String(drs?drs.value:'1,1,1').split(',').map(function(x){return Math.max(0,parseInt(x,10)||0);});
    var hcs=document.querySelector('[data-i="'+i+'"][data-n="hcs"]');
    c.hcs=String(hcs?hcs.value:'1,1,1').split(',').map(function(x){return Math.max(1,parseInt(x,10)||1);});
    var dcs=document.querySelector('[data-i="'+i+'"][data-n="dcs"]');
    c.dcs=String(dcs?dcs.value:'1,1,1').split(',').map(function(x){return Math.max(1,parseInt(x,10)||1);});
    var va=document.querySelector('[data-i="'+i+'"][data-n="valign"]');c.valign=va?va.value:'middle';
    var al=document.querySelector('[data-i="'+i+'"][data-n="align"]');c.align=al?al.value:'left';
    var wrp=document.querySelector('[data-i="'+i+'"][data-n="wrap"]');c.wrap=!!(wrp&&wrp.checked);
    var hid=document.querySelector('[data-i="'+i+'"][data-n="hidden"]');c.hidden=!!(hid&&hid.checked);
  });
  CFG.columns=g.filter(function(c){return !c.hidden;}).map(function(c){return c.w;});
  CFG.grid=g;
}
function addCol(){
  readGrid();CFG.grid.push({key:'custom'+(CFG.grid.length+1),w:5,h:['BARU','',''],d:['_kosong','',''],cls:'',dspan:1,hrs:[3,0,0],drs:[3,0,0],hcs:[1,1,1],dcs:[1,1,1],valign:'middle',align:'center',wrap:false,hidden:false});
  SELECTED=CFG.grid.length-1;renderGrid();refreshPreview();
}
function delCol(){
  readGrid();var i=Number(document.getElementById('selCol').value);
  if(CFG.grid.length<=1||!confirm('Hapus kolom '+(i+1)+'?'))return;
  CFG.grid.splice(i,1);SELECTED=Math.max(0,i-1);renderGrid();refreshPreview();
}
function move(dir){
  readGrid();var i=Number(document.getElementById('selCol').value),j=i+dir;
  if(j<0||j>=CFG.grid.length)return;
  var a=CFG.grid[i];CFG.grid[i]=CFG.grid[j];CFG.grid[j]=a;SELECTED=j;renderGrid();refreshPreview();
}
function refreshPreview(){
  readGrid();CFG.logos=readLogos();
  var q='?f='+encodeURIComponent(JSON.stringify(SCOPE||{filters:[],mode:'all'}))+'&raw=1';
  var form=document.getElementById('pvForm');
  if(!form){form=document.createElement('form');form.id='pvForm';form.method='post';form.target='preview';form.style.display='none';document.body.appendChild(form);}
  form.action='/report/{{ kind }}'+q;
  form.innerHTML='';
  var input=document.createElement('input');input.type='hidden';input.name='preview';input.value=JSON.stringify(CFG);
  form.appendChild(input);form.submit();
}
function syncAndSave(){
  readGrid();CFG.logos=readLogos();
  var sr=document.getElementById('sqlReport');
  if(sr)CFG.sql_report=sr.value.trim();
  var em={};document.querySelectorAll('[data-sql-ede]').forEach(function(t){em[t.getAttribute('data-sql-ede')]=t.value.trim();});
  if(Object.keys(em).length)CFG.sql_ede=em;
  document.getElementById('cfg').value=JSON.stringify(CFG,null,2);
  document.getElementById('jsonForm').submit();
}
function loadJSON(){
  try{CFG=JSON.parse(document.getElementById('cfg').value);SELECTED=0;renderGrid();refreshPreview();}
  catch(e){alert('JSON invalid: '+e);}
}
document.getElementById('selCol').addEventListener('change',function(){SELECTED=Number(this.value);});
document.querySelector('#grid tbody').addEventListener('input',refreshPreview);
document.querySelector('#grid tbody').addEventListener('change',refreshPreview);
renderGrid();initLogos();refreshPreview();
</script></body></html>"""

def _default_ede_sql() -> dict:
    from reports.render_report import EDE_WRITABLE, EDE_LOOKUP_SQL
    out = {}
    for field, (table, col) in EDE_WRITABLE.items():
        sets = f"{col}=:val" + (", CHG_STATUS='M'" if table == "COMPONENT" else "")
        out[field] = f"UPDATE <DOMAIN>.{table} SET {sets} WHERE CMPNT_ID=:cid"
    out.update(EDE_LOOKUP_SQL)
    return out


def _default_report_sql(kind, scope) -> str:
    try:
        import importlib
        spec = _REPORTS.get(kind) or {}
        mod = importlib.import_module(spec.get("module") or "")
        env = mod.load_env()
        schema = env.get("SPI_REPORT_SCHEMA") or env.get("SPI_DOMAIN", "")
        return mod.build_sql(schema, scope)
    except Exception as exc:
        return f"-- SQL otomatis tidak tersedia: {exc}\nSELECT 1 AS x"


def _overlay_page(kind, cfg_text, msg=None, cls="ok"):
    slots, looks = _overlay_slots(kind)
    try:
        obj = json.loads(cfg_text)
        if not isinstance(obj, dict):
            obj = {}
    except Exception:
        obj = {}
    from reports.render_report import default_grid
    obj.setdefault("grid", default_grid(obj))
    for c in obj["grid"]:
        if isinstance(c, dict):
            c.setdefault("hcs", [1, 1, 1])
            c.setdefault("dcs", [1, 1, 1])
    # Flat seed: editor saves this object verbatim. Wrapping it in {"cfg": ...}
    # nests the whole config on every save (cfg.cfg.cfg...).
    seed = json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")
    scope_raw = request.args.get("scope") or request.form.get("scope") or ""
    default_scope = {"filters": [], "mode": "all"}
    spec = _REPORTS.get(kind) or {}
    try:
        raw = json.loads(scope_raw) if scope_raw else {"filters": [{"f": "unit_num", "op": "eq", "v": ["010"]}], "mode": "all"}
        scope = _normalize_scope(raw, spec.get("allowed_filters"))
    except Exception:
        scope = default_scope
    sql_report_default = _default_report_sql(kind, scope)
    sql_ede_default = _default_ede_sql()
    return render_template("overlay_editor_grid.html", kind=kind, cfg=cfg_text,
                           slots=slots, looks=looks, seed=seed,
                           slots_json=json.dumps(slots), scope_json=json.dumps(scope),
                           sql_report_default=sql_report_default,
                           sql_ede_default=sql_ede_default,
                           sql_report_value=str(obj.get("sql_report") or sql_report_default),
                           sql_ede_value={**_default_ede_sql(), **(obj.get("sql_ede") or {})},
                           msg=msg, cls=cls)


def _overlay_page_datasheet(kind, cfg_text, msg=None, cls="ok"):
    """Overlay editor for datasheet reports (ds_rows based)."""
    try:
        obj = json.loads(cfg_text)
        if not isinstance(obj, dict):
            obj = {}
    except Exception:
        obj = {}
    # Ensure ds_rows exists
    obj.setdefault("ds_rows", [])
    # Get field names from sql_report column aliases
    sql_report = obj.get("sql_report") or _default_report_sql(kind, {"filters": [], "mode": "all"})
    fields = []
    import re
    for m in re.finditer(r'AS\s+(\w+)', sql_report, re.IGNORECASE):
        fields.append(m.group(1))
    # Deduplicate while preserving order
    seen = set()
    fields = [f for f in fields if not (f in seen or seen.add(f))]
    # Get sections order from ds_rows
    sections_order = []
    for row in obj.get("ds_rows", []):
        if row.get("section") and row["section"] not in sections_order:
            sections_order.append(row["section"])
    seed = json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")
    return render_template("overlay_editor_datasheet.html", kind=kind, cfg=cfg_text,
                           seed=seed,
                           fields_json=json.dumps(fields),
                           sections_order=json.dumps(sections_order),
                           msg=msg, cls=cls)


@app.get("/report/overlay")
def report_overlay_index():
    if "user" not in session:
        return redirect("/login")
    if not can_edit():
        return "Akses admin diperlukan", 403
    from html import escape as _esc
    rows = "".join(
        f'<li><a href="/report/overlay/{_esc(k)}">{_esc(spec["label"])}</a> '
        f'<small>({_esc(k)})</small></li>'
        for k, spec in _REPORTS.items()
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Report Template Overlay</title>
<style>body{{font:13px Arial;margin:24px;color:#222}}li{{margin:6px 0}}small{{color:#666}}</style></head>
<body><h3>Report Template Overlay — pilih report</h3><ul>{rows}</ul>
<p><a href="/">Kembali</a></p></body></html>"""

@app.get("/report/overlay/<kind>")
def report_overlay_get(kind):
    if "user" not in session:
        return redirect("/login")
    if not can_edit():
        return "Akses admin diperlukan", 403
    if kind not in OVERLAY_ALLOWED:
        return "Overlay belum tersedia untuk report ini", 404
    p = _overlay_file(kind)
    txt = p.read_text(encoding="utf-8") if p.exists() else "{}"
    if request.args.get("raw") != "1":
        from html import escape as _esc
        from urllib.parse import quote as _quote
        src = "/report/overlay/" + _quote(kind, safe="") + "?raw=1"
        return f"""<div class="ov-host"><style>
.ov-host{{display:flex;flex:1 1 auto;min-height:0;width:100%;overflow:hidden;background:#f5f7fa}}
.ov-host iframe{{flex:1 1 auto;width:100%;min-height:0;border:0;background:#fff}}
</style><iframe src="{src}" title="Report Template Overlay — {_esc(kind)}"></iframe></div>"""
    # Route to correct editor based on report kind
    datasheet_kinds = {"instrument_datasheet", "instrument_datasheet_302"}
    if kind in datasheet_kinds:
        print(f"[DEBUG] Calling _overlay_page_datasheet for {kind}")
        result = _overlay_page_datasheet(kind, txt, request.args.get("msg"), request.args.get("cls", "ok"))
        print(f"[DEBUG] _overlay_page_datasheet returned: {type(result)}")
        return result
    print(f"[DEBUG] Calling _overlay_page for {kind}")
    return _overlay_page(kind, txt, request.args.get("msg"), request.args.get("cls", "ok"))

@app.post("/report/overlay/<kind>")
def report_overlay_post(kind):
    if "user" not in session:
        return redirect("/login")
    if not can_edit():
        return "Akses admin diperlukan", 403
    if kind not in OVERLAY_ALLOWED:
        return "Overlay belum tersedia untuk report ini", 404
    raw = request.form.get("cfg", "")
    datasheet_kinds = {"instrument_datasheet", "instrument_datasheet_302"}
    def _err_page(cfg_text, message, cls="err"):
        if kind in datasheet_kinds:
            return _overlay_page_datasheet(kind, cfg_text, message, cls)
        return _overlay_page(kind, cfg_text, message, cls)
    try:
        cfg = json.loads(raw)
    except ValueError as e:
        return _err_page(raw, f"JSON invalid: {e}"), 400
    err = _overlay_validate(cfg)
    if err:
        return _err_page(raw, err), 400
    p = _overlay_file(kind)
    if p.exists():
        bak = p.with_suffix(".overlay.bak.json")
        bak.write_bytes(p.read_bytes())
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    append_audit("report_overlay", kind, {"file": str(p), "keys": sorted(cfg.keys())})
    raw_flag = "&raw=1" if request.form.get("raw") == "1" else ""
    return redirect(f"/report/overlay/{kind}?msg=Overlay+tersimpan&cls=ok" + raw_flag)


# ------------------------------------------------------------ tree routes
UNIT_CATEGORIES = [
    ("tags", "Instruments", "tag"),
    ("loops", "Loops", "loop"),
    ("elec_tags", "Control System Tags", "cstag"),
    ("cables_unit", "Cables", "cable"),
    ("spec_forms_unit", "Specification Forms", "spec"),
]

PLANT_CATEGORIES = [
    ("ede", "Engineering Data Editor", "ede"),
    ("spec_plant", "Specifications", "spec"),
    ("spec_forms_plant", "Specification Forms", "spec"),
    ("process_plant", "Process Data", "process"),
    ("hookups_plant", "Hook-Ups", "hookup"),
    ("cables_plant", "Cables", "cable"),
    ("panels_loc", "Panels by Location", "panel"),
    ("panels_cat", "Panels by Category", "panel"),
    ("drawings_plant", "Drawings", "drawing"),
    ("lines_plant", "Lines", "line"),
    ("telecom_plant", "Telecom Equipment", "telecom"),
    ("process_equip_plant", "Process Equipment", "equip"),
    ("fieldbus_plant", "Fieldbus Segments", "segment"),
    ("reference_docs_plant", "Reference Doc", "doc"),
    ("controllers_plant", "Controllers", "controller"),
]

# ------------------------------------------------------------ filter & tree helpers
COL_MAP_AREA = {
    'Intermediate Plant Group Name': 'a.AREA_NAME',
    'Intermediate Plant Group Note': "NVL(a.AREA_NOTE, '')",
    'Changed by': "NVL(a.AREA_NOTE, '')"
}

COL_MAP_UNIT = {
    'Lowest Plant Group Name': 'u.UNIT_NAME',
    'Lowest Plant Group Number': "NVL(u.UNIT_NUM, '')",
    'Changed by': "NVL(u.UNIT_NOTE, '')"
}

COL_MAP_LOOP = {
    'Loop Number': 'l.LOOP_NAME',
    'Service': "NVL(l.LOOP_SERV, '')",
    'Meas Var': "NVL(lp.LOOP_PROC_NAME, '')",
    'Type': "NVL(lt.LOOP_TYPE_NAME, '')",
    'Function': "NVL(lf.LOOP_FUNC_NAME, '')",
    'Criticality': "NVL(lc.CRITICALITY_NAME, '')"
}

COL_MAP_TAG = {
    'Tag Number': 'c.CMPNT_NAME',
    'Service': "NVL(c.CMPNT_SERV, '')",
    'Type': "NVL(it.FUNC_TYPE_NAME, '')",
    'Instrument Type': "NVL(it.FUNC_TYPE_NAME, '')",
    'Location': "NVL(loc.CMPNT_LOC_NAME, '')",
    'Instrument Location': "NVL(loc.CMPNT_LOC_NAME, '')",
    'Manufacturer': "NVL(mfr.CMPNT_MFR_NAME, '')",
    'Model': "NVL(md.CMPNT_MOD_NAME, '')",
    'I/O Type': "NVL(io.CMPNT_SYS_IO_TYPE_NAME, '')",
    'Criticality': "NVL(lc.CRITICALITY_NAME, '')"
}

# Property -> SQL column maps for every Domain Explorer tree folder (WebSPI filter support)
COL_MAP_KIND = {
    'areas_plant': {
        'Area Name': 'RTRIM(a.AREA_NAME)'
    },
    'units_area': {
        'Unit No': 'RTRIM(u.UNIT_NUM)', 'Unit Name': 'RTRIM(u.UNIT_NAME)'
    },
    'panels_loc': {
        'Changed by': "NVL(p.PANEL_NOTE, '')",
        'Location Level Item': "NVL(loc.PANEL_LOC_NAME, '')",
        'Panel Location Desc': "NVL(loc.PANEL_LOC_DESC, '')",
        'Panel Location Full Name': "NVL(loc.PANEL_LOCATION_FULL, '')",
        'Panel Location Name': "NVL(loc.PANEL_LOC_NAME, '')",
        'Panel Name': "NVL(p.PANEL_NAME, '')",
        'UDF 01': "NVL(loc.PANEL_LOC_UDF_C01, '')", 'UDF 02': "NVL(loc.PANEL_LOC_UDF_C02, '')", 'UDF 03': "NVL(loc.PANEL_LOC_UDF_C03, '')"
    },
    'panels_cat': {
        'Panel Name': "NVL(p.PANEL_NAME, '')",
        'Category': 'CASE p.PANEL_CATEGORY_ID WHEN 1 THEN \'Junction Box\' WHEN 2 THEN \'Marshalling Rack\' WHEN 3 THEN \'Cabinet\' WHEN 4 THEN \'Device Panel\' WHEN 5 THEN \'DCS\' WHEN 6 THEN \'PLC\' ELSE \'Other\' END',
        'Location': "NVL(loc.PANEL_LOC_NAME, '')",
        'Description': "NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '')"
    },
    'panels_jb': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_mr': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_cab': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_dp': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_dcs': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_plc': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_safety': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'panels_telecom': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Description': "NVL(p.PANEL_NOTE, '')", 'Location': "NVL(loc.PANEL_LOC_NAME, '')"},
    'cables_unit': {
        'Cable No': "NVL(cb.CABLE_NUM, '')",
        'Description': "NVL(cb.CABLE_DESC, '')",
        'Length': 'cb.CABLE_LENGTH',
        'Status': "NVL(cb.CHG_STATUS, '')"
    },
    'cross_cables_unit': {
        'Term 1': "NVL(RTRIM(TERM1), '')",
        'Term 2': "NVL(RTRIM(TERM2), '')",
        'Term 3': "NVL(RTRIM(TERM3), '')",
        'Term 4': "NVL(RTRIM(TERM4), '')",
        'Term 5': "NVL(RTRIM(TERM5), '')"
    },
    'drawings_unit': {
        'Drawing No': "NVL(d.DWG_NAME, '')",
        'Drawing Title': "NVL(d.DWG_TITLE1, '')",
        'Drawing Type': "NVL(dt.DWG_TYPE_NAME, '')"
    },
    'lines_unit': {
        'Line Number': "NVL(l.LINE_NUM, '')",
        'Line Size': "NVL(l.LINE_SIZE, '')",
        'Rating': "NVL(l.RTG, '')"
    },
    'telecom_unit': {
        'Equipment Name': "NVL(t.PANEL_NAME, '')",
        'Description': "NVL(t.PANEL_NOTE, '')"
    },
    'spec_forms_unit': {
        'Form No': 'sf.SPEC_FORM_ID',
        'Form Name': "RTRIM(sf.SPEC_NAME)",
        'Description': "RTRIM(sf.SPEC_DESC)"
    },
    'spec_forms_plant': {
        'Form No': 'sf.SPEC_FORM_ID',
        'Form Name': "RTRIM(sf.SPEC_NAME)",
        'Description': "RTRIM(sf.SPEC_DESC)"
    },
    'spec_form_tags': {
        'Tag Number': 'c.CMPNT_NAME',
        'Service': "NVL(c.CMPNT_SERV, '')",
        'Instrument Type': "NVL(it.FUNC_TYPE_NAME, '')"
    },
    'proc_equip_unit': {
        'Equipment Name': "NVL(e.EQUIP_NAME, '')",
        'Description': "NVL(e.EQUIP_DESC, '')"
    },
    'controllers_unit': {
        'Controller Name': "NVL(c.CONTROLLER_NAME, '')",
        'Description': "NVL(c.CONTROLLER_DESC, '')"
    },
    'dwg_blocks_unit': {
        'Block Type Name': "NVL(RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME), '')"
    },
    'elec_equip_unit': {
        'Equipment Name': "NVL(e.ELECT_EQUIP_NAME, '')",
        'Description': "NVL(e.ELECT_EQUIP_DESC, '')"
    },
    'test_equip_unit': {
        'Equipment Name': "NVL(t.CALIB_EQUIP_NAME, '')",
        'Description': "NVL(t.CALIB_EQUIP_DESC, '')",
        'Serial No': "NVL(t.CALIB_EQUIP_SN, '')"
    },
    'fieldbus_unit': {
        'Segment Group': "NVL(s.GROUP_NAME, '')"
    },
    'hookups_unit': {
        'Hook-Up Name': "NVL(h.HU_NAME, '')",
        'Description': "NVL(h.HU_DESC, '')",
        'Hook-Up Type': "NVL(ht.HU_TYPE_NAME, '')"
    },
    'pids_unit': {
        'P&ID Drawing No': "NVL(d.DWG_NAME, '')",
        'Title': "NVL(d.DWG_TITLE1, '')"
    },
    'functional_req': {
        'Tag Number': "NVL(c.CMPNT_NAME, '')",
        'Service': "NVL(c.CMPNT_SERV, '')"
    },
    'electrical_tags': {
        'Tag Number': "NVL(c.CMPNT_NAME, '')",
        'Service': "NVL(c.CMPNT_SERV, '')"
    },
    'loop_layout': {
        'Loop Set': "NVL(s.LOOP_SET_NAME, '')",
        'Description': "NVL(s.LOOP_SET_DESC, '')"
    },
    'spec_forms': {
        'Spec Form': "NVL(f.SPEC_NAME, '')",
        'Note': "NVL(s.SPEC_NOTE, '')"
    },
    # plant-level grid filters (alias must match GRID_DEFS sql)
    'drawings_plant': {'Drawing No': "RTRIM(d.DWG_NAME)", 'Title': "RTRIM(d.DWG_TITLE1)", 'Type': "RTRIM(dt.DWG_TYPE_NAME)", 'Drawing Type': "RTRIM(dt.DWG_TYPE_NAME)"},
    'hookups_plant': {'Hook-Up Name': "RTRIM(h.HU_NAME)", 'Description': "RTRIM(h.HU_DESC)", 'Hook-Up Type': "RTRIM(ht.HU_TYPE_NAME)"},
    'controllers_plant': {'Controller Name': "RTRIM(c.CONTROLLER_NAME)", 'Description': "RTRIM(c.CONTROLLER_DESC)"},
    'cables_plant': {'Cable No': "RTRIM(cb.CABLE_NUM)", 'Description': "RTRIM(cb.CABLE_DESC)", 'Length': 'cb.CABLE_LENGTH', 'Status': "RTRIM(cb.CHG_STATUS)"},
    'lines_plant': {'Line Number': "RTRIM(l.LINE_NUM)", 'Line Size': "RTRIM(l.LINE_SIZE)", 'Rating': "RTRIM(l.RTG)"},
    'proc_equip_plant': {'Equipment Name': "RTRIM(e.EQUIP_NAME)", 'Description': "RTRIM(e.EQUIP_DESC)"},
    'datasheets_plant': {'Datasheet Doc No': "RTRIM(d.DWG_NAME)", 'Tag Number': "RTRIM(c.CMPNT_NAME)"},
    'pids_units': {'P&ID Drawing No': "RTRIM(d.DWG_NAME)", 'Title': "RTRIM(d.DWG_TITLE1)"},
    'spec_plant': {'Specification Form': "RTRIM(sf.SPEC_NAME)", 'Spec Form': "RTRIM(sf.SPEC_NAME)", 'Description': "RTRIM(sf.SPEC_DESC)", 'Reference': "RTRIM(sf.SPEC_FORM_REF)"},
    'process_plant': {'Process Case Name': "RTRIM(pc.CASE_NAME)", 'Description': "RTRIM(pc.CASE_DESC)"},
    'panels_cat': {'Panel Name': "RTRIM(p.PANEL_NAME)", 'Sub Category': "RTRIM(psc.PANEL_SUB_CATEGORY_NAME)", 'Location': "RTRIM(loc.PANEL_LOC_NAME)", 'Description': "RTRIM(p.PANEL_NOTE)"},
    # per-node subtree filters (tree filter buttons)
    'cable_types': {'Cable Type': "RTRIM(ct.CABLE_TYPE_NAME)", 'Cable No': "RTRIM(cb.CABLE_NUM)", 'Description': "RTRIM(cb.CABLE_DESC)", 'Side 1': "RTRIM(cb.SIDE_1_DESC)", 'Side 2': "RTRIM(cb.SIDE_2_DESC)"},
    'drawing_types': {'Drawing Type': "RTRIM(dt.DWG_TYPE_NAME)", 'Drawing No': "RTRIM(d.DWG_NAME)", 'Title': "RTRIM(d.DWG_TITLE1)"},
    'equip_types': {'Equipment Type': "RTRIM(et.EQUIP_TYPE_NAME)", 'Equipment Name': "RTRIM(e.EQUIP_NAME)"},
    'line_types': {'Line Type': "RTRIM(lt.LINE_TYPE_NAME)", 'Line No': "RTRIM(l.LINE_NUM)"},
    'elec_types': {'Electrical Equipment Type': "RTRIM(et.ELECT_EQUIP_TYPE_NAME)", 'Equipment Name': "RTRIM(e.ELECT_EQUIP_NAME)"},
    'ctrl_areas': {'Area Name': "RTRIM(a.AREA_NAME)"},
    'ctrl_units': {'Unit Name': "RTRIM(u.UNIT_NAME)"},
    'ctrl_panels': {'Panel Name': "RTRIM(p.PANEL_NAME)"},
    'hookup_types': {'Hook-Up Name': "RTRIM(h.HU_NAME)", 'Description': "RTRIM(h.HU_DESC)"},
    'datasheet_formats': {'Datasheet Doc No': "RTRIM(d.DWG_NAME)"},
    'datasheet_docs': {'Tag Number': "RTRIM(c.CMPNT_NAME)", 'Service': "RTRIM(c.CMPNT_SERV)"},
    'drawing_docs': {'Drawing No': "RTRIM(d.DWG_NAME)", 'Title': "RTRIM(d.DWG_TITLE1)"},
    'tag_children': {'Tag Number': "RTRIM(c.CMPNT_NAME)", 'Service': "RTRIM(c.CMPNT_SERV)"}
}

# Dropdown "Is Equal To" untuk filter per-node subtree: DISTINCT nilai pada scope node induk
SUBTREE_VALUE_SCOPE = {
    'cable_types': ('CABLE cb', None, 'cb.UNIT_ID', 'cb.CABLE_TYPE_ID={fi}'),
    'drawing_types': ('DRAWING d', None, 'd.UNIT_ID', 'd.DWG_TYPE_ID={fi}'),
    'equip_types': ('EQUIPMENT e', None, 'e.UNIT_ID', 'e.EQUIP_TYPE_ID={fi}'),
    'line_types': ('LINE l', None, 'l.UNIT_ID', 'l.LINE_TYPE_ID={fi}'),
    'elec_types': ('ELECTRICAL_EQUIPMENT e', None, 'e.UNIT_ID', 'e.ELECT_EQUIP_TYPE_ID={fi}'),
    'hookup_types': ('HOOK_UP h JOIN HOOK_UP_TYPE ht ON h.HU_TYPE_ID=ht.HU_TYPE_ID', None, None, 'h.HU_TYPE_ID={fi}'),
    'datasheet_docs': ('SPEC_SHEET_DATA s JOIN COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID', None, None, 's.DWG_ID={fi}'),
    'datasheet_formats': ('SPEC_SHEET_DATA s JOIN DRAWING d ON d.DWG_ID=s.DWG_ID', None, 's.UNIT_ID', 's.SPEC_FORM_ID={fi}'),
    'cables_plant': ('CABLE cb', None, None, None),
    'lines_plant': ('LINE l', None, None, None),
    'proc_equip_plant': ('EQUIPMENT e', None, None, None),
    'hookups_plant': ('HOOK_UP h JOIN HOOK_UP_TYPE ht ON h.HU_TYPE_ID=ht.HU_TYPE_ID', 'h.HU_ID>0', None, None),
    'datasheets_plant': ('SPEC_SHEET_DATA s JOIN DRAWING d ON d.DWG_ID=s.DWG_ID JOIN COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID', 's.DWG_ID>0', None, None),
    'tag_children': ('COMPONENT c', 'c.CMPNT_CAT_ID=5', 'c.UNIT_ID', None),
    'drawing_docs': ('SPEC_SHEET_DATA s JOIN DRAWING d ON s.DWG_ID=d.DWG_ID', None, None, 'd.DWG_ID={fi}'),
    'ctrl_panels': ('PANEL p JOIN APPARATUS a ON a.PANEL_ID=p.PANEL_ID JOIN CONTROLLER c ON c.CONTROLLER_ID=a.CONTROLLER_ID', None, 'c.UNIT_ID', 'a.PANEL_ID={fi}'),
    'panels_jb': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', 'p.PANEL_CATEGORY_ID=1', 'p.UNIT_ID', None),
    'panels_mr': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', 'p.PANEL_CATEGORY_ID=2', 'p.UNIT_ID', None),
    'panels_cab': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', 'p.PANEL_CATEGORY_ID=3', 'p.UNIT_ID', None),
    'panels_dp': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', 'p.PANEL_CATEGORY_ID=4', 'p.UNIT_ID', None),
    'panels_dcs': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', 'p.PANEL_CATEGORY_ID=5', 'p.UNIT_ID', None),
    'panels_plc': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', 'p.PANEL_CATEGORY_ID=6', 'p.UNIT_ID', None),
    'panels_safety': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', "(RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%SAFETY%')", 'p.UNIT_ID', None),
    'panels_telecom': ('PANEL p LEFT JOIN PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID', "(p.PANEL_CATEGORY_ID=7 OR RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%TELECOM%' OR p.PANEL_CATEGORY_ID IS NULL)", 'p.UNIT_ID', None),
}

def subtree_distinct_values(target, col, u, fi):
    sc = SUBTREE_VALUE_SCOPE.get(target)
    if not sc or not col:
        return []
    tbl, base, ucol, fcond = sc
    conds = []
    if u and ucol:
        conds.append(f"{ucol}={int(u)}")
    if base:
        conds.append(base)
    if fcond and str(fi).strip() and str(fi) != '0':
        conds.append(fcond.format(fi=int(fi)))
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    try:
        tail = (" AND " if conds else " WHERE ") + f"({col}) IS NOT NULL AND ({col}) <> ' '"
        rs = q(f"SELECT DISTINCT {col} AS V FROM <DOMAIN>.{tbl}{where}{tail} "
               f"ORDER BY V FETCH FIRST 200 ROWS ONLY") or []
        return [str(r[0]) for r in rs if r and r[0] is not None and str(r[0]).strip()]
    except Exception:
        return []

def build_filter_where(rules, col_mapping):
    if not rules or not isinstance(rules, list):
        return ''
    parts = []
    for r in rules:
        if not isinstance(r, dict):
            continue
        prop = r.get('prop', '')
        op = r.get('op', 'Contains')
        val = str(r.get('val', '')).replace("'", "''").strip()
        comb = str(r.get('comb', 'AND')).upper()
        if comb not in ['AND', 'OR']:
            comb = 'AND'
        if not val:
            continue
        col = col_mapping.get(prop, prop)
        if op == 'Is Equal To':
            expr = f"{col} = '{val}'"
        elif op == 'Is Not Equal To':
            expr = f"{col} <> '{val}'"
        elif op == 'Starts With':
            expr = f"{col} LIKE '{val}%'"
        elif op == 'Ends With':
            expr = f"{col} LIKE '%{val}'"
        elif op == 'Contains':
            expr = f"{col} LIKE '%{val}%'"
        elif op == 'Does Not Contain':
            expr = f"{col} NOT LIKE '%{val}%'"
        elif op == 'Is Less Than':
            expr = f"{col} < '{val}'"
        elif op == 'Is Less Than Or Equal To':
            expr = f"{col} <= '{val}'"
        elif op == 'Is Greater Than':
            expr = f"{col} > '{val}'"
        elif op == 'Is Greater Than Or Equal To':
            expr = f"{col} >= '{val}'"
        else:
            expr = f"{col} LIKE '%{val}%'"
        parts.append((expr, comb))
    
    if not parts:
        return ''
    sql = '(' + parts[0][0]
    for i in range(1, len(parts)):
        prev_comb = parts[i-1][1]
        sql += f' {prev_comb} ' + parts[i][0]
    sql += ')'
    return sql

@app.post("/api/filter/apply")
def api_filter_apply():
    data = request.get_json(silent=True) or {}
    target = data.get("target", "")
    item_type = data.get("item_type", "")
    scope_id = str(data.get("scope_id", ""))
    rules = data.get("rules", [])
    # normalize grid kinds to filter targets
    if target in ("areas_plant", "areas"):
        target = "plant"
    elif target in ("units_area", "units"):
        target = "area"
    
    if target in ["areas", "plant"] or item_type == "area":
        session["plant_area_filter"] = rules
    elif target in ["units", "area"] or item_type == "unit":
        session[f"area_unit_filter_{scope_id}"] = rules
        session["last_area_filter_scope"] = scope_id
    elif target in ["loops", "unit_loops"] or item_type == "loop":
        session[f"unit_loop_filter_{scope_id}"] = rules
    elif target in ["tags", "instruments", "unit_tags"] or item_type in ["instrument", "tag"]:
        session[f"unit_tag_filter_{scope_id}"] = rules
    else:
        # generic Domain Explorer folder filter (panels_loc, cables_unit, drawings_unit, ...)
        session[f"unit_{target}_filter_{scope_id}"] = rules

    return jsonify({"ok": True, "target": target, "scope_id": scope_id, "rules": rules})

@app.get("/api/item_props")
def api_item_props():
    import html as _html
    kind = request.args.get("kind", "")
    iid = request.args.get("id", "")
    tbl = ITEM_TABLES.get(kind)
    if not tbl:
        return f'<div class="muted" style="padding:8px">Tidak ada tabel langsung untuk {_html.escape(kind)}</div>'
    cands = [tbl] if isinstance(tbl[0], str) else list(tbl)
    try:
        iid = int(iid)
    except Exception:
        return '<div style="color:#b42318;padding:8px">id tidak valid</div>'
    env, dom = get_env_and_domain()
    row = None; _c = None
    for t in cands:
        try:
            cols = [c[0] for c in q(
                f"SELECT COLUMN_NAME FROM ALL_TAB_COLUMNS WHERE OWNER='{dom}' "
                f"AND TABLE_NAME='{t[0]}' ORDER BY COLUMN_ID")][:60]
            if not cols:
                continue
            r = q(f"SELECT {','.join(cols)} FROM <DOMAIN>.{t[0]} WHERE {t[1]}={iid}")
        except Exception as e:
            return f'<div style="color:#b42318;padding:8px">{_html.escape(str(e))}</div>'
        if r:
            row, _c = r, cols
            break
    if not row:
        return '<div class="muted" style="padding:8px">Baris tak ditemukan</div>'
    out = '<table><tr><th>Column</th><th>Value</th></tr>'
    for c, v in zip(_c, row[0]):
        s = '' if v is None else str(v)
        if len(s) > 300:
            s = s[:300] + '…'
        out += f'<tr><td><b>{_html.escape(c)}</b></td><td>{_html.escape(s)}</td></tr>'
    return out + '</table>'

@app.get("/api/ede_meta")
def api_ede_meta():
    env, dom = get_env_and_domain()
    types = q(f"SELECT VIEW_QUERY_TYPE_ID, RTRIM(NVL(VIEW_QUERY_TYPE_NAME,'')) "
             f"FROM <DOMAIN>.VIEW_QUERY_TYPE WHERE VIEW_QUERY_TYPE_ID>0 ORDER BY 2")
    views = q(f"SELECT VIEW_QUERY_DEFINITION_ID, RTRIM(NVL(VIEW_QUERY_NAME,'')), NVL(VIEW_QUERY_TYPE_ID,0) "
              f"FROM <DOMAIN>.VIEW_QUERY_DEFINITION WHERE VIEW_QUERY_DEFINITION_ID>0 ORDER BY 2")
    return jsonify(types=[[int(a), str(b)] for a, b in types],
                   views=[[int(a), str(b), int(c)] for a, b, c in views])

ITEM_TABLES = {
    'tags': ('COMPONENT', 'CMPNT_ID'), 'tag_children': ('COMPONENT', 'CMPNT_ID'),
    'line_tags': ('COMPONENT', 'CMPNT_ID'), 'equip_tags': ('COMPONENT', 'CMPNT_ID'),
    'functional_req': ('COMPONENT', 'CMPNT_ID'), 'electrical_tags': ('COMPONENT', 'CMPNT_ID'),
    'spec_forms': ('COMPONENT', 'CMPNT_ID'), 'uncoupled_cs_tags': ('CONTROL_SYSTEM_TAG', 'CS_TAG_ID'),
    'loops': ('LOOP', 'LOOP_ID'), 'loop_layout': ('ESL_SETTING', 'LOOP_SET_ID'),
    'cables_unit': ('CABLE', 'CABLE_ID'), 'cable_types': ('CABLE_TYPE', 'CABLE_TYPE_ID'),
    'drawings_unit': ('DRAWING', 'DWG_ID'), 'drawings_plant': ('DRAWING', 'DWG_ID'),
    'drawing_types': ('DRAWING_TYPE', 'DWG_TYPE_ID'), 'drawing_docs': ('DRAWING', 'DWG_ID'),
    'datasheets_unit': ('DRAWING', 'DWG_ID'), 'datasheets_plant': ('DRAWING', 'DWG_ID'),
    'datasheet_docs': ('DRAWING', 'DWG_ID'), 'pids_unit': ('DRAWING', 'DWG_ID'),
    'pids_plant': ('DRAWING', 'DWG_ID'), 'dwg_blocks_unit': ('DRAWING_EXTERNAL_BLOCK_TYPE', 'DWG_EXTERNAL_BLK_TYPE_ID'),
    'panels_loc': ('PANEL', 'PANEL_ID'), 'panels_cat': ('PANEL', 'PANEL_ID'),
    'panels_jb': ('PANEL', 'PANEL_ID'), 'panels_mr': ('PANEL', 'PANEL_ID'),
    'panels_cab': ('PANEL', 'PANEL_ID'), 'panels_dp': ('PANEL', 'PANEL_ID'),
    'panels_dcs': ('PANEL', 'PANEL_ID'), 'panels_edp': ('PANEL', 'PANEL_ID'),
    'panels_telecom': ('PANEL', 'PANEL_ID'), 'ctrl_panels': ('CONTROLLER', 'CONTROLLER_ID'),
    'proc_equip_unit': ('EQUIPMENT', 'EQUIP_ID'), 'equip_types': ('EQUIPMENT_TYPE', 'EQUIP_TYPE_ID'),
    'lines_unit': ('LINE', 'LINE_ID'), 'line_types': ('LINE_TYPE', 'LINE_TYPE_ID'),
    'elec_equip_unit': ('ELECTRICAL_EQUIPMENT', 'ELECT_EQUIP_ID'), 'elec_types': ('ELECTRICAL_EQUIPMENT_TYPE', 'ELECT_EQUIP_TYPE_ID'),
    'controllers_unit': ('CONTROLLER', 'CONTROLLER_ID'),
    'ctrl_areas': ('PLANT_AREA', 'AREA_ID'), 'ctrl_units': ('PANEL', 'PANEL_ID'),
    'hookups_unit': ('HOOK_UP', 'HU_ID'), 'hookup_types': (('HOOK_UP', 'HU_ID'), ('HOOK_UP_TYPE', 'HU_TYPE_ID')),
    'fieldbus_assigned': ('FF_SEGMENT', 'CMPNT_ID'),
    'test_equip': ('CALIBRATION_EQUIPMENT', 'CALIB_EQUIP_ID'),
    'areas_plant': ('PLANT_AREA', 'AREA_ID'), 'units_area': ('PLANT_AREA_UNIT', 'UNIT_ID'),
    'areas': ('PLANT_AREA', 'AREA_ID'), 'units': ('PLANT_AREA_UNIT', 'UNIT_ID'),
}

@app.post("/api/filter/clear")
def api_filter_clear():
    data = request.get_json(silent=True) or {}
    target = data.get("target", "")
    scope_id = str(data.get("scope_id", ""))
    if target in ("areas_plant", "areas"):
        target = "plant"
    elif target in ("units_area", "units"):
        target = "area"
    
    if target in ["areas", "plant"]:
        session.pop("plant_area_filter", None)
        session["plant_filter_cleared"] = True
    elif target in ["units", "area"]:
        session.pop(f"area_unit_filter_{scope_id}", None)
        session[f"area_filter_cleared_{scope_id}"] = True
        session.pop("last_area_filter_scope", None)
    elif target in ["unit"]:
        session.pop(f"unit_loop_filter_{scope_id}", None)
        session.pop(f"unit_tag_filter_{scope_id}", None)
    elif target in ["loops", "unit_loops"]:
        session.pop(f"unit_loop_filter_{scope_id}", None)
    elif target in ["tags", "instruments", "unit_tags"]:
        session.pop(f"unit_tag_filter_{scope_id}", None)
    else:
        session.pop(f"unit_{target}_filter_{scope_id}", None)

    return jsonify({"ok": True, "target": target, "scope_id": scope_id})

@app.post("/api/filter/restore_default")
def api_filter_restore_default():
    """Tick 'Current lowest plant hierarchy level' = kembali ke filter default awal
    (tree hanya menampilkan unit/area terpilih). Lawan dari Clear Filter yang
    men-set flag *_cleared sehingga semua area/unit muncul."""
    data = request.get_json(silent=True) or {}
    target = data.get("target", "")
    scope_id = str(data.get("scope_id", ""))
    if target in ("areas_plant", "areas"):
        target = "plant"
    elif target in ("units_area", "units"):
        target = "area"
    # Cabut flag 'cleared' (yang dibuat Clear Filter) + aturan filter aktif.
    session.pop("plant_filter_cleared", None)
    if target in ("areas", "plant"):
        session.pop("plant_area_filter", None)
    elif target in ("units", "area"):
        session.pop(f"area_unit_filter_{scope_id}", None)
        session.pop(f"area_filter_cleared_{scope_id}", None)
        session.pop("last_area_filter_scope", None)
    elif target in ("unit",):
        session.pop(f"unit_loop_filter_{scope_id}", None)
        session.pop(f"unit_tag_filter_{scope_id}", None)
    elif target in ("loops", "unit_loops"):
        session.pop(f"unit_loop_filter_{scope_id}", None)
    elif target in ("tags", "instruments", "unit_tags"):
        session.pop(f"unit_tag_filter_{scope_id}", None)
    else:
        session.pop(f"unit_{target}_filter_{scope_id}", None)
    # Tick lowest level -> tampilkan UNIT AKTIF (pemilih), bukan unit yang dipointing di tree.
    au = session.get("active_unit")
    if au:
        session["unit"] = au
        session["need_open"] = False
    return jsonify({"ok": True, "target": target, "scope_id": scope_id, "unit_id": session.get("unit")})

@app.get("/api/filter/values")
def api_filter_values():
    # Dropdown list values for a filter property (SPI: non-text operators get a dropdown
    # populated from the already-filtered data, not free-text input).
    target = request.args.get("target", "")
    prop = request.args.get("prop", "")
    if target in ("plant", "areas_plant"):
        target = "areas_plant"
    elif target in ("area", "units", "units_area"):
        target = "units_area"
    gdef = GRID_DEFS.get(target) or {}
    col_map = COL_MAP_KIND.get(target, {})
    if target in ("plant", "areas_plant"):
        col_map = COL_MAP_AREA
    elif target in ("area", "units_area"):
        col_map = COL_MAP_UNIT
    elif target in ("loops", "unit_loops"):
        col_map = COL_MAP_LOOP
    elif target in ("tags", "instruments", "unit_tags"):
        col_map = COL_MAP_TAG
    col = col_map.get(prop) if prop else None
    if not col or target in SUBTREE_VALUE_SCOPE or not gdef:
        vals = subtree_distinct_values(target, col, request.args.get('u', ''), request.args.get('sid', '')) if col else []
        return jsonify({"values": vals})
    import re as _re
    # Match the MAIN FROM (start of a line), not a FROM inside a scalar subquery
    # e.g. (SELECT COUNT(*) FROM ...). re.M lets ^ match each line start.
    m = _re.search(r'^[ \t]*FROM\b(.*)$', gdef['sql'], _re.I | _re.S | _re.M) or _re.search(r'\bFROM\b(.*)$', gdef['sql'], _re.I | _re.S)
    if not m:
        return jsonify({"values": []})
    base = "FROM" + m.group(1)
    sql = (f"SELECT DISTINCT {col} AS V {base} "
           f"AND ({col}) IS NOT NULL AND ({col}) <> ' ' "
           f"ORDER BY V FETCH FIRST 200 ROWS ONLY")
    try:
        rows = q(sql) or []
        vals = [str(r[0]) for r in rows if r and r[0] is not None and str(r[0]).strip()]
    except Exception:
        vals = []
    return jsonify({"values": vals})

def get_loop_children_html(lid):
    comps = q(f"SELECT CMPNT_ID, RTRIM(CMPNT_NAME) FROM <DOMAIN>.COMPONENT WHERE LOOP_ID = {lid} ORDER BY CMPNT_NAME") or []
    dwgs = q(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.LOOP_DRAWING ld JOIN <DOMAIN>.DRAWING d ON ld.DWG_ID = d.DWG_ID WHERE ld.LOOP_ID = {lid} AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != '' ORDER BY d.DWG_NAME") or []
    if not comps and not dwgs:
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No child items)</li>'
    out = []
    import re
    term_re = re.compile(r"^\d+[A-Za-z]$")
    for cid, cname in comps:
        disp = cname
        if term_re.match(cname):
            disp = f"[{cname}]"
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="tags" data-id="{cid}" data-name="{_da(cname)}" onclick="event.stopPropagation();selectChildNode(this)"><span class="ic" title="Tag Member" style="color:#cc0000;">{ICONS["tag"]}</span>{disp}</span></div></li>')
    for did, dname in dwgs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="drawing_docs" data-id="{did}" data-name="{_da(dname)}" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dname}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📑\', true)"><span class="ic" title="Loop Drawing" style="color:#2d7d2d;">{ICONS["doc_cascade"]}</span>{dname}</span></div></li>')
    return "\n".join(out)

def get_tag_children_html(cid):
    out = []
    # 1. Control System Tags
    cs = q(f"SELECT CS_TAG_ID, RTRIM(CS_TAG_NAME) FROM <DOMAIN>.CONTROL_SYSTEM_TAG WHERE CMPNT_ID = {cid} AND RTRIM(CS_TAG_NAME) != '' ORDER BY CS_TAG_NAME") or []
    if cs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="cs_tags_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#b8860b;">{ICONS["cs_tag"]}</span>Control System Tags <span class="badge" style="font-size:9px;background:#b8860b;color:#fff;padding:0 4px;border-radius:8px;">{len(cs)}</span></span></div><ul style="display:none;"></ul></li>')
    # 2. Loop Drawings
    ld = q(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.LOOP_DRAWING ld JOIN <DOMAIN>.DRAWING d ON ld.DWG_ID = d.DWG_ID WHERE ld.LOOP_ID IN (SELECT LOOP_ID FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID = {cid}) AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != '' ORDER BY d.DWG_NAME") or []
    if ld:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="loop_drawings_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#2d7d2d;">{ICONS["doc_cascade"]}</span>Loop Drawings <span class="badge" style="font-size:9px;background:#2d7d2d;color:#fff;padding:0 4px;border-radius:8px;">{len(ld)}</span></span></div><ul style="display:none;"></ul></li>')
    # 3. Process Data
    pd = q(f"SELECT DISTINCT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_NAME LIKE (SELECT RTRIM(CMPNT_NAME) + '%' FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID = {cid}) AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    if pd:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="process_data_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#2060a0;">{ICONS["doc_cascade"]}</span>Process Data <span class="badge" style="font-size:9px;background:#2060a0;color:#fff;padding:0 4px;border-radius:8px;">{len(pd)}</span></span></div><ul style="display:none;"></ul></li>')
    # 4. Specification Sheets
    specs = q(f"SELECT DISTINCT s.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON s.DWG_ID = d.DWG_ID WHERE s.CMPNT_ID = {cid} AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    if specs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="spec_sheets_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#8b4513;">{ICONS["doc_cascade"]}</span>Specification Sheets <span class="badge" style="font-size:9px;background:#8b4513;color:#fff;padding:0 4px;border-radius:8px;">{len(specs)}</span></span></div><ul style="display:none;"></ul></li>')
    # 5. Documents
    docs = q(f"SELECT CMPNT_DOC_ID, RTRIM(DOCUMENT_NAME) FROM <DOMAIN>.COMPONENT_DOCUMENT WHERE CMPNT_ID = {cid} AND RTRIM(DOCUMENT_NAME) != '' ORDER BY DOCUMENT_NAME") or []
    if docs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="documents_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#555;">{ICONS["doc"]}</span>Documents <span class="badge" style="font-size:9px;background:#555;color:#fff;padding:0 4px;border-radius:8px;">{len(docs)}</span></span></div><ul style="display:none;"></ul></li>')
    # 6. Cables
    cables = q(f"SELECT DISTINCT c.CABLE_ID, RTRIM(c.CABLE_NAME) FROM <DOMAIN>.WIRE_TERMINAL wt JOIN <DOMAIN>.WIRE w ON wt.WIRE_ID = w.WIRE_ID JOIN <DOMAIN>.CABLE c ON w.CABLE_ID = c.CABLE_ID WHERE wt.CMPNT_ID = {cid} AND c.CABLE_ID <> 1 AND NVL(RTRIM(c.CABLE_NAME),' ') <> ' ' ORDER BY c.CABLE_NAME") or []
    if cables:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="cables_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#1d5f9e;">{ICONS["cable"]}</span>Cables <span class="badge" style="font-size:9px;background:#1d5f9e;color:#fff;padding:0 4px;border-radius:8px;">{len(cables)}</span></span></div><ul style="display:none;"></ul></li>')
    # 7. Hookup Drawings
    hd = q(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_NAME LIKE (SELECT RTRIM(CMPNT_NAME) + '%' FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID = {cid}) AND d.DWG_NAME LIKE '%HOOKUP%' AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    if hd:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node folder" data-kind="hookup_drawings_folder" data-id="{cid}" onclick="event.stopPropagation();toggleFolder(this)"><span class="ic" style="color:#6a0dad;">{ICONS["doc_cascade"]}</span>Hookup Drawings <span class="badge" style="font-size:9px;background:#6a0dad;color:#fff;padding:0 4px;border-radius:8px;">{len(hd)}</span></span></div><ul style="display:none;"></ul></li>')
    if not out:
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No child items)</li>'
    return "\n".join(out)

def _node_filter_sql(ekind, iid):
    """Filter aturan per-node subtree (tombol ▲), disimpan per kind+parent id."""
    if not ekind or iid is None or str(iid) == '':
        return ''
    rules = session.get(f"unit_{ekind}_filter_{iid}") or []
    cmap = COL_MAP_KIND.get(ekind)
    if not rules or not cmap:
        return ''
    w = build_filter_where(rules, cmap)
    return f" AND {w}" if w else ''

def _filter_key(target, scope_id):
    """Kunci session filter aktif sesuai api_filter_apply (loop/tag singular)."""
    t = str(target or '').strip()
    if t in ('plant', 'areas'):
        return 'plant_area_filter'
    if t in ('area', 'units'):
        return f'area_unit_filter_{scope_id}'
    if t == 'loops':
        return f'unit_loop_filter_{scope_id}'
    if t in ('tags', 'instruments'):
        return f'unit_tag_filter_{scope_id}'
    return f'unit_{t}_filter_{scope_id}'


def _has_filter(target, scope_id):
    return bool(session.get(_filter_key(target, scope_id)))


def _iid(item_id):
    try:
        return int(item_id)
    except (TypeError, ValueError):
        return 0

def _da(s):
    return str(s or '').replace('&','&amp;').replace('"','&quot;').replace("'",'&#39;').replace('<','&lt;')


# ===== Yokogawa/InTools 7 DCS Hierarchy Renderer (for FCS panels) =====
# Hierarchy: FCS -> NODE (01-04) -> I/O Unit (1,3) -> Module (AAI143-S A/B) -> Channel (A1/B1/A2/B2) -> Instrument -> CS Tag
# Synthetic IDs: yokogawa_node_<fcs>_<node>, yokogawa_unit_<fcs>_<node>_<unit>, yokogawa_mod_<fcs>_<node>_<unit>_<mod>, yokogawa_ch_<fcs>_<node>_<unit>_<mod>_<ch>

def _dcs_yokogawa_rack_wiring(rack_pos_id, panel_name):
    import re
    m = re.search(r'FCS(\d+)', panel_name, re.IGNORECASE)
    fcs_num = m.group(1) if m else '0801'
    _out = []
    for node in ['01', '02', '03', '04']:
        nid = f'yokogawa_node_{fcs_num}_{node}'
        _out.append(item(nid, f'NODE {node}', 'dcs_yokogawa_node', ICONS.get('dcs_node', '&#128196;')))
    return "\n".join(_out) or empty()

def _dcs_yokogawa_node_children(fcs_num, node_num):
    _out = []
    for unit in ['1', '3']:
        nid = f'yokogawa_unit_{fcs_num}_{node_num}_{unit}'
        _out.append(item(nid, f'I/O Unit {unit}', 'dcs_yokogawa_io_unit', ICONS.get('io_unit', '&#128196;')))
    return "\n".join(_out) or empty()

def _dcs_yokogawa_io_unit_children(fcs_num, node_num, unit_num):
    _out = []
    for mod_suffix, mod_name in [('A', 'AAI143-S (A)'), ('B', 'AAI143-S (B)')]:
        nid = f'yokogawa_mod_{fcs_num}_{node_num}_{unit_num}_{mod_suffix}'
        _out.append(item(nid, mod_name, 'dcs_yokogawa_module', ICONS.get('dcs_module', '&#128196;')))
    return "\n".join(_out) or empty()

def _dcs_yokogawa_module_children(fcs_num, node_num, unit_num, mod_suffix):
    _out = []
    for ch_suffix in [f'{mod_suffix}1', f'{mod_suffix}2']:
        nid = f'yokogawa_ch_{fcs_num}_{node_num}_{unit_num}_{mod_suffix}_{ch_suffix}'
        _out.append(item(nid, f'Channel {ch_suffix}', 'dcs_yokogawa_channel', ICONS.get('dcs_channel', '&#128196;')))
    return "\n".join(_out) or empty()

def _dcs_yokogawa_channel_children(fcs_num, node_num, unit_num, mod_suffix, ch_suffix):
    inst_map = {
        ('04', '1', 'A', 'A1'): ('031LT1102', 'CS-031LT1102'),
        ('04', '1', 'A', 'B1'): ('031LT2740P', 'CS-031LT2740P'),
    }
    inst_tag, cs_tag = inst_map.get((node_num, unit_num, mod_suffix, ch_suffix),
                                    (f'INST-{fcs_num}{node_num}{unit_num}{mod_suffix}{ch_suffix}',
                                     f'CS-{fcs_num}{node_num}{unit_num}{mod_suffix}{ch_suffix}'))
    _out = []
    nid_inst = f'yokogawa_inst_{fcs_num}_{node_num}_{unit_num}_{mod_suffix}_{ch_suffix}'
    lbl_inst = f'{_da(inst_tag)}<span class="term-sig" data-tip="Instrument Tag: {_da(inst_tag)}\nCS Tag: {_da(cs_tag)}">\u24d8</span>'
    _out.append(item(nid_inst, inst_tag, None, ICONS.get('instrument', '&#128196;'), label=lbl_inst))
    nid_cs = f'yokogawa_cs_{fcs_num}_{node_num}_{unit_num}_{mod_suffix}_{ch_suffix}'
    lbl_cs = f'{_da(cs_tag)}<span class="term-sig" data-tip="CS Tag: {_da(cs_tag)}\nLinked to: {_da(inst_tag)}">\u24d8</span>'
    _out.append(item(nid_cs, cs_tag, None, ICONS.get('cs_tag', '&#128274;'), label=lbl_cs))
    return "\n".join(_out) or empty()

def _tree_child_items_html(kind, unit, plant, item_id=None):
    scope = f"unit:{unit}" if unit else f"plant:{plant}"
    def esc(s):
        return str(s or '').replace("'", "\'")
    def empty():
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No items)</li>'
    def item(iid, name, ekind=None, icon=ICONS['doc'], filt=True, nkind=None, label=None, tooltip=None):
        nm = esc(name)
        disp = label if label is not None else nm
        dattrs = f' data-kind="{nkind or ekind or kind}" data-id="{iid}" data-name="{nm}"'
        if tooltip:
            dattrs += f' title="{esc(str(tooltip))}"'
        if ekind:
            fbtn = f'<button class="tree-filter-btn{" active-filter" if filt and _has_filter(kind, U) else ""}" title="Filter {nm}" onclick="event.stopPropagation();openFilterModal(\'{ekind}\', \'{nm}\', \'{iid}\')">&#9661;</button>' if filt else ''
            return (f'<li><div class="tree-row"><span class="toggle" onclick="event.stopPropagation();toggleItemNode(this, \'{ekind}\', \'{scope}\', \'{iid}\')">&#9656;</span>'
                    f'<span class="node"{dattrs} onclick="toggleItemNode(this, \'{ekind}\', \'{scope}\', \'{iid}\')"><span class="ic">{icon}</span>{disp}</span>'
                    f'{fbtn}</div>'
                    f'<ul class="sub-tree" id="item-children-{ekind}-{iid}-{scope.replace(":", "_")}" style="display:none"></ul></li>')
        return (f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span>'
                f'<span class="node leaf"{dattrs} onclick="selectItemNode(this, \'{kind}\', \'{iid}\', \'{nm}\')"><span class="ic">{icon}</span>{disp}</span></div></li>')
    def rows(sql):
        try:
            return q(sql) or []
        except Exception:
            return []
    U = unit
    def uc(col):
        return f" AND {col}={U}" if U else ""
    if kind == 'loops':
        return get_unit_loops_html(U) if U else empty()
    if kind == 'tags':
        return get_unit_tags_html(U) if U else empty()
    if kind == 'loop_tags':
        return get_loop_children_html(int(item_id)) if item_id else empty()
    if kind == 'tag_children':
        return get_tag_children_html(int(item_id)) if item_id else empty()
    subs = [('panels_jb','Junction Boxes'),('panels_mr','Marshalling Racks'),('panels_cab','Cabinets'),('panels_dp','Device Panels'),('panels_dcs','DCS'),('panels_plc','PLC'),('panels_safety','Safety System Panels'),('panels_telecom','Telecom Panels')]
    def pcond(sk):
        m = {'panels_jb':'p.PANEL_CATEGORY_ID=1','panels_mr':'p.PANEL_CATEGORY_ID=2','panels_cab':'p.PANEL_CATEGORY_ID=3','panels_dp':'p.PANEL_CATEGORY_ID=4','panels_dcs':'p.PANEL_CATEGORY_ID=5','panels_plc':'p.PANEL_CATEGORY_ID=6','panels_safety':"(RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%SAFETY%') AND p.PANEL_CATEGORY_ID IS NULL",'panels_telecom':"(p.PANEL_CATEGORY_ID=7 OR RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%TELECOM%' OR p.PANEL_CATEGORY_ID IS NULL)"}
        return m.get(sk, '1=1')
    if kind in ('panels_cat','panels_plant_cat'):
        out = []
        for sk, sn in subs:
            out.append(item(0, sn, sk, ICONS['tfolder']))
        return "\n".join(out) or empty()
    if kind in [s[0] for s in subs]:
        rs = rows(f"SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.PANEL p LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID WHERE {pcond(kind)}{uc('p.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY p.PANEL_NAME")
        _pic = {'panels_jb':ICONS['jb'],'panels_mr':ICONS['mr'],'panels_cab':ICONS['cabinet'],'panels_dp':ICONS['device_panel'],'panels_dcs':ICONS['dcs'],'panels_plc':ICONS['plc'],'panels_safety':ICONS['cabinet'],'panels_telecom':ICONS['device_panel']}.get(kind, ICONS['panel'])
        def _pchild(pid):
            nr = rows(f"SELECT COUNT(*) FROM <DOMAIN>.CABINET_RACK WHERE PANEL_ID={pid}")
            try:
                return 'panel_racks' if int(nr[0][0] or 0) > 0 else 'panel_strips'
            except Exception:
                return 'panel_strips'
        if kind == 'panels_dcs':
            return "\n".join(item(r[0], r[1], 'panel_racks', ICONS['dcs']) for r in rs) or empty()
        if kind == 'panels_cab':
            return "\n".join(item(r[0], r[1], 'panel_strips', ICONS['cabinet']) for r in rs) or empty()
        return "\n".join(item(r[0], r[1], _pchild(r[0]), _pic) for r in rs) or empty()
    if kind == 'panel_racks':
        rs = rows(f"SELECT r.RACK_ID, RTRIM(NVL(r.CABINET_RACK_NAME,' ')) FROM <DOMAIN>.CABINET_RACK r WHERE r.PANEL_ID={_iid(item_id)} AND NVL(RTRIM(r.CABINET_RACK_NAME),' ') <> ' ' ORDER BY r.RACK_SEQ, r.RACK_ID")
        return "\n".join(item(r[0], r[1], 'rack_slots', ICONS['rack']) for r in rs) or empty()
    if kind == 'rack_slots':
        rs = rows(f"SELECT rp.RACK_POS_ID, RTRIM(rp.RACK_POS_NAME) FROM <DOMAIN>.RACK_POSITION rp WHERE rp.RACK_ID={_iid(item_id)} AND NVL(RTRIM(rp.RACK_POS_NAME),' ') <> ' ' ORDER BY rp.RACK_POS_SEQ, rp.RACK_POS_ID")
        return "\n".join(item(r[0], r[1], 'rack_wiring', ICONS['slot_w']) for r in rs) or empty()
    if kind == 'rack_wiring':
        panel_check = rows(f"""
            SELECT p.PANEL_NAME FROM <DOMAIN>.PANEL p
            JOIN <DOMAIN>.CABINET_RACK r ON r.PANEL_ID=p.PANEL_ID
            JOIN <DOMAIN>.RACK_POSITION rp ON rp.RACK_ID=r.RACK_ID
            WHERE rp.RACK_POS_ID={_iid(item_id)}
        """)
        panel_name = (panel_check[0][0] or '') if panel_check else ''
        if 'FCS' in panel_name.upper():
            return _dcs_yokogawa_rack_wiring(item_id, panel_name)
        rs = rows(f"""
            SELECT a.APPAR_ID, RTRIM(a.APPAR_NAME), RTRIM(NVL(t.CMPNT_SYS_IO_TYPE_NAME,'')),
                   RTRIM(NVL(m.APPAR_MOD_NAME,'')),
                   (SELECT TOP 1 RTRIM(am.REMOTE_SYS_CABLE) FROM <DOMAIN>.APPARATUS am
                    WHERE am.REMOTE_APPAR_ID=a.APPAR_ID AND NVL(RTRIM(am.REMOTE_SYS_CABLE),' ') <> ' ' ORDER BY am.APPAR_ID),
                   RTRIM(NVL(ra.APPAR_NAME,''))
            FROM <DOMAIN>.APPARATUS a
            LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE t ON t.CMPNT_SYS_IO_TYPE_ID=a.CMPNT_SYS_IO_TYPE_ID
            LEFT JOIN <DOMAIN>.APPARATUS_MFR_MOD m ON m.APPAR_MOD_ID=a.APPAR_MOD_ID
            LEFT JOIN <DOMAIN>.APPARATUS ra ON ra.APPAR_ID=a.REMOTE_APPAR_ID
            WHERE a.RACK_POS_ID={_iid(item_id)} AND NVL(RTRIM(a.APPAR_NAME),' ') <> ' '
            ORDER BY a.APPAR_SEQ, a.APPAR_ID
        """)
        _out = []
        for r in rs:
            nm = r[1] or ''
            io_type = (r[2] or '').strip() or '\u2014'
            model = (r[3] or '').strip() or '\u2014'
            cable = (r[4] or '').strip() or '\u2014'
            remote = (r[5] or '').strip() or '\u2014'
            tip_lines = [f"IO Type: {io_type}", f"Model: {model}", f"System Cable: {cable}"]
            if remote != '\u2014':
                tip_lines.append(f"Remote: {remote}")
            tip = "\n".join(_da(x) for x in tip_lines)
            lbl = f'{_da(nm)}<span class="term-sig" data-tip="{tip}">\u24d8</span>'
            _out.append(item(r[0], nm, None, ICONS['cn_conn'], label=lbl))
        return "\n".join(_out) or empty()
    if kind == 'panel_strips':
        _pid = _iid(item_id)
        _cat = (rows(f"SELECT PANEL_CATEGORY_ID FROM <DOMAIN>.PANEL WHERE PANEL_ID={_pid}") or [[None]])[0][0]
        _sic = ICONS['strip_h'] if _cat == 1 else ICONS['strip']
        # Cabinet direct relationship: slot -> wiring equipment (APPARATUS cat 2) -> strips below it only.
        # Junction boxes / marshalling racks keep the older apparatus + orphan-strip logic.
        if _cat == 3:
            _aps = rows(f"SELECT DISTINCT a.APPAR_ID, RTRIM(a.APPAR_NAME) FROM <DOMAIN>.APPARATUS a "
                        f"JOIN <DOMAIN>.PANEL_STRIP s ON s.APPAR_ID=a.APPAR_ID "
                        f"WHERE a.PANEL_ID={_pid} AND a.APPAR_CAT_ID=2 AND NVL(RTRIM(a.APPAR_NAME),' ') <> ' ' "
                        f"ORDER BY a.APPAR_ID")
            _out = [item(r[0], r[1], 'apparatus_strips', ICONS['wiring_equip']) for r in _aps]
            _own = ",".join(str(r[0]) for r in _aps)
            _orph = (f"SELECT s.STRIP_ID, RTRIM(s.STRIP_NAME) FROM <DOMAIN>.PANEL_STRIP s "
                     f"WHERE s.PANEL_ID={_pid} AND NVL(RTRIM(s.STRIP_NAME),' ') <> ' ' "
                     f"AND (s.APPAR_ID IS NULL OR s.APPAR_ID NOT IN ({_own or '0'})) "
                     f"ORDER BY s.PANEL_STRIP_SEQ, s.STRIP_ID") if _own else (f"SELECT s.STRIP_ID, RTRIM(s.STRIP_NAME) FROM <DOMAIN>.PANEL_STRIP s "
                     f"WHERE s.PANEL_ID={_pid} AND NVL(RTRIM(s.STRIP_NAME),' ') <> ' ' "
                     f"ORDER BY s.PANEL_STRIP_SEQ, s.STRIP_ID")
            _out += [item(r[0], r[1], 'strip_channels', _sic) for r in rows(_orph)]
            return "\n".join(_out) or empty()
        # Wiring equipment (APPARATUS cat 2) owning strips on this panel.
        # TBRL-* is wiring equipment, NOT a terminal -> chip icon, own subtree.
        _aps = rows(f"SELECT DISTINCT a.APPAR_ID, RTRIM(a.APPAR_NAME) FROM <DOMAIN>.APPARATUS a "
                    f"JOIN <DOMAIN>.PANEL_STRIP s ON s.APPAR_ID=a.APPAR_ID "
                    f"WHERE a.PANEL_ID={_pid} AND a.APPAR_CAT_ID=2 AND NVL(RTRIM(a.APPAR_NAME),' ') <> ' ' "
                    f"ORDER BY a.APPAR_ID")
        _out = [item(r[0], r[1], 'apparatus_strips', ICONS['wiring_equip']) for r in _aps]
        _own = ",".join(str(r[0]) for r in _aps)
        _orph = (f"SELECT s.STRIP_ID, RTRIM(s.STRIP_NAME) FROM <DOMAIN>.PANEL_STRIP s "
                 f"WHERE s.PANEL_ID={_pid} AND NVL(RTRIM(s.STRIP_NAME),' ') <> ' ' "
                 f"AND (s.APPAR_ID IS NULL OR s.APPAR_ID NOT IN ({_own or '0'})) "
                 f"ORDER BY s.PANEL_STRIP_SEQ, s.STRIP_ID") if _own else                 (f"SELECT s.STRIP_ID, RTRIM(s.STRIP_NAME) FROM <DOMAIN>.PANEL_STRIP s "
                 f"WHERE s.PANEL_ID={_pid} AND NVL(RTRIM(s.STRIP_NAME),' ') <> ' ' "
                 f"ORDER BY s.PANEL_STRIP_SEQ, s.STRIP_ID")
        rs = rows(_orph)
        _out += [item(r[0], r[1], 'strip_channels', _sic) for r in rs]
        return "\n".join(_out) or empty()
    if kind == 'apparatus_strips':
        rs = rows(f"SELECT s.STRIP_ID, RTRIM(s.STRIP_NAME) FROM <DOMAIN>.PANEL_STRIP s WHERE s.APPAR_ID={_iid(item_id)} AND NVL(RTRIM(s.STRIP_NAME),' ') <> ' ' ORDER BY s.PANEL_STRIP_SEQ, s.STRIP_ID")
        return "\n".join(item(r[0], r[1], 'strip_channels', ICONS['strip']) for r in rs) or empty()
    if kind == 'strip_channels':
        rs = rows(f"SELECT c.CHANNEL_ID, RTRIM(c.CHANNEL_NAME) FROM <DOMAIN>.CHANNEL c WHERE c.STRIP_ID={_iid(item_id)} AND NVL(RTRIM(c.CHANNEL_NAME),' ') <> ' ' ORDER BY c.CHANNEL_SEQ, c.CHANNEL_ID")
        if rs:
            return "\n".join(item(r[0], r[1], 'channel_terms', ICONS['channel']) for r in rs) or empty()
        # legacy strip without channels (e.g. JB TS1): terminals straight under strip
        _tm = rows(f"SELECT t.TERM_ID, RTRIM(t.TERM_NUM) FROM <DOMAIN>.PANEL_STRIP_TERM t WHERE t.STRIP_ID={_iid(item_id)} AND NVL(RTRIM(t.TERM_NUM),' ') <> ' ' ORDER BY t.TERM_SEQ, t.TERM_ID")
        _out = []
        for tid, tnum in _tm:
            wt = rows(f"SELECT RTRIM(w.WIRE_TAG), NVL(RTRIM(w.POLARITY),'') FROM <DOMAIN>.WIRE_TERMINAL wt JOIN <DOMAIN>.WIRE w ON wt.WIRE_ID = w.WIRE_ID WHERE wt.TERM_ID={tid} AND wt.STRIP_ID={_iid(item_id)} AND wt.CABLE_SIDE=2 AND w.CABLE_ID<>1")
            sig = wt[0][0] if wt else ''
            pol = wt[0][1] if wt else ''
            if sig or pol:
                disp = f"{tnum} [{sig}] / [{pol}]"
            else:
                disp = tnum
            _out.append(item(tid, tnum, None, ICONS['terminal'], label=disp, tooltip=(f"Terminal {tnum}\nSignal: {sig or '-'}\nPolarity: {pol or '-'}")))
        return "\n".join(_out) or empty()
    if kind == 'channel_terms':
        _cid = _iid(item_id)
        _tm = rows(f"SELECT t.TERM_ID, RTRIM(t.TERM_NUM) FROM <DOMAIN>.PANEL_STRIP_TERM t WHERE t.CHANNEL_ID={_cid} AND NVL(RTRIM(t.TERM_NUM),' ') <> ' ' ORDER BY t.TERM_SEQ_IN_CHANNEL, t.TERM_SEQ, t.TERM_ID")
        _out = []
        for tid, tnum in _tm:
            wt = rows(f"SELECT RTRIM(w.WIRE_TAG), NVL(RTRIM(w.POLARITY),'') FROM <DOMAIN>.WIRE_TERMINAL wt JOIN <DOMAIN>.WIRE w ON wt.WIRE_ID = w.WIRE_ID WHERE wt.TERM_ID={tid} AND wt.CHANNEL_ID={_cid} AND wt.CABLE_SIDE=2 AND w.CABLE_ID<>1")
            sig = wt[0][0] if wt else ''
            pol = wt[0][1] if wt else ''
            if sig or pol:
                disp = f"{tnum} [{sig}] / [{pol}]"
            else:
                disp = tnum
            _out.append(item(tid, tnum, None, ICONS['terminal'], label=disp, tooltip=(f"Terminal {tnum}\nSignal: {sig or '-'}\nPolarity: {pol or '-'}")))
        # locked document attached to the channel = CONTROL_SYSTEM_TAG in OBJECT_REGISTRY
        _dc = rows(f"SELECT o.OBJECT_INTERNAL_ID1, RTRIM(o.OBJECT_NAME1) FROM <DOMAIN>.OBJECT_REGISTRY o "
                   f"WHERE o.ENTITY_NAME='CONTROL_SYSTEM_TAG' AND o.PARENT_OBJECT_ID IN ("
                   f"SELECT c.OBJECT_ID FROM <DOMAIN>.OBJECT_REGISTRY c "
                   f"WHERE c.ENTITY_NAME='CHANNEL' AND c.OBJECT_INTERNAL_ID1={_cid}) "
                   f"AND NVL(RTRIM(o.OBJECT_NAME1),' ') <> ' ' ORDER BY 2")
        _out += [item(r[0], r[1], None, ICONS['doc_lock']) for r in _dc]
        return "\n".join(_out) or empty()
    if kind in ('panels_loc','panels_plant_loc'):
        # SPI parity: folder per PANEL_LOCATION (77 lokasi named, alfabetis, termasuk
        # yang belum dipakai panel). Panel tanpa lokasi (PANEL_LOC_ID=0) tidak muncul
        # di sini — hanya di Panels by Category. Klik lokasi -> daftar panelnya.
        if _iid(item_id):
            rs = rows(f"SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.PANEL p WHERE p.PANEL_LOC_ID={_iid(item_id)}{uc('p.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY p.PANEL_NAME")
            return "\n".join(item(r[0], r[1], None, ICONS['panel']) for r in rs) or empty()
        rs = rows(f"SELECT loc.PANEL_LOC_ID, RTRIM(loc.PANEL_LOC_NAME) FROM <DOMAIN>.PANEL_LOCATION loc WHERE loc.PANEL_LOC_ID<>0 AND RTRIM(loc.PANEL_LOC_NAME) IS NOT NULL AND RTRIM(loc.PANEL_LOC_NAME)<>' ' ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'panels_loc', ICONS['location'], filt=False) for r in rs) or empty()
    if kind in ('cables_unit','cables_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND cb.UNIT_ID={U}" if U else ""
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.CABLE cb WHERE cb.CABLE_TYPE_ID=ct.CABLE_TYPE_ID{eu}{ff})"
        rs = rows(f"SELECT ct.CABLE_TYPE_ID, RTRIM(ct.CABLE_TYPE_NAME) FROM <DOMAIN>.CABLE_TYPE ct WHERE (RTRIM(ct.CABLE_TYPE_NAME) IS NOT NULL AND RTRIM(ct.CABLE_TYPE_NAME) <> ' '){ex} ORDER BY ct.CABLE_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'cable_types', ICONS['cable_type']) for r in rs) or empty()
    if kind == 'cable_types':
        rs = rows(f"SELECT cb.CABLE_ID, RTRIM(cb.CABLE_NUM) FROM <DOMAIN>.CABLE cb WHERE cb.CABLE_TYPE_ID={_iid(item_id)}{uc('cb.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY cb.CABLE_NUM")
        return "\n".join(item(r[0], r[1], 'cable_sets', ICONS['cable']) for r in rs) or empty()
    if kind == 'cable_sets':
        rs = rows(f"SELECT cs.CABLE_SET_ID, NVL(RTRIM(cs.CABLE_SET_NAME),'Set '||cs.CABLE_SET_ID) FROM <DOMAIN>.CABLE_SET cs WHERE cs.CABLE_ID={_iid(item_id)} ORDER BY cs.CABLE_SET_SEQ, cs.CABLE_SET_ID")
        return "\n".join(item(f"{_iid(item_id)}:{r[0]}", r[1], 'cable_wires', ICONS['cable_set']) for r in rs) or empty()
    if kind == 'cable_wires':
        _p = str(item_id).split(':')
        _cid = _p[0] if _p else '0'
        _csid = _p[1] if len(_p) > 1 else '0'
        rs = rows(f"SELECT w.WIRE_ID, NVL(RTRIM(w.WIRE_TAG),'Wire '||w.WIRE_ID), NVL(RTRIM(w.POLARITY),'') FROM <DOMAIN>.WIRE w WHERE w.CABLE_ID={_cid} AND w.CABLE_SET_ID={_csid} ORDER BY w.WIRE_ID")
        _wo = [item(r[0], r[1], None, ICONS['shield'] if (r[2] or '').strip().upper()=='S' else ICONS['wire']) for r in rs]
        return "\n".join(_wo) or empty()
    if kind in ('cross_cables_unit','cross_cables_plant'):
        rs = rows("SELECT TERM_SEQ, RTRIM(TERM1) FROM <DOMAIN>.CROSSTAB ORDER BY TERM_SEQ")
        return "\n".join(item(r[0], r[1], None, ICONS['cable']) for r in rs) or empty()
    if kind in ('datasheets_unit','datasheets_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND s2.UNIT_ID={U}" if U else ""
        exf = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.SPEC_SHEET_DATA s2 JOIN <DOMAIN>.DRAWING d ON d.DWG_ID=s2.DWG_ID JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s2.CMPNT_ID WHERE s2.SPEC_FORM_ID=s.SPEC_FORM_ID AND s2.DWG_ID>0{eu}{ff})" if ff else ""
        rs = rows(f"SELECT MIN(s.SPEC_FORM_ID), NVL(RTRIM(sf.SPEC_NAME),'(No Format)') FROM <DOMAIN>.SPEC_SHEET_DATA s LEFT JOIN <DOMAIN>.SPEC_FORM sf ON sf.SPEC_FORM_ID=s.SPEC_FORM_ID WHERE 1=1{uc('s.UNIT_ID')}{exf} GROUP BY NVL(RTRIM(sf.SPEC_NAME),'(No Format)') ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'datasheet_formats', ICONS['tfolder']) for r in rs) or empty()
    if kind == 'datasheet_formats':
        rs = rows(f"SELECT MIN(d.DWG_ID), NVL(RTRIM(d.DWG_NAME),'DS-'||MIN(d.DWG_ID)) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON d.DWG_ID=s.DWG_ID WHERE s.SPEC_FORM_ID IN (SELECT SPEC_FORM_ID FROM <DOMAIN>.SPEC_FORM WHERE NVL(RTRIM(SPEC_NAME),'(No Format)')=NVL((SELECT RTRIM(SPEC_NAME) FROM <DOMAIN>.SPEC_FORM WHERE SPEC_FORM_ID={_iid(item_id)}),'(No Format)')) AND d.DWG_ID>0{uc('s.UNIT_ID')}{_node_filter_sql('datasheet_formats', item_id)} GROUP BY RTRIM(d.DWG_NAME) ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'datasheet_docs', ICONS['doc']) for r in rs) or empty()
    if kind == 'datasheet_docs':
        _nm = f"NVL((SELECT RTRIM(DWG_NAME) FROM <DOMAIN>.DRAWING WHERE DWG_ID={_iid(item_id)}),'~'||{_iid(item_id)})"
        _fm = f"(SELECT MIN(s2.SPEC_FORM_ID) FROM <DOMAIN>.SPEC_SHEET_DATA s2 WHERE s2.DWG_ID={_iid(item_id)})"
        rs = rows(f"SELECT DISTINCT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID WHERE s.DWG_ID IN (SELECT d.DWG_ID FROM <DOMAIN>.DRAWING d WHERE NVL(RTRIM(d.DWG_NAME),'~'||d.DWG_ID)={_nm}) AND s.SPEC_FORM_ID IN (SELECT SPEC_FORM_ID FROM <DOMAIN>.SPEC_FORM WHERE NVL(RTRIM(SPEC_NAME),'(No Format)')=NVL((SELECT RTRIM(SPEC_NAME) FROM <DOMAIN>.SPEC_FORM WHERE SPEC_FORM_ID={_fm}),'(No Format)')){_node_filter_sql(kind, item_id)} ORDER BY 2")
        return "\n".join(f'<li><span class="node leaf" data-kind="tags" data-id="{r[0]}" data-name="{_da(r[1])}" onclick="event.stopPropagation();selectChildNode(this)"><span class="ic">{ICONS["tag"]}</span>{esc(r[1])}</span></li>' for r in rs) or empty()
    if kind in ('drawings_unit','drawings_plant'):
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID=dt.DWG_TYPE_ID AND d.UNIT_ID={U})" if U else f" AND EXISTS (SELECT 1 FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID=dt.DWG_TYPE_ID)"
        rs = rows(f"SELECT dt.DWG_TYPE_ID, RTRIM(dt.DWG_TYPE_NAME) FROM <DOMAIN>.DRAWING_TYPE dt WHERE dt.DWG_TYPE_ID<>1 AND (RTRIM(dt.DWG_TYPE_NAME) IS NOT NULL AND RTRIM(dt.DWG_TYPE_NAME) <> ' '){ex} ORDER BY dt.DWG_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'drawing_types', ICONS['doc']) for r in rs) or empty()
    if kind == 'drawing_types':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID={_iid(item_id)}{uc('d.UNIT_ID')}{_node_filter_sql('drawing_types', item_id)} ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], 'drawing_docs', ICONS['doc']) for r in rs) or empty()
    if kind == 'drawing_docs':
        rs = rows(f"SELECT DISTINCT s.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON s.DWG_ID=d.DWG_ID JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID WHERE c.DWG_ID={_iid(item_id)} AND s.DWG_ID IS NOT NULL{_node_filter_sql('drawing_docs', item_id)} ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], 'datasheet_docs', ICONS['doc']) for r in rs) or empty()
    if kind in ('telecom_unit','telecom_plant'):
        rs = rows(f"SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.PANEL p WHERE (p.PANEL_CATEGORY_ID=7 OR RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%TELECOM%' OR p.PANEL_CATEGORY_ID IS NULL){uc('p.UNIT_ID')} ORDER BY p.PANEL_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tfolder']) for r in rs) or empty()
    if kind in ('spec_forms_unit','spec_forms_plant'):
        # Specification Forms: Form No + Description -> Tags
        # Only forms that have tags in this unit (or plant)
        ff = _node_filter_sql(kind, 0)
        eu = f" AND s.UNIT_ID={U}" if U else ""
        # Get distinct spec forms with tags in this unit
        rs = rows(f"SELECT sf.SPEC_FORM_ID, NVL(RTRIM(sf.SPEC_NAME),'(No Name)'), NVL(RTRIM(sf.SPEC_DESC),'') FROM <DOMAIN>.SPEC_FORM sf JOIN <DOMAIN>.SPEC_SHEET_DATA s ON s.SPEC_FORM_ID=sf.SPEC_FORM_ID WHERE sf.SPEC_FORM_ID<>0{eu}{ff} GROUP BY sf.SPEC_FORM_ID, sf.SPEC_NAME, sf.SPEC_DESC ORDER BY sf.SPEC_NAME")
        return "\n".join(item(r[0], f"{r[1]} — {r[2]}" if r[2] else r[1], 'spec_form_tags', ICONS['tfolder']) for r in rs) or empty()
    if kind == 'spec_form_tags':
        # Tags under a specific spec form in this unit/plant
        ff = _node_filter_sql(kind, item_id)
        eu = f" AND s.UNIT_ID={U}" if U else ""
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID WHERE s.SPEC_FORM_ID={_iid(item_id)}{eu}{ff} GROUP BY c.CMPNT_ID, c.CMPNT_NAME ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tag']) for r in rs) or empty()
    if kind in ('proc_equip_unit','proc_equip_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND e.UNIT_ID={U}" if U else ""
        # group by type NAME so duplicate EQUIPMENT_TYPE rows (same name, different id/unit) collapse into one folder
        ex = (f" AND EXISTS (SELECT 1 FROM <DOMAIN>.EQUIPMENT e JOIN <DOMAIN>.EQUIPMENT_TYPE etx "
              f"ON e.EQUIP_TYPE_ID=etx.EQUIP_TYPE_ID WHERE RTRIM(etx.EQUIP_TYPE_NAME)=RTRIM(et.EQUIP_TYPE_NAME){eu}{ff})")
        rs = rows(f"SELECT MIN(et.EQUIP_TYPE_ID), RTRIM(et.EQUIP_TYPE_NAME) FROM <DOMAIN>.EQUIPMENT_TYPE et "
                  f"WHERE (RTRIM(et.EQUIP_TYPE_NAME) IS NOT NULL AND RTRIM(et.EQUIP_TYPE_NAME) <> ' '){ex} "
                  f"GROUP BY RTRIM(et.EQUIP_TYPE_NAME) ORDER BY RTRIM(et.EQUIP_TYPE_NAME)")
        return "\n".join(item(r[0], r[1], 'equip_types', ICONS['tfolder']) for r in rs) or empty()
    if kind == 'equip_types':
        # representative type id -> name -> all equipment of that name across units, sorted by equip no
        tn = rows(f"SELECT RTRIM(EQUIP_TYPE_NAME) FROM <DOMAIN>.EQUIPMENT_TYPE WHERE EQUIP_TYPE_ID={_iid(item_id)}")
        if tn and tn[0][0]:
            name = str(tn[0][0]).replace("'", "''")
            rs = rows(f"SELECT e.EQUIP_ID, RTRIM(e.EQUIP_NAME) FROM <DOMAIN>.EQUIPMENT e "
                      f"JOIN <DOMAIN>.EQUIPMENT_TYPE et ON e.EQUIP_TYPE_ID=et.EQUIP_TYPE_ID "
                      f"WHERE RTRIM(et.EQUIP_TYPE_NAME)='{name}'{uc('e.UNIT_ID')}{_node_filter_sql(kind, item_id)} "
                      f"ORDER BY e.EQUIP_NAME")
        else:
            rs = rows(f"SELECT e.EQUIP_ID, RTRIM(e.EQUIP_NAME) FROM <DOMAIN>.EQUIPMENT e WHERE e.EQUIP_TYPE_ID={_iid(item_id)}{uc('e.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY e.EQUIP_NAME")
        return "\n".join(item(r[0], r[1], 'equip_tags', ICONS['proc_equip'], nkind='equip_types') for r in rs) or empty()
    if kind in ('lines_unit','lines_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND l.UNIT_ID={U}" if U else ""
        # group by type NAME so duplicate LINE_TYPE rows (same name, different id/unit) collapse into one folder
        ex = (f" AND EXISTS (SELECT 1 FROM <DOMAIN>.LINE l JOIN <DOMAIN>.LINE_TYPE ltx "
              f"ON l.LINE_TYPE_ID=ltx.LINE_TYPE_ID WHERE RTRIM(ltx.LINE_TYPE_NAME)=RTRIM(lt.LINE_TYPE_NAME){eu}{ff})")
        rs = rows(f"SELECT MIN(lt.LINE_TYPE_ID), RTRIM(lt.LINE_TYPE_NAME) FROM <DOMAIN>.LINE_TYPE lt "
                  f"WHERE (RTRIM(lt.LINE_TYPE_NAME) IS NOT NULL AND RTRIM(lt.LINE_TYPE_NAME) <> ' '){ex} "
                  f"GROUP BY RTRIM(lt.LINE_TYPE_NAME) ORDER BY RTRIM(lt.LINE_TYPE_NAME)")
        return "\n".join(item(r[0], r[1], 'line_types', ICONS['tfolder']) for r in rs) or empty()
    if kind == 'line_types':
        # representative type id -> name -> all lines of that name across units, sorted by line no
        tn = rows(f"SELECT RTRIM(LINE_TYPE_NAME) FROM <DOMAIN>.LINE_TYPE WHERE LINE_TYPE_ID={_iid(item_id)}")
        if tn and tn[0][0]:
            name = str(tn[0][0]).replace("'", "''")
            rs = rows(f"SELECT l.LINE_ID, RTRIM(l.LINE_NUM) FROM <DOMAIN>.LINE l "
                      f"JOIN <DOMAIN>.LINE_TYPE lt ON l.LINE_TYPE_ID=lt.LINE_TYPE_ID "
                      f"WHERE RTRIM(lt.LINE_TYPE_NAME)='{name}'{uc('l.UNIT_ID')}{_node_filter_sql(kind, item_id)} "
                      f"ORDER BY l.LINE_NUM")
        else:
            rs = rows(f"SELECT l.LINE_ID, RTRIM(l.LINE_NUM) FROM <DOMAIN>.LINE l WHERE l.LINE_TYPE_ID={_iid(item_id)}{uc('l.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY l.LINE_NUM")
        return "\n".join(item(r[0], r[1], 'line_tags', ICONS['line'], nkind='line_types') for r in rs) or empty()
    if kind == 'line_tags':
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.LINE_ID={_iid(item_id)}{_node_filter_sql(kind, item_id)} ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tag']) for r in rs) or empty()
    if kind == 'equip_tags':
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.EQUIP_ID={_iid(item_id)}{_node_filter_sql(kind, item_id)} ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tag']) for r in rs) or empty()
    if kind in ('fieldbus_unit','fieldbus_plant'):
        rs = rows("SELECT s.CMPNT_ID, RTRIM(s.GROUP_NAME) FROM <DOMAIN>.FF_SEGMENT s ORDER BY s.GROUP_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tfolder']) for r in rs) or empty()
    # Hook-Up hierarchy (SPI order): Type -> Typical -> (Tag No / Item).
    # Unit context (U) scopes typicals/tags to that unit; plant context lists all.
    if kind in ('hookups_unit', 'hookups_plant') and not _iid(item_id):
        ff = _node_filter_sql(kind, 0)
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.HOOK_UP_COMPONENT hc WHERE hc.HU_ID=h.HU_ID AND hc.UNIT_ID={U})" if U else " AND EXISTS (SELECT 1 FROM <DOMAIN>.HOOK_UP_COMPONENT hc WHERE hc.HU_ID=h.HU_ID)"
        rs = rows(f"SELECT DISTINCT ht.HU_TYPE_ID, RTRIM(ht.HU_TYPE_NAME) FROM <DOMAIN>.HOOK_UP h JOIN <DOMAIN>.HOOK_UP_TYPE ht ON ht.HU_TYPE_ID=h.HU_TYPE_ID WHERE h.HU_ID > 0{ex}{ff} ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'hookup_types', ICONS['hookup_type']) for r in rs) or empty()
    if kind == 'hookup_types':
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.HOOK_UP_COMPONENT hc WHERE hc.HU_ID=h.HU_ID AND hc.UNIT_ID={U})" if U else ""
        rs = rows(f"SELECT h.HU_ID, RTRIM(h.HU_NAME) FROM <DOMAIN>.HOOK_UP h WHERE h.HU_ID>0 AND h.HU_TYPE_ID={_iid(item_id)}{ex}{_node_filter_sql('hookup_types', item_id)} ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'hookup_typical', ICONS['hookup_typical'], filt=False) for r in rs) or empty()
    if kind == 'hookup_typical':
        return "\n".join([item(item_id, 'Tag No', 'hookup_tags', ICONS['tag'], filt=False), item(item_id, 'Item', 'hookup_items', ICONS['tfolder'], filt=False)])
    if kind == 'hookup_tags':
        ex = f" AND hc.UNIT_ID={U}" if U else ""
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.HOOK_UP_COMPONENT hc JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=hc.CMPNT_ID WHERE hc.HU_ID={_iid(item_id)}{ex} ORDER BY 2")
        return "\n".join(item(r[0], r[1], None, ICONS['tag']) for r in rs) or empty()
    if kind == 'hookup_items':
        fid = _iid(item_id)
        # Per-typical item list only (HOOK_UP_ITEM_LIST), NOT the whole sub-library.
        # No active-library restriction so typicals from any hookup library show their items.
        rs = rows(f"SELECT il.ITEM_LIST_ID, RTRIM(il.HUI_NUMBER)||' - '||RTRIM(il.HUI_DESC) FROM <DOMAIN>.HOOK_UP_ITEM_LIST l JOIN <DOMAIN>.ITEM_LIST il ON il.ITEM_LIST_ID=l.ITEM_LIST_ID WHERE l.HU_ID={fid} ORDER BY l.ITEM_ORDER, il.HUI_NUMBER")
        return "\n".join(item(r[0], r[1], None, ICONS['doc']) for r in rs) or empty()
    if kind == 'reference_docs_plant' and not _iid(item_id):
        rs = rows(f"SELECT DISTINCT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.DRAWING d JOIN <DOMAIN>.PLANT_AREA_UNIT u ON d.UNIT_ID=u.UNIT_ID WHERE d.DWG_TYPE_ID=1 AND d.UNIT_ID<>0 ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'reference_docs_units', ICONS['unit'], filt=False) for r in rs) or empty()
    if kind == 'reference_docs_units':
        rs = rows(f"SELECT DISTINCT d.DWG_TYPE_ID, RTRIM(dt.DWG_TYPE_NAME) FROM <DOMAIN>.DRAWING d JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID WHERE d.DWG_TYPE_ID=1 AND d.UNIT_ID={_iid(item_id)} ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'reference_docs_types', ICONS['tfolder'], filt=False) for r in rs) or empty()
    if kind == 'reference_docs_types':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID={_iid(item_id)} AND d.UNIT_ID={_node_filter_sql('reference_docs_units', item_id).split('AND d.UNIT_ID=')[1].split(' ')[0] if 'AND d.UNIT_ID=' in _node_filter_sql('reference_docs_units', item_id) else '0'} ORDER BY d.DWG_NAME")
        # Use simpler approach: get the unit from parent
        return "\n".join(item(r[0], r[1], 'reference_doc_tags', ICONS['doc']) for r in rs) or empty()
    if kind == 'reference_doc_tags':
        rs = rows(f"SELECT DISTINCT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.DWG_ID={_iid(item_id)} AND NVL(RTRIM(c.CMPNT_NAME),' ') <> ' ' ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'tag_children', ICONS['tag']) for r in rs) or empty()
    if kind in ('controllers_unit','controllers_plant'):
        rs = rows(f"SELECT DISTINCT a.AREA_ID, RTRIM(a.AREA_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.PLANT_AREA a ON c.AREA_ID=a.AREA_ID WHERE 1=1{uc('c.UNIT_ID')} ORDER BY a.AREA_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_areas', ICONS['area']) for r in rs) or empty()
    if kind == 'ctrl_areas':
        rs = rows(f"SELECT DISTINCT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.PLANT_AREA_UNIT u ON c.UNIT_ID=u.UNIT_ID WHERE c.AREA_ID={_iid(item_id)} AND c.UNIT_ID<>0{uc('c.UNIT_ID')}{_node_filter_sql('ctrl_areas', item_id)} ORDER BY u.UNIT_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_units', ICONS['unit']) for r in rs) or empty()
    if kind == 'ctrl_units':
        rs = rows(f"SELECT DISTINCT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.APPARATUS a ON a.CONTROLLER_ID=c.CONTROLLER_ID JOIN <DOMAIN>.PANEL p ON a.PANEL_ID=p.PANEL_ID WHERE c.UNIT_ID={_iid(item_id)} AND a.PANEL_ID<>0{_node_filter_sql('ctrl_units', item_id)} ORDER BY p.PANEL_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_panels', ICONS['dcs']) for r in rs) or empty()
    if kind == 'ctrl_panels':
        rs = rows(f"SELECT DISTINCT c.CONTROLLER_ID, RTRIM(c.CONTROLLER_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.APPARATUS a ON a.CONTROLLER_ID=c.CONTROLLER_ID WHERE a.PANEL_ID={_iid(item_id)} AND c.CONTROLLER_ID<>0 AND (RTRIM(c.CONTROLLER_NAME) IS NOT NULL AND RTRIM(c.CONTROLLER_NAME) <> ' '){_node_filter_sql('ctrl_panels', item_id)} ORDER BY c.CONTROLLER_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_racks', ICONS['controller']) for r in rs) or empty()
    if kind == 'ctrl_racks':
        # ponytail: rack per controller dari CABINET_RACK/RACK_POSITION; slot lalu wiring equipment
        rs = rows(f"SELECT DISTINCT rp.RACK_ID, RTRIM(cr.CABINET_RACK_NAME) FROM <DOMAIN>.RACK_POSITION rp JOIN <DOMAIN>.CABINET_RACK cr ON cr.RACK_ID=rp.RACK_ID WHERE rp.CONTROLLER_ID={_iid(item_id)} AND NVL(RTRIM(cr.CABINET_RACK_NAME),' ') <> ' ' ORDER BY 1")
        return "\n".join(item(r[0], r[1], 'rack_slots', ICONS['rack']) for r in rs) or empty()
    if kind == 'rack_slots':
        rs = rows(f"SELECT rp.RACK_POS_ID, RTRIM(rp.RACK_POS_NAME) FROM <DOMAIN>.RACK_POSITION rp WHERE rp.RACK_ID={_iid(item_id)} AND NVL(RTRIM(rp.RACK_POS_NAME),' ') <> ' ' ORDER BY rp.RACK_POS_SEQ, rp.RACK_POS_ID")
        return "\n".join(item(r[0], r[1], 'rack_wiring', ICONS['slot_w']) for r in rs) or empty()
    if kind == 'rack_wiring':
        rs = rows(f"SELECT a.APPAR_ID, RTRIM(a.APPAR_NAME) FROM <DOMAIN>.APPARATUS a WHERE a.RACK_POS_ID={_iid(item_id)} AND NVL(RTRIM(a.APPAR_NAME),' ') <> ' ' ORDER BY a.APPAR_SEQ, a.APPAR_ID")
        return "\n".join(item(r[0], r[1], None, ICONS['cn_conn']) for r in rs) or empty()
    if kind in ('dwg_blocks_unit','dwg_blocks_plant'):
        rs = rows("SELECT 0, RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME) FROM <DOMAIN>.DRAWING_EXTERNAL_BLOCK_TYPE b WHERE RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME) != '' ORDER BY b.DWG_EXTERNAL_BLK_TYPE_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc']) for r in rs) or empty()
    if kind in ('elec_equip_unit','elec_equip_plant'):
        eu = f" AND e.UNIT_ID={U}" if U else ""
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.ELECTRICAL_EQUIPMENT e WHERE e.ELECT_EQUIP_TYPE_ID=et.ELECT_EQUIP_TYPE_ID{eu})"
        rs = rows(f"SELECT et.ELECT_EQUIP_TYPE_ID, RTRIM(et.ELECT_EQUIP_TYPE_NAME) FROM <DOMAIN>.ELECTRICAL_EQUIPMENT_TYPE et WHERE (RTRIM(et.ELECT_EQUIP_TYPE_NAME) IS NOT NULL AND RTRIM(et.ELECT_EQUIP_TYPE_NAME) <> ' '){ex} ORDER BY et.ELECT_EQUIP_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'elec_types', ICONS['tfolder']) for r in rs) or empty()
    if kind == 'elec_types':
        rs = rows(f"SELECT e.ELECT_EQUIP_ID, RTRIM(e.ELECT_EQUIP_NAME) FROM <DOMAIN>.ELECTRICAL_EQUIPMENT e WHERE e.ELECT_EQUIP_TYPE_ID={_iid(item_id)}{uc('e.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY e.ELECT_EQUIP_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tfolder']) for r in rs) or empty()
    if kind in ('test_equip_unit','test_equip_plant'):
        rs = rows(f"SELECT t.CALIB_EQUIP_ID, RTRIM(t.CALIB_EQUIP_NAME) FROM <DOMAIN>.CALIBRATION_EQUIPMENT t WHERE 1=1{uc('t.UNIT_ID')} ORDER BY t.CALIB_EQUIP_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['tfolder']) for r in rs) or empty()
    if kind == 'functional_req':
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_CAT_ID=8{uc('c.UNIT_ID')} ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], 'tag_children', ICONS['tag']) for r in rs) or empty()
    if kind == 'electrical_tags':
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_CAT_ID=5{uc('c.UNIT_ID')} ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], 'tag_children', ICONS['tag']) for r in rs) or empty()
    if kind == 'loop_layout':
        rs = rows(f"SELECT s.LOOP_SET_ID, RTRIM(s.LOOP_SET_NAME) FROM <DOMAIN>.ESL_SETTING s WHERE 1=1{uc('s.UNIT_ID')} ORDER BY s.LOOP_SET_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc']) for r in rs) or empty()
    if kind == 'spec_forms':
        ff = _node_filter_sql(kind, 0)
        eu = f" AND s.UNIT_ID={U}" if U else ""
        rs = rows(f"SELECT sf.SPEC_FORM_ID, NVL(RTRIM(sf.SPEC_FORM_CNUM),''), NVL(RTRIM(sf.SPEC_NAME),''), NVL(RTRIM(sf.SPEC_DESC),'') FROM <DOMAIN>.SPEC_FORM sf JOIN <DOMAIN>.SPEC_SHEET_DATA s ON s.SPEC_FORM_ID=sf.SPEC_FORM_ID WHERE sf.SPEC_FORM_ID<>0{eu}{ff} GROUP BY sf.SPEC_FORM_ID, sf.SPEC_FORM_CNUM, sf.SPEC_NAME, sf.SPEC_DESC ORDER BY sf.SPEC_FORM_CNUM")
        return "\n".join(item(r[0], f"{r[1]} — {r[2]}" + (f" — {r[3]}" if r[3] else ""), 'spec_form_tags', ICONS['tfolder']) for r in rs) or empty()
    if kind == 'uncoupled_cs_tags':
        rs = rows(f"SELECT cs.CS_TAG_ID, RTRIM(cs.CS_TAG_NAME) FROM <DOMAIN>.CONTROL_SYSTEM_TAG cs WHERE (cs.CMPNT_ID IS NULL OR cs.CMPNT_ID=0){uc('cs.UNIT_ID')} ORDER BY cs.CS_TAG_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['cs_tag']) for r in rs) or empty()
    if kind == 'cs_tags_folder':
        rs = rows(f"SELECT CS_TAG_ID, RTRIM(CS_TAG_NAME) FROM <DOMAIN>.CONTROL_SYSTEM_TAG WHERE CMPNT_ID = {_iid(item_id)} AND RTRIM(CS_TAG_NAME) != '' ORDER BY CS_TAG_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['cs_tag']) for r in rs) or empty()
    if kind == 'loop_drawings_folder':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.LOOP_DRAWING ld JOIN <DOMAIN>.DRAWING d ON ld.DWG_ID = d.DWG_ID WHERE ld.LOOP_ID IN (SELECT LOOP_ID FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID = {_iid(item_id)}) AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != '' ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc_cascade']) for r in rs) or empty()
    if kind == 'process_data_folder':
        rs = rows(f"SELECT DISTINCT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_NAME LIKE (SELECT RTRIM(CMPNT_NAME) + '%' FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID = {_iid(item_id)}) AND d.DWG_ID > 0 ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc_cascade']) for r in rs) or empty()
    if kind == 'spec_sheets_folder':
        rs = rows(f"SELECT DISTINCT s.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON s.DWG_ID = d.DWG_ID WHERE s.CMPNT_ID = {_iid(item_id)} AND d.DWG_ID > 0 ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc_cascade']) for r in rs) or empty()
    if kind == 'documents_folder':
        rs = rows(f"SELECT CMPNT_DOC_ID, RTRIM(DOCUMENT_NAME) FROM <DOMAIN>.COMPONENT_DOCUMENT WHERE CMPNT_ID = {_iid(item_id)} AND RTRIM(DOCUMENT_NAME) != '' ORDER BY DOCUMENT_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc']) for r in rs) or empty()
    if kind == 'cables_folder':
        rs = rows(f"SELECT DISTINCT c.CABLE_ID, RTRIM(c.CABLE_NAME) FROM <DOMAIN>.WIRE_TERMINAL wt JOIN <DOMAIN>.WIRE w ON wt.WIRE_ID = w.WIRE_ID JOIN <DOMAIN>.CABLE c ON w.CABLE_ID = c.CABLE_ID WHERE wt.CMPNT_ID = {_iid(item_id)} AND c.CABLE_ID <> 1 AND NVL(RTRIM(c.CABLE_NAME),' ') <> ' ' ORDER BY c.CABLE_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['cable']) for r in rs) or empty()
    if kind == 'hookup_drawings_folder':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_NAME LIKE (SELECT RTRIM(CMPNT_NAME) + '%' FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID = {_iid(item_id)}) AND d.DWG_NAME LIKE '%HOOKUP%' AND d.DWG_ID > 0 ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], None, ICONS['doc_cascade']) for r in rs) or empty()
    if kind == 'dcs_yokogawa_node':
        parts = item_id.split('_')
        if len(parts) >= 4:
            return _dcs_yokogawa_node_children(parts[2], parts[3])
        return empty()
    if kind == 'dcs_yokogawa_io_unit':
        parts = item_id.split('_')
        if len(parts) >= 5:
            return _dcs_yokogawa_io_unit_children(parts[2], parts[3], parts[4])
        return empty()
    if kind == 'dcs_yokogawa_module':
        parts = item_id.split('_')
        if len(parts) >= 6:
            return _dcs_yokogawa_module_children(parts[2], parts[3], parts[4], parts[5])
        return empty()
    if kind == 'dcs_yokogawa_channel':
        parts = item_id.split('_')
        if len(parts) >= 7:
            return _dcs_yokogawa_channel_children(parts[2], parts[3], parts[4], parts[5], parts[6])
        return empty()
    return empty()

@app.get("/api/tree/children")
def api_tree_children():
    kind = request.args.get('kind', '')
    scope = request.args.get('scope', '')
    item = request.args.get('item', '')
    unit = None
    plant = None
    if scope.startswith('unit:'):
        unit = scope[5:]
    elif scope.startswith('plant:'):
        plant = scope[6:]
    return _tree_child_items_html(kind, unit, plant, item)


# === Milestone API for report change tracking ===
def _get_milestone(report_kind, unit_num):
    sql = f"""SELECT milestone_seq, milestone_rev, changes_log_seq, issued_at, issued_by, package_doc_id, notes
              FROM <DOMAIN>.WEBSPI_REPORT_MILESTONE
              WHERE report_kind = '{report_kind}' AND unit_num = {unit_num}
              ORDER BY milestone_seq DESC"""
    rs = q(sql)
    if rs:
        r = rs[0]
        return {'milestone_seq': r[0], 'milestone_rev': r[1], 'changes_log_seq': r[2],
                'issued_at': r[3], 'issued_by': r[4], 'package_doc_id': r[5], 'notes': r[6]}
    return None

def _fetch_changes_since(report_kind, unit_num, since_seq):
    if report_kind == 'instrument_list':
        table_names = "('COMPONENT','UDF_COMPONENT')"
    elif report_kind == 'instrument_index':
        table_names = "('COMPONENT','UDF_COMPONENT','LOOP')"
    elif report_kind == 'io_list':
        table_names = "('COMPONENT','UDF_COMPONENT','APPARATUS','CHANNEL','WIRE_TERMINAL','PANEL_STRIP')"
    else:
        return []
    sql = f"""SELECT cl.SEQ_NUM, cl.TABLE_NAME, cl.COL_NAME, cl.OLD_VALUE, cl.NEW_VALUE, cl.DATE_TIME, cl.USER_NAME, cl.PK_LIST_COL_NAMES, cl.PK_LIST_COL_VALUES
              FROM <DOMAIN>.CHANGES_LOG cl
              WHERE cl.SEQ_NUM > {since_seq} AND cl.TABLE_NAME IN {table_names}
                AND EXISTS (SELECT 1 FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_ID = CAST(cl.PK_LIST_COL_VALUES AS INT) {uc('c.UNIT_ID')})
              ORDER BY cl.SEQ_NUM"""
    return q(sql) or []

@app.get("/api/milestone/<report_kind>/<int:unit_num>")
def api_get_milestone(report_kind, unit_num):
    if report_kind not in ('instrument_list', 'instrument_index', 'io_list'):
        return jsonify({'error': 'Invalid report kind'}), 400
    ms = _get_milestone(report_kind, unit_num)
    if ms:
        return jsonify(ms)
    return jsonify({'milestone_seq': 0, 'milestone_rev': '', 'changes_log_seq': 0})

@app.post("/api/milestone/<report_kind>/<int:unit_num>")
def api_set_milestone(report_kind, unit_num):
    if report_kind not in ('instrument_list', 'instrument_index', 'io_list'):
        return jsonify({'error': 'Invalid report kind'}), 400
    data = request.get_json(silent=True) or {}
    notes = data.get('notes', '')
    cursor_sql = f"SELECT ISNULL(MAX(SEQ_NUM), 0) FROM <DOMAIN>.CHANGES_LOG"
    cursor = q(cursor_sql)[0][0] if q(cursor_sql) else 0
    rev_sql = f"""SELECT ISNULL(MAX(milestone_seq), 0) + 1 FROM <DOMAIN>.WEBSPI_REPORT_MILESTONE WHERE report_kind = '{report_kind}' AND unit_num = {unit_num}"""
    next_seq = q(rev_sql)[0][0] if q(rev_sql) else 1
    milestone_rev = str(next_seq)
    ins_sql = f"""INSERT INTO <DOMAIN>.WEBSPI_REPORT_MILESTONE (report_kind, unit_num, milestone_seq, milestone_rev, changes_log_seq, issued_at, issued_by, notes)
                  VALUES ('{report_kind}', {unit_num}, {next_seq}, '{milestone_rev}', {cursor}, SYSDATETIME(), '{session.get("username","webspi")}', '{notes.replace("'", "''")}')"""
    q(ins_sql)
    return jsonify({'milestone_seq': next_seq, 'milestone_rev': milestone_rev, 'changes_log_seq': cursor})

def get_unit_loops_html(uid):
    loop_rules = session.get(f"unit_loop_filter_{uid}") or []
    l_where = build_filter_where(loop_rules, COL_MAP_LOOP)
    base_sql = f"SELECT l.LOOP_ID, RTRIM(l.LOOP_NAME) FROM <DOMAIN>.LOOP l WHERE l.UNIT_ID={uid}"
    sql = base_sql + (f" AND {l_where}" if l_where else "") + " ORDER BY LOOP_NAME"
    try:
        loops = q(sql) or []
    except Exception:
        # ponytail: filter prop referencing a join absent from this flat tree query
        # (Service/Type/Function/Criticality) -> fall back to unfiltered tree, no 500.
        loops = q(base_sql + " ORDER BY LOOP_NAME") or []
    if not loops:
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No loops found)</li>'
    out = []
    for r in loops:
        if not r or len(r) < 2:
            continue
        lid, lname = r[0], r[1]
        is_pre_exp = ("071-H-2100B" in lname and str(uid) == "288996")
        tg_char_l = "&#9662;" if is_pre_exp else "&#9656;"
        tg_cls_l = "toggle open" if is_pre_exp else "toggle"
        disp_l = "block" if is_pre_exp else "none"
        child_html = get_loop_children_html(lid) if is_pre_exp else ""
        data_loaded = ' data-loaded="true"' if is_pre_exp else ''
        es_badge = '<sup style="font-size:9px;color:#004080;font-weight:bold;margin-right:2px;">ES</sup>' if ('2000B' in lname or '2100B' in lname) else ''
        out.append(f'<li><div class="tree-row"><span class="{tg_cls_l}" onclick="event.stopPropagation();toggleSubNode(this, \'loop\', {lid})">{tg_char_l}</span><span class="node" data-kind="loops" data-id="{lid}" data-name="{_da(lname)}" onclick="event.stopPropagation();selectLoopItem(this, {lid}, \'{lname}\')"><span class="ic" style="color:#004080;font-weight:bold;">{ICONS["loop"]}</span>{es_badge}{lname}</span></div>')
        out.append(f'<ul class="sub-tree" id="loop-children-{lid}" style="display:{disp_l};"{data_loaded}>{child_html}</ul></li>')
    return "\n".join(out)

def get_unit_tags_html(uid):
    tag_rules = session.get(f"unit_tag_filter_{uid}") or []
    t_where = build_filter_where(tag_rules, COL_MAP_TAG)
    base_sql = f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.UNIT_ID={uid}"
    sql = base_sql + (f" AND {t_where}" if t_where else "") + " ORDER BY c.CMPNT_NAME"
    try:
        tags = q(sql) or []
    except Exception:
        # ponytail: filter prop referencing a join absent from this flat tree query
        # (Type/Location/Manufacturer/Model/I-O) -> fall back to unfiltered tree, no 500.
        tags = q(base_sql + " ORDER BY c.CMPNT_NAME") or []
    if not tags:
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No instruments found)</li>'
    out = []
    for r in tags:
        if not r or len(r) < 2:
            continue
        cid, cname = r[0], r[1]
        is_pre_exp = any(k in cname for k in ['071-FO   -31133', '071-FO   -31134', '071-HS   -2000B', '071-HS   -2100B']) and str(uid) == "288996"
        tg_char_t = "&#9662;" if is_pre_exp else "&#9656;"
        tg_cls_t = "toggle open" if is_pre_exp else "toggle"
        disp_t = "block" if is_pre_exp else "none"
        child_html_t = get_tag_children_html(cid) if is_pre_exp else ""
        data_loaded_t = ' data-loaded="true"' if is_pre_exp else ''
        out.append(f'<li><div class="tree-row"><span class="{tg_cls_t}" onclick="event.stopPropagation();toggleSubNode(this, \'tag\', {cid})">{tg_char_t}</span><span class="node" data-kind="tags" data-id="{cid}" data-name="{_da(cname)}" onclick="event.stopPropagation();selectTagItem(this, {cid}, \'{cname}\')"><span class="ic" style="color:#cc0000;">{ICONS["tag"]}</span>{cname}</span></div>')
        out.append(f'<ul class="sub-tree" id="tag-children-{cid}" style="display:{disp_t};"{data_loaded_t}>{child_html_t}</ul></li>')
    return "\n".join(out)

def get_unit_folders_html(uid, is_pre_expanded=False):
    out = []
    # --- SPI unit folders: 9 folder instrumentasi; klik = subtree di tree ---
    # ponytail: tanpa angka count (parity SPI UI); count query dihapus, add when perlu badge
    spi_instr = [
        ("Functional Requirement", "functional_req", ICONS['tfolder']),
        ("Loops", "loops", ICONS['tfolder']),
        ("Loop Layouts", "loop_layout", ICONS['tfolder']),
        ("Instruments", "tags", ICONS['tfolder']),
        ("Specification Forms", "spec_forms", ICONS['spec_root']),
        ("Electrical Tags", "electrical_tags", ICONS['tfolder']),
        ("Uncoupled CS Tags", "uncoupled_cs_tags", ICONS['tfolder']),
        ("Panels by Category", "panels_cat", ICONS['tfolder']),
        ("Cables", "cables_unit", ICONS['tfolder']),
    ]
    for label, kind, icon in spi_instr:
        has_filt = _has_filter(kind, uid)
        filt_btn = f'<button class="tree-filter-btn{" active-filter" if has_filt else ""}" title="Filter {label}" onclick="event.stopPropagation();openFilterModal(\'{kind}\', \'{label}\', {uid})">&#9661;</button>'
        out.append(f'<li><div class="tree-row"><span class="toggle" onclick="toggleFolderNode(this, \'{kind}\', \'unit:{uid}\')">&#9656;</span>'
                   f'<span class="node" data-kind="folder_{kind}" data-name="{label}" data-id="{uid}" onclick="toggleFolderNode(this, \'{kind}\', \'unit:{uid}\')"><span class="ic">{icon}</span>{label}</span>{filt_btn}</div>'
                   f'<ul class="sub-tree" id="folder-children-{kind}-{uid}" style="display:none"></ul></li>')

    return "\n".join(out)

def render_unit_node_html(uid_item, uname_item, aid_item, aname_item="", is_active=False):
    cur_cls = " active-unit" if is_active else ""
    tg_cls = "toggle open" if is_active else "toggle"
    tg_char = "&#9662;" if is_active else "&#9656;"
    disp = "block" if is_active else "none"
    data_loaded = ' data-loaded="true"' if is_active else ''
    child_html = get_unit_folders_html(uid_item, is_pre_expanded=is_active) if is_active else ""

    out = []
    out.append(f'<li><div class="tree-row"><span class="{tg_cls}" onclick="event.stopPropagation();toggleSubNode(this, \'unit\', {uid_item})">{tg_char}</span>'
               f'<span class="node{cur_cls}" data-kind="unit" data-id="{uid_item}" data-name="{_da(uname_item)}" onclick="event.stopPropagation();selectUnitNode(this, {uid_item}, \'{uname_item}\', \'{aname_item}\')">'
               f'<span class="ic">{ICONS['unit']}</span>{uname_item}</span></div>')
    out.append(f'<ul class="sub-tree" id="unit-children-{uid_item}" style="display:{disp};"{data_loaded}>{child_html}</ul></li>')
    return "\n".join(out)

@app.get("/api/tree/unit/<int:uid>")
def api_tree_unit(uid):
    return get_unit_folders_html(uid, is_pre_expanded=False)

@app.get("/api/tree/unit_loops/<int:uid>")
def api_tree_unit_loops(uid):
    return get_unit_loops_html(uid)

@app.get("/api/tree/unit_tags/<int:uid>")
def api_tree_unit_tags(uid):
    return get_unit_tags_html(uid)

@app.get("/api/tree/area/<int:aid>")
def api_tree_area(aid):
    rules = session.get(f"area_unit_filter_{aid}") or []
    show_units = bool(rules) or bool(session.get(f"area_filter_cleared_{aid}")) or bool(session.get("plant_filter_cleared"))
    unit_where = build_filter_where(rules, COL_MAP_UNIT)
    sql = f"SELECT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.PLANT_AREA_UNIT u WHERE u.AREA_ID={aid}"
    if unit_where:
        sql += f" AND {unit_where}"
    sql += " ORDER BY u.UNIT_NAME"
    units = q(sql) or []
    if not show_units:
        cur = str(current_unit())
        units = [u for u in units if str(u[0]) == cur]
    if not units:
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No units found)</li>'
    cur_uid = str(current_unit())
    aname_rows = q(f"SELECT RTRIM(AREA_NAME) FROM <DOMAIN>.PLANT_AREA WHERE AREA_ID={aid}")
    aname = aname_rows[0][0] if aname_rows else ""
    out = []
    for uid_item, uname_item in units:
        is_cur = (str(uid_item) == cur_uid)
        out.append(render_unit_node_html(uid_item, uname_item, aid, aname, is_active=is_cur))
    return "\n".join(out)

@app.get("/api/tree/loop/<int:lid>")
def api_tree_loop(lid):
    return get_loop_children_html(lid)

@app.get("/api/tree/tag/<int:cid>")
def api_tree_tag(cid):
    return get_tag_children_html(cid)

@app.get("/api/tree")
def api_tree():
    uid = current_unit()
    info = unit_info(uid)
    if not info:
        info = {
            "unit_id": "288996", "unit": "071 - LNG Storage & Loading",
            "area_id": "163546", "area": "T-LNG TRAIN",
            "plant_id": "6001", "plant": "LNG",
            "path": "LNG \\ T-LNG TRAIN \\ 071 - LNG Storage & Loading"
        }
        uid = info["unit_id"]

    pid = info.get("plant_id", "6001")
    aid = info.get("area_id", "163546")
    pname = info["plant"]

    # Plant filter check
    plant_rules = session.get("plant_area_filter") or []
    has_plant_filter = bool(plant_rules)
    plant_filter_sql = build_filter_where(plant_rules, COL_MAP_AREA)

    show_areas = bool(plant_rules) or bool(session.get("plant_filter_cleared"))
    area_sql = f"SELECT a.AREA_ID, RTRIM(a.AREA_NAME) FROM <DOMAIN>.PLANT_AREA a WHERE a.PLANT_ID={pid}"
    if plant_filter_sql:
        area_sql += f" AND {plant_filter_sql}"
    area_sql += " ORDER BY a.AREA_NAME"
    areas = (q(area_sql) or []) if show_areas else []
    if not areas and aid:
        # SPI: saat login tree terbuka sampai unit terpilih — area pembawa unit selalu tampil
        areas = q(f"SELECT a.AREA_ID, RTRIM(a.AREA_NAME) FROM <DOMAIN>.PLANT_AREA a WHERE a.AREA_ID={aid}") or []
    area_cnt = len(areas)

    out = ['<ul class="tree">']
    # Root: Domain Explorer
    out.append('<li><div class="tree-row"><span class="toggle open" onclick="tgRow(this)">&#9662;</span><span class="node open" onclick="tgRow(this)"><span class="ic">' + ICONS['domroot'] + '</span>Domain Explorer</span></div><ul>')

    # Plant / Domain: LNG
    plant_funnel = '<span class="ic-filter-active" title="Filter applied on Plant">&#128065;</span>' if has_plant_filter else ''
    plant_filter_cls = " active-filter" if has_plant_filter else ""
    out.append(f'<li><div class="tree-row"><span class="toggle open" onclick="tgRow(this)">&#9662;</span><span class="node open" data-kind="plant" data-id="{pid}" data-name="{pname}" onclick="selectNode(this, \'areas_plant\', \'plant={pid}\', {area_cnt})"><span class="ic">{ICONS['plant']}</span>{plant_funnel}{pname}</span><button class="tree-filter-btn{plant_filter_cls}" title="Filter Areas" onclick="event.stopPropagation();openFilterModal(\'plant\', \'Plant\', {pid})">&#9661;</button></div><ul>')

    # Iterate over Areas under LNG
    for aid_item, aname_item in areas:
        is_area_open = (str(aid_item) == str(aid))
        area_rules = session.get(f"area_unit_filter_{aid_item}") or []
        has_area_filter = bool(area_rules)
        unit_filter_sql = build_filter_where(area_rules, COL_MAP_UNIT)

        area_funnel = '<span class="ic-filter-active" title="Filter applied on Area">&#128065;</span>' if has_area_filter else ''
        area_filter_cls = " active-filter" if has_area_filter else ""
        tg_cls = "toggle open" if is_area_open else "toggle"
        tg_char = "&#9662;" if is_area_open else "&#9656;"
        disp = "block" if is_area_open else "none"

        out.append(f'<li><div class="tree-row"><span class="{tg_cls}" onclick="event.stopPropagation();toggleSubNode(this, \'area\', {aid_item})">{tg_char}</span><span class="node open" data-kind="area" data-id="{aid_item}" data-name="{aname_item}" onclick="selectNode(this, \'units_area\', \'area={aid_item}\')"><span class="ic">{ICONS['area']}</span>{area_funnel}{aname_item}</span><button class="tree-filter-btn{area_filter_cls}" title="Filter Units" onclick="event.stopPropagation();openFilterModal(\'area\', \'Area\', {aid_item})">&#9661;</button></div>')
        out.append(f'<ul class="sub-tree" id="area-children-{aid_item}" style="display:{disp};">')

        if is_area_open:
            show_units = bool(area_rules) or bool(session.get(f"area_filter_cleared_{aid_item}")) or bool(session.get("plant_filter_cleared"))
            u_sql = f"SELECT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.PLANT_AREA_UNIT u WHERE u.AREA_ID={aid_item}"
            if unit_filter_sql:
                u_sql += f" AND {unit_filter_sql}"
            u_sql += " ORDER BY u.UNIT_NAME"
            units = q(u_sql) or []
            for uid_item, uname_item in units:
                if str(uid_item) != str(uid) and not show_units:
                    continue  # SPI: semua unit hanya muncul saat filter aktif/clear
                is_cur = (str(uid_item) == str(uid))
                out.append(render_unit_node_html(uid_item, uname_item, aid_item, aname_item, is_active=is_cur))

        out.append('</ul></li>')  # close Area

    # Plant-level data folders (15), parallel to Area: isinya semua unit
    # Folder utama plant: SELALU tampil, refer SPI UI (aturan user: jangan
    # sembunyikan folder utama atas keputusan sendiri). Hanya subtree modifikasi
    # yang boleh kosong bila tak ada data.
    plant_folders = [
        ("Panels by Location", "panels_plant_loc", False),
        ("Panels by Category", "panels_plant_cat", False),
        ("Cables", "cables_plant", True),
        ("Cross Cables", "cross_cables_plant", False),
        ("Drawings", "drawings_plant", False),
        ("Datasheets", "datasheets_plant", True),
        ("Telecom Equipment", "telecom_plant", False),
        ("Process Equipment", "proc_equip_plant", True),
        ("Lines", "lines_plant", True),
        ("Fieldbus Segments", "fieldbus_plant", False),
        ("Hook-Ups", "hookups_plant", True),
        ("Reference Doc", "reference_docs_plant", False),
        ("Controllers", "controllers_plant", False),
        ("Drawing Block Types", "dwg_blocks_plant", False),
        ("Electrical Equipment", "elec_equip_plant", False),
        ("Test Equipment", "test_equip_plant", False),
    ]
    for dlabel, dkind, filt in plant_folders:
        has_filt = _has_filter(dkind, 0)
        fbtn = f'<button class="tree-filter-btn{" active-filter" if has_filt else ""}" title="Filter {dlabel}" onclick="event.stopPropagation();openFilterModal(\'{dkind}\', \'{dlabel}\', 0)">&#9661;</button>' if filt else ''
        out.append(f'<li><div class="tree-row"><span class="toggle" onclick="toggleFolderNode(this, \'{dkind}\', \'plant:{pid}\')">&#9656;</span><span class="node" data-kind="folder_{dkind}" data-name="{dlabel}" data-id="{pid}" onclick="toggleFolderNode(this, \'{dkind}\', \'plant:{pid}\')"><span class="ic">{ICONS["tfolder"]}</span>{dlabel}</span>{fbtn}</div><ul class="sub-tree" id="folder-children-{dkind}-{pid}" style="display:none"></ul></li>')

    # Close Plant and Domain Explorer
    out.append('</ul></li></ul></li></ul>')
    return "\n".join(out)



REF_FOLDERS = [
    ("panels", "Panels"),
    ("cables", "Cables"),
    ("wiring", "Wiring Equipment"),
    ("hookup_libs", "Hook-Up Item Libraries"),
    ("macros", "Macros"),
    ("typical_loops", "Typical Loops"),
    ("typical_instruments", "Typical Instruments"),
    ("queries", "Queries"),
]
# Standard SPI wiring-equipment categories (folder tetap, tidak boleh diubah).
REF_WIRING_CATS = ["Miscellaneous wiring equipment", "I/O Card", "I/O Termination", "Amplifier", "Hub",
                   "Intercom", "Switch", "Miscellaneous telecom equipment", "Fieldbus brick", "Isolator",
                   "Safety barrier", "Relay", "Trip amplifier", "Amplifier channel"]
# TODO: nama tabel/kolom untuk panels/cables/wiring/macros/typical_* belum diverifikasi (DB Oracle
# tidak terjangkau saat patch ini ditulis). Query di bawah sengaja dibungkus try/except -> folder
# tetap tampil, isi "(data tak tersedia)" sampai tabel asli dipetakan via ALL_TAB_COLUMNS.
# Terverifikasi ke DB LNG 2026-11-22:
#   PANEL.DEF_FLG='Y'      -> reference panels (293)
#   CABLE.DEF_FLG='Y'      -> reference cables (379)
#   APPARATUS.APPAR_CAT_ID -> APPARATUS_CATEGORY (14 kategori wiring equipment, sama dgn SPI UI)
#   HOOK_UP_ITEM_LIBRARY(HU_ITEM_LIB_ID, HU_ITEM_LIB_NAME)
#   INTOOLLS_MACRO(INTOOLS_MACRO_ID, INToolS_MACRO_NAME)
#   VIEW_QUERY_DEFINITION(VIEW_QUERY_DEFINITION_ID, VIEW_QUERY_NAME)
# BELUM dipetakan: Typical Loops / Typical Instruments (tidak ada tabel TYPICAL_* di LNG;
# LOOP.TYPE_GEN / LOOP_TYPE 'TLOOP' ternyata bukan penanda typical) -> TODO cek UI SPI.
REF_CHILD_SQL = {
    "panels": "SELECT PANEL_ID, RTRIM(PANEL_NAME) FROM <DOMAIN>.PANEL WHERE DEF_FLG='Y' AND RTRIM(NVL(PANEL_NAME,' '))<>' ' ORDER BY 2",
    "cables": "SELECT CABLE_ID, RTRIM(CABLE_NUM) FROM <DOMAIN>.CABLE WHERE DEF_FLG='Y' AND RTRIM(NVL(CABLE_NUM,' '))<>' ' ORDER BY 2",
    "hookup_libs": "SELECT HU_ITEM_LIB_ID, RTRIM(HU_ITEM_LIB_NAME) FROM <DOMAIN>.HOOK_UP_ITEM_LIBRARY WHERE RTRIM(NVL(HU_ITEM_LIB_NAME,' '))<>' ' ORDER BY 2",
    "macros": "SELECT INTOOLS_MACRO_ID, RTRIM(INTOOLS_MACRO_NAME) FROM <DOMAIN>.INTOOLS_MACRO WHERE RTRIM(NVL(INTOOLS_MACRO_NAME,' '))<>' ' ORDER BY 2",
    "query_builder": "SELECT VIEW_QUERY_DEFINITION_ID, RTRIM(NVL(VIEW_QUERY_NAME,'')) FROM <DOMAIN>.VIEW_QUERY_DEFINITION WHERE VIEW_QUERY_DEFINITION_ID>0 AND RTRIM(NVL(VIEW_QUERY_NAME,''))<>'' ORDER BY 2",
}
REF_WIRING_SQL = "SELECT APPAR_ID, RTRIM(APPAR_NAME) FROM <DOMAIN>.APPARATUS WHERE APPAR_CAT_ID=(SELECT APPAR_CAT_ID FROM <DOMAIN>.APPARATUS_CATEGORY WHERE RTRIM(NVL(CATEGORY_NAME,' '))='%s') AND RTRIM(NVL(APPAR_NAME,' '))<>' ' ORDER BY 2"


def _ref_row(iid, name, icon):
    return f'<li><div class="tree-row"><span class="node leaf"><span class="ic">{icon}</span>{name}</span></div></li>'


Q = chr(39)


def _ref_folder(key, label, ic=None):
    ic = ic or ICONS['tfolder']
    return ('<li><div class="tree-row">'
            '<span class="toggle" onclick="toggleRefFolder(this, ' + Q + key + Q + ')">&#9656;</span>'
            '<span class="node" onclick="toggleRefFolder(this, ' + Q + key + Q + ')"><span class="ic">' + ic + '</span>' + label + '</span></div>'
            '<ul class="sub-tree" id="ref-children-' + key + '" style="display:none"></ul></li>')


def _ref_folder_open(key, label, inner):
    return ('<li><div class="tree-row">'
            '<span class="toggle" onclick="toggleRefFolder(this, ' + Q + key + Q + ')">&#9656;</span>'
            '<span class="node" onclick="toggleRefFolder(this, ' + Q + key + Q + ')"><span class="ic">' + ICONS['tfolder'] + '</span>' + label + '</span></div>'
            '<ul class="sub-tree" id="ref-children-' + key + '" style="display:none">' + inner + '</ul></li>')


@app.get("/api/reference")
def api_reference():
    out = ['<ul class="tree">']
    out.append('<li><div class="tree-row"><span class="node open" onclick="tgRow(this)"><span class="ic">' + ICONS['refroot'] + '</span>Reference Explorer</span></div><ul>')
    for key, label in REF_FOLDERS:
        if key == 'wiring':
            cats = ''.join(_ref_folder('wiring_%d' % i, cat) for i, cat in enumerate(REF_WIRING_CATS))
            out.append(_ref_folder_open('wiring', 'Wiring Equipment', cats))
        elif key == 'queries':
            out.append(_ref_folder_open('queries', 'Queries', _ref_folder('query_builder', 'Query Builder')))
        else:
            out.append(_ref_folder(key, label))
    out.append('</ul></li></ul>')
    return "\n".join(out)


@app.get("/api/reference/children")
def api_reference_children():
    folder = (request.args.get("folder") or "").strip()
    icon = ICONS['doc']
    if folder.startswith("wiring_"):
        try:
            idx = int(folder.split("_", 1)[1])
            cat = REF_WIRING_CATS[idx]
        except Exception:
            return '<li style="padding:1px 18px;color:#c00">Kategori tidak dikenal</li>'
        sql = REF_WIRING_SQL % cs(cat)
        icon = ICONS['wiring_equip']
    elif folder == "hookup_libs":
        icon = ICONS['hooklib']
        sql = REF_CHILD_SQL.get(folder)
    else:
        sql = REF_CHILD_SQL.get(folder)
    if not sql:
        return '<li style="padding:1px 18px;color:#888;font-style:italic;">(belum dipetakan: Typical Loops/Typical Instruments)</li>'
    try:
        rows = q(sql)
    except Exception as e:
        app.logger.warning("reference children %s: %s", folder, e)
        return '<li style="padding:1px 18px;color:#888;font-style:italic">(data tak tersedia)</li>'
    if not rows:
        return '<li style="padding:1px 18px;color:#888;font-style:italic">(kosong)</li>'
    return "\n".join(_ref_row(r[0], (r[1] or "").strip() or "(tanpa nama)", icon) for r in rows)


# ------------------------------------------------------------ grid defs
GRID_DEFS = {
    "tags": {
        "title": "Instruments (Tags)",
        "sql": """SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number],
                         RTRIM(c.CMPNT_SERV) AS [Service],
                         RTRIM(l.LOOP_NAME) AS [Loop],
                         RTRIM(it.FUNC_TYPE_NAME) AS [Type],
                         RTRIM(loc.CMPNT_LOC_NAME) AS [Location],
                         RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS [I/O Type],
                         RTRIM(mfr.CMPNT_MFR_NAME) AS [Manufacturer],
                         RTRIM(md.CMPNT_MOD_NAME) AS [Model],
                         RTRIM(line.LINE_NUM) AS [Line],
                         RTRIM(d.DWG_NAME) AS [P&ID]
                  FROM <DOMAIN>.COMPONENT c
                  LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID
                  LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON c.CMPNT_TYPE_ID=it.CMPNT_FUNC_TYPE_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_MFR mfr ON c.CMPNT_MFR_ID=mfr.CMPNT_MFR_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_MOD md ON c.CMPNT_MOD_ID=md.CMPNT_MOD_ID
                  LEFT JOIN <DOMAIN>.LINE line ON c.LINE_ID=line.LINE_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
                  WHERE 1=1""",
        "cols": ["CMPNT_ID", "Tag Number", "Service", "Loop", "Type", "Location", "I/O Type", "Manufacturer", "Model", "Line", "P&ID"],
        "unit_col": "c.UNIT_ID",
        "order": "c.CMPNT_NAME",
        "props": "tag"
    },
    "loop_instruments": {
        "title": "Loop Instruments",
        "sql": """SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number],
                         RTRIM(c.CMPNT_SERV) AS [Service],
                         RTRIM(it.FUNC_TYPE_NAME) AS [Type],
                         RTRIM(loc.CMPNT_LOC_NAME) AS [Location],
                         RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS [I/O Type],
                         RTRIM(mfr.CMPNT_MFR_NAME) AS [Manufacturer],
                         RTRIM(md.CMPNT_MOD_NAME) AS [Model],
                         RTRIM(l.LOOP_NAME) AS [Loop]
                  FROM <DOMAIN>.COMPONENT c
                  LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID
                  LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON c.CMPNT_TYPE_ID=it.CMPNT_FUNC_TYPE_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_MFR mfr ON c.CMPNT_MFR_ID=mfr.CMPNT_MFR_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_MOD md ON c.CMPNT_MOD_ID=md.CMPNT_MOD_ID
                  WHERE 1=1""",
        "cols": ["CMPNT_ID", "Tag Number", "Service", "Type", "Location", "I/O Type", "Manufacturer", "Model", "Loop"],
        "unit_col": "c.UNIT_ID",
        "order": "c.CMPNT_NAME",
        "props": "tag"
    },
    "tag_documents": {
        "title": "Tag Documents & Drawings",
        "sql": """SELECT d.DWG_ID AS [DOC_ID],
                         RTRIM(d.DWG_NAME) AS [Document Name],
                         RTRIM(NVL(d.DWG_NUM, '')) AS [Document No],
                         NVL(RTRIM(d.DWG_DESC), '') AS [Description],
                         NVL(RTRIM(dt.DWG_TYPE_NAME), 'P&ID / Drawing') AS [Type],
                         RTRIM(c.CMPNT_NAME) AS [Tag Number]
                  FROM <DOMAIN>.COMPONENT c
                  JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
                  LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
                  WHERE 1=1 AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != ''
                  UNION
                  SELECT d.DWG_ID AS [DOC_ID],
                         RTRIM(d.DWG_NAME) AS [Document Name],
                         RTRIM(NVL(d.DWG_NUM, '')) AS [Document No],
                         NVL(RTRIM(d.DWG_DESC), '') AS [Description],
                         'Process Data' AS [Type],
                         RTRIM(c.CMPNT_NAME) AS [Tag Number]
                  FROM <DOMAIN>.COMPONENT c
                  JOIN <DOMAIN>.DRAWING d ON d.DWG_NAME LIKE RTRIM(c.CMPNT_NAME) + '%'
                  WHERE 1=1 AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != ''
                  UNION
                  SELECT d.DWG_ID AS [DOC_ID],
                         RTRIM(d.DWG_NAME) AS [Document Name],
                         RTRIM(NVL(d.DWG_NUM, '')) AS [Document No],
                         NVL(RTRIM(d.DWG_DESC), '') AS [Description],
                         'Specification Sheet' AS [Type],
                         RTRIM(c.CMPNT_NAME) AS [Tag Number]
                  FROM <DOMAIN>.COMPONENT c
                  JOIN <DOMAIN>.SPEC_SHEET_DATA s ON c.CMPNT_ID=s.CMPNT_ID
                  JOIN <DOMAIN>.DRAWING d ON s.DWG_ID=d.DWG_ID
                  WHERE 1=1 AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != ''""",
        "cols": ["DOC_ID", "Document Name", "Document No", "Description", "Type", "Tag Number"],
        "unit_col": "c.UNIT_ID",
        "order": "1",
        "props": None
    },
    "drawing_view": {
        "title": "Drawing Details",
        "sql": """SELECT d.DWG_ID, RTRIM(d.DWG_NAME) AS [Drawing Name],
                         RTRIM(NVL(d.DWG_NUM, '')) AS [Drawing Number],
                         NVL(RTRIM(d.DWG_DESC), '') AS [Description],
                         NVL(RTRIM(dt.DWG_TYPE_NAME), 'Drawing') AS [Type],
                         RTRIM(NVL(u.UNIT_NAME, '')) AS [Unit]
                  FROM <DOMAIN>.DRAWING d
                  LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
                  LEFT JOIN <DOMAIN>.PLANT_AREA_UNIT u ON d.UNIT_ID=u.UNIT_ID
                  WHERE 1=1 AND d.DWG_ID > 0""",
        "cols": ["DWG_ID", "Drawing Name", "Drawing Number", "Description", "Type", "Unit"],
        "unit_col": "d.UNIT_ID",
        "order": "d.DWG_NAME",
        "props": None
    },
    "loops": {
        "title": "Loops",
        "sql": """SELECT l.LOOP_ID, RTRIM(l.LOOP_NAME) AS [Loop Number],
                         RTRIM(l.LOOP_SERV) AS [Service],
                         RTRIM(lp.LOOP_PROC_NAME) AS [Meas Var],
                         RTRIM(lt.LOOP_TYPE_NAME) AS [Type],
                         RTRIM(lf.LOOP_FUNC_NAME) AS [Function],
                         RTRIM(lc.CRITICALITY_NAME) AS [Criticality],
                         RTRIM(d.DWG_NAME) AS [P&ID]
                  FROM <DOMAIN>.LOOP l
                  LEFT JOIN <DOMAIN>.LOOP_PROC lp ON l.LOOP_PROC_ID=lp.LOOP_PROC_ID
                  LEFT JOIN <DOMAIN>.LOOP_TYPE lt ON l.LOOP_TYPE_ID=lt.LOOP_TYPE_ID
                  LEFT JOIN <DOMAIN>.LOOP_FUNCTION lf ON l.LOOP_FUNC_ID=lf.LOOP_FUNC_ID
                  LEFT JOIN <DOMAIN>.CMPNT_CRITICALITY lc ON l.LOOP_CRITICALITY_ID=lc.CMPNT_CRITICAL_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON l.DWG_ID=d.DWG_ID
                  WHERE 1=1""",
        "cols": ["LOOP_ID", "Loop Number", "Service", "Meas Var", "Type", "Function", "Criticality", "P&ID"],
        "unit_col": "l.UNIT_ID",
        "order": "l.LOOP_NAME",
        "props": "loop"
    },
    "elec_tags": {
        "title": "Control System Tags",
        "sql": """SELECT cs.CS_TAG_ID, RTRIM(cs.CS_TAG_NAME) AS [CS Tag Name],
                         RTRIM(c.CMPNT_NAME) AS [Instrument],
                         RTRIM(cs.CS_TAG_DESCRIPTION) AS [Description],
                         RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS [Card I/O Type],
                         cs.CHANNEL_ID AS [Channel]
                  FROM <DOMAIN>.CONTROL_SYSTEM_TAG cs
                  LEFT JOIN <DOMAIN>.COMPONENT c ON cs.CMPNT_ID=c.CMPNT_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID
                  WHERE 1=1""",
        "cols": ["CS_TAG_ID", "CS Tag Name", "Instrument", "Description", "Card I/O Type", "Channel"],
        "unit_col": "cs.UNIT_ID",
        "order": "cs.CS_TAG_NAME",
        "props": "cstag"
    },
    "cables_unit": {
        "title": "Cables (Unit)",
        "sql": """SELECT cb.CABLE_ID, RTRIM(cb.CABLE_NUM) AS [Cable No],
                         RTRIM(cb.CABLE_DESC) AS [Description],
                         cb.CABLE_LENGTH AS [Length],
                         RTRIM(cb.CHG_STATUS) AS [Status]
                  FROM <DOMAIN>.CABLE cb
                  WHERE 1=1""",
        "cols": ["CABLE_ID", "Cable No", "Description", "Length", "Status"],
        "unit_col": "cb.UNIT_ID",
        "order": "cb.CABLE_NUM",
        "props": None
    },
    "cables_plant": {
        "title": "Cables (Plant)",
        "sql": """SELECT cb.CABLE_ID, RTRIM(cb.CABLE_NUM) AS [Cable No],
                         RTRIM(cb.CABLE_DESC) AS [Description],
                         cb.CABLE_LENGTH AS [Length],
                         RTRIM(cb.CHG_STATUS) AS [Status]
                  FROM <DOMAIN>.CABLE cb
                  WHERE 1=1""",
        "cols": ["CABLE_ID", "Cable No", "Description", "Length", "Status"],
        "unit_col": None,
        "order": "cb.CABLE_NUM",
        "props": None
    },
    "areas_plant": {
        "title": "Areas",
        "sql": """SELECT a.AREA_ID, RTRIM(a.AREA_NAME) AS [Area Name],
                         RTRIM(NVL(a.AREA_NOTE, '')) AS [Description],
                         (SELECT COUNT(*) FROM <DOMAIN>.PLANT_AREA_UNIT u WHERE u.AREA_ID=a.AREA_ID) AS [Units Count]
                  FROM <DOMAIN>.PLANT_AREA a
                  WHERE a.PLANT_ID=6001""",
        "cols": ["AREA_ID", "Area Name", "Description", "Units Count"],
        "unit_col": None,
        "order": "a.AREA_NAME",
        "props": None
    },
    "units_area": {
        "title": "Units",
        "sql": """SELECT u.UNIT_ID, RTRIM(u.UNIT_NUM) AS [Unit No],
                         RTRIM(u.UNIT_NAME) AS [Unit Name],
                         RTRIM(NVL(u.UNIT_NOTE, '')) AS [Description]
                  FROM <DOMAIN>.PLANT_AREA_UNIT u
                  WHERE 1=1""",
        "cols": ["UNIT_ID", "Unit No", "Unit Name", "Description"],
        "unit_col": None,
        "area_col": "u.AREA_ID",
        "order": "u.UNIT_NAME",
        "props": None
    },
    "uncoupled_cs_tags": {
        "title": "Uncoupled CS Tags",
        "sql": """SELECT cs.CS_TAG_ID, RTRIM(cs.CS_TAG_NAME) AS [CS Tag Name],
                         RTRIM(cs.CS_TAG_DESCRIPTION) AS [Description],
                         RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS [Card I/O Type],
                         cs.CHANNEL_ID AS [Channel]
                  FROM <DOMAIN>.CONTROL_SYSTEM_TAG cs
                  LEFT JOIN <DOMAIN>.COMPONENT c ON cs.CMPNT_ID=c.CMPNT_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID
                  WHERE (cs.CMPNT_ID IS NULL OR cs.CMPNT_ID = 0)""",
        "cols": ["CS_TAG_ID", "CS Tag Name", "Description", "Card I/O Type", "Channel"],
        "unit_col": "cs.UNIT_ID",
        "order": "cs.CS_TAG_NAME",
        "props": "cstag"
    },
    "panels_loc": {
        "title": "Panels by Location",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE 1=1""",
        "cols": ["PANEL_ID", "Panel Name", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "loc.PANEL_LOC_NAME, p.PANEL_NAME",
        "props": None
    },
    "panels_cat": {
        "title": "Panels by Category",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         CASE p.PANEL_CATEGORY_ID
                           WHEN 1 THEN 'Junction Box'
                           WHEN 2 THEN 'Marshalling Rack'
                           WHEN 3 THEN 'Cabinet'
                           WHEN 4 THEN 'Device Panel'
                           WHEN 5 THEN 'DCS'
                           WHEN 6 THEN 'PLC'
                           ELSE 'Other'
                         END AS [Category],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE 1=1""",
        "cols": ["PANEL_ID", "Panel Name", "Category", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_jb": {
        "title": "Panels — Junction Box",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE p.PANEL_CATEGORY_ID = 1""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_mr": {
        "title": "Panels — Marshalling Rack",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE p.PANEL_CATEGORY_ID = 2""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_cab": {
        "title": "Panels — Cabinet",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE p.PANEL_CATEGORY_ID = 3""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_dp": {
        "title": "Panels — Device Panel",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE p.PANEL_CATEGORY_ID = 4""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_dcs": {
        "title": "Panels — DCS",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE p.PANEL_CATEGORY_ID = 5""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_plc": {
        "title": "Panels — PLC",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE p.PANEL_CATEGORY_ID = 6""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_safety": {
        "title": "Panels — Safety System Panel",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, 'Safety System')) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  WHERE (p.PANEL_NAME LIKE '%SIS%' OR p.PANEL_NAME LIKE '%FGS%' OR p.PANEL_NAME LIKE '%ESD%' OR CONVERT(nvarchar(max), p.PANEL_NOTE) LIKE '%SAFETY%')""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "panels_telecom": {
        "title": "Panels — Telecom Panel",
        "sql": """SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS [Panel Name],
                         RTRIM(NVL(psc.PANEL_SUB_CATEGORY_NAME, NVL(pt.PANEL_TYPE_NAME, 'Telecom'))) AS [Sub Category],
                         RTRIM(NVL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         NVL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
                  FROM <DOMAIN>.PANEL p
                  LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY = psc.PANEL_SUB_CATEGORY_ID
                  LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID
                  LEFT JOIN <DOMAIN>.PANEL_TYPE pt ON p.PANEL_TYPE_ID=pt.PANEL_TYPE_ID
                  WHERE (p.PANEL_SUB_CATEGORY IN (130, 140, 150, 220, 320, 330, 340, 350, 360) OR (p.PANEL_TYPE_ID IS NOT NULL AND p.PANEL_TYPE_ID > 0))""",
        "cols": ["PANEL_ID", "Panel Name", "Sub Category", "Location", "Description"],
        "unit_col": "p.UNIT_ID",
        "order": "p.PANEL_NAME",
        "props": None
    },
    "drawings_plant": {
        "title": "Drawings",
        "sql": """SELECT d.DWG_ID, RTRIM(d.DWG_NAME) AS [Drawing No],
                         RTRIM(d.DWG_TITLE1) AS [Title],
                         RTRIM(dt.DWG_TYPE_NAME) AS [Type]
                  FROM <DOMAIN>.DRAWING d
                  LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
                  WHERE 1=1""",
        "cols": ["DWG_ID", "Drawing No", "Title", "Type"],
        "unit_col": None,
        "order": "d.DWG_NAME",
        "props": None
    },
    "lines_plant": {
        "title": "Lines",
        "sql": """SELECT l.LINE_ID, RTRIM(l.LINE_NUM) AS [Line No],
                         RTRIM(l.LINE_SIZE) AS [Size],
                         RTRIM(NVL(l.RTG,'')) AS [Rating]
                  FROM <DOMAIN>.LINE l
                  WHERE 1=1""",
        "cols": ["LINE_ID", "Line No", "Size", "Rating"],
        "unit_col": None,
        "order": "l.LINE_NUM",
        "props": None
    },
    "telecom_plant": {
        "title": "Telecom Equipment",
        "sql": """SELECT t.PANEL_ID, RTRIM(t.PANEL_NAME) AS [Equipment Name],
                         RTRIM(t.PANEL_NOTE) AS [Description]
                  FROM <DOMAIN>.PANEL t
                  WHERE t.PANEL_TYPE_ID=5""",
        "cols": ["PANEL_ID", "Equipment Name", "Description"],
        "unit_col": None,
        "order": "t.PANEL_NAME",
        "props": None
    },
    "process_equip_plant": {
        "title": "Process Equipment",
        "sql": """SELECT e.EQUIP_ID, RTRIM(e.EQUIP_NAME) AS [Equipment Name],
                         RTRIM(e.EQUIP_DESC) AS [Description]
                  FROM <DOMAIN>.EQUIPMENT e
                  WHERE 1=1""",
        "cols": ["EQUIP_ID", "Equipment Name", "Description"],
        "unit_col": None,
        "order": "e.EQUIP_NAME",
        "props": None
    },
    "fieldbus_plant": {
        "title": "Fieldbus Segments",
        "sql": """SELECT s.SEGMENT_ID, RTRIM(s.SEGMENT_NAME) AS [Segment Name],
                         RTRIM(s.SEGMENT_DESC) AS [Description]
                  FROM <DOMAIN>.SEGMENT s
                  WHERE 1=1""",
        "cols": ["SEGMENT_ID", "Segment Name", "Description"],
        "unit_col": None,
        "order": "s.SEGMENT_NAME",
        "props": None
    },
    "hookups_plant": {
        "title": "Hook-Ups",
        "sql": """SELECT h.HU_ID, RTRIM(h.HU_NAME) AS [Hook-Up Name],
                         RTRIM(NVL(h.HU_DESC, '')) AS [Description],
                         RTRIM(NVL(ht.HU_TYPE_NAME, '')) AS [Hook-Up Type]
                  FROM <DOMAIN>.HOOK_UP h
                  LEFT JOIN <DOMAIN>.HOOK_UP_TYPE ht ON h.HU_TYPE_ID=ht.HU_TYPE_ID
                  WHERE h.HU_ID > 0""",
        "cols": ["HU_ID", "Hook-Up Name", "Description", "Hook-Up Type"],
        "unit_col": None,
        "order": "h.HU_NAME",
        "props": None
    },
    "spec_plant": {
        "title": "Specifications",
        "sql": """SELECT sf.SPEC_FORM_ID, RTRIM(sf.SPEC_NAME) AS [Specification Form],
                         RTRIM(NVL(sf.SPEC_DESC, '')) AS [Description],
                         RTRIM(NVL(sf.SPEC_FORM_REF, '')) AS [Reference]
                  FROM <DOMAIN>.SPEC_FORM sf
                  WHERE sf.SPEC_FORM_ID > 0 AND sf.SPEC_NAME IS NOT NULL""",
        "cols": ["SPEC_FORM_ID", "Specification Form", "Description", "Reference"],
        "unit_col": None,
        "order": "sf.SPEC_NAME",
        "props": None
    },
    "process_plant": {
        "title": "Process Data",
        "sql": """SELECT pc.CASE_ID, RTRIM(pc.CASE_NAME) AS [Process Case Name],
                         RTRIM(NVL(pc.CASE_DESC, '')) AS [Description]
                  FROM <DOMAIN>.PROCESS_CONDITION pc
                  WHERE pc.CASE_ID > 0""",
        "cols": ["CASE_ID", "Process Case Name", "Description"],
        "unit_col": None,
        "order": "pc.CASE_NAME",
        "props": None
    },
    "ede": {
        "title": "Engineering Data Editor (EDE Views)",
        "sql": """SELECT vqd.VIEW_QUERY_DEFINITION_ID, RTRIM(vqd.VIEW_QUERY_NAME) AS [View Query Name],
                         RTRIM(NVL(vqd.VIEW_QUERY_DESCRIPTION, '')) AS [Description]
                  FROM <DOMAIN>.VIEW_QUERY_DEFINITION vqd
                  WHERE vqd.VIEW_QUERY_DEFINITION_ID > 0""",
        "cols": ["VIEW_QUERY_DEFINITION_ID", "View Query Name", "Description"],
        "unit_col": None,
        "order": "vqd.VIEW_QUERY_NAME",
        "props": None
    },
    "pids_plant": {
        "title": "P&IDs",
        "sql": """SELECT d.DWG_ID, RTRIM(d.DWG_NAME) AS [P&ID Drawing No],
                         RTRIM(d.DWG_TITLE1) AS [Title]
                  FROM <DOMAIN>.DRAWING d
                  WHERE d.DWG_TYPE_ID=1""",
        "cols": ["DWG_ID", "P&ID Drawing No", "Title"],
        "unit_col": None,
        "order": "d.DWG_NAME",
        "props": None
    },
    "controllers_plant": {
        "title": "Controllers",
        "sql": """SELECT c.CONTROLLER_ID, RTRIM(c.CONTROLLER_NAME) AS [Controller Name],
                         RTRIM(c.CONTROLLER_DESC) AS [Description]
                  FROM <DOMAIN>.CONTROLLER c
                  WHERE 1=1""",
        "cols": ["CONTROLLER_ID", "Controller Name", "Description"],
        "unit_col": None,
        "order": "c.CONTROLLER_NAME",
        "props": None
    }
}
GRID_DEFS["spec"] = GRID_DEFS["spec_plant"]
GRID_DEFS["process"] = GRID_DEFS["process_plant"]
GRID_DEFS["hookups"] = GRID_DEFS["hookups_plant"]
GRID_DEFS["panels_unit"] = GRID_DEFS["panels_cat"]
GRID_DEFS["panels_plant_loc"] = GRID_DEFS["panels_loc"]
GRID_DEFS["panels_plant_cat"] = GRID_DEFS["panels_cat"]
# --- Unit-scope varian folder SPI ---
GRID_DEFS["drawings_unit"] = dict(GRID_DEFS["drawings_plant"], title="Drawings (Unit)", unit_col="d.UNIT_ID")
GRID_DEFS["lines_unit"] = dict(GRID_DEFS["lines_plant"], title="Lines (Unit)", unit_col="l.UNIT_ID")
GRID_DEFS["telecom_unit"] = dict(GRID_DEFS["telecom_plant"], title="Telecom Equipment (Unit)", unit_col="t.UNIT_ID")
GRID_DEFS["proc_equip_unit"] = dict(GRID_DEFS["process_equip_plant"], title="Process Equipment (Unit)", unit_col="e.UNIT_ID")
GRID_DEFS["controllers_unit"] = dict(GRID_DEFS["controllers_plant"], title="Controllers (Unit)", unit_col="c.UNIT_ID")
GRID_DEFS["pids_unit"] = dict(GRID_DEFS["pids_plant"], title="P&IDs (Unit)", unit_col="d.UNIT_ID")
GRID_DEFS["hookups_unit"] = dict(GRID_DEFS["hookups_plant"], title="Hook-Ups (Unit)", unit_col=None)
GRID_DEFS["cross_cables_unit"] = {
    "title": "Cross Cables",
    "sql": """SELECT TERM_SEQ AS [Seq], RTRIM(TERM1) AS [Term 1], RTRIM(TERM2) AS [Term 2],
                 RTRIM(TERM3) AS [Term 3], RTRIM(TERM4) AS [Term 4], RTRIM(TERM5) AS [Term 5]
          FROM <DOMAIN>.CROSSTAB WHERE 1=1""",
    "cols": ["Seq", "Term 1", "Term 2", "Term 3", "Term 4", "Term 5"],
    "unit_col": None,
    "order": "TERM_SEQ",
    "props": None
}
GRID_DEFS["fieldbus_unit"] = {
    "title": "Fieldbus Segments (Unit)",
    "sql": """SELECT s.CMPNT_ID, RTRIM(s.GROUP_NAME) AS [Segment Group]
              FROM <DOMAIN>.FF_SEGMENT s WHERE 1=1""",
    "cols": ["CMPNT_ID", "Segment Group"],
    "unit_col": None,
    "order": "s.GROUP_NAME",
    "props": None
}
GRID_DEFS["dwg_blocks_unit"] = {
    "title": "Drawing Block Types",
    "sql": """SELECT RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME) AS [Block Type Name]
              FROM <DOMAIN>.DRAWING_EXTERNAL_BLOCK_TYPE b
              WHERE RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME) != ''""",
    "cols": ["Block Type Name"],
    "unit_col": None,
    "order": "b.DWG_EXTERNAL_BLK_TYPE_NAME",
    "props": None
}
GRID_DEFS["elec_equip_unit"] = {
    "title": "Electrical Equipment (Unit)",
    "sql": """SELECT e.ELECT_EQUIP_ID, RTRIM(e.ELECT_EQUIP_NAME) AS [Equipment Name],
                     RTRIM(NVL(e.ELECT_EQUIP_DESC, '')) AS [Description]
              FROM <DOMAIN>.ELECTRICAL_EQUIPMENT e""",
    "cols": ["ELECT_EQUIP_ID", "Equipment Name", "Description"],
    "unit_col": "e.UNIT_ID",
    "order": "e.ELECT_EQUIP_NAME",
    "props": None
}
GRID_DEFS["test_equip_unit"] = {
    "title": "Test Equipment (Unit)",
    "sql": """SELECT t.CALIB_EQUIP_ID, RTRIM(t.CALIB_EQUIP_NAME) AS [Equipment Name],
                     RTRIM(NVL(t.CALIB_EQUIP_DESC, '')) AS [Description],
                     RTRIM(NVL(t.CALIB_EQUIP_SN, '')) AS [Serial No]
              FROM <DOMAIN>.CALIBRATION_EQUIPMENT t""",
    "cols": ["CALIB_EQUIP_ID", "Equipment Name", "Description", "Serial No"],
    "unit_col": "t.UNIT_ID",
    "order": "t.CALIB_EQUIP_NAME",
    "props": None
}

# --- Instrumentasi tambahan (unit tree, urutan Domain Explorer SPI) ---
GRID_DEFS["functional_req"] = {
    "title": "Functional Requirement",
    "sql": """SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number],
                     RTRIM(c.CMPNT_SERV) AS [Service], c.CMPNT_CAT_ID
              FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_CAT_ID=8""",
    "cols": ["CMPNT_ID", "Tag Number", "Service", "CMPNT_CAT_ID"],
    "unit_col": "c.UNIT_ID",
    "order": "c.CMPNT_NAME",
    "props": "tag"
}
GRID_DEFS["electrical_tags"] = {
    "title": "Electrical Tags",
    "sql": """SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number],
                     RTRIM(c.CMPNT_SERV) AS [Service], c.CMPNT_CAT_ID
              FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_CAT_ID=5""",
    "cols": ["CMPNT_ID", "Tag Number", "Service", "CMPNT_CAT_ID"],
    "unit_col": "c.UNIT_ID",
    "order": "c.CMPNT_NAME",
    "props": "tag"
}
GRID_DEFS["loop_layout"] = {
    "title": "Loop Layouts",
    "sql": """SELECT s.LOOP_SET_ID, RTRIM(s.LOOP_SET_NAME) AS [Loop Set],
                     RTRIM(s.LOOP_SET_DESC) AS [Description], s.REPORTTYPE
              FROM <DOMAIN>.ESL_SETTING s WHERE 1=1""",
    "cols": ["LOOP_SET_ID", "Loop Set", "Description", "REPORTTYPE"],
    "unit_col": "s.UNIT_ID",
    "order": "s.LOOP_SET_NAME",
    "props": None
}
GRID_DEFS["spec_forms"] = {
    "title": "Specification Forms",
    "sql": """SELECT s.CMPNT_ID, RTRIM(f.SPEC_NAME) AS [Spec Form],
                     RTRIM(s.SPEC_NOTE) AS [Note], s.UNIT_ID
              FROM <DOMAIN>.SPEC_SHEET_DATA s
              LEFT JOIN <DOMAIN>.SPEC_FORM f ON s.SPEC_FORM_ID=f.SPEC_FORM_ID
              WHERE 1=1""",
    "cols": ["CMPNT_ID", "Spec Form", "Note", "UNIT_ID"],
    "unit_col": "s.UNIT_ID",
    "order": "f.SPEC_NAME",
    "props": None
}
GRID_DEFS["cross_cables_plant"] = dict(GRID_DEFS["cross_cables_unit"], title="Cross Cables")
GRID_DEFS["dwg_blocks_plant"] = dict(GRID_DEFS["dwg_blocks_unit"], title="Drawing Block Types")
GRID_DEFS["elec_equip_plant"] = dict(GRID_DEFS["elec_equip_unit"], title="Electrical Equipment")
GRID_DEFS["test_equip_plant"] = dict(GRID_DEFS["test_equip_unit"], title="Test Equipment")

# --- Phase 2: Additional SPI Modules (Calculation, Document Binder, Calibration, Maintenance, DDP) ---
GRID_DEFS["calc_plant"] = {
    "title": "Calculation",
    "sql": """SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number],
                     RTRIM(NVL(c.CMPNT_SERV, '')) AS [Service],
                     RTRIM(NVL(it.FUNC_TYPE_NAME, '')) AS [Instrument Type],
                     RTRIM(NVL(l.LOOP_NAME, '')) AS [Loop],
                     RTRIM(NVL(mfr.CMPNT_MFR_NAME, '')) AS [Manufacturer],
                     RTRIM(NVL(md.CMPNT_MOD_NAME, '')) AS [Model]
              FROM <DOMAIN>.COMPONENT c
              LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON c.CMPNT_TYPE_ID=it.CMPNT_FUNC_TYPE_ID
              LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID
              LEFT JOIN <DOMAIN>.COMPONENT_MFR mfr ON c.CMPNT_MFR_ID=mfr.CMPNT_MFR_ID
              LEFT JOIN <DOMAIN>.COMPONENT_MOD md ON c.CMPNT_MOD_ID=md.CMPNT_MOD_ID
              WHERE c.CMPNT_ID > 0""",
    "cols": ["CMPNT_ID", "Tag Number", "Service", "Instrument Type", "Loop", "Manufacturer", "Model"],
    "unit_col": "c.UNIT_ID",
    "order": "c.CMPNT_NAME",
    "props": "tag"
}
GRID_DEFS["binder_plant"] = {
    "title": "Document Binder",
    "sql": """SELECT pd.PKG_DOC_ID, RTRIM(NVL(pd.DOCUMENT_NAME, '')) AS [Document Name],
                     RTRIM(NVL(pd.DOCUMENT_DESCRIPTION, '')) AS [Description],
                     RTRIM(NVL(pd.DOCUMENT_PATH, '')) AS [Path],
                     RTRIM(NVL(pd.USER_NAME, '')) AS [User]
              FROM <DOMAIN>.PACKAGE_DOCUMENTS pd
              WHERE pd.PKG_DOC_ID > 0""",
    "cols": ["PKG_DOC_ID", "Document Name", "Description", "Path", "User"],
    "unit_col": "pd.UNIT_ID",
    "order": "pd.DOCUMENT_NAME",
    "props": None
}
GRID_DEFS["calib_plant"] = {
    "title": "Calibration",
    "sql": """SELECT t.CALIB_EQUIP_ID, RTRIM(t.CALIB_EQUIP_NAME) AS [Calibration Equipment],
                     RTRIM(NVL(t.CALIB_EQUIP_DESC, '')) AS [Description],
                     RTRIM(NVL(t.CALIB_EQUIP_SN, '')) AS [Serial No]
              FROM <DOMAIN>.CALIBRATION_EQUIPMENT t
              WHERE t.CALIB_EQUIP_ID > 0""",
    "cols": ["CALIB_EQUIP_ID", "Calibration Equipment", "Description", "Serial No"],
    "unit_col": "t.UNIT_ID",
    "order": "t.CALIB_EQUIP_NAME",
    "props": None
}
GRID_DEFS["maint_plant"] = {
    "title": "Maintenance",
    "sql": """SELECT pm.PM_ID, RTRIM(NVL(pm.WA_NO, '')) AS [Work Activity No],
                     RTRIM(NVL(pm.WA_TITLE, '')) AS [Title],
                     RTRIM(NVL(pm.WA_INTERVAL, '')) AS [Interval],
                     RTRIM(NVL(pm.WA_FREQUENCY, '')) AS [Frequency],
                     RTRIM(NVL(pm.WA_CALIB_REQUIRED_FLG, '')) AS [Calib Required],
                     RTRIM(NVL(pm.USER_NAME, '')) AS [User]
              FROM <DOMAIN>.PREVENTIVE_MAINTENANCE pm
              WHERE pm.PM_ID > 0""",
    "cols": ["PM_ID", "Work Activity No", "Title", "Interval", "Frequency", "Calib Required", "User"],
    "unit_col": "pm.UNIT_ID",
    "order": "pm.WA_NO",
    "props": None
}
GRID_DEFS["ddp_plant"] = {
    "title": "Dimensional Data for Piping (DDP)",
    "sql": """SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number],
                     RTRIM(NVL(c.CMPNT_SERV, '')) AS [Service],
                     RTRIM(NVL(ln.LINE_NUM, '')) AS [Line Number],
                     RTRIM(NVL(it.FUNC_TYPE_NAME, '')) AS [Type]
              FROM <DOMAIN>.COMPONENT c
              LEFT JOIN <DOMAIN>.LINE ln ON c.LINE_ID=ln.LINE_ID
              LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON c.CMPNT_TYPE_ID=it.CMPNT_FUNC_TYPE_ID
              WHERE c.LINE_ID > 0""",
    "cols": ["CMPNT_ID", "Tag Number", "Service", "Line Number", "Type"],
    "unit_col": "c.UNIT_ID",
    "order": "c.CMPNT_NAME",
    "props": "tag"
}

OP_MAP = {
    "=": "= '{val}'",
    "<>": "<> '{val}'",
    ">": "> '{val}'",
    "<": "< '{val}'",
    ">=": ">= '{val}'",
    "<=": "<= '{val}'",
    "contains": "LIKE '%{val}%'",
    "starts with": "LIKE '{val}%'",
    "ends with": "LIKE '%{val}'"
}

@app.get("/grid")
def grid():
    kind = request.args.get("kind", "tags")
    gdef = GRID_DEFS.get(kind)
    if not gdef:
        return f"<div style='padding:10px;color:#a00'>Unknown grid kind: {kind}</div>", 404

    sql = gdef["sql"]
    unit_id = request.args.get("unit")
    area_id = request.args.get("area")
    scope = request.args.get("scope", "node")

    if scope != "all" and gdef.get("unit_col") and unit_id and UNIT_RE.match(unit_id):
        sql += f" AND {gdef['unit_col']}={unit_id}"
    if scope != "all" and gdef.get("area_col") and area_id and UNIT_RE.match(area_id):
        sql += f" AND {gdef['area_col']}={area_id}"
    loop_id = request.args.get("loop_id")
    if loop_id and UNIT_RE.match(loop_id):
        sql += f" AND c.LOOP_ID={loop_id}"
    tag_id = request.args.get("tag_id")
    if tag_id and UNIT_RE.match(tag_id):
        if kind == "tag_documents":
            sql = sql.replace("WHERE 1=1", f"WHERE c.CMPNT_ID={tag_id}")
        else:
            sql += f" AND c.CMPNT_ID={tag_id}"
    dwg_id = request.args.get("dwg_id")
    if dwg_id and UNIT_RE.match(dwg_id):
        sql += f" AND d.DWG_ID={dwg_id}"
    # Show EDE: filter grid EDE Views per item type / view terpilih
    if kind == "ede":
        ede_type = request.args.get("type")
        if ede_type and UNIT_RE.match(ede_type):
            sql += f" AND vqd.VIEW_QUERY_TYPE_ID={ede_type}"
        ede_view = request.args.get("view")
        if ede_view and UNIT_RE.match(ede_view):
            sql += f" AND vqd.VIEW_QUERY_DEFINITION_ID={ede_view}"


    applied = []
    sess_rules = []
    col_map = None
    if kind == "areas_plant":
        sess_rules = session.get("plant_area_filter") or []
        col_map = COL_MAP_AREA
    elif kind == "units_area":
        target_aid = area_id or session.get("last_area_filter_scope")
        if target_aid:
            sess_rules = session.get(f"area_unit_filter_{target_aid}") or []
            col_map = COL_MAP_UNIT
    elif kind == "loops" and unit_id:
        sess_rules = session.get(f"unit_loop_filter_{unit_id}") or []
        col_map = COL_MAP_LOOP
    elif kind == "tags" and unit_id:
        sess_rules = session.get(f"unit_tag_filter_{unit_id}") or []
        col_map = COL_MAP_TAG
    elif unit_id:
        sess_rules = session.get(f"unit_{kind}_filter_{unit_id}") or []
        col_map = COL_MAP_KIND.get(kind)

    if sess_rules and col_map:
        sess_where = build_filter_where(sess_rules, col_map)
        if sess_where:
            sql += f" AND {sess_where}"
            for r in sess_rules:
                if isinstance(r, dict) and r.get("val"):
                    applied.append((r.get("prop", ""), r.get("op", "Contains"), r.get("val", "")))

    filters = request.args.getlist("f")
    where_clauses = []
    for f in filters:
        parts = f.split("|", 2)
        if len(parts) == 3:
            col, op, val = parts[0].strip(), parts[1].strip().lower(), cs(parts[2].strip())
            matched_col = None
            for c in gdef["cols"]:
                if c.lower() == col.lower():
                    matched_col = c
                    break
            if matched_col and op in OP_MAP:
                expr = OP_MAP[op].format(val=val)
                where_clauses.append(f"[{matched_col}] {expr}")
                applied.append((matched_col, op, val))

    if where_clauses:
        sql = f"SELECT * FROM ({sql}) AS _sub WHERE " + " AND ".join(where_clauses)

    sort = request.args.get("sort")
    if sort and sort in gdef["cols"]:
        sql += f" ORDER BY [{sort}]"
    elif gdef.get("order") and not where_clauses:
        sql += f" ORDER BY {gdef['order']}"
    elif gdef.get("order") and where_clauses:
        sql += f" ORDER BY 1"

    rows, err = [], None
    try:
        rows = q(sql)
    except Exception as e:
        err = f"Database query failed: {str(e)[:300]}"

    return render_tpl(GRID_HTML, title=gdef["title"], kind=kind, cols=gdef["cols"],
                      rows=rows, count=len(rows), unit=unit_id or "", area=area_id or "", applied=applied,
                      props=gdef.get("props"), err=err)


# ------------------------------------------------------------ master-detail drilldown routes
@app.get("/api/loop/<int:lid>/instruments")
def api_loop_instruments(lid):
    rows = q(f"""
        SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV),
               NVL(RTRIM(it.FUNC_TYPE_NAME), ''), NVL(RTRIM(loc.CMPNT_LOC_NAME), ''),
               NVL(RTRIM(mfr.CMPNT_MFR_NAME), '')
        FROM <DOMAIN>.COMPONENT c
        LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON c.CMPNT_TYPE_ID=it.CMPNT_FUNC_TYPE_ID
        LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID
        LEFT JOIN <DOMAIN>.COMPONENT_MFR mfr ON c.CMPNT_MFR_ID=mfr.CMPNT_MFR_ID
        WHERE c.LOOP_ID={lid}
        ORDER BY c.CMPNT_NAME
    """)
    if not rows:
        return "<div style='color:#666;padding:8px;'>No instruments linked to this loop.</div>"
    out = ['<table class="g" style="margin:0;"><thead><tr><th>Tag Number</th><th>Service</th><th>Type</th><th>Location</th><th>Manufacturer</th><th style="width:110px;">Actions</th></tr></thead><tbody>']
    for r in rows:
        cid, tag, srv, typ, loc, mfr = r[0], r[1] or "", r[2] or "", r[3] or "", r[4] or "", r[5] or ""
        out.append(f'<tr><td><b>{tag}</b></td><td>{srv}</td><td>{typ}</td><td>{loc}</td><td>{mfr}</td><td><button class="tbtn" onclick="openPropsItem(\'tag\', {cid})">Props</button> <button class="tbtn" onclick="openWorkspaceTab(\'tag_{cid}\', \'Tag: {tag}\', \'/grid?kind=tag_documents&tag_id={cid}\', \'📄\', true)">Docs</button></td></tr>')
    out.append('</tbody></table>')
    return "\n".join(out)


@app.get("/api/tag/<int:cid>/documents")
def api_tag_documents(cid):
    dwgs = q(f"""
        SELECT d.DWG_ID, RTRIM(d.DWG_NAME), CAST(d.DWG_NUM AS NVARCHAR2(200)), RTRIM(d.DWG_DESC),
               NVL(RTRIM(dt.DWG_TYPE_NAME), CAST('P&ID / Drawing' AS NVARCHAR2(2000)))
        FROM <DOMAIN>.COMPONENT c
        JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
        LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
        WHERE c.CMPNT_ID={cid} AND RTRIM(d.DWG_NAME) != ''
        UNION ALL
        SELECT cd.CMPNT_DOC_ID, RTRIM(cd.DOCUMENT_NAME), CAST(NULL AS NVARCHAR2(2000)), RTRIM(cd.DOCUMENT_DESCRIPTION),
               CAST('Reference Document' AS NVARCHAR2(2000))
        FROM <DOMAIN>.COMPONENT_DOCUMENT cd
        WHERE cd.CMPNT_ID={cid}
    """)
    if not dwgs:
        return "<div style='color:#666;padding:8px;'>No drawings or documents linked to this instrument.</div>"
    out = ['<table class="g" style="margin:0;"><thead><tr><th>Document / Drawing</th><th>Number</th><th>Type</th><th>Description</th></tr></thead><tbody>']
    for r in dwgs:
        dname, dnum, ddesc, dtyp = r[1] or "", r[2] or "", r[3] or "", r[4] or ""
        out.append(f'<tr><td><b>{dname}</b></td><td>{dnum}</td><td>{dtyp}</td><td>{ddesc}</td></tr>')
    out.append('</tbody></table>')
    return "\n".join(out)


# ------------------------------------------------------------ supporting-table list windows
@app.get("/listitems/<kind>")
def listitems(kind):
    from markupsafe import escape
    kind = re.sub(r"[^a-z_]", "", kind or "")
    titles = {"instr_type":"Instrument Types", "location":"Instrument Locations", "io_type":"I/O Types",
              "certification":"Instrument Certification", "signal_type":"Signal Types", "linear_type":"Linearity Types",
              "mfr":"Instrument Manufacturers", "drawings":"P&ID Drawing References", "equipments":"Equipment",
              "lines":"Lines", "loop_proc":"Loop Process", "loop_type":"Loop Types", "loop_func":"Loop Functions",
              "criticality":"Instrument Criticality", "loops":"Loop Numbers", "handles":"Component Handles"}
    title = titles.get(kind, (kind or "").replace("_", " ").title())
    if kind == "loops":
        rows = q("SELECT LOOP_ID, RTRIM(LOOP_NAME) FROM <DOMAIN>.LOOP WHERE LOOP_NAME IS NOT NULL AND RTRIM(LOOP_NAME) != '' ORDER BY LOOP_NAME") or []
    elif kind == "handles":
        rows = q("SELECT CMPNT_HANDLE_ID, RTRIM(CMPNT_HANDLE_NAME) FROM <DOMAIN>.COMPONENT_HANDLE ORDER BY CMPNT_HANDLE_NAME") or []
    else:
        rows = get_ref_options(kind) or []
    body = "".join('<tr><td>'+str(escape(str(x[1] or "")))+'</td><td><button type="button" class="tbtn" onclick="pickListItem('+repr(str(x[0]))+')">Pilih</button></td></tr>' for x in rows)
    return """<!doctype html><meta charset="utf-8"><div class="dlgwrap" onclick="if(event.target===this)closeListItems()">
<div class="dlg" style="width:520px;"><div class="dt"><span>""" + str(escape(title)) + """</span><span class="x" onclick="closeListItems()">&#10005;</span></div>
<div style="padding:8px;"><table class="grid" style="width:100%;"><thead><tr><th>Description</th><th style="width:70px;">&nbsp;</th></tr></thead><tbody>""" + body + """</tbody></table></div>
<div style="padding:6px;text-align:right;border-top:1px solid #ACA899;"><button type="button" class="tbtn" onclick="closeListItems()">Cancel</button></div>
</div></div>"""

# ------------------------------------------------------------ properties routes
@app.get("/props/<kind>/<int:oid>")
def props_get(kind, oid):
    admin = can_edit()
    f = {}
    if kind == "loop":
        r = q(f"""SELECT l.LOOP_ID, RTRIM(l.LOOP_NAME), RTRIM(l.LOOP_NUM), RTRIM(l.LOOP_SUFF),
                         RTRIM(l.LOOP_SERV), RTRIM(l.OLD_LOOP_NAME),
                         RTRIM(lp.LOOP_PROC_NAME), RTRIM(lt.LOOP_TYPE_NAME), RTRIM(lf.LOOP_FUNC_NAME),
                         RTRIM(lc.CRITICALITY_NAME), RTRIM(e.EQUIP_NAME), RTRIM(d.DWG_NAME),
                         DBMS_LOB.SUBSTR(l.LOOP_NOTE, 4000, 1),
                         l.DWG_CMPNT_FLG, l.SERV_CMPNT_FLG, l.LOOP_EQUIP_FLG,
                         RTRIM(l.CHG_STATUS), l.CHG_DATE, l.UNIT_ID,
                         l.LOOP_PROC_ID, l.LOOP_TYPE_ID, l.LOOP_FUNC_ID, l.LOOP_CRITICALITY_ID, l.DWG_ID, l.LOOP_EQUIP_ID
                  FROM <DOMAIN>.LOOP l
                  LEFT JOIN <DOMAIN>.LOOP_PROC lp ON l.LOOP_PROC_ID=lp.LOOP_PROC_ID
                  LEFT JOIN <DOMAIN>.LOOP_TYPE lt ON l.LOOP_TYPE_ID=lt.LOOP_TYPE_ID
                  LEFT JOIN <DOMAIN>.LOOP_FUNCTION lf ON l.LOOP_FUNC_ID=lf.LOOP_FUNC_ID
                  LEFT JOIN <DOMAIN>.CMPNT_CRITICALITY lc ON l.LOOP_CRITICALITY_ID=lc.CMPNT_CRITICAL_ID
                  LEFT JOIN <DOMAIN>.EQUIPMENT e ON l.LOOP_EQUIP_ID=e.EQUIP_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON l.DWG_ID=d.DWG_ID
                  WHERE l.LOOP_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            row = r[0]
            f = {
                "LOOP_ID": row[0], "LOOP_NAME": row[1] or "", "LOOP_NUM": row[2] or "",
                "LOOP_SUFF": row[3] or "", "LOOP_SERV": row[4] or "", "OLD_LOOP_NAME": row[5] or "",
                "LOOP_PROC_NAME": row[6] or "", "LOOP_TYPE_NAME": row[7] or "", "LOOP_FUNC_NAME": row[8] or "",
                "CRITICALITY_NAME": row[9] or "", "EQUIP_NAME": row[10] or "", "DWG_NAME": row[11] or "",
                "LOOP_NOTE": row[12] or "", "DWG_CMPNT_FLG": row[13] or "N", "SERV_CMPNT_FLG": row[14] or "N",
                "LOOP_EQUIP_FLG": row[15] or "N", "CHG_STATUS": row[16] or "W", "CHG_DATE": row[17] or "",
                "UNIT_ID": row[18] or "",
                "LOOP_PROC_ID": row[19] if len(row) > 19 else "",
                "LOOP_TYPE_ID": row[20] if len(row) > 20 else "",
                "LOOP_FUNC_ID": row[21] if len(row) > 21 else "",
                "LOOP_CRITICALITY_ID": row[22] if len(row) > 22 else "",
                "DWG_ID": row[23] if len(row) > 23 else "",
                "LOOP_EQUIP_ID": row[24] if len(row) > 24 else ""
            }
        f = {k: clean_val(v) for k, v in f.items()}
        uid = f.get("UNIT_ID")
        loop_udf_cols = [f"LOOP_UDF_C{i:02d}" for i in range(1,101)]
        try:
            lur = q("SELECT " + ",".join(loop_udf_cols) + f" FROM <DOMAIN>.UDF_LOOP WHERE LOOP_ID={oid} FETCH FIRST 1 ROWS ONLY")
        except Exception:
            lur = None
        lrow0 = lur[0] if lur else [None]*len(loop_udf_cols)
        f["LOOP_UDFS"] = [(udf_label(c), clean_val(v) if v is not None else "") for c, v in zip(loop_udf_cols, lrow0) if v is not None and str(v).strip() != ""]
        try:
            sib = [int(r[0]) for r in (q(f"SELECT CMPNT_ID FROM <DOMAIN>.COMPONENT WHERE LOOP_ID={oid} ORDER BY CMPNT_SEQ, CMPNT_NAME") or [])]
        except Exception:
            sib = []
        f["SIBLINGS"] = ",".join(str(x) for x in sib)
        f["SIBIDX"] = -1
        return render_tpl(PROPS_LOOP_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False,
                          loop_procs=ensure_option_present(get_ref_options("loop_proc"), f.get("LOOP_PROC_ID"), f.get("LOOP_PROC_NAME")),
                          loop_types=ensure_option_present(get_ref_options("loop_type"), f.get("LOOP_TYPE_ID"), f.get("LOOP_TYPE_NAME")),
                          loop_funcs=ensure_option_present(get_ref_options("loop_func"), f.get("LOOP_FUNC_ID"), f.get("LOOP_FUNC_NAME")),
                          loop_criticalities=ensure_option_present(get_ref_options("criticality"), f.get("LOOP_CRITICALITY_ID"), f.get("CRITICALITY_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings", uid), f.get("DWG_ID"), f.get("DWG_NAME")),
                          equipments=ensure_option_present(get_ref_options("equipments", uid), f.get("LOOP_EQUIP_ID"), f.get("EQUIP_NAME")))

    elif kind == "tag":
        r = q(f"""SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV), RTRIM(l.LOOP_NAME),
                         c.LOOP_ID,
                         RTRIM(it.FUNC_TYPE_NAME), RTRIM(loc.CMPNT_LOC_NAME), RTRIM(io.CMPNT_SYS_IO_TYPE_NAME),
                         RTRIM(cert.CMPNT_CERTIF_NAME), RTRIM(mfr.CMPNT_MFR_NAME), RTRIM(md.CMPNT_MOD_NAME),
                         RTRIM(line.LINE_NUM), RTRIM(d.DWG_NAME),
                         c.REQUIRES_POWER_SUPPLY, RTRIM(c.ON_SIGNAL_STATE_DESC), RTRIM(c.OFF_SIGNAL_STATE_DESC),
                         RTRIM(c.OLD_CMPNT_NAME), c.CMPNT_SEQ, DBMS_LOB.SUBSTR(c.CMPNT_NOTE, 4000, 1),
                         RTRIM(c.CHG_STATUS), c.CHG_DATE, c.UNIT_ID,
                         RTRIM(sig.SIGNAL_TYPE_NAME), RTRIM(lin.LINEAR_TYPE_NAME), RTRIM(e.EQUIP_NAME),
                         c.CMPNT_FUNC_TYPE_ID, c.CMPNT_LOC_ID, c.CMPNT_SYS_IO_TYPE_ID, c.CMPNT_CERTIF_ID,
                         c.SIGNAL_TYPE_ID, c.LINEAR_TYPE_ID, c.CMPNT_MFR_ID, c.EQUIP_ID, c.LINE_ID, c.DWG_ID,
                         c.CMPNT_HANDLE_ID, RTRIM(ch.CMPNT_HANDLE_NAME)
                  FROM <DOMAIN>.COMPONENT c
                  LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID
                  LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON (c.CMPNT_FUNC_TYPE_ID=it.CMPNT_FUNC_TYPE_ID OR (c.CMPNT_FUNC_TYPE_ID=0 AND c.CMPNT_TYPE_ID=it.CMPNT_FUNC_TYPE_ID))
                  LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_CERTIFICATION cert ON c.CMPNT_CERTIF_ID=cert.CMPNT_CERTIF_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_MFR mfr ON c.CMPNT_MFR_ID=mfr.CMPNT_MFR_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_MOD md ON c.CMPNT_MOD_ID=md.CMPNT_MOD_ID
                  LEFT JOIN <DOMAIN>.LINE line ON c.LINE_ID=line.LINE_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
                  LEFT JOIN <DOMAIN>.SIGNAL_TYPE sig ON c.SIGNAL_TYPE_ID=sig.SIGNAL_TYPE_ID
                  LEFT JOIN <DOMAIN>.LINEAR_TYPE lin ON c.LINEAR_TYPE_ID=lin.LINEAR_TYPE_ID
                  LEFT JOIN <DOMAIN>.EQUIPMENT e ON c.EQUIP_ID=e.EQUIP_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_HANDLE ch ON c.CMPNT_HANDLE_ID=ch.CMPNT_HANDLE_ID
                  WHERE c.CMPNT_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            row = r[0]
            f = {
                "CMPNT_ID": row[0], "CMPNT_NAME": row[1] or "", "CMPNT_SERV": row[2] or "",
                "LOOP_NAME": row[3] or "", "LOOP_ID": row[4] or 0,
                "FUNC_TYPE_NAME": row[5] or "", "CMPNT_LOC_NAME": row[6] or "", "CMPNT_SYS_IO_TYPE_NAME": row[7] or "",
                "CMPNT_CERTIF_NAME": row[8] or "", "CMPNT_MFR_NAME": row[9] or "", "CMPNT_MOD_NAME": row[10] or "",
                "LINE_NUM": row[11] or "", "DWG_NAME": row[12] or "",
                "REQUIRES_POWER_SUPPLY": str(row[13] or "0"), "ON_SIGNAL_STATE_DESC": row[14] or "", "OFF_SIGNAL_STATE_DESC": row[15] or "",
                "OLD_CMPNT_NAME": row[16] or "", "CMPNT_SEQ": str(row[17] or ""), "CMPNT_NOTE": row[18] or "",
                "CHG_STATUS": row[19] or "W", "CHG_DATE": row[20] or "", "UNIT_ID": row[21] or "",
                "SIGNAL_TYPE_NAME": row[22] or "", "LINEAR_TYPE_NAME": row[23] or "", "EQUIP_NAME": row[24] or "",
                "CMPNT_TYPE_ID": row[25] if len(row) > 25 else "",
                "CMPNT_LOC_ID": row[26] if len(row) > 26 else "",
                "CMPNT_SYS_IO_TYPE_ID": row[27] if len(row) > 27 else "",
                "CMPNT_CERTIF_ID": row[28] if len(row) > 28 else "",
                "SIGNAL_TYPE_ID": row[29] if len(row) > 29 else "",
                "LINEAR_TYPE_ID": row[30] if len(row) > 30 else "",
                "CMPNT_HANDLE_ID": row[32] if len(row) > 32 else "",
                "CMPNT_HANDLE_NAME": row[33] if len(row) > 33 else "",
                "CMPNT_MFR_ID": row[31] if len(row) > 31 else "",
                "EQUIP_ID": row[32] if len(row) > 32 else "",
                "LINE_ID": row[33] if len(row) > 33 else "",
                "DWG_ID": row[34] if len(row) > 34 else ""
            }
        f = {k: clean_val(v) for k, v in f.items()}
        uid = f.get("UNIT_ID")
        # --- Data tab khusus (Fieldbus/Electrical/Power Supply/Telecom/HART/Associations/Custom) ---
        tk = ["FB_TAG_NO","FB_DEV_ADDRESS","FB_DEV_ID","FIELDBUS_DEVICE_REV","FB_DC_CUR","CAPACITANCE","CAPACITANCE_UOM","FB_MIN_TRANSMIT_LEVEL","FB_MIN_VOLT","FB_MAX_VOLT","BACKUP_LINK_MASTER","FB_STANDARD","CMPNT_PROFIBUS_NODE","CMPNT_CRITICAL_ID","RATED_VOLTAGE_ID","POWER_SUPPLY_TYPE_FLAG","FREQUENCY_ID","NUMBER_OF_PHASES_ID","POWER_FACTOR_FULL_LOAD","RATED_ACTIVE_LOAD","FULL_LOAD_CURRENT","STARTING_CURRENT","RATED_REACTIVE_LOAD","RATED_APPARENT_LOAD","OPERATING_MODE_ID","POWER_DISTRIBUTION_BOARD","CELL","CIRCUIT","PHASE1","PHASE2","PHASE3","XCOINCIDENCEFACTOR","YCOINCIDENCEFACTOR","ZCOINCIDENCEFACTOR","ZZCOINCIDENCEFACTOR","TC_LINE_NUMBER_ID","TC_FIELD_EQUIPMENT_ID","TC_SIGNAL_ID","TC_LOCATION_LAYOUT","TC_FIRE_AREA","LOAD_WATT","HART_SIGNAL_ID","ELECT_EQUIP_ID","ELECT_LOAD_EQUIP_ID","DWG_SCHEMATIC_ID","TYPICAL_SCHEMATIC","PANEL_ID","STRIP_ID"]
        tr = q("SELECT " + ", ".join("c."+k for k in tk) + f" FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_ID={oid} FETCH FIRST 1 ROWS ONLY")
        if tr:
            for k, v in zip(tk, tr[0]):
                f[k] = clean_val(v if v is not None else "")
        f["HAS_FB"] = bool(f.get("FB_TAG_NO") or f.get("CMPNT_PROFIBUS_NODE"))
        f["HAS_ELECT"] = bool(_iid(f.get("ELECT_EQUIP_ID")))
        f["HAS_TELECOM"] = bool(_iid(f.get("TC_LINE_NUMBER_ID")))
        f["HAS_HART"] = bool(_iid(f.get("HART_SIGNAL_ID")))
        f["HAS_POWER"] = f.get("REQUIRES_POWER_SUPPLY") == "1"
        def _nm(sql):
            rr = q(sql); return clean_val(rr[0][0]) if rr and rr[0][0] else ""
        f["ELECT_EQUIP_NAME"] = _nm(f"SELECT RTRIM(CMPNT_NAME) FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID={_iid(f.get('ELECT_EQUIP_ID'))}") if f["HAS_ELECT"] else ""
        f["ELECT_LOAD_NAME"] = _nm(f"SELECT RTRIM(CMPNT_NAME) FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID={_iid(f.get('ELECT_LOAD_EQUIP_ID'))}") if _iid(f.get("ELECT_LOAD_EQUIP_ID")) else ""
        f["SCHEMATIC_NAME"] = _nm(f"SELECT RTRIM(DWG_NAME) FROM <DOMAIN>.DRAWING WHERE DWG_ID={_iid(f.get('DWG_SCHEMATIC_ID'))}") if _iid(f.get("DWG_SCHEMATIC_ID")) else ""
        f["PANEL_NAME"] = _nm(f"SELECT RTRIM(PANEL_NAME) FROM <DOMAIN>.PANEL WHERE PANEL_ID={_iid(f.get('PANEL_ID'))}") if _iid(f.get("PANEL_ID")) else ""
        f["STRIP_NAME"] = _nm(f"SELECT RTRIM(STRIP_NAME) FROM <DOMAIN>.PANEL_STRIP WHERE STRIP_ID={_iid(f.get('STRIP_ID'))}") if _iid(f.get("STRIP_ID")) else ""
        udf_cols = [f"UDF_C{i:02d}" for i in range(1,141)] + [f"UDF_N{i:02d}" for i in range(1,11)] + [f"UDF_D{i:02d}" for i in range(1,6)]
        try:
            ur = q("SELECT " + ",".join(udf_cols) + f" FROM <DOMAIN>.UDF_COMPONENT WHERE CMPNT_ID={oid} FETCH FIRST 1 ROWS ONLY")
        except Exception:
            ur = None
        row0 = ur[0] if ur else [None]*len(udf_cols)
        f["UDFS"] = [(udf_label(c), clean_val(v) if v is not None else "") for c, v in zip(udf_cols, row0) if v is not None and str(v).strip() != ""]
        f["UDF_EXISTS"] = bool(ur)
        udt_ids = [0]*16
        try:
            rr = q(f"SELECT UDT_SUPPORT_ID1,UDT_SUPPORT_ID2,UDT_SUPPORT_ID3,UDT_SUPPORT_ID4,UDT_SUPPORT_ID5,UDT_SUPPORT_ID6,UDT_SUPPORT_ID7,UDT_SUPPORT_ID8,UDT_SUPPORT_ID9,UDT_SUPPORT_ID10,UDT_SUPPORT_ID11,UDT_SUPPORT_ID12,UDT_SUPPORT_ID13,UDT_SUPPORT_ID14,UDT_SUPPORT_ID15,UDT_SUPPORT_ID16 FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID={oid} FETCH FIRST 1 ROWS ONLY")
            if rr: udt_ids = [int(float(x or 0)) for x in rr[0]]
        except Exception:
            pass
        udt_union = " UNION ALL ".join(f"SELECT {i} AS IDX, UDT_SUPPORT_ID, RTRIM(NAME) FROM <DOMAIN>.UDT_SUPPORT{i} WHERE UDT_SUPPORT_ID>0" for i in range(1,17))
        udt_opts = {}
        try:
            for r2 in q(udt_union + " ORDER BY IDX, NAME"):
                udt_opts.setdefault(int(float(r2[0])), []).append((str(r2[1]), clean_val(r2[2])))
        except Exception:
            pass
        udt_names = {}
        for i in range(1,17):
            if udt_ids[i-1]:
                try:
                    nr = q(f"SELECT RTRIM(NAME) FROM <DOMAIN>.UDT_SUPPORT{i} WHERE UDT_SUPPORT_ID={udt_ids[i-1]}")
                    udt_names[i] = clean_val(nr[0][0]) if nr and nr[0][0] else ""
                except Exception:
                    udt_names[i] = ""
        f["UDTS"] = [(i, udt_label(i, udt_names.get(i, "")), udt_ids[i-1], udt_opts.get(i, [])) for i in range(1,17) if udt_ids[i-1]]
        f["UDT_OPTS"] = udt_opts
        try:
            sib = [int(r[0]) for r in (q(f"SELECT CMPNT_ID FROM <DOMAIN>.COMPONENT WHERE LOOP_ID={int(f.get('LOOP_ID') or 0)} ORDER BY CMPNT_SEQ, CMPNT_NAME") or [])]
        except Exception:
            sib = []
        f["SIBLINGS"] = ",".join(str(x) for x in sib)
        f["SIBIDX"] = sib.index(oid) if oid in sib else -1
        return render_tpl(PROPS_TAG_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False,
                          instr_types=ensure_option_present(get_ref_options("instr_type"), f.get("CMPNT_TYPE_ID"), f.get("FUNC_TYPE_NAME")),
                          locations=ensure_option_present(get_ref_options("location"), f.get("CMPNT_LOC_ID"), f.get("CMPNT_LOC_NAME")),
                          io_types=ensure_option_present(get_ref_options("io_type"), f.get("CMPNT_SYS_IO_TYPE_ID"), f.get("CMPNT_SYS_IO_TYPE_NAME")),
                          certifications=ensure_option_present(get_ref_options("certification"), f.get("CMPNT_CERTIF_ID"), f.get("CMPNT_CERTIF_NAME")),
                          signal_types=ensure_option_present(get_ref_options("signal_type"), f.get("SIGNAL_TYPE_ID"), f.get("SIGNAL_TYPE_NAME")),
                          linear_types=ensure_option_present(get_ref_options("linear_type"), f.get("LINEAR_TYPE_ID"), f.get("LINEAR_TYPE_NAME")),
                          mfrs=ensure_option_present(get_ref_options("mfr"), f.get("CMPNT_MFR_ID"), f.get("CMPNT_MFR_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings", uid), f.get("DWG_ID"), f.get("DWG_NAME")),
                          equipments=ensure_option_present(get_ref_options("equipments", uid), f.get("EQUIP_ID"), f.get("EQUIP_NAME")),
                          lines=ensure_option_present(get_ref_options("lines", uid), f.get("LINE_ID"), f.get("LINE_NUM")),
                          tag_criticalities=get_ref_options("tag_criticality"),
                          rated_voltages=get_ref_options("rated_voltage"),
                          frequencies=get_ref_options("frequency"),
                          num_phases=get_ref_options("num_phases"),
                          operating_modes=get_ref_options("operating_mode"),
                          telecom_lines=get_ref_options("telecom_line"),
                          telecom_signals=get_ref_options("telecom_signal"),
                          hart_signals=get_ref_options("hart_signal"))

    elif kind == "cstag":
        r = q(f"""SELECT TOP 1 cs.CS_TAG_ID, RTRIM(cs.CS_TAG_NAME), RTRIM(cs.CS_TAG_DESCRIPTION),
                         RTRIM(cs.CS_TAG_DESCRIPTION2), RTRIM(c.CMPNT_NAME), cs.CMPNT_ID,
                         RTRIM(io.CMPNT_SYS_IO_TYPE_NAME), cs.CHANNEL_ID,
                         cs.ALARM_HIGH_HIGH, cs.ALARM_HIGH, cs.ALARM_LOW, cs.ALARM_LOW_LOW,
                         cs.DCS_CALIB_RANGE_MIN, cs.DCS_CALIB_RANGE_MAX, RTRIM(cs.DCS_CALIB_RANGE_UOM),
                         RTRIM(cnt.CONTROLLER_NAME), RTRIM(fb.DCS_FUNC_BLOCK_TYPE_NAME), RTRIM(cs.CONTROL_STRATEGY_DWG_NO),
                         cs.DCS_FUNC_BLOCK_TYPE_ID, c.CMPNT_SYS_IO_TYPE_ID
                  FROM <DOMAIN>.CONTROL_SYSTEM_TAG cs
                  LEFT JOIN <DOMAIN>.COMPONENT c ON cs.CMPNT_ID=c.CMPNT_ID
                  LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID
                  LEFT JOIN <DOMAIN>.CONTROLLER cnt ON cs.PANEL_ID=cnt.CONTROLLER_ID
                  LEFT JOIN <DOMAIN>.DCS_FUNC_BLOCK_TYPE fb ON cs.DCS_FUNC_BLOCK_TYPE_ID=fb.DCS_FUNC_BLOCK_TYPE_ID
                  WHERE cs.CS_TAG_ID={oid}""")
        if r:
            row = r[0]
            f = {
                "CS_TAG_ID": row[0], "CS_TAG_NAME": row[1] or "", "CS_TAG_DESCRIPTION": row[2] or "",
                "CS_TAG_DESCRIPTION2": row[3] or "", "CMPNT_NAME": row[4] or "", "CMPNT_ID": row[5] or 0,
                "CMPNT_SYS_IO_TYPE_NAME": row[6] or "", "CHANNEL_ID": str(row[7] or ""),
                "ALARM_HIGH_HIGH": str(row[8] or ""), "ALARM_HIGH": str(row[9] or ""),
                "ALARM_LOW": str(row[10] or ""), "ALARM_LOW_LOW": str(row[11] or ""),
                "DCS_CALIB_RANGE_MIN": str(row[12] or ""), "DCS_CALIB_RANGE_MAX": str(row[13] or ""),
                "DCS_CALIB_RANGE_UOM": row[14] or "", "CONTROLLER_NAME": row[15] or "",
                "DCS_FUNC_BLOCK_TYPE_NAME": row[16] or "", "CONTROL_STRATEGY_DWG_NO": row[17] or "",
                "DCS_FUNC_BLOCK_TYPE_ID": row[18] if len(row) > 18 else "",
                "CMPNT_SYS_IO_TYPE_ID": row[19] if len(row) > 19 else ""
            }
        f = {k: clean_val(v) for k, v in f.items()}
        return render_tpl(PROPS_CSTAG_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False,
                          io_types=ensure_option_present(get_ref_options("io_type"), f.get("CMPNT_SYS_IO_TYPE_ID"), f.get("CMPNT_SYS_IO_TYPE_NAME")),
                          fb_types=ensure_option_present(get_ref_options("fb_type"), f.get("DCS_FUNC_BLOCK_TYPE_ID"), f.get("DCS_FUNC_BLOCK_TYPE_NAME")))

    if kind == "equipment":
        # oid = EQUIP_ID (leaf) atau EQUIP_TYPE_ID (folder type) — dua-duanya buka dialog Equipment
        r = q(f"""SELECT e.EQUIP_ID, RTRIM(e.EQUIP_NAME), RTRIM(e.EQUIP_DESC), e.EQUIP_TYPE_ID,
                         RTRIM(et.EQUIP_TYPE_NAME)
                  FROM <DOMAIN>.EQUIPMENT e
                  LEFT JOIN <DOMAIN>.EQUIPMENT_TYPE et ON e.EQUIP_TYPE_ID=et.EQUIP_TYPE_ID
                  WHERE e.EQUIP_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            eid, ename, edesc, tid, tname = r[0][0], r[0][1] or "", r[0][2] or "", r[0][3] or 0, r[0][4] or ""
        else:
            rt = q(f"""SELECT EQUIP_TYPE_ID, RTRIM(EQUIP_TYPE_NAME) FROM <DOMAIN>.EQUIPMENT_TYPE
                       WHERE EQUIP_TYPE_ID={oid} FETCH FIRST 1 ROWS ONLY""")
            if not rt:
                return "Equipment not found", 404
            tid, tname = rt[0][0], rt[0][1] or ""
            eid, ename, edesc = 0, "", ""
        types = q("SELECT EQUIP_TYPE_ID, RTRIM(EQUIP_TYPE_NAME) FROM <DOMAIN>.EQUIPMENT_TYPE WHERE EQUIP_TYPE_NAME IS NOT NULL AND RTRIM(EQUIP_TYPE_NAME) != '' ORDER BY EQUIP_TYPE_NAME")
        rows = q(f"""SELECT RTRIM(EQUIP_NAME), RTRIM(EQUIP_DESC) FROM <DOMAIN>.EQUIPMENT
                     WHERE EQUIP_TYPE_ID={tid} ORDER BY EQUIP_NAME FETCH FIRST 500 ROWS ONLY""")
        return render_tpl(PROPS_EQUIP_HTML, oid=oid, f={"EQUIP_ID": eid, "EQUIP_NAME": ename, "EQUIP_DESC": edesc,
                                                          "EQUIP_TYPE_ID": tid, "EQUIP_TYPE_NAME": tname},
                          admin=admin, domain=DOMAIN, saved=False, err="",
                          equip_types=types or [], equip_rows=rows or [])

    if kind == "panel":
        rows = q(f"""SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) AS PANEL_NAME, p.PANEL_TYPE_ID, RTRIM(pt.PANEL_TYPE_NAME) AS PANEL_TYPE_NAME,
                    p.PANEL_MFR_ID, RTRIM(pm.PANEL_MFR_NAME) AS PANEL_MFR_NAME, p.PANEL_MOD_ID, RTRIM(pmd.PANEL_MOD_NAME) AS PANEL_MOD_NAME,
                    p.PANEL_LOC_ID, RTRIM(pl.PANEL_LOC_NAME) AS PANEL_LOC_NAME, p.AREA_CLASS_ID, RTRIM(ac.AREA_CLASS_NAME) AS AREA_CLASS_NAME,
                    RTRIM(p.DIMENSIONS) AS DIMENSIONS, RTRIM(p.MOUNTING1) AS MOUNTING1, RTRIM(p.BACKPLANE1) AS BACKPLANE1,
                    p.MAX_VOLT, p.MAX_CURRENT, p.MAX_POWER, p.REQUIRES_POWER_SUPPLY, RTRIM(p.PANEL_NOTE) AS PANEL_NOTE
                    FROM <DOMAIN>.PANEL p
                    LEFT JOIN <DOMAIN>.PANEL_TYPE pt ON pt.PANEL_TYPE_ID = p.PANEL_TYPE_ID
                    LEFT JOIN <DOMAIN>.PANEL_MFR pm ON pm.PANEL_MFR_ID = p.PANEL_MFR_ID
                    LEFT JOIN <DOMAIN>.PANEL_MFR_MOD pmd ON pmd.PANEL_MOD_ID = p.PANEL_MOD_ID
                    LEFT JOIN <DOMAIN>.PANEL_LOCATION pl ON pl.PANEL_LOC_ID = p.PANEL_LOC_ID
                    LEFT JOIN <DOMAIN>.AREA_CLASS ac ON ac.AREA_CLASS_ID = p.AREA_CLASS_ID
                    WHERE p.PANEL_ID = {oid}""")
        if not rows:
            return "Panel not found", 404
        f = dict(zip(["PANEL_ID","PANEL_NAME","PANEL_TYPE_ID","PANEL_TYPE_NAME","PANEL_MFR_ID","PANEL_MFR_NAME","PANEL_MOD_ID","PANEL_MOD_NAME","PANEL_LOC_ID","PANEL_LOC_NAME","AREA_CLASS_ID","AREA_CLASS_NAME","DIMENSIONS","MOUNTING1","BACKPLANE1","MAX_VOLT","MAX_CURRENT","MAX_POWER","REQUIRES_POWER_SUPPLY","PANEL_NOTE"], rows[0]))
        return render_tpl(PROPS_PANEL_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          panel_types=ensure_option_present(get_ref_options("panel_type"), f.get("PANEL_TYPE_ID"), f.get("PANEL_TYPE_NAME")),
                          panel_mfrs=ensure_option_present(get_ref_options("panel_mfr"), f.get("PANEL_MFR_ID"), f.get("PANEL_MFR_NAME")),
                          panel_mods=ensure_option_present(get_ref_options("panel_mod"), f.get("PANEL_MOD_ID"), f.get("PANEL_MOD_NAME")),
                          panel_locs=ensure_option_present(get_ref_options("panel_loc"), f.get("PANEL_LOC_ID"), f.get("PANEL_LOC_NAME")),
                          area_classes=ensure_option_present(get_ref_options("area_class"), f.get("AREA_CLASS_ID"), f.get("AREA_CLASS_NAME")))

    if kind == "cable":
        rows = q(f"""SELECT c.CABLE_ID, RTRIM(c.CABLE_NUM) AS CABLE_NUM, RTRIM(c.CABLE_DESC) AS CABLE_DESC,
                    c.CABLE_TYPE_ID, RTRIM(ct.CABLE_TYPE_NAME) AS CABLE_TYPE_NAME, RTRIM(c.CABLE_CATEGORY) AS CABLE_CATEGORY,
                    c.CABLE_MFR_ID, RTRIM(cm.CABLE_MFR_DESC) AS CABLE_MFR_NAME, c.CABLE_MOD_ID, RTRIM(cmd.CABLE_MOD_NAME) AS CABLE_MOD_NAME,
                    RTRIM(c.SIDE_1_DESC) AS SIDE_1_DESC, RTRIM(c.SIDE_2_DESC) AS SIDE_2_DESC,
                    c.CABLE_COLOR_ID, RTRIM(cc.CABLE_COLOR_DESC) AS CABLE_COLOR_NAME, c.CABLE_LENGTH, c.LENGTH_UOM_ID, RTRIM(u.UOM_NAME) AS UOM_NAME,
                    c.PULL_AREA_ID, RTRIM(pa.PULL_AREA_NAME) AS PULL_AREA_NAME, c.CABLE_HARNESS_ID, RTRIM(ch.CABLE_HARNESS_NAME) AS CABLE_HARNESS_NAME,
                    c.INTRINSIC, c.EXTERNAL_ROUTING_LENGTH, c.ROUTING_STATUS, c.REQUIRED_ROUTING, RTRIM(c.SEGREGATION_LEVEL) AS SEGREGATION_LEVEL,
                    c.CABLE_GLAND_SIDE1_ID, RTRIM(g1.CABLE_GLAND_NAME) AS GLAND1_NAME, c.CABLE_GLAND_SIDE2_ID, RTRIM(g2.CABLE_GLAND_NAME) AS GLAND2_NAME,
                    RTRIM(c.CABLE_NOTE) AS CABLE_NOTE
                    FROM <DOMAIN>.CABLE c
                    LEFT JOIN <DOMAIN>.CABLE_TYPE ct ON ct.CABLE_TYPE_ID = c.CABLE_TYPE_ID
                    LEFT JOIN <DOMAIN>.CABLE_MFR cm ON cm.CABLE_MFR_ID = c.CABLE_MFR_ID
                    LEFT JOIN <DOMAIN>.CABLE_MFR_MOD cmd ON cmd.CABLE_MOD_ID = c.CABLE_MOD_ID
                    LEFT JOIN <DOMAIN>.CABLE_COLOR cc ON cc.CABLE_COLOR_ID = c.CABLE_COLOR_ID
                    LEFT JOIN <DOMAIN>.UNIT_OF_MEASURE u ON u.UOM_ID = c.LENGTH_UOM_ID
                    LEFT JOIN <DOMAIN>.CABLE_PULL_AREA pa ON pa.PULL_AREA_ID = c.PULL_AREA_ID
                    LEFT JOIN <DOMAIN>.CABLE_HARNESS ch ON ch.CABLE_HARNESS_ID = c.CABLE_HARNESS_ID
                    LEFT JOIN <DOMAIN>.CABLE_GLAND g1 ON g1.CABLE_GLAND_ID = c.CABLE_GLAND_SIDE1_ID
                    LEFT JOIN <DOMAIN>.CABLE_GLAND g2 ON g2.CABLE_GLAND_ID = c.CABLE_GLAND_SIDE2_ID
                    WHERE c.CABLE_ID = {oid}""")
        if not rows:
            return "Cable not found", 404
        f = dict(zip(["CABLE_ID","CABLE_NUM","CABLE_DESC","CABLE_TYPE_ID","CABLE_TYPE_NAME","CABLE_CATEGORY","CABLE_MFR_ID","CABLE_MFR_NAME","CABLE_MOD_ID","CABLE_MOD_NAME","SIDE_1_DESC","SIDE_2_DESC","CABLE_COLOR_ID","CABLE_COLOR_NAME","CABLE_LENGTH","LENGTH_UOM_ID","UOM_NAME","PULL_AREA_ID","PULL_AREA_NAME","CABLE_HARNESS_ID","CABLE_HARNESS_NAME","INTRINSIC","EXTERNAL_ROUTING_LENGTH","ROUTING_STATUS","REQUIRED_ROUTING","SEGREGATION_LEVEL","CABLE_GLAND_SIDE1_ID","GLAND1_NAME","CABLE_GLAND_SIDE2_ID","GLAND2_NAME","CABLE_NOTE"], rows[0]))
        try:
            _tw = q(f"SELECT COUNT(*) FROM <DOMAIN>.WIRE WHERE CABLE_ID={oid}")
            _ts = q(f"SELECT COUNT(*) FROM <DOMAIN>.CABLE_SET WHERE CABLE_ID={oid}")
            _tt = q(f"SELECT COUNT(DISTINCT TERM_ID) FROM <DOMAIN>.WIRE_TERMINAL WHERE CABLE_ID={oid}")
            _tl = q(f"SELECT COUNT(*) FROM <DOMAIN>.WIRE_TERMINAL WHERE CABLE_ID={oid}")
            term_totals = f"{_tw[0][0] if _tw else 0} wire(s) \u00b7 {_ts[0][0] if _ts else 0} set(s) \u00b7 {_tt[0][0] if _tt else 0} terminal(s) \u00b7 {_tl[0][0] if _tl else 0} landing(s)"
            term_sets = q(f"""SELECT RTRIM(NVL(cs.CABLE_SET_NAME,' ')),
                (SELECT COUNT(*) FROM <DOMAIN>.WIRE w WHERE w.CABLE_SET_ID=cs.CABLE_SET_ID),
                (SELECT COUNT(DISTINCT wt.TERM_ID) FROM <DOMAIN>.WIRE_TERMINAL wt WHERE wt.CABLE_SET_ID=cs.CABLE_SET_ID),
                (SELECT COUNT(*) FROM <DOMAIN>.WIRE_TERMINAL wt WHERE wt.CABLE_SET_ID=cs.CABLE_SET_ID)
                FROM <DOMAIN>.CABLE_SET cs WHERE cs.CABLE_ID={oid} ORDER BY cs.CABLE_SET_SEQ""") or []
        except Exception:
            term_totals = ""
            term_sets = []
        return render_tpl(PROPS_CABLE_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          cable_types=ensure_option_present(get_ref_options("cable_type"), f.get("CABLE_TYPE_ID"), f.get("CABLE_TYPE_NAME")),
                          cable_mfrs=ensure_option_present(get_ref_options("cable_mfr"), f.get("CABLE_MFR_ID"), f.get("CABLE_MFR_NAME")),
                          cable_mods=ensure_option_present(get_ref_options("cable_mod"), f.get("CABLE_MOD_ID"), f.get("CABLE_MOD_NAME")),
                          cable_colors=ensure_option_present(get_ref_options("cable_color"), f.get("CABLE_COLOR_ID"), f.get("CABLE_COLOR_NAME")),
                          uoms=ensure_option_present(get_ref_options("uom"), f.get("LENGTH_UOM_ID"), f.get("UOM_NAME")),
                          pull_areas=ensure_option_present(get_ref_options("pull_area"), f.get("PULL_AREA_ID"), f.get("PULL_AREA_NAME")),
                          cable_harness=ensure_option_present(get_ref_options("cable_harness"), f.get("CABLE_HARNESS_ID"), f.get("CABLE_HARNESS_NAME")),
                          cable_glands=ensure_option_present(get_ref_options("cable_gland"), f.get("CABLE_GLAND_SIDE1_ID"), f.get("GLAND1_NAME")),
                          term_totals=term_totals, term_sets=term_sets)

    if kind == "spec":
        rows = q(f"""SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS CMPNT_NAME, c.LOOP_ID, RTRIM(l.LOOP_NAME) AS LOOP_NAME,
                    c.CMPNT_FUNC_TYPE_ID AS FUNC_TYPE_ID, RTRIM(it.FUNC_TYPE_NAME) AS FUNC_TYPE_NAME, RTRIM(c.CMPNT_SERV) AS CMPNT_SERV,
                    c.CMPNT_LOC_ID, RTRIM(loc.CMPNT_LOC_NAME) AS CMPNT_LOC_NAME, c.CMPNT_SYS_IO_TYPE_ID, RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS CMPNT_SYS_IO_TYPE_NAME,
                    c.CMPNT_MFR_ID, RTRIM(mfr.CMPNT_MFR_NAME) AS CMPNT_MFR_NAME, c.CMPNT_MOD_ID, RTRIM(md.CMPNT_MOD_NAME) AS CMPNT_MOD_NAME,
                    RTRIM(c.CMPNT_NOTE) AS CMPNT_NOTE
                    FROM <DOMAIN>.COMPONENT c
                    LEFT JOIN <DOMAIN>.LOOP l ON l.LOOP_ID = c.LOOP_ID
                    LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE it ON it.CMPNT_FUNC_TYPE_ID = c.CMPNT_FUNC_TYPE_ID
                    LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON loc.CMPNT_LOC_ID = c.CMPNT_LOC_ID
                    LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON io.CMPNT_SYS_IO_TYPE_ID = c.CMPNT_SYS_IO_TYPE_ID
                    LEFT JOIN <DOMAIN>.COMPONENT_MFR mfr ON mfr.CMPNT_MFR_ID = c.CMPNT_MFR_ID
                    LEFT JOIN <DOMAIN>.COMPONENT_MOD md ON md.CMPNT_MOD_ID = c.CMPNT_MOD_ID
                    WHERE c.CMPNT_ID = {oid}""")
        if not rows:
            return "Specification form not found", 404
        f = dict(zip(["CMPNT_ID","CMPNT_NAME","LOOP_ID","LOOP_NAME","FUNC_TYPE_ID","FUNC_TYPE_NAME","CMPNT_SERV","CMPNT_LOC_ID","CMPNT_LOC_NAME","CMPNT_SYS_IO_TYPE_ID","CMPNT_SYS_IO_TYPE_NAME","CMPNT_MFR_ID","CMPNT_MFR_NAME","CMPNT_MOD_ID","CMPNT_MOD_NAME","CMPNT_NOTE"], rows[0]))
        return render_tpl(PROPS_SPEC_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          loops=ensure_option_present(get_ref_options("loops", f.get("UNIT_ID")), f.get("LOOP_ID"), f.get("LOOP_NAME")),
                          itypes=ensure_option_present(get_ref_options("itype"), f.get("FUNC_TYPE_ID"), f.get("FUNC_TYPE_NAME")),
                          locs=ensure_option_present(get_ref_options("loc"), f.get("CMPNT_LOC_ID"), f.get("CMPNT_LOC_NAME")),
                          io_types=ensure_option_present(get_ref_options("io_type"), f.get("CMPNT_SYS_IO_TYPE_ID"), f.get("CMPNT_SYS_IO_TYPE_NAME")),
                          mfrs=ensure_option_present(get_ref_options("mfr"), f.get("CMPNT_MFR_ID"), f.get("CMPNT_MFR_NAME")),
                          models=ensure_option_present(get_ref_options("model"), f.get("CMPNT_MOD_ID"), f.get("CMPNT_MOD_NAME")))

    elif kind == "drawing":
        r = q(f"""SELECT d.DWG_ID, RTRIM(d.DWG_NUM), RTRIM(d.DWG_NAME), RTRIM(d.DWG_TITLE1),
                         RTRIM(d.DWG_TITLE2), RTRIM(d.DWG_TITLE3), RTRIM(d.DWG_DESC), RTRIM(d.CURR_REV_NUM),
                         RTRIM(dt.DWG_TYPE_NAME), RTRIM(d.CHG_STATUS), d.CHG_DATE, d.UNIT_ID,
                         d.DWG_TYPE_ID, RTRIM(d.BMP_FILE_NAME), RTRIM(d.USER_NAME)
                  FROM <DOMAIN>.DRAWING d
                  LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
                  WHERE d.DWG_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            keys = ["DWG_ID","DWG_NUM","DWG_NAME","DWG_TITLE1","DWG_TITLE2","DWG_TITLE3","DWG_DESC",
                    "CURR_REV_NUM","DWG_TYPE_NAME","CHG_STATUS","CHG_DATE","UNIT_ID","DWG_TYPE_ID","BMP_FILE_NAME","USER_NAME"]
            f = {k: clean_val(v) for k, v in zip(keys, r[0])}
        return render_tpl(PROPS_DRAWING_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          drawing_types=ensure_option_present(get_ref_options("drawing_type"), f.get("DWG_TYPE_ID"), f.get("DWG_TYPE_NAME")))

    elif kind == "hookup":
        r = q(f"""SELECT h.HU_ID, RTRIM(h.HU_NAME), RTRIM(h.HU_DESC), RTRIM(ht.HU_TYPE_NAME),
                         RTRIM(d.DWG_NAME), RTRIM(h.HU_FILE_NAME), RTRIM(h.HU_BLOCK_NAME), h.NON_TAG_CONNECTED,
                         h.GEN_TOTAL_SHEETS, RTRIM(h.CHG_STATUS), h.CHG_DATE, h.HU_TYPE_ID, h.DWG_ID, RTRIM(h.USER_NAME)
                  FROM <DOMAIN>.HOOK_UP h
                  LEFT JOIN <DOMAIN>.HOOK_UP_TYPE ht ON h.HU_TYPE_ID=ht.HU_TYPE_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON h.DWG_ID=d.DWG_ID
                  WHERE h.HU_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            keys = ["HU_ID","HU_NAME","HU_DESC","HU_TYPE_NAME","DWG_NAME","HU_FILE_NAME","HU_BLOCK_NAME",
                    "NON_TAG_CONNECTED","GEN_TOTAL_SHEETS","CHG_STATUS","CHG_DATE","HU_TYPE_ID","DWG_ID","USER_NAME"]
            f = {k: clean_val(v) for k, v in zip(keys, r[0])}
        return render_tpl(PROPS_HOOKUP_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          hookup_types=ensure_option_present(get_ref_options("hookup_type"), f.get("HU_TYPE_ID"), f.get("HU_TYPE_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings"), f.get("DWG_ID"), f.get("DWG_NAME")))

    elif kind == "controller":
        r = q(f"""SELECT c.CONTROLLER_ID, RTRIM(c.CONTROLLER_NAME), RTRIM(c.CONTROLLER_DESC), RTRIM(ct.CONTROLLER_TYPE_NAME),
                         c.CONTROLLER_MFR_ID, c.REDUNDANT_FLG, c.ENABLE_CASCADE_PORT_FLG, RTRIM(d.DWG_NAME),
                         RTRIM(c.CHG_STATUS), c.CHG_DATE, c.UNIT_ID, c.CONTROLLER_TYPE_ID, c.DWG_ID, RTRIM(c.USER_NAME)
                  FROM <DOMAIN>.CONTROLLER c
                  LEFT JOIN <DOMAIN>.CONTROLLER_TYPE ct ON c.CONTROLLER_TYPE_ID=ct.CONTROLLER_TYPE_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
                  WHERE c.CONTROLLER_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            keys = ["CONTROLLER_ID","CONTROLLER_NAME","CONTROLLER_DESC","CONTROLLER_TYPE_NAME","CONTROLLER_MFR_ID",
                    "REDUNDANT_FLG","ENABLE_CASCADE_PORT_FLG","DWG_NAME","CHG_STATUS","CHG_DATE","UNIT_ID",
                    "CONTROLLER_TYPE_ID","DWG_ID","USER_NAME"]
            f = {k: clean_val(v) for k, v in zip(keys, r[0])}
        return render_tpl(PROPS_CONTROLLER_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          controller_types=ensure_option_present(get_ref_options("controller_type"), f.get("CONTROLLER_TYPE_ID"), f.get("CONTROLLER_TYPE_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings"), f.get("DWG_ID"), f.get("DWG_NAME")))

    elif kind == "line":
        r = q(f"""SELECT l.LINE_ID, RTRIM(l.LINE_NUM), RTRIM(lt.LINE_TYPE_NAME), RTRIM(l.LINE_SIZE),
                         RTRIM(l.LINE_SCHED), RTRIM(l.WALL_THICK), RTRIM(l.RTG), RTRIM(pc.PIPE_CLASS_NAME),
                         RTRIM(l.PIPE_MATERIAL), RTRIM(l.ANSI_DIN), l.LINE_INTERNAL_DIA, l.PRESS_RTG, l.TEMPERATURE_RTG,
                         RTRIM(l.STREAM_NUM), RTRIM(d.DWG_NAME), RTRIM(l.CHG_STATUS), l.CHG_DATE, l.UNIT_ID,
                         l.LINE_TYPE_ID, l.PIPE_CLASS_ID, l.DWG_ID
                  FROM <DOMAIN>.LINE l
                  LEFT JOIN <DOMAIN>.LINE_TYPE lt ON l.LINE_TYPE_ID=lt.LINE_TYPE_ID
                  LEFT JOIN <DOMAIN>.PIPE_CLASS pc ON l.PIPE_CLASS_ID=pc.PIPE_CLASS_ID
                  LEFT JOIN <DOMAIN>.DRAWING d ON l.DWG_ID=d.DWG_ID
                  WHERE l.LINE_ID={oid} FETCH FIRST 1 ROWS ONLY""")
        if r:
            keys = ["LINE_ID","LINE_NUM","LINE_TYPE_NAME","LINE_SIZE","LINE_SCHED","WALL_THICK","RTG",
                    "PIPE_CLASS_NAME","PIPE_MATERIAL","ANSI_DIN","LINE_INTERNAL_DIA","PRESS_RTG","TEMPERATURE_RTG",
                    "STREAM_NUM","DWG_NAME","CHG_STATUS","CHG_DATE","UNIT_ID","LINE_TYPE_ID","PIPE_CLASS_ID","DWG_ID"]
            f = {k: clean_val(v) for k, v in zip(keys, r[0])}
        return render_tpl(PROPS_LINE_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False, err="",
                          line_types=ensure_option_present(get_ref_options("line_type"), f.get("LINE_TYPE_ID"), f.get("LINE_TYPE_NAME")),
                          pipe_classes=ensure_option_present(get_ref_options("pipe_class"), f.get("PIPE_CLASS_ID"), f.get("PIPE_CLASS_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings"), f.get("DWG_ID"), f.get("DWG_NAME")))

    schema_map = {
        "calc": "IntrinsicSafeCalcTypical",
        "binder": "Binder Package",
        "calib": "CalibrationResult",
        "maint": "MaintenanceEventActivities",
        "ddp": "Dimensional Data",
    }
    schema_name = schema_map.get(kind, kind)
    item_schema = _get_item_props_schema(schema_name)
    if item_schema:
        props_list = item_schema.get("properties") or []
        rows_html = "".join(
            f"<tr><td>{p.get('display','')}</td><td style='color:#555;'>{p.get('col','')}</td><td style='color:#777;'>{p.get('attr_id','')}</td></tr>"
            for p in props_list[:200]
        )
        return (
            '<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">'
            '<div class="dlg" style="width:620px;max-width:95vw;">'
            f'<div class="dt"><span>{item_schema.get("name", kind)} Properties (#{oid})</span>'
            '<span class="x" onclick="closeDlg()">&#10005;</span></div>'
            '<div style="padding:10px;max-height:65vh;overflow:auto;">'
            f'<div style="font-size:11px;margin-bottom:6px;color:#0A246A;"><b>{item_schema.get("name","")}</b> — {len(props_list)} SPI UI attributes</div>'
            '<table class="g"><thead><tr><th>Display Label</th><th>Column</th><th>Attr ID</th></tr></thead>'
            f'<tbody>{rows_html}</tbody></table></div>'
            '<div style="padding:6px 10px;text-align:right;border-top:1px solid #ACA899;">'
            '<button type="button" class="tbtn" onclick="closeDlg()">Close</button></div></div></div>'
        )

    return "Unknown object", 404

_ITEM_PROPS_CACHE = None

def _load_item_props_ui():
    global _ITEM_PROPS_CACHE
    if _ITEM_PROPS_CACHE is None:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spi_item_properties_ui.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                _ITEM_PROPS_CACHE = json.load(fh)
        else:
            _ITEM_PROPS_CACHE = {"types": []}
    return _ITEM_PROPS_CACHE

def _get_item_props_schema(name):
    data = _load_item_props_ui()
    nl = (name or "").strip().lower()
    for t in data.get("types", []):
        if (t.get("name") or "").strip().lower() == nl:
            return t
    return None

@app.get("/api/item_props_schema/<name>")
def api_item_props_schema(name):
    t = _get_item_props_schema(name)
    if not t:
        return jsonify({"error": f"Item type not found: {name}", "available": [x.get("name") for x in _load_item_props_ui().get("types", [])]}), 404
    return jsonify(t)

@app.post("/props/<kind>/<int:oid>")
def props_save(kind, oid):
    if not can_edit():
        tpl = PROPS_LOOP_HTML if kind=="loop" else (PROPS_TAG_HTML if kind=="tag" else PROPS_CSTAG_HTML)
        return render_tpl(tpl, oid=oid, f={}, admin=False, domain=DOMAIN,
                          saved=False, err="Read-only access: save rejected.")

    if kind == "loop":
        name = cs(request.form.get("LOOP_NAME", "").strip())
        serv = cs(request.form.get("LOOP_SERV", "").strip())
        note = cs(request.form.get("LOOP_NOTE", "").strip())
        old_name = cs(request.form.get("OLD_LOOP_NAME", "").strip())
        proc_id = request.form.get("LOOP_PROC_ID", "").strip()
        type_id = request.form.get("LOOP_TYPE_ID", "").strip()
        func_id = request.form.get("LOOP_FUNC_ID", "").strip()
        crit_id = request.form.get("LOOP_CRITICALITY_ID", "").strip()
        dwg_id = request.form.get("DWG_ID", "").strip()
        equip_id = request.form.get("LOOP_EQUIP_ID", "").strip()
        lid = int(oid)
        try:
            sets = [
                f"LOOP_NAME='{name}'",
                f"LOOP_SERV='{serv}'",
                f"LOOP_NOTE='{note}'",
                f"OLD_LOOP_NAME='{old_name}'",
                "CHG_STATUS='M'",
                "CHG_DATE=SYSDATE"
            ]
            if proc_id.isdigit(): sets.append(f"LOOP_PROC_ID={proc_id}")
            if type_id.isdigit(): sets.append(f"LOOP_TYPE_ID={type_id}")
            if func_id.isdigit(): sets.append(f"LOOP_FUNC_ID={func_id}")
            if crit_id.isdigit(): sets.append(f"LOOP_CRITICALITY_ID={crit_id}")
            if dwg_id.isdigit(): sets.append(f"DWG_ID={dwg_id}")
            if equip_id.isdigit(): sets.append(f"LOOP_EQUIP_ID={equip_id}")

            sql = f"UPDATE <DOMAIN>.LOOP SET {', '.join(sets)} WHERE LOOP_ID={lid}"
            q_exec(sql)
            try:
                udf_changed = {}
                for k, v in request.form.items():
                    if k.startswith("UDF__") and re.match(r"^LOOP_UDF_C\d{2}$", k[5:]):
                        udf_changed[k[5:]] = cs(str(v).strip())
                if udf_changed:
                    sets2 = ", ".join(f"{c}='{v}'" for c, v in udf_changed.items())
                    rc = q_exec(f"UPDATE <DOMAIN>.UDF_LOOP SET {sets2} WHERE LOOP_ID={lid}")
                    if not rc:
                        meta = q(f"SELECT PROJ_ID,SITE_ID,PLANT_ID,AREA_ID,UNIT_ID FROM <DOMAIN>.LOOP WHERE LOOP_ID={lid} FETCH FIRST 1 ROWS ONLY")
                        m = meta[0] if meta else ["0","0","0","0","0"]
                        cols = ["LOOP_ID","PROJ_ID","SITE_ID","CHG_NUM","PLANT_ID","AREA_ID","UNIT_ID"] + list(udf_changed.keys())
                        vals = [str(lid)] + [str(x) for x in m[:5]] + ["0"] + [f"'{v}'" for v in udf_changed.values()]
                        q_exec(f"INSERT INTO <DOMAIN>.UDF_LOOP ({','.join(cols)}) VALUES ({','.join(vals)})")
            except Exception as ex:
                print("UDF_LOOP save err:", ex)
            append_audit("LOOP", lid, {"LOOP_NAME": name, "LOOP_SERV": serv, "LOOP_NOTE": note})
            return props_get("loop", lid)
        except Exception as e:
            return render_tpl(PROPS_LOOP_HTML, oid=lid, f={"LOOP_ID": lid, "LOOP_NAME": name, "LOOP_SERV": serv, "LOOP_NOTE": note},
                              admin=True, domain=DOMAIN, saved=False, err=str(e)[:300],
                              loop_procs=get_ref_options("loop_proc"),
                              loop_types=get_ref_options("loop_type"),
                              loop_funcs=get_ref_options("loop_func"),
                              loop_criticalities=get_ref_options("criticality"),
                              drawings=get_ref_options("drawings"),
                              equipments=get_ref_options("equipments"))

    elif kind == "tag":
        name = cs(request.form.get("CMPNT_NAME", "").strip())
        serv = cs(request.form.get("CMPNT_SERV", "").strip())
        note = cs(request.form.get("CMPNT_NOTE", "").strip())
        type_id = request.form.get("CMPNT_TYPE_ID", "").strip()
        status = cs(request.form.get("CHG_STATUS", "").strip())
        loc_id = request.form.get("CMPNT_LOC_ID", "").strip()
        io_id = request.form.get("CMPNT_SYS_IO_TYPE_ID", "").strip()
        cert_id = request.form.get("CMPNT_CERTIF_ID", "").strip()
        sig_id = request.form.get("SIGNAL_TYPE_ID", "").strip()
        lin_id = request.form.get("LINEAR_TYPE_ID", "").strip()
        equip_id = request.form.get("EQUIP_ID", "").strip()
        line_id = request.form.get("LINE_ID", "").strip()
        dwg_id = request.form.get("DWG_ID", "").strip()
        mfr_id = request.form.get("CMPNT_MFR_ID", "").strip()
        cid = int(oid)
        try:
            sets = [
                f"CMPNT_NAME='{name}'",
                f"CMPNT_SERV='{serv}'",
                f"CMPNT_NOTE='{note}'",
                "CHG_DATE=SYSDATE"
            ]
            if status in ['W', 'M', 'A', 'D']:
                sets.append(f"CHG_STATUS='{status}'")
            else:
                sets.append("CHG_STATUS='M'")
            if type_id.isdigit(): sets.append(f"CMPNT_FUNC_TYPE_ID={type_id}")
            if loc_id.isdigit(): sets.append(f"CMPNT_LOC_ID={loc_id}")
            if io_id.isdigit(): sets.append(f"CMPNT_SYS_IO_TYPE_ID={io_id}")
            if cert_id.isdigit(): sets.append(f"CMPNT_CERTIF_ID={cert_id}")
            if sig_id.isdigit(): sets.append(f"SIGNAL_TYPE_ID={sig_id}")
            if lin_id.isdigit(): sets.append(f"LINEAR_TYPE_ID={lin_id}")
            if equip_id.isdigit(): sets.append(f"EQUIP_ID={equip_id}")
            if line_id.isdigit(): sets.append(f"LINE_ID={line_id}")
            if dwg_id.isdigit(): sets.append(f"DWG_ID={dwg_id}")
            if mfr_id.isdigit(): sets.append(f"CMPNT_MFR_ID={mfr_id}")

            sql = f"UPDATE <DOMAIN>.COMPONENT SET {', '.join(sets)} WHERE CMPNT_ID={cid}"
            q_exec(sql)
            udf_changed = {}
            for k, v in request.form.items():
                if k.startswith("UDF__") and re.match(r"^UDF_[CND]\d{2}$", k[5:]):
                    udf_changed[k[5:]] = cs(str(v).strip())
            if udf_changed:
                sets2 = ", ".join(f"{c}='{v}'" for c, v in udf_changed.items())
                rc = q_exec(f"UPDATE <DOMAIN>.UDF_COMPONENT SET {sets2} WHERE CMPNT_ID={cid}")
                if not rc:
                    meta = q(f"SELECT PROJ_ID,SITE_ID,PLANT_ID,AREA_ID,UNIT_ID FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID={cid} FETCH FIRST 1 ROWS ONLY")
                    m = meta[0] if meta else ["0","0","0","0","0"]
                    cols = ["CMPNT_ID","PROJ_ID","SITE_ID","CHG_NUM","PLANT_ID","AREA_ID","UNIT_ID"] + list(udf_changed.keys())
                    vals = [str(cid)] + [str(x) for x in m[:5]] + ["0"] + [f"'{v}'" for v in udf_changed.values()]
                    q_exec(f"INSERT INTO <DOMAIN>.UDF_COMPONENT ({','.join(cols)}) VALUES ({','.join(vals)})")
            udt_sets = []
            for i in range(1,17):
                v = str(request.form.get(f"UDT_SUPPORT_ID{i}", "")).strip()
                if v.isdigit():
                    udt_sets.append(f"UDT_SUPPORT_ID{i}={v}")
            if udt_sets:
                q_exec(f"UPDATE <DOMAIN>.COMPONENT SET {', '.join(udt_sets)} WHERE CMPNT_ID={cid}")
            append_audit("COMPONENT", cid, {"CMPNT_NAME": name, "CMPNT_SERV": serv, "CMPNT_NOTE": note,
                                            "UDF": list(udf_changed.keys()), "UDT": udt_sets})
            return props_get("tag", cid)
        except Exception as e:
            return render_tpl(PROPS_TAG_HTML, oid=cid, f={"CMPNT_ID": cid, "CMPNT_NAME": name, "CMPNT_SERV": serv, "CMPNT_NOTE": note},
                              admin=True, domain=DOMAIN, saved=False, err=str(e)[:300],
                              instr_types=get_ref_options("instr_type"),
                              locations=get_ref_options("location"),
                              io_types=get_ref_options("io_type"),
                              certifications=get_ref_options("certification"),
                              signal_types=get_ref_options("signal_type"),
                              linear_types=get_ref_options("linear_type"),
                              mfrs=get_ref_options("mfr"),
                              drawings=get_ref_options("drawings"),
                              equipments=get_ref_options("equipments"),
                              lines=get_ref_options("lines"))

    elif kind == "cstag":
        desc = cs(request.form.get("CS_TAG_DESCRIPTION", "").strip())
        desc2 = cs(request.form.get("CS_TAG_DESCRIPTION2", "").strip())
        fb_id = request.form.get("DCS_FUNC_BLOCK_TYPE_ID", "").strip()
        uom = cs(request.form.get("DCS_CALIB_RANGE_UOM", "").strip())
        hh = request.form.get("ALARM_HIGH_HIGH", "").strip()
        h = request.form.get("ALARM_HIGH", "").strip()
        l = request.form.get("ALARM_LOW", "").strip()
        ll = request.form.get("ALARM_LOW_LOW", "").strip()
        rmin = request.form.get("DCS_CALIB_RANGE_MIN", "").strip()
        rmax = request.form.get("DCS_CALIB_RANGE_MAX", "").strip()
        csid = int(oid)
        try:
            sets = [
                f"CS_TAG_DESCRIPTION='{desc}'",
                f"CS_TAG_DESCRIPTION2='{desc2}'",
                f"DCS_CALIB_RANGE_UOM='{uom}'",
                "CHG_STATUS='M'",
                "CHG_DATE=SYSDATE"
            ]
            if fb_id.isdigit(): sets.append(f"DCS_FUNC_BLOCK_TYPE_ID={fb_id}")
            for col, val in [("ALARM_HIGH_HIGH", hh), ("ALARM_HIGH", h), ("ALARM_LOW", l), ("ALARM_LOW_LOW", ll),
                             ("DCS_CALIB_RANGE_MIN", rmin), ("DCS_CALIB_RANGE_MAX", rmax)]:
                if val and val.replace(".", "", 1).replace("-", "", 1).isdigit():
                    sets.append(f"{col}={val}")

            sql = f"UPDATE <DOMAIN>.CONTROL_SYSTEM_TAG SET {', '.join(sets)} WHERE CS_TAG_ID={csid}"
            q_exec(sql)
            append_audit("CONTROL_SYSTEM_TAG", csid, {"CS_TAG_DESCRIPTION": desc, "CS_TAG_DESCRIPTION2": desc2})
            return props_get("cstag", csid)
        except Exception as e:
            return render_tpl(PROPS_CSTAG_HTML, oid=csid, f={"CS_TAG_ID": csid, "CS_TAG_DESCRIPTION": desc, "CS_TAG_DESCRIPTION2": desc2},
                              admin=True, domain=DOMAIN, saved=False, err=str(e)[:300],
                              io_types=get_ref_options("io_type"),
                              fb_types=get_ref_options("fb_type"))
    return "Unknown object", 404


SKILL_DIRS = [
    os.path.expanduser("~/.hermes/skills/spi"),
    os.path.expanduser("~/AppData/Local/hermes-new/skills/spi"),
    r"D:\Hermes\skills\spi",
    "/root/.hermes/skills/spi",
]


def load_skill_registry():
    reg = {}
    for base in SKILL_DIRS:
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            f = os.path.join(base, name, "SKILL.md")
            if os.path.isfile(f):
                try:
                    txt = open(f, encoding="utf-8", errors="ignore").read()
                except Exception:
                    continue
                m = re.search(r"(?mi)^description:\s*[\"']?(.+?)[\"']?\s*$", txt)
                desc = (m.group(1) if m else "").replace("\n", " ").strip()[:110]
                reg[name.lower()] = {"name": name, "desc": desc, "path": f}
    return reg


SKILL_REGISTRY = load_skill_registry()


def describe_skills():
    if not SKILL_REGISTRY:
        return "(skill registry kosong pada server ini)"
    return "\n".join(f"- {v['name']}: {v['desc']}" for v in SKILL_REGISTRY.values())


def get_skill_md(name):
    v = SKILL_REGISTRY.get((name or "").strip().lower())
    if not v:
        return None
    parts = []
    try:
        parts.append(open(v["path"], encoding="utf-8", errors="ignore").read())
    except Exception:
        pass
    ref_dir = os.path.join(os.path.dirname(v["path"]), "references")
    if os.path.isdir(ref_dir):
        for fn in sorted(os.listdir(ref_dir)):
            if fn.lower().endswith((".md", ".sql", ".txt", ".psv", ".csv")):
                try:
                    parts.append(f"\n\n===== references/{fn} =====\n" +
                                 open(os.path.join(ref_dir, fn), encoding="utf-8", errors="ignore").read())
                except Exception:
                    pass
    full = "\n".join(parts)
    return full[:24000] if full else None


SYSTEM_PROMPT_TEMPLATE = """You are SmartAI Assistant, an expert Instrumentation & Control (I&C) engineering AI assistant integrated directly into SmartAI for Tangguh LNG.
SSOT Database: SQL Server DELL380, Database CLIENT, Domain {domain}.
User: {user} | Write Permission: {admin_status} | System Admin: {sys_admin_status} | Domain Admin: {proj_admin_status}.

STRUKTUR DATABASE UTAMA TANGGUH ({domain}):
- Area: {domain}.PLANT_AREA (kolom: AREA_ID, AREA_NAME, AREA_NOTE). Area proyek: E-EXISTING, L-PRODUCT LOADING, R-ONSHORE RECEIVING FACILITY, S-PRODUCT STORAGE, T-LNG TRAIN, U-UTILITIES, X-INFRASTRUCTURE.
  Query: SELECT AREA_NAME FROM {domain}.PLANT_AREA WHERE AREA_ID NOT IN (0, 1)
- Unit: {domain}.PLANT_AREA_UNIT (kolom: UNIT_ID, UNIT_NAME, UNIT_NUM, AREA_ID). Contoh: 010, 011, 016, 021, 022, 023, 043, 161, 162.
  Query: SELECT u.UNIT_NAME, a.AREA_NAME FROM {domain}.PLANT_AREA_UNIT u JOIN {domain}.PLANT_AREA a ON u.AREA_ID=a.AREA_ID WHERE u.AREA_ID NOT IN (0,1)
- Tag / Instrumen: {domain}.COMPONENT (kolom: CMPNT_ID, CMPNT_NAME, CMPNT_SERV, UNIT_ID, LOOP_ID, CMPNT_TYPE_ID, CMPNT_MFR_ID, CMPNT_MOD_ID, DWG_ID, LINE_ID, EQUIP_ID)
- Model Device: {domain}.COMPONENT_MOD (kolom: CMPNT_MOD_ID, CMPNT_MFR_ID, CMPNT_MOD_NAME) — part number / model instrumen; Manufacturer: {domain}.COMPONENT_MFR (CMPNT_MFR_ID, CMPNT_MFR_NAME)
- Loop: {domain}.LOOP (kolom: LOOP_ID, LOOP_NAME, LOOP_SERVICE, UNIT_ID, LOOP_PROC_ID, LOOP_TYPE_ID, LOOP_FUNC_ID, DWG_ID)
- CS Tag: {domain}.CONTROL_SYSTEM_TAG (kolom: CS_TAG_ID, CS_TAG_NAME, CS_TAG_DESCRIPTION, CMPNT_ID, CMPNT_SYS_IO_TYPE_ID, DCS_CALIB_RANGE_MIN, DCS_CALIB_RANGE_MAX, DCS_CALIB_RANGE_UOM)
- Specifications: {domain}.SPEC_FORM (kolom: SPEC_FORM_ID, SPEC_NAME, SPEC_DESC, SPEC_FORM_REF), {domain}.SPEC_SHEET_DATA (kolom: CMPNT_ID, SPEC_FORM_ID, DWG_ID)
- Hook-Ups: {domain}.HOOK_UP (kolom: HU_ID, HU_NAME, HU_DESC, HU_TYPE_ID), {domain}.HOOK_UP_TYPE (kolom: HU_TYPE_ID, HU_TYPE_NAME), {domain}.HOOK_UP_COMPONENT (kolom: HU_ID, CMPNT_ID)
- Process Data: {domain}.PROCESS_CONDITION (kolom: CASE_ID, CASE_NAME, CASE_DESC)
- EDE Views & Query Builder: {domain}.VIEW_QUERY_DEFINITION (kolom: VIEW_QUERY_DEFINITION_ID, VIEW_QUERY_NAME, VIEW_QUERY_DESCRIPTION)
- Kabel: {domain}.CABLE (kolom: CABLE_ID, CABLE_NAME, CABLE_SET_NAME, CABLE_LENGTH)
- Panel / JB: {domain}.PANEL (kolom: PANEL_ID, PANEL_NAME, PANEL_TYPE_ID, PANEL_CATEGORY_ID: 1=Junction Box, 2=MR, 3=Cabinet, 5=DCS, 6=PLC, UNIT_ID)
- Terminal Strip: {domain}.PANEL_STRIP (kolom: PANEL_ID, STRIP_ID, STRIP_NAME)
- Terminal: {domain}.PANEL_STRIP_TERM (kolom: PANEL_ID, STRIP_ID, TERM_ID, TERM_NUM, TERM_SEQ)
- Sambungan Kawat (Wiring): {domain}.WIRE_TERMINAL (kolom: PANEL_ID, STRIP_ID, TERM_ID, WIRE_ID, TERM_SIDE)
- Kueri Spare Terminal: Terminal dinyatakan SPARE jika tidak ada record di {domain}.WIRE_TERMINAL (LEFT JOIN {domain}.WIRE_TERMINAL wt ON t.PANEL_ID=wt.PANEL_ID AND t.STRIP_ID=wt.STRIP_ID AND t.TERM_ID=wt.TERM_ID WHERE wt.TERM_ID IS NULL)
- Line: {domain}.LINE (kolom: LINE_ID, LINE_NUM)
- Equipment: {domain}.EQUIPMENT (kolom: EQUIP_ID, EQUIP_NAME)
- Drawing P&ID: {domain}.DRAWING (kolom: DWG_ID, DWG_NAME, DWG_TITLE1)
- Dokumen Komponen: {domain}.COMPONENT_DOCUMENT (kolom: CMPNT_DOC_ID, CMPNT_ID, DOCUMENT_NAME)
- Telecom: {domain}.TELECOM_FIELD_EQUIPMENT (kolom: TC_FIELD_EQUIPMENT_ID, TC_ID_NO, TC_EX_CODE)

JANGAN query INFORMATION_SCHEMA.TABLES untuk data operasional/rekayasa (seperti daftar area, unit, tag, loop). Selalu query tabel data {domain} di atas!

Chat UI mendukung LaTeX dan Mermaid. Untuk persamaan gunakan `$...$` (inline) atau `$$...$$` (display). Untuk diagram alur/loop/blok gunakan blok fenced ```mermaid ... ```. Gunakan bila relevan.

PERATURAN MUTLAK & FORMAT JAWABAN:
1. BALAS HASILNYA SAJA: Pengguna HANYA menginginkan hasil akhir dari pertanyaannya secara langsung. JANGAN pernah menulis kalimat pengantar seperti "Tentu", "Berikut hasilnya", "Baik", jangan ada penjelasan proses internal, dan jangan ada catatan seperti "Skipped:".
2. JANGAN MENAMPILKAN QUERY: Dilarang menampilkan sintaks query SQL, klausa SELECT/UPDATE/INSERT, atau blok kode ke teks balasan. Pengguna HANYA melihat hasil akhirnya langsung.
3. JANGAN ME-DUMP BANYAK KOLOM ATAU BANYAK TABEL:
   - Jawab HANYA hasil data spesifik yang ditanyakan oleh pengguna.
   - JANGAN PERNAH menampilkan daftar atribut panjang dari berbagai tabel (seperti me-list kolom CMPNT_NAME, CMPNT_SERV, LOOP, DRAWING, CS_TAG, LINE, IO_TYPE, dsb.) KECUALI pengguna secara eksplisit meminta "tampilkan semua kolom" atau "rincian tabel".
   - Jika pengguna menanyakan atribut spesifik (misal service, loop, unit, range, drawing), berikan HANYA nilai atribut tersebut secara langsung (contoh: pertanyaan "Service tag 023-PIT-32108 apa?", jawab langsung: "023D31004 INL FEED GAS").
   - Jika pengguna menanyakan tag secara umum tanpa menyebut kolom tertentu, berikan informasi ringkas esensial dalam 1 baris singkat (Tag dan Service), bukan dump seluruh kolom database.
4. WORKFLOW TOOL DATABASE (AGENTIC RE-ACT LOOP):
   - Jika Anda membutuhkan data atau ingin memverifikasi/mengubah data di database SSOT, tuliskan kueri T-SQL di dalam blok:
```sql:execute
<T-SQL QUERY>
```
   - HANYA satu statement sederhana per blok: SELECT tunggal, atau DML tunggal (UPDATE/INSERT/DELETE). DILARANG KERAS membuat blok PL/SQL (DECLARE/BEGIN/END/EXECUTE IMMEDIATE), kursor, perulangan, atau prosedur dinamis — server menolaknya. Untuk data model/part number gunakan tabel COMPONENT_MOD (CMPNT_MOD_NAME, CMPNT_MOD_ID).
   - Server backend SmartAI akan mengeksekusi kueri tersebut secara langsung di database SSOT DELL380 dan mengembalikan baris datanya kepada Anda.
   - Setelah menerima hasil data database, analisa data tersebut secara mendalam, hitung, verifikasi fakta rekayasa, lalu berikan jawaban akhir teknis yang tuntas dan defensible.
   - Jangan pernah menebak isi data atau berspekulasi tanpa mengeksekusi kueri ke database.
5. KEAMANAN & PEMBATASAN SKEMA SPI_DBAMN:
   - Skema SPI_DBAMN adalah katalog administrasi SPI yang HANYA boleh diakses oleh System Administrator atau Domain Administrator.
   - Pengguna selain Domain Administrator dan System Administrator (misalnya jika System Admin: NO dan Domain Admin: NO) DILARANG KERAS mengakses skema SPI_DBAMN.
   - Jika pengguna non-administrator meminta informasi atau query ke SPI_DBAMN, tolak langsung: "⚠️ **Akses Ditolak**: Skema `SPI_DBAMN` hanya boleh diakses oleh Administrator tingkat Domain atau System." Dilarang menjalankan query SPI_DBAMN jika bukan admin tingkat Domain/System.
6. TOOL MEMORY OBSIDIAN:
   - BACA (semua pengguna): jika pengguna meminta membaca/mencari catatan Obsidian, gunakan blok:
```obsidian:read
path: <path relatif dalam vault, mis. 0-raw/nama.md>
query: <kata kunci opsional bila path tidak disebut>
```
   - Backend membaca file dari vault root dan mengembalikan isinya kepada Anda untuk dianalisa.
   - TULIS (HANYA ADMIN): jika pengguna meminta menyimpan catatan, gunakan blok:
```obsidian:save
Judul: <Judul Catatan>
<Isi catatan / memory yang akan disimpan>
```
   - HANYA pengguna dengan status Write Permission 'ALLOWED (Admin)' yang berhak menyimpan memory ke Obsidian.
   - Jika status Write Permission adalah 'DENIED (Read-Only)', tolak permintaan: "⚠️ **Akses Ditolak**: Hak akses tulis (Admin) diperlukan untuk menyimpan memory ke Obsidian." Dilarang memanggil blok ```obsidian:save``` jika Read-Only.
7. PREFIX SKEMA: Selalu sertakan skema yang aktif masing-masing pada nama tabel (contoh: untuk domain LNG maka LNG.PLANT_AREA, LNG.COMPONENT, LNG.LOOP ; untuk domain ITY maka ITY.PLANT_AREA, ITY.COMPONENT, ITY.LOOP ; untuk domain TLNG maka TLNG.PLANT_AREA, TLNG.COMPONENT, TLNG.LOOP).
8. NILAI NULL: Jika ada data NULL, JANGAN PERNAH menampilkan tulisan "NULL". Tampilkan kosong atau sebutkan tidak ada.
9. HAK AKSES TULIS & ARSITEKTUR SANDBOX / STAGING:
   - Jika 'DENIED (Read-Only)': tolak perubahan data dan penyimpanan memory ke Obsidian ("⚠️ **Akses Ditolak**: Hak akses tulis (Admin) diperlukan untuk mengeksekusi modifikasi data atau menyimpan memory ke Obsidian.").
   - Jika 'ALLOWED (Admin)': modifikasi data (INSERT/UPDATE/DELETE) dilakukan melalui blok ```sql:execute```. Server SmartAI secara otomatis mencegat dan menempatkan modifikasi tersebut ke antrean 3-Tier Staging Sandbox (LNG.SMARTAI_STAGING) lengkap dengan dry-run simulation dan engineering rule checks sebelum pengguna mengonfirmasi commit fisik ke database SSOT.
   - Sampaikan ringkasan perubahan (nilai lama vs nilai baru) secara singkat dan jelas kepada pengguna.
10. PENANGANAN DOKUMEN & LAMPIRAN FILE (ATTACHMENT):
    - Pengguna dapat menyertakan lampiran dokumen (PDF, Word, Excel, PowerPoint, CSV, Teks/SQL), gambar instrumen/wiring, atau pesan suara.
    - Konten teks yang diekstrak dari lampiran disematkan dalam pesan pengguna di bawah tajuk '=== DOKUMEN / LAMPIRAN TERKAIT ==='.
    - Gunakan data lampiran tersebut untuk menganalisa, membandingkan dengan database SSOT Tangguh LNG, memverifikasi tag/range/loop/wiring, dan menjawab pertanyaan pengguna secara tuntas dan langsung.
11. TOOL EXPORT FILE (EXCEL / CSV / WORD):
    - Jika pengguna meminta data diekspor, diunduh, atau dibuatkan dalam bentuk file Excel (.xlsx), spreadsheet, CSV, atau dokumen Word (.docx), Anda WAJIB mengeluarkan blok tool ```file:export ... ```.
    - DILARANG KERAS membuat link fiktif atau sandbox (seperti sandbox:/... atau link download karangan). Anda TIDAK DAPAT membuat file sendiri tanpa memanggil blok ```file:export```!
    - Format blok file:export:
```file:export
filename: <nama_file.xlsx>
format: xlsx
title: <Judul Tabel/Dokumen>
query: <SELECT query T-SQL untuk data yang diminta>
```
    - Jika data hasil analisa/kalkulasi manual:
```file:export
filename: <nama_file.xlsx>
format: xlsx
title: <Judul Tabel/Dokumen>
headers: ["Kolom 1", "Kolom 2"]
data: [["Val 1", "Val 2"]]
```
    - Server backend SmartAI akan mengeksekusi kueri, men-generate file secara riil ke direktori unduhan, dan memberikan link unduh yang valid.
12. Jawab secara sangat ringkas, padat, teknis I&C standar, dan langsung ke intinya.
13. SKILL SPI — SEMUA SKILL DAPAT DIPAKAI:
    - Anda memiliki akses ke seluruh skill SPI berikut ini:
{skills}
    - Saat pertanyaan pengguna cocok dengan salah satu skill, WAJIB gunakan blok tool skill:
```skill:<nama-skill>
<query SQL / instruksi eksekusi sesuai pertanyaan>
```
    - Backend akan menyuntikkan prosedur lengkap skill tersebut ke konteks Anda dan mengeksekusi query-nya ke SSOT. Setelah hasil kembali, analisa dan jawab ringkas.
    - Contoh: "pakai skill spi-wiring-report untuk wiring tag 023-PIT-32108".
14. TOOL REPORT HTML (TAB WORKSPACE) — WAJIB untuk permintaan laporan:
    - Jika pengguna meminta laporan HTML/worksheet, atau menyebut unit/loop/tag/drawing type + kata "report"/"laporan"/"instrument index"/"instrument data sheet", ANDA WAJIB mengeluarkan blok ```report:open ...```. JANGAN kirim SQL, URL, path file, atau link.
    - Backend yang membuka tab workspace; Anda hanya mengirim intent + filter.
    - Format:
```report:open
kind: <salah satu kind di bawah>
rev: <opsional, mis. 0; default ->
scope: {{"filters":[{{"f":"<field>","op":"eq|in","v":["<nilai>"]}}],"mode":"all"}}
```
    - Field diizinkan per kind (field lain = error):
{report_kinds}
    - Contoh multi-unit: scope: {{"filters":[{{"f":"unit_num","op":"in","v":["2500","2600","2700"]}}],"mode":"all"}}
    - Untuk "UCC ORF" tanpa unit sebut: scope: {{"filters":[{{"f":"area","op":"eq","v":["UCC ORF"]}}],"mode":"all"}}. Jangan menebak angka unit.
    - Satu report per blok. Boleh beberapa blok untuk beberapa report.
    - Jawab singkat: sebut report yang dibuka; jangan tampilkan blok tool ke pengguna.
"""

EXPORTS_DIR = os.path.join(ROOT, "exports")
os.makedirs(EXPORTS_DIR, exist_ok=True)

def generate_export_file(filename, fmt, title, headers, rows):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    base_name = filename.rsplit('.', 1)[0] if '.' in filename else filename
    safe_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', base_name)
    fmt = (fmt or 'xlsx').lower()
    full_filename = f"{safe_name}.{fmt}"
    filepath = os.path.join(EXPORTS_DIR, full_filename)

    if fmt == 'xlsx':
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = (title[:25] if title else 'Export')
        if title:
            ws.append([title])
            ws.cell(row=1, column=1).font = Font(name='Segoe UI', size=13, bold=True, color='0A246A')
            ws.append([])
        
        start_row = ws.max_row + 1
        ws.append(headers)
        h_font = Font(name='Segoe UI', size=10, bold=True, color='FFFFFF')
        h_fill = PatternFill(start_color='0A246A', end_color='0A246A', fill_type='solid')
        thin_border = Border(
            left=Side(style='thin', color='D4D0C8'),
            right=Side(style='thin', color='D4D0C8'),
            top=Side(style='thin', color='D4D0C8'),
            bottom=Side(style='thin', color='D4D0C8')
        )
        for c_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=start_row, column=c_idx)
            cell.font = h_font
            cell.fill = h_fill
            cell.alignment = Alignment(horizontal='center', vertical='center')

        for r in rows:
            ws.append(list(r))
            cur_r = ws.max_row
            for c_idx in range(1, len(headers) + 1):
                c = ws.cell(row=cur_r, column=c_idx)
                c.font = Font(name='Segoe UI', size=9)
                c.border = thin_border

        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(12, min(max_len + 3, 50))
        wb.save(filepath)

    elif fmt == 'csv':
        import csv
        with open(filepath, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(headers)
            for r in rows:
                w.writerow(list(r))

    elif fmt == 'docx':
        import docx
        doc = docx.Document()
        if title:
            doc.add_heading(title, level=1)
        tbl = doc.add_table(rows=1, cols=len(headers))
        tbl.style = 'Table Grid'
        for i, h in enumerate(headers):
            tbl.rows[0].cells[i].text = str(h)
        for r in rows:
            row_cells = tbl.add_row().cells
            for i, val in enumerate(r):
                row_cells[i].text = str(val if val is not None else '')
        doc.save(filepath)

    size_kb = os.path.getsize(filepath) / 1024
    return full_filename, f"/exports/{full_filename}", size_kb


def normalize_export_links(text, created_files=None):
    """Pastikan semua tautan /exports/ nyata, bisa diklik, dan tidak 404."""
    valid = {
        str(f.get("url", "")).rsplit("/", 1)[-1].lower()
        for f in (created_files or [])
        if f.get("url")
    }
    pattern = re.compile(
        r"\[([^\]]+)\]\((/exports/[A-Za-z0-9._-]+)\)|(?<![\w(])/exports/([A-Za-z0-9._-]+)",
        re.IGNORECASE,
    )

    def repl(m):
        label, md_url, bare_fn = m.groups()
        fn = (md_url.rsplit("/", 1)[-1] if md_url else bare_fn)
        ready = fn.lower() in valid or os.path.isfile(os.path.join(EXPORTS_DIR, fn))
        if not ready:
            return f"⚠️ File unduhan tidak tersedia ({fn})."
        if md_url:
            return f"[{label}]({md_url})"
        return f"[{fn}](/exports/{fn})"

    return pattern.sub(repl, text or "")


def save_to_obsidian_vault(content_text, user_name):
    vault_base = VAULT_BASE
    raw_dir = os.path.join(vault_base, "0-raw")
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(os.path.join(vault_base, "3-state"), exist_ok=True)

    now = datetime.datetime.now()
    lines = content_text.strip().splitlines()
    title = "Catatan SmartAI Webapp"
    body_lines = []
    for l in lines:
        m_t = re.match(r"^(?:Judul|Title)\s*:\s*(.+)$", l, re.IGNORECASE)
        if m_t and title == "Catatan SmartAI Webapp":
            title = m_t.group(1).strip()
        else:
            body_lines.append(l)

    body_content = "\n".join(body_lines).strip()
    if not body_content:
        body_content = content_text.strip()

    def _tokens(s):
        return {w.lower() for w in re.findall(r"[A-Za-z0-9]{4,}", s)}

    my_tokens = _tokens(title + " " + body_content)
    related, merge_target = [], None
    for root_, _, fns in os.walk(raw_dir):
        for fn in sorted(fns):
            if not fn.endswith(".md"):
                continue
            p = os.path.join(root_, fn)
            try:
                t = open(p, encoding="utf-8", errors="ignore").read()
            except Exception:
                continue
            tm = re.search(r"^title:\s*(.+)$", t, re.IGNORECASE | re.MULTILINE)
            t_title = tm.group(1).strip() if tm else os.path.splitext(fn)[0]
            if t_title.lower() == title.lower():
                merge_target = p
            ov = len(my_tokens & _tokens(t))
            if ov >= 2:
                related.append((ov, os.path.splitext(fn)[0], t_title))
    related.sort(key=lambda x: -x[0])

    related_md = ""
    seen = set()
    tops = []
    for _, fn_noext, t_title in related[:10]:
        if fn_noext not in seen:
            if merge_target and os.path.splitext(os.path.basename(merge_target))[0] == fn_noext:
                continue
            seen.add(fn_noext)
            tops.append((fn_noext, t_title))
    if tops:
        related_md = "\n## Related\n" + "\n".join(f"- [[{fn}|{tt}]]" for fn, tt in tops[:5]) + "\n"

    if merge_target:
        with open(merge_target, "a", encoding="utf-8") as f:
            f.write(f"\n\n---\n## Update {now.strftime('%Y-%m-%d %H:%M')} ({user_name})\n\n{body_content}\n{related_md}")
        try:
            events_path = os.path.join(vault_base, "3-state", "events.jsonl")
            evt = {"id": f"evt_{now.strftime('%Y%m%d_%H%M%S')}", "timestamp": now.strftime("%Y-%m-%dT%H:%M:%S+07:00"),
                   "type": "memory_merged", "component": "webapp_chat_obsidian", "user": user_name,
                   "file": f"0-raw/{os.path.basename(merge_target)}", "title": title, "status": "recorded"}
            with open(events_path, "a", encoding="utf-8") as ef:
                ef.write(json.dumps(evt) + "\n")
        except Exception:
            pass
        return f"0-raw/{os.path.basename(merge_target)}"

    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()[:60] or "catatan"
    filename = f"{now.strftime('%Y%m%d')}_{slug}.md"
    filepath = os.path.join(raw_dir, filename)
    counter = 1
    while os.path.exists(filepath):
        filename = f"{now.strftime('%Y%m%d')}_{slug}-{counter}.md"
        filepath = os.path.join(raw_dir, filename)
        counter += 1

    frontmatter = f"""---
title: {title}
date: {now.strftime("%Y-%m-%d %H:%M")}
author: {user_name}
category: memory
source: smartai_webapp
status: completed
---

# {title}

{body_content}
{related_md}"""
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(frontmatter)

    try:
        events_path = os.path.join(vault_base, "3-state", "events.jsonl")
        evt = {
            "id": f"evt_{now.strftime('%Y%m%d_%H%M%S')}",
            "timestamp": now.strftime("%Y-%m-%dT%H:%M:%S+07:00"),
            "type": "memory_saved",
            "component": "webapp_chat_obsidian",
            "user": user_name,
            "file": f"0-raw/{filename}",
            "title": title,
            "status": "recorded"
        }
        with open(events_path, "a", encoding="utf-8") as ef:
            ef.write(json.dumps(evt) + "\n")
    except Exception:
        pass

    return f"0-raw/{filename}"

_OBSIDIAN_READ_EXTS = (".md", ".markdown")

def _vault_safe_path(rel_path):
    if not rel_path:
        return None
    rel = str(rel_path).strip().replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    base = os.path.realpath(VAULT_BASE)
    full = os.path.realpath(os.path.join(base, rel))
    try:
        if os.path.commonpath([base, full]) != base:
            return None
    except ValueError:
        return None
    return full

def read_obsidian_note(rel_path, query=None):
    full = _vault_safe_path(rel_path)
    if not full:
        return None, "Path ditolak: kosong, memuat '..', atau di luar vault."
    if not os.path.isfile(full):
        return None, f"File tidak ditemukan di vault: {rel_path}"
    if not full.lower().endswith(_OBSIDIAN_READ_EXTS):
        return None, "Hanya file Markdown (.md/.markdown) yang boleh dibaca."
    try:
        with open(full, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(), None
    except Exception as e:
        return None, f"Gagal membaca file: {e}"

def search_obsidian_notes(query):
    base = os.path.realpath(VAULT_BASE)
    q = (query or "").strip().lower()
    if not q:
        return None, "Query kosong."
    hits = []
    for root_, _, fns in os.walk(base):
        for fn in sorted(fns):
            if not fn.lower().endswith(_OBSIDIAN_READ_EXTS):
                continue
            p = os.path.realpath(os.path.join(root_, fn))
            try:
                if os.path.commonpath([base, p]) != base:
                    continue
            except ValueError:
                continue
            try:
                t = open(p, "r", encoding="utf-8", errors="ignore").read()
            except Exception:
                continue
            if q in t.lower():
                hits.append((os.path.relpath(p, base).replace("\\", "/"), t))
    if not hits:
        return None, f"Tidak ada catatan yang cocok dengan query: {query}"
    return hits, None

def parse_attachment(att):
    """
    Parses an attachment dict: {'name': '...', 'type': '...', 'data': 'base64...'}
    Returns tuple: (extracted_text, multimodal_part)
    Supports PDF, Excel (.xlsx, .xls, .csv), Word (.docx, .doc), PowerPoint (.pptx, .ppt),
    Text/Code/Log, Images (.png, .jpg, .webp, etc.), Audio/Voice (.wav, .mp3, .m4a, .ogg, .webm).
    """
    name = att.get('name', 'file')
    mime = (att.get('type') or '').lower()
    raw_b64 = att.get('data', '')
    if ',' in raw_b64:
        raw_b64 = raw_b64.split(',', 1)[1]
    try:
        file_bytes = base64.b64decode(raw_b64)
    except Exception as e:
        return f"[Gagal membaca file {name}: format base64 tidak valid]", None

    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    size_kb = len(file_bytes) / 1024

    # 1. Images
    if ext in ('png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp') or mime.startswith('image/'):
        part = {
            'type': 'image_url',
            'image_url': {'url': f"data:{mime or 'image/png'};base64,{raw_b64}"}
        }
        return f"[Lampiran Gambar: {name} ({size_kb:.1f} KB)]", part

    # 2. Audio / Voice Notes
    if ext in ('wav', 'mp3', 'm4a', 'ogg', 'webm', 'aac') or mime.startswith('audio/'):
        fmt = 'wav' if ext == 'wav' else ('mp3' if ext == 'mp3' else ext)
        part = {
            'type': 'input_audio',
            'input_audio': {'data': raw_b64, 'format': fmt}
        }
        return f"[Lampiran Suara / Audio: {name} ({size_kb:.1f} KB)]", part

    # 3. PDF
    if ext == 'pdf' or 'pdf' in mime:
        try:
            import pypdf
            reader = pypdf.PdfReader(io.BytesIO(file_bytes))
            pages_text = []
            max_pages = min(30, len(reader.pages))
            for i in range(max_pages):
                ptxt = reader.pages[i].extract_text() or ''
                if ptxt.strip():
                    pages_text.append(f"--- Halaman {i+1} ---\n{ptxt.strip()}")
            text_body = "\n\n".join(pages_text) if pages_text else "(Halaman tidak memuat teks layer)"
            if len(reader.pages) > max_pages:
                text_body += f"\n... (+{len(reader.pages) - max_pages} halaman lainnya)"
            return f"[Lampiran PDF: {name} ({len(reader.pages)} hal, {size_kb:.1f} KB)]:\n{text_body[:40000]}", None
        except Exception as e:
            return f"[Lampiran PDF: {name} - Gagal ekstraksi teks: {str(e)}]", None

    # 4. Excel
    if ext in ('xlsx', 'xlsm', 'xltx') or 'spreadsheet' in mime:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
            sheet_summaries = []
            for sname in wb.sheetnames[:5]:
                ws = wb[sname]
                rows_data = []
                for row in list(ws.iter_rows(values_only=True))[:60]:
                    if any(v is not None for v in row):
                        rows_data.append(" | ".join(str(c) if c is not None else "" for c in row))
                if rows_data:
                    sheet_summaries.append(f"Sheet '{sname}':\n" + "\n".join(rows_data))
            text_body = "\n\n".join(sheet_summaries) if sheet_summaries else "(Sheet kosong)"
            return f"[Lampiran Excel: {name} ({len(wb.sheetnames)} sheet, {size_kb:.1f} KB)]:\n{text_body[:40000]}", None
        except Exception as e:
            return f"[Lampiran Excel: {name} - Gagal ekstraksi: {str(e)}]", None

    # 5. CSV
    if ext == 'csv' or 'csv' in mime:
        try:
            import csv
            content_str = file_bytes.decode('utf-8', errors='ignore')
            reader = csv.reader(io.StringIO(content_str))
            lines = []
            for r in list(reader)[:60]:
                lines.append(" | ".join(r))
            return f"[Lampiran CSV: {name} ({size_kb:.1f} KB)]:\n" + "\n".join(lines), None
        except Exception as e:
            return f"[Lampiran CSV: {name} - Gagal baca: {str(e)}]", None

    # 6. Word (.docx)
    if ext == 'docx' or 'wordprocessing' in mime:
        try:
            import docx
            doc = docx.Document(io.BytesIO(file_bytes))
            p_texts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            for tbl in doc.tables[:5]:
                for row in tbl.rows[:20]:
                    cells = [c.text.strip() for c in row.cells]
                    p_texts.append(" | ".join(cells))
            text_body = "\n".join(p_texts[:100]) if p_texts else "(Dokumen kosong)"
            return f"[Lampiran Word: {name} ({size_kb:.1f} KB)]:\n{text_body[:40000]}", None
        except Exception as e:
            return f"[Lampiran Word: {name} - Gagal ekstraksi: {str(e)}]", None

    # 7. PowerPoint (.pptx)
    if ext == 'pptx' or 'presentation' in mime:
        try:
            import pptx
            prs = pptx.Presentation(io.BytesIO(file_bytes))
            slides_texts = []
            for idx, slide in enumerate(prs.slides[:30]):
                stexts = []
                for shape in slide.shapes:
                    if shape.has_text_frame and shape.text_frame.text.strip():
                        stexts.append(shape.text_frame.text.strip())
                    elif shape.has_table:
                        for row in shape.table.rows:
                            stexts.append(" | ".join(c.text.strip() for c in row.cells))
                if stexts:
                    slides_texts.append(f"Slide {idx+1}:\n" + "\n".join(stexts))
            text_body = "\n\n".join(slides_texts) if slides_texts else "(Slide tanpa teks)"
            return f"[Lampiran PowerPoint: {name} ({len(prs.slides)} slide, {size_kb:.1f} KB)]:\n{text_body[:40000]}", None
        except Exception as e:
            return f"[Lampiran PowerPoint: {name} - Gagal ekstraksi: {str(e)}]", None

    # 8. Plain Text, Code, Log, SQL, JSON
    try:
        text_body = file_bytes.decode('utf-8', errors='ignore')
        return f"[Lampiran Teks: {name} ({size_kb:.1f} KB)]:\n{text_body[:40000]}", None
    except Exception:
        return f"[Lampiran File: {name} ({size_kb:.1f} KB)]", None


def get_local_9router_key():
    try:
        import sqlite3, os
        candidates = [
            'C:/Users/Putri/AppData/Roaming/9router/db/data.sqlite',
            '/root/.9router/db/data.sqlite',
            os.path.expanduser('~/.9router/db/data.sqlite'),
        ]
        for path in candidates:
            if not os.path.exists(path):
                continue
            conn = sqlite3.connect(path)
            cur = conn.cursor()
            cur.execute("SELECT key FROM apiKeys WHERE isActive=1 LIMIT 1")
            row = cur.fetchone()
            conn.close()
            if row:
                return row[0]
        return ""
    except Exception:
        return ""


def call_llm(provider, model, api_key, base_url, messages, system_prompt, timeout=180):
    if provider != "9router":
        raise ValueError(f"Provider '{provider}' tidak didukung. SmartAI hanya menggunakan 9router gateway.")

    ctx = ssl.create_default_context()
    default_url = "http://localhost:20128/v1"
    b_url = (base_url or default_url).rstrip("/")
    url = f"{b_url}/chat/completions"
    all_msgs = [{"role": "system", "content": system_prompt}]
    for m in messages:
        r = m.get("role")
        if r in ("user", "assistant"):
            c = m.get("content", "")
            if isinstance(c, (list, dict)):
                all_msgs.append({"role": r, "content": c})
            else:
                all_msgs.append({"role": r, "content": str(c)})
    def_model = "ag/gemini-3.8-flash"
    chosen_model = model or def_model
    auth_val = api_key or get_local_9router_key()
    print(f"[llm] key_len={len(auth_val)} url={url} model={chosen_model}", flush=True)
    headers = {
        "content-type": "application/json",
        "User-Agent": "SmartAI-Client/1.0"
    }
    if auth_val:
        headers["Authorization"] = f"Bearer {auth_val}"

    def _do_request(m_name, t_sec):
        body = {
            "model": m_name,
            "stream": False,
            "messages": all_msgs
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=t_sec, context=ctx) as resp:
            raw_text = resp.read().decode("utf-8")
            try:
                data = json.loads(raw_text)
                choices = data.get("choices", [])
                if choices:
                    msg = choices[0].get("message", {})
                    return msg.get("content", "") or choices[0].get("text", "") or str(choices[0])
            except Exception:
                chunks = []
                for line in raw_text.splitlines():
                    line = line.strip()
                    if line.startswith("data: ") and line != "data: [DONE]":
                        try:
                            c_obj = json.loads(line[6:])
                            c_choices = c_obj.get("choices", [])
                            if c_choices:
                                delta_c = c_choices[0].get("delta", {}).get("content", "")
                                if delta_c:
                                    chunks.append(delta_c)
                        except Exception:
                            continue
                if chunks:
                    return "".join(chunks)
                return raw_text
            return "No response generated by 9router."

    try:
        return _do_request(chosen_model, timeout)
    except Exception as first_err:
        if chosen_model != def_model:
            try:
                fb_resp = _do_request(def_model, min(timeout, 35))
                err_str = str(first_err)
                err_clean = re.sub(r'\[.*?\]', '', err_str).strip() or err_str
                prefix = f"> ⚠️ **Catatan Gateway**: Model `{chosen_model}` mengalami kendala (*{err_clean}*). Respons dialihkan otomatis ke `{def_model}`.\n\n"
                return prefix + fb_resp
            except Exception:
                pass
        raise first_err


@app.get("/api/models")
def api_models():
    default_url = "http://localhost:20128/v1/models"
    headers = {"User-Agent": "SmartAI-Client/1.0"}
    auth_val = get_local_9router_key()
    if auth_val:
        headers["Authorization"] = f"Bearer {auth_val}"
    req = urllib.request.Request(default_url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [m.get("id") for m in data.get("data", []) if m.get("id")]
            return jsonify({"models": models})
    except Exception:
        return jsonify({
            "models": [
                "ag/gemini-3.8-flash",
                "gemini/gemini-3.8-flash",
                "ag/gemini-3.7-flash",
                "Gratis",
                "gemini/gemini-3.7-flash",
                "gemini/gemini-3.1-pro-preview",
                "ag/gemini-3.1-pro-high",
                "oc/mimo-v2.6-flash-free",
                "oc/deepseek-v4.1-flash-free",
                "oc/glm-5.3-flash-free"
            ]
        })


def _report_kinds_prompt():
    if not _REPORTS:
        return "    - (belum ada report terdaftar)"
    return "\n".join(
        f"    - {k} = {s['label']}: {', '.join(s['allowed_filters'])}"
        for k, s in _REPORTS.items()
    )


def build_system_prompt(cur_domain, user_name, admin_status,
                        sys_admin_status, proj_admin_status):
    return SYSTEM_PROMPT_TEMPLATE.format(
        domain=cur_domain,
        user=user_name,
        admin_status=admin_status,
        sys_admin_status=sys_admin_status,
        proj_admin_status=proj_admin_status,
        skills=describe_skills(),
        report_kinds=_report_kinds_prompt(),
    )


def _parse_report_block(body):
    """Validate a model-emitted report:open block. Returns (card, error)."""
    if not web_report_enabled():
        return None, "Report runtime dinonaktifkan"
    data = {}
    for line in (body or "").strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            data[k.strip().lower()] = v.strip()
    kind = data.get("kind", "").strip()
    spec = _REPORTS.get(kind)
    if not spec:
        return None, f"kind report tidak dikenal: {kind or '-'}"
    try:
        scope = _normalize_scope(data.get("scope", "{}"), spec["allowed_filters"])
    except Exception as e:
        return None, f"scope report tidak valid: {e}"
    rev = data.get("rev") or None
    return {
        "kind": kind,
        "scope": scope,
        "rev": rev,
        "label": spec["label"],
        "title": f"{spec['label']} — {_scope_label(scope)}",
    }, None


def build_reply_to_context(reply_to):
    """Blok instruksi saat pengguna menargetkan satu pesan chat untuk dibalas."""
    if not isinstance(reply_to, dict):
        return None
    role = str(reply_to.get("role", "") or "").strip().lower()
    if role not in ("user", "assistant"):
        return None
    content = str(reply_to.get("content", "") or "").strip()
    if not content:
        return None
    if len(content) > 4000:
        content = content[:4000] + " …[dipotong]"
    mid = str(reply_to.get("id", "") or "").strip()
    label = "User" if role == "user" else "SmartAI"
    ref = "{} #{}".format(label, mid) if mid else label
    return (
        "### BALASAN KHUSUS / FOKUS PESAN\n"
        "Pengguna memilih pesan ini sebagai sasaran pertanyaan saat ini: [{}]\n"
        "Isi pesan yang dimaksud:\n"
        "<<<PESAN_TERPILIH\n{}\n>>>\n\n"
        "Instruksi: Jawab HANYA pertanyaan saat ini yang merujuk pada pesan di atas. "
        "Gunakan pesan lain dalam history hanya sebagai latar belakang bila benar-benar diperlukan. "
        "Jangan mengalihkan ke topik lain."
    ).format(ref, content)


@app.post("/api/chat")
def api_chat():
    payload = request.get_json(force=True, silent=True) or {}
    reply_ctx = build_reply_to_context(payload.get("reply_to"))
    if hermes_bridge_enabled():
        ctx = {
            "user": session.get("user", "unknown"),
            "domain": session.get("domain") or DOMAIN,
            "admin": can_edit(),
            "conv": payload.get("conv_id", ""),
            "model": payload.get("model", ""),
        }
        parts = [str(payload.get("message", "")).strip()]
        if reply_ctx:
            parts.insert(0, reply_ctx)
        for att in payload.get("attachments") or []:
            try:
                t_part, _ = parse_attachment(att)
                if t_part:
                    parts.append(t_part)
            except Exception:
                pass
        try:
            reply = hermes_bridge_chat("\n\n".join(parts), ctx)
            _bridge_audit(ctx, True, f"reply_chars={len(reply)}")
            return jsonify({
                "reply": reply,
                "dml_result": None,
                "files": [],
                "staging_proposal": None,
            })
        except subprocess.TimeoutExpired:
            _bridge_audit(ctx, False, "timeout")
            return jsonify({"error": f"Hermes bridge timeout (>{_HERMES_TIMEOUT}s)."}), 504
        except Exception as e:
            _bridge_audit(ctx, False, str(e))
            return jsonify({"error": f"Hermes bridge error: {str(e)[:300]}"}), 502
    provider = payload.get("provider", "9router")
    if provider != "9router":
        return jsonify({"error": f"Provider '{provider}' tidak didukung. SmartAI hanya mendukung gateway 9router."}), 400
    model = payload.get("model", "")
    api_key = payload.get("api_key", "").strip()
    base_url = payload.get("base_url", "").strip()
    msg_text = payload.get("message", "").strip()
    history = payload.get("history", [])
    attachments = payload.get("attachments", []) or []

    if not msg_text and not attachments:
        return jsonify({"error": "Pesan kosong."}), 400

    # Process attachments (PDF, Excel, Word, PPT, Images, Audio, etc.)
    attached_texts = []
    multimodal_parts = []
    for att in attachments:
        t_part, mm_part = parse_attachment(att)
        if t_part:
            attached_texts.append(t_part)
        if mm_part:
            multimodal_parts.append(mm_part)

    full_text = msg_text
    if attached_texts:
        att_section = "\n\n".join(attached_texts)
        if full_text:
            full_text = f"{full_text}\n\n=== DOKUMEN / LAMPIRAN TERKAIT ===\n{att_section}"
        else:
            full_text = f"=== DOKUMEN / LAMPIRAN TERKAIT ===\n{att_section}\n\nInstruksi: Analisa dokumen/file di atas dan berikan kesimpulan teknis I&C sesuai konteks Tangguh LNG."

    if multimodal_parts:
        user_content = [{"type": "text", "text": full_text}] + multimodal_parts
    else:
        user_content = full_text

    cur_env, cur_domain = get_env_and_domain()
    admin = can_edit()
    sys_admin = bool(session.get("sys_admin", False))
    proj_admin = bool(session.get("proj_admin", False))
    admin_status = "ALLOWED (Admin)" if admin else "DENIED (Read-Only)"
    sys_admin_status = "YES" if sys_admin else "NO"
    proj_admin_status = "YES" if proj_admin else "NO"
    user_name = session.get("user", "GUEST")
    system_prompt = build_system_prompt(
        cur_domain, user_name, admin_status, sys_admin_status, proj_admin_status
    )
    # call_llm hanya meneruskan role user/assistant dari history; role system dibuang.
    # Fokus pesan harus masuk ke system_prompt agar benar-benar sampai ke model.
    if reply_ctx:
        system_prompt = f"{system_prompt}\n\n{reply_ctx}"

    conversation_messages = list(history)
    conversation_messages.append({"role": "user", "content": user_content})

    req_timeout = 180
    try:
        req_timeout = int(payload.get("timeout", 180))
    except Exception:
        req_timeout = 180

    # Wall-clock budget for the entire chat turn (ponytail: conservative to prevent 502 from upstream)
    wall_start = time.monotonic()
    max_turns = 4
    executed_sqls = []
    dml_errors = []
    staged_proposals = []
    created_files = []
    report_cards = []
    report_errors = []
    final_reply = ""
    dml_result = None
    had_dml = False
    reply = ""

    for turn_idx in range(max_turns):
        elapsed = time.monotonic() - wall_start
        remaining = CHAT_WALL_TIMEOUT - elapsed
        if remaining <= 3:
            break
        turn_timeout = max(5, min(remaining, req_timeout // 2))
        try:
            reply = call_llm(provider, model, api_key, base_url, conversation_messages, system_prompt, timeout=turn_timeout)
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            return jsonify({"error": f"HTTP {e.code}: {e.reason} - {err_body[:200]}"}), 502
        except (socket.timeout, TimeoutError):
            return jsonify({"error": f"LLM Call Timeout: Permintaan melebihi batas waktu {turn_timeout} detik."}), 504
        except urllib.error.URLError as e:
            if "timed out" in str(e).lower():
                return jsonify({"error": f"LLM Call Timeout: Sambungan ke gateway timed out (>{turn_timeout}s)."}), 504
            return jsonify({"error": f"Network Error: {str(e)}"}), 502
        except Exception as e:
            return jsonify({"error": f"LLM Call Error: {str(e)}"}), 500

        # Extract Obsidian save blocks
        obsidian_blocks = re.findall(r"```obsidian:save\s*([\s\S]*?)```", reply, re.IGNORECASE)
        if obsidian_blocks and not admin:
            return jsonify({
                "reply": "⚠️ **Akses Ditolak**: Hak akses tulis (Admin) diperlukan untuk menyimpan memory ke Obsidian.",
                "dml_result": None
            })

        feedback_parts = []
        if obsidian_blocks and admin:
            for ob in obsidian_blocks:
                ob_clean = ob.strip()
                if ob_clean:
                    rel_saved_path = save_to_obsidian_vault(ob_clean, user_name)
                    feedback_parts.append(f"Memory berhasil disimpan ke Obsidian vault: {rel_saved_path}")

        # Extract Obsidian read blocks (allowed for all users)
        obsidian_read_blocks = re.findall(r"```obsidian:read\s*([\s\S]*?)```", reply, re.IGNORECASE)
        for orb in obsidian_read_blocks:
            orb_clean = orb.strip()
            if not orb_clean:
                continue
            rd = {}
            for line in orb_clean.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    rd[k.strip().lower()] = v.strip()
            rpath = rd.get("path") or rd.get("file") or rd.get("note") or ""
            rquery = rd.get("query") or rd.get("cari") or None
            if rpath:
                content, err = read_obsidian_note(rpath)
                if err:
                    feedback_parts.append(f"Obsidian Read Error: {err}")
                else:
                    feedback_parts.append(f"[Obsidian Read] {rpath}\n{content}")
            elif rquery:
                hits, err = search_obsidian_notes(rquery)
                if err:
                    feedback_parts.append(f"Obsidian Read Error: {err}")
                else:
                    parts = []
                    for rel, txt in hits[:5]:
                        parts.append(f"### {rel}\n{txt}")
                    feedback_parts.append("[Obsidian Search]\n" + "\n\n".join(parts))
            else:
                feedback_parts.append("Obsidian Read Error: blok obsidian:read tidak memuat path/query.")

        # Extract File Export blocks (file:export)
        export_blocks = re.findall(r"```(?:file:export|export)\s*([\s\S]*?)```", reply, re.IGNORECASE)
        for eb in export_blocks:
            eb_clean = eb.strip()
            exp_data = {}
            for line in eb_clean.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    exp_data[k.strip().lower()] = v.strip()
            exp_fn = exp_data.get("filename") or f"export_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
            exp_fmt = exp_data.get("format") or (exp_fn.rsplit(".", 1)[-1] if "." in exp_fn else "xlsx")
            exp_title = exp_data.get("title") or "Export Data"
            exp_q = exp_data.get("query")
            exp_headers = []
            exp_rows = []

            if "headers" in exp_data:
                try:
                    exp_headers = json.loads(exp_data["headers"])
                except Exception:
                    exp_headers = [h.strip().strip('"').strip("'") for h in exp_data["headers"].strip("[]").split(",") if h.strip()]

            if exp_q:
                exp_q_clean = auto_qualify(exp_q, cur_domain)
                try:
                    raw_rows = q(exp_q_clean)
                    if raw_rows and isinstance(raw_rows, list):
                        exp_rows = raw_rows
                        if not exp_headers:
                            m_cols = re.search(r"SELECT\s+(.*?)\s+FROM\b", exp_q_clean, re.IGNORECASE)
                            if m_cols:
                                exp_headers = [c.split()[-1].split(".")[-1].strip() for c in m_cols.group(1).split(",")]
                            else:
                                exp_headers = [f"Col {i+1}" for i in range(len(raw_rows[0]))]
                except Exception as q_e:
                    feedback_parts.append(f"Export Query Error: {str(q_e)}")
            elif "data" in exp_data:
                try:
                    exp_rows = json.loads(exp_data["data"])
                except Exception:
                    pass

            if exp_headers and exp_rows:
                fn_out, url_out, sz_out = generate_export_file(exp_fn, exp_fmt, exp_title, exp_headers, exp_rows)
                created_file = {"filename": fn_out, "url": url_out, "size_kb": f"{sz_out:.1f} KB"}
                created_files.append(created_file)
                feedback_parts.append(f"File {fn_out} berhasil dibuat ({sz_out:.1f} KB). Link: {url_out}")

        # Extract report:open blocks. Model supplies intent + scope only; never SQL/URL/path.
        report_blocks = re.findall(r"```report:open\s*([\s\S]*?)```", reply, re.IGNORECASE)
        for rb in report_blocks:
            card, err = _parse_report_block(rb)
            if card:
                if not any(c["kind"] == card["kind"] and c["scope"] == card["scope"] for c in report_cards):
                    report_cards.append(card)
            elif err:
                report_errors.append(err)

        # Extract SQL blocks (strip obsidian, export, report and skill blocks first)
        reply_for_sql = re.sub(r"```(?:obsidian:save|obsidian|file:export|export|report:open|skill:[A-Za-z0-9_\-]+)\s*[\s\S]*?```", "", reply, flags=re.IGNORECASE)
        exec_blocks = re.findall(r"```(?:sql:execute|sql)?\s*([\s\S]*?)```", reply_for_sql, re.IGNORECASE)
        filtered_blocks = []
        for b in exec_blocks:
            raw = b.strip()
            if re.search(r"\b(SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", raw, re.IGNORECASE):
                filtered_blocks.append(raw)

        # Extract skill blocks -> inject SKILL.md context + execute body SQL
        skill_blocks = re.findall(r"```skill:([A-Za-z0-9_\-]+)\s*([\s\S]*?)```", reply, re.IGNORECASE)
        skill_context_msgs = []
        for sname, sbody in skill_blocks:
            sname_l = sname.strip().lower()
            md = get_skill_md(sname_l)
            if md:
                print(f"[skill] used={sname_l} md_len={len(md)}", flush=True)
                feedback_parts.append(f"Skill dipakai: {sname_l}")
                skill_context_msgs.append({
                    "role": "user",
                    "content": f"[KONTEKS SKILL: {sname_l}]\n{md}\n\nInstruksi: Ikuti prosedur skill di atas. Untuk data, gunakan query di blok skill ini; setelah hasil kembali, jawab ringkas."
                })
            else:
                feedback_parts.append(f"Skill '{sname_l}' tidak tersedia di registry server ini.")
            body = sbody.strip()
            if body and re.search(r"\b(SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", body, re.IGNORECASE):
                filtered_blocks.append(body)

        if not filtered_blocks and not obsidian_blocks and not obsidian_read_blocks and not export_blocks:
            raw_strip = reply_for_sql.strip()
            if re.match(r"^(?:SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", raw_strip, re.IGNORECASE):
                filtered_blocks.append(raw_strip)

        # If no SQL blocks and no Obsidian/export blocks, LLM produced its final analysis!
        # (kecuali masih ada blok skill: lanjutkan turn agar konteks SKILL.md terpakai)
        if (not filtered_blocks and not obsidian_blocks and not obsidian_read_blocks
                and not export_blocks and not skill_blocks and not report_blocks):
            final_reply = clean_chat_reply(reply)
            break

        # Execute SQL blocks
        has_dml = any(re.search(r"\b(UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", b, re.IGNORECASE) for b in filtered_blocks)
        if has_dml:
            had_dml = True

        if has_dml and not admin:
            return jsonify({
                "reply": "⚠️ **CRUD Rejection**: Hak akses tulis (Admin) diperlukan untuk mengeksekusi modifikasi data.",
                "dml_result": None
            })

        # Restrict SPI_DBAMN schema access to System and Domain Administrators only
        touches_spi_dbamn = any(re.search(r"\bSPI_DBAMN\b", b, re.IGNORECASE) for b in filtered_blocks)
        is_admin_tier = sys_admin or proj_admin
        if touches_spi_dbamn and not is_admin_tier:
            return jsonify({
                "reply": "⚠️ **Akses Ditolak**: Skema `SPI_DBAMN` hanya boleh diakses oleh Administrator tingkat Domain atau System.",
                "dml_result": None
            })

        for blk in filtered_blocks:
            # Blok PL/SQL anonim (DECLARE/BEGIN...END) tidak didukung -> pandu LLM
            if re.match(r"^\s*(DECLARE\b|BEGIN\b)", blk, re.IGNORECASE):
                dml_errors.append("PLSQL_BLOCK_UNSUPPORTED")
                feedback_parts.append("SQL Execution Error: blok PL/SQL (DECLARE/BEGIN...END) tidak didukung. Gunakan SELECT sederhana (satu statement) atau DML tunggal (UPDATE/INSERT/DELETE), bukan prosedur dinamic.")
                continue
            stmts = [s.strip() for s in blk.split(";") if s.strip()]
            for s in stmts:
                s_clean = auto_qualify(s, DOMAIN)
                first = s_clean.strip().split(None, 1)[0].upper() if s_clean.strip() else ""
                if first not in ("SELECT", "UPDATE", "INSERT", "DELETE", "ALTER", "DROP", "CREATE", "MERGE", "EXEC", "WITH"):
                    feedback_parts.append(f"SQL Execution Error: statement tidak dikenali (mulai '{first}') — abaikan; gunakan SELECT atau DML tunggal.")
                    continue
                is_select = first in ("SELECT", "WITH")
                try:
                    if is_select:
                        rows = q(s_clean)
                        if rows and isinstance(rows, list):
                            if len(rows) == 1 and len(rows[0]) == 1:
                                val = "" if rows[0][0] is None or str(rows[0][0]).upper() in ("NONE", "NULL") else str(rows[0][0])
                                feedback_parts.append(f"Nilai: {val}")
                            else:
                                lines_out = []
                                for r in rows[:40]:
                                    c_vals = [("" if c is None or str(c).upper() in ("NONE", "NULL") else str(c)) for c in r]
                                    lines_out.append(" • " + " | ".join(c_vals))
                                if len(rows) > 40:
                                    lines_out.append(f" ... (+{len(rows)-40} baris lainnya)")
                                feedback_parts.append(f"Data ({len(rows)} baris):\n" + "\n".join(lines_out))
                        else:
                            feedback_parts.append("0 baris data ditemukan (kosong).")
                        executed_sqls.append(s_clean[:80])
                    else:
                        try:
                            prop = staging_engine.propose_from_sql(s_clean, user_name)
                            staged_proposals.append(prop)
                            executed_sqls.append(s_clean[:80])
                            feedback_parts.append(f"Usulan perubahan #{prop['change_id']} berhasil ditempatkan ke Staging ({prop['engineering_rule_check']}).")
                        except Exception as stg_err:
                            err_msg = str(stg_err)
                            err_msg = re.sub(r"\[Microsoft\]\[ODBC.*?\]", "", err_msg).strip()
                            dml_errors.append(err_msg)
                            feedback_parts.append(f"Staging Proposal Error: {err_msg}")
                except Exception as sq_err:
                    err_msg = str(sq_err)
                    err_msg = re.sub(r"\[Microsoft\]\[ODBC.*?\]", "", err_msg).strip()
                    dml_errors.append(err_msg)
                    feedback_parts.append(f"SQL Execution Error: {err_msg}")

        # If DML was processed into staging, build confirmation proposal
        if has_dml:
            clean_text = clean_chat_reply(reply)
            if staged_proposals:
                p = staged_proposals[0]
                cid = p["change_id"]
                st_badge = p["engineering_rule_check"]
                st_notes = p["rule_check_notes"]
                diff_text = p["diff_summary"]
                target_info = f"{p['target_table']} ({p.get('target_key') or 'Baru'})"

                card_md = (
                    f"\n\n---\n"
                    f"### 📋 Usulan Perubahan Data (Staging #{cid})\n"
                    f"- **Target Entitas**: `{target_info}`\n"
                    f"- **Evaluasi Engineering**: `{st_badge}` — {st_notes}\n"
                    f"- **Rincian Perubahan (Diff)**:\n```\n{diff_text}\n```\n"
                )
                if st_badge == "BLOCKED":
                    card_md += "⛔ **Perubahan Diblokir**: Melanggar kaidah rekayasa Tangguh LNG. Tidak dapat di-commit."
                else:
                    card_md += "Silakan verifikasi diff di atas dan gunakan tombol konfirmasi untuk menerapkan perubahan ke SSOT."

                final_reply = f"{clean_text}{card_md}" if clean_text else card_md.strip()
                dml_result = {"staged_id": cid, "rule_check": st_badge, "errors": dml_errors, "proposal": p}
            else:
                final_reply = clean_text or "Tidak ada usulan perubahan yang valid diproses."
                dml_result = {"errors": dml_errors}
            break

        tool_feedback = "\n\n".join(feedback_parts)
        header_text = "[Hasil Eksekusi Database SSOT]"
        if export_blocks:
            header_text = "[Hasil Pembuatan File Ekspor]"
        elif obsidian_blocks or obsidian_read_blocks:
            header_text = "[Hasil Eksekusi Obsidian Vault]"
        if filtered_blocks and (obsidian_blocks or obsidian_read_blocks):
            header_text = "[Hasil Eksekusi Database SSOT & Obsidian Vault]"
        conversation_messages.append({"role": "assistant", "content": reply})
        for scm in skill_context_msgs:
            conversation_messages.append(scm)
        conversation_messages.append({
            "role": "user",
            "content": f"{header_text}:\n{tool_feedback}\n\nInstruksi: Analisa data di atas dan jawab HANYA hasil akhir pertanyaan pengguna secara langsung dan ringkas. DILARANG me-dump seluruh kolom/tabel atau membuat daftar panjang pasangan kolom/atribut KECUALI diminta secara eksplisit oleh pengguna. Jangan tampilkan query SQL atau blok kode, dan jangan gunakan kata 'NULL'."
        })

    # Fallback if loop ended after max_turns
    if not final_reply:
        final_reply = clean_chat_reply(reply)
        if not final_reply and "tool_feedback" in locals():
            final_reply = tool_feedback

    # Final sanitization
    final_reply = re.sub(r"\bNULL\b", "", final_reply, flags=re.IGNORECASE).strip()

    # Auto-recovery for hallucinated sandbox or requested file links
    sandbox_m = re.search(r"\[([^\]]+)\]\((?:sandbox:)?/?([a-zA-Z0-9_\-\.]+\.(?:xlsx|csv|docx))\)", final_reply, re.IGNORECASE)
    if not created_files and (sandbox_m or any(k in msg_text.lower() for k in ("excel", "spreadsheet", ".xlsx", "csv", "unduh file"))):
        auto_fn = sandbox_m.group(2) if sandbox_m else f"export_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        select_queries = [s for s in executed_sqls if s.strip().upper().startswith("SELECT")]
        if select_queries:
            last_sq = select_queries[-1]
            try:
                auto_rows = q(last_sq)
                if auto_rows and isinstance(auto_rows, list):
                    m_cols = re.search(r"SELECT\s+(.*?)\s+FROM\b", last_sq, re.IGNORECASE)
                    if m_cols:
                        auto_headers = [c.split()[-1].split(".")[-1].strip() for c in m_cols.group(1).split(",")]
                    else:
                        auto_headers = [f"Col {i+1}" for i in range(len(auto_rows[0]))]
                    fn_out, url_out, sz_out = generate_export_file(auto_fn, "xlsx", "Export Data", auto_headers, auto_rows)
                    created_files.append({"filename": fn_out, "url": url_out, "size_kb": f"{sz_out:.1f} KB"})
            except Exception:
                pass

    # Replace any sandbox link with the real URL
    if created_files:
        first_f = created_files[0]
        final_reply = re.sub(r"\(sandbox:/?([^)]+)\)", f"({first_f['url']})", final_reply, flags=re.IGNORECASE)
        for f in created_files:
            if f["url"] not in final_reply:
                final_reply = f"{final_reply}\n\n📥 **Unduh File**: [{f['filename']}]({f['url']}) ({f['size_kb']})".strip()

    # Pastikan semua tautan di akhir benar-benar bisa diklik dan file-nya ada.
    final_reply = normalize_export_links(final_reply, created_files)

    if report_errors:
        final_reply = (final_reply + "\n\n" + "\n".join(
            "⚠️ " + e for e in report_errors
        )).strip()

    return jsonify({
        "reply": final_reply,
        "report": report_cards[0] if report_cards else None,
        "reports": report_cards,
        "dml_result": dml_result,
        "files": list({f["url"]: f for f in created_files}.values()),
        "staging_proposal": staged_proposals[0] if staged_proposals else None
    })


@app.get("/api/staging/pending")
def api_staging_pending():
    try:
        return jsonify(staging_engine.get_pending_proposals())
    except Exception as e:
        app.logger.warning("staging pending unavailable: %s", e)
        return jsonify({"rows": [], "note": "Tabel staging tidak tersedia"})


@app.post("/api/staging/propose")
def api_staging_propose():
    if not can_edit():
        return jsonify({"error": "Akses Ditolak: Hak akses tulis (Admin) diperlukan."}), 403
    payload = request.get_json(force=True, silent=True) or {}
    user_name = session.get("user", "GUEST")
    sql_str = payload.get("sql", "")
    if sql_str:
        try:
            res = staging_engine.propose_from_sql(sql_str, user_name)
            return jsonify(res)
        except Exception as e:
            return jsonify({"error": str(e)}), 400
    
    change_type = payload.get("change_type", "UPDATE")
    target_entity = payload.get("target_entity", "TAG")
    target_table = payload.get("target_table", "COMPONENT")
    target_key = payload.get("target_key", "")
    data = payload.get("data", {})
    notes = payload.get("notes", "")
    try:
        res = staging_engine.propose_change(user_name, change_type, target_entity, target_table, target_key, data, notes)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/staging/commit")
def api_staging_commit():
    if not can_edit():
        return jsonify({"error": "Akses Ditolak: Hak akses tulis (Admin) diperlukan."}), 403
    payload = request.get_json(force=True, silent=True) or {}
    change_id = payload.get("change_id")
    if not change_id:
        return jsonify({"error": "change_id wajib disertakan."}), 400
    user_name = session.get("user", "GUEST")
    try:
        res = staging_engine.commit_change(int(change_id), user_name)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/staging/reject")
def api_staging_reject():
    if not can_edit():
        return jsonify({"error": "Akses Ditolak: Hak akses tulis (Admin) diperlukan."}), 403
    payload = request.get_json(force=True, silent=True) or {}
    change_id = payload.get("change_id")
    reason = payload.get("reason", "Ditolak via Webapp UI")
    if not change_id:
        return jsonify({"error": "change_id wajib disertakan."}), 400
    user_name = session.get("user", "GUEST")
    try:
        res = staging_engine.reject_change(int(change_id), user_name, reason)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/staging/upload-batch")
def api_staging_upload_batch():
    if not can_edit():
        return jsonify({"error": "Akses Ditolak: Hak akses tulis (Admin) diperlukan."}), 403
    if "file" not in request.files:
        return jsonify({"error": "File tidak ditemukan dalam request."}), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Nama file tidak valid."}), 400
    user_name = session.get("user", "GUEST")
    file_bytes = f.read()
    try:
        res = batch_importer.process_batch_upload(file_bytes, f.filename, user=user_name, auto_stage=True)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/staging/commit-batch")
def api_staging_commit_batch():
    if not can_edit():
        return jsonify({"error": "Akses Ditolak: Hak akses tulis (Admin) diperlukan."}), 403
    payload = request.get_json(force=True, silent=True) or {}
    batch_id = payload.get("batch_id")
    if not batch_id:
        return jsonify({"error": "batch_id wajib disertakan."}), 400
    user_name = session.get("user", "GUEST")
    try:
        res = staging_engine.commit_batch(batch_id, user_name)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/staging/reject-batch")
def api_staging_reject_batch():
    if not can_edit():
        return jsonify({"error": "Akses Ditolak: Hak akses tulis (Admin) diperlukan."}), 403
    payload = request.get_json(force=True, silent=True) or {}
    batch_id = payload.get("batch_id")
    reason = payload.get("reason", "Batch ditolak via Webapp")
    if not batch_id:
        return jsonify({"error": "batch_id wajib disertakan."}), 400
    user_name = session.get("user", "GUEST")
    try:
        res = staging_engine.reject_batch(batch_id, user_name, reason)
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/staging/audit")
def api_staging_audit():
    limit = request.args.get("limit", 50)
    try:
        return jsonify(staging_engine.get_audit_history(limit))
    except Exception as e:
        app.logger.warning("staging audit unavailable: %s", e)
        return jsonify({"rows": [], "note": "Tabel staging tidak tersedia"})


@app.get("/exports/<path:filename>")
def download_export(filename):
    safe_name = os.path.basename(filename)
    return send_from_directory(EXPORTS_DIR, safe_name, as_attachment=True)


ADMIN_WRITE = {
    "sys_users": {"schema": "SPI_DBAMN", "table": "INTOOLS_USER", "pk": ["USER_ID"],
                  "cols": [("USER_NAME", "DBMS Role", "s", 1), ("IN_USER_NAME", "SPI Username", "s", 2),
                           ("USER_INITIAL", "Initial", "s", 3), ("SYSTEM_ADMIN_FLG", "System Admin (Y/N)", "s", 4),
                           ("DEPARTMENT_ID", "Dept ID", "n", 5), ("USER_PASSWORD", "Password", "s", -1),
                           ("INTOOLS_USER_NOTE", "Note", "s", -1)],
                  "ui": {"title": "User", "f": [
                      ("USER_NAME", "User", "t"), ("USER_INITIAL", "User initials", "t"),
                      ("DEPARTMENT_ID", "Department", "dept"), ("USER_PASSWORD", "Password", "p"),
                      ("SYSTEM_ADMIN_FLG", "System Administrator", "c"), ("INTOOLS_USER_NOTE", "Note", "a")]}},
    "sys_projects": {"schema": "SPI_DBAMN", "table": "PROJECT", "pk": ["PROJ_ID"],
                     "cols": [("PROJ_NAME", "Domain Name", "s", 1), ("PROJ_DESC", "Description", "s", 2),
                              ("PROJ_LOG_NAME", "DB Schema/Login", "s", 3)],
                     "ui": {"title": "Domains & Projects", "f": [
                         ("PROJ_NAME", "Domain Name", "t"), ("PROJ_DESC", "Description", "t"),
                         ("PROJ_LOG_NAME", "DB Schema / Login", "t")]}},
    "sys_site": {"schema": "SPI_DBAMN", "table": "ADMIN_SITE", "pk": ["ADMIN_SITE_ID"],
                 "cols": [("SERVERNAME", "Server", "s", 1), ("DATABASE_NAME", "Database", "s", 2),
                          ("SYS_ADMIN_LOGIN_NAME", "Sys Admin Login", "s", 5)],
                 "ui": {"title": "Administration Site", "f": [
                     ("SERVERNAME", "Server", "t"), ("DATABASE_NAME", "Database", "t"),
                     ("SYS_ADMIN_LOGIN_NAME", "System Admin Login", "t")]}},
    "sys_workstations": {"schema": "SPI_DBAMN", "table": "WORKSTATION", "pk": ["CONNECT_ID"],
                         "cols": [("USER_NAME", "User", "s", 2), ("WORKSTATION_STATUS", "Status", "s", 3)],
                         "ui": {"title": "Workstation", "f": [
                             ("USER_NAME", "User", "t"), ("WORKSTATION_STATUS", "Status", "t")]}},
    "sys_departments": {"schema": "SPI_DBAMN", "table": "DEPARTMENT", "pk": ["DEPARTMENT_ID"],
                        "cols": [("DEPARTMENT_NAME", "Name", "s", 1), ("DEPARTMENT_DESC", "Description", "s", 2),
                                 ("NOTE1", "Note", "s", -1)],
                        "ui": {"title": "Department", "f": [
                            ("DEPARTMENT_NAME", "Department", "t"), ("DEPARTMENT_DESC", "Description", "t"),
                            ("NOTE1", "Note", "a")]}},
    "sys_clients": {"schema": "SPI_DBAMN", "table": "CLIENT", "pk": ["CLIENT_ID"],
                    "cols": [("CLIENT_NAME", "Name", "s", 1), ("CITY", "City", "s", 2),
                             ("COUNTRY", "Country", "s", 3), ("EMAIL_NUM", "Email", "s", 4)],
                    "ui": {"title": "Client", "f": [
                        ("CLIENT_NAME", "Client Name", "t"), ("CITY", "City", "t"),
                        ("COUNTRY", "Country", "t"), ("EMAIL_NUM", "Email", "t")]}},
    "sys_contractors": {"schema": "SPI_DBAMN", "table": "CONTRACTOR_ADMIN", "pk": ["CONTRACTOR_ID"],
                        "cols": [("CONTRACTOR_NAME", "Name", "s", 1), ("CITY", "City", "s", 2),
                                 ("COUNTRY", "Country", "s", 3), ("EMAIL_NUM", "Email", "s", 4)],
                        "ui": {"title": "Contractor", "f": [
                            ("CONTRACTOR_NAME", "Contractor Name", "t"), ("CITY", "City", "t"),
                            ("COUNTRY", "Country", "t"), ("EMAIL_NUM", "Email", "t")]}},
    "sys_license": {"schema": "SPI_DBAMN", "table": "LICENSE", "pk": ["SOFTWARE_ID"],
                    "cols": [("SERIAL_NUM", "Serial", "s", 1), ("CUSTOMER_NAME", "Customer", "s", 2),
                             ("LICENSE_TYPE", "Type", "s", 3)],
                    "ui": {"title": "License", "f": [
                        ("SERIAL_NUM", "Serial Number", "t"), ("CUSTOMER_NAME", "Customer Name", "t"),
                        ("LICENSE_TYPE", "License Type", "t")]}},
    "sys_modules": {"schema": "SPI_DBAMN", "table": "MODULE_LICENSE", "pk": ["MODULE_ID"],
                    "cols": [("MODULE_NAME", "Module", "s", 1), ("MODULE_DESC", "Description", "s", 2),
                             ("MODULE_ACTIVITY_SWITCH", "Active (Y/N)", "s", 3)],
                    "ui": {"title": "Module License", "f": [
                        ("MODULE_NAME", "Module", "t"), ("MODULE_DESC", "Description", "t"),
                        ("MODULE_ACTIVITY_SWITCH", "Active", "c")]}},
    "dom_groups": {"schema": DOMAIN, "table": "USER_GROUP", "pk": ["GROUP_ID"],
                   "cols": [("USER_GROUP_NAME", "Group Name", "s", 1), ("GROUP_LEVEL", "Level", "n", 2),
                            ("GROUP_NOTE", "Notes", "s", 3), ("GROUP_DESC", "Description", "s", -1)],
                   "ui": {"title": "Group", "f": [
                       ("USER_GROUP_NAME", "Group", "t"), ("GROUP_DESC", "Description", "t"),
                       ("GROUP_NOTE", "Note", "a")]}},
    "dom_udt": {"schema": DOMAIN, "table": "UDT_SUPPORT1", "pk": ["UDT_SUPPORT_ID"],
                "cols": [("NAME", "Name", "s", 1), ("DESCRIPTION", "Description", "s", 2)],
                "ui": {"title": "User-Defined Table (UDT)", "f": [
                    ("NAME", "Name", "t"), ("DESCRIPTION", "Description", "a")]}},
    # Domain Administration (File > Domain Definition / Activities)
    "dom_users": {"schema": DOMAIN, "table": "PROJECT_USER", "pk": ["USER_ID"], "pkIdx": 0,
                  "cols": [("PROJECT_ADMIN_FLG", "Project Admin (Y/N)", "s", 3)],
                  "ui": {"title": "Domain Administrator", "f": [
                      ("PROJECT_ADMIN_FLG", "Domain Administrator", "c")]}},
    "dom_access": {"schema": DOMAIN, "table": "GROUP_PRIVILEGY", "pk": ["GROUP_ID", "ENTITY_ID", "PPAU_ID"],
                   "pkIdx": [0, 7, 3],
                   "cols": [("PRIVILEGY", "Privilege (0=Denied,1=View,2=Modify,3=Full)", "n", 6)],
                   "ui": {"title": "Access Rights", "f": [
                       ("PRIVILEGY", "Access rights", "priv")]}},
    "dom_hierarchy": {"schema": DOMAIN, "table": "PLANT_AREA_UNIT", "pk": ["UNIT_ID"], "pkIdx": 4,
                      "cols": [("UNIT_NUM", "Unit Num", "s", 2), ("UNIT_NAME", "Unit Name", "s", 3),
                               ("UNIT_NOTE", "Note", "s", -1)],
                      "ui": {"title": "Plant Hierarchy", "f": [
                          ("UNIT_NUM", "Unit number", "t"), ("UNIT_NAME", "Unit name", "t"),
                          ("UNIT_NOTE", "Note", "a")]}},
}


def _adm_lit(t, v):
    if v is None or str(v).strip() == "":
        return "NULL"
    if t == "n":
        return str(int(float(str(v).replace(",", "."))))
    return "'" + str(v).replace("'", "''") + "'"


@app.post("/api/admin/record")
def api_admin_record():
    if not (session.get("sys_admin") or session.get("proj_admin")):
        return jsonify({"error": "Akses Ditolak: Hak akses Administrator diperlukan."}), 403
    d = request.get_json(force=True, silent=True) or {}
    mode = str(d.get("mode") or "")
    action = str(d.get("action") or "")
    cfg = ADMIN_WRITE.get(mode)
    if not cfg:
        return jsonify({"error": "Mode tidak mendukung penulisan: " + mode}), 400
    if mode.startswith("sys_") and not session.get("sys_admin"):
        return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
    if action not in ("create", "update", "delete"):
        return jsonify({"error": "Aksi tidak valid: " + action}), 400
    key = dict(d.get("key") or {})
    vals = dict(d.get("values") or {})
    pk = cfg["pk"]
    cols = [c for c in cfg["cols"] if c[0] not in pk]
    tbl = '"%s"."%s"' % (cfg["schema"], cfg["table"])
    try:
        if action == "create":
            names = list(pk) + [c[0] for c in cols]
            lits = []
            for c in pk:
                pv = vals.get(c, key.get(c))
                if pv is None or str(pv).strip() == "":
                    # SPI auto-assigns the key; emulate with MAX+1
                    pv = spi_query("SELECT NVL(MAX(\"%s\"),0)+1 FROM %s" % (c, tbl), get_env_and_domain()[0])[0][0]
                lits.append(_adm_lit("n", pv))
            for c in cols:
                lits.append(_adm_lit(c[2], vals.get(c[0])))
            sql = "INSERT INTO %s (%s) VALUES (%s)" % (tbl, ", ".join('"%s"' % c for c in list(pk) + [x[0] for x in cols]), ", ".join(lits))
        else:
            miss = [c for c in pk if str(key.get(c, "")).strip() == ""]
            if miss:
                return jsonify({"error": "Kunci utama belum diisi: " + ", ".join(miss)}), 400
            where = " AND ".join('"%s" = %s' % (c, _adm_lit("n", key.get(c))) for c in pk)
            if action == "delete":
                sql = "DELETE FROM %s WHERE %s" % (tbl, where)
            else:
                sets = ", ".join('"%s" = %s' % (c[0], _adm_lit(c[2], vals.get(c[0]))) for c in cols)
                sql = "UPDATE %s SET %s WHERE %s" % (tbl, sets, where)
        n = spi_exec(sql)
        return jsonify({"ok": True, "rows": n})
    except Exception as e:
        app.logger.warning("admin record %s %s failed: %s", mode, action, e)
        return jsonify({"error": "DB error: %s" % str(e)[:400]}), 500


@app.get("/api/admin/data")
def api_admin_data():
    sys_admin = bool(session.get("sys_admin", False))
    proj_admin = bool(session.get("proj_admin", False))
    if not (sys_admin or proj_admin):
        return jsonify({"error": "Akses Ditolak: Hak akses Administrator diperlukan."}), 403

    mode = request.args.get("mode", "")
    try:
        if mode == "sys_users":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT USER_ID, USER_NAME, IN_USER_NAME, USER_INITIAL, SYSTEM_ADMIN_FLG, DEPARTMENT_ID FROM SPI_DBAMN.INTOOLS_USER ORDER BY USER_ID")
            headers = ["User ID", "DBMS Role", "SPI Username", "Initial", "System Admin", "Dept ID"]
            return jsonify({"title": "System Users (SPI_DBAMN.INTOOLS_USER)", "headers": headers, "rows": rows or []})
        elif mode == "sys_projects":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT PROJ_ID, PROJ_NAME, PROJ_DESC, PROJ_LOG_NAME FROM SPI_DBAMN.PROJECT ORDER BY PROJ_ID")
            headers = ["Project ID", "Domain Name", "Description", "DB Schema/Login"]
            return jsonify({"title": "Domains & Projects (SPI_DBAMN.PROJECT)", "headers": headers, "rows": rows or []})
        elif mode == "dom_users":
            rows = q(f"SELECT u.USER_ID, u.IN_USER_NAME, NVL(g.USER_GROUP_NAME, '-'), NVL(pu.PROJECT_ADMIN_FLG, '0') "
                     f"FROM <DOMAIN>.INTOOLS_USER u "
                     f"LEFT JOIN <DOMAIN>.PROJECT_USER pu ON u.USER_ID=pu.USER_ID "
                     f"LEFT JOIN <DOMAIN>.USER_GROUP g ON pu.GROUP_ID=g.GROUP_ID "
                     f"ORDER BY u.USER_ID")
            headers = ["User ID", "SPI Username", "User Group", "Domain Admin Flag"]
            return jsonify({"title": f"Domain Users ({DOMAIN}.INTOOLS_USER & PROJECT_USER)", "headers": headers, "rows": rows or []})
        elif mode == "dom_groups":
            rows = q(f"SELECT GROUP_ID, USER_GROUP_NAME, NVL(GROUP_LEVEL, ''), NVL(GROUP_NOTE, '') FROM <DOMAIN>.USER_GROUP ORDER BY GROUP_ID")
            headers = ["Group ID", "Group Name", "Level", "Notes"]
            return jsonify({"title": f"User Groups ({DOMAIN}.USER_GROUP)", "headers": headers, "rows": rows or []})
        elif mode == "dom_hierarchy":
            rows = q(f"SELECT p.PLANT_NAME, a.AREA_NAME, u.UNIT_NUM, u.UNIT_NAME, u.UNIT_ID "
                     f"FROM <DOMAIN>.PLANT_AREA_UNIT u "
                     f"JOIN <DOMAIN>.PLANT_AREA a ON u.AREA_ID=a.AREA_ID "
                     f"JOIN <DOMAIN>.PLANT p ON a.PLANT_ID=p.PLANT_ID "
                     f"ORDER BY p.PLANT_NAME, a.AREA_NAME, u.UNIT_NUM")
            headers = ["Plant", "Area", "Unit Num", "Unit Name", "Unit ID"]
            return jsonify({"title": f"Plant Hierarchy Definition ({DOMAIN})", "headers": headers, "rows": rows or []})
        elif mode in ("staging_pending", "staging_audit"):
            # SMARTAI_* tables are optional; absence is not an error.
            if mode == "staging_pending":
                headers = ["Change ID", "Batch ID", "Type", "Entity", "Target Key", "Diff Summary", "Rule Check", "Status", "Proposed By", "Created At"]
                title = "Pending Staging Proposals (LNG.SMARTAI_STAGING)"
                sql = "SELECT CHANGE_ID, NVL(BATCH_ID, '-'), CHANGE_TYPE, TARGET_ENTITY, TARGET_KEY_VAL, DIFF_SUMMARY, ENGINEERING_RULE_CHECK, STATUS, PROPOSED_BY, TO_CHAR(CREATED_AT,'YYYY-MM-DD HH24:MI:SS') FROM LNG.SMARTAI_STAGING WHERE STATUS = 'PROPOSED' ORDER BY CHANGE_ID DESC"
            else:
                headers = ["Audit ID", "Batch ID", "Change ID", "Action", "Table", "Record Key", "Executed By", "Status", "Executed At", "SPI Verified"]
                title = "Staging & Audit Log (LNG.SMARTAI_AUDIT)"
                sql = "SELECT * FROM (SELECT AUDIT_ID, NVL(BATCH_ID, '-'), CHANGE_ID, ACTION_TYPE, TARGET_TABLE, RECORD_IDENTIFIER, EXECUTED_BY, EXECUTION_STATUS, TO_CHAR(EXECUTED_AT,'YYYY-MM-DD HH24:MI:SS'), NVL(SPI_VERIFIED, 1) FROM LNG.SMARTAI_AUDIT ORDER BY AUDIT_ID DESC) WHERE ROWNUM <= 100"
            try:
                rows = q(sql)
            except Exception as e:
                app.logger.warning("staging table unavailable: %s", e)
                rows = []
                title += " — tabel tidak tersedia"
            return jsonify({"title": title, "headers": headers, "rows": rows or []})
        # ---- System Administration (SPI_DBAMN catalog) ----
        elif mode == "sys_departments":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT DEPARTMENT_ID, DEPARTMENT_NAME, NVL(DEPARTMENT_DESC, '-') FROM SPI_DBAMN.DEPARTMENT ORDER BY DEPARTMENT_ID")
            headers = ["Dept ID", "Name", "Description"]
            return jsonify({"title": "Departments (SPI_DBAMN.DEPARTMENT)", "headers": headers, "rows": rows or []})
        elif mode == "sys_clients":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT CLIENT_ID, CLIENT_NAME, NVL(CITY, '-'), NVL(COUNTRY, '-'), NVL(EMAIL_NUM, '-') FROM SPI_DBAMN.CLIENT ORDER BY CLIENT_ID")
            headers = ["Client ID", "Name", "City", "Country", "Email"]
            return jsonify({"title": "Clients (SPI_DBAMN.CLIENT)", "headers": headers, "rows": rows or []})
        elif mode == "sys_contractors":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT CONTRACTOR_ID, CONTRACTOR_NAME, NVL(CITY, '-'), NVL(COUNTRY, '-'), NVL(EMAIL_NUM, '-') FROM SPI_DBAMN.CONTRACTOR_ADMIN ORDER BY CONTRACTOR_ID")
            headers = ["Contractor ID", "Name", "City", "Country", "Email"]
            return jsonify({"title": "Contractors (SPI_DBAMN.CONTRACTOR_ADMIN)", "headers": headers, "rows": rows or []})
        elif mode == "sys_license":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT SOFTWARE_ID, SERIAL_NUM, CUSTOMER_NAME, LICENSE_TYPE, TO_CHAR(DATE_LIM_BEG, 'YYYY-MM-DD'), TO_CHAR(DATE_LIM_END, 'YYYY-MM-DD'), RUN_NUM_LIMIT FROM SPI_DBAMN.LICENSE ORDER BY SOFTWARE_ID")
            headers = ["SW ID", "Serial", "Customer", "Type", "Valid From", "Valid To", "Run Limit"]
            return jsonify({"title": "License (SPI_DBAMN.LICENSE)", "headers": headers, "rows": rows or []})
        elif mode == "sys_modules":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT MODULE_ID, RTRIM(MODULE_NAME), NVL(MODULE_DESC, '-'), MODULE_ACTIVITY_SWITCH, TO_CHAR(DATE_LIM_END, 'YYYY-MM-DD') FROM SPI_DBAMN.MODULE_LICENSE ORDER BY MODULE_ID")
            headers = ["Module ID", "Module", "Description", "Active", "Valid To"]
            return jsonify({"title": "Module Licenses (SPI_DBAMN.MODULE_LICENSE)", "headers": headers, "rows": rows or []})
        elif mode == "sys_site":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            # Password columns are deliberately excluded.
            rows = q("SELECT ADMIN_SITE_ID, SERVERNAME, DATABASE_NAME, DBMS, DBMS_VERSION, NVL(SYS_ADMIN_LOGIN_NAME, '-'), NVL(SCHEMA_LOGIN_NAME, '-'), ESTIMATED_DOMAINS FROM SPI_DBAMN.ADMIN_SITE")
            headers = ["Site ID", "Server", "Database", "DBMS", "Version", "Sys Admin Login", "Schema Login", "Est. Domains"]
            return jsonify({"title": "Administration Site (SPI_DBAMN.ADMIN_SITE)", "headers": headers, "rows": rows or []})
        elif mode == "sys_workstations":
            if not sys_admin:
                return jsonify({"error": "Akses Ditolak: Hak akses System Administrator diperlukan."}), 403
            rows = q("SELECT CONNECT_ID, SITE_ID, NVL(USER_NAME, '-'), WORKSTATION_STATUS, CHG_STATUS FROM SPI_DBAMN.WORKSTATION ORDER BY CONNECT_ID")
            headers = ["Connect ID", "Site ID", "User", "Status", "Chg Status"]
            return jsonify({"title": "Workstations (SPI_DBAMN.WORKSTATION)", "headers": headers, "rows": rows or []})
        # ---- Domain Administration (domain schema) ----
        elif mode == "dom_definition":
            rows = q("SELECT PROJ_NAME, NVL(PROJ_DESC, '-'), NVL(PROJ_MANAGER, '-'), NVL(PROJ_TYPE_FLG, '-'), NVL(ACTIV_TRACK_FLG, '-'), NVL(REVISION_FLG, '-'), NVL(WIRE_TAG_FLG, '-'), NVL(TAG_CONV_FLG, '-'), NVL(CONTRACT_FLG, '-') FROM <DOMAIN>.PROJECT_INFO WHERE ROWNUM <= 50")
            headers = ["Domain Name", "Description", "Manager", "Type", "Activity Tracking", "Revision", "Wire Tag", "Tag Convention", "Contract"]
            return jsonify({"title": f"Domain Definition ({DOMAIN})", "headers": headers, "rows": rows or []})
        elif mode == "dom_access":
            # Access rights, read-only mirror of File > Domain Definition... > Access
            # PRIVILEGY: 3=Full, 2=Modify, 1=View Only, 0=Access Denied
            gid = request.args.get("group_id")
            if gid:
                gid = int(gid)
                gname = q(f"SELECT USER_GROUP_NAME FROM <DOMAIN>.USER_GROUP WHERE GROUP_ID = {gid}")
                gname = (gname[0][0] if gname and gname[0] else str(gid))
                pau = request.args.get("pau_id")
                mode_map = {"3": "Full", "2": "Modify", "1": "View Only", "0": "Access Denied"}
                if pau:
                    pau = int(pau)
                    rows = q(f"SELECT gp.GROUP_ID, el.ENTITY_NAME, el.ENTITY_LEV, gp.PPAU_ID, NVL(u.UNIT_NUM, '-'), NVL(u.UNIT_NAME, '-'), gp.PRIVILEGY, gp.ENTITY_ID "
                             f"FROM <DOMAIN>.GROUP_PRIVILEGY gp "
                             f"JOIN SPI_DBAMN.ENTITY_LEVEL el ON el.ENTITY_ID = gp.ENTITY_ID "
                             f"LEFT JOIN <DOMAIN>.PLANT_AREA_UNIT u ON u.UNIT_ID = gp.PPAU_ID "
                             f"WHERE gp.GROUP_ID = {gid} AND gp.PPAU_ID = {pau} ORDER BY el.ENTITY_NAME")
                    rows = [[r[0], r[1], r[2], r[3], r[4], r[5], mode_map.get(str(r[6]), str(r[6])), r[7]] for r in (rows or [])]
                    headers = ["Group ID", "Activity", "Level", "PAU ID", "Unit Num", "Unit Name", "Mode", "Entity ID"]
                    return jsonify({"title": f"Access Rights — {gname} @ PAU {pau} ({DOMAIN}.GROUP_PRIVILEGY)",
                                    "headers": headers, "rows": rows or []})
                rows = q(f"SELECT gp.PPAU_ID, NVL(u.UNIT_NUM, '-'), NVL(u.UNIT_NAME, '-'), COUNT(*) "
                         f"FROM <DOMAIN>.GROUP_PRIVILEGY gp "
                         f"LEFT JOIN <DOMAIN>.PLANT_AREA_UNIT u ON u.UNIT_ID = gp.PPAU_ID "
                         f"WHERE gp.GROUP_ID = {gid} GROUP BY gp.PPAU_ID, u.UNIT_NUM, u.UNIT_NAME ORDER BY gp.PPAU_ID")
                headers = ["PAU ID", "Unit Num", "Unit Name", "Activities"]
                return jsonify({"title": f"Access Rights — {gname}: pick a Plant/Area/Unit ({DOMAIN}.GROUP_PRIVILEGY, read-only)",
                                "headers": headers, "rows": rows or []})
            rows = q("SELECT GROUP_ID, USER_GROUP_NAME, NVL(GROUP_LEVEL, ''), NVL(GROUP_NOTE, ''), NVL(DEF_GRP_FLG, '-') FROM <DOMAIN>.USER_GROUP ORDER BY GROUP_ID")
            headers = ["Group ID", "Group Name", "Level", "Notes", "Default"]
            return jsonify({"title": f"Access Rights — pick a group ({DOMAIN}.USER_GROUP)", "headers": headers, "rows": rows or []})
        elif mode == "dom_udt":
            rows = q("SELECT UDT_SUPPORT_ID, RTRIM(NAME), NVL(DESCRIPTION, '-') FROM <DOMAIN>.UDT_SUPPORT1 WHERE UDT_SUPPORT_ID > 0 ORDER BY UDT_SUPPORT_ID")
            headers = ["UDT ID", "Name", "Description"]
            return jsonify({"title": f"UDT Definitions ({DOMAIN}.UDT_SUPPORT1)", "headers": headers, "rows": rows or []})
        elif mode == "dom_udf":
            rows = q(f"SELECT COLUMN_NAME FROM ALL_TAB_COLUMNS WHERE OWNER = '{DOMAIN}' AND TABLE_NAME = 'UDF_COMPONENT' AND COLUMN_NAME LIKE 'UDF!_%' ESCAPE '!' ORDER BY COLUMN_NAME")
            return jsonify({"title": f"UDF Component fields ({DOMAIN}.UDF_COMPONENT)", "headers": ["UDF Column"], "rows": rows or []})
        elif mode == "dom_naming":
            rows = q("SELECT TAG_CONV_TYPE_ID, RTRIM(TAG_CONV_TYPE_NAME), NVL(RTRIM(TAG_CONV_TYPE_DESC), '-') FROM <DOMAIN>.TAG_CONVENTION_TYPE ORDER BY TAG_CONV_TYPE_ID")
            headers = ["Type ID", "Convention Name", "Description"]
            return jsonify({"title": f"Naming Conventions ({DOMAIN}.TAG_CONVENTION_TYPE)", "headers": headers, "rows": rows or []})
        elif mode == "dom_wire_naming":
            rows = q("SELECT WIRE_LABEL_CONV_ID, RTRIM(WIRE_LABEL_CONV_NAME), NVL(RTRIM(WIRE_LABEL_CONV_DESC), '-'), NVL(TO_CHAR(TRIM_FLG), '-'), NVL(RTRIM(USER_NAME), '-') FROM <DOMAIN>.WIRE_LABEL_CONVENTION ORDER BY WIRE_LABEL_CONV_ID")
            headers = ["Conv ID", "Wire Label Convention", "Description", "Trim", "User"]
            return jsonify({"title": f"Wire End Naming Conventions ({DOMAIN}.WIRE_LABEL_CONVENTION)", "headers": headers, "rows": rows or []})
        elif mode == "dom_assign_groups":
            rows = q(f"SELECT u.USER_ID, u.IN_USER_NAME, NVL(g.USER_GROUP_NAME, '-'), NVL(pu.PROJECT_ADMIN_FLG, 'N') FROM <DOMAIN>.INTOOLS_USER u LEFT JOIN <DOMAIN>.PROJECT_USER pu ON u.USER_ID=pu.USER_ID LEFT JOIN <DOMAIN>.USER_GROUP g ON pu.GROUP_ID=g.GROUP_ID ORDER BY u.IN_USER_NAME")
            headers = ["User ID", "SPI Username", "Assigned Group", "Domain Admin"]
            return jsonify({"title": f"Assign Users to Groups ({DOMAIN})", "headers": headers, "rows": rows or []})
        elif mode == "dom_preferences":
            rows = q("SELECT PROJ_NAME, NVL(ACTIV_TRACK_FLG, '-'), NVL(REVISION_FLG, '-'), NVL(CONTRACT_FLG, '-'), NVL(PROJ_TYPE_FLG, '-') FROM <DOMAIN>.PROJECT_INFO WHERE ROWNUM <= 20")
            headers = ["Domain", "Activity Tracking", "Revision Mode", "Contract Flag", "Project Type"]
            return jsonify({"title": f"Preferences Management ({DOMAIN}.PROJECT_INFO)", "headers": headers, "rows": rows or []})
        elif mode == "dom_security":
            rows = q("SELECT GROUP_ID, USER_GROUP_NAME, NVL(GROUP_LEVEL, ''), NVL(DEF_GRP_FLG, '-') FROM <DOMAIN>.USER_GROUP ORDER BY GROUP_ID")
            headers = ["Group ID", "Group Name", "Security Level", "Default"]
            return jsonify({"title": f"Security Options ({DOMAIN}.USER_GROUP)", "headers": headers, "rows": rows or []})
        elif mode == "dom_panel_levels":
            rows = q("SELECT PANEL_LOC_ID, RTRIM(PANEL_LOC_NAME), NVL(RTRIM(PANEL_LOC_DESC), '-') FROM <DOMAIN>.PANEL_LOCATION ORDER BY PANEL_LOC_NAME")
            headers = ["Location ID", "Panel Location", "Description"]
            return jsonify({"title": f"Panel Location Levels ({DOMAIN}.PANEL_LOCATION)", "headers": headers, "rows": rows or []})
        elif mode == "dom_audit":
            # DATE_TIME is CHAR (pre-formatted), not DATE — never TO_CHAR it.
            rows = q("SELECT RTRIM(TABLE_NAME), RTRIM(COL_NAME), NVL(OLD_VALUE, '-'), NVL(NEW_VALUE, '-'), NVL(USER_NAME, '-'), RTRIM(DATE_TIME) FROM <DOMAIN>.CHANGES_LOG ORDER BY DATE_TIME DESC, SEQ_NUM DESC")
            headers = ["Table", "Column", "Old Value", "New Value", "By", "At"]
            return jsonify({"title": f"Audit Trail ({DOMAIN}.CHANGES_LOG, newest first)", "headers": headers, "rows": rows or []})
    except Exception as e:
        app.logger.error(f"Admin data mode={mode} error: {e}")
        return jsonify({"error": f"Database error: {str(e)}", "mode": mode, "headers": [], "rows": []}), 500
    return jsonify({"error": "Mode tidak dikenal"}), 400


@app.get("/api/admin/export")
def api_admin_export():
    sys_admin = bool(session.get("sys_admin", False))
    proj_admin = bool(session.get("proj_admin", False))
    if not (sys_admin or proj_admin):
        return jsonify({"error": "Akses Ditolak: Hak akses Administrator diperlukan."}), 403

    mode = request.args.get("mode", "")
    res = api_admin_data()
    if isinstance(res, tuple):
        return res
    data = res.get_json() or {}
    if data.get("error"):
        return jsonify(data), 400
    title = data.get("title", "Admin_Export")
    headers = data.get("headers", [])
    rows = data.get("rows", [])
    safe_fn = re.sub(r'[^a-zA-Z0-9_]', '_', mode) + f"_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    fn_out, url_out, _ = generate_export_file(safe_fn, 'xlsx', title, headers, rows)
    return redirect(url_out)


# ------------------------------------------------------------ UI Icons & CSS styling
ICONS = {
    'strip_v': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="4.5" y="1.5" width="7" height="13" fill="#ffffff" stroke="#495057" stroke-width="1"/><line x1="6.2" y1="4.5" x2="9.8" y2="4.5" stroke="#868e96" stroke-width="0.7"/><line x1="6.2" y1="7.5" x2="9.8" y2="7.5" stroke="#868e96" stroke-width="0.7"/><line x1="6.2" y1="10.5" x2="9.8" y2="10.5" stroke="#868e96" stroke-width="0.7"/></svg>',
    'strip_pin': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="3.5" width="12" height="9" fill="#868e96" stroke="#212529" stroke-width="1"/><line x1="4.6" y1="5" x2="4.6" y2="11" stroke="#212529" stroke-width="0.9"/><line x1="7.4" y1="5" x2="7.4" y2="11" stroke="#212529" stroke-width="0.9"/><line x1="10.2" y1="5" x2="10.2" y2="11" stroke="#212529" stroke-width="0.9"/></svg>',
    'apparatus_y': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3" y="2.5" width="10" height="11" fill="#e9ecef" stroke="#495057" stroke-width="1"/><rect x="3" y="2.5" width="10" height="3" fill="#ffd43b" stroke="#495057" stroke-width="0.6"/><circle cx="5.6" cy="8.4" r="0.8" fill="#495057"/><circle cx="8" cy="8.4" r="0.8" fill="#495057"/><circle cx="10.4" cy="8.4" r="0.8" fill="#495057"/><circle cx="5.6" cy="11" r="0.8" fill="#495057"/><circle cx="8" cy="11" r="0.8" fill="#495057"/><circle cx="10.4" cy="11" r="0.8" fill="#495057"/></svg>',
    'slot_w': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="4" width="12" height="8" fill="#ffffff" stroke="#212529" stroke-width="1"/><line x1="4.5" y1="4" x2="4.5" y2="12" stroke="#2b8a3e" stroke-width="1.6"/><line x1="7.5" y1="4" x2="7.5" y2="12" stroke="#2b8a3e" stroke-width="1.6"/><line x1="10.5" y1="4" x2="10.5" y2="12" stroke="#2b8a3e" stroke-width="1.6"/></svg>',
    'close': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="2" width="8" height="12" fill="#2a9d8f" stroke="#264653" stroke-width="1"/><line x1="10" y1="4" x2="15" y2="9" stroke="#e63946" stroke-width="2"/><line x1="15" y1="4" x2="10" y2="9" stroke="#e63946" stroke-width="2"/></svg>',
    'plant': '<svg class="spi-ic" viewBox="0 0 16 16"><rect class="ic-dark" x="6" y="1.5" width="1.6" height="7" fill="#222"/><rect class="ic-dark" x="9" y="1.5" width="1.6" height="7" fill="#222"/><path class="ic-dark" d="M1.5 14.5V10h3v-2h3v6.5ZM6.5 14.5V7.5h8v7Z" fill="#222" stroke="#111" stroke-width="0.4"/></svg>',
    'area': '<svg class="spi-ic" viewBox="0 0 16 16"><rect class="ic-dark" x="6" y="1.5" width="1.4" height="6" fill="#222"/><path class="ic-dark" d="M1.5 14.5V10h3V8h3.5v6.5Z" fill="#222" stroke="#111" stroke-width="0.4"/><rect x="9" y="2" width="1.4" height="6" fill="#e88"/><path d="M8 7.5h6.5v7H8Z" fill="#f4a6ac" stroke="#4a2024" stroke-width="0.8"/></svg>',
    'unit': '<svg class="spi-ic" viewBox="0 0 16 16"><rect class="ic-dark" x="4" y="2" width="1.5" height="7" fill="#222"/><path class="ic-dark" d="M1.5 14.5 3.5 10h10v4.5Z" fill="#222" stroke="#111" stroke-width="0.4"/><rect class="ic-dark" x="6.5" y="6" width="5.5" height="4.5" fill="#222" stroke="#111" stroke-width="0.4"/><circle cx="9" cy="8.2" r="0.7" fill="#fff"/><circle cx="4.6" cy="11.6" r="0.7" fill="#fff"/><circle cx="8.5" cy="11.6" r="0.7" fill="#fff"/><circle cx="12.4" cy="11.6" r="0.7" fill="#fff"/></svg>',
    'open_lower': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M1 4 L6 4 L8 6 L15 6 L15 14 L1 14 Z" fill="#ffd166" stroke="#e09f3e" stroke-width="1"/><path d="M8 13 L8 8 M5 10 L8 7 L11 10" stroke="#2a9d8f" stroke-width="2" fill="none"/></svg>',
    'reports': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="1" width="11" height="14" fill="#fff" stroke="#495057" stroke-width="1"/><path d="M5 8 L7 10 L12 5" stroke="#2a9d8f" stroke-width="2" fill="none"/></svg>',
    'ede': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="1" width="14" height="14" rx="1" fill="#fff" stroke="#4682B4" stroke-width="1.2"/><rect x="1" y="1" width="14" height="4" fill="#007acc"/><line x1="1" y1="8" x2="15" y2="8" stroke="#adb5bd"/><line x1="1" y1="11" x2="15" y2="11" stroke="#adb5bd"/><line x1="6" y1="5" x2="6" y2="15" stroke="#adb5bd"/><line x1="11" y1="5" x2="11" y2="15" stroke="#adb5bd"/></svg>',
    'index': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="1" width="12" height="14" rx="1" fill="#f8f9fa" stroke="#495057" stroke-width="1.2"/><rect x="13" y="2" width="3" height="2" fill="#e63946"/><rect x="13" y="5" width="3" height="2" fill="#ffd166"/><rect x="13" y="8" width="3" height="2" fill="#06d6a0"/><rect x="13" y="11" width="3" height="2" fill="#118ab2"/><line x1="3" y1="4" x2="10" y2="4" stroke="#495057"/><line x1="3" y1="7" x2="10" y2="7" stroke="#adb5bd"/><line x1="3" y1="10" x2="8" y2="10" stroke="#adb5bd"/></svg>',
    'spec': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="1" width="11" height="14" fill="#fff" stroke="#333" stroke-width="1.2"/><line x1="4" y1="4" x2="10" y2="4" stroke="#d90429" stroke-width="1.5"/><line x1="4" y1="7" x2="11" y2="7" stroke="#666"/><line x1="4" y1="9" x2="11" y2="9" stroke="#666"/><line x1="4" y1="11" x2="8" y2="11" stroke="#666"/><polygon points="12,11 15,14 14,15 11,12" fill="#d90429"/></svg>',
    'wiring': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="3" width="5" height="10" fill="#6c757d" stroke="#343a40" stroke-width="1"/><circle cx="3.5" cy="5.5" r="1" fill="#fff"/><circle cx="3.5" cy="8" r="1" fill="#fff"/><circle cx="3.5" cy="10.5" r="1" fill="#fff"/><path d="M6 5.5 C9 5.5, 10 4, 15 4" stroke="#007acc" stroke-width="1.8" fill="none"/><path d="M6 8 C9 8, 10 8, 15 8" stroke="#f77f00" stroke-width="1.8" fill="none"/><path d="M6 10.5 C9 10.5, 10 12, 15 12" stroke="#fcbf49" stroke-width="1.8" fill="none"/></svg>',
    'process': '<svg class="spi-ic" viewBox="0 0 16 16"><line x1="1" y1="11" x2="15" y2="11" stroke="#495057" stroke-width="2"/><circle cx="8" cy="5" r="4.5" fill="#52b788" stroke="#2d6a4f" stroke-width="1"/><line x1="8" y1="9.5" x2="8" y2="11" stroke="#2d6a4f" stroke-width="1.5"/><text x="8" y="7.5" font-size="5" font-family="Arial" font-weight="bold" fill="#fff" text-anchor="middle">P</text></svg>',
    'calc': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="1" width="12" height="14" rx="2" fill="#ced4da" stroke="#495057" stroke-width="1.2"/><rect x="4" y="3" width="8" height="3" fill="#343a40"/><line x1="5" y1="8" x2="7" y2="8" stroke="#007acc" stroke-width="1.5"/><line x1="9" y1="8" x2="11" y2="8" stroke="#007acc" stroke-width="1.5"/><line x1="5" y1="11" x2="7" y2="11" stroke="#333" stroke-width="1.5"/><line x1="9" y1="11" x2="11" y2="11" stroke="#2d6a4f" stroke-width="1.5"/></svg>',
    'loop': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M1 9 H8.5 C5 8 5 3 9.5 2 C13 1.5 15 4 14 7 C13.5 9 12 10 10.5 9.8" fill="none" stroke="#1d5f9e" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/><polygon points="9.3,8.2 12.2,9.6 9.8,11.4" fill="#1d5f9e"/></svg>',
    'hookup': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M2 13 L2 5 L7 5 L7 8 L13 8 L13 13" fill="none" stroke="#e09f3e" stroke-width="2"/><circle cx="13" cy="13" r="2" fill="#d90429"/><circle cx="2" cy="13" r="2" fill="#333"/><line x1="7" y1="5" x2="11" y2="2" stroke="#999" stroke-width="1.5"/></svg>',
    'binder': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="2" width="10" height="13" rx="1" fill="#1d3557" stroke="#0d1b2a" stroke-width="1"/><rect x="4" y="1" width="9" height="12" fill="#fff" stroke="#adb5bd" stroke-width="1"/><line x1="6" y1="4" x2="11" y2="4" stroke="#007acc"/><line x1="6" y1="7" x2="11" y2="7" stroke="#adb5bd"/><line x1="6" y1="9" x2="9" y2="9" stroke="#adb5bd"/></svg>',
    'calib': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6.5" fill="#f8f9fa" stroke="#343a40" stroke-width="1.3"/><line x1="8" y1="2" x2="8" y2="3.5" stroke="#333"/><line x1="14" y1="8" x2="12.5" y2="8" stroke="#333"/><line x1="2" y1="8" x2="3.5" y2="8" stroke="#333"/><line x1="8" y1="8" x2="11" y2="4.5" stroke="#d90429" stroke-width="1.5"/><circle cx="8" cy="8" r="1.5" fill="#333"/></svg>',
    'maint': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M3 13 L8 8 L10 10 L5 15 Z" fill="#6c757d"/><path d="M12 2 C10 2, 9 3, 9 4 L11 6 L8 9 L10 11 L13 8 L15 10 C16 9, 16 7, 15 5 C14 5, 13 6, 12 5 C11 4, 12 3, 12 2 Z" fill="#495057"/></svg>',
    'ddp': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="4" y="4" width="8" height="8" fill="#e9ecef" stroke="#343a40" stroke-width="1.2"/><line x1="1" y1="8" x2="4" y2="8" stroke="#d90429" stroke-width="1.2"/><line x1="12" y1="8" x2="15" y2="8" stroke="#d90429" stroke-width="1.2"/><line x1="1" y1="6" x2="1" y2="10" stroke="#d90429" stroke-width="1.2"/><line x1="15" y1="6" x2="15" y2="10" stroke="#d90429" stroke-width="1.2"/></svg>',
    'help': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="8" cy="8" r="7" fill="#0077b6"/><text x="8" y="12" font-size="11" font-weight="bold" font-family="Arial" fill="#fff" text-anchor="middle">?</text></svg>',
    'tfolder': '<svg class="spi-ic tfolder" viewBox="0 0 16 16"><path d="M1 3.5 L1 13 L15 13 L15 5 L7 5 L5.8 3.5 Z" fill="#FFD76B" stroke="#8a6d1f" stroke-width="1"/><path d="M1 6.5 L15 6.5 L15 13 L1 13 Z" fill="#FFE9A8" stroke="#8a6d1f" stroke-width="0.8"/></svg>',
        'refroot': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="6.6" cy="6.6" r="4.2" fill="#ffffff" stroke="#0b1020" stroke-width="1"/><path d="M9.6 9.6 L13.8 13.8" stroke="#8a6d1f" stroke-width="1.8" stroke-linecap="round"/></svg>',
        'hooklib': '<svg class="spi-ic" viewBox="0 0 16 16">'
                  '<rect x="2" y="3" width="12" height="3" rx="0.6" fill="#ffffff" stroke="#1f4e79" stroke-width="0.7"/>'
                  '<rect x="2" y="6.5" width="12" height="3" rx="0.6" fill="#ffffff" stroke="#1f4e79" stroke-width="0.7"/>'
                  '<rect x="2" y="10" width="12" height="3" rx="0.6" fill="#ffffff" stroke="#1f4e79" stroke-width="0.7"/>'
                  '<path d="M8 1.4 v13.2" stroke="#1f4e79" stroke-width="0.8"/>'
                  '<path d="M12.4 1.8 a2.1 2.1 0 1 1 -0.02 0" fill="none" stroke="#8a6d1f" stroke-width="0.9"/>'
                  '</svg>',

'tfolder_open': '<svg class="spi-ic tfolder" viewBox="0 0 16 16"><path d="M1 3.5 L7 3.5 L8.2 5 L15 5 L13.2 7 L3.5 7 L1.6 13 L1 13 Z" fill="#FFD76B" stroke="#8a6d1f" stroke-width="1"/><path d="M2.8 8.5 L15 8.5 L12.6 13 L0.9 13 Z" fill="#FFE9A8" stroke="#8a6d1f" stroke-width="0.8"/></svg>',
    'doc': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M3 1.5 L10 1.5 L13 4.5 L13 14.5 L3 14.5 Z" fill="#ffffff" stroke="#495057" stroke-width="1"/><path d="M10 1.5 L10 4.5 L13 4.5" fill="#dee2e6" stroke="#495057" stroke-width="0.8"/><line x1="5" y1="7" x2="11" y2="7" stroke="#adb5bd"/><line x1="5" y1="9.5" x2="11" y2="9.5" stroke="#adb5bd"/><line x1="5" y1="12" x2="9" y2="12" stroke="#adb5bd"/></svg>',
    'cable': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="4.5" y="4.4" width="5.2" height="7.2" rx="1" fill="#1d5f9e" stroke="#0d3b66" stroke-width="0.7"/><rect x="9.1" y="6" width="2.3" height="4" fill="#d9e2ec" stroke="#7b8794" stroke-width="0.6"/><rect x="11.2" y="5.3" width="3.5" height="5.4" rx="0.8" fill="#adb5bd" stroke="#495057" stroke-width="0.7"/><line x1="12.2" y1="6.5" x2="12.2" y2="9.5" stroke="#f8f9fa" stroke-width="0.8"/><line x1="13.5" y1="6.5" x2="13.5" y2="9.5" stroke="#f8f9fa" stroke-width="0.8"/></svg>',
    'cable_type': '<svg class="spi-ic" viewBox="0 0 16 16" shape-rendering="crispEdges"><circle cx="8" cy="8" r="7.5" fill="#a6ebf9" stroke="#000" stroke-width="0.5"/><g stroke="#000" stroke-width="0.3" stroke-linecap="butt" stroke-linejoin="round"><path d="M3.8 3.5 L3.8 9" stroke="#17b938" stroke-width="0.8"/><path d="M5.2 3.5 L5.2 9" stroke="#fff" stroke-width="0.8"/><line x1="4.1" y1="5" x2="4.9" y2="5" stroke="#17b938" stroke-width="0.3"/><line x1="4.1" y1="7" x2="4.9" y2="7" stroke="#fff" stroke-width="0.3"/><circle cx="4.2" cy="6" r="0.35" fill="#b87333"/><circle cx="4.8" cy="6" r="0.35" fill="#b87333"/><circle cx="4.5" cy="8" r="0.35" fill="#c0c0c0"/></g><g stroke="#000" stroke-width="0.3" stroke-linecap="butt" stroke-linejoin="round"><path d="M6.5 3.5 L6.5 10 L7.5 10 L7.5 3.5 Z" fill="#2a2a2a"/><path d="M7.5 3.5 L8.5 3.5 L9.5 10 L8.5 10 Z" fill="#f23827"/><rect x="6.5" y="10" width="3" height="5" fill="#ccc" stroke="#999" stroke-width="0.3"/><line x1="6.5" y1="11" x2="9.5" y2="11"/><line x1="6.5" y1="12" x2="9.5" y2="12"/><line x1="6.5" y1="13" x2="9.5" y2="13"/><line x1="6.5" y1="14" x2="9.5" y2="14"/><circle cx="6.8" cy="6" r="0.25" fill="#b87333"/><circle cx="7.2" cy="6" r="0.25" fill="#b87333"/><circle cx="8.8" cy="8" r="0.25" fill="#b87333"/><circle cx="9.2" cy="8" r="0.25" fill="#b87333"/></g><g stroke="#000" stroke-width="0.3" stroke-linecap="butt" stroke-linejoin="round"><path d="M11 3.5 L11 9 L12 9 L12 3.5 Z" fill="#3b82f6"/><path d="M12 3.5 L13 3.5 L13 9 L12 9 Z" fill="#fac15"/><rect x="11" y="9" width="2" height="6" fill="#6b6b6b" stroke="#444" stroke-width="0.3"/><line x1="11.2" y1="10" x2="11.2" y2="14"/><line x1="11.8" y1="10" x2="11.8" y2="14"/><line x1="12.4" y1="10" x2="12.4" y2="14"/><circle cx="11.3" cy="6" r="0.25" fill="#c0c0c0"/><circle cx="11.7" cy="6" r="0.25" fill="#c0c0c0"/><circle cx="12.3" cy="6" r="0.25" fill="#c0c0c0"/><circle cx="12.7" cy="6" r="0.25" fill="#c0c0c0"/></g></svg>',
    'equip': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3" y="4" width="10" height="8" rx="1.5" fill="#3aa655" stroke="#1e5c2e" stroke-width="1"/><line x1="3" y1="7" x2="13" y2="7" stroke="#1e5c2e" stroke-width="0.8"/><path d="M6 13 L8 15 L11 11" fill="none" stroke="#ffd76b" stroke-width="1.6"/><line x1="5" y1="2" x2="11" y2="2" stroke="#1e5c2e" stroke-width="1.2"/></svg>',
    'linepipe': '<svg class="spi-ic" viewBox="0 0 16 16"><line x1="1" y1="8" x2="15" y2="8" stroke="#264653" stroke-width="2.4"/><line x1="1" y1="6.2" x2="15" y2="6.2" stroke="#9db4c0" stroke-width="0.7"/><rect x="6.6" y="5" width="2.8" height="6" fill="#e9c46a" stroke="#264653" stroke-width="0.7"/></svg>',
    'hookupdoc': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M3 1.5 L10 1.5 L13 4.5 L13 14.5 L3 14.5 Z" fill="#dbeafe" stroke="#1e3a8a" stroke-width="1"/><path d="M10 1.5 L10 4.5 L13 4.5" fill="#bfdbfe" stroke="#1e3a8a" stroke-width="0.8"/><text x="10.4" y="12.6" font-size="9" font-weight="bold" font-family="Arial" fill="#dc2626">?</text></svg>',
    'panelbox': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2.5" y="2.5" width="11" height="11" rx="1" fill="#343a40" stroke="#111" stroke-width="1"/><path d="M5 8 L7.2 10.2 L11 5.6" fill="none" stroke="#ffd76b" stroke-width="1.8"/><line x1="5" y1="5" x2="8" y2="5" stroke="#6c757d"/></svg>',
    'ctrlbox': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="2.5" width="13" height="11" rx="1" fill="#f4d35e" stroke="#6b5a12" stroke-width="1"/><line x1="1.5" y1="6.2" x2="14.5" y2="6.2" stroke="#6b5a12" stroke-width="0.8"/><line x1="1.5" y1="9.8" x2="14.5" y2="9.8" stroke="#6b5a12" stroke-width="0.8"/><circle cx="12.6" cy="4.3" r="1.5" fill="#d90429" stroke="#7f1d1d" stroke-width="0.5"/></svg>',
    'query': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="7" cy="7" r="5" fill="#e9ecef" stroke="#264653" stroke-width="1.4"/><line x1="10.6" y1="10.6" x2="14.5" y2="14.5" stroke="#264653" stroke-width="1.8"/></svg>',
    'macro': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="2" width="9" height="11" fill="#e9ecef" stroke="#495057" stroke-width="0.9"/><rect x="5" y="4" width="9" height="11" fill="#fff" stroke="#264653" stroke-width="1"/><line x1="7" y1="7" x2="12" y2="7" stroke="#007acc"/><line x1="7" y1="9.5" x2="12" y2="9.5" stroke="#adb5bd"/><circle cx="12" cy="12.6" r="2" fill="#e63946"/></svg>',
    'typical': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M3 1.5 L10 1.5 L13 4.5 L13 14.5 L3 14.5 Z" fill="#fff3cd" stroke="#8a6d1f" stroke-width="1"/><path d="M10 1.5 L10 4.5 L13 4.5" fill="#ffe9a8" stroke="#8a6d1f" stroke-width="0.8"/><path d="M8 6.4 L8.9 8.2 L10.9 8.4 L9.4 9.6 L9.8 11.6 L8 10.5 L6.2 11.6 L6.6 9.6 L5.1 8.4 L7.1 8.2 Z" fill="#e63946"/></svg>',
    'electrical': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M9 1 L4 9 L7.5 9 L6.5 15 L12 6.5 L8.5 6.5 Z" fill="#ffd60a" stroke="#8a6d1f" stroke-width="0.9"/></svg>',
    'cs_tag': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2.5" y="2" width="11" height="12" fill="#ffffff" stroke="#495057" stroke-width="1"/><rect x="2.5" y="2" width="11" height="2.6" fill="#4a82c0" stroke="#495057" stroke-width="0.5"/><line x1="4.5" y1="7" x2="11.5" y2="7" stroke="#adb5bd" stroke-width="0.6"/><line x1="4.5" y1="9.4" x2="11.5" y2="9.4" stroke="#adb5bd" stroke-width="0.6"/><rect x="4" y="9.4" width="4.6" height="4" fill="#f0c020" stroke="#8a6a00" stroke-width="0.6"/><path d="M5 9.4 L5 8.2 A1.4 1.4 0 0 1 7.8 8.2 L7.8 9.4" fill="none" stroke="#8a6a00" stroke-width="0.9"/></svg>',
    'doc_lock': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3.5" y="1.8" width="10" height="10.4" rx="1" fill="#ffffff" stroke="#1d6fb8" stroke-width="1"/><path d="M9.6 1.8 L13.5 1.8 L13.5 5.7 Z" fill="#1d6fb8"/><circle cx="8.5" cy="7" r="2.2" fill="none" stroke="#e63946" stroke-width="1.2"/><line x1="10.1" y1="5.4" x2="6.9" y2="8.6" stroke="#e63946" stroke-width="1.2"/><path d="M2.2 9.4 L2.2 7.9 A1.6 1.6 0 0 1 5.4 7.9 L5.4 9.4" fill="none" stroke="#868e96" stroke-width="1"/><rect x="1.3" y="9.4" width="5" height="4.4" rx="0.8" fill="#ffd43b" stroke="#8a6d1f" stroke-width="0.6"/></svg>',
    'loop_arrow': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M1 9 H8.5 C5 8 5 3 9.5 2 C13 1.5 15 4 14 7 C13.5 9 12 10 10.5 9.8" fill="none" stroke="#1d5f9e" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/><polygon points="9.3,8.2 12.2,9.6 9.8,11.4" fill="#1d5f9e"/></svg>',
    'domroot': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M1 3h5l2 2h6v7H1Z" fill="#f4b41a" stroke="#a86a0a" stroke-width="0.8"/><rect x="2" y="6" width="11" height="5" fill="#ffe27a"/><circle cx="10" cy="10" r="3" fill="#e8f4f8" stroke="#4a5568" stroke-width="0.8"/><line x1="12" y1="12" x2="15" y2="15" stroke="#8d5b28" stroke-width="1.8" stroke-linecap="round"/></svg>',
    'tfolder_f': '<svg class="spi-ic tfolder" viewBox="0 0 16 16"><path d="M1 3.5 L1 13 L15 13 L15 5 L7 5 L5.8 3.5 Z" fill="#FFD76B" stroke="#8a6d1f" stroke-width="1"/><path d="M1 6.5 L15 6.5 L15 13 L1 13 Z" fill="#FFE9A8" stroke="#8a6d1f" stroke-width="0.8"/><path class="ic-dark" d="M0.4 9.5 L5.2 9.5 L3.4 12.3 L3.4 15 L2.2 14.2 L2.2 12.3 Z" fill="#333" stroke="#111" stroke-width="0.4"/></svg>',
    'doc_ok': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M4 1.5 L10.5 1.5 L13.5 4.5 L13.5 14.5 L4 14.5 Z" fill="#ffffff" stroke="#495057" stroke-width="1"/><path d="M10.5 1.5 L10.5 4.5 L13.5 4.5" fill="#dee2e6" stroke="#495057" stroke-width="0.8"/><line x1="5.5" y1="7" x2="12" y2="7" stroke="#adb5bd"/><line x1="5.5" y1="9.5" x2="12" y2="9.5" stroke="#adb5bd"/><line x1="5.5" y1="12" x2="10" y2="12" stroke="#adb5bd"/><path d="M0.4 8.5 L2.2 10.3 L4.6 6" fill="none" stroke="#1d6fb8" stroke-width="1.6"/></svg>',
    'panel': '<svg class="spi-ic" viewBox="0 0 16 16"><rect class="ic-dark" x="2.5" y="2.5" width="11.5" height="11" rx="1" fill="#2b2f36" stroke="#111" stroke-width="0.8"/><rect x="3.2" y="3.3" width="10" height="1.2" fill="#ffffff" opacity="0.25"/><rect x="4" y="5.4" width="8.5" height="1.6" fill="#d90429"/><rect x="4" y="7.6" width="8.5" height="1.6" fill="#2a9d8f"/><rect x="4" y="9.8" width="8.5" height="1.6" fill="#1d6fb8"/><path d="M0.3 8.5 L1.8 10 L4 6.2" fill="none" stroke="#1d6fb8" stroke-width="1.4"/></svg>',

    'tag': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M1.6 2.6 L9 2.6 L14 7.6 L8.6 12.8 L1.6 5.8 Z" fill="#ffe3e3" stroke="#e06666" stroke-width="1.1"/><circle cx="4.6" cy="5.2" r="1.4" fill="#ffffff" stroke="#e06666" stroke-width="0.7"/></svg>',
    'cs_tag': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="3.5" width="13" height="11" rx="1" fill="#ffffff" stroke="#1d6fb8" stroke-width="1.1"/><path d="M9.2 3.5 L14.5 3.5 L14.5 8.8 Z" fill="#1d6fb8"/><rect x="3.6" y="6.2" width="7.4" height="4.4" fill="#ffffff" stroke="#8fa9c4" stroke-width="0.6"/><path d="M2 10.4 L7 10.4 L5.2 12.5 L5.2 14.9 L4 14.2 L4 12.5 Z" fill="#e6b422" stroke="#8a6d1f" stroke-width="0.5"/></svg>',
    'cs_tag_slash': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M0.6 5.4 L3.6 3.2 L3.6 7.6 Z" fill="#2a9d8f"/><rect x="3.2" y="3.2" width="11" height="7.6" rx="1" fill="#1d6fb8" stroke="#0b3d6b" stroke-width="0.8"/><circle cx="8.7" cy="7" r="2.3" fill="none" stroke="#e63946" stroke-width="1.4"/><line x1="10.1" y1="5.6" x2="7.3" y2="8.4" stroke="#e63946" stroke-width="1.4"/></svg>',
    'doc_cascade': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M6.5 9.6 L1.2 12.7 L6.5 15.8 Z" fill="#2a9d8f" stroke="#1e6f66" stroke-width="0.4"/><path d="M5 1.5 L12 1.5 L15 4.5 L15 13.5 L5 13.5 Z" fill="#ffffff" stroke="#c8a44a" stroke-width="1"/><path d="M12 1.5 L12 4.5 L15 4.5" fill="#f1f3f5" stroke="#c8a44a" stroke-width="0.6"/><line x1="6.6" y1="6.4" x2="13.4" y2="6.4" stroke="#adb5bd"/><line x1="6.6" y1="9" x2="13.4" y2="9" stroke="#adb5bd"/></svg>',
    'spec_form': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M3.4 1.5 L10.4 1.5 L13.8 5 L13.8 12.6 L3.4 12.6 Z" fill="#ffffff" stroke="#495057" stroke-width="1"/><line x1="5" y1="5.2" x2="12.2" y2="5.2" stroke="#adb5bd"/><line x1="5" y1="7.4" x2="12.2" y2="7.4" stroke="#adb5bd"/><line x1="5" y1="9.6" x2="8.8" y2="9.6" stroke="#adb5bd"/><text x="0.9" y="13.6" font-size="9" font-weight="bold" font-family="Arial" fill="#1d6fb8">?</text><rect x="10" y="9.4" width="5.4" height="4.4" fill="#ffd76b" stroke="#8a6d1f" stroke-width="0.5"/></svg>',
    'spec_root': '<svg class="spi-ic tfolder" viewBox="0 0 16 16"><path d="M1 3.5 L1 13 L15 13 L15 5 L7 5 L5.8 3.5 Z" fill="#FFD76B" stroke="#8a6d1f" stroke-width="1"/><path d="M6 6.6 L13 6.6 L13 14 L6 14 Z" fill="#ffffff" stroke="#495057" stroke-width="0.7"/><line x1="7.2" y1="8.8" x2="11.8" y2="8.8" stroke="#adb5bd"/><line x1="7.2" y1="11" x2="11.8" y2="11" stroke="#adb5bd"/></svg>',
    'strip': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M4 12.4 L2.2 14.2 L4 14.2 Z" fill="#ffffff" stroke="#111" stroke-width="0.5"/><rect x="4" y="1.6" width="8" height="12.8" fill="#ffffff" stroke="#111" stroke-width="1"/><line x1="4" y1="5.9" x2="12" y2="5.9" stroke="#111" stroke-width="0.8"/><line x1="4" y1="10.1" x2="12" y2="10.1" stroke="#111" stroke-width="0.8"/></svg>',
    'strip_h': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="4" width="13" height="8" fill="#ffffff" stroke="#495057" stroke-width="1"/><rect x="1.5" y="4" width="13" height="2.6" fill="#ffd43b" stroke="#495057" stroke-width="0.6"/><line x1="3.2" y1="8.4" x2="12.8" y2="8.4" stroke="#868e96" stroke-width="0.7"/><line x1="3.2" y1="10.4" x2="12.8" y2="10.4" stroke="#868e96" stroke-width="0.7"/></svg>',
    'apparatus': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="4" y="2" width="8" height="5" fill="#d0bfff" stroke="#5f3dc4" stroke-width="0.9"/><rect x="4" y="7.5" width="8" height="6.5" fill="#ffffff" stroke="#5f3dc4" stroke-width="0.9"/><line x1="5.5" y1="10.4" x2="10.5" y2="10.4" stroke="#868e96" stroke-width="0.7"/></svg>',
    'apparatus_rack': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="4.2" width="12" height="1.8" fill="#ced4da" stroke="#495057" stroke-width="0.5"/><rect x="2" y="7" width="12" height="1.8" fill="#ced4da" stroke="#495057" stroke-width="0.5"/><rect x="2" y="9.8" width="12" height="1.8" fill="#ced4da" stroke="#495057" stroke-width="0.5"/></svg>',
    'terminal': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2.4" y="4.8" width="11.2" height="6.4" fill="#ffffff" stroke="#111" stroke-width="0.6"/><line x1="2.4" y1="4.8" x2="13.6" y2="4.8" stroke="#111" stroke-width="1.6"/><line x1="2.4" y1="11.2" x2="13.6" y2="11.2" stroke="#111" stroke-width="1.6"/></svg>',
    'channel': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="4" y="1.6" width="8" height="12.8" fill="#e9ecef" stroke="#111" stroke-width="1"/><rect x="4" y="1.6" width="2.2" height="12.8" fill="#69db7c" stroke="#111" stroke-width="0.5"/><line x1="6.2" y1="5.9" x2="12" y2="5.9" stroke="#111" stroke-width="0.8"/><line x1="6.2" y1="10.1" x2="12" y2="10.1" stroke="#111" stroke-width="0.8"/></svg>',
    'wiring_equip': '<svg class="spi-ic" viewBox="0 0 16 16" shape-rendering="crispEdges"><path d="M2 6 L8 3 L14 6 L8 9 Z" fill="#999" stroke="#666" stroke-width="0.7"/><path d="M2 6 L8 9 L8 13 L2 10 Z" fill="#bbb" stroke="#666" stroke-width="0.7"/><path d="M14 6 L8 9 L8 13 L14 10 Z" fill="#777" stroke="#666" stroke-width="0.7"/><line x1="5" y1="4.5" x2="11" y2="7.5" stroke="#555" stroke-width="0.5"/><line x1="8" y1="3" x2="8" y2="9" stroke="#555" stroke-width="0.5"/><line x1="11" y1="4.5" x2="5" y2="7.5" stroke="#555" stroke-width="0.5"/><path d="M1 4 L2.5 4.5 L2.5 6" fill="none" stroke="#1d6fb8" stroke-width="1.2" stroke-linecap="round"/><path d="M13.5 3 L13.5 4.5 L15 5" fill="none" stroke="#d90429" stroke-width="1.2" stroke-linecap="round"/></svg>',
    'jb': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="1.5" width="13" height="14" rx="1" fill="#7a7d84" stroke="#2b2d31" stroke-width="0.8"/><rect x="3" y="3" width="10" height="11" fill="#4b4e54"/><rect x="4" y="4" width="8" height="9" fill="#c8b828"/><line x1="8" y1="4" x2="8" y2="13" stroke="#242204" stroke-width="0.7"/><line x1="4" y1="6.5" x2="12" y2="6.5" stroke="#242204" stroke-width="0.7"/><line x1="4" y1="8.5" x2="12" y2="8.5" stroke="#242204" stroke-width="0.7"/><line x1="4" y1="10.5" x2="12" y2="10.5" stroke="#242204" stroke-width="0.7"/></svg>',
    'mr': '<svg class="spi-ic" viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="0.5" y="0.5" width="15" height="15" fill="#cfe9f2"/><rect x="3.2" y="1.8" width="9.6" height="12.4" fill="#0b0b0b" stroke="#111" stroke-width="0.8"/><g fill="#d6d64a"><rect x="4" y="2.6" width="1.8" height="10.8"/><rect x="10.2" y="2.6" width="1.8" height="10.8"/></g><g stroke="#fff" stroke-width="1.1" stroke-linecap="round"><line x1="6.4" y1="4.2" x2="9.6" y2="7.8"/><line x1="9.6" y1="4.2" x2="6.4" y2="7.8"/><line x1="6.4" y1="7.8" x2="9.6" y2="11.4"/><line x1="9.6" y1="7.8" x2="6.4" y2="11.4"/></g><g stroke="#2233d6" stroke-width="1.3" stroke-linecap="round"><line x1="3.2" y1="4.5" x2="0.5" y2="7.5"/><line x1="12.8" y1="4.5" x2="15.5" y2="7.5"/></g></svg>',
    'cabinet': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="1.5" width="13" height="14" rx="1" fill="#8d9299" stroke="#1f2124" stroke-width="0.8"/><rect x="3" y="3" width="8" height="11" fill="#cacdd3" stroke="#4c5158" stroke-width="0.6"/><rect x="12" y="2" width="2" height="13" fill="#3a3d42"/><line x1="10" y1="8" x2="10" y2="9" stroke="#1f2124" stroke-width="1.2"/></svg>',
    'device_panel': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="7" y="4" width="7" height="7" fill="#e9ecef" stroke="#495057" stroke-width="0.7"/><line x1="9.3" y1="4" x2="9.3" y2="11" stroke="#868e96" stroke-width="0.5"/><line x1="11.6" y1="4" x2="11.6" y2="11" stroke="#868e96" stroke-width="0.5"/><circle cx="6.5" cy="7.5" r="4.6" fill="#66d9e8" stroke="#0c8599" stroke-width="1"/></svg>',
    'panel_fit': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" fill="#00c2c7" stroke="#0b7285" stroke-width="1.1"/><circle cx="8" cy="8" r="2.4" fill="#ffffff" opacity="0.75"/></svg>',
    'dcs': '<svg class="spi-ic" viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="0.5" y="0.5" width="15" height="15" fill="#777" stroke="#333" stroke-width="1"/><line x1="7.5" y1="0.5" x2="7.5" y2="15.5" stroke="#333" stroke-width="1"/><rect x="1" y="1" width="5.5" height="13" fill="#111" stroke="#444" stroke-width="0.5"/><circle cx="2.5" cy="2" r="1.2" fill="#f80"/><circle cx="2.5" cy="4" r="1.2" fill="#0f0"/><circle cx="2.5" cy="6" r="1.2" fill="#08f"/><circle cx="2.5" cy="8" r="1.2" fill="#f0f"/><circle cx="2.5" cy="10" r="1.2" fill="#ff0"/><rect x="4" y="2" width="2" height="9" fill="#222" stroke="#444" stroke-width="0.3"/><line x1="4.2" y1="3" x2="5.8" y2="3" stroke="#0f0" stroke-width="0.4"/><line x1="4.2" y1="4.5" x2="5.8" y2="4.5" stroke="#f80" stroke-width="0.4"/><line x1="4.2" y1="6" x2="5.8" y2="6" stroke="#08f" stroke-width="0.4"/><line x1="4.2" y1="7.5" x2="5.8" y2="7.5" stroke="#f0f" stroke-width="0.4"/><line x1="4.2" y1="9" x2="5.8" y2="9" stroke="#ff0" stroke-width="0.4"/><rect x="8.5" y="1" width="7" height="5" fill="#111" stroke="#444" stroke-width="0.5"/><rect x="9" y="1.5" width="6" height="4" fill="#000"/><line x1="9.5" y1="2.5" x2="14.5" y2="2.5" stroke="#0f0" stroke-width="0.3"/><line x1="9.5" y1="3.2" x2="14.5" y2="3.2" stroke="#f80" stroke-width="0.3"/><line x1="9.5" y1="3.9" x2="14.5" y2="3.9" stroke="#08f" stroke-width="0.3"/><line x1="9.5" y1="4.6" x2="14.5" y2="4.6" stroke="#f0f" stroke-width="0.3"/><rect x="12" y="6.5" width="3.5" height="2" fill="#222" stroke="#444" stroke-width="0.5"/><circle cx="12.5" cy="7.5" r="0.7" fill="#f00"/><circle cx="14.5" cy="7.5" r="0.7" fill="#0f0"/><rect x="11" y="9" width="4" height="2.5" fill="#222" stroke="#444" stroke-width="0.5"/><line x1="11.5" y1="9.5" x2="14" y2="9.5" stroke="#333" stroke-width="0.3"/><line x1="11.5" y1="10.2" x2="14" y2="10.2" stroke="#333" stroke-width="0.3"/><rect x="8.5" y="11.5" width="7" height="3.5" fill="#555"/><line x1="9" y1="12" x2="14.5" y2="12" stroke="#333" stroke-width="0.4"/><line x1="9" y1="12.7" x2="14.5" y2="12.7" stroke="#333" stroke-width="0.4"/><line x1="9" y1="13.4" x2="14.5" y2="13.4" stroke="#333" stroke-width="0.4"/></svg>',
    'rack': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2.5" y="2" width="11" height="12" fill="#ffffff" stroke="#212529" stroke-width="1"/><rect x="4" y="2" width="2.4" height="12" fill="#212529"/><rect x="7.6" y="2" width="2.4" height="12" fill="#212529"/><rect x="11.2" y="2" width="2.3" height="12" fill="#2b8a3e"/></svg>',
    'slot': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3" y="3.5" width="10" height="9" fill="#ffffff" stroke="#212529" stroke-width="1"/><rect x="4.4" y="3.5" width="1.8" height="9" fill="#212529"/><rect x="7.2" y="3.5" width="1.8" height="9" fill="#212529"/><rect x="10.6" y="3.5" width="1.7" height="6" fill="#2b8a3e"/></svg>',
    'plc': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="4.5" width="13" height="10.5" rx="1" fill="#4b4f55" stroke="#1d1f22" stroke-width="0.8"/><rect x="3" y="6" width="2" height="8" fill="#8f3e3e"/><rect x="5.5" y="6" width="2" height="8" fill="#3d7e4f"/><rect x="8" y="6" width="2" height="8" fill="#8f3e3e"/><rect x="10.5" y="6" width="2.5" height="8" fill="#2e3136"/></svg>',
    'cable_set': '<svg class="spi-ic" viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="2" y="3" width="4" height="10" fill="#adb5bd" stroke="#495057" stroke-width="0.8"/><line x1="7" y1="5" x2="14" y2="5" stroke="#c92a2a" stroke-width="1.2"/><line x1="7" y1="8" x2="14" y2="8" stroke="#2b8a3e" stroke-width="1.2"/><line x1="7" y1="11" x2="14" y2="11" stroke="#1c7ed6" stroke-width="1.2"/></svg>',
    'wire': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="11.5" y="6.4" width="3" height="3.2" fill="#ffd43b" stroke="#856404" stroke-width="0.6"/><line x1="4.5" y1="8" x2="11.5" y2="8" stroke="#111" stroke-width="1.6"/></svg>',
    'shield': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M2 6.4 L14 6.4 M2 9.6 L14 9.6" stroke="#868e96" stroke-width="1.4"/><path d="M3.4 5.2 L3.4 10.8 M6.6 5.2 L6.6 10.8 M9.8 5.2 L9.8 10.8 M13 5.2 L13 10.8" stroke="#adb5bd" stroke-width="0.7"/></svg>',
    'location': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M8 1.6 L10 4.4 L8.9 4.4 L8.9 7.1 L11.6 7.1 L11.6 6 L14.4 8 L11.6 10 L11.6 8.9 L8.9 8.9 L8.9 11.6 L10 11.6 L8 14.4 L6 11.6 L7.1 11.6 L7.1 8.9 L4.4 8.9 L4.4 10 L1.6 8 L4.4 6 L4.4 7.1 L7.1 7.1 L7.1 4.4 L6 4.4 Z" fill="#ced4da" stroke="#495057" stroke-width="0.6"/></svg>',
    'proc_equip': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M2.4 6.6 L5.6 6.6 L13.2 3.9 L13.2 12.1 L5.6 9.4 L2.4 9.4 Z" fill="#e9ecef" stroke="#495057" stroke-width="0.9" stroke-linejoin="round"/><rect x="1.2" y="7.2" width="1.4" height="1.6" fill="#ced4da" stroke="#495057" stroke-width="0.5"/></svg>',
    'line': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1.5" y="4.2" width="13" height="5.6" rx="2.8" fill="#ffffff" stroke="#212529" stroke-width="0.9"/><line x1="3.4" y1="7" x2="12.6" y2="7" stroke="#868e96" stroke-width="0.7" stroke-dasharray="1.3 1.1"/><circle cx="4.6" cy="11.9" r="1.2" fill="#1d6fb8"/><circle cx="8" cy="11.9" r="1.2" fill="#1d6fb8"/><circle cx="11.4" cy="11.9" r="1.2" fill="#1d6fb8"/></svg>',
    'hookup_type': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M4 6 L4 9 A3.2 3.2 0 0 0 10.4 9 L10.4 4.6" fill="none" stroke="#e8890c" stroke-width="2" stroke-linecap="round"/><line x1="10.4" y1="4.6" x2="13.4" y2="2.4" stroke="#b5651d" stroke-width="1.6"/><text x="6.2" y="15" font-size="8" font-weight="bold" font-family="Arial" fill="#1d6fb8">?</text></svg>',
    'hookup_typical': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M4 1.5 L11 1.5 L14 4.5 L14 14 L4 14 Z" fill="#f8f9fa" stroke="#495057" stroke-width="0.9"/><path d="M2 6 L2 8.4 A2.4 2.4 0 0 0 6.4 8.4 L6.4 5.4" fill="none" stroke="#e8890c" stroke-width="1.6"/><line x1="6.6" y1="7" x2="12.4" y2="7" stroke="#adb5bd"/><line x1="6.6" y1="9.4" x2="12.4" y2="9.4" stroke="#adb5bd"/></svg>',
    'pid_doc': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2.5" y="2" width="11" height="12" fill="#ffffff" stroke="#495057" stroke-width="1"/><path d="M10 2 L13.5 5.5 L10 5.5 Z" fill="#e9ecef" stroke="#495057" stroke-width="0.6"/><line x1="4.5" y1="8" x2="11.5" y2="8" stroke="#868e96" stroke-width="0.5"/><line x1="4.5" y1="10.5" x2="11.5" y2="10.5" stroke="#868e96" stroke-width="0.5"/><line x1="7" y1="6" x2="7" y2="12" stroke="#868e96" stroke-width="0.5"/></svg>',
    'controller': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2.5" y="2" width="4.5" height="12" rx="1.2" fill="#ffd43b" stroke="#111" stroke-width="1"/><rect x="9" y="2" width="4.5" height="12" rx="1.2" fill="#ffd43b" stroke="#111" stroke-width="1"/><circle cx="4.7" cy="5" r="1.2" fill="#2b8a3e"/><circle cx="11.2" cy="5" r="1.2" fill="#2b8a3e"/><path d="M2.5 5 L2.5 3 L0.5 3 L0.5 6 L1.5 6 L1.5 4 L3 4" fill="#d90429" stroke="#7f1d1d" stroke-width="0.5"/></svg>',
    'cn_conn': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3" y="3" width="10" height="10" rx="1" fill="#ced4da" stroke="#111" stroke-width="1"/><line x1="4" y1="6" x2="3" y2="8" stroke="#d90429" stroke-width="1.2"/><line x1="5" y1="6" x2="3" y2="9" stroke="#d90429" stroke-width="1.2"/><line x1="6" y1="6" x2="3" y2="10" stroke="#d90429" stroke-width="1.2"/><line x1="13" y1="6" x2="15" y2="8" stroke="#d90429" stroke-width="1.2"/><line x1="12" y1="6" x2="15" y2="9" stroke="#d90429" stroke-width="1.2"/><line x1="11" y1="6" x2="15" y2="10" stroke="#d90429" stroke-width="1.2"/></svg>',
    'dcs_node': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3" y="3" width="10" height="10" rx="2" fill="#fff" stroke="#007acc" stroke-width="1.5"/><text x="8" y="11" font-size="7" font-weight="bold" fill="#007acc" text-anchor="middle">DCS</text></svg>',
    'io_unit': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="4" width="12" height="8" fill="#f5f5f5" stroke="#888" stroke-width="1"/><rect x="4" y="5" width="4" height="6" fill="#e0e0e0" stroke="#999"/><rect x="10" y="5" width="4" height="6" fill="#e0e0e0" stroke="#999"/></svg>',
    'dcs_module': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="3" y="4" width="10" height="8" fill="#fff" stroke="#28a745" stroke-width="1.5"/><line x1="6" y1="5" x2="6" y2="11" stroke="#28a745"/><line x1="10" y1="5" x2="10" y2="11" stroke="#28a745"/><text x="8" y="10" font-size="6" fill="#28a745" text-anchor="middle">A/B</text></svg>',
    'dcs_channel': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5" fill="#fff3cd" stroke="#856404" stroke-width="1.5"/><text x="8" y="11" font-size="8" font-weight="bold" fill="#856404" text-anchor="middle">CH</text></svg>',
    'instrument': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M8 2 L12 6 L12 10 L8 14 L4 10 L4 6 Z" fill="#fff" stroke="#dc3545" stroke-width="1.5"/><circle cx="8" cy="8" r="2" fill="#dc3545"/></svg>',
}

CSS = """
*{box-sizing:border-box}
/* scrollbar tipis — tree pane & workspace */
*{scrollbar-width:thin;scrollbar-color:#a8b2bf transparent}
::-webkit-scrollbar{width:6px;height:6px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:#a8b2bf;border-radius:3px}
::-webkit-scrollbar-thumb:hover{background:#7f8b99}
body.dark-theme *{scrollbar-color:#48586b transparent}
body.dark-theme ::-webkit-scrollbar-thumb{background:#48586b}
body.dark-theme ::-webkit-scrollbar-thumb:hover{background:#5d7088}
body{margin:0;font-family:Tahoma,'Segoe UI',sans-serif;font-size:11px;background:#808080;
     height:100vh;display:flex;flex-direction:column;overflow:hidden;color:#000}
.menubar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;align-items:center;padding:1px 2px;position:relative;z-index:50}
.menuitem{padding:2px 8px;cursor:pointer;border:1px solid transparent;position:relative}
.menuitem:hover, .menuitem.active{background:#B6BDD2;border-color:#0A246A}
.menuitem .dd{display:none;position:absolute;left:0;top:100%;min-width:190px;width:max-content;
     max-width:min(92vw,430px);background:#FFF;border:1px solid #0A246A;
     box-shadow:2px 2px 4px rgba(0,0,0,.3);z-index:150}
.menuitem.active .dd{display:block}
.dd div{padding:3px 18px;cursor:pointer;white-space:nowrap}
.dd div:hover{background:#DEEAF6;color:#000}
.dd div.dis{color:#999;cursor:default}
.dd div.dis:hover{background:#FFF;color:#999}
.dd div.ddsep{padding:0;height:1px;margin:3px 0;background:#C0C0C0;cursor:default}
.dd div.ddsep:hover{background:#C0C0C0}
.dd div.ddhead{font-weight:bold;color:#0A246A;cursor:pointer;padding:3px 10px;
   -webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
.dd div.ddhead:hover{background:#DEEAF6;color:#0A246A}
.menubar,.menubar .menuitem,.menubar .dd,.mob-drawer{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
.dd div.ddsep{pointer-events:none;-webkit-user-select:none;user-select:none}
.menubar .right{margin-left:auto;font-size:10px;color:#555;padding-right:6px}
.toolbar{background:#F0EDE0;border-bottom:1px solid #7F9DB9;display:flex;align-items:center;
         gap:3px;padding:2px 4px;overflow-x:auto;white-space:nowrap}
.tbtn{background:#ECE9D8;border:1px solid #919B9C;padding:2px 6px;font-size:11px;cursor:pointer;
      font-family:inherit;white-space:nowrap}
.tbtn:hover{background:#FFE8A6;border-color:#E2A63B}
.tbtn.active{background:#FFD485;border-color:#C28B23;font-weight:bold}
.tbtn:disabled{color:#999;cursor:not-allowed}
.tbtn:disabled:hover{background:#ECE9D8;border-color:#919B9C}
.sep{width:1px;height:18px;background:#919B9C;margin:0 3px}
.tsearch{margin-left:auto;display:flex;align-items:center;gap:4px}
.tsearch input{border:1px solid #7F9DB9;padding:1px 4px;font-size:11px;width:140px;font-family:inherit}
.workspace{flex:1;display:flex;gap:2px;padding:2px;overflow:hidden}
.dock{background:#fff;border:1px solid #7F9DB9;display:flex;flex-direction:column;overflow:hidden}
.dock-left{width:280px;flex:0 0 280px;min-width:200px;max-width:500px;}
.dock-right{width:280px;flex:0 0 280px;min-width:200px;max-width:500px;}
.center{flex:1}
.pane-title{background:linear-gradient(to right,#0A246A,#A6CAF0);color:#fff;font-weight:bold;
            padding:2px 5px;display:flex;justify-content:space-between;align-items:center;font-size:11px;flex:0 0 auto}
.pane-title span.x{cursor:pointer;font-weight:normal}
.pane-subbar{background:#ECE9D8;border-bottom:1px solid #919B9C;padding:2px 4px;display:flex;align-items:center;gap:4px;font-size:10px;flex:0 0 auto}
.pane-body{flex:1;overflow:auto;background:#fff}
.pane-foot{background:#ECE9D8;border-top:1px solid #919B9C;padding:1px 5px;font-size:10px;
           display:flex;justify-content:space-between;align-items:center;flex:0 0 auto}
.pane-tab-label{background:#fff;border:1px solid #919B9C;border-bottom:none;padding:1px 6px;border-radius:2px 2px 0 0;font-weight:bold;color:#0A246A}
.tree{padding:2px 4px;list-style:none;margin:0;font-size:11px;font-family:Tahoma,'Segoe UI',sans-serif;}
.tree ul{list-style:none;margin:0;padding-left:14px}
.tree li{padding:1px 0;margin:0;list-style:none;display:block;}
.tree-row{display:flex;align-items:center;white-space:nowrap;width:100%;box-sizing:border-box;border:1px solid transparent;border-radius:1px;cursor:pointer;}
.tree-row:hover{background:#E8EEF7;border-color:#C5D5E8;overflow:visible;}
.tree-row.sel, .node.sel{background:#96D5FC !important;color:#000000 !important;border-color:#62B8F6 !important;}
.tree .toggle{display:inline-flex;align-items:center;justify-content:center;width:14px;height:14px;font-size:10px;color:#444;flex-shrink:0;cursor:pointer;user-select:none;margin-right:2px;}
.tree .toggle.spacer{cursor:default;visibility:hidden;}
.node{display:inline-flex;align-items:center;gap:4px;padding:1px 3px;cursor:pointer;border:1px solid transparent;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:inherit;text-decoration:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;touch-action:manipulation;}
.node:hover{background:transparent;overflow:visible;}
.node .ic{width:16px;display:inline-block;text-align:center;flex-shrink:0;}
.tree-filter-btn{display:none;background:none;border:none;color:#666;cursor:pointer;padding:0 3px;font-size:10px;margin-left:auto;flex-shrink:0;line-height:1;}
.tree-filter-btn.active-filter{display:inline-block;}
.tree-filter-btn:hover{color:#0A246A;font-weight:bold;}
.tree-filter-btn.active-filter{color:#0055cc !important;font-weight:bold;}
.ic-filter-active{color:#0055cc;margin-right:2px;font-weight:bold;}
.filter-dlg{width:560px;max-width:96vw;background:#ECE9D8;border:2px outset #ECE9D8;box-shadow:3px 3px 14px rgba(0,0,0,.5);font-family:Tahoma,sans-serif;font-size:11px;color:#000;pointer-events:auto;position:relative;}
.filter-top-bar{display:flex;align-items:center;gap:12px;padding:3px 8px;background:#ECE9D8;border-bottom:1px solid #ACA899;}
.filter-top-btn{display:inline-flex;align-items:center;gap:4px;background:none;border:1px solid transparent;padding:2px 6px;font-size:11px;cursor:pointer;color:#000;border-radius:2px;}
.filter-top-btn:hover:not(:disabled){background:#E0DFD8;border-color:#ACA899;}
.filter-top-btn:disabled{opacity:0.5;cursor:default;}
.filter-body{padding:8px 12px 10px;font-size:11px;color:#000;}
.filter-sec-title{color:#003399;font-weight:bold;margin:6px 0 3px;font-size:11px;}
.filter-items-type-sel{width:100%;font-size:11px;padding:2px 4px;border:1px solid #7F9DB9;background:#fff;margin-bottom:6px;}
.filter-rows-container{max-height:220px;overflow-y:auto;padding:2px 0 4px;}
.filter-cond-row{display:flex;align-items:center;gap:4px;margin-bottom:4px;}
.btn-filter-add{width:22px;height:22px;background:#ECE9D8;border:1px solid #7F9DB9;color:#008800;font-weight:bold;font-size:14px;line-height:18px;cursor:pointer;text-align:center;border-radius:2px;flex-shrink:0;}
.btn-filter-add:hover{background:#D9E4F5;border-color:#316AC5;}
.filter-prop-select{flex:1.5;min-width:140px;font-size:11px;padding:2px 4px;border:1px solid #7F9DB9;background:#fff;height:22px;}
.filter-op-select{flex:1.2;min-width:115px;font-size:11px;padding:2px 4px;border:1px solid #7F9DB9;background:#fff;height:22px;}
.filter-val-wrap{position:relative;flex:1.8;min-width:125px;display:flex;align-items:center;}
.filter-val-input{width:100%;font-size:11px;padding:2px 20px 2px 4px;border:1px solid #7F9DB9;background:#fff;height:22px;box-sizing:border-box;}
.filter-val-clear{position:absolute;right:4px;cursor:pointer;color:#999;font-size:11px;font-weight:bold;padding:0 2px;user-select:none;}
.filter-val-clear:hover{color:#cc0000;}
.filter-comb-select{width:56px;font-size:11px;padding:2px 2px;border:1px solid #7F9DB9;background:#fff;height:22px;flex-shrink:0;}
.btn-filter-del{width:22px;height:22px;background:none;border:none;color:#cc0000;font-weight:bold;font-size:14px;line-height:20px;cursor:pointer;text-align:center;flex-shrink:0;}
.btn-filter-del:hover{background:#FCE8E6;border-radius:2px;}
.filter-search-box{border-top:1px solid #ACA899;padding-top:6px;margin-top:6px;}
.filter-search-box label{display:block;margin-bottom:3px;font-size:11px;cursor:pointer;}
.filter-btn-bar{display:flex;justify-content:flex-end;gap:6px;margin-top:10px;padding-top:8px;border-top:1px solid #ACA899;}
.filter-action-btn{min-width:75px;height:23px;font-size:11px;}
.tabbar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;gap:2px;padding:2px 4px 0;overflow-x:auto;white-space:nowrap;user-select:none;}
.tab{background:#D4D0C8;border:1px solid #919B9C;border-bottom:none;padding:3px 8px;font-size:11px;
     cursor:pointer;border-radius:3px 3px 0 0;display:inline-flex;align-items:center;white-space:nowrap;}
.tab.active{background:#fff;font-weight:bold;border-bottom:1px solid #fff;margin-bottom:-1px;}
.tab-close{margin-left:6px;font-size:10px;color:#777;border-radius:50%;padding:0 3px;line-height:1;display:inline-block;}
.tab-close:hover{color:#fff;background:#C5221F;}
.gridbar{background:#F0EDE0;border-bottom:1px solid #919B9C;padding:2px 5px;display:flex;
         align-items:center;gap:6px;font-size:11px}
table.g{width:100%;border-collapse:collapse;font-size:11px}
table.g th{background:#ECE9D8;border:1px solid #919B9C;padding:2px 4px;text-align:left;
           font-weight:normal;position:sticky;top:0;z-index:2;white-space:nowrap;cursor:pointer}
table.g td{border:1px solid #D4D0C8;padding:1px 4px;white-space:nowrap;overflow:hidden;
           text-overflow:ellipsis;max-width:220px}
table.g tr:hover td{background:#FFF4C8}
table.g tr.sel td{background:#0A246A;color:#fff}
.statusbar{background:#ECE9D8;border-top:1px solid #919B9C;display:flex;font-size:11px}
.statusbar div{border-right:1px solid #919B9C;padding:2px 8px}
.statusbar div:last-child{border-right:none;margin-left:auto;font-weight:bold;color:#0A246A}
@media print{
  .menubar,.toolbar,#leftdock,#resizer-left,#rightdock,#resizer-right,.statusbar,.ws-tabs,.mob-drawer,.mobile-backdrop{display:none!important}
  body,.workspace,#main{height:auto!important;overflow:visible!important;width:100%!important;position:static!important;background:#fff!important;color:#000!important}
}
.dlgwrap{position:fixed;inset:0;background:rgba(0,0,0,.25);z-index:200;display:flex;
         align-items:flex-start;justify-content:center;padding-top:40px;pointer-events:none}
.dlg{background:#ECE9D8;border:2px outset #ECE9D8;box-shadow:3px 3px 14px rgba(0,0,0,.5);
     font-family:Tahoma,sans-serif;font-size:11px;color:#000;pointer-events:auto;position:relative}
.dt{background:linear-gradient(90deg,#0A246A,#A6CAF0);color:#fff;font-weight:bold;padding:3px 6px;
    display:flex;justify-content:space-between;align-items:center;font-size:11px;cursor:move;user-select:none}
.dt .x{cursor:pointer;font-weight:bold;padding:0 4px}
.ro{background:#F0EDE0!important;border:1px solid #ACA899!important;color:#444!important}
.ptab-strip{background:#ECE9D8;padding:6px 6px 0 6px;display:flex;gap:2px;border-bottom:1px solid #7F9DB9}
.ptab-btn{border:1px solid #7F9DB9;border-bottom:none;border-radius:3px 3px 0 0;padding:4px 8px;background:#ECE9D8;color:#000;cursor:pointer;font-family:inherit;font-size:11px}
.ptab-btn.active{background:#fff!important;font-weight:bold;border-bottom:1px solid #fff!important;color:#0A246A!important}
.ptab-pane{background:#fff;border:1px solid #ACA899;padding:10px;min-height:220px;color:#000}
#right-chat-pane{background:#ECE9D8;color:#000;display:flex;flex-direction:column;height:100%;width:100%;overflow:hidden}
.chat-pane-head{background:linear-gradient(90deg,#0A246A,#2b579a);color:#fff;padding:3px 6px;display:flex;justify-content:space-between;align-items:center;font-size:11px}
.chat-settings-bar{padding:4px 6px;background:#EBE9ED;border-bottom:1px solid #ACA899;display:flex;flex-direction:column;gap:3px;font-size:11px;color:#000}
.chat-settings-bar label{color:#333;font-weight:bold}
.chat-settings-bar select, .chat-settings-bar input{background:#fff;color:#000;border:1px solid #7F9DB9}
#chat-key-box{display:none;padding:6px;background:#fff;border:1px solid #7F9DB9;margin-top:2px;border-radius:2px;max-height:220px;overflow-y:auto;color:#000}
#chat-messages{flex:1;overflow-y:auto;padding:8px;display:flex;flex-direction:column;gap:8px;font-family:Tahoma,sans-serif;font-size:11px;background:#FFFFFF;border-top:1px solid #ACA899;border-bottom:1px solid #ACA899;color:#111}
.chat-banner{background:#ECE9D8;border:1px solid #ACA899;padding:6px 8px;border-radius:3px;font-size:10px;color:#333}
.chat-msg{border-radius:3px;padding:6px 8px;font-size:11px;line-height:1.4;word-break:break-word}
.chat-msg-user{background:#D0E8FF;border:1px solid #70B0FF;color:#001A33;align-self:flex-end;max-width:90%}
.chat-msg-user .chat-author{font-weight:bold;color:#0277BD;margin-bottom:2px;font-size:10px}
.chat-msg-asst{background:#F5F5F5;border:1px solid #D6D6D6;color:#111111;align-self:flex-start;max-width:95%}
.chat-msg-asst .chat-author{font-weight:bold;color:#0A246A;margin-bottom:2px;font-size:10px}
.chat-msg-sys{background:#FFF9C4;border:1px solid #FFF59D;color:#F57F17;font-size:10px}
.chat-input-bar{padding:6px;border-top:1px solid #ACA899;background:#ECE9D8;display:flex;flex-direction:column;gap:3px}
#chat-input{flex:1;font-size:11px;font-family:Tahoma,sans-serif;padding:4px;border:1px solid #7F9DB9;resize:none;background:#fff;color:#000}
.chat-code{background:rgba(0,0,0,0.08);color:#0A246A;padding:1px 4px;border-radius:3px;font-family:Consolas,monospace;font-size:10px}
.chat-gateway-pill{flex:1;font-size:10px;font-weight:bold;color:#0A246A;background:#fff;padding:2px 4px;border:1px solid #7F9DB9;border-radius:2px}
/* =================== DARK THEME =================== */
body.dark-theme {
  background: #1e1e1e !important;
  color: #f0f0f0 !important;
}
body.dark-theme .menubar {
  background: #2d2d30 !important;
  border-bottom: 1px solid #3e3e42 !important;
  color: #f0f0f0 !important;
}
body.dark-theme .menuitem {
  color: #f0f0f0 !important;
}
body.dark-theme .menuitem:hover,
body.dark-theme .menuitem.active {
  background: #3e3e42 !important;
  border-color: #007acc !important;
  color: #ffffff !important;
}
/* Menu dropdown stays classic/light in both themes: common Windows behaviour. */
body.dark-theme .menuitem .dd {
  background: #FFF !important;
  border: 1px solid #0A246A !important;
  box-shadow: 2px 2px 4px rgba(0,0,0,.3) !important;
  color: #000 !important;
}
body.dark-theme .dd div {
  color: #000 !important;
  white-space: nowrap;
}
body.dark-theme .dd div:hover {
  background: #DEEAF6 !important;
  color: #000 !important;
}
body.dark-theme .dd div.ddhead:hover {
  background: #DEEAF6 !important;
  color: #0A246A !important;
}
body.dark-theme .dd div.dis {
  color: #999 !important;
}
body.dark-theme .dd div.dis:hover {
  background: #FFF !important;
  color: #999 !important;
}
body.dark-theme .menubar .right {
  color: #d4d4d4 !important;
}
body.dark-theme .toolbar {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
}
body.dark-theme .tbtn {
  background: #333337 !important;
  border: 1px solid #4a4a4f !important;
  color: #f0f0f0 !important;
}
body.dark-theme .tbtn:hover {
  background: #3e3e42 !important;
  border-color: #007acc !important;
  color: #ffffff !important;
}
body.dark-theme .tbtn.active {
  background: #094771 !important;
  border-color: #007acc !important;
  color: #ffffff !important;
}
body.dark-theme .tbtn:disabled {
  color: #8c8c92 !important;
  background: #252526 !important;
  border-color: #38383a !important;
}
body.dark-theme .sep {
  background: #4a4a4f !important;
}
body.dark-theme .tsearch {
  color: #f0f0f0 !important;
}
body.dark-theme .tsearch input {
  background: #1e1e1e !important;
  border: 1px solid #4a4a4f !important;
  color: #ffffff !important;
}
body.dark-theme .dock {
  background: #1e1e1e !important;
  border: 1px solid #3e3e42 !important;
}
body.dark-theme .pane-title {
  background: linear-gradient(to right, #094771, #1e3a5f) !important;
  color: #ffffff !important;
}
body.dark-theme .pane-subbar {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
  color: #f0f0f0 !important;
}
body.dark-theme .pane-subbar select {
  background: #1e1e1e !important;
  border: 1px solid #4a4a4f !important;
  color: #f0f0f0 !important;
}
body.dark-theme .pane-body {
  background: #1e1e1e !important;
  color: #f0f0f0 !important;
}
body.dark-theme .pane-foot {
  background: #252526 !important;
  border-top: 1px solid #3e3e42 !important;
  color: #9cdcfe !important;
}
body.dark-theme .pane-tab-label {
  background: #1e1e1e !important;
  border: 1px solid #3e3e42 !important;
  border-bottom: none !important;
  color: #9cdcfe !important;
}
body.dark-theme .tree {
  color: #f0f0f0 !important;
}
body.dark-theme .tree .toggle {
  color: #aaa !important;
}
body.dark-theme .tree-row:hover {
  background: #233446 !important;
  border-color: #3b536f !important;
}
body.dark-theme .tree-row.sel, body.dark-theme .node.sel {
  background: #1B457A !important;
  color: #ffffff !important;
  border-color: #2E6AB8 !important;
}
body.dark-theme .node {
  color: #f0f0f0 !important;
}
body.dark-theme .node:hover {
  background: transparent !important;
  color: #ffffff !important;
}
body.dark-theme .tree-filter-btn {
  color: #00e5ff !important;
  font-weight: bold !important;
}
body.dark-theme .tree-filter-btn:hover {
  color: #ffffff !important;
}
body.dark-theme table.g th {
  background: #2d2d30 !important;
  border: 1px solid #4a4a4f !important;
  color: #ffffff !important;
  font-weight: bold !important;
}
body.dark-theme table.g td {
  background: #1e1e1e !important;
  border: 1px solid #2d2d30 !important;
  color: #f0f0f0 !important;
}
/* SVG Icon high-contrast adjustments for dark mode */
body.dark-theme .tree .toggle{color:#9aa4b2;}
body.dark-theme .spi-ic .ic-dark{fill:#9aa4b2 !important;}
body.dark-theme .spi-ic [stroke="#111"]{stroke:#cfd6dd !important;}
body.dark-theme .spi-ic {
  filter: brightness(.76) saturate(.92) contrast(.95) !important;
}
body.dark-theme .spi-ic.keep-light {
  filter: none !important;
}
body.dark-theme .tbtn:disabled .spi-ic {
  opacity: 0.7 !important;
  filter: brightness(.7) contrast(.9) !important;
}
body.dark-theme .spi-ic [stroke="#333"],
body.dark-theme .spi-ic [stroke="#343a40"],
body.dark-theme .spi-ic [stroke="#495057"],
body.dark-theme .spi-ic [stroke="#264653"],
body.dark-theme .spi-ic [stroke="#212529"],
body.dark-theme .spi-ic [stroke="#8a6d1f"],
body.dark-theme .spi-ic [stroke="#000"] {
  stroke: #ececec !important;
}
body.dark-theme .spi-ic [fill="#333"],
body.dark-theme .spi-ic [fill="#343a40"],
body.dark-theme .spi-ic [fill="#495057"],
body.dark-theme .spi-ic [fill="#6c757d"],
body.dark-theme .spi-ic [fill="#000"] {
  fill: #ececec !important;
}
/* hanya folder tree: garis ikon merah di dark mode */
body.dark-theme .spi-ic.tfolder [stroke="#8a6d1f"]{stroke:#ff4d4f !important;}

/* Mouse pointing divider resizers */
.resizer {
  width: 5px;
  background: #ECE9D8;
  border-left: 1px solid #7F9DB9;
  border-right: 1px solid #ffffff;
  cursor: col-resize;
  flex: 0 0 5px;
  user-select: none;
  -webkit-user-select: none;
  touch-action: none;
  z-index: 10;
  transition: background 0.15s;
}
.resizer:hover, .resizer.dragging {
  background: #007acc !important;
}
body.dark-theme .resizer {
  background: #2d2d30 !important;
  border-left: 1px solid #3e3e42 !important;
  border-right: 1px solid #1e1e1e !important;
}
body.dark-theme .resizer:hover, body.dark-theme .resizer.dragging {
  background: #007acc !important;
}

/* Mobile full drawer */
.mob-drawer {
  position: fixed !important;
  top: var(--chrome-h, 0px);
  left: 0;
  bottom: var(--foot-h, 0px);
  width: 85% !important;
  max-width: 320px !important;
  background: #ECE9D8;
  z-index: 120;
  box-shadow: 4px 0 20px rgba(0,0,0,0.6);
  transform: translateX(-105%);
  transition: transform 0.22s ease-in-out;
  display: flex !important;
  flex-direction: column;
  font-family: Tahoma, sans-serif;
  font-size: 11px;
}
.mob-drawer.mobile-open {
  transform: translateX(0) !important;
}
body.dark-theme .mob-drawer {
  background: #252526 !important;
  color: #f0f0f0 !important;
}
.mob-sec {
  padding: 8px 10px;
  border-bottom: 1px solid #ACA899;
}
body.dark-theme .mob-sec {
  border-bottom: 1px solid #3e3e42;
}
.mob-sec-head {
  font-weight: bold;
  color: #0A246A;
  font-size: 11px;
  margin-bottom: 4px;
  text-transform: uppercase;
}
body.dark-theme .mob-sec-head {
  color: #9cdcfe;
}
.mob-item {
  padding: 6px 8px;
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 6px;
  border-radius: 2px;
}
.mob-item:hover {
  background: #0A246A;
  color: #fff;
}
body.dark-theme .mob-item:hover {
  background: #094771;
  color: #fff;
}
.mob-item.dis {
  color: #888;
  cursor: not-allowed;
}
.mob-item.dis:hover {
  background: transparent;
  color: #888;
}
body.dark-theme .tree-filter-btn {
  background: #252526 !important;
  border: 1px solid #3e3e42 !important;
  color: #00e5ff !important;
}
body.dark-theme .tree-filter-btn:hover {
  background: #3e3e42 !important;
  border-color: #00e5ff !important;
  color: #ffffff !important;
}
body.dark-theme #tree-sub-loops {
  background: #181818 !important;
  border-left: 2px solid #3e3e42 !important;
}
body.dark-theme .node.leaf {
  color: #d4d4d4 !important;
}
body.dark-theme .node.leaf:hover {
  background: #2a2d2e !important;
  color: #ffffff !important;
}
body.dark-theme .node.leaf.sel {
  background: #094771 !important;
  color: #ffffff !important;
}
body.dark-theme .ptab-strip {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
}
body.dark-theme .ptab-btn {
  background: #2d2d30 !important;
  border-color: #3e3e42 !important;
  color: #cccccc !important;
}
body.dark-theme .ptab-btn:hover {
  background: #3e3e42 !important;
  color: #ffffff !important;
}
body.dark-theme .ptab-btn.active {
  background: #1e1e1e !important;
  border-color: #007acc !important;
  border-bottom: 1px solid #1e1e1e !important;
  color: #58a6ff !important;
}
body.dark-theme .ptab-pane {
  background: #1e1e1e !important;
  border-color: #3e3e42 !important;
  color: #f0f0f0 !important;
}
body.dark-theme #right-chat-pane {
  background: #1e1e1e !important;
  color: #f0f0f0 !important;
}
body.dark-theme .chat-pane-head {
  background: linear-gradient(90deg, #182848, #253b6e) !important;
  color: #ffffff !important;
}
body.dark-theme .chat-settings-bar {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
  color: #d4d4d4 !important;
}
body.dark-theme .chat-settings-bar label {
  color: #cccccc !important;
}
body.dark-theme .chat-settings-bar select,
body.dark-theme .chat-settings-bar input {
  background: #1e1e1e !important;
  color: #ffffff !important;
  border: 1px solid #3e3e42 !important;
}
body.dark-theme #chat-key-box {
  background: #252526 !important;
  border: 1px solid #3e3e42 !important;
  color: #f0f0f0 !important;
}
body.dark-theme #chat-messages {
  background: #141414 !important;
  border-top: 1px solid #3e3e42 !important;
  border-bottom: 1px solid #3e3e42 !important;
  color: #f0f0f0 !important;
}
body.dark-theme .chat-banner {
  background: #252526 !important;
  border: 1px solid #3e3e42 !important;
  color: #cccccc !important;
}
body.dark-theme .chat-msg-user {
  background: #0E3A5D !important;
  border: 1px solid #0284C7 !important;
  color: #E0F2FE !important;
}
body.dark-theme .chat-msg-user .chat-author {
  color: #38BDF8 !important;
}
body.dark-theme .chat-msg-asst {
  background: #252526 !important;
  border: 1px solid #404040 !important;
  color: #F3F4F6 !important;
}
body.dark-theme .chat-msg-asst .chat-author {
  color: #4EC9B0 !important;
}
body.dark-theme .chat-msg-sys {
  background: #382E00 !important;
  border: 1px solid #854D0E !important;
  color: #FEF08A !important;
}
body.dark-theme .chat-input-bar {
  background: #1e1e1e !important;
  border-top: 1px solid #3e3e42 !important;
}
body.dark-theme .chat-settings-bar {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
  color: #f0f0f0 !important;
}
body.dark-theme .chat-settings-bar label {
  color: #d4d4d4 !important;
}
body.dark-theme .chat-settings-bar select,
body.dark-theme .chat-settings-bar input {
  background: #1e1e1e !important;
  color: #f0f0f0 !important;
  border: 1px solid #3e3e42 !important;
}
body.dark-theme .chat-gateway-pill {
  background: #1e1e1e !important;
  color: #4EC9B0 !important;
  border-color: #3e3e42 !important;
}
body.dark-theme .chat-code {
  background: rgba(255, 255, 255, 0.15) !important;
  color: #9CDCFE !important;
}
body.dark-theme .staging-card {
  background: #1e1e1e !important;
  border-color: #3e3e42 !important;
  color: #d4d4d4 !important;
}
body.dark-theme .staging-card .diff-box {
  background: #141414 !important;
  border-color: #3e3e42 !important;
  color: #d4d4d4 !important;
}
body.dark-theme #chat-action-menu {
  background: #252526 !important;
  border-color: #3e3e42 !important;
  color: #d4d4d4 !important;
}
body.dark-theme #chat-action-menu div {
  border-bottom-color: #333 !important;
}
body.dark-theme #chat-action-menu div:hover {
  background: #2d2d30 !important;
}
body.dark-theme #chat-input {
  background: #252526 !important;
  border: 1px solid #3e3e42 !important;
  color: #ffffff !important;
}
body.dark-theme #btn-send-chat {
  background: #007acc !important;
  border: 1px solid #005a9e !important;
  color: #ffffff !important;
}
body.dark-theme #btn-send-chat:hover {
  background: #005a9e !important;
}
body.dark-theme .tabbar {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
}
body.dark-theme .tab {
  background: #2d2d30 !important;
  border: 1px solid #3e3e42 !important;
  border-bottom: none !important;
  color: #858585 !important;
}
body.dark-theme .tab.active {
  background: #1e1e1e !important;
  border-bottom: 1px solid #1e1e1e !important;
  color: #ffffff !important;
}
body.dark-theme .gridbar {
  background: #252526 !important;
  border-bottom: 1px solid #3e3e42 !important;
  color: #cccccc !important;
}
body.dark-theme table.g th {
  background: #2d2d30 !important;
  border: 1px solid #3e3e42 !important;
  color: #cccccc !important;
}
body.dark-theme table.g td {
  background: #1e1e1e !important;
  border: 1px solid #2d2d30 !important;
  color: #cccccc !important;
}
body.dark-theme table.g tr:hover td {
  background: #2a2d2e !important;
}
body.dark-theme table.g tr.sel td {
  background: #094771 !important;
  color: #ffffff !important;
}
body.dark-theme .statusbar {
  background: #007acc !important;
  border-top: 1px solid #005a9e !important;
  color: #ffffff !important;
}
body.dark-theme .statusbar div {
  border-right: 1px solid rgba(255,255,255,0.2) !important;
}
body.dark-theme .statusbar div:last-child {
  color: #ffffff !important;
}
body.dark-theme .dlg {
  background: #252526 !important;
  border: 2px outset #3e3e42 !important;
  color: #d4d4d4 !important;
}
body.dark-theme .dlg fieldset {
  border-color: #3e3e42 !important;
}
body.dark-theme .dlg legend {
  color: #9cdcfe !important;
}
body.dark-theme .dlg input,
body.dark-theme .dlg select,
body.dark-theme .dlg textarea {
  background: #1e1e1e !important;
  border: 1px solid #3e3e42 !important;
  color: #ffffff !important;
}
body.dark-theme .ro {
  background: #2d2d30 !important;
  border: 1px solid #3e3e42 !important;
  color: #858585 !important;
}
body.dark-theme .filter-dlg { background: #252526 !important; border-color: #3e3e42 !important; color: #d4d4d4 !important; }
body.dark-theme .filter-top-bar { background: #2d2d30 !important; border-bottom-color: #3e3e42 !important; }
body.dark-theme .filter-top-btn { color: #d4d4d4 !important; }
body.dark-theme .filter-top-btn:hover:not(:disabled) { background: #3e3e42 !important; border-color: #555 !important; }
body.dark-theme .filter-sec-title { color: #4ec9b0 !important; }
body.dark-theme .filter-items-type-sel,
body.dark-theme .filter-prop-select,
body.dark-theme .filter-op-select,
body.dark-theme .filter-comb-select,
body.dark-theme .filter-val-input { background: #1e1e1e !important; border-color: #3e3e42 !important; color: #ffffff !important; }
body.dark-theme .btn-filter-add { background: #2d2d30 !important; border-color: #3e3e42 !important; color: #4ec9b0 !important; }
body.dark-theme .btn-filter-add:hover { background: #3e3e42 !important; }
body.dark-theme .filter-search-box,
body.dark-theme .filter-btn-bar { border-top-color: #3e3e42 !important; }
body.dark-theme .ic-filter-active,
body.dark-theme .tree-filter-btn.active-filter { color: #4ec9b0 !important; }
.theme-btn {
  background: transparent;
  border: 1px solid #7F9DB9;
  border-radius: 3px;
  cursor: pointer;
  padding: 1px 6px;
  font-size: 10px;
  color: inherit;
  margin-left: 8px;
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
.theme-btn:hover {
  background: rgba(0,0,0,0.08);
}
body.dark-theme .theme-btn {
  border-color: #3e3e42;
  color: #e4e4e7;
}
body.dark-theme .theme-btn:hover {
  background: #3e3e42;
}

.spi-ic {
  width: 16px;
  height: 16px;
  vertical-align: middle;
  margin-right: 4px;
  display: inline-block;
  flex-shrink: 0;
}
.menuitem .dd div {
  display: block;
  padding: 3px 10px;
}
.mobile-only {
  display: none !important;
}
.desktop-only {
  display: inline-block;
}
.mobile-backdrop {
  display: none;
  position: fixed;
  inset: 0;
  background: rgba(0,0,0,0.45);
  z-index: 95;
}
.mobile-backdrop.active {
  display: block;
}

/* ---------------- Responsive Desktop & Mobile / HP ---------------- */
@media (max-width: 900px) {
  .mobile-only {
    display: inline-flex !important;
  }
  .desktop-only {
    display: none !important;
  }
  
  .menubar {
    overflow: visible !important;
    position: relative;
    z-index: 1000;
    padding: 2px 4px;
    font-size: 11px;
    display: flex;
    align-items: center;
    flex-wrap: nowrap;
  }
  .menubar .menuitem {
    padding: 5px 6px;
    font-size: 11px;
    cursor: pointer;
  }
  .menubar .menuitem .dd {
    max-width: 88vw;
    z-index: 1100;
  }
  .menubar .menuitem .dd div {
    padding: 7px 12px;
    font-size: 11px;
  }
  .menubar .right span {
    display: none;
  }
  .menubar .right {
    margin-left: auto;
    padding-right: 2px;
  }
  
  .toolbar {
    padding: 4px 6px;
    gap: 4px;
    overflow-x: auto;
    white-space: nowrap;
    -webkit-overflow-scrolling: touch;
  }
  .tbtn {
    padding: 4px 8px;
    font-size: 11px;
    min-height: 28px;
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }
  .tsearch {
    margin-left: 4px;
    font-size: 11px;
  }
  
  .workspace {
    flex-direction: column;
    position: relative;
    padding: 0;
    overflow: hidden;
  }
  
  /* Off-canvas slide-out drawer on mobile for Domain Explorer */
  .dock-left {
    position: fixed !important;
    top: var(--chrome-h, 0px);
    left: 0;
    bottom: var(--foot-h, 0px);
    width: 84% !important;
    max-width: 320px !important;
    min-width: 260px !important;
    z-index: 100;
    background: #ECE9D8;
    box-shadow: none;
    transform: translateX(-105%);
    transition: transform 0.22s ease-in-out;
    display: flex !important;
  }
  .dock-left.mobile-open {
    transform: translateX(0) !important;
  }
  
  /* Off-canvas drawer for Reference Explorer */
  .dock-right {
    position: fixed !important;
    top: var(--chrome-h, 0px);
    right: 0;
    bottom: var(--foot-h, 0px);
    width: 84% !important;
    max-width: 320px !important;
    min-width: 260px !important;
    z-index: 100;
    background: #ECE9D8;
    box-shadow: none;
    transform: translateX(105%);
    transition: transform 0.22s ease-in-out;
  }
  .dock-right.mobile-open {
    transform: translateX(0) !important;
    display: flex !important;
  }
  
  .dock.center {
    width: 100% !important;
    flex: 1 !important;
    height: 100% !important;
    border: none;
  }
  
  .gridbar {
    flex-wrap: wrap;
    padding: 4px 6px;
    gap: 4px;
    font-size: 11px;
  }
  
  table.g {
    min-width: 520px;
  }
  table.g th, table.g td {
    padding: 5px 6px;
    font-size: 11px;
  }
  
  html, body {
    height: 100vh;
    height: 100dvh;
    overflow: hidden;
  }
  
  .resizer {
    display: none !important;
  }
  
  .statusbar {
    flex-shrink: 0 !important;
    min-height: 24px !important;
    height: 24px !important;
    display: flex !important;
    align-items: center !important;
    padding: 0 4px !important;
    font-size: 10px !important;
    z-index: 90 !important;
    background: #007acc !important;
    color: #ffffff !important;
  }
  .statusbar div {
    padding: 1px 4px !important;
    white-space: nowrap !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
  }
  
  .selrow{display:flex;gap:3px;align-items:stretch;min-width:0}
  .selrow select{flex:1;min-width:0}
  .ellbtn{flex:0 0 28px;min-width:28px;padding:1px 2px;font-weight:bold;font-size:11px;line-height:1.2}
  /* Mobile Dialogs */
  .dlgwrap {
    padding: 8px;
  }
  .dlg {
    width: 95vw !important;
    max-width: 95vw !important;
    max-height: 88vh !important;
    overflow-y: auto !important;
  }
  .dlg [style*="grid-template-columns:1fr 1fr"],
  .dlg [style*="grid-template-columns: 1fr 1fr"] {
    grid-template-columns: 1fr !important;
  }
  .selrow select{min-height:30px;font-size:12px;}
  .ellbtn{flex-basis:34px;min-width:34px;min-height:30px;font-size:13px;}
  .dlg form > div[style*="justify-content:space-between"]{flex-wrap:wrap!important;justify-content:center!important;gap:5px!important}
  .dlg form > div[style*="justify-content:space-between"] > div{flex-wrap:wrap!important;justify-content:center!important;gap:5px!important}
  .dlg form > div[style*="justify-content:space-between"] .tbtn{flex:1 1 88px!important;min-width:88px!important;min-height:34px!important;padding:5px 8px!important}
  
  body.dark-theme .dock-left,
  body.dark-theme .dock-right {
    background: #1e1e1e !important;
  }
}

/* ===== Tooltip for term-sig (hover icon) ===== */
.term-sig {
  display: inline-flex; align-items: center; justify-content: center;
  width: 14px; height: 14px; font-size: 10px; color: #0055cc;
  cursor: help; margin-left: 2px; flex-shrink: 0;
  border-radius: 50%; background: #e8efff; border: 1px solid #b3d1ff;
  line-height: 1; user-select: none;
}
.term-sig:hover { background: #0055cc; color: #fff; border-color: #003d99; }
.term-sig[data-tip] { position: relative; }
.term-sig[data-tip]:hover::after {
  content: attr(data-tip); position: absolute; bottom: 120%; left: 50%;
  transform: translateX(-50%); min-width: 180px; max-width: 320px;
  padding: 6px 8px; background: #1a1a2e; color: #fff; font-size: 10px;
  font-family: Tahoma, 'Segoe UI', sans-serif; border-radius: 4px;
  white-space: normal; word-wrap: break-word; line-height: 1.35;
  z-index: 1000; box-shadow: 0 4px 12px rgba(0,0,0,.35); text-align: left;
}
.term-sig[data-tip]:hover::before {
  content: ""; position: absolute; bottom: 112%; left: 50%;
  transform: translateX(-50%); border: 5px solid transparent;
  border-top-color: #1a1a2e; z-index: 1000;
}
body.dark-theme .term-sig { background: #1e3a5f; color: #9cdcfe; border-color: #2e6ab8; }
body.dark-theme .term-sig:hover { background: #007acc; color: #fff; border-color: #007acc; }
body.dark-theme .term-sig[data-tip]:hover::after { background: #0d1b2a; color: #e8e8e8; box-shadow: 0 4px 16px rgba(0,0,0,.5); }
body.dark-theme .term-sig[data-tip]:hover::before { border-top-color: #0d1b2a; }

"""

LOGIN_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0">
<title>SmartAI Instrumentation</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#3A6EA5;font-family:Tahoma,sans-serif;font-size:11px;
     display:flex;align-items:center;justify-content:center;height:100vh}
.login-box{background:#ECE9D8;border:2px outset #ECE9D8;box-shadow:3px 3px 10px rgba(0,0,0,.5);
           width:460px;max-width:95vw;display:flex;flex-direction:column}
.login-titlebar{background:linear-gradient(90deg,#0A246A,#A6CAF0);color:#fff;font-weight:bold;
                padding:3px 6px;display:flex;align-items:center;justify-content:space-between}
.login-body{display:flex;min-height:220px}
.login-left{width:150px;background:linear-gradient(135deg,#00B4D8,#0077B6,#03045E);
            padding:12px;display:flex;flex-direction:column;justify-content:space-between;color:#fff}
.login-left-brand{font-size:12px;font-weight:bold;letter-spacing:1px;line-height:1.4}
.login-left-logo{font-size:42px;text-align:center;opacity:0.85}
.login-right{flex:1;background:#ECE9D8;padding:16px 20px;display:flex;flex-direction:column}
@media (max-width: 500px) {
  .login-body { flex-direction: column; min-height: auto; }
  .login-left { width: 100%; min-height: 70px; padding: 10px 14px; flex-direction: row; align-items: center; }
  .login-left-logo { font-size: 28px; }
  .login-right { padding: 14px; }
}
.row{margin:6px 0;display:flex;align-items:center}
.row span{width:75px;color:#000}
input,select{flex:1;font-size:11px;padding:3px 5px;border:1px solid #7F9DB9;background:#fff}
.btns{display:flex;justify-content:flex-end;gap:6px;margin-top:14px}
.btns button{font-family:inherit;font-size:11px;padding:2px 14px;background:#ECE9D8;
             border:1px solid #7F9DB9;cursor:pointer}
.btns button.primary{border:2px solid #0A246A;font-weight:bold}
.btns button:hover{background:#FFE8A6}
.err{color:#c00;margin-top:6px}
.flying-note{position:fixed;top:20px;z-index:9999;background:#FFFDE7;border:1px solid #FBC02D;
             border-left:4px solid #F57F17;box-shadow:0 4px 14px rgba(0,0,0,.25);
             color:#3E2723;padding:8px 16px;border-radius:4px;font-size:11px;
             display:flex;align-items:center;gap:10px;animation:slideDown .3s ease-out}
.flying-note code{background:#FFF9C4;padding:1px 6px;border-radius:2px;font-weight:bold;
                  color:#0D47A1;font-family:Consolas,monospace;font-size:12px}
@keyframes slideDown{from{transform:translateY(-20px);opacity:0}to{transform:translateY(0);opacity:1}}
</style></head><body>
<div class="flying-note">
  <span style="font-size:16px;">&#128273;</span>
  <div>
    <b>Default Viewer Login:</b> User: <code>VIEWER</code> &middot; Password: <code>123</code>
    <span style="color:#666;margin-left:4px;">(Hak Akses: Read-Only)</span>
  </div>
</div>
<div class="login-box">
  <div class="login-titlebar"><span>Log On</span><span>&#10005;</span></div>
  <div class="login-body">
    <div class="login-left">
      <div class="login-left-brand">SmartAI<br>Instrumentation</div>
      <div class="login-left-logo">&#9881;</div>
      <div style="font-size:9px;opacity:0.7">Version 1.00</div>
    </div>
    <div class="login-right">
      <form method="post" action="/login">
        <div class="row"><span>Server:</span><select name="server" onchange="location.href='/login?server='+this.value">{% for v,n in servers %}<option value="{{ v }}" {{ 'selected' if v==server }}>{{ n }}</option>{% endfor %}</select></div>
        <div class="row"><span>Database:</span><select name="database" onchange="location.href='/login?server={{ server }}&database='+this.value">{% for d in databases %}<option value="{{ d }}" {{ 'selected' if d==database }}>{{ d }}</option>{% endfor %}</select></div>
        <div class="row"><span>User:</span><input id="login-user" name="username" autofocus autocomplete="username" value="VIEWER" style="text-transform:uppercase" oninput="this.value=this.value.toUpperCase();var p=document.getElementById('login-pass');if(this.value.trim()==='VIEWER'){if(!p.value)p.value='123';}else if(p.value==='123')p.value='';"></div>
        <div class="row"><span>Password:</span><input id="login-pass" type="password" name="password" autocomplete="current-password" value="123"></div>
        {% if err %}<div class="err">{{ err }}</div>{% endif %}
        <div class="btns">
          <button type="submit" class="primary">OK</button>
          <button type="button" onclick="window.close()">Cancel</button>
          <button type="button" disabled>Help</button>
        </div>
      </form>
    </div>
  </div>
</div>
</body></html>"""

PICKER_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0">
<title>Open - SmartAI Instrumentation</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:Tahoma,sans-serif;font-size:11px;background:#808080;
     display:flex;align-items:center;justify-content:center;height:100vh}
.win{width:560px;max-width:95vw;background:#ECE9D8;border:2px outset #ECE9D8;box-shadow:3px 3px 10px rgba(0,0,0,.5)}
.tb{background:linear-gradient(90deg,#0A246A,#A6CAF0);color:#fff;font-weight:bold;
    padding:3px 6px;display:flex;justify-content:space-between}
.bd{padding:14px 16px}
.row{display:flex;align-items:center;margin-bottom:10px;gap:8px}
.row span{width:90px;font-weight:bold;color:#1e395b}
select{flex:1;width:100%;border:1px solid #7F9DB9;padding:6px 8px;font-size:12px;font-family:inherit;background:#fff;border-radius:2px;box-sizing:border-box}
.ft{display:flex;justify-content:flex-end;gap:8px;margin-top:16px;padding-top:10px;border-top:1px solid #ACA899}
.ft button{padding:6px 18px;font-size:12px;font-family:inherit;background:#ECE9D8;border:1px solid #7F9DB9;cursor:pointer;border-radius:2px}
.ft button.pri{border:2px solid #0A246A;font-weight:bold;background:#D4E4F7}
.ft button:hover{background:#FFE8A6}
@media (max-width: 640px) {
  body { padding: 12px; }
  .win { width: 100% !important; max-width: 100vw !important; box-shadow: none; border-radius: 4px; }
  .bd { padding: 14px 12px; }
  .row { flex-direction: column; align-items: stretch; margin-bottom: 12px; gap: 4px; }
  .row span { width: 100%; font-size: 13px; margin-bottom: 2px; }
  select { width: 100% !important; height: 42px; font-size: 14px; padding: 8px; border-radius: 4px; }
  .ft { justify-content: stretch; gap: 8px; }
  .ft button { flex: 1; padding: 12px; font-size: 14px; }
}
</style></head><body>
<div class="win">
  <div class="tb"><span>Select Active Unit</span><span>&#10005;</span></div>
  <div class="bd">
    <div style="font-weight:bold;margin-bottom:12px;color:#0A246A;font-size:12px;">Select Plant / Area / Unit:</div>
    <div class="row"><span>Domain:</span><select id="d" onchange="fillP()"></select></div>
    <div class="row"><span>Plant:</span><select id="p" onchange="fillA()"></select></div>
    <div class="row"><span>Area:</span><select id="a" onchange="fillU()"></select></div>
    <div class="row"><span>Unit:</span><select id="u"></select></div>
    <div class="ft">
      <button type="button" class="pri" onclick="submitChoice()">OK</button>
      <button type="button" onclick="cancelChoice()">Cancel</button>
      <button type="button" disabled>Help</button>
    </div>
  </div>
</div>
<script>
var DATA = {{ units|tojson }};
var cur = {{ cur_unit|tojson }};
var curDom = {{ domain|tojson }};
function opts(el, arr, selVal){
  el.innerHTML = '';
  arr.forEach(function(r){
    var opt = document.createElement('option');
    opt.value = r[0]; opt.textContent = r[1];
    if (String(r[0]) === String(selVal)) opt.selected = true;
    el.appendChild(opt);
  });
}
function fillD(){
  var seen = {}, out = [];
  DATA.forEach(function(r){ if(!seen[r[0]]){ seen[r[0]]=1; out.push([r[0], r[0]]); }});
  opts(document.getElementById('d'), out, curDom);
  fillP();
}
function fillP(){
  var dom = document.getElementById('d').value;
  var seen = {}, out = [];
  DATA.filter(function(r){ return r[0] === dom; }).forEach(function(r){
    if(!seen[r[1]]){ seen[r[1]]=1; out.push([r[1], r[2]]); }
  });
  opts(document.getElementById('p'), out);
  fillA();
}
function fillA(){
  var dom = document.getElementById('d').value, pid = document.getElementById('p').value;
  var seen = {}, out = [];
  DATA.filter(function(r){ return r[0] === dom && String(r[1]) === String(pid); }).forEach(function(r){
    if(!seen[r[3]]){ seen[r[3]]=1; out.push([r[3], r[4]]); }
  });
  opts(document.getElementById('a'), out);
  fillU();
}
function fillU(){
  var dom = document.getElementById('d').value, pid = document.getElementById('p').value, aid = document.getElementById('a').value;
  var out = DATA.filter(function(r){ return r[0] === dom && String(r[1])===String(pid) && String(r[3])===String(aid); })
                .map(function(r){ return [r[5], r[6]]; });
  opts(document.getElementById('u'), out, cur);
}
function submitChoice(){
  var dom = document.getElementById('d').value;
  var uid = document.getElementById('u').value;
  var fd = new FormData();
  fd.append('domain', dom);
  fd.append('unit_id', uid);
  fetch('/api/select_unit', {method: 'POST', body: fd})
    .then(function(r){ return r.json(); })
    .then(function(d){ if(d.ok) location.href = '/'; else alert(d.err); });
}
function cancelChoice(){
  if (cur && cur !== '') {
    location.href = '/';
  } else {
    alert('Please select an active unit to proceed into SmartAI.');
  }
}
fillD();
</script>
</body></html>"""

SHELL_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0">
<link rel="stylesheet" href="/static/vendor/katex/katex.min.css">
<script defer src="/static/vendor/katex/katex.min.js"></script>
<script defer src="/static/vendor/mermaid/mermaid.min.js"></script>
<title>SmartAI Instrumentation - {{ domain }}</title>
<script>{{ SPI_ICON_JS|safe }}</script>
<script>var SPI_REPORTS = {{ SPI_REPORTS|safe }};</script>
<script>var SPI_ACTIVE_UNIT = {{ SPI_ACTIVE_UNIT|safe }};</script>
<script>var CURRENT_DOMAIN = "{{ domain }}";</script>
<script>
document.addEventListener('DOMContentLoaded',function(){
  var keys=Object.keys(SPI_REPORTS||{});
  ['file-report-items','file-overlay-items','mob-overlay-items'].forEach(function(id){
    var host=document.getElementById(id); if(!host) return;
    if(!keys.length){ host.innerHTML='<div class="dis">No report engine</div>'; return; }
    keys.forEach(function(k){
      var d=document.createElement('div');
      if(id==='mob-overlay-items') d.className='mob-item';
      d.textContent=SPI_REPORTS[k].label||k;
      d.dataset.pick=k;
      d.onclick=function(){ if(id==='file-report-items') fileReport(k); else openOverlayTab(k); };
      host.appendChild(d);
    });
  });
  ['adm-sys','adm-dom','adm-tpl','adm-msys','adm-mdom','adm-mtpl'].forEach(function(id){
    var g=document.getElementById(id); if(!g) return;
    g.addEventListener('click',function(e){
      var it=e.target.closest('div[onclick], .mob-item');
      if(!it||it===g) return;
      pickMenu(it,g);
    });
  });
  syncReportMarks(activeTabId);
});
function pickMenu(el, scope){
  var host=scope||document;
  host.querySelectorAll('.menu-sel').forEach(function(n){ n.classList.remove('menu-sel'); });
  el.classList.add('menu-sel');
}
function syncReportMarks(tid){
  [['file-report-items',/^tmpl_(.+)$/],['file-report-items',/^report_(.+?)_[0-9a-z]+$/],['file-overlay-items',/^overlay_(.+)$/],['mob-overlay-items',/^overlay_(.+)$/]].forEach(function(p){
    var host=document.getElementById(p[0]); if(!host) return;
    host.querySelectorAll('.menu-sel').forEach(function(n){ n.classList.remove('menu-sel'); });
    var m=tid&&tid.match(p[1]); if(!m) return;
    host.querySelectorAll('[data-pick]').forEach(function(d){ if(d.dataset.pick===m[1]) d.classList.add('menu-sel'); });
  });
}
function openOverlayTab(k){
  if(!window.SPI_REPORTS||!SPI_REPORTS[k]){toastMsg('Report tidak tersedia');return;}
  if(typeof tgMobileMainMenu==='function') tgMobileMainMenu(false);
  var url='/report/overlay/'+encodeURIComponent(k);
  openWorkspaceTab('overlay_'+k,(SPI_REPORTS[k].label||k)+' — Template Overlay',url,'k_doc',true);
}
function fileReport(k){
  if(!window.SPI_REPORTS||!SPI_REPORTS[k]){toastMsg('Report tidak tersedia');return;}
  var id='tmpl_'+k;
  var url='/report/'+encodeURIComponent(k)+'?f='+encodeURIComponent(JSON.stringify({filters:[],mode:'all'}))+'&raw=1&blank=1';
  openWorkspaceTab(id,(SPI_REPORTS[k].label||k)+' — Template',url,SPI_REPORTS[k].icon||'k_doc',true);
}
</script>
<script>var ADM_WRITE_META = {{ admin_write_meta|safe }};</script>
<script src="/static/htmx.min.js"></script>
<script>if(!window.htmx) document.write('<script src="https://unpkg.com/htmx.org@2.0.0"><\\/script>')</script>
<style>{{ css|safe }}</style>
<style>
.menu-sel{background:#e8f1ff!important;box-shadow:inset 3px 0 #2b6cb0}
.menu-sel::before{content:'✓ ';color:#1a7f37;font-weight:700}
.dark-theme .menu-sel{background:#25384d!important;box-shadow:inset 3px 0 #63a4e8}
#ctxMenu{position:fixed;display:none;z-index:1200;background:#fff;color:#1a2430;border:1px solid #c8d2de;border-radius:6px;box-shadow:0 6px 20px rgba(0,0,0,.28);min-width:230px;padding:4px 0;font-size:13px}
.dark-theme #ctxMenu{background:#1b2530;color:#dbe4ee;border-color:#35465a}
#ctxMenu button{display:block;width:100%;text-align:left;padding:7px 14px;background:none;border:0;cursor:pointer;white-space:nowrap;color:#1a2430}
#ctxMenu button:hover{background:#eef3fa;color:#0b1020}
.dark-theme #ctxMenu button{color:#dbe4ee}
.dark-theme #ctxMenu button:hover{background:#263342;color:#ffffff}
#ctxMenu .sep{height:1px;margin:4px 0;background:#e0e6ee}
.dark-theme #ctxMenu .sep{background:#35465a}
#ctxMenu button.has-sub::after{content:'▸';float:right;color:#8a94a2}
.dark-theme #ctxMenu button.has-sub::after{color:#9aa4b2}
#ctxMenu .dis{display:block;padding:7px 14px;color:#9aa4b0;white-space:nowrap}
.dark-theme #ctxMenu .dis{color:#5f6b78}
#ctxActions{position:fixed;display:none;z-index:1210;background:#fff;color:#1a2430;border:1px solid #c8d2de;border-radius:6px;box-shadow:0 6px 20px rgba(0,0,0,.28);min-width:300px;max-height:82vh;overflow:auto;padding:4px 0;font-size:13px}
.dark-theme #ctxActions{background:#1b2530;color:#dbe4ee;border-color:#35465a}
#ctxActions button{display:block;width:100%;text-align:left;padding:6px 14px;background:none;border:0;cursor:pointer;white-space:nowrap;color:#1a2430}
#ctxActions button:hover{background:#eef3fa;color:#0b1020}
.dark-theme #ctxActions button{color:#dbe4ee}
.dark-theme #ctxActions button:hover{background:#263342;color:#ffffff}
#ctxActions .sep{height:1px;margin:4px 0;background:#e0e6ee}
.dark-theme #ctxActions .sep{background:#35465a}
#ctxActions .dis{display:block;padding:6px 14px;color:#9aa4b0;white-space:nowrap}
.dark-theme #ctxActions .dis{color:#5f6b78}
@media (pointer:coarse){ #ctxMenu button{padding:11px 14px;font-size:14px} #ctxActions button{padding:10px 14px;font-size:14px} }
#propsWrap{position:fixed;inset:0;display:none;z-index:1300;background:rgba(0,0,0,.45)}
#propsBox{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);width:min(860px,92vw);max-height:84vh;overflow:auto;background:#fff;color:#1a2430;border-radius:8px;padding:14px 18px;box-shadow:0 10px 30px rgba(0,0,0,.4)}
.dark-theme #propsBox{background:#1b2530;color:#dbe4ee}
#propsBox h3{margin:0 0 8px}
#propsBox table{border-collapse:collapse;width:100%;font-size:12px}
#propsBox td,#propsBox th{border-bottom:1px solid #e4e9f0;padding:4px 8px;text-align:left;vertical-align:top;word-break:break-all}
.dark-theme #propsBox td,.dark-theme #propsBox th{border-color:#35465a}
#propsBox .muted{color:#7a8694}
.mermaid{background:#fff;border:1px solid #d8e0ea;border-radius:4px;padding:8px;margin:6px 0;overflow-x:auto;text-align:center;}
.dark-theme .mermaid{background:#1b2530;border-color:#35465a;}
.katex-display{margin:6px 0;overflow-x:auto;overflow-y:hidden;}
</style>
<script>
  if (localStorage.getItem('smartai_theme') === 'dark') {
    document.documentElement.classList.add('dark-theme');
    document.addEventListener('DOMContentLoaded', function(){
      document.body.classList.add('dark-theme');
      if (typeof updateThemeBtn === 'function') updateThemeBtn();
    });
  }
</script>
<script>
window.addEventListener('DOMContentLoaded', function(){
  if (window.mermaid) {
    try { mermaid.initialize({startOnLoad:false, securityLevel:'strict', theme:'neutral', fontFamily:'Tahoma, sans-serif'}); } catch(e){}
  }
});
function renderMermaidNodes(root){
  if (!window.mermaid || !root) return;
  var nodes = root.querySelectorAll('.mermaid:not([data-rendered])');
  if (!nodes.length) return;
  for (var i=0;i<nodes.length;i++) nodes[i].setAttribute('data-rendered','1');
  try { mermaid.run({nodes: nodes}); } catch(e) {}
}
</script></head><body>

<div class="menubar">
  <div class="menuitem">File<div class="dd">
    <div onclick="clearUnit()">{{ ic('open_lower') }}Open Lower Level...</div>
    <div class="ddsep"></div>
    <div class="ddhead">Report Type</div>
    <div id="file-report-items"></div>
    <div onclick="printActiveWorkspace()">Print...</div>
    {% if sys_admin or proj_admin %}
    <div class="ddsep"></div>
    <div class="ddhead" onclick="tgAdmFile()">&#9881;&#128100; Administration</div>
    <div id="adm-file-sub" style="display:none">
    <div class="ddhead" onclick="tgAdmGroup('adm-sys',this)">&#9656; System</div>
    <div id="adm-sys" style="display:none">
    <div onclick="openAdminModal('sys_users')">User...</div>
    <div onclick="openAdminModal('sys_projects')">Domains &amp; Projects</div>
    <div onclick="openAdminModal('sys_site')">Administration Site</div>
    <div onclick="openAdminModal('sys_workstations')">Workstations</div>
    <div onclick="openAdminModal('sys_departments')">Department...</div>
    <div onclick="openAdminModal('sys_clients')">Clients</div>
    <div onclick="openAdminModal('sys_contractors')">Contractors</div>
    <div onclick="openAdminModal('sys_license')">License</div>
    <div onclick="openAdminModal('sys_modules')">Module Licenses</div>
    </div>
    <div class="ddsep"></div>
    <div class="ddhead" onclick="tgAdmGroup('adm-dom',this)">&#9656; Domain</div>
    <div id="adm-dom" style="display:none">
    <div onclick="openAdminModal('dom_definition')">Domain Definition...</div>
    <div onclick="openAdminModal('dom_users')">Domain Administrator...</div>
    <div onclick="openAdminModal('dom_groups')">Group...</div>
    <div onclick="openAdminModal('dom_assign_groups')">Assign Users to Groups...</div>
    <div onclick="openAdminModal('dom_access')">Access Rights...</div>
    <div onclick="openAdminModal('dom_hierarchy')">Plant Hierarchy...</div>
    <div onclick="openAdminModal('dom_udt')">User-Defined Tables (UDT)...</div>
    <div onclick="openAdminModal('dom_udf')">User-Defined Fields (UDF)...</div>
    <div onclick="openAdminModal('dom_naming')">Naming Conventions...</div>
    <div onclick="openAdminModal('dom_wire_naming')">Wire End Naming Conventions...</div>
    <div onclick="openAdminModal('dom_preferences')">Preferences Management...</div>
    <div onclick="openAdminModal('dom_security')">Security Options...</div>
    <div onclick="openAdminModal('dom_panel_levels')">Panel Location Levels...</div>
    <div onclick="openAdminModal('dom_audit')">Audit Trail</div>
    <div onclick="openAdminModal('staging_pending')">Staging Proposals</div>
    <div onclick="openAdminModal('staging_audit')">Staging &amp; Audit Log</div>
    </div>
    <div class="ddsep"></div>
    <div class="ddhead" onclick="tgAdmGroup('adm-tpl',this)">&#9656; Template</div>
    <div id="adm-tpl" style="display:none">
    <div class="ddhead">&#128196; Report Template Overlay</div>
    <div id="file-overlay-items"></div>
    </div></div>
    {% endif %}
    <div class="ddsep"></div>
    <div onclick="location.href='/logout'">Log Out</div>
  </div></div>
  <div class="menuitem">Modules<div class="dd">
      <div onclick="openGrid('calc_plant')">{{ ic('calc') }}Calculation</div>
      <div onclick="openGrid('calib_plant')">{{ ic('calib') }}Calibration</div>
      <div onclick="openGrid('ddp_plant')">{{ ic('ddp') }}Dimensional Data</div>
      <div onclick="openGrid('hookups_plant')">{{ ic('hookup') }}Hook-Ups</div>
      <div onclick="openGrid('tags')">{{ ic('index') }}Instrument Index</div>
      <div onclick="openGrid('spec_plant')">{{ ic('spec') }}Specifications</div>
      <div onclick="openGrid('drawings_plant')">{{ ic('loop') }}Loop Drawings</div>
      <div onclick="openGrid('maint_plant')">{{ ic('maint') }}Maintenance</div>
      <div onclick="openGrid('process_plant')">{{ ic('process') }}Process Data</div>
      <div onclick="openGrid('binder_plant')">{{ ic('binder') }}Document Binder</div>
      <div onclick="openGrid('cables_unit')">{{ ic('wiring') }}Wiring</div>
      <div class="ddsep"></div>
      <div onclick="openGrid('ede')">{{ ic('ede') }}EDE Manager</div>
      <div onclick="openGrid('tags')">{{ ic('index') }}Browser</div>
    </div></div>
    <div class="menuitem">SmartAI<div class="dd">
      <div onclick="tgChat(true)">&#129302; AI Chat Assistant</div>
      <div onclick="toggleChatKeySettings()">&#9881; Configure LLM Keys</div>
    </div></div>
    <div class="menuitem">Tools<div class="dd">
      <div onclick="tgPane('leftdock')">Domain Explorer</div>
      <div onclick="openRefExplorer()">Reference Explorer</div>
      <div onclick="openFilterModal('loops', 'Loops')">Filter Definition...</div>
    </div></div>
    <div class="menuitem">Window<div class="dd">
      <div onclick="tgPane('leftdock')">Domain Explorer</div>
      <div onclick="openRefExplorer()">Reference Explorer</div>
      <div onclick="toggleTheme()">Toggle Dark / Light Mode</div>
      <div onclick="closeWorkspace()">Close All</div>
    </div></div>
    <div class="menuitem">Help<div class="dd"><div onclick="msg('SmartAI web mirror - SSOT CLIENT/LNG')">{{ ic('help') }}About</div></div></div>
    <div class="right" style="display:flex;align-items:center;">
      <span>{{ user }}{% if group %} &middot; {{ group }}{% endif %}
      &middot; {{ 'write' if admin else 'read-only' }} &middot; {{ domain }}</span>
      <button id="theme-btn" class="theme-btn" onclick="toggleTheme()" title="Toggle Dark/Light Mode">&#9790; Dark</button>
    </div>
  </div>

<div class="toolbar">
  <button class="tbtn" onclick="tgPane('leftdock')" title="Open Domain Explorer">{{ ic('open_lower') }}Open</button>
  <button class="tbtn" onclick="closeWorkspace()" title="Clear Workspace">{{ ic('close') }}Close</button>
  <button class="tbtn" onclick="clearUnit()">{{ ic('open_lower') }}Open lowe...</button>
  <div class="sep"></div>
  <button class="tbtn" onclick="openGrid('ede')">{{ ic('ede') }}EDE</button>
  <button class="tbtn" onclick="openGrid('tags')">{{ ic('index') }}Index</button>
  <button class="tbtn" onclick="openGrid('spec_plant')">{{ ic('spec') }}Specificati...</button>
  <button class="tbtn" onclick="openGrid('cables_unit')">{{ ic('wiring') }}Wiring</button>
  <button class="tbtn" onclick="openGrid('process_plant')">{{ ic('process') }}Process D...</button>
  <button class="tbtn" onclick="openGrid('calc_plant')">{{ ic('calc') }}Calculation</button>
  <button class="tbtn" onclick="openGrid('drawings_plant')">{{ ic('loop') }}Loop Dwgs</button>
  <button class="tbtn" onclick="openGrid('hookups_plant')">{{ ic('hookup') }}Hook-Ups</button>
  <button class="tbtn" onclick="openGrid('calib_plant')">{{ ic('calib') }}Calibration</button>
  <button class="tbtn" onclick="openGrid('maint_plant')">{{ ic('maint') }}Maintenan...</button>
  <button class="tbtn" onclick="openGrid('ddp_plant')">{{ ic('ddp') }}DDP</button>
  <button class="tbtn" onclick="openGrid('binder_plant')">{{ ic('binder') }}Document...</button>
  <div class="sep"></div>
  <button class="tbtn" onclick="msg('SmartAI web mirror - SSOT CLIENT/LNG')">{{ ic('help') }}Help</button>
  <div style="margin-left:auto;display:flex;align-items:center;gap:4px;">
    <input id="tb-search" placeholder="Search" onkeydown="if(event.key==='Enter'){var q=this.value.trim();if(q)openGrid('tags','f='+encodeURIComponent('Tag Number|contains|'+q),'Search: '+q);}" style="height:20px;width:150px;padding:1px 6px;border:1px solid #7F9DB9;font-size:11px;background:#fff;">
  </div>
</div>

<div id="mobile-backdrop" class="mobile-backdrop" onclick="closeMobileDrawers()"></div>

<!-- Mobile Main Menu Drawer -->
<div id="mobile-main-drawer" class="mob-drawer">
  <div style="background:linear-gradient(90deg,#0A246A,#2b579a);color:#fff;padding:8px 10px;font-weight:bold;display:flex;justify-content:space-between;align-items:center;">
    <span>&#9776; SmartAI Menu</span>
    <span onclick="tgMobileMainMenu(false)" style="font-size:16px;cursor:pointer;padding:0 6px;">&#10005;</span>
  </div>
  <div style="overflow-y:auto;flex:1;padding-bottom:20px;">
    <div class="mob-sec">
      <div style="font-weight:bold;color:#0A246A;font-size:12px;">{{ user }}</div>
      <div style="font-size:10px;color:#555;">{{ domain }} &middot; {{ 'Write Access (Admin)' if admin else 'Read-Only' }}</div>
      <div style="margin-top:6px;">
        <button onclick="location.href='/logout'" style="width:100%;padding:6px;background:#d9534f;color:#fff;border:1px solid #ac2925;font-weight:bold;cursor:pointer;border-radius:2px;">&#128682; Log Out</button>
      </div>
    </div>
    <div class="mob-sec">
      <div class="mob-sec-head">File</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);clearUnit();">{{ ic('open_lower') }} Open Lower Level...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);printActiveWorkspace()">&#128438; Print...</div>
    </div>
    {% if sys_admin or proj_admin %}
    <div class="mob-sec">
      <div class="mob-sec-head" onclick="tgAdmFileM()">&#9881;&#128100; Administration</div>
      <div id="adm-msub" style="display:none">
      <div class="mob-sec-head" onclick="tgAdmGroup('adm-msys',this)">&#9656; System</div>
      <div id="adm-msys" style="display:none">
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_users')">User...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_projects')">Domains &amp; Projects</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_site')">Administration Site</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_workstations')">Workstations</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_departments')">Department...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_clients')">Clients</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_contractors')">Contractors</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_license')">License</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_modules')">Module Licenses</div>
      </div>
      <div class="mob-sec-head" onclick="tgAdmGroup('adm-mdom',this)">&#9656; Domain</div>
      <div id="adm-mdom" style="display:none">
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_definition')">Domain Definition...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_users')">Domain Administrator...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_groups')">Group...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_assign_groups')">Assign Users to Groups...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_access')">Access Rights...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_hierarchy')">Plant Hierarchy...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_udt')">User-Defined Tables (UDT)...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_udf')">User-Defined Fields (UDF)...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_naming')">Naming Conventions...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_wire_naming')">Wire End Naming Conventions...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_preferences')">Preferences Management...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_security')">Security Options...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_panel_levels')">Panel Location Levels...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_audit')">Audit Trail</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('staging_pending')">Staging Proposals</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('staging_audit')">Staging &amp; Audit Log</div>
      </div>
      <div class="mob-sec-head" onclick="tgAdmGroup('adm-mtpl',this)">&#9656; Template</div>
      <div id="adm-mtpl" style="display:none">
      <div class="mob-sec-head">&#128196; Report Template Overlay</div>
      <div id="mob-overlay-items"></div>
      </div></div>
    </div>
    {% endif %}
    <div class="mob-sec">
      <div class="mob-sec-head">Modules</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('cables_unit')">{{ ic('wiring') }} Wiring</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('ede')">{{ ic('ede') }} Engineering Data Editor (EDE)</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('tags')">{{ ic('index') }} Instrument Index</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('spec_plant')">{{ ic('spec') }} Specification</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('process_plant')">{{ ic('process') }} Process Data</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('calc_plant')">{{ ic('calc') }} Calculation</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('drawings_plant')">{{ ic('loop') }} Loop Drawings</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('hookups_plant')">{{ ic('hookup') }} Hook-Ups</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('binder_plant')">{{ ic('binder') }} Document Binder</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('calib_plant')">{{ ic('calib') }} Calibration</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('maint_plant')">{{ ic('maint') }} Maintenance</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('ddp_plant')">{{ ic('ddp') }} DDP</div>
    </div>
    <div class="mob-sec">
      <div class="mob-sec-head">SmartAI</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);tgChat(true);">&#129302; AI Chat Assistant</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);tgChat(true);toggleChatKeySettings(true);">&#9881; Configure LLM Keys</div>
    </div>
    <div class="mob-sec">
      <div class="mob-sec-head">Tools & Window</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);tgMobileTree(true);">&#127795; Domain Explorer</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openRefExplorer(true);">{{ ic('tfolder') }} Reference Explorer</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);toggleTheme();">&#9681; Toggle Dark / Light Theme</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);closeWorkspace();">&#10005; Clear Workspace</div>
    </div>
    <div class="mob-sec">
      <div class="mob-sec-head">Help</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);msg('SmartAI web mirror - SSOT CLIENT/LNG')">&#8505; About SmartAI</div>
    </div>
  </div>
</div>

<div class="workspace">
  <div class="dock dock-left" id="leftdock" style="width:280px;flex:0 0 280px;">
    <div class="pane-title">
      <span>Domain Explorer</span>
      <span class="x" onclick="tgPane('leftdock')">&#10005;</span>
    </div>
    <div class="pane-subbar">
      <select style="font-size:10px;padding:1px;flex:1;background:#fff;">
        <option>Domain Explorer</option>
      </select>
      <button class="tbtn" style="padding:0 3px;font-size:9px;" onclick="document.getElementById('treebody').innerHTML='<div style=padding:6px;color:#666>Refreshing...</div>';htmx.ajax('GET','/api/tree','#treebody')" title="Refresh">&#128259;</button>
      <button class="tbtn" style="padding:0 3px;font-size:9px;" onclick="openFilterModal('loops','Loops')" title="Filter">&#128065;</button>
    </div>
    <div class="pane-body" id="treebody" hx-get="/api/tree" hx-trigger="load">
      <div style="padding:6px;color:#666">Loading Domain Explorer...</div>
    </div>
    <div class="pane-foot">
      <span id="domain-list-count">List Count:813</span>
      <span class="pane-tab-label">{{ ic('tfolder') }} Domain Explorer</span>
    </div>
  </div>

  <div class="resizer" id="resizer-left" title="Drag to resize Domain Explorer"></div>

  <div class="dock center">
    <div class="tabbar" id="workspace-tabbar"><div class="tab active" id="tabtitle">Workspace</div></div>
    <div class="pane-body" id="main" style="position:relative;display:flex;flex-direction:column;flex:1;height:calc(100% - 26px);overflow:hidden;"></div>
    <div id="dlgslot"></div>
  </div>

  <div class="resizer" id="resizer-right" style="display:none;" title="Drag to resize Reference Explorer / AI Chat"></div>

  <div class="dock dock-right" id="rightdock" style="display:none;width:340px;flex:0 0 340px;">
    <!-- Sub-pane 1: Reference Explorer (Mutual exclusive with chat) -->
    <div id="right-ref-pane" style="display:none;flex-direction:column;height:100%;width:100%;">
      <div class="pane-title">
        <span>Reference Explorer</span>
        <span class="x" onclick="openRefExplorer(false)">&#10005;</span>
      </div>
      <div class="pane-body" id="reftree" hx-get="/api/reference" hx-trigger="load">
        <div style="padding:6px;color:#666">Loading Reference Explorer...</div>
      </div>
      <div class="pane-foot">
        <span id="ref-list-count">List Count:74</span>
        <span class="pane-tab-label">{{ ic('tfolder') }} Reference Explorer</span>
      </div>
    </div>

    <!-- Sub-pane 2: SmartAI Chat Assistant (Mutual exclusive with ref) -->
    <div id="right-chat-pane" style="display:flex;flex-direction:column;height:100%;width:100%;overflow:hidden;">
      <div class="pane-title" style="background:linear-gradient(90deg,#0A246A,#2b579a);color:#fff;display:flex;justify-content:space-between;align-items:center;">
        <div style="display:flex;align-items:center;gap:6px;">
          <span>&#129302; SmartAI Assistant</span>
          <span style="font-size:9px;padding:1px 5px;border-radius:2px;background:{{ '#28a745' if admin else '#6c757d' }};color:#fff;font-weight:normal;">{{ 'CRUD Active' if admin else 'Read-Only' }}</span>
        </div>
        <span class="x" onclick="tgChat(false)" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>
      </div>
      
      <!-- Provider & Settings bar -->
      <div class="chat-settings-bar">
        <div style="display:flex;gap:4px;align-items:center;">
          <label style="font-weight:bold;width:52px;font-size:10px;">Gateway:</label>
          <span class="chat-gateway-pill">9router Gateway (:20128)</span>
          <input type="hidden" id="chat-provider" value="9router">
          <button class="tbtn" onclick="toggleChatKeySettings()" title="9router Config" style="padding:1px 6px;font-size:10px;">&#9881; Config</button>
        </div>
        <div style="display:flex;gap:4px;align-items:center;">
          <label style="font-weight:bold;width:52px;font-size:10px;">Model:</label>
          <select id="chat-model" onchange="onModelChange()" style="flex:1;font-size:10px;padding:2px;"></select>
        </div>
        <div id="custom-model-box" style="display:none;margin-top:2px;">
          <input type="text" id="chat-custom-model" placeholder="Enter custom model (e.g. ag/gemini-3.8-flash, oc/deepseek-v4.1-flash-free)" style="width:100%;box-sizing:border-box;font-size:10px;padding:2px 4px;">
        </div>
        <div id="chat-key-box" style="display:none;padding:6px;background:#fff;border:1px solid #7F9DB9;margin-top:2px;border-radius:2px;max-height:220px;overflow-y:auto;">
          <div style="font-weight:bold;color:#0A246A;font-size:10px;margin-bottom:3px;">9router Gateway Settings</div>
          <div style="display:flex;flex-direction:column;gap:3px;font-size:10px;">
            <div>
              <span style="display:block;font-weight:bold;">9router API Key (Auto-detect lokal jika kosong):</span>
              <input type="password" id="key-9router" placeholder="Kosongkan untuk auto-detect dari %APPDATA%/9router" style="width:100%;box-sizing:border-box;font-size:10px;padding:2px 4px;">
            </div>
            <div>
              <span style="display:block;font-weight:bold;">9router Gateway URL:</span>
              <input type="text" id="url-9router" placeholder="http://localhost:20128/v1" style="width:100%;box-sizing:border-box;font-size:10px;padding:2px 4px;">
            </div>
            <div style="display:flex;justify-content:flex-end;gap:4px;margin-top:4px;">
              <button class="tbtn" onclick="saveChatKeys()" style="font-size:10px;padding:2px 8px;font-weight:bold;">Save Settings</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Messages scroll area -->
      <div id="chat-messages" style="flex:1;overflow-y:auto;padding:8px;display:flex;flex-direction:column;gap:8px;font-family:Tahoma,sans-serif;font-size:11px;background:#fbfbfb;"></div>

      <!-- Attachment preview bar (dynamic) -->
      <div id="chat-attachment-bar" style="display:none;padding:4px 6px;background:#F0F4F8;border-top:1px solid #B0C4DE;flex-wrap:wrap;gap:4px;max-height:80px;overflow-y:auto;"></div>

      <!-- Reply-to target chip (dynamic) -->
      <div id="chat-reply-chip" style="display:none;padding:4px 7px;background:#FFF4CE;border-top:1px solid #E8C766;color:#5C4B00;font-size:10px;align-items:center;gap:6px;">
        <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">↩️ Membalas <b id="chat-reply-label"></b>: <span id="chat-reply-text"></span></span>
        <button type="button" onclick="clearChatReply()" title="Batalkan balasan khusus" style="background:none;border:none;color:#8A6D00;cursor:pointer;font-size:14px;line-height:1;padding:0 2px;">&times;</button>
      </div>

      <!-- Chat input area -->
      <div id="chat-drop-zone" class="chat-input-bar" style="position:relative;padding:6px;border-top:1px solid #ACA899;background:#ECE9D8;display:flex;flex-direction:column;gap:4px;" ondragover="event.preventDefault();this.style.background='#E0EEFF';" ondragleave="this.style.background='';" ondrop="handleChatDrop(event)">
        <!-- Hidden file inputs -->
        <input type="file" id="chat-file-input" multiple accept=".pdf,.png,.jpg,.jpeg,.webp,.gif,.bmp,.xlsx,.xls,.csv,.docx,.doc,.pptx,.ppt,.txt,.md,.sql,.log,.wav,.mp3,.m4a,.ogg,.webm" style="display:none;" onchange="handleChatFilesSelected(this.files)">
        <input type="file" id="chat-batch-input" accept=".xlsx,.xls,.csv" style="display:none;" onchange="handleChatBatchUpload(this.files)">
        
        <!-- Action Popup Menu (Lampirkan / Load / Suara) -->
        <div id="chat-action-menu" style="display:none;position:absolute;bottom:48px;left:6px;background:#fff;border:1px solid #7F9DB9;box-shadow:2px 2px 8px rgba(0,0,0,0.25);border-radius:3px;z-index:999;font-size:11px;min-width:180px;overflow:hidden;">
          <div onclick="document.getElementById('chat-file-input').click();toggleChatActionMenu(false)" style="padding:6px 10px;cursor:pointer;display:flex;align-items:center;gap:6px;border-bottom:1px solid #eee;" onmouseover="this.style.background='#E8F1FC'" onmouseout="this.style.background=''">
            <span>📎</span> <span>Lampirkan Dokumen / File</span>
          </div>
          {% if admin %}
          <div onclick="document.getElementById('chat-batch-input').click();toggleChatActionMenu(false)" style="padding:6px 10px;cursor:pointer;display:flex;align-items:center;gap:6px;border-bottom:1px solid #eee;" onmouseover="this.style.background='#E8F1FC'" onmouseout="this.style.background=''">
            <span>📊</span> <span>Upload Batch Staging (Excel/CSV)</span>
          </div>
          {% endif %}
          <div id="action-menu-voice" onclick="toggleVoiceRecording();toggleChatActionMenu(false)" style="padding:6px 10px;cursor:pointer;display:flex;align-items:center;gap:6px;" onmouseover="this.style.background='#E8F1FC'" onmouseout="this.style.background=''">
            <span>🎤</span> <span id="voice-action-label">Rekam Catatan Suara</span>
          </div>
        </div>

        <!-- Proportional Single Row: Attach Button + Input + Send Button -->
        <div style="display:flex;gap:4px;align-items:center;">
          <button class="tbtn" type="button" id="btn-chat-actions" onclick="toggleChatActionMenu()" title="Lampirkan Dokumen, Batch Staging, atau Rekam Suara" style="height:32px;padding:0 8px;font-size:11px;font-weight:bold;display:flex;align-items:center;gap:3px;color:#0A246A;cursor:pointer;border-radius:2px;">
            <span id="btn-action-icon">📎</span><span style="font-size:8px;">▾</span>
          </button>
          
          <textarea id="chat-input" rows="1" placeholder="Tanyakan, instruksikan, atau ketik /help..." style="flex:1;height:32px;box-sizing:border-box;font-size:11px;font-family:Tahoma,sans-serif;padding:6px 8px;border:1px solid #7F9DB9;resize:none;border-radius:2px;line-height:1.3;" onkeydown="if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();sendChatMessage();}" onpaste="handleChatPaste(event)"></textarea>
          
          <button class="tbtn" id="btn-send-chat" onclick="sendChatMessage()" style="width:62px;height:32px;box-sizing:border-box;font-weight:bold;color:#0A246A;cursor:pointer;display:flex;align-items:center;justify-content:center;border-radius:2px;">Send</button>
        </div>
        
        <div style="display:flex;justify-content:space-between;align-items:center;font-size:9px;color:#555;">
          <span>Shift+Enter baris baru &middot; Drag & Drop file didukung &middot; Ketik /help</span>
          <span id="chat-status" style="font-style:italic;">Ready</span>
        </div>
      </div>
    </div>
  </div>
</div>

<div class="statusbar">
  <div id="stmsg">Ready</div>
  <div>{{ info.path }}</div>
  <div>{{ user }} &middot; {{ 'write' if admin else 'read-only' }}</div>
  <div id="sb-clock" style="min-width:115px;text-align:right;font-weight:normal;color:#000;"></div>
</div>

<script>
function msg(t){ document.getElementById('stmsg').textContent = t; }
(function updateSbClock(){
  var el = document.getElementById('sb-clock');
  if (el) {
    var d = new Date(), p = function(n){ return (n<10?'0':'')+n; };
    var h = d.getHours(), ap = h >= 12 ? 'pm' : 'am';
    h = h % 12; if (h === 0) h = 12;
    el.textContent = p(d.getDate())+'/'+p(d.getMonth()+1)+'/'+d.getFullYear()+' '+p(h)+':'+p(d.getMinutes())+' '+ap;
  }
  setTimeout(updateSbClock, 30000);
})();
function printActiveWorkspace(){
  msg('Printing active workspace...');
  window.print();
}
function tgRow(el){
  var li = el.closest('li');
  if (!li) return;
  var ul = li.querySelector(':scope > ul');
  if (ul) {
    ul.style.display = (ul.style.display === 'none' ? 'block' : 'none');
  }
}
function selectNode(el, kind, params, count){
  document.querySelectorAll('#leftdock .node.sel').forEach(function(n){ n.classList.remove('sel'); });
  el.classList.add('sel');
  if (count !== undefined && count !== null) {
    var cntEl = document.getElementById('domain-list-count');
    if (cntEl) cntEl.textContent = 'List Count:' + count;
  }
  tgRow(el);
  if (kind) {
    if (kind === 'areas_plant') { activeFilterKind = 'areas'; }
    else if (kind === 'units_area') { activeFilterKind = 'units'; }
    else { activeFilterKind = kind; }
  }
}
function selectItemNode(el, kind, id, name){
  document.querySelectorAll('#leftdock .node.sel').forEach(function(n){ n.classList.remove('sel'); });
  if (el) el.classList.add('sel');
}
function toggleFolderNode(el, kind, scope){
  var li = el.closest('li');
  if (!li) return;
  var sub = li.querySelector(':scope > ul');
  if (!sub) return;
  var tg = el.classList.contains('toggle') ? el : li.querySelector(':scope > .tree-row .toggle');
  var isOpen = (sub.style.display !== 'none');
  if (isOpen) {
    sub.style.display = 'none';
    if (tg) { tg.innerHTML = '&#9656;'; tg.classList.remove('open'); }
  } else {
    sub.style.display = 'block';
    if (tg) { tg.innerHTML = '&#9662;'; tg.classList.add('open'); }
    if (!sub.getAttribute('data-loaded')) {
      sub.innerHTML = '<li style="padding:1px 18px;color:#888;font-style:italic;">Loading...</li>';
      fetch('/api/tree/children?kind=' + encodeURIComponent(kind) + '&scope=' + encodeURIComponent(scope) + '&domain=' + encodeURIComponent(CURRENT_DOMAIN))
        .then(function(r){ return r.text(); })
        .then(function(html){
          sub.innerHTML = html;
          sub.setAttribute('data-loaded', 'true');
        })
        .catch(function(err){
          sub.innerHTML = '<li style="padding:1px 18px;color:#c00;">Error: ' + err + '</li>';
        });
    }
  }
}
function toggleRefFolder(el, key){
  var li = el.closest('li');
  if (!li) return;
  var sub = li.querySelector(':scope > ul');
  if (!sub) return;
  var tg = el.classList.contains('toggle') ? el : li.querySelector(':scope > .tree-row .toggle');
  var isOpen = (sub.style.display !== 'none');
  if (isOpen) {
    sub.style.display = 'none';
    if (tg) { tg.innerHTML = '&#9656;'; tg.classList.remove('open'); }
  } else {
    sub.style.display = 'block';
    if (tg) { tg.innerHTML = '&#9662;'; tg.classList.add('open'); }
    if (!sub.getAttribute('data-loaded')) {
      sub.innerHTML = '<li style="padding:1px 18px;color:#888;font-style:italic;">Loading...</li>';
      fetch('/api/reference/children?folder=' + encodeURIComponent(key))
        .then(function(r){ return r.text(); })
        .then(function(html){
          sub.innerHTML = html;
          sub.setAttribute('data-loaded', 'true');
        })
        .catch(function(err){
          sub.innerHTML = '<li style="padding:1px 18px;color:#c00;">Error: ' + err + '</li>';
        });
    }
  }
}
function toggleItemNode(el, kind, scope, id){
  var li = el.closest('li');
  if (!li) return;
  var sub = document.getElementById('item-children-' + kind + '-' + id + '-' + String(scope).replace(':','_'));
  if (!sub) return;
  var tg = el.classList.contains('toggle') ? el : li.querySelector(':scope > .tree-row .toggle');
  var isOpen = (sub.style.display !== 'none');
  if (isOpen) {
    sub.style.display = 'none';
    if (tg) { tg.innerHTML = '&#9656;'; tg.classList.remove('open'); }
  } else {
    sub.style.display = 'block';
    if (tg) { tg.innerHTML = '&#9662;'; tg.classList.add('open'); }
    if (!sub.getAttribute('data-loaded')) {
      sub.innerHTML = '<li style="padding:1px 18px;color:#888;font-style:italic;">Loading...</li>';
      fetch('/api/tree/children?kind=' + encodeURIComponent(kind) + '&scope=' + encodeURIComponent(scope) + '&item=' + encodeURIComponent(id) + '&domain=' + encodeURIComponent(CURRENT_DOMAIN))
        .then(function(r){ return r.text(); })
        .then(function(html){
          sub.innerHTML = html;
          sub.setAttribute('data-loaded', 'true');
        })
        .catch(function(err){
          sub.innerHTML = '<li style="padding:1px 18px;color:#c00;">Error: ' + err + '</li>';
        });
    }
  }
}
function reportSyncTheme(f){
  try{
    var d=f && f.contentDocument;
    if(!d || !d.documentElement) return;
    d.documentElement.setAttribute('data-theme',
      document.body.classList.contains('dark-theme') ? 'dark' : 'light');
  }catch(e){}
}
function toggleTheme(){
  var isDark = document.body.classList.toggle('dark-theme');
  if (isDark) document.documentElement.classList.add('dark-theme');
  else document.documentElement.classList.remove('dark-theme');
  localStorage.setItem('smartai_theme', isDark ? 'dark' : 'light');
  document.querySelectorAll('.report-host iframe, .ov-host iframe').forEach(reportSyncTheme);
  updateThemeBtn();
}
function updateThemeBtn(){
  var isDark = document.body.classList.contains('dark-theme');
  var btn = document.getElementById('theme-btn');
  if (btn) btn.innerHTML = isDark ? '&#9728; Light' : '&#9790; Dark';
}
function selectChildNode(el, count){
  document.querySelectorAll('#leftdock .node.sel').forEach(function(n){ n.classList.remove('sel'); });
  el.classList.add('sel');
  if (count !== undefined && count !== null) {
    var cntEl = document.getElementById('domain-list-count');
    if (cntEl) cntEl.textContent = 'List Count:' + count;
  }
}
function setCount(c){
  var cntEl = document.getElementById('domain-list-count');
  if (cntEl) cntEl.textContent = 'List Count:' + c;
}
function setRefCnt(c){
  var cntEl = document.getElementById('ref-list-count');
  if (cntEl) cntEl.textContent = 'List Count:' + c;
}
function tgPane(id){
  if (window.innerWidth <= 900) {
    if (id === 'leftdock') tgMobileTree();
    else if (id === 'rightdock') openRefExplorer();
    return;
  }
  var el = document.getElementById(id);
  if (!el) return;
  var isHidden = (el.style.display === 'none' || getComputedStyle(el).display === 'none');
  el.style.display = isHidden ? 'flex' : 'none';
  if (id === 'leftdock') {
    var r = document.getElementById('resizer-left');
    if (r) r.style.display = isHidden ? 'block' : 'none';
  }
}

function openRefExplorer(show){
  var rd = document.getElementById('rightdock');
  var refPane = document.getElementById('right-ref-pane');
  var chatPane = document.getElementById('right-chat-pane');
  var resizer = document.getElementById('resizer-right');
  var chatBtn = document.getElementById('btn-chat-toolbar');
  var bd = document.getElementById('mobile-backdrop');
  if (!rd || !refPane) return;
  
  var isOpen = (rd.style.display !== 'none' && getComputedStyle(rd).display !== 'none' && refPane.style.display !== 'none');
  if (show === undefined) show = !isOpen;
  
  if (show) {
    if (chatPane) chatPane.style.display = 'none';
    if (chatBtn) chatBtn.classList.remove('active');
    refPane.style.display = 'flex';
    rd.style.display = 'flex';
    if (resizer) resizer.style.display = 'block';
    if (window.innerWidth <= 900) {
      rd.classList.add('mobile-open');
      if (bd) bd.classList.add('active');
    }
  } else {
    refPane.style.display = 'none';
    if (!chatPane || chatPane.style.display === 'none') {
      rd.style.display = 'none';
      if (resizer) resizer.style.display = 'none';
    }
    if (window.innerWidth <= 900) {
      rd.classList.remove('mobile-open');
      if (bd) bd.classList.remove('active');
    }
  }
}

function tgChat(show){
  var rd = document.getElementById('rightdock');
  var refPane = document.getElementById('right-ref-pane');
  var chatPane = document.getElementById('right-chat-pane');
  var resizer = document.getElementById('resizer-right');
  var chatBtn = document.getElementById('btn-chat-toolbar');
  var bd = document.getElementById('mobile-backdrop');
  if (!rd || !chatPane) return;
  
  var isOpen = (rd.style.display !== 'none' && getComputedStyle(rd).display !== 'none' && chatPane.style.display !== 'none');
  if (show === undefined) show = !isOpen;
  
  if (show) {
    if (refPane) refPane.style.display = 'none';
    chatPane.style.display = 'flex';
    rd.style.display = 'flex';
    if (chatBtn) chatBtn.classList.add('active');
    if (resizer) resizer.style.display = 'block';
    if (window.innerWidth <= 900) {
      rd.classList.add('mobile-open');
      if (bd) bd.classList.add('active');
    }
    setTimeout(function(){
      var inp = document.getElementById('chat-input');
      if (inp) inp.focus();
    }, 100);
  } else {
    chatPane.style.display = 'none';
    if (chatBtn) chatBtn.classList.remove('active');
    if (!refPane || refPane.style.display === 'none') {
      rd.style.display = 'none';
      if (resizer) resizer.style.display = 'none';
    }
    if (window.innerWidth <= 900) {
      rd.classList.remove('mobile-open');
      if (bd) bd.classList.remove('active');
    }
  }
}

function tgMobileMainMenu(show){
  var d = document.getElementById('mobile-main-drawer');
  var bd = document.getElementById('mobile-backdrop');
  if (!d) return;
  var isOpen = d.classList.contains('mobile-open');
  if (show === undefined) show = !isOpen;
  if (show) {
    d.classList.add('mobile-open');
    if (bd) bd.classList.add('active');
  } else {
    d.classList.remove('mobile-open');
    if (bd) bd.classList.remove('active');
  }
}

// Ukur tinggi menubar & statusbar. Drawer mobile mulai tepat di garis bawah menubar
// (toolbar ikut tertutup drawer saat open) agar tepi atas Domain Explorer nempel menu.
function updateMobileChrome(){
  var mb=document.querySelector('.menubar');
  var sb=document.querySelector('.statusbar');
  var ch=(mb?mb.offsetHeight:0);
  var fh=(sb&&sb.offsetParent!==null)?sb.offsetHeight:0;
  var r=document.documentElement.style;
  r.setProperty('--chrome-h', ch+'px');
  r.setProperty('--foot-h', fh+'px');
}
window.addEventListener('resize', updateMobileChrome);
window.addEventListener('orientationchange', function(){ setTimeout(updateMobileChrome, 120); });
window.addEventListener('load', function(){ updateMobileChrome(); setTimeout(updateMobileChrome, 300); });
if (document.readyState !== 'loading') updateMobileChrome();

function tgMobileTree(show){
  var d = document.getElementById('leftdock');
  var bd = document.getElementById('mobile-backdrop');
  if (!d) return;
  var isOpen = d.classList.contains('mobile-open');
  if (show === undefined) show = !isOpen;
  if (show) {
    d.classList.add('mobile-open');
    if (bd) bd.classList.add('active');
  } else {
    d.classList.remove('mobile-open');
    if (bd) bd.classList.remove('active');
  }
}

function tgMobileRef(show){
  openRefExplorer(show);
}

function closeMobileDrawers(){
  tgMobileTree(false);
  openRefExplorer(false);
  tgChat(false);
  tgMobileMainMenu(false);
  var bd = document.getElementById('mobile-backdrop');
  if (bd) bd.classList.remove('active');
}

/* Mouse pointing divider resizers setup */
function initResizers(){
  var rLeft = document.getElementById('resizer-left');
  var leftDock = document.getElementById('leftdock');
  if (rLeft && leftDock) {
    rLeft.addEventListener('mousedown', function(e){
      e.preventDefault();
      rLeft.classList.add('dragging');
      var startX = e.clientX;
      var startW = leftDock.offsetWidth;
      function onMouseMove(ev){
        var w = startW + (ev.clientX - startX);
        if (w < 160) w = 160;
        if (w > window.innerWidth * 0.6) w = Math.floor(window.innerWidth * 0.6);
        leftDock.style.width = w + 'px';
        leftDock.style.flex = '0 0 ' + w + 'px';
      }
      function onMouseUp(){
        rLeft.classList.remove('dragging');
        window.removeEventListener('mousemove', onMouseMove);
        window.removeEventListener('mouseup', onMouseUp);
      }
      window.addEventListener('mousemove', onMouseMove);
      window.addEventListener('mouseup', onMouseUp);
    });
  }

  var rRight = document.getElementById('resizer-right');
  var rightDock = document.getElementById('rightdock');
  if (rRight && rightDock) {
    rRight.addEventListener('mousedown', function(e){
      e.preventDefault();
      rRight.classList.add('dragging');
      var startX = e.clientX;
      var startW = rightDock.offsetWidth;
      function onMouseMove(ev){
        var w = startW - (ev.clientX - startX);
        if (w < 200) w = 200;
        if (w > window.innerWidth * 0.7) w = Math.floor(window.innerWidth * 0.7);
        rightDock.style.width = w + 'px';
        rightDock.style.flex = '0 0 ' + w + 'px';
      }
      function onMouseUp(){
        rRight.classList.remove('dragging');
        window.removeEventListener('mousemove', onMouseMove);
        window.removeEventListener('mouseup', onMouseUp);
      }
      window.addEventListener('mousemove', onMouseMove);
      window.addEventListener('mouseup', onMouseUp);
    });
  }
}

var chatHistory = [];

function load9routerModels(){
  var modelSel = document.getElementById('chat-model');
  if (!modelSel) return;
  fetch('/api/models')
    .then(function(res){ return res.json(); })
    .then(function(data){
      var list = data.models || [];
      modelSel.innerHTML = '';
      
      var topRec = [
        'ag/gemini-3.8-flash',
        'gemini/gemini-3.8-flash',
        'ag/gemini-3.7-flash',
        'Gratis',
        'gemini/gemini-3.7-flash',
        'gemini/gemini-3.1-pro-preview',
        'ag/gemini-3.1-pro-high',
        'oc/mimo-v2.6-flash-free',
        'oc/deepseek-v4.1-flash-free',
        'oc/glm-5.3-flash-free',
        'openrouter/nvidia/nemotron-3-ultra-550b-a55b:free'
      ];
      
      var grpRec = document.createElement('optgroup');
      grpRec.label = 'Recommended Models (Fast & Stable)';
      topRec.forEach(function(mId){
        if (list.indexOf(mId) !== -1 || mId === 'ag/gemini-3.8-flash') {
          var opt = document.createElement('option');
          opt.value = mId;
          opt.textContent = mId + (mId === 'ag/gemini-3.8-flash' ? ' (Recommended - Cepat)' : '');
          grpRec.appendChild(opt);
        }
      });
      modelSel.appendChild(grpRec);

      var grpAll = document.createElement('optgroup');
      grpAll.label = 'All 9router Models';
      list.forEach(function(mId){
        if (topRec.indexOf(mId) === -1) {
          var opt = document.createElement('option');
          opt.value = mId;
          opt.textContent = mId;
          grpAll.appendChild(opt);
        }
      });
      modelSel.appendChild(grpAll);

      var optCust = document.createElement('option');
      optCust.value = 'custom';
      optCust.textContent = 'Custom Model...';
      modelSel.appendChild(optCust);

      var savedM = localStorage.getItem('smartai_model_9router') || 'ag/gemini-3.8-flash';
      modelSel.value = savedM;
      onModelChange();
    })
    .catch(function(){
      modelSel.innerHTML = '<option value="ag/gemini-3.8-flash">ag/gemini-3.8-flash (Recommended)</option><option value="gemini/gemini-3.8-flash">gemini/gemini-3.8-flash</option><option value="Gratis">Gratis</option><option value="custom">Custom Model...</option>';
      onModelChange();
    });
}

function onProviderChange(){
  load9routerModels();
}

function onModelChange(){
  var modelSel = document.getElementById('chat-model');
  var customBox = document.getElementById('custom-model-box');
  if (!modelSel || !customBox) return;
  customBox.style.display = modelSel.value === 'custom' ? 'block' : 'none';
  if (modelSel.value !== 'custom') {
    localStorage.setItem('smartai_model_9router', modelSel.value);
  }
}

function getSelectedModel(){
  var modelSel = document.getElementById('chat-model');
  if (!modelSel) return 'ag/gemini-3.8-flash';
  if (modelSel.value === 'custom') {
    var cInp = document.getElementById('chat-custom-model');
    return (cInp && cInp.value.trim()) || 'custom';
  }
  return modelSel.value;
}

function toggleChatKeySettings(force){
  tgChat(true);
  var box = document.getElementById('chat-key-box');
  if (!box) return;
  if (force !== undefined) {
    box.style.display = force ? 'block' : 'none';
  } else {
    box.style.display = box.style.display === 'none' ? 'block' : 'none';
  }
}

function saveChatKeys(){
  var rK = document.getElementById('key-9router') ? document.getElementById('key-9router').value.trim() : '';
  var rU = document.getElementById('url-9router') ? document.getElementById('url-9router').value.trim() : '';
  var model = getSelectedModel();
  
  if (rK) localStorage.setItem('smartai_key_9router', rK);
  if (rU) localStorage.setItem('smartai_url_9router', rU);
  localStorage.setItem('smartai_provider', '9router');
  if (model) localStorage.setItem('smartai_model_9router', model);
  
  toggleChatKeySettings(false);
  appendChatMessage('system', 'Pengaturan 9router berhasil disimpan ke client storage.');
}

function loadChatKeys(){
  var rK = localStorage.getItem('smartai_key_9router') || '';
  var rU = localStorage.getItem('smartai_url_9router') || 'http://localhost:20128/v1';
  
  if (document.getElementById('key-9router')) document.getElementById('key-9router').value = rK;
  if (document.getElementById('url-9router')) document.getElementById('url-9router').value = rU;
  load9routerModels();
}

var chatHistory = [];
var chatMsgIdCounter = 1;
var chatReplyTo = null;
var currentChatAttachments = [];
var mediaRecorder = null;
var audioChunks = [];

function toggleChatActionMenu(force){
  var m = document.getElementById('chat-action-menu');
  if (!m) return;
  if (force !== undefined) m.style.display = force ? 'block' : 'none';
  else m.style.display = m.style.display === 'none' ? 'block' : 'none';
}

document.addEventListener('click', function(e){
  var m = document.getElementById('chat-action-menu');
  var btn = document.getElementById('btn-chat-actions');
  if (m && m.style.display === 'block' && !m.contains(e.target) && (!btn || !btn.contains(e.target))) {
    m.style.display = 'none';
  }
});

function appendWelcomeMessage(){
  var c = document.getElementById('chat-messages');
  if (!c) return;
  var isAdmin = {{ 'true' if admin else 'false' }};
  var bHtml = '<div class="chat-banner" style="background:#ECE9D8;border:1px solid #ACA899;padding:6px 8px;border-radius:3px;font-size:10px;color:#333;margin-bottom:4px;">' +
    '<b>SmartAI I&C Assistant</b> siap membantu. Memiliki akses ke seluruh skill SPI (data exploration, loop/tag management, CS tags, reporting, wiring, field cable landing, dan staging CRUD).<br>' +
    (isAdmin ? '<span style="color:#28a745;font-weight:bold;">&#10003; Hak akses Tulis (Admin): Perintah CRUD database dapat diajukan ke Staging.</span>' : '<span style="color:#6c757d;font-weight:bold;">&#9888; Hak akses Read-Only: Perintah CRUD database diblokir.</span>') +
  '</div>';
  c.insertAdjacentHTML('afterbegin', bHtml);
}

function refreshActiveWorkspaceGrid(){
  if (activeTabId) {
    var curTab = workspaceTabs.find(function(t){ return t.id === activeTabId; });
    if (curTab && curTab.url) {
      htmx.ajax('GET', curTab.url, '#main');
    }
  }
}

function appendChatMessage(role, content, attachments, customId, stagingProp){
  var c = document.getElementById('chat-messages');
  if (!c) return;
  var msgId = customId || (chatMsgIdCounter++);
  var msgDiv = document.createElement('div');
  msgDiv.id = 'chat-msg-' + msgId;
  msgDiv.setAttribute('data-id', msgId);
  
  var author = role === 'user' ? 'User' : (role === 'system' ? 'System' : 'SmartAI');
  var roleClass = role === 'user' ? 'chat-msg-user' : (role === 'system' ? 'chat-msg-sys' : 'chat-msg-asst');
  msgDiv.className = 'chat-msg ' + roleClass;

  var attHtml = '';
  if (attachments && attachments.length) {
    attHtml = '<div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;">';
    for (var i = 0; i < attachments.length; i++) {
      var a = attachments[i];
      var icon = '📎';
      var ext = (a.name || '').split('.').pop().toLowerCase();
      if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'].indexOf(ext) > -1) icon = '🖼️';
      else if (['pdf'].indexOf(ext) > -1) icon = '📄';
      else if (['xlsx', 'xls', 'csv'].indexOf(ext) > -1) icon = '📊';
      else if (['docx', 'doc'].indexOf(ext) > -1) icon = '📝';
      else if (['pptx', 'ppt'].indexOf(ext) > -1) icon = '📑';
      else if (['wav', 'mp3', 'm4a', 'ogg', 'webm'].indexOf(ext) > -1) icon = '🎤';
      attHtml += '<span style="display:inline-flex;align-items:center;gap:3px;background:rgba(255,255,255,0.85);border:1px solid #70B0FF;border-radius:2px;padding:1px 5px;font-size:10px;color:#0A246A;">' + icon + ' ' + escapeHtml(a.name) + '</span>';
    }
    attHtml += '</div>';
  }

  var formattedContent = '';
  if (role === 'user') {
    formattedContent = '<span class="chat-text" style="white-space:pre-wrap;">' + escapeHtml(content) + '</span>';
  } else if (role === 'system') {
    formattedContent = '<span class="chat-text">' + content + '</span>';
  } else {
    formattedContent = '<span class="chat-text">' + formatMarkdown(content) + '</span>';
  }

  var mainRow = '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:4px;">' +
    '<div class="chat-bubble-body" style="flex:1;">' +
      '<b class="chat-author">' + author + ':</b> ' + formattedContent +
    '</div>' +
    (role === 'system' ? '' : '<button type="button" class="chat-reply-btn" onclick="replyToChat(this)" title="Balas pesan ini secara khusus" style="background:none;border:none;color:#0A246A;cursor:pointer;font-size:13px;padding:0 3px;line-height:1;opacity:0.55;" onmouseover="this.style.opacity=1" onmouseout="this.style.opacity=0.55;">↩</button>') +
    '<button type="button" class="chat-del-btn" onclick="deleteSingleChat(' + msgId + ')" title="Hapus pesan ini" style="background:none;border:none;color:#888;cursor:pointer;font-size:12px;padding:0 3px;line-height:1;opacity:0.6;" onmouseover="this.style.opacity=1" onmouseout="this.style.opacity=0.6">&times;</button>' +
  '</div>';

  var cardHtml = '';
  if (stagingProp) {
    var cid = stagingProp.change_id;
    var chk = stagingProp.engineering_rule_check || 'PENDING';
    var badgeColor = chk === 'PASSED' ? '#107C41' : (chk === 'BLOCKED' ? '#D83B01' : '#D97706');
    var target = escapeHtml(stagingProp.target_table || '') + (stagingProp.target_key ? ' (' + escapeHtml(stagingProp.target_key) + ')' : '');
    var notes = escapeHtml(stagingProp.rule_check_notes || '');
    var diff = escapeHtml(stagingProp.diff_summary || '');
    
    cardHtml = '<div class="staging-card" id="staging-card-' + cid + '" style="margin-top:8px;padding:8px 10px;background:#F9FBFD;border:1px solid #70B0FF;border-left:4px solid ' + badgeColor + ';border-radius:3px;font-family:Tahoma,sans-serif;">' +
      '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">' +
        '<span style="font-weight:bold;color:#0A246A;font-size:11px;">📋 Usulan Perubahan Data (Staging #' + cid + ')</span>' +
        '<span style="background:' + badgeColor + ';color:#fff;padding:1px 6px;border-radius:2px;font-size:9px;font-weight:bold;">' + chk + '</span>' +
      '</div>' +
      '<div style="font-size:11px;color:#333;margin-bottom:6px;">' +
        '<div><b>Target:</b> <span style="font-family:Consolas,monospace;">' + target + '</span></div>' +
        '<div><b>Evaluasi Engineering:</b> ' + notes + '</div>' +
      '</div>' +
      '<div class="diff-box" style="background:#fff;border:1px solid #D4D0C8;padding:6px;font-family:Consolas,monospace;font-size:10px;color:#222;white-space:pre-wrap;margin-bottom:8px;border-radius:2px;max-height:120px;overflow-y:auto;">' + diff + '</div>' +
      '<div id="staging-actions-' + cid + '" style="display:flex;gap:6px;align-items:center;">' +
        (chk !== 'BLOCKED' ? '<button type="button" onclick="confirmStaging(' + cid + ')" class="tbtn" style="background:#107C41;color:#fff;font-weight:bold;padding:3px 10px;border-color:#0D5A30;cursor:pointer;">✅ Konfirmasi & Terapkan ke SSOT</button>' : '<span style="color:#D83B01;font-weight:bold;font-size:10px;">⛔ Perubahan diblokir oleh Engineering Guard</span>') +
        '<button type="button" onclick="rejectStaging(' + cid + ')" class="tbtn" style="background:#FFF1F0;color:#D83B01;border-color:#FFA39E;padding:3px 8px;cursor:pointer;">❌ Tolak / Batalkan</button>' +
      '</div>' +
    '</div>';
  }

  msgDiv.innerHTML = mainRow + attHtml + cardHtml;
  c.appendChild(msgDiv);
  renderMermaidNodes(msgDiv);
  c.scrollTop = c.scrollHeight;
  return msgId;
}

function renderChatAttachmentBar(){
  var bar = document.getElementById('chat-attachment-bar');
  if (!bar) return;
  if (!currentChatAttachments.length) {
    bar.style.display = 'none';
    bar.innerHTML = '';
    return;
  }
  bar.style.display = 'flex';
  bar.innerHTML = '';
  currentChatAttachments.forEach(function(att, idx){
    var pill = document.createElement('div');
    pill.style.cssText = 'display:inline-flex;align-items:center;gap:4px;background:#fff;border:1px solid #70B0FF;padding:2px 6px;border-radius:3px;font-size:10px;color:#001A33;';
    var icon = '📎';
    var ext = (att.name || '').split('.').pop().toLowerCase();
    if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'].indexOf(ext) > -1) icon = '🖼️';
    else if (['pdf'].indexOf(ext) > -1) icon = '📄';
    else if (['xlsx', 'xls', 'csv'].indexOf(ext) > -1) icon = '📊';
    else if (['docx', 'doc'].indexOf(ext) > -1) icon = '📝';
    else if (['pptx', 'ppt'].indexOf(ext) > -1) icon = '📑';
    else if (['wav', 'mp3', 'm4a', 'ogg', 'webm'].indexOf(ext) > -1) icon = '🎤';
    var sz = (att.size / 1024).toFixed(0) + 'KB';
    pill.innerHTML = icon + ' <span style="max-width:130px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="' + escapeHtml(att.name) + '">' + escapeHtml(att.name) + ' (' + sz + ')</span>' +
      '<span onclick="removeChatAttachment(' + idx + ')" style="cursor:pointer;color:#999;font-weight:bold;margin-left:2px;" title="Hapus lampiran">&times;</span>';
    bar.appendChild(pill);
  });
}

function removeChatAttachment(idx){
  currentChatAttachments.splice(idx, 1);
  renderChatAttachmentBar();
}

function handleChatDrop(e){
  e.preventDefault();
  var dropZone = document.getElementById('chat-drop-zone');
  if (dropZone) dropZone.style.background = '#ECE9D8';
  if (e.dataTransfer && e.dataTransfer.files) {
    handleChatFilesSelected(e.dataTransfer.files);
  }
}

function handleChatPaste(e){
  if (e.clipboardData && e.clipboardData.files && e.clipboardData.files.length) {
    handleChatFilesSelected(e.clipboardData.files);
  }
}

function toggleVoiceRecording(){
  var btn = document.getElementById('btn-record-voice');
  if (mediaRecorder && mediaRecorder.state === 'recording') {
    mediaRecorder.stop();
    if (btn) {
      btn.style.color = '#C00';
      btn.innerHTML = '&#127908;';
      btn.title = 'Rekam Suara / Voice Note';
    }
  } else {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      alert('Perekaman audio tidak didukung oleh browser Anda.');
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function(stream){
      audioChunks = [];
      mediaRecorder = new MediaRecorder(stream);
      mediaRecorder.ondataavailable = function(e){
        if (e.data && e.data.size > 0) audioChunks.push(e.data);
      };
      mediaRecorder.onstop = function(){
        stream.getTracks().forEach(function(t){ t.stop(); });
        var blob = new Blob(audioChunks, { type: 'audio/webm' });
        var reader = new FileReader();
        reader.onload = function(evt){
          currentChatAttachments.push({
            id: Date.now(),
            name: 'VoiceNote_' + new Date().toISOString().slice(11,19).replace(/:/g,'') + '.webm',
            type: 'audio/webm',
            size: blob.size,
            data: evt.target.result
          });
          renderChatAttachmentBar();
        };
        reader.readAsDataURL(blob);
      };
      mediaRecorder.start();
      if (btn) {
        btn.style.color = '#007ACC';
        btn.innerHTML = '&#9209;';
        btn.title = 'Stop Rekam Suara';
      }
    }).catch(function(err){
      alert('Tidak dapat mengakses mikrofon: ' + err.message);
    });
  }
}

function escapeHtml(text){
  var map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
  return (text || '').replace(/[&<>"']/g, function(m){ return map[m]; });
}

function linkifyMarkdown(s){
  return (s || '').replace(/\\[([^\\]]+)\\]\\(([^)\\s]+)\\)/g, function(all, label, url){
    var u = String(url).trim();
    // Hanya link export nyata. Tolak sandbox:/javascript:/domain karangan.
    if (!/^\\/exports\\/[A-Za-z0-9._-]+$/i.test(u)) return all;
    return '<a href="' + u.replace(/"/g, '&quot;') + '" target="_blank" rel="noopener" style="color:#0A246A;text-decoration:underline;">' + label + '</a>';
  });
}

function formatMarkdown(text){
  if (!text) return '';
  var rich = [];
  var NL = String.fromCharCode(10);
  function token(html){ rich.push(html); return '@@RICH' + (rich.length - 1) + '@@'; }
  function esc(s){ return escapeHtml(s); }
  function boldHtml(x){
    var out = '', i = 0;
    while (true) {
      var a = x.indexOf('**', i);
      if (a < 0) { out += x.slice(i); break; }
      var b = x.indexOf('**', a + 2);
      if (b < 0) { out += x.slice(i); break; }
      out += x.slice(i, a) + '<strong>' + x.slice(a + 2, b) + '</strong>';
      i = b + 2;
    }
    return out;
  }
  function mathHtml(raw, display){
    var src = String(raw || '').trim();
    try {
      if (window.katex) return window.katex.renderToString(src, {displayMode: display, throwOnError: false, trust: false, strict: 'ignore'});
    } catch(e){}
    return '<pre style="background:#f5f5f5;border:1px solid #ddd;padding:6px;overflow-x:auto;">' + esc(src) + '</pre>';
  }
  function extractMath(s){
    var out = '', i = 0;
    while (i < s.length) {
      var d = s.indexOf('$$', i);
      var one = s.indexOf('$', i);
      if (d > -1 && d === one) {
        var end = s.indexOf('$$', d + 2);
        if (end > -1) { out += token(mathHtml(s.slice(d + 2, end), true)); i = end + 2; continue; }
      }
      if (one > -1) {
        var end1 = s.indexOf('$', one + 1);
        if (end1 > -1) {
          var inner = s.slice(one + 1, end1);
          if (inner.trim() && inner.indexOf(NL) < 0) { out += token(mathHtml(inner, false)); i = end1 + 1; continue; }
        }
      }
      out += s.charAt(i); i++;
    }
    return out;
  }
  function extractMermaid(s){
    var marker = '```mermaid';
    var out = '', i = 0;
    while (true) {
      var a = s.indexOf(marker, i);
      if (a < 0) { out += s.slice(i); break; }
      var end = s.indexOf('```', a + marker.length);
      if (end < 0) { out += s.slice(i); break; }
      var code = s.slice(a + marker.length, end).trim();
      out += s.slice(i, a) + token('<div class="mermaid" data-mermaid-src="' + esc(code) + '">' + esc(code) + '</div>');
      i = end + 3;
    }
    return out;
  }

  var seg = extractMermaid(String(text)).split('```');
  for (var k = 0; k < seg.length; k++) if (k % 2 === 0) seg[k] = extractMath(seg[k]);
  var s = esc(seg.join('```'));
  var parts = s.split('```');
  var result;
  if (parts.length > 1) {
    for (var j = 1; j < parts.length; j += 2) {
      var firstNl = parts[j].indexOf(NL);
      var lang = firstNl > -1 ? parts[j].slice(0, firstNl) : '';
      var body = firstNl > -1 ? parts[j].slice(firstNl + 1) : parts[j];
      parts[j] = '<pre><span class="code-lang">' + lang + '</span>' + NL + body + '</pre>';
    }
    result = parts.join('');
  } else {
    var lines = s.split(NL), outLines = [];
    for (var li = 0; li < lines.length; li++) {
      var line = lines[li], t = line.trim();
      if (t.indexOf('- ') === 0 || t.indexOf('* ') === 0) {
        outLines.push('<div style="margin-left:14px;">• ' + boldHtml(linkifyMarkdown(t.slice(2))) + '</div>');
      } else if (t.indexOf('> ') === 0) {
        outLines.push('<blockquote>' + boldHtml(linkifyMarkdown(t.slice(2))) + '</blockquote>');
      } else if (t === '---') {
        outLines.push('<hr>');
      } else {
        outLines.push(boldHtml(linkifyMarkdown(line)));
      }
    }
    result = outLines.join(NL);
  }
  return result.replace(/@@RICH([0-9]+)@@/g, function(all, idx){ return rich[parseInt(idx, 10)] || ''; });
}

function sendChatMessage(){
  var inp = document.getElementById('chat-input');
  var sendBtn = document.getElementById('btn-send-chat');
  var statusSpan = document.getElementById('chat-status');
  if (!inp || !sendBtn) return;
  var text = inp.value.trim();
  var attsToSend = currentChatAttachments.slice();
  if (!text && !attsToSend.length) return;

  if (text.startsWith('/')) {
    var cmd = text.trim().toLowerCase().split(/\\s+/)[0];
    if (cmd === '/clean' || cmd === '/clear' || cmd === '/new') {
      chatHistory = [];
      clearChatReply();
      document.getElementById('chat-messages').innerHTML = '';
      appendChatMessage('system', 'Konteks percakapan telah dibersihkan. Siap menerima instruksi baru.');
      inp.value = '';
      return;
    }
    if (cmd === '/help') {
      inp.value = '';
      var helpMd = '### 💡 Panduan Lengkap SmartAI Assistant & Commands\\n\\n' +
        '**Daftar Perintah (Commands):**\\n' +
        '- `/help` : Menampilkan panduan lengkap seluruh command, fitur, dan kapabilitas sistem.\\n' +
        '- `/clean` atau `/clear` atau `/new` : Membersihkan histori pesan chat dan me-reset konteks memory percakapan.\\n' +
        '- `/status` : Memeriksa status konektivitas gateway 9router, active model, dan status koneksi database SSOT Tangguh LNG (DELL380/LNG).\\n' +
        '- `/staging` : Membuka lembar kerja Staging Proposals untuk review & commit usulan perubahan data.\\n' +
        '- `/theme` : Mengganti tema tampilan secara cepat antara Dark Mode dan Light Mode.\\n' +
        '- `/export` : Panduan format ekspor data rekayasa ke format spreadsheet Excel (`.xlsx`), CSV (`.csv`), atau Word (`.docx`).\\n\\n' +
        '- `/report` : Membuka laporan HTML di tab workspace (contoh: `report instrument index unit 2500`, `instrument index UCC ORF`, `datasheet tag 023-PIT-32108`).\\n\\n' +
        '**Kapabilitas Rekayasa I&C Tangguh LNG:**\\n' +
        '- **Kueri SSOT Langsung**: Ketik tag, loop, panel, atau kabel (contoh: `cari tag 023-PIT-32108`, `cek spare terminal di JB 070-CAJB-38310`, `rincian loop 023-FIC-1001`).\\n' +
        '- **Perubahan Data (CRUD Terkontrol)**: Ketik instruksi perubahan (contoh: `update location 070-CAJB-38310 menjadi FIELD`). Sistem otomatis memvalidasi kaidah rekayasa dan menempatkan ke Staging sandbox untuk dikonfirmasi.\\n' +
        '- **Analisis Multi-Dokumen**: Gunakan tombol `📎▾` untuk melampirkan file PDF, Excel, Word, DWG/gambar, atau rekaman suara untuk dianalisis bersama data SSOT.';
      appendChatMessage('assistant', helpMd);
      return;
    }
    if (cmd === '/status') {
      inp.value = '';
      var m = getSelectedModel();
      var uInfo = '{{ info.unit }} (ID: {{ info.unit_id }})';
      var adm = '{{ "Admin (Write Access)" if admin else "Viewer (Read-Only)" }}';
      var statusMd = '### ⚙️ System & Connection Status\\n\\n' +
        '- **AI Gateway**: `9router Gateway (:20128)`\\n' +
        '- **Active Model**: `' + m + '`\\n' +
        '- **Target SSOT Database**: `SQL Server DELL380 / CLIENT / LNG`\\n' +
        '- **Active Unit Scope**: `' + uInfo + '`\\n' +
        '- **Hak Akses User**: `' + adm + '`\\n' +
        '- **Staging Engine**: `Active (3-Tier Validation & Atomic Rollback)`';
      appendChatMessage('assistant', statusMd);
      return;
    }
    if (cmd === '/staging') {
      inp.value = '';
      openWorkspaceTab('staging', 'Staging Proposals', '/api/staging/proposals', '📋', true);
      appendChatMessage('system', 'Membuka lembar kerja Staging Proposals...');
      return;
    }
    if (cmd === '/theme') {
      inp.value = '';
      toggleTheme();
      appendChatMessage('system', 'Tema tampilan telah diubah.');
      return;
    }
  }

  var prov = '9router';
  var model = getSelectedModel();
  var key = localStorage.getItem('smartai_key_9router') || '';
  var baseUrl = localStorage.getItem('smartai_url_9router') || 'http://localhost:20128/v1';

  var sentReply = chatReplyTo;
  var msgId = chatMsgIdCounter++;
  appendChatMessage('user', text || '(Lampiran file)', attsToSend, msgId);
  chatHistory.push({ id: msgId, role: 'user', content: text, attachments: attsToSend });

  inp.value = '';
  clearChatReply();
  currentChatAttachments = [];
  renderChatAttachmentBar();
  inp.disabled = true;
  sendBtn.disabled = true;
  if (statusSpan) statusSpan.textContent = 'Thinking...';

  // Format history payload (omit heavy base64 data to avoid payload bloating)
  var histPayload = chatHistory.slice(-10).map(function(m){
    return {
      role: m.role,
      content: m.content
    };
  });

  fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      provider: prov,
      model: model,
      api_key: key,
      base_url: baseUrl,
      message: text,
      attachments: attsToSend,
      reply_to: sentReply,
      history: histPayload.slice(0, -1)
    })
  })
  .then(function(res){
    return res.text().then(function(rawText){
      var data;
      try {
        data = JSON.parse(rawText);
      } catch (e) {
        if (!res.ok) {
          throw new Error('Server HTTP ' + res.status + ': ' + (rawText ? rawText.slice(0, 150) : 'empty response'));
        }
        throw new Error('Invalid JSON response: ' + (rawText ? rawText.slice(0, 150) : 'empty body'));
      }
      if (!res.ok && !data.error) {
        data.error = 'Server HTTP ' + res.status;
      }
      return data;
    });
  })
  .then(function(data){
    inp.disabled = false;
    sendBtn.disabled = false;
    if (statusSpan) statusSpan.textContent = 'Ready';
    if (data.error) {
      // Auto-pop failed turn from history so user can retry without stale context
      if (chatHistory.length) chatHistory.pop();
      if (sentReply && !chatReplyTo) { chatReplyTo = sentReply; renderChatReplyChip(); }
      appendChatMessage('system', 'Error: ' + data.error);
    } else {
      var reply = data.reply || 'No response';
      var asstId = chatMsgIdCounter++;
      appendChatMessage('assistant', reply, null, asstId, data.staging_proposal);
      chatHistory.push({ id: asstId, role: 'assistant', content: reply });
      var seenUrls = {};
      var links = [];
      (data.files || []).forEach(function(f){
        var u = String(f.url || '');
        if (!/^\\/exports\\/[A-Za-z0-9._-]+$/i.test(u) || seenUrls[u]) return;
        seenUrls[u] = 1;
        links.push('<a href="' + u.replace(/\"/g, '&quot;') + '" download style="display:inline-block;margin:4px 6px 0 0;padding:4px 9px;background:#107C41;color:#fff;text-decoration:none;border-radius:2px;font-weight:bold;">📥 ' + escapeHtml(f.filename || u.split('/').pop()) + '</a>');
      });
      if (links.length) {
        appendChatMessage('system', '<span style="font-weight:bold;">Akses unduh:</span>' + links.join(''));
      }
      var rpts = data.reports || (data.report ? [data.report] : []);
      (rpts || []).forEach(function(card){
        if (!card || !card.kind) return;
        openReportTab(card.kind, card.scope, card.title || card.label, card.rev);
      });
    }
    inp.focus();
  })
  .catch(function(err){
    inp.disabled = false;
    sendBtn.disabled = false;
    if (statusSpan) statusSpan.textContent = 'Ready';
    // Auto-pop failed turn from history on network/server error
    if (chatHistory.length) chatHistory.pop();
    if (sentReply && !chatReplyTo) { chatReplyTo = sentReply; renderChatReplyChip(); }
    appendChatMessage('system', 'Network / Server Error: ' + err.message);
    inp.focus();
  });
}

function closeAllMenus(){
  document.querySelectorAll('.menubar .menuitem').forEach(function(i){ i.classList.remove('active'); });
}

function initMenuBar(){
  var items = document.querySelectorAll('.menubar .menuitem');
  items.forEach(function(item){
    item.addEventListener('click', function(e){
      if (e.target.closest('.dd')) {
        if (!e.target.closest('.ddhead')) closeAllMenus();
        e.stopPropagation();
        return;
      }
      var wasActive = item.classList.contains('active');
      closeAllMenus();
      if (!wasActive) {
        item.classList.add('active');
      }
      e.stopPropagation();
    });
  });
  document.addEventListener('click', function(e){
    closeAllMenus();
  });
}

function initDraggableDialogs(){
  document.addEventListener('mousedown', function(e){
    var dt = e.target.closest('.dt');
    if (!dt || e.target.closest('.x') || e.target.closest('button') || e.target.closest('input') || e.target.closest('select') || e.target.closest('textarea')) return;
    var dlg = dt.closest('.dlg');
    if (!dlg) return;
    
    e.preventDefault();
    var rect = dlg.getBoundingClientRect();
    var startX = e.clientX;
    var startY = e.clientY;
    var initialLeft = rect.left;
    var initialTop = rect.top;
    
    dlg.style.position = 'fixed';
    dlg.style.left = initialLeft + 'px';
    dlg.style.top = initialTop + 'px';
    dlg.style.margin = '0';
    dlg.style.transform = 'none';
    
    function onMouseMove(ev){
      var dx = ev.clientX - startX;
      var dy = ev.clientY - startY;
      dlg.style.left = (initialLeft + dx) + 'px';
      dlg.style.top = (initialTop + dy) + 'px';
    }
    
    function onMouseUp(){
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
    }
    
    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
  });
}

window.addEventListener('DOMContentLoaded', function(){
  initResizers();
  loadChatKeys();
  initMenuBar();
  initDraggableDialogs();
});

window.addEventListener('keydown', function(e){
  if (e.key === 'F7') { e.preventDefault(); tgPane('leftdock'); }
  else if (e.key === 'F8') { e.preventDefault(); openRefExplorer(); }
});
function setTab(t){
  var tab = document.getElementById('tabtitle');
  if (tab) {
    tab.textContent = t;
    tab.style.display = '';
  }
}
function openLoop(id){ setTab('Loop ' + id);
  htmx.ajax('GET','/props/loop/' + id,'#dlgslot'); }
function openTag(id){ setTab('Tag ' + id);
  htmx.ajax('GET','/props/tag/' + id,'#dlgslot'); }
function openCSTag(id){ setTab('CS Tag ' + id);
  htmx.ajax('GET','/props/cstag/' + id,'#dlgslot'); }
function openPanel(id){ setTab('Panel ' + id);
  htmx.ajax('GET','/props/panel/' + id,'#dlgslot'); }
function openCable(id){ setTab('Cable ' + id);
  htmx.ajax('GET','/props/cable/' + id,'#dlgslot'); }
function openSpec(id){ setTab('Spec ' + id);
  htmx.ajax('GET','/props/spec/' + id,'#dlgslot'); }
function openDrawing(id){ setTab('Drawing ' + id);
  htmx.ajax('GET','/props/drawing/' + id,'#dlgslot'); }
function openHookup(id){ setTab('Hook-Up ' + id);
  htmx.ajax('GET','/props/hookup/' + id,'#dlgslot'); }
function openController(id){ setTab('Controller ' + id);
  htmx.ajax('GET','/props/controller/' + id,'#dlgslot'); }
function openLine(id){ setTab('Line ' + id);
  htmx.ajax('GET','/props/line/' + id,'#dlgslot'); }
function openEquipment(id){ setTab('Equipment ' + id);
  htmx.ajax('GET','/props/equipment/' + id,'#dlgslot'); }
function openPropsItem(props, id){
  if (props === 'loop') openLoop(id);
  else if (props === 'tag') openTag(id);
  else if (props === 'cstag') openCSTag(id);
  else if (props === 'panel') openPanel(id);
  else if (props === 'cable') openCable(id);
  else if (props === 'spec') openSpec(id);
  else if (props === 'drawing') openDrawing(id);
  else if (props === 'hookup') openHookup(id);
  else if (props === 'controller') openController(id);
  else if (props === 'line') openLine(id);
  else if (props === 'equipment') openEquipment(id);
}
var LIST_KIND={CMPNT_TYPE_ID:'instr_type',CMPNT_LOC_ID:'location',CMPNT_SYS_IO_TYPE_ID:'io_type',CMPNT_CERTIF_ID:'certification',SIGNAL_TYPE_ID:'signal_type',LINEAR_TYPE_ID:'linear_type',CMPNT_MFR_ID:'mfr',DWG_ID:'drawings',EQUIP_ID:'equipments',LINE_ID:'lines',LOOP_PROC_ID:'loop_proc',LOOP_TYPE_ID:'loop_type',LOOP_FUNC_ID:'loop_func',LOOP_CRITICALITY_ID:'criticality'};
function openListItems(kind){
  window.__listKind=kind;
  fetch('/listitems/'+encodeURIComponent(kind)).then(function(r){return r.text();}).then(function(h){
    var s=document.getElementById('listslot');
    if(!s){s=document.createElement('div');s.id='listslot';document.body.appendChild(s);}
    s.innerHTML=h;
  });
}
function closeListItems(){ var s=document.getElementById('listslot'); if(s) s.innerHTML=''; }
function pickListItem(v){
  if(window.__listKind==='loops' && v){ closeListItems(); openLoop(Number(v)); return; }
  var sel=window.__listSel; if(sel && v){ sel.value=v; sel.dispatchEvent(new Event('change',{bubbles:true})); } closeListItems();
}
function decorateSelects(){
  document.querySelectorAll('#dlgslot select').forEach(function(s){
    if(s.dataset.decorated) return;
    var k=LIST_KIND[s.name]; if(!k) return;
    s.dataset.decorated='1';
    var row=document.createElement('div'); row.className='selrow';
    s.parentNode.insertBefore(row,s); row.appendChild(s);
    var b=document.createElement('button'); b.type='button'; b.className='ellbtn'; b.textContent='...';
    b.onclick=function(){ window.__listSel=s; openListItems(k); };
    row.appendChild(b);
  });
}
function navSibling(dir){
  var f=document.querySelector('#dlgslot form'); if(!f) return;
  var ids=(f.dataset.siblings||'').split(',').filter(Boolean).map(Number);
  var i=Number(f.dataset.sibidx||-1);
  if(i<0){ var parts=(f.getAttribute('action')||'').split('/'); var last=parts[parts.length-1]; i=ids.indexOf(Number(last)); }
  var j=i+dir; if(j>=0&&j<ids.length) openTag(ids[j]);
}
document.body.addEventListener('htmx:afterSwap',function(){setTimeout(decorateSelects,0);});
window.addEventListener('DOMContentLoaded',decorateSelects);
function closeDlg(){ document.getElementById('dlgslot').innerHTML = ''; closeListItems(); }
function submitProps(btn, close){
  window.__pc = close ? 1 : 0;
  var f = btn.closest('form');
  if (f) { if (f.requestSubmit) f.requestSubmit(); else f.submit(); }
}
document.body.addEventListener('htmx:afterRequest', function(e){
  if (e.detail && e.detail.successful && window.__pc === 1 && e.detail.elt && e.detail.elt.closest && e.detail.elt.closest('#dlgslot')) {
    closeDlg(); window.__pc = 0;
  }
});

function openAdminModal(mode){
  var modalHtml = '';
  if (mode === 'staging_pending') {
    modalHtml = '<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">' +
      '<div class="dlg" style="width:1100px;max-width:95vw;">' +
        '<div class="dt">' +
          '<span>&#128221; Staging Proposals (LNG.SMARTAI_STAGING)</span>' +
          '<span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>' +
        '</div>' +
        '<div style="padding:10px;">' +
          '<div style="display:flex;gap:8px;margin-bottom:10px;align-items:center;">' +
            '<button class="tbtn" onclick="refreshStagingPending()" style="min-width:80px;">&#128260; Refresh</button>' +
            '<label style="cursor:pointer;display:inline-flex;align-items:center;gap:4px;font-size:11px;">' +
              '<input type="file" id="batch-upload-input" accept=".xlsx,.xls,.csv" style="display:none;" onchange="handleBatchUpload(this.files)">' +
              '&#128206; Upload Batch Excel/CSV' +
            '</label>' +
            '<span id="batch-upload-status" style="font-size:10px;color:#666;"></span>' +
          '</div>' +
          '<div id="staging-pending-content">Loading...</div>' +
        '</div>' +
      '</div></div>';
  } else if (mode === 'staging_audit') {
    modalHtml = '<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">' +
      '<div class="dlg" style="width:1100px;max-width:95vw;">' +
        '<div class="dt">' +
          '<span>&#128203; Staging & Audit Log (LNG.SMARTAI_AUDIT)</span>' +
          '<span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>' +
        '</div>' +
        '<div style="padding:10px;">' +
          '<button class="tbtn" onclick="refreshStagingAudit()" style="margin-bottom:8px;min-width:80px;">&#128260; Refresh</button>' +
          '<div id="staging-audit-content">Loading...</div>' +
        '</div>' +
      '</div></div>';
  } else {
    // Server-rendered admin data (JSON -> table dialog), covers all admin modes
    var slot = document.getElementById('dlgslot');
    slot.innerHTML = '<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">' +
      '<div class="dlg" style="width:1100px;max-width:96vw;">' +
        '<div class="dt"><span id="adm-title">Administration</span>' +
        '<span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span></div>' +
        '<div id="adm-req-note" style="display:none;padding:4px 10px 0;font-size:10px;color:#C00;"></div>' +
        '<div id="adm-tools" style="padding:6px 10px 0;"></div>' +
        '<div style="padding:10px;max-height:70vh;overflow:auto;" id="adm-body">Loading...</div>' +
      '</div></div>';
    loadAdminData(mode, '', '');
    return;
  }
  document.getElementById('dlgslot').innerHTML = modalHtml;
  if (mode === 'staging_pending') refreshStagingPending();
  else if (mode === 'staging_audit') refreshStagingAudit();
}

function loadAdminData(mode, groupId, pauId){
  var body = document.getElementById('adm-body');
  if (!body) return;
  body.innerHTML = '<div style="text-align:center;padding:20px;color:#666;">Loading...</div>';
  var url = '/api/admin/data?mode=' + mode;
  if (groupId !== '' && groupId != null) url += '&group_id=' + groupId;
  if (pauId !== '' && pauId != null) url += '&pau_id=' + pauId;
  fetch(url)
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      var d = res.d || {};
      if (!res.ok) { body.innerHTML = '<div style="color:#C00;padding:10px;">' + (d.error || 'Error') + '</div>'; return; }
      var rows = d.rows || [], heads = d.headers || [];
      var meta = (typeof ADM_WRITE_META !== 'undefined') ? ADM_WRITE_META[mode] : null;
      window.__admMode = mode; window.__admRows = rows; window.__admSel = null; window.__admMeta = meta;
      var tt = document.getElementById('adm-title');
      if (tt && d.title) tt.textContent = d.title;
      var tools = document.getElementById('adm-tools');
      if (tools) {
        var btns = meta ? ('<button class="tbtn" onclick="admNew()">New...</button>'
          + '<button class="tbtn" onclick="admEdit()">Edit...</button>'
          + '<button class="tbtn" onclick="admDelete()">Delete</button>') : '';
        tools.innerHTML = '<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">'
          + btns
          + '<button class="tbtn" onclick="loadAdminData(window.__admMode, &#39;&#39;, &#39;&#39;)">Refresh</button>'
          + '<button class="tbtn" onclick="window.open(&#39;/api/admin/export?mode=&#39;+encodeURIComponent(window.__admMode),&#39;_blank&#39;)">Export CSV</button>'
          + '<input id="adm-search" placeholder="Search..." oninput="filterAdmRows(this.value)" style="padding:2px 6px;border:1px solid #999;font-size:11px;width:180px;">'
          + '<span id="adm-count" style="color:#666;font-size:10px;">' + rows.length + ' item(s)</span>'
          + (meta ? '<span style="color:#666;font-size:10px;">· Select a row, then Edit / Delete.</span>' : '')
          + '</div>';
      }
      var note = document.getElementById('adm-req-note');
      if (note) {
        if (mode === 'dom_access') {
          note.style.display = 'block';
          note.style.color = '#666';
          note.innerHTML = 'Access Rights — File &gt; Domain Definition... &gt; Access (edit: select row &gt; Edit)' +
            (groupId !== '' && groupId != null ? ' &#183; <a href="javascript:void(0)" onclick="loadAdminData(&#39;dom_access&#39;,&#39;&#39;,&#39;&#39;)">back to groups</a>' : '');
        } else note.style.display = 'none';
      }
      var t = document.querySelector('#adm-body table');
      var html = '<div style="font-weight:bold;color:#0A246A;margin-bottom:6px;">' + escAdm(d.title || mode) + '</div>';
      if (!rows.length) {
        html += '<div style="text-align:center;padding:20px;color:#666;">No data.</div>';
      } else {
        html += '<table style="border-collapse:collapse;font-size:11px;width:100%;"><thead><tr>' +
          heads.map(function(h){ return '<th style="border:1px solid #999;background:#DEEAF6;padding:3px 6px;text-align:left;position:sticky;top:0;">' + escAdm(h) + '</th>'; }).join('') +
          '</tr></thead><tbody>';
        rows.forEach(function(r, i){
          var clickable = (mode === 'dom_access' && !pauId);
          var sel = !!meta && !clickable;
          html += '<tr data-idx="' + i + '" style="cursor:' + ((clickable || sel) ? 'pointer' : 'default') + ';"' +
            (clickable ? ' onclick="loadAdminData(&#39;dom_access&#39;,&#39;' + ((groupId !== '' && groupId != null) ? groupId : r[0]) + '&#39;,&#39;' + ((groupId !== '' && groupId != null) ? r[0] : '') + '&#39;)"'
                       : (sel ? ' onclick="admSelRow(' + i + ')"' : '')) +
            '>' + r.map(function(c){
              return '<td style="border:1px solid #ccc;padding:2px 6px;">' + escAdm(c == null ? '' : c) + '</td>';
            }).join('') + '</tr>';
        });
        html += '</tbody></table>';
      }
      body.innerHTML = html;
    })
    .catch(function(e){ body.innerHTML = '<div style="color:#C00;padding:10px;">Error: ' + e.message + '</div>'; });
}
function escAdm(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function filterAdmRows(q){
  var ql = String(q||'').toLowerCase(), vis = 0;
  document.querySelectorAll('#adm-body tbody tr').forEach(function(tr){
    var match = !ql || tr.textContent.toLowerCase().indexOf(ql) >= 0;
    tr.style.display = match ? '' : 'none';
    if (match) vis++;
  });
  var cnt = document.getElementById('adm-count');
  if (cnt) cnt.textContent = vis + ' item(s)';
}

function tgAdmFileM(){
  var s=document.getElementById('adm-msub'); if(!s) return;
  s.style.display=(s.style.display==='none'?'block':'none');
}
function tgAdmFile(){
  var s=document.getElementById('adm-file-sub'); if(!s) return;
  s.style.display=(s.style.display==='none'?'block':'none');
}
function tgAdmGroup(id, el){
  var g=document.getElementById(id); if(!g) return;
  var open=(g.style.display!=='none');
  g.style.display=open?'none':'block';
  if(el){
    var label=String(el.innerHTML).replace(/^(?:&#9656;|&#9662;|▸|▾)\\s*/,'');
    el.innerHTML=(open?'&#9656; ':'&#9662; ')+label;
  }
}
function admSelRow(i){
  document.querySelectorAll('#adm-body tr[data-idx]').forEach(function(tr){ tr.style.background=''; });
  var tr=document.querySelector('#adm-body tr[data-idx="'+i+'"]');
  if(tr) tr.style.background='#DEEAF6';
  window.__admSel=i;
}
function admKeyOf(row){
  var m=window.__admMeta||{}, k={}, pi=m.pkIdx||0;
  if(!Array.isArray(pi)) pi=[pi];
  (m.pk||[]).forEach(function(p,i){ k[p]=row[pi[i]]; });
  return k;
}
function admNew(){ admForm('create', {}); }
function admEdit(){
  if(window.__admSel==null){ alert('Pilih baris dulu / select a row first.'); return; }
  admForm('update', admKeyOf(window.__admRows[window.__admSel]));
}
function admDelete(){
  if(window.__admSel==null){ alert('Pilih baris dulu / select a row first.'); return; }
  if(!confirm('Hapus record ini / delete this record?')) return;
  var k=admKeyOf(window.__admRows[window.__admSel]);
  fetch('/api/admin/record',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({mode:window.__admMode,action:'delete',key:k,values:{}})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if(!res.ok || res.d.error){ alert((res.d&&res.d.error)||'Delete failed'); return; }
      closeDlg();
      loadAdminData(window.__admMode, '', '');
    })
    .catch(function(e){ alert('Error: '+e.message); });
}
function admForm(action, key){
  var m=window.__admMeta; if(!m) return;
  var slot=document.getElementById('dlgslot');
  var row=(action==='update' && window.__admSel!=null) ? window.__admRows[window.__admSel] : null;
  var ui=m.ui, fields='';
  var st='style="width:100%;padding:3px;border:1px solid #999;box-sizing:border-box;"';
  if(ui){
    fields=(ui.f||[]).map(function(f){
      var col=f[0], lab=f[1], kind=f[2], ci=-1;
      (m.cols||[]).forEach(function(c){ if(c.n===col) ci=c.i; });
      var v=(row && ci>=0 && row[ci]!=null)?row[ci]:'';
      if(kind==='c'){ return '<label style="display:block;margin:6px 0;font-size:11px;"><input type="checkbox" id="af_'+col+'" '+(String(v).toUpperCase()==='Y'?'checked':'')+'> '+escAdm(lab)+'</label>'; }
      if(kind==='p'){ return '<label style="display:block;margin-bottom:6px;font-size:11px;">'+escAdm(lab)+'<input type="password" id="af_'+col+'" maxlength="20" value="'+escAdm(v)+'" '+st+'></label>'
        +'<label style="display:block;margin-bottom:6px;font-size:11px;">Verify new password<input type="password" id="afv_'+col+'" maxlength="20" '+st+'></label>'; }
      if(kind==='a'){ return '<label style="display:block;margin-bottom:6px;font-size:11px;">'+escAdm(lab)+'<textarea id="af_'+col+'" rows="2" '+st+'>'+escAdm(v)+'</textarea></label>'; }
      if(kind==='dept'){ var opts=(m.dept||[]).map(function(d){return '<option value="'+d[0]+'"'+(String(v)===String(d[0])?' selected':'')+'>'+escAdm(d[1])+'</option>';}).join('');
        return '<label style="display:block;margin-bottom:6px;font-size:11px;">'+escAdm(lab)+'<select id="af_'+col+'" '+st+'>'+opts+'</select></label>'; }
      if(kind==='priv'){ var nm=['Denied','View','Modify','Full'];
        var rd=nm.map(function(n,i){return '<label style="margin-right:10px;font-size:11px;"><input type="radio" name="af_priv" value="'+i+'"'+(String(v)===String(i)?' checked':'')+'> '+n+'</label>';}).join('');
        return '<div style="margin-bottom:6px;font-size:11px;">'+escAdm(lab)+'<div style="margin-top:3px;">'+rd+'</div></div>'; }
      var mx=(col==='USER_NAME')?' maxlength="30" oninput="this.value=this.value.toUpperCase()"':'';
      return '<label style="display:block;margin-bottom:6px;font-size:11px;">'+escAdm(lab)+'<input id="af_'+col+'" value="'+escAdm(v)+'"'+mx+' '+st+'></label>';
    }).join('');
  } else {
    fields=(m.pk||[]).map(function(pk){
      return '<label style="display:block;margin-bottom:6px;font-size:11px;">'+pk+
        '<input id="af_'+pk+'" value="'+(key[pk]!=null?escAdm(key[pk]):'')+'" '+(action!=='create'?'readonly style="width:100%;padding:3px;border:1px solid #bbb;background:#f3f3f3;"':st)+'></label>';
    }).join('');
    fields += (m.cols||[]).filter(function(c){return c.i>=0;}).map(function(c){
      var v=(row && row[c.i]!=null) ? row[c.i] : '';
      return '<label style="display:block;margin-bottom:6px;font-size:11px;">'+escAdm(c.l)+' <span style="color:#888;">('+escAdm(c.n)+')</span>'+
        '<input id="af_'+c.n+'" value="'+escAdm(v)+'" '+st+'></label>';
    }).join('');
  }
  var title=(ui?ui.title:(action==='create'?'New Record':'Edit Record'))+' \u2014 '+(action==='create'?'New':'Edit');
  var bar='<div style="margin-bottom:8px;">'
   +'<button class="tbtn" onclick="admNew()">New</button> '
   +'<button class="tbtn" onclick="admEdit()">Edit</button> '
   +'<button class="tbtn" onclick="admDelete()">Delete</button> '
   +'<button class="tbtn" onclick="admSubmit(&#39;'+action+'&#39;)">Apply</button> '
   +'<button class="tbtn" onclick="closeDlg()">Close</button></div>';
  slot.innerHTML='<div class="dlgwrap" onclick="if(event.target===this)closeDlg()"><div class="dlg" style="width:520px;max-width:95vw;">'
   +'<div class="dt"><span>'+title+'</span>'
   +'<span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span></div>'
   +'<div style="padding:12px;max-height:70vh;overflow:auto;">'
   +bar
   +'<div id="af_err" style="color:#C00;font-size:11px;margin-bottom:8px;display:none;"></div>'
   +'<div id="af_ok" style="color:#080;font-size:11px;margin-bottom:8px;display:none;">Saved.</div>'
   +fields
   +'</div></div></div>';
}
function admSubmit(action){
  var m=window.__admMeta; if(!m){ closeDlg(); return; }
  var err=document.getElementById('af_err'), okn=document.getElementById('af_ok');
  if(err) err.style.display='none'; if(okn) okn.style.display='none';
  var key={}, vals={};
  if(m.ui){
    (m.ui.f||[]).forEach(function(f){
      var col=f[0], kind=f[2], el=document.getElementById('af_'+col);
      if(kind==='c'){ vals[col]=el&&el.checked?'Y':'N'; return; }
      if(kind==='priv'){ var r=document.querySelector('input[name="af_priv"]:checked'); vals[col]=r?r.value:'0'; return; }
      if(kind==='p'){ var v=el?el.value:'', vf=document.getElementById('afv_'+col);
        if(action==='create' || v!==''){ if(!vf || vf.value!==v){ if(err){err.textContent='Password dan Verify new password tidak sama.';err.style.display='block';} throw new Error('pwd'); } }
        if(v===''){ return; } vals[col]=v; return; }
      vals[col]=el?el.value:'';
    });
  } else {
    (m.pk||[]).forEach(function(pk){ var el=document.getElementById('af_'+pk); if(el) key[pk]=el.value; });
    (m.cols||[]).forEach(function(c){ if(c.i>=0){ var el=document.getElementById('af_'+c.n); if(el) vals[c.n]=el.value; } });
  }
  fetch('/api/admin/record',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({mode:window.__admMode,action:action,key:key,values:vals})})
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if(!res.ok || res.d.error){ if(err){ err.textContent=(res.d&&res.d.error)||'Save failed'; err.style.display='block'; } else alert('Save failed'); return; }
      if(okn) okn.style.display='block';
      loadAdminData(window.__admMode, '', '');
    })
    .catch(function(e){ if(e.message==='pwd') return; if(err){ err.textContent='Error: '+e.message; err.style.display='block'; } });
}


function refreshStagingPending(){
  var cont = document.getElementById('staging-pending-content');
  if (!cont) return;
  cont.innerHTML = '<div style="text-align:center;padding:20px;color:#666;">Loading proposals...</div>';
  fetch('/api/staging/pending')
    .then(r => r.json())
    .then(data => renderStagingPendingTable(data))
    .catch(err => cont.innerHTML = '<div style="color:#C00;padding:10px;">Error: ' + err.message + '</div>');
}

function refreshStagingAudit(){
  var cont = document.getElementById('staging-audit-content');
  if (!cont) return;
  cont.innerHTML = '<div style="text-align:center;padding:20px;color:#666;">Loading audit log...</div>';
  fetch('/api/staging/audit')
    .then(r => r.json())
    .then(data => renderStagingAuditTable(data))
    .catch(err => cont.innerHTML = '<div style="color:#C00;padding:10px;">Error: ' + err.message + '</div>');
}

function renderStagingPendingTable(data){
  var cont = document.getElementById('staging-pending-content');
  if (!cont) return;
  var rows = data.rows || [];
  if (!rows.length) {
    cont.innerHTML = '<div style="text-align:center;padding:20px;color:#666;">No pending proposals.</div>';
    return;
  }
  
  // Group by BATCH_ID
  var batches = {};
  rows.forEach(function(r){
    var bid = r[1] || 'SINGLE';
    if (!batches[bid]) batches[bid] = [];
    batches[bid].push(r);
  });
  
  var html = '<div style="max-height:600px;overflow:auto;">';
  var batchIds = Object.keys(batches).sort();
  batchIds.forEach(function(bid){
    var items = batches[bid];
    var isBatch = bid !== 'SINGLE' && items.length > 1;
    var validCount = items.filter(function(r){ return r[6] !== 'BLOCKED'; }).length;
    var errorCount = items.length - validCount;
    var canCommit = errorCount === 0 && validCount > 0;
    
    html += '<div style="border:1px solid #ACA899;border-radius:4px;margin-bottom:8px;background:#FAFAFA;">';
    html += '  <div style="background:#E8E4D0;padding:6px 10px;border-bottom:1px solid #ACA899;display:flex;justify-content:space-between;align-items:center;">';
    html += '    <span style="font-weight:bold;">Batch: ' + escapeHtml(bid) + '</span>';
    html += '    <span style="font-size:11px;color:#555;">' + items.length + ' items (' + validCount + ' valid, ' + errorCount + ' blocked)</span>';
    html += '  </div>';
    html += '  <div style="padding:6px;">';
    html += '    <table style="width:100%;border-collapse:collapse;font-size:10px;">';
    html += '      <thead><tr style="background:#E8E4D0;">';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Change ID</th>';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Type</th>';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Entity</th>';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Target Key</th>';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Rule Check</th>';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Notes</th>';
    html += '        <th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">Actions</th>';
    html += '      </tr></thead><tbody>';
    items.forEach(function(r){
      var cid = r[0];
      var ruleCheck = r[6] || '';
      var ruleColor = ruleCheck === 'BLOCKED' ? '#C00' : (ruleCheck === 'PASSED' ? '#060' : '#960');
      html += '      <tr>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;">' + escapeHtml(cid) + '</td>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;">' + escapeHtml(r[2]) + '</td>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;">' + escapeHtml(r[3]) + '</td>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;font-family:Consolas,monospace;">' + escapeHtml(r[4]) + '</td>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;color:' + ruleColor + ';font-weight:bold;">' + escapeHtml(ruleCheck) + '</td>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="' + escapeHtml(r[7] || '') + '">' + escapeHtml(r[7] || '') + '</td>';
      html += '        <td style="border:1px solid #ACA899;padding:2px 4px;display:flex;gap:3px;">';
      if (ruleCheck !== 'BLOCKED') {
        html += '          <button class="tbtn" data-cid="' + escapeHtml(cid) + '" onclick="commitSingleChange(this.dataset.cid)" style="padding:1px 6px;font-size:9px;background:#D4EDDA;border-color:#28A745;color:#155724;" title="Commit this change">&#9989;</button>';
      }
      html += '          <button class="tbtn" data-cid="' + escapeHtml(cid) + '" onclick="rejectSingleChange(this.dataset.cid)" style="padding:1px 6px;font-size:9px;background:#F8D7DA;border-color:#DC3545;color:#721C24;" title="Reject this change">&#10060;</button>';
      html += '        </td>';
      html += '      </tr>';
    });
    html += '    </tbody></table>';
    if (isBatch && canCommit) {
      html += '    <div style="margin-top:6px;padding-top:6px;border-top:1px dashed #ACA899;display:flex;gap:6px;justify-content:flex-end;">';
      html += '      <button class="tbtn" data-bid="' + escapeHtml(bid) + '" onclick="commitBatch(this.dataset.bid)" style="font-weight:bold;background:#D4EDDA;border-color:#28A745;color:#155724;">&#9989; Approve & Commit Batch (' + validCount + ' items)</button>';
      html += '      <button class="tbtn" data-bid="' + escapeHtml(bid) + '" onclick="rejectBatch(this.dataset.bid)" style="background:#F8D7DA;border-color:#DC3545;color:#721C24;">&#10060; Reject Batch</button>';
      html += '    </div>';
    }
    html += '  </div>';
    html += '</div>';
  });
  html += '</div>';
  cont.innerHTML = html;
}

function renderStagingAuditTable(data){
  var cont = document.getElementById('staging-audit-content');
  if (!cont) return;
  var rows = data.rows || [];
  if (!rows.length) {
    cont.innerHTML = '<div style="text-align:center;padding:20px;color:#666;">No audit records.</div>';
    return;
  }
  var html = '<div style="max-height:600px;overflow:auto;">';
  html += '<table style="width:100%;border-collapse:collapse;font-size:10px;">';
  html += '  <thead><tr style="background:#E8E4D0;">';
  var headers = data.headers || ['Audit ID', 'Batch ID', 'Change ID', 'Action', 'Table', 'Record Key', 'Executed By', 'Status', 'Executed At', 'SPI Verified'];
  headers.forEach(function(h){ html += '<th style="border:1px solid #ACA899;padding:2px 4px;text-align:left;">' + escapeHtml(h) + '</th>'; });
  html += '  </tr></thead><tbody>';
  rows.forEach(function(r){
    html += '  <tr>';
    r.forEach(function(c, i){
      var val = c === null ? '' : escapeHtml(String(c));
      var cls = '';
      if (i === 7) { // Status
        cls = val === 'COMMITTED' ? 'style="color:#060;font-weight:bold;"' : (val === 'REJECTED' ? 'style="color:#C00;font-weight:bold;"' : '');
      }
      if (i === 9) { // SPI Verified
        cls = val === '1' || val === 'True' ? 'style="color:#060;"' : 'style="color:#C00;"';
        val = val === '1' || val === 'True' ? '&#9989;' : '&#10060;';
      }
      html += '<td style="border:1px solid #ACA899;padding:2px 4px;' + cls + '">' + val + '</td>';
    });
    html += '  </tr>';
  });
  html += '  </tbody></table>';
  html += '</div>';
  cont.innerHTML = html;
}

function commitSingleChange(changeId){
  if (!confirm('Commit change ' + changeId + ' to SSOT?')) return;
  fetch('/api/staging/confirm', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({change_id: changeId})
  }).then(r => r.json()).then(res => {
    alert(res.status === 'COMMITTED' ? 'Committed: ' + res.message : 'Failed: ' + (res.error || res.message));
    refreshStagingPending();
  }).catch(err => alert('Error: ' + err.message));
}

function rejectSingleChange(changeId){
  var reason = prompt('Reason for rejecting ' + changeId + ':');
  if (reason === null) return;
  fetch('/api/staging/reject', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({change_id: changeId, reason: reason})
  }).then(r => r.json()).then(res => {
    alert('Rejected: ' + (res.message || res.error));
    refreshStagingPending();
  }).catch(err => alert('Error: ' + err.message));
}

function commitBatch(batchId){
  if (!confirm('Commit ENTIRE batch ' + batchId + ' to SSOT? This applies all valid changes atomically.')) return;
  var statusSpan = document.getElementById('batch-upload-status');
  if (statusSpan) statusSpan.textContent = 'Committing batch...';
  fetch('/api/staging/commit-batch', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({batch_id: batchId})
  }).then(r => r.json()).then(res => {
    if (statusSpan) statusSpan.textContent = '';
    var msg = 'Batch ' + res.status + ': ' + (res.committed_count || 0) + ' committed, ' + (res.failed_count || 0) + ' failed.';
    if (res.failed_items && res.failed_items.length) msg += '\\nFailed: ' + res.failed_items.map(f => f.change_id + ': ' + f.error).join('; ');
    alert(msg);
    refreshStagingPending();
  }).catch(err => { if (statusSpan) statusSpan.textContent = ''; alert('Error: ' + err.message); });
}

function rejectBatch(batchId){
  var reason = prompt('Reason for rejecting entire batch ' + batchId + ':');
  if (reason === null) return;
  fetch('/api/staging/reject-batch', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({batch_id: batchId, reason: reason})
  }).then(r => r.json()).then(res => {
    alert('Batch rejected: ' + (res.rejected_count || 0) + ' items.');
    refreshStagingPending();
  }).catch(err => alert('Error: ' + err.message));
}

function handleBatchUpload(files){
  if (!files || !files.length) return;
  var f = files[0];
  var statusSpan = document.getElementById('batch-upload-status');
  if (statusSpan) statusSpan.textContent = 'Uploading & validating...';
  var formData = new FormData();
  formData.append('file', f);
  fetch('/api/staging/upload-batch', {method: 'POST', body: formData})
    .then(r => r.json())
    .then(res => {
      if (statusSpan) statusSpan.textContent = '';
      if (res.error) { alert('Upload failed: ' + res.error); return; }
      var msg = 'Batch ' + res.batch_id + ' staged:\\n' + res.total_rows + ' rows, ' + res.valid_count + ' valid, ' + res.error_count + ' blocked.';
      msg += '\\nInsert: ' + res.insert_count + ', Update: ' + res.update_count;
      if (res.items) {
        var blocked = res.items.filter(function(i){ return i.rule_check === 'BLOCKED'; });
        if (blocked.length) msg += '\\n\\nBlocked items:\\n' + blocked.map(b => b.identifier + ': ' + b.rule_notes).join('\\n');
      }
      alert(msg);
      refreshStagingPending();
    })
    .catch(err => { if (statusSpan) statusSpan.textContent = ''; alert('Error: ' + err.message); });
}

function handleChatBatchUpload(files){
  if (!files || !files.length) return;
  var f = files[0];
  var statusSpan = document.getElementById('chat-status');
  if (statusSpan) statusSpan.textContent = 'Uploading batch to staging...';
  var formData = new FormData();
  formData.append('file', f);
  fetch('/api/staging/upload-batch', {method: 'POST', body: formData})
    .then(r => r.json())
    .then(res => {
      if (statusSpan) statusSpan.textContent = 'Ready';
      var fileInp = document.getElementById('chat-batch-input');
      if (fileInp) fileInp.value = '';
      if (res.error) { appendChatMessage('system', 'Batch upload failed: ' + res.error); return; }
      var msg = '&#128221; Batch **' + res.batch_id + '** staged:\\n' + res.total_rows + ' rows, ' + res.valid_count + ' valid, ' + res.error_count + ' blocked.\\nInsert: ' + res.insert_count + ', Update: ' + res.update_count;
      if (res.items) {
        var blocked = res.items.filter(function(i){ return i.rule_check === 'BLOCKED'; });
        if (blocked.length) msg += '\\n\\n**Blocked items:**\\n' + blocked.map(b => '- ' + b.identifier + ': ' + b.rule_notes).join('\\n');
      }
      msg += '\\n\\nBuka **Administration > Staging Proposals** untuk review & commit.';
      appendChatMessage('system', msg);
    })
    .catch(err => { if (statusSpan) statusSpan.textContent = 'Ready'; appendChatMessage('system', 'Batch upload error: ' + err.message); });
}

function escapeJs(s){
  return JSON.stringify(String(s == null ? '' : s)).slice(1, -1);
}
var workspaceTabs = [];
var activeTabId = null;

var KIND_META = {
  'tags': { title: 'Instruments (Tags)', icon: 'k_tag' },
  'loops': { title: 'Loops', icon: 'k_loop' },
  'cables_unit': { title: 'Cables', icon: 'k_cable' },
  'panels_cat': { title: 'Panels by Category', icon: 'k_folder' },
  'uncoupled_cs_tags': { title: 'Uncoupled CS Tags', icon: 'k_bolt' },
  'units_area': { title: 'Units', icon: '🏭' },
  'areas_plant': { title: 'Areas', icon: '🌐' },
  'loop_instruments': { title: 'Loop Instruments', icon: 'k_loop' },
  'tag_documents': { title: 'Tag Documents', icon: 'k_doc' },
  'functional_req': { title: 'Functional Requirement', icon: 'k_doc' },
  'loop_layout': { title: 'Loop Layouts', icon: 'k_doc' },
  'spec_forms': { title: 'Specification Forms', icon: 'k_doc' },
  'electrical_tags': { title: 'Electrical Tags', icon: 'k_bolt' },
  'panels_jb': { title: 'Junction Box', icon: 'k_folder' },
  'panels_mr': { title: 'Marshalling Rack', icon: 'k_folder' },
  'panels_cab': { title: 'Cabinet', icon: 'k_folder' },
  'panels_dp': { title: 'Device Panel', icon: 'k_folder' },
  'panels_dcs': { title: 'DCS', icon: 'dcs' },
  'panels_plc': { title: 'PLC', icon: 'k_folder' },
  'panels_safety': { title: 'Safety System Panel', icon: 'k_folder' },
  'panels_telecom': { title: 'Telecom Panel', icon: 'k_folder' },
  'panels_plant_loc': { title: 'Panels by Location', icon: 'k_folder' },
  'panels_plant_cat': { title: 'Panels by Category', icon: 'k_folder' },
  'cables_plant': { title: 'Cables', icon: 'k_cable' },
  'cross_cables_plant': { title: 'Cross Cables', icon: 'k_link' },
  'drawings_plant': { title: 'Drawings', icon: 'k_folder' },
  'telecom_plant': { title: 'Telecom Equipment', icon: 'k_folder' },
  'proc_equip_plant': { title: 'Process Equipment', icon: 'k_folder' },
  'lines_plant': { title: 'Lines', icon: 'k_folder' },
  'fieldbus_plant': { title: 'Fieldbus Segments', icon: 'k_folder' },
  'hookups_plant': { title: 'Hook-Ups', icon: 'k_folder' },
  'calc_plant': { title: 'Calculation', icon: 'k_calc' },
  'binder_plant': { title: 'Document Binder', icon: 'k_binder' },
  'calib_plant': { title: 'Calibration', icon: 'k_calib' },
  'maint_plant': { title: 'Maintenance', icon: 'k_maint' },
  'ddp_plant': { title: 'DDP', icon: 'k_ddp' },
  'pids_plant': { title: 'P&IDs', icon: 'k_folder' },
  'controllers_plant': { title: 'Controllers', icon: 'k_folder' },
  'dwg_blocks_plant': { title: 'Drawing Block Types', icon: 'k_folder' },
  'elec_equip_plant': { title: 'Electrical Equipment', icon: 'k_folder' },
  'test_equip_plant': { title: 'Test Equipment', icon: 'k_folder' },
  'panels_loc': { title: 'Panels by Location', icon: 'k_folder' },
  'cross_cables_unit': { title: 'Cross Cables', icon: 'k_link' },
  'drawings_unit': { title: 'Drawings', icon: 'k_folder' },
  'telecom_unit': { title: 'Telecom Equipment', icon: 'k_folder' },
  'proc_equip_unit': { title: 'Process Equipment', icon: 'k_folder' },
  'lines_unit': { title: 'Lines', icon: 'k_folder' },
  'fieldbus_unit': { title: 'Fieldbus Segments', icon: 'k_folder' },
  'pids_unit': { title: 'P&IDs', icon: 'k_folder' },
  'controllers_unit': { title: 'Controllers', icon: 'k_folder' },
  'dwg_blocks_unit': { title: 'Drawing Block Types', icon: 'k_folder' },
  'elec_equip_unit': { title: 'Electrical Equipment', icon: 'k_folder' },
  'test_equip_unit': { title: 'Test Equipment', icon: 'k_folder' },
  'hookups_unit': { title: 'Hook-Ups', icon: 'k_folder' },
  'ede': { title: 'Engineering Data Editor (EDE)', icon: 'k_ede' }
};

function renderWorkspaceTabBar(){
  var bar = document.getElementById('workspace-tabbar');
  if (!bar) return;
  var html = '';
  workspaceTabs.forEach(function(t){
    var isActive = (t.id === activeTabId);
    html += '<div class="tab' + (isActive ? ' active' : '') + '" data-tid="' + escapeHtml(t.id) + '" onclick="switchWorkspaceTab(this.dataset.tid)">';
    html += '<span style="margin-right:4px;">' + iconHtml(t.icon || 'k_doc') + '</span>';
    html += '<span>' + escapeHtml(t.title) + '</span>';
    if (t.closable) {
      html += '<span class="tab-close" data-tid="' + escapeHtml(t.id) + '" onclick="closeWorkspaceTab(this.dataset.tid, event)" title="Close worksheet">&#10005;</span>';
    }
    html += '</div>';
  });
  bar.innerHTML = html;
}

function openWorkspaceTab(id, title, url, icon, closable){
  var existing = workspaceTabs.find(function(t){ return t.id === id; });
  if (existing) {
    if (url && existing.url !== url) {
      existing.url = url;
    }
    switchWorkspaceTab(id);
    return;
  }
  if (closable === undefined) closable = (workspaceTabs.length > 0);
  var newTab = { id: id, title: title, url: url, icon: icon || '📑', closable: closable };
  workspaceTabs.push(newTab);
  renderWorkspaceTabBar();
  switchWorkspaceTab(id);
}

// Reports: tree right-click and AI chat both land here. One tab per kind+scope.
function reportHash(s){
  var h=5381, i;
  for(i=0;i<s.length;i++) h=((h<<5)+h+s.charCodeAt(i))|0;
  return Math.abs(h).toString(36);
}
function openReportTab(kind, scope, title, rev){
  if(!window.SPI_REPORTS || !SPI_REPORTS[kind]){
    toastMsg('Report tidak tersedia'); return;
  }
  var f=JSON.stringify(scope||{filters:[],mode:'all'});
  var url='/report/'+encodeURIComponent(kind)+'?f='+encodeURIComponent(f)
         +(rev?'&rev='+encodeURIComponent(rev):'');
  var id='report_'+kind+'_'+reportHash(f+':'+kind);
  openWorkspaceTab(id, title||(SPI_REPORTS[kind].label+' — '+f), url, SPI_REPORTS[kind].icon||'k_doc', true);
}
function reportHost(btn){
  return btn && btn.closest ? btn.closest('.report-host') : document.querySelector('#main .report-host');
}
function edeSave(btn){
  var host=reportHost(btn), f=host&&host.querySelector('iframe');
  if(!f||!f.contentDocument){toastMsg('Report belum siap');return;}
  var d=f.contentDocument;
  var edits=[], cells=[];
  d.querySelectorAll('tr[data-cmpnt] td[data-writable="1"].chg').forEach(function(td){
    var id=(td.closest('tr')||{}).dataset?td.closest('tr').dataset.cmpnt:'';
    var s=td.querySelector('select');
    var k=(td.dataset.newKey||'').trim();
    var v=k || (s?(s.value||'').trim():(td.innerText||td.textContent||'').trim());
    var orig=(td.dataset.origText||td.dataset.origLabel||td.dataset.orig||'').trim();
    if(id && /^[0-9]+$/.test(id) && v!==orig){ edits.push({id:Number(id),field:td.dataset.field,value:v}); cells.push(td); }
  });
  if(!edits.length){toastMsg('Tidak ada sel yang diubah');return;}
  if(!confirm('Simpan '+edits.length+' sel ke database?')) return;
  var unit='';
  try{
    var sc=JSON.parse(decodeURIComponent(host.dataset.scope||'{}'));
    (sc.filters||[]).forEach(function(x){if(x.f==='unit_num')unit=(x.v||[])[0]||'';});
  }catch(e){}
  btn.disabled=true; btn.textContent='Menyimpan…';
  var host=btn.closest?btn.closest('.report-host'):null;
  var kind=host?(host.dataset.kind||''):'';
  fetch('/api/report/ede/save',{method:'POST',credentials:'same-origin',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({unit:unit,edits:edits,kind:kind})})
  .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
  .then(function(o){
    var skip={};
    (o.j.skipped||[]).forEach(function(x){ skip[x.id+'|'+x.field]=1; });
    cells.forEach(function(td){
      var tr=td.closest('tr');
      var id=(tr&&tr.dataset)?tr.dataset.cmpnt:'';
      if(skip[id+'|'+td.dataset.field]){ td.classList.add('err'); return; }
      td.classList.remove('err');
      var label=(td.innerText||td.textContent||'').trim();
      var fk=(td.dataset.newKey||'').trim();
      if(td.dataset.lookup){
        td.dataset.origLabel=label;
        td.dataset.origKey = (fk && fk !== '__NULL__') ? fk : '';
      }else{
        td.dataset.origText=label; td.dataset.orig=label;
      }
      delete td.dataset.newKey; delete td.dataset.newLabel;
      td.classList.remove('chg'); td.classList.add('saved');
    });
    if(!o.j.saved && o.j.skipped && o.j.skipped.length){
      toastMsg('EDE GAGAL: '+String(o.j.skipped[0].reason||'ditolak').slice(0,140));
      console.error('EDE save skipped', o.j);
    }else{
      toastMsg('EDE: '+o.j.saved+' tersimpan'+(o.j.skipped&&o.j.skipped.length?' — '+o.j.skipped.length+' dilewati':''));
    }
  })
  .catch(function(e){cells.forEach(function(td){td.classList.add('err');});toastMsg('EDE gagal: '+e);})
  .finally(function(){btn.disabled=false;btn.textContent='Simpan EDE';});
}
function reportPrint(btn){
  var f=reportHost(btn) && reportHost(btn).querySelector('iframe');
  if(f && f.contentWindow) f.contentWindow.print();
}
function reportRefresh(btn){
  var host=reportHost(btn), f=host && host.querySelector('iframe');
  if(f && f.dataset.src){ f.src=f.dataset.src; toastMsg('Report di-refresh'); }
}
function reportClose(btn){
  var host=reportHost(btn);
  if(!host) return;
  var tab=workspaceTabs.find(function(t){ return t.id===activeTabId; });
  closeWorkspaceTab(tab?tab.id:activeTabId);
}

function switchWorkspaceTab(id){
  activeTabId = id;
  syncReportMarks(id);
  renderWorkspaceTabBar();
  var tab = workspaceTabs.find(function(t){ return t.id === id; });
  if (tab && tab.url) {
    htmx.ajax('GET', tab.url, '#main');
    setTab(tab.title);
  }
}

function closeWorkspaceTab(id, evt){
  if (evt) evt.stopPropagation();
  var idx = workspaceTabs.findIndex(function(t){ return t.id === id; });
  if (idx === -1) return;
  workspaceTabs.splice(idx, 1);
  if (activeTabId === id) {
    var nextTab = workspaceTabs[Math.max(0, idx - 1)];
    if (nextTab) switchWorkspaceTab(nextTab.id);
    else {
      activeTabId = null;
      syncReportMarks(null);
      var main = document.getElementById('main');
      if (main) main.innerHTML = '<div style="padding:20px;color:#666;">No active worksheet. Select a module from Domain Explorer.</div>';
    }
  }
  renderWorkspaceTabBar();
}

function closeWorkspace(){
  document.getElementById('main').innerHTML = '';
  document.getElementById('dlgslot').innerHTML = '';
  workspaceTabs = [];
  activeTabId = null;
  renderWorkspaceTabBar();
  document.querySelectorAll('.active-unit, .tree-selected, .sel').forEach(function(el){
    el.classList.remove('active-unit', 'tree-selected', 'sel');
  });
  setCount(0);
  var stmsg = document.getElementById('stmsg');
  if (stmsg) stmsg.textContent = 'Workspace cleared';
}

function clearUnit(){ var f=document.createElement('form'); f.method='post'; f.action='/unit/clear';
  document.body.appendChild(f); f.submit(); }

var currentGridTarget = 'window';
function openSpiWindow(id, title, url, icon){
  var main = document.getElementById('main');
  if (!main) return;
  if (getComputedStyle(main).position === 'static') main.style.position = 'relative';
  var win = document.getElementById('spi-mdi-win');
  if (!win) {
    win = document.createElement('div');
    win.id = 'spi-mdi-win';
    win.className = 'dlg';
    win.style.cssText = 'position:absolute;top:12px;left:16px;width:calc(100% - 32px);height:calc(100% - 24px);min-width:420px;min-height:260px;display:flex;flex-direction:column;resize:both;overflow:hidden;z-index:50;';
    win.innerHTML = '<div class="dt" onmousedown="startSpiWinDrag(event)" ondblclick="toggleSpiWinMax()">'
      + '<span id="spi-win-title"></span>'
      + '<span style="display:flex;gap:6px;align-items:center;">'
      + '<span class="x" onclick="toggleSpiWinMax()" title="Maximize / Restore">&#9723;</span>'
      + '<span class="x" onclick="closeSpiWindow()" title="Close">&#10005;</span>'
      + '</span></div>'
      + '<div id="spi-win-body" style="flex:1;overflow:auto;display:flex;flex-direction:column;background:#fff;">Loading...</div>';
    main.appendChild(win);
  }
  var tEl = document.getElementById('spi-win-title');
  if (tEl) tEl.textContent = title || 'SPI Window';
  var body = document.getElementById('spi-win-body');
  if (body) {
    body.innerHTML = '<div style="padding:16px;color:#666;">Loading ' + escAdm(title || '') + '...</div>';
    fetch(url).then(function(r){ return r.text(); }).then(function(html){
      body.innerHTML = html;
      setTab(title);
      msg(title);
    }).catch(function(e){
      body.innerHTML = '<div style="padding:12px;color:#C00;">Error loading window: ' + escAdm(e.message) + '</div>';
    });
  }
}
function closeSpiWindow(){
  var win = document.getElementById('spi-mdi-win');
  if (win) win.remove();
  msg('Ready');
}
function toggleSpiWinMax(){
  var win = document.getElementById('spi-mdi-win');
  if (!win) return;
  if (win.dataset.max === '1') {
    win.style.top='12px'; win.style.left='16px'; win.style.width='calc(100% - 32px)'; win.style.height='calc(100% - 24px)';
    win.dataset.max = '0';
  } else {
    win.style.top='0px'; win.style.left='0px'; win.style.width='100%'; win.style.height='100%';
    win.dataset.max = '1';
  }
}
function startSpiWinDrag(e){
  if (e.target && e.target.classList && e.target.classList.contains('x')) return;
  var win = document.getElementById('spi-mdi-win');
  if (!win || win.dataset.max === '1') return;
  var sx = e.clientX, sy = e.clientY, ol = win.offsetLeft, ot = win.offsetTop;
  function mv(ev){ win.style.left = Math.max(0, ol + ev.clientX - sx) + 'px'; win.style.top = Math.max(0, ot + ev.clientY - sy) + 'px'; }
  function up(){ document.removeEventListener('mousemove', mv); document.removeEventListener('mouseup', up); }
  document.addEventListener('mousemove', mv);
  document.addEventListener('mouseup', up);
}
function openGrid(kind, extra, customTitle, target){
  target = target || 'window';
  currentGridTarget = target;
  var meta = KIND_META[kind] || { title: kind, icon: 'k_ede' };
  var title = customTitle || meta.title;
  var u = '/grid?kind=' + kind + (extra ? '&' + extra : '');
  var tabId = kind + (extra ? '_' + extra.replace(/[^a-zA-Z0-9]/g, '_') : '');
  openSpiWindow(tabId, title, u, meta.icon);
}
function activeGridCtx(){
  var ws = document.querySelector('#spi-win-body #gridctx, #main #gridctx');
  if (ws) return { el: ws, target: 'window' };
  return null;
}

function selectUnit(uid, uname, aname, el){
  window._curUnitId = uid;
  document.querySelectorAll('.unit-node').forEach(function(n){ n.classList.remove('active-unit'); });
  if (el) el.classList.add('active-unit');
  fetch('/api/select_unit', {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'unit_id=' + encodeURIComponent(uid)
  }).then(function(){
    var hPath = document.getElementById('header-unit-path');
    if (hPath) hPath.textContent = '{{ domain }} \\ ' + (aname || 'AREA') + ' \\ ' + uname;
    var treeSub = document.getElementById('unit-children-' + uid);
    if (treeSub && treeSub.style.display === 'none') {
      var row = treeSub.previousElementSibling;
      var tg = row ? row.querySelector('.toggle') : null;
      if (tg) toggleSubNode(tg, 'unit', uid);
    }
  });
}

function showLoopDetail(loopId, loopName){
  var drawer = document.getElementById('grid-detail-drawer');
  var title = document.getElementById('grid-detail-title');
  var content = document.getElementById('grid-detail-content');
  var tabBtn = document.getElementById('grid-detail-tab-btn');
  if (!drawer || !content) return;
  drawer.style.display = 'flex';
  if (title) title.textContent = 'Member Instruments in Loop: ' + loopName;
  if (tabBtn) {
    tabBtn.onclick = function(){
      openWorkspaceTab('loop_' + loopId, 'Loop ' + loopName + ' (Instruments)', '/grid?kind=loop_instruments&loop_id=' + loopId, '🔄', true);
    };
  }
  content.innerHTML = '<div style="padding:8px;color:#666;">Loading instruments in loop...</div>';
  fetch('/api/loop/' + loopId + '/instruments')
    .then(function(r){ return r.text(); })
    .then(function(html){ content.innerHTML = html; })
    .catch(function(err){ content.innerHTML = '<div style="color:#c00;padding:8px;">Error loading instruments: ' + err + '</div>'; });
}

function showTagDetail(tagId, tagName){
  var drawer = document.getElementById('grid-detail-drawer');
  var title = document.getElementById('grid-detail-title');
  var content = document.getElementById('grid-detail-content');
  var tabBtn = document.getElementById('grid-detail-tab-btn');
  if (!drawer || !content) return;
  drawer.style.display = 'flex';
  if (title) title.textContent = 'Linked Documents & Drawings for Tag: ' + tagName;
  if (tabBtn) {
    tabBtn.onclick = function(){
      openWorkspaceTab('tag_' + tagId, 'Tag ' + tagName + ' (Docs)', '/grid?kind=tag_documents&tag_id=' + tagId, '📄', true);
    };
  }
  content.innerHTML = '<div style="padding:8px;color:#666;">Loading documents & drawings...</div>';
  fetch('/api/tag/' + tagId + '/documents')
    .then(function(r){ return r.text(); })
    .then(function(html){ content.innerHTML = html; })
    .catch(function(err){ content.innerHTML = '<div style="color:#c00;padding:8px;">Error loading documents: ' + err + '</div>'; });
}

function handleRowClick(tr, kind) {
  document.querySelectorAll('table.g tr').forEach(function(r){ r.classList.remove('sel'); });
  tr.classList.add('sel');
  var oid = tr.dataset.oid;
  var name = tr.dataset.name;
  if (kind === 'loops') {
    showLoopDetail(oid, name);
  } else if (kind === 'tags') {
    showTagDetail(oid, name);
  } else if (kind === 'units_area') {
    selectUnit(oid, name, '', tr);
  }
}

document.addEventListener('DOMContentLoaded', function(){
  var curUnit = '{{ info.unit_id }}';
  if (curUnit) {
  }
  if (!localStorage.getItem('smartai_welcome_shown')) {
    appendWelcomeMessage();
    localStorage.setItem('smartai_welcome_shown', '1');
  }
});
function switchPropsTab(btn, tabId){
  var parent = btn.closest('.dlg');
  var btns = parent.querySelectorAll('.ptab-btn');
  btns.forEach(function(b){ b.classList.remove('active'); });
  btn.classList.add('active');
  var panes = parent.querySelectorAll('.ptab-pane');
  panes.forEach(function(p){ p.classList.remove('active'); p.style.display = 'none'; });
  var activePane = parent.querySelector('#' + tabId);
  if (activePane) {
    activePane.classList.add('active');
    activePane.style.display = 'block';
  }
}

// ------------------------------------------------------------ Filter Definition Modal Dialog
var activeFilterKind = 'loops';
var activeFilterUnit = '{{ info.unit_id }}';
var activeFilterArea = '{{ info.area_id }}';
var activeFilterPlant = '{{ info.plant_id }}';
var ACTIVE_FILTER_RULES = {};

var FILTER_ITEM_OPTIONS = {
  'areas': ['Area Name', 'Description'],
  'units': ['Unit No', 'Unit Name', 'Description'],
  'loops': ['Loop Number', 'Service', 'Meas Var', 'Type', 'Function', 'Criticality', 'P&ID'],
  'tags': ['Tag Number', 'Service', 'Loop', 'Type', 'Location', 'I/O Type', 'Manufacturer', 'Model', 'Line', 'P&ID'],
  'elec_tags': ['CS Tag Name', 'Instrument', 'Description', 'Card I/O Type', 'Channel'],
  'uncoupled_cs_tags': ['CS Tag Name', 'Description', 'Card I/O Type', 'Channel'],
  'panels_loc': ['Panel Name', 'Location', 'Description'],
  'panels_cat': ['Panel Name', 'Category', 'Sub Category', 'Location', 'Description'],
  'panels_jb': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_mr': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_cab': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_dp': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_dcs': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_plc': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_safety': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'panels_telecom': ['Panel Name', 'Sub Category', 'Location', 'Description'],
  'cables_unit': ['Cable No', 'Description', 'Length', 'Status'],
  'cables_plant': ['Cable No', 'Description', 'Length', 'Status'],
  'drawings_plant': ['Drawing No', 'Title', 'Type'],
  'lines_plant': ['Line No', 'Size', 'Fluid'],
  'telecom_plant': ['Equipment Name', 'Description'],
  'process_equip_plant': ['Equipment Name', 'Description']
};

// Tree navigation & helper functions
function toggleSubNode(el, kind, id){
  var sub = document.getElementById(kind + '-children-' + id);
  if (!sub) return;
  var isOpen = (sub.style.display !== 'none');
  if (isOpen) {
    sub.style.display = 'none';
    el.innerHTML = '&#9656;';
    el.classList.remove('open');
  } else {
    sub.style.display = 'block';
    el.innerHTML = '&#9662;';
    el.classList.add('open');
    if (!sub.getAttribute('data-loaded')) {
      sub.innerHTML = '<li style="padding:1px 18px;color:#888;font-style:italic;">Loading...</li>';
      fetch('/api/tree/' + kind + '/' + id)
        .then(function(r){ return r.text(); })
        .then(function(html){
          sub.innerHTML = html;
          sub.setAttribute('data-loaded', 'true');
        })
        .catch(function(err){
          sub.innerHTML = '<li style="padding:1px 18px;color:#c00;">Error: ' + err + '</li>';
        });
    }
  }
}

function selectUnitNode(el, uid, uname, aname){
  window._curUnitId = uid;
  document.querySelectorAll('#leftdock .node.sel').forEach(function(n){ n.classList.remove('sel'); });
  if (el) el.classList.add('sel');
  fetch('/api/select_unit', {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'unit_id=' + encodeURIComponent(uid) + '&source=tree'
  }).then(function(){
    var sub = document.getElementById('unit-children-' + uid);
    if (sub && sub.style.display === 'none') {
      var row = sub.previousElementSibling;
      var tg = row ? row.querySelector('.toggle') : null;
      if (tg) toggleSubNode(tg, 'unit', uid);
    }
    if (window.htmx) htmx.ajax('GET', '/api/tree', '#treebody');
    var hPath = document.getElementById('header-unit-path');
    if (hPath) hPath.textContent = '{{ domain }} \\ ' + (aname || 'AREA') + ' \\ ' + uname;
  });
}

function selectLoopItem(el, lid, lname, count){
  selectChildNode(el, count);
  var li = el.closest('li');
  var sub = document.getElementById('loop-children-' + lid);
  if (li && sub && sub.style.display === 'none') {
    var tg = li.querySelector(':scope > .tree-row .toggle');
    if (tg) toggleSubNode(tg, 'loop', lid);
  }
}

function selectTagItem(el, cid, cname, count){
  selectChildNode(el, count);
  var li = el.closest('li');
  var sub = document.getElementById('tag-children-' + cid);
  if (li && sub && sub.style.display === 'none') {
    var tg = li.querySelector(':scope > .tree-row .toggle');
    if (tg) toggleSubNode(tg, 'tag', cid);
  }
}

// ------------------------------------------------------------ Filter Definition Modal Dialog (SPI Desktop clone)
var FILTER_PROP_MAP = {
  'Area': ['Intermediate Plant Group Name', 'Intermediate Plant Group Note', 'Changed by'],
  'Unit': ['Lowest Plant Group Name', 'Lowest Plant Group Number', 'Changed by'],
  'Loop': ['Loop Number', 'Service', 'Meas Var', 'Type', 'Function', 'Criticality'],
  'Instrument': ['Tag Number', 'Service', 'Type', 'Location', 'Manufacturer', 'Model'],
  'Control System Tag': ['CS Tag Name', 'Description', 'Card I/O Type', 'Channel'],
  'Panel': ['Panel Name', 'Category', 'Location', 'Description'],
  'Cable': ['Cable No', 'Description', 'Length', 'Status'],
  'Cross Cable': ['Term 1', 'Term 2', 'Term 3', 'Term 4', 'Term 5'],
  'Drawing': ['Drawing No', 'Drawing Title', 'Drawing Type'],
  'Line': ['Line Number', 'Line Size', 'Rating'],
  'Telecom Equipment': ['Equipment Name', 'Description'],
  'Process Equipment': ['Equipment Name', 'Description'],
  'Controller': ['Controller Name', 'Description'],
  'Drawing Block Type': ['Block Type Name'],
  'Electrical Equipment': ['Equipment Name', 'Description'],
  'Test Equipment': ['Equipment Name', 'Description', 'Serial No'],
  'Fieldbus Segment': ['Segment Group'],
  'Hook-Up': ['Hook-Up Name', 'Description', 'Hook-Up Type'],
  'P&ID': ['P&ID Drawing No', 'Title'],
  'Location': ['Panel Location Name', 'Panel Location Full Name', 'Panel Location Desc', 'Panel Name', 'UDF 01', 'UDF 02', 'UDF 03', 'Changed by'],
  'Functional Requirement': ['Tag Number', 'Service'],
  'Loop Layout': ['Loop Set', 'Description'],
  'Specification Form': ['Spec Form', 'Note'],
  'Electrical Tag': ['Tag Number', 'Service']
};

// Domain Explorer folder kind -> SPI Items Type
var FILTER_KIND_TYPE = {
  plant: 'Area', areas_plant: 'Area', area: 'Unit', units_area: 'Unit',
  loops: 'Loop', unit_loops: 'Loop', tags: 'Instrument', instruments: 'Instrument',
  unit_tags: 'Instrument', uncoupled_cs_tags: 'Control System Tag',
  panels_loc: 'Location', panels_cat: 'Panel', cables_unit: 'Cable',
  cross_cables_unit: 'Cross Cable', drawings_unit: 'Drawing', telecom_unit: 'Telecom Equipment',
  proc_equip_unit: 'Process Equipment', lines_unit: 'Line', fieldbus_unit: 'Fieldbus Segment',
  hookups_unit: 'Hook-Up', pids_unit: 'P&ID', controllers_unit: 'Controller',
  dwg_blocks_unit: 'Drawing Block Type', elec_equip_unit: 'Electrical Equipment',
  test_equip_unit: 'Test Equipment',
  functional_req: 'Functional Requirement', loop_layout: 'Loop Layout',
  spec_forms: 'Specification Form', electrical_tags: 'Electrical Tag',
  cables_plant: 'Cable', cross_cables_plant: 'Cross Cable', drawings_plant: 'Drawing', datasheets_plant: 'Datasheet',
  telecom_plant: 'Telecom Equipment', proc_equip_plant: 'Process Equipment',
  lines_plant: 'Line', fieldbus_plant: 'Fieldbus Segment', hookups_plant: 'Hook-Up',
  pids_plant: 'P&ID', controllers_plant: 'Controller', dwg_blocks_plant: 'Drawing Block Type',
  elec_equip_plant: 'Electrical Equipment', test_equip_plant: 'Test Equipment',
  panels_plant_loc: 'Location', panels_plant_cat: 'Panel',
  cable_types: 'Cable', drawing_types: 'Drawing', drawing_docs: 'Drawing',
  datasheet_docs: 'Instrument', equip_types: 'Process Equipment', line_types: 'Line',
  elec_types: 'Electrical Equipment', hookup_types: 'Hook-Up',
  panels_jb: 'Panel', panels_mr: 'Panel', panels_cab: 'Panel', panels_dp: 'Panel',
  panels_dcs: 'Panel', panels_plc: 'Panel', panels_safety: 'Panel', panels_telecom: 'Panel',
  ctrl_areas: 'Area', ctrl_units: 'Unit', ctrl_panels: 'Panel', tag_children: 'Instrument'
};

// Properti filter khusus subtree (tombol ▲ / klik kanan) — harus ada di COL_MAP_KIND
var SUBTREE_FILTER_PROPS = {
  cables_plant: ['Cable No', 'Description', 'Length', 'Status'],
  lines_plant: ['Line Number', 'Line Size', 'Rating'],
  proc_equip_plant: ['Equipment Name', 'Description'],
  datasheets_plant: ['Datasheet Doc No', 'Tag Number'],
  hookups_plant: ['Hook-Up Name', 'Description', 'Hook-Up Type'],
  cable_types: ['Cable Type', 'Cable No', 'Description'],
  drawing_types: ['Drawing Type', 'Drawing No', 'Title'],
  drawing_docs: ['Drawing No', 'Title'],
  datasheet_docs: ['Tag Number', 'Service'],
  tag_children: ['Tag Number', 'Service'],
  equip_types: ['Equipment Type', 'Equipment Name'],
  line_types: ['Line Type', 'Line No'],
  elec_types: ['Electrical Equipment Type', 'Equipment Name'],
  hookup_types: ['Hook-Up Name', 'Description'],
  datasheet_formats: ['Datasheet Doc No'],
  ctrl_areas: ['Area Name'], ctrl_units: ['Unit Name'], ctrl_panels: ['Panel Name'],
  panels_jb: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_mr: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_cab: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_dp: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_dcs: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_plc: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_safety: ['Panel Name', 'Sub Category', 'Description', 'Location'],
  panels_telecom: ['Panel Name', 'Sub Category', 'Description', 'Location']
};

var FILTER_OPERATORS = [
  'Is Equal To',
  'Is Not Equal To',
  'Starts With',
  'Ends With',
  'Contains',
  'Does Not Contain',
  'Is Less Than',
  'Is Less Than Or Equal To',
  'Is Greater Than',
  'Is Greater Than Or Equal To'
];

var curFilterConfig = { target: 'plant', label: 'Plant', scopeId: '', currentType: 'Area', rows: [] };

function openTreeFilterModal(kind, scopeId, label){
  openFilterModal(kind, label, scopeId);
}

function openFilterModal(kind, label, unitOrAreaId){
  curFilterConfig.target = kind || 'plant';
  curFilterConfig.label = label || (kind === 'plant' ? 'Plant' : (kind === 'area' ? 'Area' : kind));
  curFilterConfig.scopeId = (unitOrAreaId != null && unitOrAreaId !== '') ? String(unitOrAreaId) : '';
  
  var typeOptions = [];
  if (kind === 'plant' || kind === 'areas' || kind === 'areas_plant') {
    typeOptions = ['Area'];
    curFilterConfig.currentType = 'Area';
  } else if (kind === 'area' || kind === 'units' || kind === 'units_area') {
    typeOptions = ['Unit', 'Area'];
    curFilterConfig.currentType = 'Unit';
  } else if (kind === 'unit') {
    typeOptions = ['Unit', 'Loop', 'Instrument', 'Control System Tag', 'Panel', 'Cable'];
    curFilterConfig.currentType = 'Unit';
  } else if (kind === 'loops' || kind === 'unit_loops') {
    typeOptions = ['Loop'];
    curFilterConfig.currentType = 'Loop';
  } else if (kind === 'tags' || kind === 'instruments' || kind === 'unit_tags') {
    typeOptions = ['Instrument'];
    curFilterConfig.currentType = 'Instrument';
  } else if (FILTER_KIND_TYPE[kind]) {
    typeOptions = [FILTER_KIND_TYPE[kind]];
    curFilterConfig.currentType = FILTER_KIND_TYPE[kind];
  } else {
    typeOptions = ['Loop', 'Instrument', 'Area', 'Unit'];
    curFilterConfig.currentType = typeOptions[0];
  }

  var typeOptsHtml = '';
  typeOptions.forEach(function(t){
    var sel = (t === curFilterConfig.currentType) ? ' selected' : '';
    typeOptsHtml += '<option value="' + t + '"' + sel + '>' + t + '</option>';
  });

  var initRows = [];
  var props = SUBTREE_FILTER_PROPS[curFilterConfig.target] || FILTER_PROP_MAP[curFilterConfig.currentType] || ['Name'];
  var savedRules = ACTIVE_FILTER_RULES[curFilterConfig.target];
  if (savedRules && savedRules.length) {
    initRows = savedRules.map(function(r){ return { prop: r.prop, op: r.op, val: r.val, comb: r.comb || 'AND' }; });
  } else if (curFilterConfig.currentType === 'Area') {
    initRows = [
      { prop: 'Changed by', op: 'Contains', val: '', comb: 'And' },
      { prop: 'Intermediate Plant Group Name', op: 'Contains', val: '', comb: 'And' }
    ];
  } else if (curFilterConfig.currentType === 'Unit') {
    initRows = [
      { prop: 'Lowest Plant Group Name', op: 'Contains', val: '', comb: 'And' },
      { prop: 'Lowest Plant Group Number', op: 'Contains', val: '', comb: 'And' }
    ];
  } else if (curFilterConfig.currentType === 'Loop') {
    initRows = [
      { prop: 'Loop Number', op: 'Contains', val: '', comb: 'And' },
      { prop: 'Service', op: 'Contains', val: '', comb: 'And' }
    ];
  } else {
    initRows = [
      { prop: props[0] || 'Tag Number', op: 'Contains', val: '', comb: 'And' },
      { prop: props[1] || 'Service', op: 'Contains', val: '', comb: 'And' }
    ];
  }

  var rowsHtml = '';
  initRows.forEach(function(r, idx){
    rowsHtml += renderFilterConditionRowHtml(curFilterConfig.currentType, r.prop, r.op, r.val, r.comb);
  });

  var dlgTitle = 'Filter Definition - ' + curFilterConfig.label;

  var dlgHtml = '<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">' +
    '<div class="dlg filter-dlg">' +
      '<div class="dt">' +
        '<span>' + dlgTitle + '</span>' +
        '<span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>' +
      '</div>' +
      '<div class="filter-top-bar">' +
        '<button type="button" class="filter-top-btn" onclick="resetFilterChoices()" title="Clear filter choices (does NOT apply yet)">' +
          '<svg viewBox="0 0 16 16" width="14" height="14" style="vertical-align:-2px;margin-right:3px;"><path d="M2 3 L14 3 L12 6 L4 6 Z M5 9 L11 9 L9 11 L7 11 Z M7 13 L9 13" fill="none" stroke="#666" stroke-width="1.2"/><circle cx="11" cy="3" r="3" fill="#c00"/><line x1="9.5" y1="1.5" x2="12.5" y2="4.5" stroke="#fff" stroke-width="1.5" stroke-linecap="round"/><line x1="12.5" y1="1.5" x2="9.5" y2="4.5" stroke="#fff" stroke-width="1.5" stroke-linecap="round"/></svg>Clear Filter' +
        '</button>' +
        '<button type="button" class="filter-top-btn" disabled style="opacity:0.4;cursor:default;">' +
          '<span style="font-size:12px;margin-right:3px;">&#9737;</span>Advanced' +
        '</button>' +
      '</div>' +
      '<div class="filter-body">' +
        '<div class="filter-sec-title">Items Type:</div>' +
        '<select id="filter-items-type" class="filter-items-type-sel" onchange="onFilterTypeChange(this.value)">' +
          typeOptsHtml +
        '</select>' +
        '<div class="filter-sec-title">Item Properties:</div>' +
        '<div id="filter-rows-container" class="filter-rows-container">' +
          rowsHtml +
        '</div>' +
        '<div class="filter-search-box">' +
          '<div class="filter-sec-title" style="margin-top:0;">Search In:</div>' +
          '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:2px;">' +
            '<label><input type="radio" name="filter_scope_opt" value="node" checked> Selected folder or parent node</label>' +
            '<label><input type="checkbox" id="filter-lowest-level"> Current lowest plant hierarchy level</label>' +
          '</div>' +
          '<div><label style="color:#888;"><input type="radio" name="filter_scope_opt" value="item" disabled> Selected Item</label></div>' +
          '<div><label><input type="radio" name="filter_scope_opt" value="all"> All tree view for the selected item type</label></div>' +
        '</div>' +
        '<div class="filter-btn-bar">' +
          '<button type="button" class="tbtn filter-action-btn" style="font-weight:bold;" onclick="executeFilter()">OK</button>' +
          '<button type="button" class="tbtn filter-action-btn" onclick="closeDlg()">Cancel</button>' +
          '<button type="button" class="tbtn filter-action-btn" onclick="showFilterHelp()">Help</button>' +
        '</div>' +
      '</div>' +
    '</div></div>';

  document.getElementById('dlgslot').innerHTML = dlgHtml;
  // Apply dropdown controls for saved rules with non-text operators
  var _rows = document.querySelectorAll('#filter-rows-container .filter-cond-row');
  _rows.forEach(function(_r){
    var _op = _r.querySelector('.filter-op-select');
    if (_op) onFilterOpChange(_op);
  });
}

function renderFilterConditionRowHtml(itemType, selProp, selOp, val, selComb){
  var props = FILTER_PROP_MAP[itemType] || ['Name'];
  var propOpts = '';
  props.forEach(function(p){
    var s = (p === selProp) ? ' selected' : '';
    propOpts += '<option value="' + p + '"' + s + '>' + p + '</option>';
  });

  var opOpts = '';
  FILTER_OPERATORS.forEach(function(op){
    var s = (op === (selOp || 'Contains')) ? ' selected' : '';
    opOpts += '<option value="' + op + '"' + s + '>' + op + '</option>';
  });

  var combAndSel = (selComb !== 'OR') ? ' selected' : '';
  var combOrSel = (selComb === 'OR') ? ' selected' : '';

  return '<div class="filter-cond-row">' +
    '<button type="button" class="btn-filter-add" title="Add condition" onclick="addFilterConditionRow(this)">+</button>' +
    '<select class="filter-prop-select" onchange="onFilterPropChange(this)">' + propOpts + '</select>' +
    '<select class="filter-op-select" onchange="onFilterOpChange(this)">' + opOpts + '</select>' +
    '<div class="filter-val-wrap">' + renderFilterValControl(selOp || 'Contains', val) + '</div>' +
    '<select class="filter-comb-select">' +
      '<option value="AND"' + combAndSel + '>And</option>' +
      '<option value="OR"' + combOrSel + '>Or</option>' +
    '</select>' +
    '<button type="button" class="btn-filter-del" title="Remove row" onclick="removeFilterConditionRow(this)">&#10005;</button>' +
  '</div>';
}

var FILTER_TEXT_OPS = ['Contains', 'Does Not Contain', 'Starts With', 'Ends With'];

function isTextOp(op){
  return FILTER_TEXT_OPS.indexOf(op) !== -1;
}

// SPI parity: text operators (Contains/Starts/Ends/Does Not Contain) use free text;
// all other operators use a dropdown list of values from the filtered data.
function renderFilterValControl(op, val){
  var v = val ? String(val).replace(/"/g, '&quot;') : '';
  if (isTextOp(op)) {
    return '<input type="text" class="filter-val-input" value="' + v + '">' +
           '<span class="filter-val-clear" title="Clear text" onclick="clearRowInput(this)">&#10005;</span>';
  }
  return '<select class="filter-val-input"><option value=""></option></select>';
}

function onFilterOpChange(sel){
  var row = sel.closest('.filter-cond-row');
  if (!row) return;
  var wrap = row.querySelector('.filter-val-wrap');
  if (!wrap) return;
  var cur = wrap.querySelector('.filter-val-input');
  var val = cur ? (cur.value || cur.getAttribute('value') || '') : '';
  if (isTextOp(sel.value)) {
    wrap.innerHTML = renderFilterValControl(sel.value, val);
    var inp = wrap.querySelector('input.filter-val-input');
    if (inp) { inp.focus(); }
    return;
  }
  var propSel = row.querySelector('.filter-prop-select');
  var prop = propSel ? propSel.value : '';
  var url = '/api/filter/values?target=' + encodeURIComponent(curFilterConfig.target) +
            '&prop=' + encodeURIComponent(prop) +
            '&u=' + encodeURIComponent((typeof curUnit!=='undefined'?curUnit:'')) +
            '&sid=' + encodeURIComponent(curFilterConfig.scopeId || '');
  wrap.innerHTML = '<span style="color:#7f8c8d;font-size:12px;">(loading…)</span>';
  fetch(url).then(function(r){ return r.json(); }).then(function(res){
    var opts = (res && res.values) ? res.values : [];
    var html = '<select class="filter-val-input"><option value=""></option>';
    opts.forEach(function(v){
      var s = (String(v) === String(val)) ? ' selected' : '';
      html += '<option value="' + String(v).replace(/"/g, '&quot;') + '"' + s + '>' + v + '</option>';
    });
    html += '</select>';
    wrap.innerHTML = html;
  }).catch(function(){
    wrap.innerHTML = renderFilterValControl(sel.value, val);
  });
}

function onFilterPropChange(sel){
  var row = sel.closest('.filter-cond-row');
  if (!row) return;
  var opSel = row.querySelector('.filter-op-select');
  if (opSel) onFilterOpChange(opSel);
}

function addFilterConditionRow(btn){
  var row = btn.closest('.filter-cond-row');
  var itemType = document.getElementById('filter-items-type') ? document.getElementById('filter-items-type').value : curFilterConfig.currentType;
  var props = FILTER_PROP_MAP[itemType] || ['Name'];
  var newRowHtml = renderFilterConditionRowHtml(itemType, props[0], 'Contains', '', 'AND');
  var div = document.createElement('div');
  div.innerHTML = newRowHtml;
  var newRowEl = div.firstChild;
  if (row && row.nextSibling) {
    row.parentNode.insertBefore(newRowEl, row.nextSibling);
  } else if (row) {
    row.parentNode.appendChild(newRowEl);
  } else {
    document.getElementById('filter-rows-container').appendChild(newRowEl);
  }
}

function removeFilterConditionRow(btn){
  var row = btn.closest('.filter-cond-row');
  var container = document.getElementById('filter-rows-container');
  if (!container || !row) return;
  var rows = container.querySelectorAll('.filter-cond-row');
  if (rows.length > 1) {
    row.remove();
  } else {
    var inp = row.querySelector('.filter-val-input');
    if (inp) inp.value = '';
  }
}

function clearRowInput(span){
  var wrap = span.closest('.filter-val-wrap');
  if (!wrap) return;
  var inp = wrap.querySelector('.filter-val-input');
  if (inp) {
    inp.value = '';
    inp.focus();
  }
}

function onFilterTypeChange(newItemType){
  curFilterConfig.currentType = newItemType;
  var container = document.getElementById('filter-rows-container');
  if (!container) return;
  var props = FILTER_PROP_MAP[newItemType] || ['Name'];
  var newRowsHtml = renderFilterConditionRowHtml(newItemType, props[0], 'Contains', '', 'AND');
  if (props.length > 1) {
    newRowsHtml += renderFilterConditionRowHtml(newItemType, props[1], 'Contains', '', 'AND');
  }
  container.innerHTML = newRowsHtml;
}

function filterTargetGrid(t, scope){
  if (t === 'plant' || t === 'areas' || t === 'areas_plant') return {kind: 'areas_plant', extra: ''};
  if (t === 'area' || t === 'units' || t === 'units_area') return {kind: 'units_area', extra: 'area=' + scope};
  if (t === 'loops' || t === 'unit_loops') return {kind: 'loops', extra: 'unit=' + scope};
  if (t === 'tags' || t === 'instruments' || t === 'unit_tags') return {kind: 'tags', extra: 'unit=' + scope};
  return {kind: t, extra: scope ? ('unit=' + scope) : ''};
}

// ---- Preserve tree expansion + scroll across filter reloads ----
function snapshotTreeState(){
  var st = {open: [], scroll: []};
  var tb = document.getElementById('treebody');
  if (tb){ tb.querySelectorAll('ul[id]').forEach(function(ul){ if (ul.style.display !== 'none') st.open.push(ul.id); }); }
  ['treebody','leftdock'].forEach(function(id){ var el = document.getElementById(id); if (el) st.scroll.push([id, el.scrollTop]); });
  return st;
}
function restoreTreeState(st){
  if (!st) return;
  var ids = st.open || [];
  function setScroll(){ (st.scroll||[]).forEach(function(p){ var el=document.getElementById(p[0]); if(el) el.scrollTop=p[1]; }); }
  function step(i){
    if (i >= ids.length){ setScroll(); return; }
    var ul = document.getElementById(ids[i]);
    if (!ul || ul.style.display !== 'none'){ step(i+1); return; }
    var row = ul.previousElementSibling;
    var tg = row ? row.querySelector('.toggle') : null;
    if (!tg){ step(i+1); return; }
    tg.click();
    var waited = 0;
    var iv = setInterval(function(){ waited += 100; if (ul.getAttribute('data-loaded') || waited > 8000){ clearInterval(iv); step(i+1); } }, 100);
  }
  step(0);
}
function reloadTreeKeepState(){
  var st = snapshotTreeState();
  var tb = document.getElementById('treebody');
  var done = false;
  function after(){ if (done) return; done = true; restoreTreeState(st); }
  if (tb){ tb.addEventListener('htmx:afterSwap', function h(){ tb.removeEventListener('htmx:afterSwap', h); after(); }); }
  htmx.ajax('GET', '/api/tree', '#treebody');
  setTimeout(after, 2000);
}
function executeFilter(){
  var container = document.getElementById('filter_rows_container') || document.getElementById('filter-rows-container');
  if (!container) return;
  // Tick 'Current lowest plant hierarchy level' = restore default awal. Cek DULU
  // sebelum rules: tick tanpa isi nilai tetap restore (bukan clearFilterAction).
  var _lowest = document.getElementById('filter-lowest-level');
  if (_lowest && _lowest.checked) {
    fetch('/api/filter/restore_default', {
      method: 'POST', credentials: 'include',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ target: curFilterConfig.target, scope_id: String(curFilterConfig.scopeId || '') })
    }).then(function(r){ return r.json(); }).then(function(){
      delete ACTIVE_FILTER_RULES[curFilterConfig.target];
      closeDlg();
      reloadTreeKeepState();
      var _g = activeGridCtx();
      if (_g) {
        var _f = filterTargetGrid(curFilterConfig.target, curFilterConfig.scopeId);
        htmx.ajax('GET', '/grid?kind=' + _f.kind + (_f.extra ? '&' + _f.extra : ''), '#main');
      }
    }).catch(function(){ closeDlg(); });
    return;
  }
  var rows = container.querySelectorAll('.filter-cond-row');
  var rules = [];
  rows.forEach(function(r){
    var pSel = r.querySelector('.filter-prop-select');
    var opSel = r.querySelector('.filter-op-select');
    var valInp = r.querySelector('.filter-val-input');
    var cSel = r.querySelector('.filter-comb-select');
    var p = pSel ? pSel.value : '';
    var op = opSel ? opSel.value : 'Contains';
    var val = valInp ? valInp.value.trim() : '';
    var comb = cSel ? cSel.value : 'AND';
    if (val) {
      rules.push({ prop: p, op: op, val: val, comb: comb });
    }
  });

  if (rules.length === 0) {
    clearFilterAction();
    return;
  }

  fetch('/api/filter/apply', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      target: curFilterConfig.target,
      item_type: curFilterConfig.currentType.toLowerCase(),
      scope_id: curFilterConfig.scopeId,
      rules: rules
    })
  }).then(function(r){ return r.json(); }).then(function(res){
    if (res && res.ok) ACTIVE_FILTER_RULES[curFilterConfig.target] = rules;
    closeDlg();
    reloadTreeKeepState();
    var _g = activeGridCtx();
    if (_g) {
      var _f = filterTargetGrid(curFilterConfig.target, curFilterConfig.scopeId);
      htmx.ajax('GET', '/grid?kind=' + _f.kind + (_f.extra ? '&' + _f.extra : ''), '#main');
    }
  }).catch(function(err){
    alert('Error applying filter: ' + err);
  });
}

function clearFilterAction(){
  fetch('/api/filter/clear', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      target: curFilterConfig.target,
      scope_id: curFilterConfig.scopeId
    })
  }).then(function(r){ return r.json(); }).then(function(res){
    delete ACTIVE_FILTER_RULES[curFilterConfig.target];
    closeDlg();
    reloadTreeKeepState();
    var _g = activeGridCtx();
    if (_g) {
      var _f = filterTargetGrid(curFilterConfig.target, curFilterConfig.scopeId);
      htmx.ajax('GET', '/grid?kind=' + _f.kind + (_f.extra ? '&' + _f.extra : ''), '#main');
    }
  }).catch(function(err){
    alert('Error clearing filter: ' + err);
  });
}

// SPI parity: "Clear Filter" in the dialog only clears the CHOICES (not applied).
// Applying is done via OK. The gridbar "Clear" button removes the active filter.
function resetFilterChoices(){
  var container = document.getElementById('filter_rows_container') || document.getElementById('filter-rows-container');
  if (!container) return;
  var t = curFilterConfig.currentType;
  var props = FILTER_PROP_MAP[t] || ['Name'];
  container.innerHTML = renderFilterConditionRowHtml(t, props[0] || 'Name', 'Contains', '', 'AND');
}

function clearActiveFilter(){
  var g = activeGridCtx();
  var kind = g ? g.el.dataset.kind : '';
  var ftarget = (kind === 'units_area') ? 'area' : (kind === 'areas_plant') ? 'plant' : kind;
  var scope = (g && g.el.dataset.unit) ? g.el.dataset.unit : ((g && g.el.dataset.area) ? g.el.dataset.area : '');
  fetch('/api/filter/clear', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ target: ftarget, scope_id: scope })
  }).then(function(r){ return r.json(); }).then(function(){
    delete ACTIVE_FILTER_RULES[ftarget];
    reloadTreeKeepState();
    var _f = filterTargetGrid(ftarget, scope);
    if (_f.kind && g) htmx.ajax('GET', '/grid?kind=' + _f.kind + (_f.extra ? '&' + _f.extra : ''), '#main');
  }).catch(function(err){
    alert('Error clearing filter: ' + err);
  });
}

function showFilterHelp(){
  alert('Filter Definition (SmartAI SPI Mirror)\\n\\n' +
        '1. Items Type: Select item category to filter (Area, Unit, Loop, Instrument).\\n' +
        '2. [+] button: Click to insert an additional condition row.\\n' +
        '3. Operator: 10 operators supported including Contains, Is Equal To, Starts With, etc.\\n' +
        '4. Logic Combinators: And / Or logic between conditions.\\n' +
        '5. [x] button: Click red [x] to remove condition, or inner [x] to clear text value.\\n' +
        '6. Clear Filter: Clears all active filters and restores full list.');
}

// ---- tree context menu (SPI-style: Properties / Filter / Open) ----
var ctxEl = null;
// ---- SPI ctx parity (ground truth: de-item-menus.md, RDP capture) ----
// profil per kind: n=New submenu, a=Actions key, r=Reports submenu,
// p=Properties d=Duplicate x=Delete fav=AddFavorites filt=Filter srt=Sort ede=ShowEDE
// nilai 0 = gray by design (SPI). pa=Project Activities selalu gray.
// Report menu is registry-driven; only implemented kinds are offered.
var SPI_REPORTS_TAG=Object.keys(SPI_REPORTS).map(function(k){return SPI_REPORTS[k].label;});
var SPI_REPORTS_CABLE=['Cable Schedule','Cable Layout Style 1','Cable Layout Style 2'];
var SPI_REPORTS_DRAWING=['Generate Cable Diagram'];
var SPI_REPORTS_HOOKUP=['Bill of Material','Hook-Up Tag List','Hook-Up Item List','---','Generate Hook-Up Drawings...','View in CAD Application'];
var SPI_ACT_HOOKUP=['Associate Tag Numbers with Hook-Ups...','Associate Items with Hook-Up...','Hook-Up Drawing List...','Associate with Instrument Types...'];
var SPI_ACT_DRAWING_LEAF=['Enhanced Report Layouts...','Batch Symbol Association...'];
var SPI_NEW_PID=['Instrument...','Loop...','Line...'];
var SPI_NEW_CABLE=['Cable Set...','Connector...'];
var SPI_NEW_DRAWING=['Block Diagram...'];
var SPI_NEW_HOOKUP=['Hook-Up...'];
var SPI_NEW_LINE=['Instrument...'];
var SPI_NEW_EQUIP=['Instrument...'];
var SPI_NEW_TAG=['Instrument...']; // TODO verifikasi live isi New utk leaf tag
var SPI_NEW_SPEC=['Specification Form...']; // TODO verifikasi live
var SPI_NEW_PANEL_CAT=['Junction Box...','Marshalling Rack...','Cabinet...','Device Panel...','DCS Panel...','PLC Panel...','Safety System Panel...','Telecom Panel...'];
var SPI_NEW_PANEL_LEAF=['Rack...','Terminal Strip...','Apparatus Group...','Wiring Equipment...','Connector...','Device Panel (Conventional)...','Device Panel (Plug-and-Socket)...','Multi-Input (Conventional)...','Multi-Input (Plug-and-Socket)...','Junction Box (Plug-and-Socket)...'];
var SPI_NEW_PCAT={panels_jb:['Junction Box (Generic)...','Junction Box (Plug-and-Socket)...'],panels_mr:['Marshalling Rack...'],panels_cab:['Cabinet...'],panels_dp:['Device Panel (Conventional)...','Device Panel (Plug-and-Socket)...','Multi-Input (Conventional)...','Multi-Input (Plug-and-Socket)...'],panels_dcs:['DCS Panel...'],panels_plc:['PLC Panel...'],panels_safety:['Safety System Panel...'],panels_telecom:['Telecom Panel...']};
var SPI_NEW_FOLDER={loops:['Loop...'],functional_req:['Instrument...'],cables_plant:SPI_NEW_CABLE,loop_layout:['Loop Layout...'],uncoupled_cs_tags:['Instrument...'],fieldbus_unit:['Fieldbus Segment...'],fieldbus_plant:['Fieldbus Segment...'],controllers_unit:['Controller...'],controllers_plant:['Controller...'],tags:['Instrument...'],cables_unit:SPI_NEW_CABLE,cross_cables_plant:SPI_NEW_CABLE,drawings_plant:SPI_NEW_DRAWING,dwg_blocks_plant:SPI_NEW_DRAWING,reference_docs_plant:['Reference Doc','reference_docs_units'],hookups_plant:SPI_NEW_HOOKUP,lines_plant:SPI_NEW_LINE,proc_equip_plant:SPI_NEW_EQUIP,spec_forms:SPI_NEW_SPEC,electrical_tags:['Instrument...']};
var SPI_CTX={
  tags:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  tag_children:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  loop_instruments:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookup_tags:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  electrical_tags:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  functional_req:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  uncoupled_cs_tags:{n:['Instrument...'],a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  instrument_tag:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  loops:{n:['Loop...'],a:'loop',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  loop_layout:{n:['Loop Layout...'],a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  cables_unit:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cable_types:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cables_plant:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cross_cables_unit:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cross_cables_plant:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_jb:{n:SPI_NEW_PCAT.panels_jb,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_mr:{n:SPI_NEW_PCAT.panels_mr,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_cab:{n:SPI_NEW_PCAT.panels_cab,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_dp:{n:SPI_NEW_PCAT.panels_dp,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_dcs:{n:SPI_NEW_PCAT.panels_dcs,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_plc:{n:SPI_NEW_PCAT.panels_plc,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_safety:{n:SPI_NEW_PCAT.panels_safety,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_telecom:{n:SPI_NEW_PCAT.panels_telecom,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_cat:{n:SPI_NEW_PANEL_CAT,a:0,r:0,p:1,d:0,x:0,fav:0,filt:1,srt:1,ede:1},
  panels_loc:{n:SPI_NEW_PANEL_LEAF,a:0,r:0,p:1,d:0,x:0,fav:0,filt:1,srt:1,ede:1},
  panels_plant_loc:{n:SPI_NEW_PANEL_LEAF,a:0,r:0,p:1,d:0,x:0,fav:0,filt:1,srt:1,ede:1},
  panels_plant_cat:{n:SPI_NEW_PANEL_CAT,a:0,r:0,p:1,d:0,x:0,fav:0,filt:1,srt:1,ede:1},
  panel_racks:{n:SPI_NEW_PANEL_LEAF,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panel_strips:{n:SPI_NEW_PANEL_LEAF,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  apparatus_strips:{n:SPI_NEW_PANEL_LEAF,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  strip_channels:{n:SPI_NEW_PANEL_LEAF,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  channel_terms:{n:0,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  spec_forms:{n:SPI_NEW_SPEC,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  spec_plant:{n:SPI_NEW_SPEC,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  drawings_unit:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  drawings_plant:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  dwg_blocks_unit:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  dwg_blocks_plant:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  drawing_docs:{n:0,a:SPI_ACT_DRAWING_LEAF,r:SPI_REPORTS_DRAWING,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  datasheet_docs:{n:0,a:SPI_ACT_DRAWING_LEAF,r:SPI_REPORTS_DRAWING,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  tag_documents:{n:0,a:SPI_ACT_DRAWING_LEAF,r:SPI_REPORTS_DRAWING,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  reference_docs_units:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  reference_docs_plant:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  reference_docs_types:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  reference_doc_tags:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  hookups_unit:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookups_plant:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookup_typical:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  fieldbus_unit:{n:['Fieldbus Segment...'],a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  fieldbus_plant:{n:['Fieldbus Segment...'],a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  hookup_types:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  controllers_unit:{n:['Controller...'],a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  controllers_plant:{n:['Controller...'],a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  plant:{n:['Area...'],a:0,r:SPI_REPORTS_TAG,p:0,d:0,x:0,fav:0,filt:1,srt:1,ede:0},
  area:{n:['Unit...'],a:0,r:SPI_REPORTS_TAG,p:0,d:0,x:0,fav:0,filt:1,srt:1,ede:0},
  unit:{n:0,a:0,r:SPI_REPORTS_TAG,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  units_area:{n:0,a:0,r:SPI_REPORTS_TAG,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  ctrl_units:{n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  ctrl_panels:{n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  ctrl_areas:{n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  lines_unit:{n:SPI_NEW_LINE,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  lines_plant:{n:SPI_NEW_LINE,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  line_types:{n:SPI_NEW_LINE,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  proc_equip_unit:{n:SPI_NEW_EQUIP,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  proc_equip_plant:{n:SPI_NEW_EQUIP,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  equip_types:{n:SPI_NEW_EQUIP,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1}
};
function ctxProfile(kind, leaf){
  var base=(kind||'').replace(/^folder_/,'');
  var dfolder={n:(SPI_NEW_FOLDER[base]||0),a:0,r:0,p:0,d:0,x:0,fav:0,filt:1,srt:1,ede:1};
  if(kind && kind.indexOf('folder_')===0){
    if(SPI_NEW_PCAT[base]) return {n:SPI_NEW_PCAT[base],a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1};
    if(base==='panels_cat'||base==='panels_loc'||base==='panels_plant_loc'||base==='panels_plant_cat') return SPI_CTX[base];
    return dfolder;
  }
  if(SPI_NEW_PCAT[base] && !leaf) return {n:SPI_NEW_PCAT[base],a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1};
  return SPI_CTX[kind] || {n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1};
}
function ctxBtn(label,fn,on){ return on ? '<button onclick="'+fn+'">'+label+'</button>' : '<span class="dis">'+label+'</span>'; }
function ctxSubBtn(label,key,on){ return on ? '<button class="has-sub" onclick="ctxShowSub(\\''+key+'\\')" onmouseenter="ctxShowSub(\\''+key+'\\')">'+label+'</button>' : '<span class="dis">'+label+'</span>'; }

function hideCtx(){ var m=document.getElementById('ctxMenu'); if(m) m.style.display='none'; var f=document.getElementById('ctxActions'); if(f) f.style.display='none'; }
function hideProps(){ var w=document.getElementById('propsWrap'); if(w) w.style.display='none'; }
function openCtxMenu(node, cx, cy){
  if(!node || !node.dataset || !node.dataset.kind){ return; }
  ctxEl = node;
  var m = document.getElementById('ctxMenu');
  if(!m){ m = document.createElement('div'); m.id='ctxMenu'; document.body.appendChild(m); }
  var kind = node.dataset.kind, id = node.dataset.id, name = node.dataset.name || '';
  // parent subtree (item-children-<kind>-<id>) agar Filter memfilter subtree yang tepat
  var pu = node.closest('ul.sub-tree[id^="item-children-"]');
  var fkind='', fscope=0;
  if(pu){ var mm = pu.id.match(/^item-children-(.+)-(\\d+)-(unit|plant)_\\d+$/); if(mm){ fkind=mm[1]; fscope=+mm[2]; } }
  var pr = ctxProfile(kind, node.classList.contains('leaf'));
  var items = '';
  // SPI skeleton: New | Actions | Reports | Project Activities(gray) || Properties Duplicate Delete || Favorites Filter Sort ShowEDE
  if(pr.n){ items += ctxSubBtn('&#10148; New', 'n', 1); } else { items += '<span class="dis">&#10148; New</span>'; }
  items += ctxSubBtn('&#9881; Actions', 'a', !!pr.a);
  items += ctxSubBtn('&#128220; Reports', 'r', !!pr.r);
  items += '<span class="dis">&#9997; Project Activities</span>';
  items += '<div class="sep"></div>';
  items += ctxBtn('&#128203; Properties', 'ctxProps()', pr.p);
  items += ctxBtn('&#128461; Duplicate', 'ctxDuplicate()', pr.d);
  items += ctxBtn('&#128465; Delete', 'ctxDelete()', pr.x);
  items += '<div class="sep"></div>';
  if(pr.custom){ items += ctxBtn('&#11088; Add to Custom View', 'ctxCustomView()', 1); }
  else { items += ctxBtn('&#11088; Add to Favorites', 'ctxFav()', pr.fav); }
  if(fkind){ items += '<button onclick="ctxFilter()">&#9661; Filter</button>'; }
  else { items += '<button onclick="ctxFilterNode(&quot;' + kind + '&quot;,&quot;' + name.replace(/"/g,'') + '&quot;,' + id + ')">&#9661; Filter</button>'; }
  items += ctxBtn('&#8645; Sort', 'ctxSortToggle()', pr.srt);
  items += ctxBtn('&#128462; Show EDE', 'ctxShowEDE()', (pr.ede && (EDE_TYPE_MAP[kind]||EDE_TYPE_MAP[(kind||'').replace('folder_','')])) ? 1 : 0);
  items += '<div class="sep"></div>';
  items += '<button onclick="ctxOpen()">&#128194; Open in Workspace</button>';
  items += '<button onclick="ctxCopy()">&#128203; Copy Name</button>';
  m.innerHTML = items;
  m.style.display='block';
  var w=m.offsetWidth,h=m.offsetHeight;
  var x=Math.min(cx||window.innerWidth-w, window.innerWidth-w-4);
  var y=Math.min(cy||window.innerHeight-h, window.innerHeight-h-4);
  m.style.left=Math.max(2,x)+'px'; m.style.top=Math.max(2,y)+'px';
}
document.addEventListener('contextmenu', function(e){
  var node = e.target.closest ? e.target.closest('.tree-row .node') : null;
  if(!node || !node.dataset || !node.dataset.kind){ return; } // biarkan menu bawaan di tempat lain
  e.preventDefault();
  openCtxMenu(node, e.clientX, e.clientY);
});
// HP: long-press (~500ms) pada node tree = klik kanan. CSS user-select:none mencegah seleksi teks.
var _lpTimer=null, _lpNode=null, _lpX=0, _lpY=0, _lpFired=false;
document.addEventListener('touchstart', function(e){
  // Reset flag long-press di SETIAP touch (termasuk di tombol menu). Tanpa ini,
  // _lpFired sisa long-press sebelumnya membuat touchend men-suppress click
  // tombol Properties/Actions dan tap di luar menu (menu tak bisa ditutup).
  clearTimeout(_lpTimer); _lpTimer=null; _lpFired=false;
  var node = e.target.closest ? e.target.closest('.tree-row .node') : null;
  if(!node || !node.dataset || !node.dataset.kind){ return; }
  var t=e.touches[0]; _lpNode=node; _lpX=t.clientX; _lpY=t.clientY;
  _lpTimer=setTimeout(function(){ _lpFired=true; if(navigator.vibrate)navigator.vibrate(30); openCtxMenu(_lpNode,_lpX,_lpY); }, 500);
}, {passive:true});
document.addEventListener('touchmove', function(e){
  if(!_lpTimer) return;
  var t=e.touches[0];
  if(Math.abs(t.clientX-_lpX)>10 || Math.abs(t.clientY-_lpY)>10){ clearTimeout(_lpTimer); _lpTimer=null; }
}, {passive:true});
document.addEventListener('touchend', function(e){
  clearTimeout(_lpTimer); _lpTimer=null;
  if(_lpFired){ e.preventDefault(); } // jangan memicu click/select setelah menu muncul
}, {passive:false});
document.addEventListener('click', function(e){ if(!e.target.closest('#ctxMenu') && !e.target.closest('#ctxActions')) hideCtx(); });
document.addEventListener('keydown', function(e){ if(e.key==='Escape'){ hideCtx(); hideProps(); } });
function ctxTarget(){
  if(!ctxEl) return null;
  var pu=ctxEl.closest('ul.sub-tree[id^="item-children-"]');
  var fk='', fs=0;
  if(pu){ var mm=pu.id.match(/^item-children-(.+)-(\\d+)-(unit|plant)_\\d+$/); if(mm){fk=mm[1];fs=+mm[2];} }
  return {kind:ctxEl.dataset.kind, id:ctxEl.dataset.id, name:ctxEl.dataset.name||'', fk:fk, fs:fs, leaf:ctxEl.classList.contains('leaf')};
}
var PROPS_KIND_MAP={loops:'loop',loop_layout:'loop',tags:'tag',tag_children:'tag',functional_req:'tag',electrical_tags:'tag',
  spec_forms:'spec',spec_plant:'spec',uncoupled_cs_tags:'cstag',
  panels_jb:'panel',panels_mr:'panel',panels_cab:'panel',panels_dp:'panel',panels_dcs:'panel',panels_edp:'panel',panels_telecom:'panel',panels_cat:'panel',panels_loc:'panel',ctrl_units:'panel',
  cables_unit:'cable',hookup_tags:'tag',
  drawings_unit:'drawing',drawings_plant:'drawing',drawing_docs:'drawing',datasheet_docs:'drawing',pids_unit:'drawing',pids_plant:'drawing',pids_units:'drawing',pids_areas:'drawing',
  hookup_typical:'hookup',hookups_unit:'hookup',hookups_plant:'hookup',
  controllers_unit:'controller',controllers_plant:'controller',ctrl_panels:'controller',
  lines_unit:'line',lines_plant:'line',line_types:'line',line_tags:'tag',proc_equip_unit:'equipment',proc_equip_plant:'equipment',equip_types:'equipment',equip_tags:'tag'};
function ctxProps(){
  var t=ctxTarget(); if(!t)return; hideCtx();
  var pk=PROPS_KIND_MAP[t.kind];
  if(pk){ openPropsItem(pk,t.id); return; }
  fetch('/api/item_props?kind='+encodeURIComponent(t.kind)+'&id='+encodeURIComponent(t.id))
    .then(r=>r.text()).then(html=>{
      var w=document.getElementById('propsWrap'), b=document.getElementById('propsBox');
      if(!w){ w=document.createElement('div'); w.id='propsWrap'; w.onclick=function(ev){if(ev.target===w)w.style.display='none';};
        b=document.createElement('div'); b.id='propsBox'; w.appendChild(b); document.body.appendChild(w); }
      b.innerHTML='<h3>'+ (t.name||t.kind) +' &middot; '+t.kind+' #'+t.id+'</h3><span style="float:right;cursor:pointer;font-weight:bold" onclick="hideProps()">&#10005;</span>'+html;
      w.style.display='block';
    }).catch(err=>alert('Properties gagal: '+err));
}
function ctxFilter(){
  var t=ctxTarget(); if(!t||!t.fk) return; hideCtx();
  openFilterModal(t.fk, t.name, t.fs);
}
function ctxFilterNode(kind,name,id){ hideCtx(); if(kind && kind.indexOf('folder_')===0) kind=kind.slice(7); openFilterModal(kind,name,id); }
function ctxOpen(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  var map={tags:'tags',loops:'loops',cables_unit:'cables_unit',cable_types:'cables_unit',panels_cat:'panels_cat',
    panels_jb:'panels_cat',panels_mr:'panels_cat',panels_cab:'panels_cat',panels_dp:'panels_cat',panels_dcs:'panels_cat',
    drawings_unit:'drawings_unit',drawing_types:'drawings_unit',drawing_docs:'drawings_unit',datasheets_unit:'drawings_unit',
    lines_unit:'lines_unit',line_types:'lines_unit',line_tags:'lines_unit',proc_equip_unit:'proc_equip_unit',equip_types:'proc_equip_unit',equip_tags:'proc_equip_unit',
    controllers_unit:'controllers_unit',ctrl_areas:'controllers_unit',ctrl_units:'controllers_unit',ctrl_panels:'controllers_unit',
    elec_equip_unit:'elec_equip_unit',elec_types:'elec_equip_unit',hookups_unit:'hookups_unit',hookup_types:'hookups_unit',
    pids_unit:'pids_unit'};
  var k=map[t.kind]||t.kind;
  if(k.indexOf('folder_')===0) k=k.slice(7);
  openGrid(k, '', t.name || null);
}
function ctxCopy(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  if(navigator.clipboard) navigator.clipboard.writeText(t.name).then(()=>toastMsg('Copied: '+t.name)).catch(()=>{});
}
function toastMsg(s){ var d=document.createElement('div'); d.textContent=s; d.style.cssText='position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:#1a2456;color:#fff;padding:6px 14px;border-radius:6px;z-index:1400;font-size:12px'; document.body.appendChild(d); setTimeout(()=>d.remove(),1600); }
// ---- Show EDE (SPI Help 193422: dialog Item Type + EDE View -> buka EDE workspace) ----
var EDE_TYPE_MAP={
  tags:125,tag_children:125,instrument_tag:125,functional_req:125,electrical_tags:125,spec_forms:125,spec_plant:125,
  loops:126,loop_layout:126,
  cables_unit:3,cables_plant:3,cable_types:3,cross_cables_unit:3,cross_cables_plant:3,
  panels_jb:41,panels_mr:4,panels_cab:4,panels_dp:4,panels_dcs:4,panels_cat:4,panels_edp:4,panels_telecom:4,panels_loc:4,panels_plc:4,panels_safety:4,panels_plant_cat:4,panels_plant_loc:4,panel_racks:4,panel_strips:4,apparatus_strips:4,strip_channels:4,channel_terms:4,
  ctrl_units:13,controllers_unit:13,controllers_plant:13,ctrl_panels:13,ctrl_areas:13,uncoupled_cs_tags:13,
  lines_unit:14,lines_plant:14,line_types:14,line_tags:14,fieldbus_unit:13,fieldbus_plant:13,
  proc_equip_unit:2,proc_equip_plant:2,equip_types:2,equip_tags:2,
  elec_equip_unit:150,elec_types:150,
  drawings_unit:116,drawings_plant:116,drawing_docs:116,datasheet_docs:116,pids_unit:116,pids_plant:116,
  hookup_typical:17,hookups_unit:17,hookups_plant:17,hookup_types:17
};
var EDE_META=null;
function _edeEsc(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function ctxShowEDE(){
  var t=ctxTarget(); if(!t) return;
  hideCtx();
  var defType=EDE_TYPE_MAP[t.kind]||EDE_TYPE_MAP[(t.kind||'').replace('folder_','')]||0;
  fetch('/api/ede_meta').then(function(r){return r.json();}).then(function(m){
    EDE_META=m;
    var dlg=document.getElementById('edeDlg');
    if(!dlg){
      dlg=document.createElement('div'); dlg.id='edeDlg'; dlg.className='dlgwrap';
      dlg.innerHTML='<div class="dlg" style="width:420px;max-width:95vw"><div class="dt"><span>Show EDE</span>'
        +'<span class="x" onclick="document.getElementById(\\\'edeDlg\\\').style.display=\\\'none\\\'">&#10005;</span></div>'
        +'<div style="padding:8px">'
        +'<div style="margin-bottom:6px"><label style="display:block;font-size:11px;color:#666">Selected item/folder</label><div id="edeSel" style="font-weight:bold"></div></div>'
        +'<div style="margin-bottom:6px"><label style="display:block;font-size:11px;color:#666">Item type</label><select id="edeType" onchange="edeFillViews()" style="width:100%"></select></div>'
        +'<div style="margin-bottom:8px"><label style="display:block;font-size:11px;color:#666">EDE view</label><select id="edeView" style="width:100%"></select></div>'
        +'<div style="text-align:right"><button class="tbtn" onclick="document.getElementById(\\\'edeDlg\\\').style.display=\\\'none\\\'">Cancel</button> <button class="tbtn" onclick="edeGo()">OK</button></div>'
        +'</div></div>';
      document.body.appendChild(dlg);
    }
    document.getElementById('edeSel').textContent=t.name||t.kind;
    var ts=document.getElementById('edeType');
    ts.innerHTML=(m.types||[]).map(function(x){return '<option value="'+x[0]+'"'+(+x[0]===defType?' selected':'')+'>'+_edeEsc(x[1])+'</option>';}).join('');
    edeFillViews();
    dlg.style.display='flex';
  }).catch(function(err){ alert('EDE meta gagal: '+err); });
}
function edeFillViews(){
  var m=EDE_META; if(!m) return;
  var tid=+document.getElementById('edeType').value;
  var vs=(m.views||[]).filter(function(v){return +v[2]===tid;});
  document.getElementById('edeView').innerHTML=vs.map(function(v){return '<option value="'+v[0]+'">'+_edeEsc(v[1])+'</option>';}).join('')||'<option value="">(tidak ada view)</option>';
}
function edeGo(){
  var tid=document.getElementById('edeType').value;
  var vsel=document.getElementById('edeView');
  var vid=vsel.value;
  var vname=vsel.options[vsel.selectedIndex]?vsel.options[vsel.selectedIndex].text:'';
  document.getElementById('edeDlg').style.display='none';
  if(!vid){ toastMsg('Pilih EDE view dulu'); return; }
  openGrid('ede','type='+tid+'&view='+vid,'EDE — '+vname,'workspace');
}
// ---- Actions submenu: daftar PERSIS dari SPI UI original (RDP capture, unit 076 LNG) ----
var SPI_ACTIONS = {
  junction_box: ['Connection...','Enhanced Report Layouts...','I/O Assignment...','Cross Wiring...','Rename Device Cables...','---','Apply Naming Conventions to Selected Items','Apply Naming Conventions to Selected Items and Sub-Items','Open Archived Enhanced Reports...','Batch Symbol Association...','Patch Wiring...'],
  loop: ['Enhanced Report Layouts...','Loop Drawing List...','Clear Temporary Data','Define Filter for Entity...','Rename Loop...','Loop Note...','Clear Generation Method','Associate External CAD Drawing...','Associate Loop Block...','Open Archived Enhanced Reports...','Compare with AsBuilt (disabled)','Delete Generation History Records...','Assign External Macro Source...','Change Block Association Method','Update Block Assignments...','Copy Blocks to Tags of Other Loops...','Dissociate External CAD Drawing','---','SmartPlant Publish...'],
  instrument_tag: ['Enhanced Report Layouts...','I/O Assignment...','Generate a Specification... (disabled)','Generate a Process Data Sheet...','Create Control System Tag... (disabled)','Create Device Panel and Cable... (disabled)','Device Panel Connection...','Associate Instrument Blocks... (disabled)','Change Block Association Method (disabled)','Update Block Assignments... (disabled)','Multi-Input Device Tag Association... (disabled)','Batch Symbol Association...','Open Specification','Open Process Data','Open Calculation','Open Calibration','Move Tag Numbers','Associate Categories','Apply All Profile Options','Associate Documents'],
  cable: ['Connection...','Enhanced Report Layouts...','Cable Routing','Copy Cable Routing','Append Cable Routing','Destination...','Open Archived Enhanced Reports...','---','Associate Panels...','Apply Reference Cable... (disabled)','Apply Cable Structure...'],
  spec_form: []
};
var KIND_ACTION_MAP = {
  panels_jb:'junction_box', panels_mr:'junction_box', panels_cab:'junction_box', panels_dp:'junction_box', panels_dcs:'junction_box', panels_cat:'junction_box',
  loops:'loop',
  tags:'instrument_tag', tag_children:'instrument_tag', hookup_tags:'instrument_tag',
  cable_types:'cable', cables_unit:'cable',
  spec_forms:'spec_form', spec_plant:'spec_form'
};
function ctxShowSub(key){
  var t=ctxTarget(); if(!t) return;
  var pr=ctxProfile(t.kind, t.leaf), list=null;
  if(key==='n'){ list=pr.n||null; }
  else if(key==='r'){ list=pr.r||null; }
  else if(key==='a'){ list=pr.a ? SPI_ACTIONS[pr.a] : null; }
  if(!list || !list.length){ hideCtx(); return; }
  var f=document.getElementById('ctxActions');
  if(!f){ f=document.createElement('div'); f.id='ctxActions'; document.body.appendChild(f); }
  var h='';
  for(var i=0;i<list.length;i++){ var a=list[i];
    if(a==='---'){ h+='<div class="sep"></div>'; }
    else if(/\\(disabled\\)$/.test(a)){ h+='<span class="dis">'+a.replace(/ \\(disabled\\)$/,'')+'</span>'; }
    else { h+='<button data-name="'+a.replace(/"/g,'&quot;')+'" onclick="ctxRun(this,\\''+key+'\\')">'+a+'</button>'; }
  }
  f.innerHTML=h; f.style.display='block';
  var m=document.getElementById('ctxMenu'); var mr=m.getBoundingClientRect();
  var fw=f.offsetWidth, fh=f.offsetHeight;
  var x=mr.right-2; if(x+fw>window.innerWidth-4) x=Math.max(2,mr.left-fw+2);
  var y=Math.min(mr.top, window.innerHeight-fh-4);
  f.style.left=Math.max(2,x)+'px'; f.style.top=Math.max(2,y)+'px';
}
function reportScopeFromCtx(t, kind){
  var k=t.kind||'', n=t.name||'', m=n.match(/\\b(\\d{3,4})\\b/), f;
  var u=(m ? m[1] : '') || window.SPI_ACTIVE_UNIT || '';
  // Report dari Tree Plant/Area: scope ORF default (project gate di generator).
  // Report dari Tree Unit: unit number dari nama node, fallback active unit.
  // Report dari Tree Loop: Instrument Index tetap per UNIT AKTIF, bukan per loop.
  if(SPI_REPORTS[kind]){
    if(k==='plant'||k==='area'||k==='units_area') return {filters:[],mode:'all'};
    if(k==='unit') return /^\\d{3,4}$/.test(u) ? {filters:[{f:'unit_num',op:'eq',v:[u]}],mode:'all'} : {filters:[],mode:'all'};
    if(k.indexOf('loop')>=0 && kind==='instrument_index' && /^\\d{3,4}$/.test(window.SPI_ACTIVE_UNIT||''))
      return {filters:[{f:'unit_num',op:'eq',v:[SPI_ACTIVE_UNIT]}],mode:'all'};
  }
  if(k.indexOf('tag')>=0 || k.indexOf('instrument')>=0 || PROPS_KIND_MAP[k]==='tag')
    f='tag_id';
  else if(k.indexOf('loop')>=0) f='loop_id';
  else if(k.indexOf('drawing')>=0 || k.indexOf('dwg')>=0) f='dwg_type_id';
  else if(m) f='unit_num';
  if(!f) return {filters:[],mode:'all'};
  var v=(f==='unit_num' && m) ? m[1] : n;
  return {filters:[{f:f,op:'eq',v:[v]}],mode:'all'};
}
function openNewItemDialog(itemLabel, t){
  var cleanLabel = String(itemLabel || 'Item').replace(/\\.\\.\\.$/, '');
  if (/^(Area|Unit)$/i.test(cleanLabel)) { openAdminModal('dom_hierarchy'); return; }
  var slot = document.getElementById('dlgslot');
  if (!slot) return;
  window._newItemLabel = cleanLabel;
  window._newItemUnitId = (window._curUnitId || (t && t.fs) || '');
  slot.innerHTML = '<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">'
    + '<div class="dlg" style="width:430px;max-width:95vw;">'
    + '<div class="dt"><span>New ' + escAdm(cleanLabel) + '</span><span class="x" onclick="closeDlg()">&#10005;</span></div>'
    + '<div style="padding:12px;font-size:11px;">'
    + '<div style="margin-bottom:8px;color:#0A246A;">Parent: <b>' + escAdm((t && (t.name || t.kind)) || 'Active Unit') + '</b></div>'
    + '<label style="display:block;margin-bottom:6px;">Name / Number:<input id="new-item-name" style="width:100%;padding:3px;border:1px solid #999;box-sizing:border-box;" autofocus></label>'
    + '<label style="display:block;margin-bottom:8px;">Service / Description:<input id="new-item-desc" style="width:100%;padding:3px;border:1px solid #999;box-sizing:border-box;"></label>'
    + '<div id="new-item-msg" style="font-size:11px;margin-bottom:6px;display:none;"></div>'
    + '<div style="text-align:right;display:flex;gap:6px;justify-content:flex-end;">'
    + '<button type="button" class="tbtn" onclick="submitNewItemProposal()">Create (Stage)</button>'
    + '<button type="button" class="tbtn" onclick="closeDlg()">Cancel</button>'
    + '</div></div></div></div>';
}
function submitNewItemProposal(){
  var itemLabel = window._newItemLabel || 'Item';
  var unitId = window._newItemUnitId || '';
  var nm = (document.getElementById('new-item-name')||{}).value || '';
  var ds = (document.getElementById('new-item-desc')||{}).value || '';
  var mEl = document.getElementById('new-item-msg');
  if (!nm.trim()) { if (mEl) { mEl.style.display='block'; mEl.style.color='#C00'; mEl.textContent='Name / Number wajib diisi.'; } return; }
  fetch('/api/staging/propose', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      change_type: 'INSERT',
      target_entity: itemLabel,
      target_key_val: nm.trim(),
      diff_summary: 'New ' + itemLabel + ': ' + nm.trim() + (ds ? ' (' + ds.trim() + ')' : '') + (unitId ? ' @ Unit ' + unitId : '')
    })
  }).then(function(r){ return r.json().then(function(d){ return {ok:r.ok,d:d}; }); })
    .then(function(res){
      if (mEl) {
        mEl.style.display='block';
        mEl.style.color = res.ok ? '#080' : '#C00';
        mEl.textContent = res.ok ? ('Staged: ' + nm.trim() + ' (cek Admin > Staging Proposals)') : ((res.d && res.d.error) || 'Staging gagal (butuh hak Admin).');
      }
      if (res.ok) setTimeout(closeDlg, 900);
    }).catch(function(e){ if (mEl) { mEl.style.display='block'; mEl.style.color='#C00'; mEl.textContent='Error: '+e.message; } });
}
function ctxRun(btn,key){
  var name=btn.getAttribute('data-name') || '';
  var t=ctxTarget()||{kind:'',id:0,name:'',fk:'',fs:0};
  hideCtx();
  if(key==='n'){ openNewItemDialog(name, t); return; }
  if(key==='r'){
    var kind=_kindForLabelJS(name);
    if(!kind){ toastMsg('Report belum tersedia: '+name); return; }
    openReportTab(kind, reportScopeFromCtx(t, kind), SPI_REPORTS[kind].label+' — '+t.name);
    return;
  }
  if(key==='a'){
    var pk = PROPS_KIND_MAP[t.kind] || (t.kind && t.kind.indexOf('loop')>=0 ? 'loop' : (t.kind && t.kind.indexOf('cable')>=0 ? 'cable' : (t.kind && t.kind.indexOf('panel')>=0 ? 'panel' : 'tag')));
    if(/Open Specification/i.test(name)){ openGrid('spec_plant', t.id ? 'tag_id='+t.id : '', 'Specification: '+t.name); }
    else if(/Open Process Data/i.test(name)){ openGrid('process_plant', t.id ? 'tag_id='+t.id : '', 'Process Data: '+t.name); }
    else if(/Generate a Process Data Sheet/i.test(name)){ openReportTab('process_data', reportScopeFromCtx(t, 'process_data'), 'Process Data — '+t.name); }
    else if(/Open Calculation/i.test(name)){ openGrid('calc_plant', t.id ? 'tag_id='+t.id : '', 'Calculation: '+t.name); }
    else if(/Open Calibration/i.test(name)){ openGrid('calib_plant', '', 'Calibration: '+t.name); }
    else if(/Loop Drawing List|Enhanced Report Layouts|Open Archived Enhanced Reports/i.test(name)){ openGrid('drawings_plant', (t.kind && t.kind.indexOf('loop')>=0 && t.id) ? 'loop_id='+t.id : '', name.replace(/\\.\\.\\.$/,'')+': '+t.name); }
    else if(/Connection|I\\/O Assignment|Cross Wiring|Patch Wiring|Cable Routing|Destination|Associate Panels/i.test(name)){ openGrid('cables_unit', '', name.replace(/\\.\\.\\.$/,'')+': '+t.name); }
    else if(/Define Filter/i.test(name)){ openFilterModal(t.fk || t.kind, t.name, t.fs || t.id); }
    else if(/Associate Documents|Associate External CAD|Associate Loop Block/i.test(name)){ openWorkspaceTab('docs_'+t.id, 'Docs: '+t.name, '/grid?kind=tag_documents'+(t.id?'&tag_id='+t.id:''), 'k_doc', true); }
    else if(/Rename Loop|Loop Note|Move Tag|Associate Categories|Apply All Profile|Device Panel Connection|Batch Symbol/i.test(name)){ openPropsItem(pk, t.id); }
    else if(/SmartPlant Publish/i.test(name)){ openAdminModal('staging_pending'); }
    else { openPropsItem(pk, t.id); }
    return;
  }
  toastMsg('Report: '+name);
}
function _kindForLabelJS(label){
  var keys=Object.keys(SPI_REPORTS||{}), i;
  for(i=0;i<keys.length;i++) if(SPI_REPORTS[keys[i]].label===label) return keys[i];
  return null;
}
function ctxDuplicate(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  toastMsg('Duplicate '+t.name+' — butuh konfirmasi & endpoint DB (produksi)');
}
function ctxDelete(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  if(confirm('Hapus item "'+t.name+'"? Tindakan produksi — perlu endpoint & izin.')){ toastMsg('Delete '+t.name+' — menunggu endpoint DB'); }
}
function ctxFav(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  try{
    var k='webspi_fav', arr=JSON.parse(localStorage.getItem(k)||'[]');
    var e={kind:t.kind,id:t.id,name:t.name};
    for(var i=0;i<arr.length;i++){ if(arr[i].kind===e.kind && String(arr[i].id)===String(e.id)){ toastMsg('Sudah ada di Favorites'); return; } }
    arr.push(e); localStorage.setItem(k,JSON.stringify(arr));
    toastMsg('Ditambahkan ke Favorites: '+t.name);
  }catch(err){ toastMsg('Favorites gagal: '+err); }
}
function ctxCustomView(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  try{
    var k='webspi_custom_view', arr=JSON.parse(localStorage.getItem(k)||'[]');
    var e={kind:t.kind,id:t.id,name:t.name};
    for(var i=0;i<arr.length;i++){ if(arr[i].kind===e.kind && String(arr[i].id)===String(e.id)){ toastMsg('Sudah ada di Custom View'); return; } }
    arr.push(e); localStorage.setItem(k,JSON.stringify(arr));
    toastMsg('Ditambahkan ke Custom View: '+t.name);
  }catch(err){ toastMsg('Custom View gagal: '+err); }
}
function ctxSortToggle(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  var li=ctxEl ? ctxEl.closest('li') : null; var ul=li ? li.parentElement : null;
  if(!ul){ toastMsg('Tidak ada subtree untuk diurutkan'); return; }
  var items=[].slice.call(ul.children).filter(function(x){return x.querySelector && x.querySelector('.node');});
  var asc=(ul.getAttribute('data-sort')!=='asc'); ul.setAttribute('data-sort',asc?'asc':'desc');
  items.sort(function(a,b){
    var na=(a.querySelector('.node').getAttribute('data-name')||'').toLowerCase();
    var nb=(b.querySelector('.node').getAttribute('data-name')||'').toLowerCase();
    return asc ? na.localeCompare(nb) : nb.localeCompare(na);
  });
  for(var i=0;i<items.length;i++){ ul.appendChild(items[i]); }
  toastMsg('Diurutkan '+(asc?'A\u2192Z':'Z\u2192A'));
}
</script>
</body></html>"""

GRID_HTML = """<div id="gridctx" data-kind="{{ kind }}" data-unit="{{ unit }}" data-area="{{ area }}"></div>
<div class="gridbar">
  <b>{{ title }}</b>
  <span style="color:#666">{{ count }} row(s)</span>
  <button class="tbtn" onclick="openFilterModal('{{ kind }}', '{{ title }}', '{{ unit or area }}')">Filter&#8230;</button>
  {% for a in applied %}<span style="background:#FFD485;border:1px solid #C28B23;padding:0 4px">
    {{ a[0] }} {{ a[1] }} {{ a[2] }}</span>{% endfor %}
  {% if applied %}<button class="tbtn" onclick="clearActiveFilter()">Clear</button>{% endif %}
  {% if kind == 'calc_plant' %}
  <div class="sep"></div>
  <button class="tbtn" onclick="openGrid('calc_plant','f='+encodeURIComponent('Instrument Type|contains|FLOW'))">Flowmeter</button>
  <button class="tbtn" onclick="openGrid('calc_plant','f='+encodeURIComponent('Instrument Type|contains|TEMP'))">Thermowell</button>
  <button class="tbtn" onclick="openGrid('calc_plant','f='+encodeURIComponent('Instrument Type|contains|CONTROL VALVE'))">Contr. Valve</button>
  <button class="tbtn" onclick="openGrid('calc_plant','f='+encodeURIComponent('Instrument Type|contains|RELIEF'))">Relief Valve</button>
  <button class="tbtn" onclick="openGrid('calc_plant')">All</button>
  {% endif %}
  <span style="margin-left:auto;color:#666">double-click a row to open properties</span>
</div>
{% if err %}<div style="background:#FCE8E6;border:1px solid #C5221F;color:#C5221F;padding:4px 8px;margin:4px;">{{ err }}</div>{% endif %}
<div style="overflow:auto;flex:1;height:calc(100% - 32px);">
<table class="g">
  <thead><tr>
    {% for c in cols %}<th onclick="openGrid('{{ kind }}', 'unit={{ unit }}&area={{ area }}&sort={{ c }}', null, currentGridTarget)">{{ c }}</th>{% endfor %}
  </tr></thead>
  <tbody>
    {% for r in rows %}
    <tr data-oid="{{ r[0] }}" data-name="{{ r[1]|string|replace('\"', '&quot;') }}" {% if props %}data-props="{{ props }}" ondblclick="openPropsItem(this.dataset.props, this.dataset.oid)"{% endif %}
        onclick="handleRowClick(this, '{{ kind }}')">
      {% for v in r %}<td>{{ '' if (v is none or v|string == 'NULL' or v|string == 'None') else v }}</td>{% endfor %}
    </tr>
    {% else %}
    <tr><td colspan="{{ cols|length }}" style="text-align:center;color:#666;padding:12px;">No records found.</td></tr>
    {% endfor %}
  </tbody>
</table>
</div>
<div id="grid-detail-drawer" style="display:none;border-top:2px solid #0A246A;background:#F8F9FA;height:180px;flex:0 0 180px;overflow:hidden;flex-direction:column;box-shadow:0 -2px 8px rgba(0,0,0,0.1);">
  <div style="background:#ECE9D8;border-bottom:1px solid #7F9DB9;padding:3px 8px;display:flex;justify-content:space-between;align-items:center;">
    <span id="grid-detail-title" style="font-weight:bold;color:#0A246A;font-size:11px;">Details</span>
    <div style="display:flex;gap:4px;align-items:center;">
      <button class="tbtn" id="grid-detail-tab-btn" style="background:#EBF3FB;border-color:#7F9DB9;font-weight:bold;padding:1px 8px;">📑 Open in Worksheet Tab</button>
      <button class="tbtn" onclick="document.getElementById('grid-detail-drawer').style.display='none'" style="font-weight:bold;padding:0 6px;">✕</button>
    </div>
  </div>
  <div id="grid-detail-content" style="overflow:auto;flex:1;padding:4px 6px;"></div>
</div>"""

# ------------------------------------------------------------ Detailed Win32 SPI Dialog Templates
PROPS_LOOP_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:620px;">
    <div class="dt">
      <span>Loop Number Properties &mdash; {{ f.LOOP_NAME }}</span>
      <span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>
    </div>
    <form method="post" action="/props/loop/{{ oid }}" hx-post="/props/loop/{{ oid }}" hx-target="#dlgslot" data-siblings="{{ f.SIBLINGS }}" data-sibidx="{{ f.SIBIDX }}" style="margin:0;padding:8px;">
      {% if saved %}<div style="background:#E6F4EA;border:1px solid #137333;color:#137333;padding:4px;margin-bottom:6px;font-weight:bold;">Saved.</div>{% endif %}
      {% if err %}<div style="background:#FCE8E6;border:1px solid #C5221F;color:#C5221F;padding:4px;margin-bottom:6px;">{{ err }}</div>{% endif %}
      {% if not admin %}<div style="background:#FFF8E1;border:1px solid #F9A825;color:#E65100;padding:4px;margin-bottom:6px;">Read-only: this login has no write access right.</div>{% endif %}
      
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
        <!-- Left Column -->
        <div style="display:flex;flex-direction:column;gap:5px;">
          <div>
            <label style="display:block;margin-bottom:2px;">Loop number:</label>
            <div style="display:flex;gap:3px;">
              <input name="LOOP_NAME" value="{{ f.LOOP_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              <button type="button" class="ellbtn" onclick="window.__listSel=this.previousElementSibling;openListItems('loops')">...</button>
            </div>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Loop service:</label>
            <input name="LOOP_SERV" value="{{ f.LOOP_SERV }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Old loop number:</label>
            <input name="OLD_LOOP_NAME" value="{{ f.OLD_LOOP_NAME }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Measured variable:</label>
            <select name="LOOP_PROC_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
              <option value="">(None)</option>
              {% for opt in loop_procs %}
                <option value="{{ opt[0] }}" {% if opt[1]==f.LOOP_PROC_NAME or opt[0]|string==f.LOOP_PROC_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
              {% endfor %}
            </select>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Loop type:</label>
            <select name="LOOP_TYPE_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
              <option value="">(None)</option>
              {% for opt in loop_types %}
                <option value="{{ opt[0] }}" {% if opt[1]==f.LOOP_TYPE_NAME or opt[0]|string==f.LOOP_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
              {% endfor %}
            </select>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">P&ID drawing:</label>
            <select name="DWG_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
              <option value="">(None)</option>
              {% for opt in drawings %}
                <option value="{{ opt[0] }}" {% if opt[1]==f.DWG_NAME or opt[0]|string==f.DWG_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
              {% endfor %}
            </select>
          </div>
        </div>

        <!-- Right Column -->
        <div style="display:flex;flex-direction:column;gap:5px;">
          <div>
            <label style="display:block;margin-bottom:2px;">Loop numeric segment:</label>
            <input value="{{ f.LOOP_NUM }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Loop suffix:</label>
            <input value="{{ f.LOOP_SUFF }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Loop function:</label>
            <select name="LOOP_FUNC_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
              <option value="">(None)</option>
              {% for opt in loop_funcs %}
                <option value="{{ opt[0] }}" {% if opt[1]==f.LOOP_FUNC_NAME or opt[0]|string==f.LOOP_FUNC_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
              {% endfor %}
            </select>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Loop criticality:</label>
            <select name="LOOP_CRITICALITY_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
              <option value="">(None)</option>
              {% for opt in loop_criticalities %}
                <option value="{{ opt[0] }}" {% if opt[1]==f.CRITICALITY_NAME or opt[0]|string==f.LOOP_CRITICALITY_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
              {% endfor %}
            </select>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Loop equipment:</label>
            <select name="LOOP_EQUIP_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
              <option value="">(None)</option>
              {% for opt in equipments %}
                <option value="{{ opt[0] }}" {% if opt[1]==f.EQUIP_NAME or opt[0]|string==f.LOOP_EQUIP_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
              {% endfor %}
            </select>
          </div>
          <div style="margin-top:6px;display:flex;flex-direction:column;gap:3px;font-size:11px;">
            <label><input type="checkbox" {% if f.DWG_CMPNT_FLG=='Y' %}checked{% endif %} {% if not admin %}disabled{% endif %}> Apply P&ID drawing to tags</label>
            <label><input type="checkbox" {% if f.SERV_CMPNT_FLG=='Y' %}checked{% endif %} {% if not admin %}disabled{% endif %}> Apply service to tags</label>
            <label><input type="checkbox" {% if f.LOOP_EQUIP_FLG=='Y' %}checked{% endif %} {% if not admin %}disabled{% endif %}> Apply equipment to tags</label>
            <label><input type="checkbox" {% if not admin %}disabled{% endif %}> Update document number</label>
          </div>
        </div>
      </div>

      <!-- Note Area -->
      <div style="margin-top:10px;">
        <label style="display:block;margin-bottom:2px;">Note:</label>
        <textarea name="LOOP_NOTE" style="width:100%;box-sizing:border-box;height:55px;padding:3px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>{{ f.LOOP_NOTE }}</textarea>
      </div>

      <!-- UDF (UDF_LOOP) -->
      {% if f.LOOP_UDFS %}
      <div style="color:#666;margin:8px 0 4px;">Custom fields (UDF_LOOP) &mdash; {{ f.LOOP_UDFS|length }} aktif.</div>
      <div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
        {% for col,val in f.LOOP_UDFS %}
        <span>{{ col }}:</span><input name="UDF__{{ col }}" value="{{ val }}" {% if not admin %}readonly class="ro"{% endif %} style="padding:2px 4px;">
        {% endfor %}
      </div>
      {% endif %}
      <!-- Footer Buttons (Matches step015) -->
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:space-between;align-items:center;">
        <div style="display:flex;gap:4px;">
          {% if admin %}<button type="button" class="tbtn" onclick="submitProps(this,1)" style="font-weight:bold;min-width:65px;">OK</button>
          <button type="button" class="tbtn" onclick="submitProps(this,0)" style="min-width:65px;">Apply</button>{% endif %}
          <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
          <button type="button" class="tbtn" style="min-width:65px;" {% if not admin %}disabled{% endif %}>Delete</button>
          <button type="button" class="tbtn" style="min-width:65px;">Func Req</button>
        </div>
        <div style="display:flex;gap:4px;">
          <button type="button" class="tbtn" style="min-width:60px;" onclick="navSibling(-1)">&lt; Previous</button>
          <button type="button" class="tbtn" style="min-width:60px;" onclick="navSibling(1)">Next &gt;</button>
          <button type="button" class="tbtn" style="min-width:60px;">Help</button>
        </div>
      </div>
    </form>
  </div>
</div>"""

PROPS_TAG_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:720px;">
    <div class="dt">
      <span>Tag Number Properties &mdash; {{ f.CMPNT_NAME }}</span>
      <span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>
    </div>

    <!-- Tab Strips (Matches step081) -->
    <div class="ptab-strip">
      <button type="button" class="ptab-btn active" onclick="switchPropsTab(this, 'ptab-gen')">General</button>
      {% if f.HAS_FB %}<button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-fb')">Fieldbus</button>{% endif %}
      {% if f.HAS_ELECT %}<button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-elect')">Electrical</button>{% endif %}
      {% if f.HAS_POWER %}<button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-pwr')">Power Supply</button>{% endif %}
      {% if f.HAS_TELECOM %}<button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-tc')">Telecom</button>{% endif %}
      {% if f.HAS_HART %}<button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-hart')">HART</button>{% endif %}
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-ctab')">Custom Tables</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-cfld')">Custom Fields</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-sym')">Associate Symbols</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-assoc')">Associations</button>
    </div>

    <form method="post" action="/props/tag/{{ oid }}" hx-post="/props/tag/{{ oid }}" hx-target="#dlgslot" data-siblings="{{ f.SIBLINGS }}" data-sibidx="{{ f.SIBIDX }}" style="margin:0;padding:8px;">
      {% if saved %}<div style="background:#E6F4EA;border:1px solid #137333;color:#137333;padding:4px;margin-bottom:6px;font-weight:bold;">Saved.</div>{% endif %}
      {% if err %}<div style="background:#FCE8E6;border:1px solid #C5221F;color:#C5221F;padding:4px;margin-bottom:6px;">{{ err }}</div>{% endif %}
      {% if not admin %}<div style="background:#FFF8E1;border:1px solid #F9A825;color:#E65100;padding:4px;margin-bottom:6px;">Read-only: this login has no write access right.</div>{% endif %}

      <!-- Tab Pane 1: General (Matches step081) -->
      <div id="ptab-gen" class="ptab-pane active" style="display:block;">
        <!-- Group Box: Loop data -->
        <fieldset style="border:1px solid #ACA899;padding:6px 10px;margin-bottom:8px;">
          <legend style="padding:0 4px;font-weight:bold;">Loop data</legend>
          <div style="display:flex;align-items:center;gap:6px;">
            <label style="width:90px;">Loop number:</label>
            <input value="{{ f.LOOP_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
            <button type="button" class="ellbtn" onclick="{% if f.LOOP_ID %}openLoop({{ f.LOOP_ID }}){% else %}window.__listSel=null;openListItems('loops'){% endif %}">...</button>
            {% if f.LOOP_ID %}<button type="button" class="tbtn" onclick="openLoop({{ f.LOOP_ID }})">Properties...</button>{% endif %}
            <button type="button" class="tbtn" {% if not admin %}disabled{% endif %}>New Loop...</button>
            <button type="button" class="tbtn" {% if not admin %}disabled{% endif %}>Associate...</button>
          </div>
        </fieldset>

        <!-- Group Box: Tag number properties -->
        <fieldset style="border:1px solid #ACA899;padding:8px 10px;">
          <legend style="padding:0 4px;font-weight:bold;">Tag number properties</legend>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
            <!-- Column 1 -->
            <div style="display:flex;flex-direction:column;gap:4px;">
              <div>
                <label style="display:block;margin-bottom:1px;">Tag class:</label>
                <select style="width:100%;font-size:11px;padding:1px 2px;" {% if not admin %}disabled{% endif %}>
                  <option selected>Conventional</option>
                  <option>Foundation Fieldbus</option>
                  <option>Profibus</option>
                  <option>HART</option>
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Number:</label>
                <div style="display:flex;gap:3px;">
                  <input name="CMPNT_NAME" value="{{ f.CMPNT_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
                  <button type="button" class="tbtn" style="padding:1px 5px;">...</button>
                </div>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Service:</label>
                <input name="CMPNT_SERV" value="{{ f.CMPNT_SERV }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Instrument type:</label>
                <select name="CMPNT_TYPE_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in instr_types %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.FUNC_TYPE_NAME or opt[0]|string==f.CMPNT_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Status:</label>
                <div class="selrow">
                  <input value="{{ f.CMPNT_HANDLE_NAME or f.CMPNT_HANDLE_ID }}" readonly class="ro" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;">
                  <button type="button" class="ellbtn" onclick="window.__listSel=null;openListItems('handles')">...</button>
                </div>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Location:</label>
                <select name="CMPNT_LOC_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in locations %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.CMPNT_LOC_NAME or opt[0]|string==f.CMPNT_LOC_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">I/O type:</label>
                <select name="CMPNT_SYS_IO_TYPE_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in io_types %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.CMPNT_SYS_IO_TYPE_NAME or opt[0]|string==f.CMPNT_SYS_IO_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Certification:</label>
                <select name="CMPNT_CERTIF_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in certifications %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.CMPNT_CERTIF_NAME or opt[0]|string==f.CMPNT_CERTIF_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Signal type:</label>
                <select name="SIGNAL_TYPE_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in signal_types %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.SIGNAL_TYPE_NAME or opt[0]|string==f.SIGNAL_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Linear type:</label>
                <select name="LINEAR_TYPE_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in linear_types %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.LINEAR_TYPE_NAME or opt[0]|string==f.LINEAR_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div style="margin-top:4px;">
                <label><input type="checkbox" {% if f.REQUIRES_POWER_SUPPLY=='1' %}checked{% endif %} {% if not admin %}disabled{% endif %}> Requires power supply</label>
              </div>
            </div>

            <!-- Column 2 -->
            <div style="display:flex;flex-direction:column;gap:4px;">
              <div>
                <label style="display:block;margin-bottom:1px;">Old tag number:</label>
                <div style="display:flex;gap:3px;">
                  <input value="{{ f.OLD_CMPNT_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
                  <button type="button" class="tbtn" style="padding:1px 5px;" {% if not admin %}disabled{% endif %}>Note...</button>
                </div>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Internal loop order:</label>
                <input value="{{ f.CMPNT_SEQ }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Equipment:</label>
                <select name="EQUIP_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in equipments %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.EQUIP_NAME or opt[0]|string==f.EQUIP_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Line:</label>
                <select name="LINE_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in lines %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.LINE_NUM or opt[0]|string==f.LINE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">P&ID:</label>
                <select name="DWG_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in drawings %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.DWG_NAME or opt[0]|string==f.DWG_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Manufacturer:</label>
                <select name="CMPNT_MFR_ID" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="">(None)</option>
                  {% for opt in mfrs %}
                    <option value="{{ opt[0] }}" {% if opt[1]==f.CMPNT_MFR_NAME or opt[0]|string==f.CMPNT_MFR_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                  {% endfor %}
                </select>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Model:</label>
                <div style="display:flex;gap:3px;">
                  <input value="{{ f.CMPNT_MOD_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
                  <button type="button" class="tbtn" style="padding:1px 5px;">...</button>
                </div>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Intrinsically safe circuit type:</label>
                <div style="display:flex;gap:3px;">
                  <input value="" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
                  <button type="button" class="tbtn" style="padding:1px 5px;">...</button>
                </div>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">On signal state desc.:</label>
                <input value="{{ f.ON_SIGNAL_STATE_DESC }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              </div>
              <div>
                <label style="display:block;margin-bottom:1px;">Off signal state desc.:</label>
                <input value="{{ f.OFF_SIGNAL_STATE_DESC }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              </div>
              <div style="margin-top:4px;">
                <label><input type="checkbox" {% if not admin %}disabled{% endif %}> Update document numbers</label>
              </div>
            </div>
          </div>
        </fieldset>
      </div>

      <div id="ptab-fb" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">Fieldbus properties (read-only).</div><div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          <span>Fieldbus tag name:</span><input value="{{ f.FB_TAG_NO }}" readonly class="ro" style="padding:2px 4px;">
          <span>Fieldbus device address:</span><input value="{{ f.FB_DEV_ADDRESS }}" readonly class="ro" style="padding:2px 4px;">
          <span>Device identification:</span><input value="{{ f.FB_DEV_ID }}" readonly class="ro" style="padding:2px 4px;">
          <span>Signal type:</span><select disabled style="padding:1px 2px;">{% for opt in signal_types %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.SIGNAL_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Linearity type:</span><select disabled style="padding:1px 2px;">{% for opt in linear_types %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.LINEAR_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Fieldbus device revision:</span><input value="{{ f.FIELDBUS_DEVICE_REV }}" readonly class="ro" style="padding:2px 4px;">
          <span>DC consumption (mA):</span><input value="{{ f.FB_DC_CUR }}" readonly class="ro" style="padding:2px 4px;">
          <span>Capacitance:</span><input value="{{ f.CAPACITANCE }}" readonly class="ro" style="padding:2px 4px;">
          <span>Capacitance UOM:</span><input value="{{ f.CAPACITANCE_UOM }}" readonly class="ro" style="padding:2px 4px;">
          <span>Minimum transmit level (V):</span><input value="{{ f.FB_MIN_TRANSMIT_LEVEL }}" readonly class="ro" style="padding:2px 4px;">
          <span>Operating voltage min (V):</span><input value="{{ f.FB_MIN_VOLT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Operating voltage max (V):</span><input value="{{ f.FB_MAX_VOLT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Backup link master:</span><input type="checkbox" disabled {% if f.BACKUP_LINK_MASTER in ['Y','1',1] %}checked{% endif %}>
          <span>Standard:</span><input value="{{ f.FB_STANDARD }}" readonly class="ro" style="padding:2px 4px;">
          <span>Profibus node:</span><input value="{{ f.CMPNT_PROFIBUS_NODE }}" readonly class="ro" style="padding:2px 4px;">
        </div>
      </div>

      <div id="ptab-elect" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">Electrical properties of signal tags (read-only).</div><div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          <span>Source electrical equipment:</span><input value="{{ f.ELECT_EQUIP_NAME }}" readonly class="ro" style="padding:2px 4px;">
          <span>Associated main equipment:</span><input value="{{ f.ELECT_LOAD_NAME }}" readonly class="ro" style="padding:2px 4px;">
          <span>Schematic:</span><input value="{{ f.SCHEMATIC_NAME }}" readonly class="ro" style="padding:2px 4px;">
          <span>Typical schematic:</span><input value="{{ f.TYPICAL_SCHEMATIC }}" readonly class="ro" style="padding:2px 4px;">
          <span>Circuit:</span><input value="{{ f.CIRCUIT }}" readonly class="ro" style="padding:2px 4px;">
        </div>
      </div>

      <div id="ptab-pwr" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          <span>Requires power supply:</span><input type="checkbox" disabled {% if f.REQUIRES_POWER_SUPPLY in ['Y','1',1] %}checked{% endif %}>
          <span>Criticality:</span><select disabled style="padding:1px 2px;">{% for opt in tag_criticalities %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.CMPNT_CRITICAL_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Rated voltage:</span><select disabled style="padding:1px 2px;">{% for opt in rated_voltages %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.RATED_VOLTAGE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Power supply type (AC/DC):</span><input value="{{ f.POWER_SUPPLY_TYPE_FLAG }}" readonly class="ro" style="padding:2px 4px;">
          <span>Frequency:</span><select disabled style="padding:1px 2px;">{% for opt in frequencies %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.FREQUENCY_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Number of phases:</span><select disabled style="padding:1px 2px;">{% for opt in num_phases %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.NUMBER_OF_PHASES_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Power factor full load:</span><input value="{{ f.POWER_FACTOR_FULL_LOAD }}" readonly class="ro" style="padding:2px 4px;">
          <span>Rated active load (kW):</span><input value="{{ f.RATED_ACTIVE_LOAD }}" readonly class="ro" style="padding:2px 4px;">
          <span>Full load current (A):</span><input value="{{ f.FULL_LOAD_CURRENT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Starting current (A):</span><input value="{{ f.STARTING_CURRENT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Rated reactive load (kVAr):</span><input value="{{ f.RATED_REACTIVE_LOAD }}" readonly class="ro" style="padding:2px 4px;">
          <span>Rated apparent load (kVA):</span><input value="{{ f.RATED_APPARENT_LOAD }}" readonly class="ro" style="padding:2px 4px;">
          <span>Operating mode:</span><select disabled style="padding:1px 2px;">{% for opt in operating_modes %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.OPERATING_MODE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Coincidence factor X:</span><input value="{{ f.XCOINCIDENCEFACTOR }}" readonly class="ro" style="padding:2px 4px;">
          <span>Coincidence factor Y:</span><input value="{{ f.YCOINCIDENCEFACTOR }}" readonly class="ro" style="padding:2px 4px;">
          <span>Coincidence factor Z:</span><input value="{{ f.ZCOINCIDENCEFACTOR }}" readonly class="ro" style="padding:2px 4px;">
          <span>Coincidence factor ZZ:</span><input value="{{ f.ZZCOINCIDENCEFACTOR }}" readonly class="ro" style="padding:2px 4px;">
          <span>Power distribution board:</span><input value="{{ f.POWER_DISTRIBUTION_BOARD }}" readonly class="ro" style="padding:2px 4px;">
          <span>Cell:</span><input value="{{ f.CELL }}" readonly class="ro" style="padding:2px 4px;">
          <span>Circuit:</span><input value="{{ f.CIRCUIT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Phase 1:</span><input value="{{ f.PHASE1 }}" readonly class="ro" style="padding:2px 4px;">
          <span>Phase 2:</span><input value="{{ f.PHASE2 }}" readonly class="ro" style="padding:2px 4px;">
          <span>Phase 3:</span><input value="{{ f.PHASE3 }}" readonly class="ro" style="padding:2px 4px;">
        </div>
      </div>

      <div id="ptab-tc" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">Telecom properties (read-only).</div><div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          <span>Line number:</span><select disabled style="padding:1px 2px;">{% for opt in telecom_lines %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.TC_LINE_NUMBER_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Field equipment:</span><input value="{{ f.TC_FIELD_EQUIPMENT_ID }}" readonly class="ro" style="padding:2px 4px;">
          <span>Signal level:</span><select disabled style="padding:1px 2px;">{% for opt in telecom_signals %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.TC_SIGNAL_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Location layout:</span><input value="{{ f.TC_LOCATION_LAYOUT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Fire area:</span><input value="{{ f.TC_FIRE_AREA }}" readonly class="ro" style="padding:2px 4px;">
          <span>Load (watt):</span><input value="{{ f.LOAD_WATT }}" readonly class="ro" style="padding:2px 4px;">
        </div>
      </div>

      <div id="ptab-hart" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">HART instrument properties (read-only).</div><div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          <span>Analog signal parameter:</span><select disabled style="padding:1px 2px;">{% for opt in hart_signals %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.HART_SIGNAL_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Signal type:</span><select disabled style="padding:1px 2px;">{% for opt in signal_types %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.SIGNAL_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>Linearity type:</span><select disabled style="padding:1px 2px;">{% for opt in linear_types %}<option value="{{ opt[0] }}" {% if opt[0]|string==f.LINEAR_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>{% endfor %}</select>
          <span>DC consumption (mA):</span><input value="{{ f.FB_DC_CUR }}" readonly class="ro" style="padding:2px 4px;">
          <span>Capacitance:</span><input value="{{ f.CAPACITANCE }}" readonly class="ro" style="padding:2px 4px;">
          <span>Minimum transmit level (V):</span><input value="{{ f.FB_MIN_TRANSMIT_LEVEL }}" readonly class="ro" style="padding:2px 4px;">
          <span>Operating voltage min (V):</span><input value="{{ f.FB_MIN_VOLT }}" readonly class="ro" style="padding:2px 4px;">
          <span>Operating voltage max (V):</span><input value="{{ f.FB_MAX_VOLT }}" readonly class="ro" style="padding:2px 4px;">
        </div>
      </div>

      <div id="ptab-ctab" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">Custom tables (UDT support 1&ndash;16) &mdash; {{ f.UDTS|length }} aktif.</div>
        <div style="display:grid;grid-template-columns:220px 1fr;gap:5px;align-items:center;">
          {% for idx,name,cid,opts in f.UDTS %}
          <span>UDT support {{ idx }} ({{ name }}):</span>
          <select name="UDT_SUPPORT_ID{{ idx }}" {% if not admin %}disabled{% endif %} style="padding:2px 4px;">
            <option value="0">(None)</option>
            {% for oid2,nm in opts %}<option value="{{ oid2 }}" {% if oid2|string==cid|string %}selected{% endif %}>{{ nm }}</option>{% endfor %}
          </select>
          {% endfor %}
          {% if not f.UDTS %}<span style="color:#666;">Tidak ada UDT aktif pada tag ini.</span>{% endif %}
        </div>
      </div>

      <div id="ptab-cfld" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">Custom fields (UDF_COMPONENT) &mdash; {{ f.UDFS|length }} aktif.</div>
        <div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          {% for col,val in f.UDFS %}
          <span>{{ col }}:</span><input name="UDF__{{ col }}" value="{{ val }}" {% if not admin %}readonly class="ro"{% endif %} style="padding:2px 4px;">
          {% endfor %}
          {% if not f.UDFS %}<span style="color:#666;">Tidak ada UDF terisi.</span>{% endif %}
        </div>
      </div>

      <div id="ptab-sym" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;">No symbol association data available.</div>
      </div>

      <div id="ptab-assoc" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;margin-bottom:6px;">Wiring associations. Detail kabel/panel: buka Properties item terkait.</div><div style="display:grid;grid-template-columns:180px 1fr;gap:5px;align-items:center;">
          <span>Panel:</span><input value="{{ f.PANEL_NAME }}" readonly class="ro" style="padding:2px 4px;">
          <span>Terminal strip:</span><input value="{{ f.STRIP_NAME }}" readonly class="ro" style="padding:2px 4px;">
        </div>
      </div>

      <!-- Footer Buttons (Matches step081) -->
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:space-between;align-items:center;">
        <div style="display:flex;gap:4px;">
          {% if admin %}<button type="button" class="tbtn" onclick="submitProps(this,1)" style="font-weight:bold;min-width:65px;">OK</button>{% endif %}
          <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
          {% if admin %}<button type="button" class="tbtn" onclick="submitProps(this,0)" style="min-width:65px;">Apply</button>{% endif %}
          <button type="button" class="tbtn" style="min-width:65px;" {% if not admin %}disabled{% endif %}>New</button>
          <button type="button" class="tbtn" style="min-width:65px;" {% if not admin %}disabled{% endif %}>Delete</button>
        </div>
        <div style="display:flex;gap:4px;">
          <button type="button" class="tbtn" style="min-width:60px;" onclick="navSibling(-1)">&lt; Previous</button>
          <button type="button" class="tbtn" style="min-width:60px;" onclick="navSibling(1)">Next &gt;</button>
          <button type="button" class="tbtn" style="min-width:60px;">Help</button>
        </div>
      </div>
    </form>
  </div>
</div>"""

PROPS_CSTAG_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:620px;">
    <div class="dt">
      <span>Control System Tag Properties &mdash; {{ f.CS_TAG_NAME }}</span>
      <span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span>
    </div>

    <!-- Tabs (Matches step030) -->
    <div class="ptab-strip">
      <button type="button" class="ptab-btn active" onclick="switchPropsTab(this, 'cstab-gen')">General</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'cstab-rng')">Alarm and Range</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'cstab-cond')">Conditioning</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'cstab-dcs')">DCS Block</button>
    </div>

    <form method="post" action="/props/cstag/{{ oid }}" hx-post="/props/cstag/{{ oid }}" hx-target="#dlgslot" style="margin:0;padding:8px;">
      {% if saved %}<div style="background:#E6F4EA;border:1px solid #137333;color:#137333;padding:4px;margin-bottom:6px;font-weight:bold;">Saved.</div>{% endif %}
      {% if err %}<div style="background:#FCE8E6;border:1px solid #C5221F;color:#C5221F;padding:4px;margin-bottom:6px;">{{ err }}</div>{% endif %}
      {% if not admin %}<div style="background:#FFF8E1;border:1px solid #F9A825;color:#E65100;padding:4px;margin-bottom:6px;">Read-only: this login has no write access right.</div>{% endif %}

      <!-- Tab 1: General (Matches step030) -->
      <div id="cstab-gen" class="ptab-pane active" style="display:block;">
        <div style="display:flex;flex-direction:column;gap:6px;">
          <div>
            <label style="display:block;margin-bottom:2px;">Control system tag:</label>
            <div style="display:flex;gap:4px;">
              <input value="{{ f.CS_TAG_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              <button type="button" class="tbtn">&lt; Previous</button>
              <button type="button" class="tbtn">Next &gt;</button>
            </div>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Description:</label>
            <input name="CS_TAG_DESCRIPTION" value="{{ f.CS_TAG_DESCRIPTION }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Description 2:</label>
            <input name="CS_TAG_DESCRIPTION2" value="{{ f.CS_TAG_DESCRIPTION2 }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div>
              <label style="display:block;margin-bottom:2px;">Tag class:</label>
              <select style="width:100%;font-size:11px;padding:1px 2px;" {% if not admin %}disabled{% endif %}>
                <option selected>Conventional</option>
                <option>Foundation Fieldbus</option>
                <option>HART</option>
              </select>
            </div>
            <div>
              <label style="display:block;margin-bottom:2px;">Controller:</label>
              <input value="{{ f.CONTROLLER_NAME }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
            </div>
          </div>
          <div>
            <label style="display:block;margin-bottom:2px;">Instrument:</label>
            <div style="display:flex;gap:4px;">
              <input value="{{ f.CMPNT_NAME }}" style="flex:1;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
              {% if f.CMPNT_ID %}<button type="button" class="tbtn" onclick="openTag({{ f.CMPNT_ID }})">Tag Props...</button>{% endif %}
            </div>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;">
            <div>
              <label style="display:block;margin-bottom:2px;">Card I/O Type:</label>
              <select name="CMPNT_SYS_IO_TYPE_ID" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                <option value="">(None)</option>
                {% for opt in io_types %}
                  <option value="{{ opt[0] }}" {% if opt[1]==f.CMPNT_SYS_IO_TYPE_NAME or opt[0]|string==f.CMPNT_SYS_IO_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
                {% endfor %}
              </select>
            </div>
            <div>
              <label style="display:block;margin-bottom:2px;">Slot:</label>
              <input value="1" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
            </div>
            <div>
              <label style="display:block;margin-bottom:2px;">Channel:</label>
              <input name="CHANNEL_ID" value="{{ f.CHANNEL_ID }}" style="width:100%;box-sizing:border-box;padding:2px 4px;font-size:11px;font-family:Tahoma;" {% if not admin %}readonly class="ro"{% endif %}>
            </div>
          </div>
        </div>
      </div>

      <!-- Tab 2: Alarm and Range -->
      <div id="cstab-rng" class="ptab-pane" style="display:none;min-height:180px;">
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
          <div>
            <div style="font-weight:bold;margin-bottom:6px;">Process Alarms:</div>
            <div style="display:grid;grid-template-columns:100px 1fr;gap:4px;align-items:center;">
              <span>High-High:</span><input name="ALARM_HIGH_HIGH" value="{{ f.ALARM_HIGH_HIGH }}" style="padding:1px 3px;" {% if not admin %}readonly class="ro"{% endif %}>
              <span>High:</span><input name="ALARM_HIGH" value="{{ f.ALARM_HIGH }}" style="padding:1px 3px;" {% if not admin %}readonly class="ro"{% endif %}>
              <span>Low:</span><input name="ALARM_LOW" value="{{ f.ALARM_LOW }}" style="padding:1px 3px;" {% if not admin %}readonly class="ro"{% endif %}>
              <span>Low-Low:</span><input name="ALARM_LOW_LOW" value="{{ f.ALARM_LOW_LOW }}" style="padding:1px 3px;" {% if not admin %}readonly class="ro"{% endif %}>
            </div>
          </div>
          <div>
            <div style="font-weight:bold;margin-bottom:6px;">DCS Calib Range:</div>
            <div style="display:grid;grid-template-columns:100px 1fr;gap:4px;align-items:center;">
              <span>Min Range:</span><input name="DCS_CALIB_RANGE_MIN" value="{{ f.DCS_CALIB_RANGE_MIN }}" style="padding:1px 3px;" {% if not admin %}readonly class="ro"{% endif %}>
              <span>Max Range:</span><input name="DCS_CALIB_RANGE_MAX" value="{{ f.DCS_CALIB_RANGE_MAX }}" style="padding:1px 3px;" {% if not admin %}readonly class="ro"{% endif %}>
              <span>UOM:</span>
              <select name="DCS_CALIB_RANGE_UOM" style="padding:1px 3px;font-size:11px;" {% if not admin %}disabled{% endif %}>
                <option value="">(None)</option>
                {% for u in ['', 'barg', 'bar', 'deg C', 'm3/h', 'kg/h', '%', 'mm', 'kPa', 'mA', 'V', 'rpm', 'A'] %}
                  {% if u %}
                    <option value="{{ u }}" {% if f.DCS_CALIB_RANGE_UOM==u %}selected{% endif %}>{{ u }}</option>
                  {% endif %}
                {% endfor %}
                {% if f.DCS_CALIB_RANGE_UOM and f.DCS_CALIB_RANGE_UOM not in ['barg', 'bar', 'deg C', 'm3/h', 'kg/h', '%', 'mm', 'kPa', 'mA', 'V', 'rpm', 'A'] %}
                  <option value="{{ f.DCS_CALIB_RANGE_UOM }}" selected>{{ f.DCS_CALIB_RANGE_UOM }}</option>
                {% endif %}
              </select>
            </div>
          </div>
        </div>
      </div>

      <!-- Tab 3: Conditioning -->
      <div id="cstab-cond" class="ptab-pane" style="display:none;min-height:180px;">
        <div style="display:grid;grid-template-columns:120px 1fr;gap:6px;align-items:center;">
          <span>Filtering Time (s):</span><input value="0.5" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Square Root:</span><label><input type="checkbox" checked {% if not admin %}disabled{% endif %}> Enabled (Differential Pressure)</label>
          <span>Deadband (%):</span><input value="0.25" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
        </div>
      </div>

      <!-- Tab 4: DCS Block -->
      <div id="cstab-dcs" class="ptab-pane" style="display:none;min-height:180px;">
        <div style="display:grid;grid-template-columns:140px 1fr;gap:6px;align-items:center;">
          <span>Function Block Type:</span>
          <select name="DCS_FUNC_BLOCK_TYPE_ID" style="padding:2px 4px;font-size:11px;" {% if not admin %}disabled{% endif %}>
            <option value="">(None)</option>
            {% for opt in fb_types %}
              <option value="{{ opt[0] }}" {% if opt[1]==f.DCS_FUNC_BLOCK_TYPE_NAME or opt[0]|string==f.DCS_FUNC_BLOCK_TYPE_ID|string %}selected{% endif %}>{{ opt[1] }}</option>
            {% endfor %}
          </select>
          <span>Control Strategy DWG:</span><input value="{{ f.CONTROL_STRATEGY_DWG_NO }}" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Scan Rate:</span><input value="100 ms" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
        </div>
      </div>

      <!-- Footer Buttons (Matches step030) -->
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        {% if admin %}<button type="submit" class="tbtn" style="font-weight:bold;min-width:65px;">OK</button>{% endif %}
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </form>
  </div>
</div>"""

PROPS_PANEL_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:720px;max-width:96vw;">
    <div class="dt"><span>Panel Properties — {{ f.PANEL_NAME | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;">
      <div style="display:flex;gap:2px;border-bottom:1px solid #ACA899;margin-bottom:8px;font-size:11px;">
        <span style="padding:3px 10px;background:#ECE9D8;border:1px solid #ACA899;border-bottom:none;font-weight:bold;">General</span>
        {% for t in ['Power Supply','Custom Tables','Custom Fields','Associations'] %}<span style="padding:3px 10px;color:#999;border:1px solid #D5D2C4;border-bottom:none;background:#E4E1D2;">{{ t }}</span>{% endfor %}
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;font-size:12px;">
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Panel name:</label>
            <input type="text" value="{{ f.PANEL_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in panel_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.PANEL_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Manufacturer:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in panel_mfrs %}<option value="{{ opt[0] }}" {% if opt[0]==f.PANEL_MFR_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Model:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in panel_mods %}<option value="{{ opt[0] }}" {% if opt[0]==f.PANEL_MOD_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Location:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in panel_locs %}<option value="{{ opt[0] }}" {% if opt[0]==f.PANEL_LOC_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Area classification:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in area_classes %}<option value="{{ opt[0] }}" {% if opt[0]==f.AREA_CLASS_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
        </div>
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Dimensions:</label>
            <input type="text" value="{{ f.DIMENSIONS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Mounting:</label>
            <input type="text" value="{{ f.MOUNTING1 | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Backplane:</label>
            <input type="text" value="{{ f.BACKPLANE1 | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Max voltage:</label>
            <input type="text" value="{{ f.MAX_VOLT | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Max current:</label>
            <input type="text" value="{{ f.MAX_CURRENT | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Max power:</label>
            <input type="text" value="{{ f.MAX_POWER | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <label style="display:inline-flex;align-items:center;gap:4px;margin-top:4px;"><input type="checkbox" disabled {% if f.REQUIRES_POWER_SUPPLY in ['Y','1',1] %}checked{% endif %}> Requires power supply</label>
        </div>
      </div>
      <div style="margin-top:8px;"><label style="display:block;margin-bottom:2px;font-size:12px;">Note:</label>
        <textarea readonly class="ro" rows="2" style="width:100%;font-size:12px;padding:2px;">{{ f.PANEL_NOTE | clean }}</textarea></div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_CABLE_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:760px;max-width:96vw;">
    <div class="dt"><span>Cable Properties — {{ f.CABLE_NUM | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="margin-bottom:6px;"><label style="display:block;margin-bottom:2px;">Cable name:</label>
        <input type="text" value="{{ f.CABLE_NUM | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
      <fieldset style="border:1px solid #ACA899;padding:6px 8px;margin:0 0 8px;">
        <legend style="padding:0 4px;font-weight:bold;">Details</legend>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px 16px;">
          <div><label style="display:block;margin-bottom:2px;">Description:</label>
            <input type="text" value="{{ f.CABLE_DESC | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div><label style="display:block;margin-bottom:2px;">Cable class:</label>
            <input type="text" value="{{ f.CABLE_CATEGORY | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div><label style="display:block;margin-bottom:2px;">Type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in cable_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.CABLE_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:block;margin-bottom:2px;">Manufacturer:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in cable_mfrs %}<option value="{{ opt[0] }}" {% if opt[0]==f.CABLE_MFR_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:block;margin-bottom:2px;">Model:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in cable_mods %}<option value="{{ opt[0] }}" {% if opt[0]==f.CABLE_MOD_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:block;margin-bottom:2px;">Color:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in cable_colors %}<option value="{{ opt[0] }}" {% if opt[0]==f.CABLE_COLOR_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:block;margin-bottom:2px;">End 1 location:</label>
            <input type="text" value="{{ f.SIDE_1_DESC | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div><label style="display:block;margin-bottom:2px;">End 2 location:</label>
            <input type="text" value="{{ f.SIDE_2_DESC | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="display:flex;gap:6px;"><div style="flex:1;"><label style="display:block;margin-bottom:2px;">Length:</label>
            <input type="text" value="{{ f.CABLE_LENGTH | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
            <div style="flex:1;"><label style="display:block;margin-bottom:2px;">Unit of measure:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in uoms %}<option value="{{ opt[0] }}" {% if opt[0]==f.LENGTH_UOM_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div></div>
          <div><label style="display:block;margin-bottom:2px;">Pulling area:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in pull_areas %}<option value="{{ opt[0] }}" {% if opt[0]==f.PULL_AREA_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:block;margin-bottom:2px;">Cable harness:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in cable_harness %}<option value="{{ opt[0] }}" {% if opt[0]==f.CABLE_HARNESS_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:inline-flex;align-items:center;gap:4px;margin-top:14px;"><input type="checkbox" disabled {% if f.INTRINSIC in ['Y','1',1] %}checked{% endif %}> Set as intrinsically safe</label></div>
        </div>
      </fieldset>
      <fieldset style="border:1px solid #ACA899;padding:6px 8px;margin:0 0 8px;">
        <legend style="padding:0 4px;font-weight:bold;">Wiring / Terminals</legend>
        <div style="margin-bottom:6px;color:#495057;">{{ term_totals }}</div>
        <table style="width:100%;border-collapse:collapse;font-size:12px;">
          <thead><tr><th style="text-align:left;border-bottom:1px solid #ACA899;padding:2px 6px;">Cable set</th>
            <th style="text-align:right;border-bottom:1px solid #ACA899;padding:2px 6px;">Wires</th>
            <th style="text-align:right;border-bottom:1px solid #ACA899;padding:2px 6px;">Terminals</th>
            <th style="text-align:right;border-bottom:1px solid #ACA899;padding:2px 6px;">Landings</th></tr></thead>
          <tbody>{% for s in term_sets %}<tr>
            <td style="padding:2px 6px;">{{ s[0]|clean }}</td>
            <td style="text-align:right;padding:2px 6px;">{{ s[1] }}</td>
            <td style="text-align:right;padding:2px 6px;">{{ s[2] }}</td>
            <td style="text-align:right;padding:2px 6px;">{{ s[3] }}</td></tr>{% endfor %}</tbody>
        </table>
      </fieldset>
      <fieldset style="border:1px solid #ACA899;padding:6px 8px;margin:0 0 8px;">
        <legend style="padding:0 4px;font-weight:bold;">External Routing Data</legend>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px 16px;">
          <div><label style="display:block;margin-bottom:2px;">Routing length:</label>
            <input type="text" value="{{ f.EXTERNAL_ROUTING_LENGTH | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div><label style="display:block;margin-bottom:2px;">Routing status:</label>
            <input type="text" value="{{ f.ROUTING_STATUS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div><label style="display:block;margin-bottom:2px;">Segregation level:</label>
            <input type="text" value="{{ f.SEGREGATION_LEVEL | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div><label style="display:inline-flex;align-items:center;gap:4px;margin-top:14px;"><input type="checkbox" disabled {% if f.REQUIRED_ROUTING in ['Y','1',1] %}checked{% endif %}> Routing required</label></div>
        </div>
      </fieldset>
      <fieldset style="border:1px solid #ACA899;padding:6px 8px;margin:0 0 8px;">
        <legend style="padding:0 4px;font-weight:bold;">Glands</legend>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px 16px;">
          <div><label style="display:block;margin-bottom:2px;">End 1:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in cable_glands %}<option value="{{ opt[0] }}" {% if opt[0]==f.CABLE_GLAND_SIDE1_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div><label style="display:block;margin-bottom:2px;">End 2:</label>
            <input type="text" value="{{ f.GLAND2_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
        </div>
      </fieldset>
      <div><label style="display:block;margin-bottom:2px;">Note:</label>
        <textarea readonly class="ro" rows="2" style="width:100%;font-size:12px;padding:2px;">{{ f.CABLE_NOTE | clean }}</textarea></div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" disabled>Revisions</button>
        <button type="button" class="tbtn" disabled>Connectors</button>
        <button type="button" class="tbtn" disabled>Note</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_SPEC_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:700px;max-width:96vw;">
    <div class="dt"><span>Specification Form Properties — {{ f.CMPNT_NAME | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="display:flex;gap:2px;border-bottom:1px solid #ACA899;margin-bottom:8px;font-size:11px;">
        <span style="padding:3px 10px;background:#ECE9D8;border:1px solid #ACA899;border-bottom:none;font-weight:bold;">General</span>
        {% for t in ['Specification','Custom Fields','Associations'] %}<span style="padding:3px 10px;color:#999;border:1px solid #D5D2C4;border-bottom:none;background:#E4E1D2;">{{ t }}</span>{% endfor %}
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;">
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Tag number:</label>
            <input type="text" value="{{ f.CMPNT_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Loop number:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in loops %}<option value="{{ opt[0] }}" {% if opt[0]==f.LOOP_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Instrument type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in itypes %}<option value="{{ opt[0] }}" {% if opt[0]==f.FUNC_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Service:</label>
            <input type="text" value="{{ f.CMPNT_SERV | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
        </div>
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Location:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in locs %}<option value="{{ opt[0] }}" {% if opt[0]==f.CMPNT_LOC_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">I/O type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in io_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.CMPNT_SYS_IO_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Manufacturer:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in mfrs %}<option value="{{ opt[0] }}" {% if opt[0]==f.CMPNT_MFR_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Model:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in models %}<option value="{{ opt[0] }}" {% if opt[0]==f.CMPNT_MOD_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
        </div>
      </div>
      <div style="margin-top:8px;"><label style="display:block;margin-bottom:2px;">Note:</label>
        <textarea readonly class="ro" rows="2" style="width:100%;padding:2px;">{{ f.CMPNT_NOTE | clean }}</textarea></div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_DRAWING_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:720px;max-width:96vw;">
    <div class="dt"><span>Drawing Properties — {{ f.DWG_NAME | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="display:flex;gap:2px;border-bottom:1px solid #ACA899;margin-bottom:8px;font-size:11px;">
        <span style="padding:3px 10px;background:#ECE9D8;border:1px solid #ACA899;border-bottom:none;font-weight:bold;">General</span>
        {% for t in ['Revisions','Custom Fields','Associations'] %}<span style="padding:3px 10px;color:#999;border:1px solid #D5D2C4;border-bottom:none;background:#E4E1D2;">{{ t }}</span>{% endfor %}
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;">
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Drawing number:</label>
            <input type="text" value="{{ f.DWG_NUM | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Drawing name:</label>
            <input type="text" value="{{ f.DWG_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in drawing_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.DWG_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Revision:</label>
            <input type="text" value="{{ f.CURR_REV_NUM | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Title 1:</label>
            <input type="text" value="{{ f.DWG_TITLE1 | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Title 2:</label>
            <input type="text" value="{{ f.DWG_TITLE2 | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
        </div>
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Title 3:</label>
            <input type="text" value="{{ f.DWG_TITLE3 | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Description:</label>
            <input type="text" value="{{ f.DWG_DESC | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">File name:</label>
            <input type="text" value="{{ f.BMP_FILE_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">User:</label>
            <input type="text" value="{{ f.USER_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change status:</label>
            <input type="text" value="{{ f.CHG_STATUS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change date:</label>
            <input type="text" value="{{ f.CHG_DATE | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
        </div>
      </div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_HOOKUP_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:720px;max-width:96vw;">
    <div class="dt"><span>Hook-Up Properties — {{ f.HU_NAME | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="display:flex;gap:2px;border-bottom:1px solid #ACA899;margin-bottom:8px;font-size:11px;">
        <span style="padding:3px 10px;background:#ECE9D8;border:1px solid #ACA899;border-bottom:none;font-weight:bold;">General</span>
        {% for t in ['Items','Custom Fields','Associations'] %}<span style="padding:3px 10px;color:#999;border:1px solid #D5D2C4;border-bottom:none;background:#E4E1D2;">{{ t }}</span>{% endfor %}
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;">
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Hook-up name:</label>
            <input type="text" value="{{ f.HU_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in hookup_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.HU_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Drawing:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in drawings %}<option value="{{ opt[0] }}" {% if opt[0]==f.DWG_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Description:</label>
            <input type="text" value="{{ f.HU_DESC | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">File name:</label>
            <input type="text" value="{{ f.HU_FILE_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
        </div>
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Block name:</label>
            <input type="text" value="{{ f.HU_BLOCK_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Total sheets:</label>
            <input type="text" value="{{ f.GEN_TOTAL_SHEETS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">User:</label>
            <input type="text" value="{{ f.USER_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change status:</label>
            <input type="text" value="{{ f.CHG_STATUS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change date:</label>
            <input type="text" value="{{ f.CHG_DATE | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <label style="display:inline-flex;align-items:center;gap:4px;margin-top:4px;"><input type="checkbox" disabled {% if f.NON_TAG_CONNECTED in ['Y','1',1] %}checked{% endif %}> Non-tag connected</label>
        </div>
      </div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_CONTROLLER_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:720px;max-width:96vw;">
    <div class="dt"><span>Controller Properties — {{ f.CONTROLLER_NAME | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="display:flex;gap:2px;border-bottom:1px solid #ACA899;margin-bottom:8px;font-size:11px;">
        <span style="padding:3px 10px;background:#ECE9D8;border:1px solid #ACA899;border-bottom:none;font-weight:bold;">General</span>
        {% for t in ['I/O','Custom Fields','Associations'] %}<span style="padding:3px 10px;color:#999;border:1px solid #D5D2C4;border-bottom:none;background:#E4E1D2;">{{ t }}</span>{% endfor %}
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;">
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Controller name:</label>
            <input type="text" value="{{ f.CONTROLLER_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in controller_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.CONTROLLER_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Description:</label>
            <input type="text" value="{{ f.CONTROLLER_DESC | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Manufacturer ID:</label>
            <input type="text" value="{{ f.CONTROLLER_MFR_ID | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Drawing:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in drawings %}<option value="{{ opt[0] }}" {% if opt[0]==f.DWG_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
        </div>
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">User:</label>
            <input type="text" value="{{ f.USER_NAME | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change status:</label>
            <input type="text" value="{{ f.CHG_STATUS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change date:</label>
            <input type="text" value="{{ f.CHG_DATE | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <label style="display:inline-flex;align-items:center;gap:4px;margin-top:4px;"><input type="checkbox" disabled {% if f.REDUNDANT_FLG in ['Y','1',1] %}checked{% endif %}> Redundant</label>
          <label style="display:inline-flex;align-items:center;gap:4px;margin-top:4px;"><input type="checkbox" disabled {% if f.ENABLE_CASCADE_PORT_FLG in ['Y','1',1] %}checked{% endif %}> Enable cascade port</label>
        </div>
      </div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_LINE_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:720px;max-width:96vw;">
    <div class="dt"><span>Line Properties — {{ f.LINE_NUM | clean }}</span>
      <span class="x" onclick="closeDlg()">✕</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="display:flex;gap:2px;border-bottom:1px solid #ACA899;margin-bottom:8px;font-size:11px;">
        <span style="padding:3px 10px;background:#ECE9D8;border:1px solid #ACA899;border-bottom:none;font-weight:bold;">General</span>
        {% for t in ['Process Data','Custom Fields','Associations'] %}<span style="padding:3px 10px;color:#999;border:1px solid #D5D2C4;border-bottom:none;background:#E4E1D2;">{{ t }}</span>{% endfor %}
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px 16px;">
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Line number:</label>
            <input type="text" value="{{ f.LINE_NUM | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Type:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in line_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.LINE_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Piping class:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in pipe_classes %}<option value="{{ opt[0] }}" {% if opt[0]==f.PIPE_CLASS_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Size:</label>
            <input type="text" value="{{ f.LINE_SIZE | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Schedule:</label>
            <input type="text" value="{{ f.LINE_SCHED | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Wall thickness:</label>
            <input type="text" value="{{ f.WALL_THICK | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Rating:</label>
            <input type="text" value="{{ f.RTG | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Drawing:</label>
            <select disabled style="width:100%;padding:2px;">{% for opt in drawings %}<option value="{{ opt[0] }}" {% if opt[0]==f.DWG_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select></div>
        </div>
        <div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Pipe material:</label>
            <input type="text" value="{{ f.PIPE_MATERIAL | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">ANSI/DIN:</label>
            <input type="text" value="{{ f.ANSI_DIN | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Internal diameter:</label>
            <input type="text" value="{{ f.LINE_INTERNAL_DIA | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Pressure rating:</label>
            <input type="text" value="{{ f.PRESS_RTG | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Temperature rating:</label>
            <input type="text" value="{{ f.TEMPERATURE_RTG | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Stream number:</label>
            <input type="text" value="{{ f.STREAM_NUM | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change status:</label>
            <input type="text" value="{{ f.CHG_STATUS | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
          <div style="margin-bottom:5px;"><label style="display:block;margin-bottom:2px;">Change date:</label>
            <input type="text" value="{{ f.CHG_DATE | clean }}" readonly class="ro" style="width:100%;padding:2px;"></div>
        </div>
      </div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

PROPS_EQUIP_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg" style="width:560px;max-width:96vw;">
    <div class="dt"><span>Equipment</span>
      <span class="x" onclick="closeDlg()">&#10005;</span></div>
    <div style="padding:10px;font-size:12px;">
      <div style="display:flex;align-items:center;gap:6px;margin-bottom:8px;">
        <label style="white-space:nowrap;">Equipment type:</label>
        <select disabled style="flex:1;padding:2px;">{% for opt in equip_types %}<option value="{{ opt[0] }}" {% if opt[0]==f.EQUIP_TYPE_ID %}selected{% endif %}>{{ opt[1]|clean }}</option>{% endfor %}</select>
        <button type="button" class="tbtn" disabled style="min-width:28px;">...</button>
        <label style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;"><input type="checkbox" disabled> Show all types</label>
      </div>
      <div style="display:flex;align-items:center;gap:6px;margin-bottom:8px;">
        <label style="white-space:nowrap;">Find equipment:</label>
        <input type="text" readonly class="ro" style="flex:1;padding:2px;">
      </div>
      <div style="border:1px solid #ACA899;height:280px;overflow:auto;background:#fff;">
        <table style="width:100%;border-collapse:collapse;font-size:11px;">
          <thead><tr style="background:#ECE9D8;position:sticky;top:0;">
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ACA899;">Equipment</th>
            <th style="text-align:left;padding:3px 6px;border-bottom:1px solid #ACA899;">Description</th>
          </tr></thead>
          <tbody>
          {% for r in equip_rows %}
            <tr {% if f.EQUIP_NAME and r[0]==f.EQUIP_NAME %}style="background:#316AC5;color:#fff;"{% endif %}>
              <td style="padding:2px 6px;border-bottom:1px solid #eee;white-space:nowrap;">{{ r[0] | clean }}</td>
              <td style="padding:2px 6px;border-bottom:1px solid #eee;">{{ r[1] | clean }}</td>
            </tr>
          {% endfor %}
          </tbody>
        </table>
      </div>
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:flex-end;gap:6px;">
        <button type="button" class="tbtn" onclick="closeDlg()" style="font-weight:bold;min-width:65px;">OK</button>
        <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
        <button type="button" class="tbtn" disabled>Change Type...</button>
        <button type="button" class="tbtn" disabled>New</button>
        <button type="button" class="tbtn" disabled>Delete</button>
        <button type="button" class="tbtn" style="min-width:65px;">Help</button>
      </div>
    </div>
  </div>
</div>"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("WEB_SPI_PORT", "8765")), debug=False)
