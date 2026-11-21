# SmartAI Webapp Mirror — SmartAI desktop thick-client clone
# SSOT: SQL Server 2016 DELL380, Database CLIENT, Domain LNG
# Strict compliance with ui-observations/screens/ and 145 live frames in live_record/

import os, re, json, datetime, ssl, socket, io, base64
import urllib.request, urllib.error
from flask import Flask, request, session, redirect, render_template_string, jsonify, send_from_directory
from markupsafe import Markup

SCRIPTS = r"C:\Users\Putri\AppData\Local\hermes-new\skills\spi\spi-environment\scripts"
if SCRIPTS not in os.sys.path:
    os.sys.path.insert(0, SCRIPTS)

from spi_client import spi_query, spi_exec, load_env
import staging_engine
import batch_importer

ENV = load_env()
DOMAIN = ENV.get("SPI_DOMAIN", "LNG")
ROOT = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
# Stable persistent secret key so user sessions survive server restarts and code updates
app.secret_key = ENV.get("SPI_WEBAPP_SECRET", "spi-tangguh-lng-mirror-session-secret-ssot-2026")
app.config["PERMANENT_SESSION_LIFETIME"] = datetime.timedelta(days=30)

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

SPI_TABLES_CACHE = set()

def get_spi_tables():
    global SPI_TABLES_CACHE
    if not SPI_TABLES_CACHE:
        try:
            res = spi_query(f"SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA='{DOMAIN}'", ENV)
            if isinstance(res, list):
                SPI_TABLES_CACHE = set(r[0].upper() for r in res if r and isinstance(r, list) and r[0])
        except Exception:
            pass
    return SPI_TABLES_CACHE

def auto_qualify(sql, domain):
    s = sql.replace("<DOMAIN>", domain)
    tbls = get_spi_tables()
    if not tbls:
        return s
    def repl(m):
        prefix, tbl = m.group(1), m.group(2)
        if tbl.upper() in tbls:
            return f"{prefix} {domain}.{tbl}"
        return m.group(0)
    pattern = re.compile(rf"\b(UPDATE|FROM|INTO|JOIN)\s+(?!{domain}\.)([A-Za-z0-9_]+)\b", re.IGNORECASE)
    return pattern.sub(repl, s)

def get_env_and_domain():
    d = None
    try:
        from flask import request as f_req, session as f_sess
        if f_req:
            req_d = f_req.args.get("domain")
            if req_d and req_d.upper() in ["TLNG", "LNG"]:
                f_sess["domain"] = req_d.upper()
        if f_sess:
            d = f_sess.get("domain")
    except Exception:
        d = None
    if not d:
        d = ENV.get("SPI_DOMAIN", "LNG")
    e = dict(ENV)
    e["SPI_DOMAIN"] = d
    if d.upper() == "TLNG":
        e["SPI_DOMAIN_LOGIN"] = "TLNG"
        e["SPI_DOMAIN_PASS"] = "TLNGPASS"
    elif d.upper() == "LNG":
        e["SPI_DOMAIN_LOGIN"] = "LNG"
        e["SPI_DOMAIN_PASS"] = "LNGPASS"
    return e, d

def q(sql):
    cur_env, cur_domain = get_env_and_domain()
    sql = auto_qualify(sql, cur_domain)
    rows = spi_query(sql, cur_env)
    if isinstance(rows, list):
        return [clean_row(r) for r in rows if r and not (isinstance(r, list) and any(str(c).startswith("Msg ") for c in r))]
    return rows

def q_exec(sql):
    cur_env, cur_domain = get_env_and_domain()
    sql = auto_qualify(sql, cur_domain)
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

def render_tpl(tpl, **ctx):
    if "ic" not in ctx:
        ctx["ic"] = lambda k: Markup(ICONS.get(k, ""))
        ctx["icons"] = ICONS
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


# ------------------------------------------------------------ auth routes
@app.get("/login")
def login_form():
    session.clear()
    return render_tpl(LOGIN_HTML, err=None, profile=ENV.get("SPI_DATABASE", "CLIENT"))

@app.post("/login")
def login_post():
    session.clear()
    u = cs((request.form.get("username") or request.form.get("user") or "").strip())
    p = cs(request.form.get("password") or request.form.get("pass") or "")
    err = None
    if not u or not p:
        err = "Username and password are required"
        return render_tpl(LOGIN_HTML, err=err, profile=ENV.get("SPI_DATABASE", "CLIENT")), 401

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
            err = "Invalid username or password"
            return render_tpl(LOGIN_HTML, err=err, profile=ENV.get("SPI_DATABASE", "CLIENT")), 401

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
        return redirect("/")
    except Exception as e:
        app.logger.error(f"Login error for user {u}: {e}")
        err = f"Database connection error: {str(e)}"
        return render_tpl(LOGIN_HTML, err=err, profile=ENV.get("SPI_DATABASE", "CLIENT")), 500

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
                e = dict(ENV)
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
    if dom and dom.upper() in ["TLNG", "LNG"]:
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


# ------------------------------------------------------------ tree routes
UNIT_CATEGORIES = [
    ("tags", "Instruments", "tag"),
    ("loops", "Loops", "loop"),
    ("elec_tags", "Control System Tags", "cstag"),
    ("cables_unit", "Cables", "cable"),
]

PLANT_CATEGORIES = [
    ("ede", "Engineering Data Editor", "ede"),
    ("spec_plant", "Specifications", "spec"),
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
    ("pids_plant", "P&IDs", "pid"),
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
    for cid, cname in comps:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="tags" data-id="{cid}" data-name="{_da(cname)}" onclick="event.stopPropagation();selectChildNode(this)"><span class="ic" title="Tag Member" style="color:#cc0000;">&#127991;</span>{cname}</span></div></li>')
    for did, dname in dwgs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="drawing_docs" data-id="{did}" data-name="{_da(dname)}" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dname}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📑\', true)"><span class="ic" title="Loop Drawing" style="color:#2d7d2d;">&#128196;</span>{dname}</span></div></li>')
    return "\n".join(out)

def get_tag_children_html(cid):
    seen = set()
    out = []
    # 1. Control system tags (with lock icon)
    cs = q(f"SELECT CS_TAG_ID, RTRIM(CS_TAG_NAME) FROM <DOMAIN>.CONTROL_SYSTEM_TAG WHERE CMPNT_ID = {cid} AND RTRIM(CS_TAG_NAME) != '' ORDER BY CS_TAG_NAME") or []
    for csid, csname in cs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="uncoupled_cs_tags" data-id="{csid}" data-name="{_da(csname)}" onclick="event.stopPropagation();selectChildNode(this)"><span class="ic" title="Control System Tag" style="color:#b8860b;">&#128274;</span>{csname}</span></div></li>')
    # 2. Process data / matching drawings
    pds = q(f"SELECT DISTINCT d.DWG_ID, d.DWG_NAME FROM <DOMAIN>.COMPONENT c JOIN <DOMAIN>.DRAWING d ON d.DWG_NAME LIKE RTRIM(c.CMPNT_NAME) + '%' WHERE c.CMPNT_ID = {cid} AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    for did, dname in pds:
        dclean = clean_val(dname)
        if dclean and dclean not in seen:
            seen.add(dclean)
            out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="drawing_docs" data-id="{did}" data-name="{_da(dclean)}" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dclean}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📄\', true)"><span class="ic" title="Process Data" style="color:#2060a0;">&#128196;</span>{dclean}</span></div></li>')
    # 3. Specification sheets
    specs = q(f"SELECT DISTINCT s.DWG_ID, d.DWG_NAME FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON s.DWG_ID = d.DWG_ID WHERE s.CMPNT_ID = {cid} AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    for did, dname in specs:
        dclean = clean_val(dname)
        if dclean and dclean not in seen:
            seen.add(dclean)
            out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" data-kind="drawing_docs" data-id="{did}" data-name="{_da(dclean)}" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dclean}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📄\', true)"><span class="ic" title="Specification Sheet" style="color:#2060a0;">&#128196;</span>{dclean}</span></div></li>')
    # 4. Component documents
    docs = q(f"SELECT CMPNT_DOC_ID, RTRIM(DOCUMENT_NAME) FROM <DOMAIN>.COMPONENT_DOCUMENT WHERE CMPNT_ID = {cid} AND RTRIM(DOCUMENT_NAME) != '' ORDER BY DOCUMENT_NAME") or []
    for docid, docname in docs:
        doc_clean = clean_val(docname)
        if doc_clean and doc_clean not in seen:
            seen.add(doc_clean)
            out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'doc_{docid}\', \'{doc_clean}\', \'/grid?kind=doc_view&doc_id={docid}\', \'📄\', true)"><span class="ic" title="Document" style="color:#555;">&#128196;</span>{doc_clean}</span></div></li>')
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

def _iid(item_id):
    try:
        return int(item_id)
    except (TypeError, ValueError):
        return 0

def _da(s):
    return str(s or '').replace('&','&amp;').replace('"','&quot;').replace("'",'&#39;').replace('<','&lt;')

def _tree_child_items_html(kind, unit, plant, item_id=None):
    scope = f"unit:{unit}" if unit else f"plant:{plant}"
    def esc(s):
        return str(s or '').replace("'", "\'")
    def empty():
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No items)</li>'
    def item(iid, name, ekind=None, icon='&#128196;', filt=True):
        nm = esc(name)
        dattrs = f' data-kind="{ekind or kind}" data-id="{iid}" data-name="{nm}"'
        if ekind:
            fbtn = f'<button class="tree-filter-btn" title="Filter {nm}" onclick="event.stopPropagation();openFilterModal(\'{ekind}\', \'{nm}\', {iid})">&#9661;</button>' if filt else ''
            return (f'<li><div class="tree-row"><span class="toggle" onclick="event.stopPropagation();toggleItemNode(this, \'{ekind}\', \'{scope}\', {iid})">&#9656;</span>'
                    f'<span class="node"{dattrs} onclick="toggleItemNode(this, \'{ekind}\', \'{scope}\', {iid})"><span class="ic">{icon}</span>{nm}</span>'
                    f'{fbtn}</div>'
                    f'<ul class="sub-tree" id="item-children-{ekind}-{iid}-{scope.replace(":", "_")}" style="display:none"></ul></li>')
        return (f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span>'
                f'<span class="node leaf"{dattrs} onclick="selectItemNode(this, \'{kind}\', {iid}, \'{nm}\')"><span class="ic">{icon}</span>{nm}</span></div></li>')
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
    subs = [('panels_jb','Junction Box'),('panels_mr','Marshalling Rack'),('panels_cab','Cabinet'),('panels_dp','Device Panel'),('panels_dcs','DCS'),('panels_plc','PLC'),('panels_safety','Safety System Panel'),('panels_telecom','Telecom Panel')]
    def pcond(sk):
        m = {'panels_jb':'p.PANEL_CATEGORY_ID=1','panels_mr':'p.PANEL_CATEGORY_ID=2','panels_cab':'p.PANEL_CATEGORY_ID=3','panels_dp':'p.PANEL_CATEGORY_ID=4','panels_dcs':'p.PANEL_CATEGORY_ID=5','panels_plc':'p.PANEL_CATEGORY_ID=6','panels_safety':"(RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%SAFETY%') AND p.PANEL_CATEGORY_ID IS NULL",'panels_telecom':"(p.PANEL_CATEGORY_ID=7 OR RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%TELECOM%' OR p.PANEL_CATEGORY_ID IS NULL)"}
        return m.get(sk, '1=1')
    if kind in ('panels_cat','panels_plant_cat'):
        out = []
        for sk, sn in subs:
            out.append(item(0, sn, sk, '&#128193;'))
        return "\n".join(out) or empty()
    if kind in [s[0] for s in subs]:
        rs = rows(f"SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.PANEL p LEFT JOIN <DOMAIN>.PANEL_SUB_CATEGORY psc ON p.PANEL_SUB_CATEGORY=psc.PANEL_SUB_CATEGORY_ID LEFT JOIN <DOMAIN>.PANEL_LOCATION loc ON p.PANEL_LOC_ID=loc.PANEL_LOC_ID WHERE {pcond(kind)}{uc('p.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY p.PANEL_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    if kind in ('panels_loc','panels_plant_loc'):
        # SPI parity: folder per PANEL_LOCATION (77 lokasi named, alfabetis, termasuk
        # yang belum dipakai panel). Panel tanpa lokasi (PANEL_LOC_ID=0) tidak muncul
        # di sini — hanya di Panels by Category. Klik lokasi -> daftar panelnya.
        if _iid(item_id):
            rs = rows(f"SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.PANEL p WHERE p.PANEL_LOC_ID={_iid(item_id)}{uc('p.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY p.PANEL_NAME")
            return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
        rs = rows(f"SELECT loc.PANEL_LOC_ID, RTRIM(loc.PANEL_LOC_NAME) FROM <DOMAIN>.PANEL_LOCATION loc WHERE loc.PANEL_LOC_ID<>0 AND RTRIM(loc.PANEL_LOC_NAME) IS NOT NULL AND RTRIM(loc.PANEL_LOC_NAME)<>' ' ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'panels_loc', '&#128193;', filt=False) for r in rs) or empty()
    if kind in ('cables_unit','cables_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND cb.UNIT_ID={U}" if U else ""
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.CABLE cb WHERE cb.CABLE_TYPE_ID=ct.CABLE_TYPE_ID{eu}{ff})"
        rs = rows(f"SELECT ct.CABLE_TYPE_ID, RTRIM(ct.CABLE_TYPE_NAME) FROM <DOMAIN>.CABLE_TYPE ct WHERE (RTRIM(ct.CABLE_TYPE_NAME) IS NOT NULL AND RTRIM(ct.CABLE_TYPE_NAME) <> ' '){ex} ORDER BY ct.CABLE_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'cable_types', '&#128268;') for r in rs) or empty()
    if kind == 'cable_types':
        rs = rows(f"SELECT cb.CABLE_ID, RTRIM(cb.CABLE_NUM) FROM <DOMAIN>.CABLE cb WHERE cb.CABLE_TYPE_ID={_iid(item_id)}{uc('cb.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY cb.CABLE_NUM")
        return "\n".join(item(r[0], r[1], None, '&#128268;') for r in rs) or empty()
    if kind in ('cross_cables_unit','cross_cables_plant'):
        rs = rows("SELECT TERM_SEQ, RTRIM(TERM1) FROM <DOMAIN>.CROSSTAB ORDER BY TERM_SEQ")
        return "\n".join(item(r[0], r[1], None, '&#128268;') for r in rs) or empty()
    if kind in ('datasheets_unit','datasheets_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND s2.UNIT_ID={U}" if U else ""
        exf = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.SPEC_SHEET_DATA s2 JOIN <DOMAIN>.DRAWING d ON d.DWG_ID=s2.DWG_ID JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s2.CMPNT_ID WHERE s2.SPEC_FORM_ID=s.SPEC_FORM_ID AND s2.DWG_ID>0{eu}{ff})" if ff else ""
        rs = rows(f"SELECT MIN(s.SPEC_FORM_ID), NVL(RTRIM(sf.SPEC_NAME),'(No Format)') FROM <DOMAIN>.SPEC_SHEET_DATA s LEFT JOIN <DOMAIN>.SPEC_FORM sf ON sf.SPEC_FORM_ID=s.SPEC_FORM_ID WHERE 1=1{uc('s.UNIT_ID')}{exf} GROUP BY NVL(RTRIM(sf.SPEC_NAME),'(No Format)') ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'datasheet_formats', '&#128193;') for r in rs) or empty()
    if kind == 'datasheet_formats':
        rs = rows(f"SELECT MIN(d.DWG_ID), NVL(RTRIM(d.DWG_NAME),'DS-'||MIN(d.DWG_ID)) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON d.DWG_ID=s.DWG_ID WHERE s.SPEC_FORM_ID IN (SELECT SPEC_FORM_ID FROM <DOMAIN>.SPEC_FORM WHERE NVL(RTRIM(SPEC_NAME),'(No Format)')=NVL((SELECT RTRIM(SPEC_NAME) FROM <DOMAIN>.SPEC_FORM WHERE SPEC_FORM_ID={_iid(item_id)}),'(No Format)')) AND d.DWG_ID>0{uc('s.UNIT_ID')}{_node_filter_sql('datasheet_formats', item_id)} GROUP BY RTRIM(d.DWG_NAME) ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'datasheet_docs', '&#128196;') for r in rs) or empty()
    if kind == 'datasheet_docs':
        _nm = f"NVL((SELECT RTRIM(DWG_NAME) FROM <DOMAIN>.DRAWING WHERE DWG_ID={_iid(item_id)}),'~'||{_iid(item_id)})"
        _fm = f"(SELECT MIN(s2.SPEC_FORM_ID) FROM <DOMAIN>.SPEC_SHEET_DATA s2 WHERE s2.DWG_ID={_iid(item_id)})"
        rs = rows(f"SELECT DISTINCT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID WHERE s.DWG_ID IN (SELECT d.DWG_ID FROM <DOMAIN>.DRAWING d WHERE NVL(RTRIM(d.DWG_NAME),'~'||d.DWG_ID)={_nm}) AND s.SPEC_FORM_ID IN (SELECT SPEC_FORM_ID FROM <DOMAIN>.SPEC_FORM WHERE NVL(RTRIM(SPEC_NAME),'(No Format)')=NVL((SELECT RTRIM(SPEC_NAME) FROM <DOMAIN>.SPEC_FORM WHERE SPEC_FORM_ID={_fm}),'(No Format)')){_node_filter_sql(kind, item_id)} ORDER BY 2")
        return "\n".join(f'<li><span class="node leaf" data-kind="tags" data-id="{r[0]}" data-name="{_da(r[1])}" onclick="event.stopPropagation();selectChildNode(this)"><span class="ic">&#127991;</span>{esc(r[1])}</span></li>' for r in rs) or empty()
    if kind in ('drawings_unit','drawings_plant'):
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID=dt.DWG_TYPE_ID AND d.UNIT_ID={U})" if U else f" AND EXISTS (SELECT 1 FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID=dt.DWG_TYPE_ID)"
        rs = rows(f"SELECT dt.DWG_TYPE_ID, RTRIM(dt.DWG_TYPE_NAME) FROM <DOMAIN>.DRAWING_TYPE dt WHERE dt.DWG_TYPE_ID<>1 AND (RTRIM(dt.DWG_TYPE_NAME) IS NOT NULL AND RTRIM(dt.DWG_TYPE_NAME) <> ' '){ex} ORDER BY dt.DWG_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'drawing_types', '&#128196;') for r in rs) or empty()
    if kind == 'drawing_types':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID={_iid(item_id)}{uc('d.UNIT_ID')}{_node_filter_sql('drawing_types', item_id)} ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], 'drawing_docs', '&#128196;') for r in rs) or empty()
    if kind == 'drawing_docs':
        rs = rows(f"SELECT DISTINCT s.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON s.DWG_ID=d.DWG_ID JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=s.CMPNT_ID WHERE c.DWG_ID={_iid(item_id)} AND s.DWG_ID IS NOT NULL{_node_filter_sql('drawing_docs', item_id)} ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], 'datasheet_docs', '&#128196;') for r in rs) or empty()
    if kind in ('telecom_unit','telecom_plant'):
        rs = rows(f"SELECT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.PANEL p WHERE (p.PANEL_CATEGORY_ID=7 OR RTRIM(NVL(p.PANEL_NAME,'')) LIKE '%TELECOM%' OR p.PANEL_CATEGORY_ID IS NULL){uc('p.UNIT_ID')} ORDER BY p.PANEL_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    if kind in ('proc_equip_unit','proc_equip_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND e.UNIT_ID={U}" if U else ""
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.EQUIPMENT e WHERE e.EQUIP_TYPE_ID=et.EQUIP_TYPE_ID{eu}{ff})"
        rs = rows(f"SELECT et.EQUIP_TYPE_ID, RTRIM(et.EQUIP_TYPE_NAME) FROM <DOMAIN>.EQUIPMENT_TYPE et WHERE (RTRIM(et.EQUIP_TYPE_NAME) IS NOT NULL AND RTRIM(et.EQUIP_TYPE_NAME) <> ' '){ex} ORDER BY et.EQUIP_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'equip_types', '&#128193;') for r in rs) or empty()
    if kind == 'equip_types':
        rs = rows(f"SELECT e.EQUIP_ID, RTRIM(e.EQUIP_NAME) FROM <DOMAIN>.EQUIPMENT e WHERE e.EQUIP_TYPE_ID={_iid(item_id)}{uc('e.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY e.EQUIP_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    if kind in ('lines_unit','lines_plant'):
        ff = _node_filter_sql(kind, 0)
        eu = f" AND l.UNIT_ID={U}" if U else ""
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.LINE l WHERE l.LINE_TYPE_ID=lt.LINE_TYPE_ID{eu}{ff})"
        rs = rows(f"SELECT lt.LINE_TYPE_ID, RTRIM(lt.LINE_TYPE_NAME) FROM <DOMAIN>.LINE_TYPE lt WHERE (RTRIM(lt.LINE_TYPE_NAME) IS NOT NULL AND RTRIM(lt.LINE_TYPE_NAME) <> ' '){ex} ORDER BY lt.LINE_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'line_types', '&#128193;') for r in rs) or empty()
    if kind == 'line_types':
        rs = rows(f"SELECT l.LINE_ID, RTRIM(l.LINE_NUM) FROM <DOMAIN>.LINE l WHERE l.LINE_TYPE_ID={_iid(item_id)}{uc('l.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY l.LINE_NUM")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    if kind in ('fieldbus_unit','fieldbus_plant'):
        rs = rows("SELECT s.CMPNT_ID, RTRIM(s.GROUP_NAME) FROM <DOMAIN>.FF_SEGMENT s ORDER BY s.GROUP_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    # Hook-Up hierarchy (SPI order): Type -> Typical -> (Tag No / Item).
    # Unit context (U) scopes typicals/tags to that unit; plant context lists all.
    if kind in ('hookups_unit', 'hookups_plant') and not _iid(item_id):
        ff = _node_filter_sql(kind, 0)
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.HOOK_UP_COMPONENT hc WHERE hc.HU_ID=h.HU_ID AND hc.UNIT_ID={U})" if U else " AND EXISTS (SELECT 1 FROM <DOMAIN>.HOOK_UP_COMPONENT hc WHERE hc.HU_ID=h.HU_ID)"
        rs = rows(f"SELECT DISTINCT ht.HU_TYPE_ID, RTRIM(ht.HU_TYPE_NAME) FROM <DOMAIN>.HOOK_UP h JOIN <DOMAIN>.HOOK_UP_TYPE ht ON ht.HU_TYPE_ID=h.HU_TYPE_ID WHERE h.HU_ID > 0{ex}{ff} ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'hookup_types', '&#128193;') for r in rs) or empty()
    if kind == 'hookup_types':
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.HOOK_UP_COMPONENT hc WHERE hc.HU_ID=h.HU_ID AND hc.UNIT_ID={U})" if U else ""
        rs = rows(f"SELECT h.HU_ID, RTRIM(h.HU_NAME) FROM <DOMAIN>.HOOK_UP h WHERE h.HU_ID>0 AND h.HU_TYPE_ID={_iid(item_id)}{ex}{_node_filter_sql('hookup_types', item_id)} ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'hookup_typical', '&#128196;', filt=False) for r in rs) or empty()
    if kind == 'hookup_typical':
        return "\n".join([item(item_id, 'Tag No', 'hookup_tags', '&#128193;', filt=False), item(item_id, 'Item', 'hookup_items', '&#128193;', filt=False)])
    if kind == 'hookup_tags':
        ex = f" AND hc.UNIT_ID={U}" if U else ""
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.HOOK_UP_COMPONENT hc JOIN <DOMAIN>.COMPONENT c ON c.CMPNT_ID=hc.CMPNT_ID WHERE hc.HU_ID={_iid(item_id)}{ex} ORDER BY 2")
        return "\n".join(item(r[0], r[1], None, '&#127991;') for r in rs) or empty()
    if kind == 'hookup_items':
        fid = _iid(item_id)
        # Per-typical item list only (HOOK_UP_ITEM_LIST), NOT the whole sub-library.
        # No active-library restriction so typicals from any hookup library show their items.
        rs = rows(f"SELECT il.ITEM_LIST_ID, RTRIM(il.HUI_NUMBER)||' - '||RTRIM(il.HUI_DESC) FROM <DOMAIN>.HOOK_UP_ITEM_LIST l JOIN <DOMAIN>.ITEM_LIST il ON il.ITEM_LIST_ID=l.ITEM_LIST_ID WHERE l.HU_ID={fid} ORDER BY l.ITEM_ORDER, il.HUI_NUMBER")
        return "\n".join(item(r[0], r[1], None, '&#128196;') for r in rs) or empty()
    if kind == 'pids_plant' and not _iid(item_id):
        rs = rows(f"SELECT DISTINCT a.AREA_ID, RTRIM(a.AREA_NAME) FROM <DOMAIN>.DRAWING d JOIN <DOMAIN>.PLANT_AREA_UNIT u ON d.UNIT_ID=u.UNIT_ID JOIN <DOMAIN>.PLANT_AREA a ON u.AREA_ID=a.AREA_ID WHERE d.DWG_TYPE_ID=1 AND d.UNIT_ID<>0 ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'pids_areas', '&#128506;', filt=False) for r in rs) or empty()
    if kind == 'pids_areas':
        rs = rows(f"SELECT DISTINCT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.DRAWING d JOIN <DOMAIN>.PLANT_AREA_UNIT u ON d.UNIT_ID=u.UNIT_ID WHERE d.DWG_TYPE_ID=1 AND u.AREA_ID={_iid(item_id)} AND d.UNIT_ID<>0 ORDER BY 2")
        return "\n".join(item(r[0], r[1], 'pids_units', '&#128230;', filt=False) for r in rs) or empty()
    if kind == 'pids_units':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID=1 AND d.UNIT_ID={_iid(item_id)}{_node_filter_sql('pids_units', item_id)} ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128196;') for r in rs) or empty()
    if kind == 'pids_unit':
        rs = rows(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.DRAWING d WHERE d.DWG_TYPE_ID=1{uc('d.UNIT_ID')} ORDER BY d.DWG_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128196;') for r in rs) or empty()
    if kind in ('controllers_unit','controllers_plant'):
        rs = rows(f"SELECT DISTINCT a.AREA_ID, RTRIM(a.AREA_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.PLANT_AREA a ON c.AREA_ID=a.AREA_ID WHERE 1=1{uc('c.UNIT_ID')} ORDER BY a.AREA_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_areas', '&#128506;') for r in rs) or empty()
    if kind == 'ctrl_areas':
        rs = rows(f"SELECT DISTINCT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.PLANT_AREA_UNIT u ON c.UNIT_ID=u.UNIT_ID WHERE c.AREA_ID={_iid(item_id)} AND c.UNIT_ID<>0{uc('c.UNIT_ID')}{_node_filter_sql('ctrl_areas', item_id)} ORDER BY u.UNIT_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_units', '&#128230;') for r in rs) or empty()
    if kind == 'ctrl_units':
        rs = rows(f"SELECT DISTINCT p.PANEL_ID, RTRIM(p.PANEL_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.APPARATUS a ON a.CONTROLLER_ID=c.CONTROLLER_ID JOIN <DOMAIN>.PANEL p ON a.PANEL_ID=p.PANEL_ID WHERE c.UNIT_ID={_iid(item_id)} AND a.PANEL_ID<>0{_node_filter_sql('ctrl_units', item_id)} ORDER BY p.PANEL_ID")
        return "\n".join(item(r[0], r[1], 'ctrl_panels', '&#128193;') for r in rs) or empty()
    if kind == 'ctrl_panels':
        rs = rows(f"SELECT DISTINCT c.CONTROLLER_ID, RTRIM(c.CONTROLLER_NAME) FROM <DOMAIN>.CONTROLLER c JOIN <DOMAIN>.APPARATUS a ON a.CONTROLLER_ID=c.CONTROLLER_ID WHERE a.PANEL_ID={_iid(item_id)} AND c.CONTROLLER_ID<>0 AND (RTRIM(c.CONTROLLER_NAME) IS NOT NULL AND RTRIM(c.CONTROLLER_NAME) <> ' '){_node_filter_sql('ctrl_panels', item_id)} ORDER BY c.CONTROLLER_ID")
        return "\n".join(item(r[0], r[1], None, '&#9889;') for r in rs) or empty()
    if kind in ('dwg_blocks_unit','dwg_blocks_plant'):
        rs = rows("SELECT 0, RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME) FROM <DOMAIN>.DRAWING_EXTERNAL_BLOCK_TYPE b WHERE RTRIM(b.DWG_EXTERNAL_BLK_TYPE_NAME) != '' ORDER BY b.DWG_EXTERNAL_BLK_TYPE_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128196;') for r in rs) or empty()
    if kind in ('elec_equip_unit','elec_equip_plant'):
        eu = f" AND e.UNIT_ID={U}" if U else ""
        ex = f" AND EXISTS (SELECT 1 FROM <DOMAIN>.ELECTRICAL_EQUIPMENT e WHERE e.ELECT_EQUIP_TYPE_ID=et.ELECT_EQUIP_TYPE_ID{eu})"
        rs = rows(f"SELECT et.ELECT_EQUIP_TYPE_ID, RTRIM(et.ELECT_EQUIP_TYPE_NAME) FROM <DOMAIN>.ELECTRICAL_EQUIPMENT_TYPE et WHERE (RTRIM(et.ELECT_EQUIP_TYPE_NAME) IS NOT NULL AND RTRIM(et.ELECT_EQUIP_TYPE_NAME) <> ' '){ex} ORDER BY et.ELECT_EQUIP_TYPE_NAME")
        return "\n".join(item(r[0], r[1], 'elec_types', '&#128193;') for r in rs) or empty()
    if kind == 'elec_types':
        rs = rows(f"SELECT e.ELECT_EQUIP_ID, RTRIM(e.ELECT_EQUIP_NAME) FROM <DOMAIN>.ELECTRICAL_EQUIPMENT e WHERE e.ELECT_EQUIP_TYPE_ID={_iid(item_id)}{uc('e.UNIT_ID')}{_node_filter_sql(kind, item_id)} ORDER BY e.ELECT_EQUIP_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    if kind in ('test_equip_unit','test_equip_plant'):
        rs = rows(f"SELECT t.CALIB_EQUIP_ID, RTRIM(t.CALIB_EQUIP_NAME) FROM <DOMAIN>.CALIBRATION_EQUIPMENT t WHERE 1=1{uc('t.UNIT_ID')} ORDER BY t.CALIB_EQUIP_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128193;') for r in rs) or empty()
    if kind == 'functional_req':
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_CAT_ID=8{uc('c.UNIT_ID')} ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], 'tag_children', '&#127991;') for r in rs) or empty()
    if kind == 'electrical_tags':
        rs = rows(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) FROM <DOMAIN>.COMPONENT c WHERE c.CMPNT_CAT_ID=5{uc('c.UNIT_ID')} ORDER BY c.CMPNT_NAME")
        return "\n".join(item(r[0], r[1], 'tag_children', '&#127991;') for r in rs) or empty()
    if kind == 'loop_layout':
        rs = rows(f"SELECT s.LOOP_SET_ID, RTRIM(s.LOOP_SET_NAME) FROM <DOMAIN>.ESL_SETTING s WHERE 1=1{uc('s.UNIT_ID')} ORDER BY s.LOOP_SET_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128196;') for r in rs) or empty()
    if kind == 'spec_forms':
        rs = rows(f"SELECT s.CMPNT_ID, RTRIM(f.SPEC_NAME) FROM <DOMAIN>.SPEC_SHEET_DATA s LEFT JOIN <DOMAIN>.SPEC_FORM f ON s.SPEC_FORM_ID=f.SPEC_FORM_ID WHERE 1=1{uc('s.UNIT_ID')} ORDER BY f.SPEC_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128196;') for r in rs) or empty()
    if kind == 'uncoupled_cs_tags':
        rs = rows(f"SELECT cs.CS_TAG_ID, RTRIM(cs.CS_TAG_NAME) FROM <DOMAIN>.CONTROL_SYSTEM_TAG cs WHERE (cs.CMPNT_ID IS NULL OR cs.CMPNT_ID=0){uc('cs.UNIT_ID')} ORDER BY cs.CS_TAG_NAME")
        return "\n".join(item(r[0], r[1], None, '&#128274;') for r in rs) or empty()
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
        out.append(f'<li><div class="tree-row"><span class="{tg_cls_l}" onclick="event.stopPropagation();toggleSubNode(this, \'loop\', {lid})">{tg_char_l}</span><span class="node" data-kind="loops" data-id="{lid}" data-name="{_da(lname)}" onclick="event.stopPropagation();selectLoopItem(this, {lid}, \'{lname}\')"><span class="ic" style="color:#004080;font-weight:bold;">&#10148;</span>{es_badge}{lname}</span></div>')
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
        out.append(f'<li><div class="tree-row"><span class="{tg_cls_t}" onclick="event.stopPropagation();toggleSubNode(this, \'tag\', {cid})">{tg_char_t}</span><span class="node" data-kind="tags" data-id="{cid}" data-name="{_da(cname)}" onclick="event.stopPropagation();selectTagItem(this, {cid}, \'{cname}\')"><span class="ic" style="color:#cc0000;">&#127991;</span>{cname}</span></div>')
        out.append(f'<ul class="sub-tree" id="tag-children-{cid}" style="display:{disp_t};"{data_loaded_t}>{child_html_t}</ul></li>')
    return "\n".join(out)

def get_unit_folders_html(uid, is_pre_expanded=False):
    out = []
    # --- SPI unit folders: 9 folder instrumentasi; klik = subtree di tree ---
    # ponytail: tanpa angka count (parity SPI UI); count query dihapus, add when perlu badge
    spi_instr = [
        ("Functional Requirement", "functional_req", "&#128196;"),
        ("Loops", "loops", "&#128193;"),
        ("Loop Layouts", "loop_layout", "&#128196;"),
        ("Instruments", "tags", "&#128193;"),
        ("Specification Forms", "spec_forms", "&#128196;"),
        ("Electrical Tags", "electrical_tags", "&#9889;"),
        ("Uncoupled CS Tags", "uncoupled_cs_tags", "&#9889;"),
        ("Panels by Category", "panels_cat", "&#128193;"),
        ("Cables", "cables_unit", "&#128268;"),
    ]
    for label, kind, icon in spi_instr:
        has_filt = bool(session.get(f"unit_{kind}_filter_{uid}"))
        filt_btn = f'<button class="tree-filter-btn{" active-filter" if has_filt else ""}" title="Filter {label}" onclick="event.stopPropagation();openFilterModal(\'{kind}\', \'{label}\', {uid})">&#9661;</button>'
        out.append(f'<li><div class="tree-row"><span class="toggle" onclick="toggleFolderNode(this, \'{kind}\', \'unit:{uid}\')">&#9656;</span>'
                   f'<span class="node" onclick="toggleFolderNode(this, \'{kind}\', \'unit:{uid}\')"><span class="ic">{icon}</span>{label}</span>{filt_btn}</div>'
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
               f'<span class="node{cur_cls}" onclick="event.stopPropagation();selectUnitNode(this, {uid_item}, \'{uname_item}\', \'{aname_item}\')">'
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
    out.append('<li><div class="tree-row"><span class="toggle open" onclick="tgRow(this)">&#9662;</span><span class="node open" onclick="tgRow(this)"><span class="ic">&#128193;</span>Domain Explorer</span></div><ul>')

    # Plant / Domain: LNG
    plant_funnel = '<span class="ic-filter-active" title="Filter applied on Plant">&#128065;</span>' if has_plant_filter else ''
    plant_filter_cls = " active-filter" if has_plant_filter else ""
    out.append(f'<li><div class="tree-row"><span class="toggle open" onclick="tgRow(this)">&#9662;</span><span class="node open" onclick="selectNode(this, \'areas_plant\', \'plant={pid}\', {area_cnt})"><span class="ic">{ICONS['plant']}</span>{plant_funnel}{pname}</span><button class="tree-filter-btn{plant_filter_cls}" title="Filter Areas" onclick="event.stopPropagation();openFilterModal(\'plant\', \'Plant\', {pid})">&#9661;</button></div><ul>')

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

        out.append(f'<li><div class="tree-row"><span class="{tg_cls}" onclick="event.stopPropagation();toggleSubNode(this, \'area\', {aid_item})">{tg_char}</span><span class="node open" onclick="selectNode(this, \'units_area\', \'area={aid_item}\')"><span class="ic">{ICONS['area']}</span>{area_funnel}{aname_item}</span><button class="tree-filter-btn{area_filter_cls}" title="Filter Units" onclick="event.stopPropagation();openFilterModal(\'area\', \'Area\', {aid_item})">&#9661;</button></div>')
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
        ("P&IDs", "pids_plant", False),
        ("Controllers", "controllers_plant", False),
        ("Drawing Block Types", "dwg_blocks_plant", False),
        ("Electrical Equipment", "elec_equip_plant", False),
        ("Test Equipment", "test_equip_plant", False),
    ]
    for dlabel, dkind, filt in plant_folders:
        has_filt = bool(session.get(f"unit_{dkind}_filter_0"))
        fbtn = f'<button class="tree-filter-btn{" active-filter" if has_filt else ""}" title="Filter {dlabel}" onclick="event.stopPropagation();openFilterModal(\'{dkind}\', \'{dlabel}\', 0)">&#9661;</button>' if filt else ''
        out.append(f'<li><div class="tree-row"><span class="toggle" onclick="toggleFolderNode(this, \'{dkind}\', \'plant:{pid}\')">&#9656;</span><span class="node" onclick="toggleFolderNode(this, \'{dkind}\', \'plant:{pid}\')"><span class="ic">&#128193;</span>{dlabel}</span>{fbtn}</div><ul class="sub-tree" id="folder-children-{dkind}-{pid}" style="display:none"></ul></li>')

    # Close Plant and Domain Explorer
    out.append('</ul></li></ul></li></ul>')
    return "\n".join(out)



@app.get("/api/reference")
def api_reference():
    out = ['<ul class="tree">']
    out.append('<li><div class="tree-row"><span class="node open" onclick="tgRow(this)"><span class="ic">&#128193;</span>Reference Explorer</span></div><ul>')
    groups = [
        ("Cable Types", "SELECT CABLE_TYPE_NAME FROM <DOMAIN>.CABLE_TYPE ORDER BY CABLE_TYPE_NAME"),
        ("Instrument Types", "SELECT FUNC_TYPE_NAME FROM <DOMAIN>.INSTRUMENT_TYPE ORDER BY FUNC_TYPE_NAME"),
        ("Panel Types", "SELECT PANEL_TYPE_NAME FROM <DOMAIN>.PANEL_TYPE ORDER BY PANEL_TYPE_NAME"),
        ("Terminal Strip Types", "SELECT STRIP_TYPE_NAME FROM <DOMAIN>.STRIP_TYPE ORDER BY STRIP_TYPE_NAME"),
        ("Manufacturers", "SELECT CMPNT_MFR_NAME FROM <DOMAIN>.COMPONENT_MFR ORDER BY CMPNT_MFR_NAME"),
    ]
    for grp_name, sql in groups:
        try:
            rows = q(sql)
            cnt = len(rows)
            out.append(f'<li><div class="tree-row"><span class="node" onclick="setRefCnt({cnt});tgRow(this)"><span class="ic">&#128193;</span>{grp_name}</span></div>')
            out.append('<ul style="display:none">')
            for r in rows[:40]:
                name = (r[0] or "").strip()
                out.append(f'<li><div class="tree-row"><span class="node leaf"><span class="ic">&#128196;</span>{name}</span></div></li>')
            if cnt > 40:
                out.append(f'<li><div class="tree-row"><span class="node leaf" style="color:#666;font-style:italic">... and {cnt-40} more</span></div></li>')
            out.append('</ul></li>')
        except Exception:
            pass
    out.append('</ul></li></ul>')
    return "\n".join(out)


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
        f["LOOP_UDFS"] = [(c, clean_val(v) if v is not None else "") for c, v in zip(loop_udf_cols, lrow0) if v is not None and str(v).strip() != ""]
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
                         c.SIGNAL_TYPE_ID, c.LINEAR_TYPE_ID, c.CMPNT_MFR_ID, c.EQUIP_ID, c.LINE_ID, c.DWG_ID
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
        f["UDFS"] = [(c, clean_val(v) if v is not None else "") for c, v in zip(udf_cols, row0) if v is not None and str(v).strip() != ""]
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
        f["UDTS"] = [(i, udt_names.get(i, ""), udt_ids[i-1], udt_opts.get(i, [])) for i in range(1,17) if udt_ids[i-1]]
        f["UDT_OPTS"] = udt_opts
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
                          admin=False, domain=DOMAIN, saved=False, err="",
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
        return render_tpl(PROPS_PANEL_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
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
        return render_tpl(PROPS_CABLE_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
                          cable_types=ensure_option_present(get_ref_options("cable_type"), f.get("CABLE_TYPE_ID"), f.get("CABLE_TYPE_NAME")),
                          cable_mfrs=ensure_option_present(get_ref_options("cable_mfr"), f.get("CABLE_MFR_ID"), f.get("CABLE_MFR_NAME")),
                          cable_mods=ensure_option_present(get_ref_options("cable_mod"), f.get("CABLE_MOD_ID"), f.get("CABLE_MOD_NAME")),
                          cable_colors=ensure_option_present(get_ref_options("cable_color"), f.get("CABLE_COLOR_ID"), f.get("CABLE_COLOR_NAME")),
                          uoms=ensure_option_present(get_ref_options("uom"), f.get("LENGTH_UOM_ID"), f.get("UOM_NAME")),
                          pull_areas=ensure_option_present(get_ref_options("pull_area"), f.get("PULL_AREA_ID"), f.get("PULL_AREA_NAME")),
                          cable_harness=ensure_option_present(get_ref_options("cable_harness"), f.get("CABLE_HARNESS_ID"), f.get("CABLE_HARNESS_NAME")),
                          cable_glands=ensure_option_present(get_ref_options("cable_gland"), f.get("CABLE_GLAND_SIDE1_ID"), f.get("GLAND1_NAME")))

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
        return render_tpl(PROPS_SPEC_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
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
        return render_tpl(PROPS_DRAWING_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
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
        return render_tpl(PROPS_HOOKUP_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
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
        return render_tpl(PROPS_CONTROLLER_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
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
        return render_tpl(PROPS_LINE_HTML, oid=oid, f=f, admin=False, domain=DOMAIN, saved=False, err="",
                          line_types=ensure_option_present(get_ref_options("line_type"), f.get("LINE_TYPE_ID"), f.get("LINE_TYPE_NAME")),
                          pipe_classes=ensure_option_present(get_ref_options("pipe_class"), f.get("PIPE_CLASS_ID"), f.get("PIPE_CLASS_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings"), f.get("DWG_ID"), f.get("DWG_NAME")))

    return "Unknown object", 404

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
6. TOOL MEMORY OBSIDIAN (HANYA UNTUK USER WRITE / ADMIN):
   - Jika pengguna meminta menyimpan catatan, memory, milestone, atau log ke Obsidian, gunakan blok:
```obsidian:save
Judul: <Judul Catatan>
<Isi catatan / memory yang akan disimpan>
```
   - HANYA pengguna dengan status Write Permission 'ALLOWED (Admin)' yang berhak menyimpan memory ke Obsidian.
   - Jika status Write Permission adalah 'DENIED (Read-Only)', tolak permintaan: "⚠️ **Akses Ditolak**: Hak akses tulis (Admin) diperlukan untuk menyimpan memory ke Obsidian." Dilarang memanggil blok ```obsidian:save``` jika Read-Only.
7. PREFIX SKEMA: Selalu sertakan skema LNG. pada nama tabel (contoh: LNG.PLANT_AREA, LNG.COMPONENT, LNG.LOOP).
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

def save_to_obsidian_vault(content_text, user_name):
    vault_base = "/root/obsidian-vault"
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


@app.post("/api/chat")
def api_chat():
    payload = request.get_json(force=True, silent=True) or {}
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
    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
        domain=cur_domain,
        user=user_name,
        admin_status=admin_status,
        sys_admin_status=sys_admin_status,
        proj_admin_status=proj_admin_status,
        skills=describe_skills()
    )

    conversation_messages = list(history)
    conversation_messages.append({"role": "user", "content": user_content})

    req_timeout = 180
    try:
        req_timeout = int(payload.get("timeout", 180))
    except Exception:
        req_timeout = 180

    max_turns = 4
    executed_sqls = []
    dml_errors = []
    staged_proposals = []
    created_files = []
    final_reply = ""
    dml_result = None
    had_dml = False
    reply = ""

    for turn_idx in range(max_turns):
        turn_timeout = max(30, min(60, req_timeout // 2))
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
        obsidian_blocks = re.findall(r"```(?:obsidian:save|obsidian)\s*([\s\S]*?)```", reply, re.IGNORECASE)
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

        # Extract SQL blocks (strip obsidian, export, and skill blocks first)
        reply_for_sql = re.sub(r"```(?:obsidian:save|obsidian|file:export|export|skill:[A-Za-z0-9_\-]+)\s*[\s\S]*?```", "", reply, flags=re.IGNORECASE)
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

        if not filtered_blocks and not obsidian_blocks and not export_blocks:
            raw_strip = reply_for_sql.strip()
            if re.match(r"^(?:SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", raw_strip, re.IGNORECASE):
                filtered_blocks.append(raw_strip)

        # If no SQL blocks and no Obsidian/export blocks, LLM produced its final analysis!
        # (kecuali masih ada blok skill: lanjutkan turn agar konteks SKILL.md terpakai)
        if not filtered_blocks and not obsidian_blocks and not export_blocks and not skill_blocks:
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
        elif obsidian_blocks:
            header_text = "[Hasil Eksekusi Obsidian Vault]"
        if filtered_blocks and obsidian_blocks:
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

    return jsonify({
        "reply": final_reply,
        "dml_result": dml_result,
        "files": created_files,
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
            rows = q(f"SELECT p.PLANT_NAME, a.AREA_NAME, u.UNIT_NUM, u.UNIT_NAME "
                     f"FROM <DOMAIN>.PLANT_AREA_UNIT u "
                     f"JOIN <DOMAIN>.PLANT_AREA a ON u.AREA_ID=a.AREA_ID "
                     f"JOIN <DOMAIN>.PLANT p ON a.PLANT_ID=p.PLANT_ID "
                     f"ORDER BY p.PLANT_NAME, a.AREA_NAME, u.UNIT_NUM")
            headers = ["Plant", "Area", "Unit Num", "Unit Name"]
            return jsonify({"title": f"Plant Hierarchy Definition ({DOMAIN})", "headers": headers, "rows": rows or []})
        elif mode in ("staging_pending", "staging_audit"):
            # SMARTAI_* tables are optional; absence is not an error.
            if mode == "staging_pending":
                headers = ["Change ID", "Batch ID", "Type", "Entity", "Target Key", "Diff Summary", "Rule Check", "Status", "Proposed By", "Created At"]
                title = "Pending Staging Proposals (LNG.SMARTAI_STAGING)"
                sql = "SELECT CHANGE_ID, NVL(BATCH_ID, '-'), CHANGE_TYPE, TARGET_ENTITY, TARGET_KEY_VAL, DIFF_SUMMARY, ENGINEERING_RULE_CHECK, STATUS, PROPOSED_BY, CONVERT(VARCHAR, CREATED_AT, 120) FROM LNG.SMARTAI_STAGING WHERE STATUS = 'PROPOSED' ORDER BY CHANGE_ID DESC"
            else:
                headers = ["Audit ID", "Batch ID", "Change ID", "Action", "Table", "Record Key", "Executed By", "Status", "Executed At", "SPI Verified"]
                title = "Staging & Audit Log (LNG.SMARTAI_AUDIT)"
                sql = "SELECT TOP 100 AUDIT_ID, NVL(BATCH_ID, '-'), CHANGE_ID, ACTION_TYPE, TARGET_TABLE, RECORD_IDENTIFIER, EXECUTED_BY, EXECUTION_STATUS, CONVERT(VARCHAR, EXECUTED_AT, 120), NVL(SPI_VERIFIED, 1) FROM LNG.SMARTAI_AUDIT ORDER BY AUDIT_ID DESC"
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
                    rows = q(f"SELECT el.ENTITY_NAME, el.ENTITY_LEV, gp.PPAU_ID, NVL(u.UNIT_NUM, '-'), NVL(u.UNIT_NAME, '-'), gp.PRIVILEGY "
                             f"FROM <DOMAIN>.GROUP_PRIVILEGY gp "
                             f"JOIN SPI_DBAMN.ENTITY_LEVEL el ON el.ENTITY_ID = gp.ENTITY_ID "
                             f"LEFT JOIN <DOMAIN>.PLANT_AREA_UNIT u ON u.UNIT_ID = gp.PPAU_ID "
                             f"WHERE gp.GROUP_ID = {gid} AND gp.PPAU_ID = {pau} ORDER BY el.ENTITY_NAME")
                    rows = [[r[0], r[1], r[2], r[3], r[4], mode_map.get(str(r[5]), str(r[5]))] for r in (rows or [])]
                    headers = ["Activity", "Level", "PAU ID", "Unit Num", "Unit Name", "Mode"]
                    return jsonify({"title": f"Access Rights — {gname} @ PAU {pau} ({DOMAIN}.GROUP_PRIVILEGY, read-only)",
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
            rows = q(f"SELECT COLUMN_NAME FROM ALL_TAB_COLUMNS WHERE OWNER = '{DOMAIN}' AND TABLE_NAME = 'UDF_COMPONENT' AND COLUMN_NAME LIKE 'UDF\\_%' ESCAPE '\' ORDER BY COLUMN_NAME")
            return jsonify({"title": f"UDF Component fields ({DOMAIN}.UDF_COMPONENT)", "headers": ["UDF Column"], "rows": rows or []})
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
    'close': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="2" width="8" height="12" fill="#2a9d8f" stroke="#264653" stroke-width="1"/><line x1="10" y1="4" x2="15" y2="9" stroke="#e63946" stroke-width="2"/><line x1="15" y1="4" x2="10" y2="9" stroke="#e63946" stroke-width="2"/></svg>',
    'plant': '<svg class="spi-ic" viewBox="0 0 16 16" style="width:14px;height:14px"><path d="M2 14 L2 7 L5 7 L5 4 L7 4 L7 7 L10 7 L10 2 L12 2 L12 7 L14 7 L14 14 Z" fill="#1A2456" stroke="#0b1020" stroke-width="0.9"/><rect x="3.5" y="9" width="1.6" height="1.6" fill="#fff"/><rect x="6" y="9" width="1.6" height="1.6" fill="#fff"/><rect x="11" y="9" width="1.6" height="1.6" fill="#fff"/></svg>',
    'area': '<svg class="spi-ic" viewBox="0 0 16 16" style="width:12px;height:12px"><path d="M3 13 L3 6 L6 6 L6 3 L9 3 L9 6 L12 6 L12 13 Z" fill="#22C3E6" stroke="#0b1020" stroke-width="0.9"/><rect x="4.5" y="8" width="1.4" height="1.4" fill="#fff"/><rect x="7.2" y="8" width="1.4" height="1.4" fill="#fff"/><rect x="9.8" y="8" width="1.4" height="1.4" fill="#fff"/></svg>',
    'unit': '<svg class="spi-ic" viewBox="0 0 16 16" style="width:10px;height:10px"><path d="M4 12 L4 5 L7 5 L7 3 L10 3 L10 5 L12 5 L12 12 Z" fill="#F59E0B" stroke="#0b1020" stroke-width="0.9"/><rect x="5.5" y="7" width="1.2" height="1.2" fill="#fff"/><rect x="8.2" y="7" width="1.2" height="1.2" fill="#fff"/><rect x="5.5" y="9.5" width="1.2" height="1.2" fill="#fff"/><rect x="8.2" y="9.5" width="1.2" height="1.2" fill="#fff"/></svg>',
    'open_lower': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M1 4 L6 4 L8 6 L15 6 L15 14 L1 14 Z" fill="#ffd166" stroke="#e09f3e" stroke-width="1"/><path d="M8 13 L8 8 M5 10 L8 7 L11 10" stroke="#2a9d8f" stroke-width="2" fill="none"/></svg>',
    'reports': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="1" width="11" height="14" fill="#fff" stroke="#495057" stroke-width="1"/><path d="M5 8 L7 10 L12 5" stroke="#2a9d8f" stroke-width="2" fill="none"/></svg>',
    'ede': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="1" width="14" height="14" rx="1" fill="#fff" stroke="#4682B4" stroke-width="1.2"/><rect x="1" y="1" width="14" height="4" fill="#007acc"/><line x1="1" y1="8" x2="15" y2="8" stroke="#adb5bd"/><line x1="1" y1="11" x2="15" y2="11" stroke="#adb5bd"/><line x1="6" y1="5" x2="6" y2="15" stroke="#adb5bd"/><line x1="11" y1="5" x2="11" y2="15" stroke="#adb5bd"/></svg>',
    'index': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="1" width="12" height="14" rx="1" fill="#f8f9fa" stroke="#495057" stroke-width="1.2"/><rect x="13" y="2" width="3" height="2" fill="#e63946"/><rect x="13" y="5" width="3" height="2" fill="#ffd166"/><rect x="13" y="8" width="3" height="2" fill="#06d6a0"/><rect x="13" y="11" width="3" height="2" fill="#118ab2"/><line x1="3" y1="4" x2="10" y2="4" stroke="#495057"/><line x1="3" y1="7" x2="10" y2="7" stroke="#adb5bd"/><line x1="3" y1="10" x2="8" y2="10" stroke="#adb5bd"/></svg>',
    'spec': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="1" width="11" height="14" fill="#fff" stroke="#333" stroke-width="1.2"/><line x1="4" y1="4" x2="10" y2="4" stroke="#d90429" stroke-width="1.5"/><line x1="4" y1="7" x2="11" y2="7" stroke="#666"/><line x1="4" y1="9" x2="11" y2="9" stroke="#666"/><line x1="4" y1="11" x2="8" y2="11" stroke="#666"/><polygon points="12,11 15,14 14,15 11,12" fill="#d90429"/></svg>',
    'wiring': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="3" width="5" height="10" fill="#6c757d" stroke="#343a40" stroke-width="1"/><circle cx="3.5" cy="5.5" r="1" fill="#fff"/><circle cx="3.5" cy="8" r="1" fill="#fff"/><circle cx="3.5" cy="10.5" r="1" fill="#fff"/><path d="M6 5.5 C9 5.5, 10 4, 15 4" stroke="#007acc" stroke-width="1.8" fill="none"/><path d="M6 8 C9 8, 10 8, 15 8" stroke="#f77f00" stroke-width="1.8" fill="none"/><path d="M6 10.5 C9 10.5, 10 12, 15 12" stroke="#fcbf49" stroke-width="1.8" fill="none"/></svg>',
    'process': '<svg class="spi-ic" viewBox="0 0 16 16"><line x1="1" y1="11" x2="15" y2="11" stroke="#495057" stroke-width="2"/><circle cx="8" cy="5" r="4.5" fill="#52b788" stroke="#2d6a4f" stroke-width="1"/><line x1="8" y1="9.5" x2="8" y2="11" stroke="#2d6a4f" stroke-width="1.5"/><text x="8" y="7.5" font-size="5" font-family="Arial" font-weight="bold" fill="#fff" text-anchor="middle">P</text></svg>',
    'calc': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="2" y="1" width="12" height="14" rx="2" fill="#ced4da" stroke="#495057" stroke-width="1.2"/><rect x="4" y="3" width="8" height="3" fill="#343a40"/><line x1="5" y1="8" x2="7" y2="8" stroke="#007acc" stroke-width="1.5"/><line x1="9" y1="8" x2="11" y2="8" stroke="#007acc" stroke-width="1.5"/><line x1="5" y1="11" x2="7" y2="11" stroke="#333" stroke-width="1.5"/><line x1="9" y1="11" x2="11" y2="11" stroke="#2d6a4f" stroke-width="1.5"/></svg>',
    'loop': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M8 2 A6 6 0 1 1 3 6" fill="none" stroke="#00b4d8" stroke-width="2.2" stroke-linecap="round"/><polygon points="1,3 4,7 6,3" fill="#00b4d8"/></svg>',
    'hookup': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M2 13 L2 5 L7 5 L7 8 L13 8 L13 13" fill="none" stroke="#e09f3e" stroke-width="2"/><circle cx="13" cy="13" r="2" fill="#d90429"/><circle cx="2" cy="13" r="2" fill="#333"/><line x1="7" y1="5" x2="11" y2="2" stroke="#999" stroke-width="1.5"/></svg>',
    'binder': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="1" y="2" width="10" height="13" rx="1" fill="#1d3557" stroke="#0d1b2a" stroke-width="1"/><rect x="4" y="1" width="9" height="12" fill="#fff" stroke="#adb5bd" stroke-width="1"/><line x1="6" y1="4" x2="11" y2="4" stroke="#007acc"/><line x1="6" y1="7" x2="11" y2="7" stroke="#adb5bd"/><line x1="6" y1="9" x2="9" y2="9" stroke="#adb5bd"/></svg>',
    'calib': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6.5" fill="#f8f9fa" stroke="#343a40" stroke-width="1.3"/><line x1="8" y1="2" x2="8" y2="3.5" stroke="#333"/><line x1="14" y1="8" x2="12.5" y2="8" stroke="#333"/><line x1="2" y1="8" x2="3.5" y2="8" stroke="#333"/><line x1="8" y1="8" x2="11" y2="4.5" stroke="#d90429" stroke-width="1.5"/><circle cx="8" cy="8" r="1.5" fill="#333"/></svg>',
    'maint': '<svg class="spi-ic" viewBox="0 0 16 16"><path d="M3 13 L8 8 L10 10 L5 15 Z" fill="#6c757d"/><path d="M12 2 C10 2, 9 3, 9 4 L11 6 L8 9 L10 11 L13 8 L15 10 C16 9, 16 7, 15 5 C14 5, 13 6, 12 5 C11 4, 12 3, 12 2 Z" fill="#495057"/></svg>',
    'ddp': '<svg class="spi-ic" viewBox="0 0 16 16"><rect x="4" y="4" width="8" height="8" fill="#e9ecef" stroke="#343a40" stroke-width="1.2"/><line x1="1" y1="8" x2="4" y2="8" stroke="#d90429" stroke-width="1.2"/><line x1="12" y1="8" x2="15" y2="8" stroke="#d90429" stroke-width="1.2"/><line x1="1" y1="6" x2="1" y2="10" stroke="#d90429" stroke-width="1.2"/><line x1="15" y1="6" x2="15" y2="10" stroke="#d90429" stroke-width="1.2"/></svg>',
    'help': '<svg class="spi-ic" viewBox="0 0 16 16"><circle cx="8" cy="8" r="7" fill="#0077b6"/><text x="8" y="12" font-size="11" font-weight="bold" font-family="Arial" fill="#fff" text-anchor="middle">?</text></svg>',
}

CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:Tahoma,'Segoe UI',sans-serif;font-size:11px;background:#808080;
     height:100vh;display:flex;flex-direction:column;overflow:hidden;color:#000}
.menubar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;align-items:center;padding:1px 2px;position:relative;z-index:50}
.menuitem{padding:2px 8px;cursor:pointer;border:1px solid transparent;position:relative}
.menuitem:hover, .menuitem.active{background:#B6BDD2;border-color:#0A246A}
.menuitem .dd{display:none;position:absolute;left:0;top:100%;min-width:190px;background:#FFF;border:1px solid #0A246A;
     box-shadow:2px 2px 4px rgba(0,0,0,.3);z-index:150}
.menuitem.active .dd{display:block}
.dd div{padding:3px 18px;cursor:pointer}
.dd div:hover{background:#0A246A;color:#fff}
.dd div.dis{color:#999;cursor:default}
.dd div.dis:hover{background:#FFF;color:#999}
.dd div.ddsep{padding:0;height:1px;margin:3px 0;background:#C0C0C0;cursor:default}
.dd div.ddsep:hover{background:#C0C0C0}
.dd div.ddhead{font-weight:bold;color:#0A246A;cursor:default;padding:3px 10px;
   -webkit-user-select:none;user-select:none;-webkit-touch-callout:none;pointer-events:none}
.dd div.ddhead:hover{background:#FFF;color:#0A246A}
.menubar,.menubar .menuitem,.menubar .dd,.mob-drawer{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
.dd div.ddsep,.mob-sec-head{pointer-events:none;-webkit-user-select:none;user-select:none}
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
.tree-row:hover{background:#E8EEF7;border-color:#C5D5E8;}
.tree-row.sel, .node.sel{background:#96D5FC !important;color:#000000 !important;border-color:#62B8F6 !important;}
.tree .toggle{display:inline-flex;align-items:center;justify-content:center;width:14px;height:14px;font-size:10px;color:#444;flex-shrink:0;cursor:pointer;user-select:none;margin-right:2px;}
.tree .toggle.spacer{cursor:default;visibility:hidden;}
.node{display:inline-flex;align-items:center;gap:4px;padding:1px 3px;cursor:pointer;border:1px solid transparent;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:inherit;text-decoration:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;touch-action:manipulation;}
.node:hover{background:transparent;}
.node .ic{width:16px;display:inline-block;text-align:center;flex-shrink:0;}
.tree-filter-btn{background:none;border:none;color:#666;cursor:pointer;padding:0 3px;font-size:10px;margin-left:auto;flex-shrink:0;line-height:1;}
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
body.dark-theme .menuitem .dd {
  background: #252526 !important;
  border: 1px solid #4a4a4f !important;
  box-shadow: 2px 2px 8px rgba(0,0,0,.8) !important;
}
body.dark-theme .dd div {
  color: #f0f0f0 !important;
}
body.dark-theme .dd div:hover {
  background: #094771 !important;
  color: #ffffff !important;
}
body.dark-theme .dd div.dis {
  color: #9e9e9e !important;
}
body.dark-theme .dd div.dis:hover {
  background: #252526 !important;
  color: #9e9e9e !important;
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
body.dark-theme .spi-ic {
  filter: brightness(1.3) contrast(1.15) !important;
}
body.dark-theme .tbtn:disabled .spi-ic {
  opacity: 0.75 !important;
  filter: brightness(1.25) contrast(1.1) !important;
}
body.dark-theme .spi-ic [stroke="#333"],
body.dark-theme .spi-ic [stroke="#343a40"],
body.dark-theme .spi-ic [stroke="#495057"],
body.dark-theme .spi-ic [stroke="#264653"],
body.dark-theme .spi-ic [stroke="#212529"],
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
  display: flex;
  align-items: center;
  gap: 6px;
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
  
  body.dark-theme .dock-left,
  body.dark-theme .dock-right {
    background: #1e1e1e !important;
  }
}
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
input{flex:1;font-size:11px;padding:3px 5px;border:1px solid #7F9DB9;background:#fff}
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
      <div style="font-size:9px;opacity:0.7">Version 1.00<br>Tangguh LNG Mirror</div>
    </div>
    <div class="login-right">
      <form method="post" action="/login">
        <div class="row"><span>User:</span><input name="username" autofocus autocomplete="username" value="VIEWER"></div>
        <div class="row"><span>Password:</span><input type="password" name="password" autocomplete="current-password" value="123"></div>
        <div class="row"><span>Database:</span><input value="{{ profile }}" disabled class="ro"></div>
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
<title>SmartAI Instrumentation - {{ domain }}</title>
<script src="/static/htmx.min.js"></script>
<script>if(!window.htmx) document.write('<script src="https://unpkg.com/htmx.org@2.0.0"><\\/script>')</script>
<style>{{ css|safe }}</style>
<style>
#ctxMenu{position:fixed;display:none;z-index:1200;background:#fff;color:#1a2430;border:1px solid #c8d2de;border-radius:6px;box-shadow:0 6px 20px rgba(0,0,0,.28);min-width:230px;padding:4px 0;font-size:13px}
.dark-theme #ctxMenu{background:#1b2530;color:#dbe4ee;border-color:#35465a}
#ctxMenu button{display:block;width:100%;text-align:left;padding:7px 14px;background:none;border:0;cursor:pointer;white-space:nowrap}
#ctxMenu button:hover{background:#eef3fa}
.dark-theme #ctxMenu button:hover{background:#263342}
#ctxMenu .sep{height:1px;margin:4px 0;background:#e0e6ee}
#ctxMenu button.has-sub::after{content:'▸';float:right;color:#8a94a2}
#ctxMenu .dis{display:block;padding:7px 14px;color:#9aa4b0;white-space:nowrap}
.dark-theme #ctxMenu .dis{color:#5f6b78}
#ctxActions{position:fixed;display:none;z-index:1210;background:#fff;color:#1a2430;border:1px solid #c8d2de;border-radius:6px;box-shadow:0 6px 20px rgba(0,0,0,.28);min-width:300px;max-height:82vh;overflow:auto;padding:4px 0;font-size:13px}
.dark-theme #ctxActions{background:#1b2530;color:#dbe4ee;border-color:#35465a}
#ctxActions button{display:block;width:100%;text-align:left;padding:6px 14px;background:none;border:0;cursor:pointer;white-space:nowrap}
#ctxActions button:hover{background:#eef3fa}
.dark-theme #ctxActions button:hover{background:#263342}
#ctxActions .sep{height:1px;margin:4px 0;background:#e0e6ee}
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
</head><body>

<div class="menubar">
  <div class="menuitem">File<div class="dd">
    <div onclick="clearUnit()">{{ ic('open_lower') }}Open Lower Level...</div>
    <div onclick="msg('Print not configured')">Print</div>
    {% if sys_admin or proj_admin %}
    <div class="ddsep"></div>
    <div class="ddhead">Administration — System</div>
    <div onclick="openAdminModal('sys_users')">System Users (DBA/SA)</div>
    <div onclick="openAdminModal('sys_projects')">Domains &amp; Projects</div>
    <div onclick="openAdminModal('sys_site')">Administration Site</div>
    <div onclick="openAdminModal('sys_workstations')">Workstations</div>
    <div onclick="openAdminModal('sys_departments')">Departments</div>
    <div onclick="openAdminModal('sys_clients')">Clients</div>
    <div onclick="openAdminModal('sys_contractors')">Contractors</div>
    <div onclick="openAdminModal('sys_license')">License</div>
    <div onclick="openAdminModal('sys_modules')">Module Licenses</div>
    <div class="ddsep"></div>
    <div class="ddhead">Administration — Domain</div>
    <div onclick="openAdminModal('dom_definition')">Domain Definition...</div>
    <div onclick="openAdminModal('dom_users')">Domain Users</div>
    <div onclick="openAdminModal('dom_groups')">User Groups</div>
    <div onclick="openAdminModal('dom_access')">Access Rights...</div>
    <div onclick="openAdminModal('dom_hierarchy')">Plant Hierarchy</div>
    <div onclick="openAdminModal('dom_udt')">UDT Definitions</div>
    <div onclick="openAdminModal('dom_udf')">UDF Fields</div>
    <div onclick="openAdminModal('dom_audit')">Audit Trail</div>
    <div onclick="openAdminModal('staging_pending')">Staging Proposals</div>
    <div onclick="openAdminModal('staging_audit')">Staging &amp; Audit Log</div>
    {% endif %}
    <div class="ddsep"></div>
    <div onclick="location.href='/logout'">Log Out</div>
  </div></div>
  <div class="menuitem">Modules<div class="dd">
      <div onclick="openGrid('ede')">{{ ic('ede') }}Engineering Data Editor (EDE)</div>
      <div onclick="openGrid('tags')">{{ ic('index') }}Instrument Index (EDE)</div>
      <div onclick="openGrid('spec_plant')">{{ ic('spec') }}Specification</div>
      <div onclick="openGrid('cables_unit')">{{ ic('wiring') }}Wiring</div>
      <div onclick="openGrid('process_plant')">{{ ic('process') }}Process Data</div>
      <div class="dis">{{ ic('calc') }}Calculation</div>
      <div onclick="openGrid('drawings_plant')">{{ ic('loop') }}Loop Drawings</div>
      <div onclick="openGrid('hookups_plant')">{{ ic('hookup') }}Hook-Ups</div>
      <div class="dis">{{ ic('binder') }}Document Binder</div>
      <div class="dis">{{ ic('calib') }}Calibration</div>
      <div class="dis">{{ ic('maint') }}Maintenance</div>
      <div class="dis">{{ ic('ddp') }}DDP</div>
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
  <button class="tbtn" onclick="closeWorkspace()" title="Clear Workspace">{{ ic('close') }}Close</button>
  <button class="tbtn" onclick="clearUnit()">{{ ic('open_lower') }}Open lower...</button>
  <div class="sep"></div>
  <button class="tbtn" onclick="openGrid('ede')">{{ ic('ede') }}EDE</button>
  <button class="tbtn" onclick="openGrid('tags')">{{ ic('index') }}Index</button>
  <button class="tbtn" onclick="openGrid('spec_plant')">{{ ic('spec') }}Specificati...</button>
  <button class="tbtn" onclick="openGrid('cables_unit')">{{ ic('wiring') }}Wiring</button>
  <button class="tbtn" onclick="openGrid('process_plant')">{{ ic('process') }}Process Da...</button>
  <button class="tbtn" disabled>{{ ic('calc') }}Calculation</button>
  <button class="tbtn" onclick="openGrid('drawings_plant')">{{ ic('loop') }}Loop Dwgs</button>
  <button class="tbtn" onclick="openGrid('hookups_plant')">{{ ic('hookup') }}Hook-Ups</button>
  <button class="tbtn" disabled>{{ ic('binder') }}Document ...</button>
  <button class="tbtn" disabled>{{ ic('calib') }}Calibration</button>
  <button class="tbtn" disabled>{{ ic('maint') }}Maintenance</button>
  <button class="tbtn" disabled>{{ ic('ddp') }}DDP</button>
  <div class="sep"></div>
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
      <div class="mob-item" onclick="tgMobileMainMenu(false);msg('Print not configured')">&#128438; Print</div>
    </div>
    {% if sys_admin or proj_admin %}
    <div class="mob-sec">
      <div class="mob-sec-head">Administration — System</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_users')">System Users</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_projects')">Domains &amp; Projects</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_site')">Administration Site</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_workstations')">Workstations</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_departments')">Departments</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_clients')">Clients</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_contractors')">Contractors</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_license')">License</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('sys_modules')">Module Licenses</div>
      <div class="mob-sec-head">Administration — Domain</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_definition')">Domain Definition...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_users')">Domain Users</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_groups')">User Groups</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_access')">Access Rights...</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_hierarchy')">Plant Hierarchy</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_udt')">UDT Definitions</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_udf')">UDF Fields</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('dom_audit')">Audit Trail</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('staging_pending')">Staging Proposals</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openAdminModal('staging_audit')">Staging &amp; Audit Log</div>
    </div>
    {% endif %}
    <div class="mob-sec">
      <div class="mob-sec-head">Modules</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('cables_unit')">{{ ic('wiring') }} Wiring</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('ede')">{{ ic('ede') }} Engineering Data Editor (EDE)</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('tags')">{{ ic('index') }} Instrument Index</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('spec_plant')">{{ ic('spec') }} Specification</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('process_plant')">{{ ic('process') }} Process Data</div>
      <div class="mob-item dis">{{ ic('calc') }} Calculation</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('drawings_plant')">{{ ic('loop') }} Loop Drawings</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openGrid('hookups_plant')">{{ ic('hookup') }} Hook-Ups</div>
      <div class="mob-item dis">{{ ic('binder') }} Document Binder</div>
      <div class="mob-item dis">{{ ic('calib') }} Calibration</div>
      <div class="mob-item dis">{{ ic('maint') }} Maintenance</div>
      <div class="mob-item dis">{{ ic('ddp') }} DDP</div>
    </div>
    <div class="mob-sec">
      <div class="mob-sec-head">SmartAI</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);tgChat(true);">&#129302; AI Chat Assistant</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);tgChat(true);toggleChatKeySettings(true);">&#9881; Configure LLM Keys</div>
    </div>
    <div class="mob-sec">
      <div class="mob-sec-head">Tools & Window</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);tgMobileTree(true);">&#127795; Domain Explorer</div>
      <div class="mob-item" onclick="tgMobileMainMenu(false);openRefExplorer(true);">&#128193; Reference Explorer</div>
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
      <span class="pane-tab-label">&#128193; Domain Explorer</span>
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
        <span class="pane-tab-label">&#128193; Reference Explorer</span>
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
</div>

<script>
function msg(t){ document.getElementById('stmsg').textContent = t; }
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
      fetch('/api/tree/children?kind=' + encodeURIComponent(kind) + '&scope=' + encodeURIComponent(scope))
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
      fetch('/api/tree/children?kind=' + encodeURIComponent(kind) + '&scope=' + encodeURIComponent(scope) + '&item=' + encodeURIComponent(id))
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
function toggleTheme(){
  var isDark = document.body.classList.toggle('dark-theme');
  if (isDark) document.documentElement.classList.add('dark-theme');
  else document.documentElement.classList.remove('dark-theme');
  localStorage.setItem('smartai_theme', isDark ? 'dark' : 'light');
  updateThemeBtn();
}
function updateThemeBtn(){
  var btn = document.getElementById('theme-btn');
  if (btn) {
    var isDark = document.body.classList.contains('dark-theme');
    btn.innerHTML = isDark ? '&#9728; Light' : '&#9790; Dark';
  }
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
  c.scrollTop = c.scrollHeight;
  return msgId;
}

function confirmStaging(changeId) {
  var actDiv = document.getElementById('staging-actions-' + changeId);
  if (actDiv) actDiv.innerHTML = '<span style="font-size:10px;color:#0A246A;font-weight:bold;">⏳ Memproses commit fisik & validasi SSOT...</span>';
  fetch('/api/staging/commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ change_id: changeId })
  })
  .then(function(r){ return r.json(); })
  .then(function(data){
    if (data.error) {
      if (actDiv) actDiv.innerHTML = '<span style="color:#D83B01;font-weight:bold;font-size:10px;">❌ Commit Gagal: ' + escapeHtml(data.error) + '</span>';
    } else {
      if (actDiv) actDiv.innerHTML = '<div style="font-size:11px;font-weight:bold;color:#107C41;">✅ Berhasil Diterapkan ke SSOT SPI (Audit #' + (data.audit_id || data.change_id || changeId) + ')<br><span style="font-size:9px;font-weight:normal;color:#444;">Status terverifikasi terbaca di DELL380/LNG.</span></div>';
      if (typeof refreshTree === 'function') refreshTree();
      refreshActiveWorkspaceGrid();
    }
  })
  .catch(function(err){
    if (actDiv) actDiv.innerHTML = '<span style="color:#D83B01;font-size:10px;">Network Error: ' + escapeHtml(err.message) + '</span>';
  });
}

function rejectStaging(changeId) {
  var actDiv = document.getElementById('staging-actions-' + changeId);
  if (actDiv) actDiv.innerHTML = '<span style="font-size:10px;color:#888;">Membatalkan usulan...</span>';
  fetch('/api/staging/reject', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ change_id: changeId, reason: 'Dibatalkan oleh Pengguna' })
  })
  .then(function(r){ return r.json(); })
  .then(function(data){
    if (actDiv) actDiv.innerHTML = '<span style="font-size:10px;color:#888;font-style:italic;">❌ Usulan perubahan #' + changeId + ' telah dibatalkan.</span>';
  })
  .catch(function(err){
    if (actDiv) actDiv.innerHTML = '<span style="color:#D83B01;font-size:10px;">Error: ' + escapeHtml(err.message) + '</span>';
  });
}

function deleteSingleChat(id){
  var el = document.getElementById('chat-msg-' + id);
  if (el) el.remove();
  chatHistory = chatHistory.filter(function(m){ return m.id !== id; });
}

function handleChatFilesSelected(files){
  if (!files || !files.length) return;
  for (var i = 0; i < files.length; i++) {
    (function(f){
      if (f.size > 20 * 1024 * 1024) {
        alert('File ' + f.name + ' melebihi batas 20MB.');
        return;
      }
      var reader = new FileReader();
      reader.onload = function(e){
        currentChatAttachments.push({
          id: Date.now() + Math.random(),
          name: f.name,
          type: f.type || 'application/octet-stream',
          size: f.size,
          data: e.target.result
        });
        renderChatAttachmentBar();
      };
      reader.readAsDataURL(f);
    })(files[i]);
  }
  var fileInp = document.getElementById('chat-file-input');
  if (fileInp) fileInp.value = '';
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

function formatMarkdown(text){
  if (!text) return '';
  var s = escapeHtml(text);
  var nl = String.fromCharCode(10);
  var bt = String.fromCharCode(96);
  var parts = s.split(bt + bt + bt);
  if (parts.length > 1) {
    var out = [];
    for (var i = 0; i < parts.length; i++) {
      if (i % 2 === 1) {
        var firstNl = parts[i].indexOf(nl);
        var code = firstNl > -1 ? parts[i].slice(firstNl + 1) : parts[i];
        out.push('<pre style="background:#252526;color:#d4d4d4;padding:6px;border-radius:3px;overflow-x:auto;font-family:Consolas,monospace;font-size:10px;margin:4px 0;"><code>' + code + '</code></pre>');
      } else {
        var inline = parts[i].split(bt);
        var inOut = [];
        for (var j = 0; j < inline.length; j++) {
          if (j % 2 === 1) {
            inOut.push('<code class="chat-code">' + inline[j] + '</code>');
          } else {
            var bParts = inline[j].split('**');
            var bOut = [];
            for (var k = 0; k < bParts.length; k++) {
              if (k % 2 === 1) bOut.push('<b>' + bParts[k] + '</b>');
              else bOut.push(bParts[k].split(nl).join('<br>'));
            }
            inOut.push(bOut.join(''));
          }
        }
        out.push(inOut.join(''));
      }
    }
    return out.join('');
  }
  var inline = s.split(bt);
  var inOut = [];
  for (var j = 0; j < inline.length; j++) {
    if (j % 2 === 1) {
      inOut.push('<code class="chat-code">' + inline[j] + '</code>');
    } else {
      var bParts = inline[j].split('**');
      var bOut = [];
      for (var k = 0; k < bParts.length; k++) {
        if (k % 2 === 1) bOut.push('<b>' + bParts[k] + '</b>');
        else bOut.push(bParts[k].split(nl).join('<br>'));
      }
      inOut.push(bOut.join(''));
    }
  }
  return inOut.join('');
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

  var msgId = chatMsgIdCounter++;
  appendChatMessage('user', text || '(Lampiran file)', attsToSend, msgId);
  chatHistory.push({ id: msgId, role: 'user', content: text, attachments: attsToSend });

  inp.value = '';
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
      appendChatMessage('system', 'Error: ' + data.error);
    } else {
      var reply = data.reply || 'No response';
      var asstId = chatMsgIdCounter++;
      appendChatMessage('assistant', reply, null, asstId, data.staging_proposal);
      chatHistory.push({ id: asstId, role: 'assistant', content: reply });
    }
    inp.focus();
  })
  .catch(function(err){
    inp.disabled = false;
    sendBtn.disabled = false;
    if (statusSpan) statusSpan.textContent = 'Ready';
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
        closeAllMenus();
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
function closeDlg(){ document.getElementById('dlgslot').innerHTML = ''; }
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
        '<div class="dt"><span>Administration</span>' +
        '<span class="x" onclick="closeDlg()" style="cursor:pointer;font-weight:bold;padding:0 4px;">&#10005;</span></div>' +
        '<div id="adm-req-note" style="display:none;padding:4px 10px 0;font-size:10px;color:#C00;"></div>' +
        '<div style="padding:10px;max-height:75vh;overflow:auto;" id="adm-body">Loading...</div>' +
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
  if (groupId) url += '&group_id=' + groupId;
  if (pauId) url += '&pau_id=' + pauId;
  fetch(url)
    .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
    .then(function(res){
      var d = res.d || {};
      if (!res.ok) { body.innerHTML = '<div style="color:#C00;padding:10px;">' + (d.error || 'Error') + '</div>'; return; }
      var rows = d.rows || [], heads = d.headers || [];
      var note = document.getElementById('adm-req-note');
      if (note) {
        if (mode === 'dom_access') {
          note.style.display = 'block';
          note.style.color = '#666';
          note.innerHTML = 'Read-only mirror of File &gt; Domain Definition... &gt; Access' +
            (groupId ? ' &#183; <a href="javascript:void(0)" onclick="loadAdminData(&#39;dom_access&#39;,&#39;&#39;,&#39;&#39;)">back to groups</a>' : '');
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
          html += '<tr style="cursor:' + (clickable ? 'pointer' : 'default') + ';"' +
            (clickable ? ' onclick="loadAdminData(&#39;dom_access&#39;,&#39;' + (groupId || r[0]) + '&#39;,&#39;' + (groupId ? r[0] : '') + '&#39;)"' : '') +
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
  'tags': { title: 'Instruments (Tags)', icon: '🏷️' },
  'loops': { title: 'Loops', icon: '🔄' },
  'cables_unit': { title: 'Cables', icon: '🔌' },
  'panels_cat': { title: 'Panels by Category', icon: '📁' },
  'uncoupled_cs_tags': { title: 'Uncoupled CS Tags', icon: '⚡' },
  'units_area': { title: 'Units', icon: '🏭' },
  'areas_plant': { title: 'Areas', icon: '🌐' },
  'loop_instruments': { title: 'Loop Instruments', icon: '🔄' },
  'tag_documents': { title: 'Tag Documents', icon: '📄' },
  'functional_req': { title: 'Functional Requirement', icon: '📄' },
  'loop_layout': { title: 'Loop Layouts', icon: '📄' },
  'spec_forms': { title: 'Specification Forms', icon: '📄' },
  'electrical_tags': { title: 'Electrical Tags', icon: '⚡' },
  'panels_jb': { title: 'Junction Box', icon: '📁' },
  'panels_mr': { title: 'Marshalling Rack', icon: '📁' },
  'panels_cab': { title: 'Cabinet', icon: '📁' },
  'panels_dp': { title: 'Device Panel', icon: '📁' },
  'panels_dcs': { title: 'DCS', icon: '📁' },
  'panels_plc': { title: 'PLC', icon: '📁' },
  'panels_safety': { title: 'Safety System Panel', icon: '📁' },
  'panels_telecom': { title: 'Telecom Panel', icon: '📁' },
  'panels_plant_loc': { title: 'Panels by Location', icon: '📁' },
  'panels_plant_cat': { title: 'Panels by Category', icon: '📁' },
  'cables_plant': { title: 'Cables', icon: '🔌' },
  'cross_cables_plant': { title: 'Cross Cables', icon: '🔗' },
  'drawings_plant': { title: 'Drawings', icon: '📁' },
  'telecom_plant': { title: 'Telecom Equipment', icon: '📁' },
  'proc_equip_plant': { title: 'Process Equipment', icon: '📁' },
  'lines_plant': { title: 'Lines', icon: '📁' },
  'fieldbus_plant': { title: 'Fieldbus Segments', icon: '📁' },
  'hookups_plant': { title: 'Hook-Ups', icon: '📁' },
  'pids_plant': { title: 'P&IDs', icon: '📁' },
  'controllers_plant': { title: 'Controllers', icon: '📁' },
  'dwg_blocks_plant': { title: 'Drawing Block Types', icon: '📁' },
  'elec_equip_plant': { title: 'Electrical Equipment', icon: '📁' },
  'test_equip_plant': { title: 'Test Equipment', icon: '📁' },
  'panels_loc': { title: 'Panels by Location', icon: '📁' },
  'cross_cables_unit': { title: 'Cross Cables', icon: '🔗' },
  'drawings_unit': { title: 'Drawings', icon: '📁' },
  'telecom_unit': { title: 'Telecom Equipment', icon: '📁' },
  'proc_equip_unit': { title: 'Process Equipment', icon: '📁' },
  'lines_unit': { title: 'Lines', icon: '📁' },
  'fieldbus_unit': { title: 'Fieldbus Segments', icon: '📁' },
  'pids_unit': { title: 'P&IDs', icon: '📁' },
  'controllers_unit': { title: 'Controllers', icon: '📁' },
  'dwg_blocks_unit': { title: 'Drawing Block Types', icon: '📁' },
  'elec_equip_unit': { title: 'Electrical Equipment', icon: '📁' },
  'test_equip_unit': { title: 'Test Equipment', icon: '📁' },
  'hookups_unit': { title: 'Hook-Ups', icon: '📁' },
  'ede': { title: 'Engineering Data Editor (EDE)', icon: '📊' }
};

function renderWorkspaceTabBar(){
  var bar = document.getElementById('workspace-tabbar');
  if (!bar) return;
  var html = '';
  workspaceTabs.forEach(function(t){
    var isActive = (t.id === activeTabId);
    html += '<div class="tab' + (isActive ? ' active' : '') + '" data-tid="' + escapeHtml(t.id) + '" onclick="switchWorkspaceTab(this.dataset.tid)">';
    html += '<span style="margin-right:4px;">' + (t.icon || '📑') + '</span>';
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

function switchWorkspaceTab(id){
  activeTabId = id;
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

var currentGridTarget = 'workspace';
function openGrid(kind, extra, customTitle, target){
  target = target || 'workspace';
  currentGridTarget = target;
  var meta = KIND_META[kind] || { title: kind, icon: '📊' };
  var title = customTitle || meta.title;
  var u = '/grid?kind=' + kind + (extra ? '&' + extra : '');
  var tabId = kind + (extra ? '_' + extra.replace(/[^a-zA-Z0-9]/g, '_') : '');
  openWorkspaceTab(tabId, title, u, meta.icon, true);
}
function activeGridCtx(){
  var ws = document.querySelector('#main #gridctx');
  if (ws) return { el: ws, target: 'workspace' };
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
          '<span style="font-size:12px;margin-right:3px;">&#9737;&#10005;</span>Clear Filter' +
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
  return '<select class="filter-val-input"><option value=""></option></select>' +
         '<span class="filter-val-clear" title="Clear" onclick="clearRowInput(this)">&#10005;</span>';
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
    html += '</select><span class="filter-val-clear" title="Clear" onclick="clearRowInput(this)">&#10005;</span>';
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
var SPI_REPORTS_TAG=['Instrument Index','Instrument Data Sheet','Specification Sheet','Loop Diagram','Hook-Up Drawing','Cable Schedule','I/O List','Wiring Report'];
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
var SPI_NEW_PANEL=['Junction Box...','Marshalling Rack...','Cabinet...','Device Panel...','DCS Panel...','PLC Panel...','Safety System Panel...','Telecom Panel...']; // TODO verifikasi live
var SPI_CTX={
  tags:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  tag_children:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  loop_instruments:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookup_tags:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  electrical_tags:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  functional_req:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  uncoupled_cs_tags:{n:0,a:0,r:0,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  instrument_tag:{n:SPI_NEW_TAG,a:'instrument_tag',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  loops:{n:['Instrument...'],a:'loop',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  loop_layout:{n:0,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  cables_unit:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cable_types:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cables_plant:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cross_cables_unit:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  cross_cables_plant:{n:SPI_NEW_CABLE,a:'cable',r:SPI_REPORTS_CABLE,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_jb:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_mr:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_cab:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_dp:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_dcs:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_plc:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_safety:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_telecom:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_cat:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_loc:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_plant_loc:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  panels_plant_cat:{n:SPI_NEW_PANEL,a:'junction_box',r:SPI_REPORTS_TAG,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  spec_forms:{n:SPI_NEW_SPEC,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  spec_plant:{n:SPI_NEW_SPEC,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  drawings_unit:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  drawings_plant:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  dwg_blocks_unit:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  dwg_blocks_plant:{n:SPI_NEW_DRAWING,a:0,r:0,p:0,d:0,x:0,fav:0,custom:1,filt:1,srt:1,ede:1},
  drawing_docs:{n:0,a:SPI_ACT_DRAWING_LEAF,r:SPI_REPORTS_DRAWING,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  datasheet_docs:{n:0,a:SPI_ACT_DRAWING_LEAF,r:SPI_REPORTS_DRAWING,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  tag_documents:{n:0,a:SPI_ACT_DRAWING_LEAF,r:SPI_REPORTS_DRAWING,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  pids_unit:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  pids_plant:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  pids_units:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  pids_areas:{n:SPI_NEW_PID,a:0,r:0,p:1,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  hookups_unit:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookups_plant:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookup_typical:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  hookup_types:{n:SPI_NEW_HOOKUP,a:SPI_ACT_HOOKUP,r:SPI_REPORTS_HOOKUP,p:1,d:1,x:1,fav:1,filt:1,srt:1,ede:1},
  controllers_unit:{n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
  controllers_plant:{n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1},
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
function ctxProfile(kind){ return SPI_CTX[kind] || {n:0,a:0,r:0,p:0,d:0,x:0,fav:1,filt:1,srt:1,ede:1}; }
function ctxBtn(label,fn,on){ return on ? '<button onclick="'+fn+'">'+label+'</button>' : '<span class="dis">'+label+'</span>'; }
function ctxSubBtn(label,key,on){ return on ? '<button class="has-sub" onclick="ctxShowSub(\''+key+'\')" onmouseenter="ctxShowSub(\''+key+'\')">'+label+'</button>' : '<span class="dis">'+label+'</span>'; }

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
  var pr = ctxProfile(kind);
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
  if(pr.custom){ items += '<span class="dis">&#11088; Add to Custom View</span>'; }
  else { items += ctxBtn('&#11088; Add to Favorites', 'ctxFav()', pr.fav); }
  if(fkind){ items += '<button onclick="ctxFilter()">&#9661; Filter</button>'; }
  else { items += '<button onclick="ctxFilterNode(&quot;' + kind + '&quot;,&quot;' + name.replace(/"/g,'') + '&quot;,' + id + ')">&#9661; Filter</button>'; }
  items += ctxBtn('&#8645; Sort', 'ctxSortToggle()', pr.srt);
  items += ctxBtn('&#128462; Show EDE', 'ctxShowEDE()', (pr.ede && EDE_TYPE_MAP[kind]) ? 1 : 0);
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
  if(/toggleItemNode|toggleFolderNode/.test(node.getAttribute('onclick')||'')){ return; } // folder grouping: bukan item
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
  if(/toggleItemNode|toggleFolderNode/.test(node.getAttribute('onclick')||'')){ return; } // folder grouping: tap = expand, bukan menu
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
  return {kind:ctxEl.dataset.kind, id:ctxEl.dataset.id, name:ctxEl.dataset.name||'', fk:fk, fs:fs};
}
var PROPS_KIND_MAP={loops:'loop',loop_layout:'loop',tags:'tag',tag_children:'tag',functional_req:'tag',electrical_tags:'tag',
  spec_forms:'spec',spec_plant:'spec',uncoupled_cs_tags:'cstag',
  panels_jb:'panel',panels_mr:'panel',panels_cab:'panel',panels_dp:'panel',panels_dcs:'panel',panels_edp:'panel',panels_telecom:'panel',panels_cat:'panel',panels_loc:'panel',ctrl_units:'panel',
  cables_unit:'cable',hookup_tags:'tag',
  drawings_unit:'drawing',drawings_plant:'drawing',drawing_docs:'drawing',datasheet_docs:'drawing',pids_unit:'drawing',pids_plant:'drawing',pids_units:'drawing',pids_areas:'drawing',
  hookup_typical:'hookup',hookups_unit:'hookup',hookups_plant:'hookup',
  controllers_unit:'controller',controllers_plant:'controller',ctrl_panels:'controller',
  lines_unit:'line',lines_plant:'line',proc_equip_unit:'equipment',proc_equip_plant:'equipment',equip_types:'equipment'};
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
function ctxFilterNode(kind,name,id){ hideCtx(); openFilterModal(kind,name,id); }
function ctxOpen(){
  var t=ctxTarget(); if(!t) return; hideCtx();
  var map={tags:'tags',loops:'loops',cables_unit:'cables_unit',cable_types:'cables_unit',panels_cat:'panels_cat',
    panels_jb:'panels_cat',panels_mr:'panels_cat',panels_cab:'panels_cat',panels_dp:'panels_cat',panels_dcs:'panels_cat',
    drawings_unit:'drawings_unit',drawing_types:'drawings_unit',drawing_docs:'drawings_unit',datasheets_unit:'drawings_unit',
    lines_unit:'lines_unit',line_types:'lines_unit',proc_equip_unit:'proc_equip_unit',equip_types:'proc_equip_unit',
    controllers_unit:'controllers_unit',ctrl_areas:'controllers_unit',ctrl_units:'controllers_unit',ctrl_panels:'controllers_unit',
    elec_equip_unit:'elec_equip_unit',elec_types:'elec_equip_unit',hookups_unit:'hookups_unit',hookup_types:'hookups_unit',
    pids_unit:'pids_unit'};
  var k=map[t.kind]||t.kind;
  window.location.href='/grid?kind='+encodeURIComponent(k);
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
  cables_unit:3,cable_types:3,
  panels_jb:41,panels_mr:4,panels_cab:4,panels_dp:4,panels_dcs:4,panels_cat:4,panels_edp:4,panels_telecom:4,panels_loc:4,
  ctrl_units:13,controllers_unit:13,controllers_plant:13,ctrl_panels:13,ctrl_areas:13,uncoupled_cs_tags:13,
  lines_unit:14,lines_plant:14,line_types:14,
  proc_equip_unit:2,equip_types:2,
  elec_equip_unit:150,elec_types:150,
  drawings_unit:116,drawings_plant:116,drawing_docs:116,datasheet_docs:116,pids_unit:116,pids_plant:116,
  hookup_typical:17,hookups_unit:17,hookups_plant:17,hookup_types:17
};
var EDE_META=null;
function _edeEsc(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function ctxShowEDE(){
  var t=ctxTarget(); if(!t) return;
  hideCtx();
  var defType=EDE_TYPE_MAP[t.kind]||0;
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
  var pr=ctxProfile(t.kind), list=null;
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
    else { h+='<button data-name="'+a.replace(/"/g,'&quot;')+'" onclick="ctxRun(this,\''+key+'\')">'+a+'</button>'; }
  }
  f.innerHTML=h; f.style.display='block';
  var m=document.getElementById('ctxMenu'); var mr=m.getBoundingClientRect();
  var fw=f.offsetWidth, fh=f.offsetHeight;
  var x=mr.right-2; if(x+fw>window.innerWidth-4) x=Math.max(2,mr.left-fw+2);
  var y=Math.min(mr.top, window.innerHeight-fh-4);
  f.style.left=Math.max(2,x)+'px'; f.style.top=Math.max(2,y)+'px';
}
function ctxRun(btn,key){
  var name=btn.getAttribute('data-name'); hideCtx();
  if(key==='a'){ toastMsg('SPI action: '+name+' — eksekusi menyusul'); }
  else if(key==='n'){ toastMsg('New '+name+' — eksekusi menyusul'); }
  else { toastMsg('Report: '+name+' — eksekusi menyusul'); }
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
    <form method="post" action="/props/loop/{{ oid }}" hx-post="/props/loop/{{ oid }}" hx-target="#dlgslot" style="margin:0;padding:8px;">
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
              <button type="button" class="tbtn" style="padding:1px 6px;">...</button>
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
          <button type="button" class="tbtn" style="min-width:60px;">&lt; Previous</button>
          <button type="button" class="tbtn" style="min-width:60px;">Next &gt;</button>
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

    <form method="post" action="/props/tag/{{ oid }}" hx-post="/props/tag/{{ oid }}" hx-target="#dlgslot" style="margin:0;padding:8px;">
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
                <select name="CHG_STATUS" style="width:100%;font-size:11px;padding:2px 4px;box-sizing:border-box;font-family:Tahoma;" {% if not admin %}disabled{% endif %}>
                  <option value="W" {% if f.CHG_STATUS=='W' %}selected{% endif %}>Working</option>
                  <option value="M" {% if f.CHG_STATUS=='M' %}selected{% endif %}>Modified</option>
                  <option value="A" {% if f.CHG_STATUS=='A' %}selected{% endif %}>Approved</option>
                  <option value="D" {% if f.CHG_STATUS=='D' %}selected{% endif %}>Deleted</option>
                </select>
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
          <button type="button" class="tbtn" style="min-width:60px;">&lt; Previous</button>
          <button type="button" class="tbtn" style="min-width:60px;">Next &gt;</button>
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
    app.run(host="0.0.0.0", port=8765, debug=False)
