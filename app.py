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

from spi_client import spi_query, load_env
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
            rows = q("SELECT SIGNAL_TYPE_ID, RTRIM(SIGNAL_TYPE_NAME) FROM <DOMAIN>.SIGNAL_TYPE WHERE SIGNAL_TYPE_NAME IS NOT NULL AND RTRIM(SIGNAL_TYPE_NAME) != '' AND RTRIM(SIGNAL_TYPE_NAME) != 'NULL' ORDER BY SIGNAL_TYPE_NAME")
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
    if uid and UNIT_RE.match(uid):
        session["unit"] = uid
        session["need_open"] = False
        if not session.get("plant_filter_cleared"):
            u_inf = unit_info(uid)
            if u_inf and u_inf.get("area"):
                session["plant_area_filter"] = [
                    {"prop": "Intermediate Plant Group Name", "op": "Is Equal To", "val": u_inf["area"], "comb": "AND"}
                ]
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
    'Intermediate Plant Group Note': "ISNULL(a.AREA_NOTE, '')",
    'Changed by': "ISNULL(a.AREA_NOTE, '')"
}

COL_MAP_UNIT = {
    'Lowest Plant Group Name': 'u.UNIT_NAME',
    'Lowest Plant Group Number': "ISNULL(u.UNIT_NUM, '')",
    'Changed by': "ISNULL(u.UNIT_NOTE, '')"
}

COL_MAP_LOOP = {
    'Loop Number': 'l.LOOP_NAME',
    'Service': "ISNULL(l.LOOP_SERV, '')",
    'Meas Var': "ISNULL(lp.LOOP_PROC_NAME, '')",
    'Type': "ISNULL(lt.LOOP_TYPE_NAME, '')",
    'Function': "ISNULL(lf.LOOP_FUNC_NAME, '')",
    'Criticality': "ISNULL(lc.CRITICALITY_NAME, '')"
}

COL_MAP_TAG = {
    'Tag Number': 'c.CMPNT_NAME',
    'Service': "ISNULL(c.CMPNT_SERV, '')",
    'Type': "ISNULL(it.FUNC_TYPE_NAME, '')",
    'Instrument Type': "ISNULL(it.FUNC_TYPE_NAME, '')",
    'Location': "ISNULL(loc.CMPNT_LOC_NAME, '')",
    'Instrument Location': "ISNULL(loc.CMPNT_LOC_NAME, '')",
    'Manufacturer': "ISNULL(mfr.CMPNT_MFR_NAME, '')",
    'Model': "ISNULL(md.CMPNT_MOD_NAME, '')",
    'I/O Type': "ISNULL(io.CMPNT_SYS_IO_TYPE_NAME, '')",
    'Criticality': "ISNULL(lc.CRITICALITY_NAME, '')"
}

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
    
    if target in ["areas", "plant"] or item_type == "area":
        session["plant_area_filter"] = rules
    elif target in ["units", "area"] or item_type == "unit":
        session[f"area_unit_filter_{scope_id}"] = rules
        session["last_area_filter_scope"] = scope_id
    elif target in ["loops", "unit_loops"] or item_type == "loop":
        session[f"unit_loop_filter_{scope_id}"] = rules
    elif target in ["tags", "instruments", "unit_tags"] or item_type in ["instrument", "tag"]:
        session[f"unit_tag_filter_{scope_id}"] = rules
    
    return jsonify({"ok": True, "target": target, "scope_id": scope_id, "rules": rules})

@app.post("/api/filter/clear")
def api_filter_clear():
    data = request.get_json(silent=True) or {}
    target = data.get("target", "")
    scope_id = str(data.get("scope_id", ""))
    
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
    
    return jsonify({"ok": True, "target": target, "scope_id": scope_id})

def get_loop_children_html(lid):
    comps = q(f"SELECT CMPNT_ID, RTRIM(CMPNT_NAME) FROM <DOMAIN>.COMPONENT WHERE LOOP_ID = {lid} ORDER BY CMPNT_NAME") or []
    dwgs = q(f"SELECT d.DWG_ID, RTRIM(d.DWG_NAME) FROM <DOMAIN>.LOOP_DRAWING ld JOIN <DOMAIN>.DRAWING d ON ld.DWG_ID = d.DWG_ID WHERE ld.LOOP_ID = {lid} AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != '' ORDER BY d.DWG_NAME") or []
    if not comps and not dwgs:
        return '<li class="tree-empty" style="padding:1px 18px;color:#888;font-style:italic;">(No child items)</li>'
    out = []
    for cid, cname in comps:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openPropsItem(\'tag\', {cid})"><span class="ic" title="Tag Member" style="color:#cc0000;">&#127991;</span>{cname}</span></div></li>')
    for did, dname in dwgs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dname}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📑\', true)"><span class="ic" title="Loop Drawing" style="color:#2d7d2d;">&#128196;</span>{dname}</span></div></li>')
    return "\n".join(out)

def get_tag_children_html(cid):
    seen = set()
    out = []
    # 1. Control system tags (with lock icon)
    cs = q(f"SELECT CS_TAG_ID, RTRIM(CS_TAG_NAME) FROM <DOMAIN>.CONTROL_SYSTEM_TAG WHERE CMPNT_ID = {cid} AND RTRIM(CS_TAG_NAME) != '' ORDER BY CS_TAG_NAME") or []
    for csid, csname in cs:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openPropsItem(\'cstag\', {csid})"><span class="ic" title="Control System Tag" style="color:#b8860b;">&#128274;</span>{csname}</span></div></li>')
    # 2. Process data / matching drawings
    pds = q(f"SELECT DISTINCT d.DWG_ID, d.DWG_NAME FROM <DOMAIN>.COMPONENT c JOIN <DOMAIN>.DRAWING d ON d.DWG_NAME LIKE RTRIM(c.CMPNT_NAME) + '%' WHERE c.CMPNT_ID = {cid} AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    for did, dname in pds:
        dclean = clean_val(dname)
        if dclean and dclean not in seen:
            seen.add(dclean)
            out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dclean}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📄\', true)"><span class="ic" title="Process Data" style="color:#2060a0;">&#128196;</span>{dclean}</span></div></li>')
    # 3. Specification sheets
    specs = q(f"SELECT DISTINCT s.DWG_ID, d.DWG_NAME FROM <DOMAIN>.SPEC_SHEET_DATA s JOIN <DOMAIN>.DRAWING d ON s.DWG_ID = d.DWG_ID WHERE s.CMPNT_ID = {cid} AND d.DWG_ID > 0 ORDER BY d.DWG_NAME") or []
    for did, dname in specs:
        dclean = clean_val(dname)
        if dclean and dclean not in seen:
            seen.add(dclean)
            out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openWorkspaceTab(\'dwg_{did}\', \'{dclean}\', \'/grid?kind=drawing_view&dwg_id={did}\', \'📄\', true)"><span class="ic" title="Specification Sheet" style="color:#2060a0;">&#128196;</span>{dclean}</span></div></li>')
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

def get_unit_loops_html(uid):
    loop_rules = session.get(f"unit_loop_filter_{uid}") or []
    l_where = build_filter_where(loop_rules, COL_MAP_LOOP)
    sql = f"SELECT TOP 100 LOOP_ID, RTRIM(LOOP_NAME) FROM <DOMAIN>.LOOP WHERE UNIT_ID={uid}"
    if l_where:
        sql += f" AND {l_where}"
    sql += " ORDER BY LOOP_NAME"
    loops = q(sql) or []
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
        out.append(f'<li><div class="tree-row"><span class="{tg_cls_l}" onclick="event.stopPropagation();toggleSubNode(this, \'loop\', {lid})">{tg_char_l}</span><span class="node" onclick="event.stopPropagation();selectLoopItem(this, {lid}, \'{lname}\')"><span class="ic" style="color:#004080;font-weight:bold;">&#10148;</span>{es_badge}{lname}</span></div>')
        out.append(f'<ul class="sub-tree" id="loop-children-{lid}" style="display:{disp_l};"{data_loaded}>{child_html}</ul></li>')
    return "\n".join(out)

def get_unit_tags_html(uid):
    tag_rules = session.get(f"unit_tag_filter_{uid}") or []
    t_where = build_filter_where(tag_rules, COL_MAP_TAG)
    sql = f"SELECT TOP 100 CMPNT_ID, RTRIM(CMPNT_NAME) FROM <DOMAIN>.COMPONENT WHERE UNIT_ID={uid}"
    if t_where:
        sql += f" AND {t_where}"
    sql += " ORDER BY CMPNT_NAME"
    tags = q(sql) or []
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
        out.append(f'<li><div class="tree-row"><span class="{tg_cls_t}" onclick="event.stopPropagation();toggleSubNode(this, \'tag\', {cid})">{tg_char_t}</span><span class="node" onclick="event.stopPropagation();selectTagItem(this, {cid}, \'{cname}\')"><span class="ic" style="color:#cc0000;">&#127991;</span>{cname}</span></div>')
        out.append(f'<ul class="sub-tree" id="tag-children-{cid}" style="display:{disp_t};"{data_loaded_t}>{child_html_t}</ul></li>')
    return "\n".join(out)

def get_unit_folders_html(uid, is_pre_expanded=False):
    loop_cnt_rows = q(f"SELECT COUNT(*) FROM <DOMAIN>.LOOP WHERE UNIT_ID={uid}")
    loop_cnt = int(loop_cnt_rows[0][0]) if loop_cnt_rows else 0

    tag_cnt_rows = q(f"SELECT COUNT(*) FROM <DOMAIN>.COMPONENT WHERE UNIT_ID={uid}")
    tag_cnt = int(tag_cnt_rows[0][0]) if tag_cnt_rows else 0

    cs_uncoupled_rows = q(f"SELECT COUNT(*) FROM <DOMAIN>.CONTROL_SYSTEM_TAG WHERE UNIT_ID={uid} AND (CMPNT_ID IS NULL OR CMPNT_ID = 0)")
    cs_uncoupled_cnt = int(cs_uncoupled_rows[0][0]) if cs_uncoupled_rows else 0

    panel_cnt_rows = q(f"SELECT COUNT(*) FROM <DOMAIN>.PANEL WHERE UNIT_ID={uid}")
    panel_cnt = int(panel_cnt_rows[0][0]) if panel_cnt_rows else 0

    cable_cnt_rows = q(f"SELECT COUNT(*) FROM <DOMAIN>.CABLE WHERE UNIT_ID={uid}")
    cable_cnt = int(cable_cnt_rows[0][0]) if cable_cnt_rows else 0

    out = []
    # 1. Functional Requirement Tags
    out.append('<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node" onclick="setCount(0);tgRow(this)"><span class="ic">&#128193;</span>Functional Requirement Tags</span></div></li>')

    # 2. Loops folder
    loop_tg = "toggle open" if is_pre_expanded else "toggle"
    loop_arrow = "&#9662;" if is_pre_expanded else "&#9656;"
    loop_disp = "block" if is_pre_expanded else "none"
    loop_loaded = ' data-loaded="true"' if is_pre_expanded else ''
    out.append(f'<li><div class="tree-row"><span class="{loop_tg}" onclick="event.stopPropagation();toggleSubNode(this, \'unit_loops\', {uid})">{loop_arrow}</span><span class="node" onclick="selectNode(this, \'loops\', \'unit={uid}\', {loop_cnt})"><span class="ic">&#128193;</span>Loops</span><button class="tree-filter-btn" title="Filter Loops" onclick="event.stopPropagation();openFilterModal(\'loops\', \'Loops\', {uid})">&#9661;</button></div>')
    out.append(f'<ul class="sub-tree" id="unit_loops-children-{uid}" style="display:{loop_disp};"{loop_loaded}>')
    if is_pre_expanded:
        out.append(get_unit_loops_html(uid))
    out.append('</ul></li>')

    # 3. Loop Layouts
    out.append('<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node" onclick="setCount(0);tgRow(this)"><span class="ic">&#128193;</span>Loop Layouts</span></div></li>')

    # 4. Instruments folder
    tag_tg = "toggle open" if is_pre_expanded else "toggle"
    tag_arrow = "&#9662;" if is_pre_expanded else "&#9656;"
    tag_disp = "block" if is_pre_expanded else "none"
    tag_loaded = ' data-loaded="true"' if is_pre_expanded else ''
    sel_cls = " sel" if is_pre_expanded else ""
    out.append(f'<li><div class="tree-row{sel_cls}"><span class="{tag_tg}" onclick="event.stopPropagation();toggleSubNode(this, \'unit_tags\', {uid})">{tag_arrow}</span><span class="node{sel_cls}" onclick="selectNode(this, \'tags\', \'unit={uid}\', {tag_cnt})"><span class="ic">&#128193;</span>Instruments</span><button class="tree-filter-btn" title="Filter Instruments" onclick="event.stopPropagation();openFilterModal(\'tags\', \'Instruments\', {uid})">&#9661;</button></div>')
    out.append(f'<ul class="sub-tree" id="unit_tags-children-{uid}" style="display:{tag_disp};"{tag_loaded}>')
    if is_pre_expanded:
        out.append(get_unit_tags_html(uid))
    out.append('</ul></li>')

    # 5. Specification Forms
    out.append('<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node" onclick="setCount(0);tgRow(this)"><span class="ic">&#128193;</span>Specification Forms</span></div></li>')

    # 6. Uncoupled CS Tags
    out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node" onclick="selectNode(this, \'uncoupled_cs_tags\', \'unit={uid}\', {cs_uncoupled_cnt})"><span class="ic">&#9889;</span>Uncoupled CS Tags</span><button class="tree-filter-btn" title="Filter Uncoupled CS Tags" onclick="event.stopPropagation();openFilterModal(\'uncoupled_cs_tags\', \'Uncoupled CS Tags\', {uid})">&#9661;</button></div></li>')

    # 7. Panels by Category
    out.append(f'<li><div class="tree-row"><span class="toggle" onclick="toggleFolderNode(this, \'panels-sub-{uid}\')">&#9656;</span><span class="node" onclick="selectNode(this, \'panels_cat\', \'unit={uid}\', {panel_cnt})"><span class="ic">&#128193;</span>Panels by Category</span><button class="tree-filter-btn" title="Filter Panels" onclick="event.stopPropagation();openFilterModal(\'panels_cat\', \'Panels by Category\', {uid})">&#9661;</button></div>')
    out.append(f'<ul id="panels-sub-{uid}" style="display:none">')
    panel_subcats = [
        ("panels_jb", "Junction Box"),
        ("panels_mr", "Marshalling Rack"),
        ("panels_cab", "Cabinet"),
        ("panels_dp", "Device Panel"),
        ("panels_dcs", "DCS"),
        ("panels_plc", "PLC"),
        ("panels_safety", "Safety System Panel"),
        ("panels_telecom", "Telecom Panel")
    ]
    for sub_kind, sub_name in panel_subcats:
        out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node leaf" onclick="event.stopPropagation();selectChildNode(this);openGrid(\'{sub_kind}\', \'unit={uid}\')"><span class="ic">&#128193;</span>{sub_name}</span></div></li>')
    out.append('</ul></li>')

    # 8. Cables
    out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node" onclick="selectNode(this, \'cables_unit\', \'unit={uid}\', {cable_cnt})"><span class="ic">&#128268;</span>Cables</span><button class="tree-filter-btn" title="Filter Cables" onclick="event.stopPropagation();openFilterModal(\'cables_unit\', \'Cables\', {uid})">&#9661;</button></div></li>')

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
               f'<span class="ic">&#127981;</span>{uname_item}</span>'
               f'<button class="tree-filter-btn" title="Filter Unit" onclick="event.stopPropagation();openFilterModal(\'unit\', \'Unit\', {uid_item})">&#9661;</button></div>')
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
    unit_where = build_filter_where(rules, COL_MAP_UNIT)
    sql = f"SELECT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.PLANT_AREA_UNIT u WHERE u.AREA_ID={aid}"
    if unit_where:
        sql += f" AND {unit_where}"
    sql += " ORDER BY u.UNIT_NAME"
    units = q(sql) or []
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

    # Default initial filter on plant: focused on active unit's area until Clear Filter is selected
    if "plant_area_filter" not in session and not session.get("plant_filter_cleared"):
        session["plant_area_filter"] = [
            {"prop": "Intermediate Plant Group Name", "op": "Is Equal To", "val": info["area"], "comb": "AND"}
        ]

    # Plant filter check
    plant_rules = session.get("plant_area_filter") or []
    has_plant_filter = bool(plant_rules)
    plant_filter_sql = build_filter_where(plant_rules, COL_MAP_AREA)

    area_sql = f"SELECT a.AREA_ID, RTRIM(a.AREA_NAME) FROM <DOMAIN>.PLANT_AREA a WHERE a.PLANT_ID={pid}"
    if plant_filter_sql:
        area_sql += f" AND {plant_filter_sql}"
    area_sql += " ORDER BY a.AREA_NAME"
    areas = q(area_sql) or []
    area_cnt = len(areas)

    out = ['<ul class="tree">']
    # Root: Domain Explorer
    out.append('<li><div class="tree-row"><span class="toggle open" onclick="tgRow(this)">&#9662;</span><span class="node open" onclick="tgRow(this)"><span class="ic">&#128193;</span>Domain Explorer</span></div><ul>')

    # Plant / Domain: LNG
    plant_funnel = '<span class="ic-filter-active" title="Filter applied on Plant">&#128065;</span>' if has_plant_filter else ''
    plant_filter_cls = " active-filter" if has_plant_filter else ""
    out.append(f'<li><div class="tree-row"><span class="toggle open" onclick="tgRow(this)">&#9662;</span><span class="node open" onclick="selectNode(this, \'areas_plant\', \'plant={pid}\', {area_cnt})"><span class="ic">&#127760;</span>{plant_funnel}{pname}</span><button class="tree-filter-btn{plant_filter_cls}" title="Filter Areas" onclick="event.stopPropagation();openFilterModal(\'plant\', \'Plant\', {pid})">&#9661;</button></div><ul>')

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

        out.append(f'<li><div class="tree-row"><span class="{tg_cls}" onclick="event.stopPropagation();toggleSubNode(this, \'area\', {aid_item})">{tg_char}</span><span class="node open" onclick="selectNode(this, \'units_area\', \'area={aid_item}\')"><span class="ic">&#127981;</span>{area_funnel}{aname_item}</span><button class="tree-filter-btn{area_filter_cls}" title="Filter Units" onclick="event.stopPropagation();openFilterModal(\'area\', \'Area\', {aid_item})">&#9661;</button></div>')
        out.append(f'<ul class="sub-tree" id="area-children-{aid_item}" style="display:{disp};">')

        if is_area_open:
            u_sql = f"SELECT u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.PLANT_AREA_UNIT u WHERE u.AREA_ID={aid_item}"
            if unit_filter_sql:
                u_sql += f" AND {unit_filter_sql}"
            u_sql += " ORDER BY u.UNIT_NAME"
            units = q(u_sql) or []
            for uid_item, uname_item in units:
                is_cur = (str(uid_item) == str(uid))
                out.append(render_unit_node_html(uid_item, uname_item, aid_item, aname_item, is_active=is_cur))

        out.append('</ul></li>')  # close Area

    # Plant-level folders parallel to Area: shown when Plant filter is clear!
    if not has_plant_filter:
        plant_folders = [
            ("Panels by Location", "panels_plant_loc"),
            ("Panels by Category", "panels_plant_cat"),
            ("Cables", "cables_plant"),
            ("Cross Cables", "cross_cables_plant"),
            ("Drawings", "drawings_plant"),
            ("Telecom Equipment", "telecom_plant"),
            ("Process Equipment", "proc_equip_plant"),
            ("Lines", "lines_plant"),
            ("Fieldbus Segments", "fieldbus_plant"),
            ("Hook-Ups", "hookups_plant"),
            ("P&IDs", "pids_plant"),
            ("Controllers", "controllers_plant"),
            ("Drawing Block Types", "dwg_blocks_plant"),
            ("Electrical Equipment", "elec_equip_plant"),
            ("Test Equipment", "test_equip_plant"),
        ]
        for dlabel, dkind in plant_folders:
            out.append(f'<li><div class="tree-row"><span class="toggle spacer">&nbsp;</span><span class="node" onclick="selectNode(this, \'{dkind}\', \'plant={pid}\')"><span class="ic">&#128193;</span>{dlabel}</span></div></li>')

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
            out.append(f'<li><div class="tree-row"><span class="node" onclick="setRefCnt({cnt});tgRow(this)"><span class="ic">&#128193;</span>{grp_name} ({cnt})</span></div>')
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
                         RTRIM(ISNULL(d.DWG_NUM, '')) AS [Document No],
                         ISNULL(RTRIM(d.DWG_DESC), '') AS [Description],
                         ISNULL(RTRIM(dt.DWG_TYPE_NAME), 'P&ID / Drawing') AS [Type],
                         RTRIM(c.CMPNT_NAME) AS [Tag Number]
                  FROM <DOMAIN>.COMPONENT c
                  JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
                  LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
                  WHERE 1=1 AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != ''
                  UNION
                  SELECT d.DWG_ID AS [DOC_ID],
                         RTRIM(d.DWG_NAME) AS [Document Name],
                         RTRIM(ISNULL(d.DWG_NUM, '')) AS [Document No],
                         ISNULL(RTRIM(d.DWG_DESC), '') AS [Description],
                         'Process Data' AS [Type],
                         RTRIM(c.CMPNT_NAME) AS [Tag Number]
                  FROM <DOMAIN>.COMPONENT c
                  JOIN <DOMAIN>.DRAWING d ON d.DWG_NAME LIKE RTRIM(c.CMPNT_NAME) + '%'
                  WHERE 1=1 AND d.DWG_ID > 0 AND RTRIM(d.DWG_NAME) != ''
                  UNION
                  SELECT d.DWG_ID AS [DOC_ID],
                         RTRIM(d.DWG_NAME) AS [Document Name],
                         RTRIM(ISNULL(d.DWG_NUM, '')) AS [Document No],
                         ISNULL(RTRIM(d.DWG_DESC), '') AS [Description],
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
                         RTRIM(ISNULL(d.DWG_NUM, '')) AS [Drawing Number],
                         ISNULL(RTRIM(d.DWG_DESC), '') AS [Description],
                         ISNULL(RTRIM(dt.DWG_TYPE_NAME), 'Drawing') AS [Type],
                         RTRIM(ISNULL(u.UNIT_NAME, '')) AS [Unit]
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
                         RTRIM(ISNULL(a.AREA_NOTE, '')) AS [Description],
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
                         RTRIM(ISNULL(u.UNIT_NOTE, '')) AS [Description]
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
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, '')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, 'Safety System')) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(ISNULL(psc.PANEL_SUB_CATEGORY_NAME, ISNULL(pt.PANEL_TYPE_NAME, 'Telecom'))) AS [Sub Category],
                         RTRIM(ISNULL(loc.PANEL_LOC_NAME, '')) AS [Location],
                         ISNULL(CONVERT(nvarchar(500), p.PANEL_NOTE), '') AS [Description]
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
                         RTRIM(d.DWG_TITLE) AS [Title],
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
                         RTRIM(l.FLUID) AS [Fluid]
                  FROM <DOMAIN>.LINE l
                  WHERE 1=1""",
        "cols": ["LINE_ID", "Line No", "Size", "Fluid"],
        "unit_col": None,
        "order": "l.LINE_NUM",
        "props": None
    },
    "telecom_plant": {
        "title": "Telecom Equipment",
        "sql": """SELECT t.PANEL_ID, RTRIM(t.PANEL_NAME) AS [Equipment Name],
                         RTRIM(t.PANEL_DESC) AS [Description]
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
                         RTRIM(ISNULL(h.HU_DESC, '')) AS [Description],
                         RTRIM(ISNULL(ht.HU_TYPE_NAME, '')) AS [Hook-Up Type]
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
                         RTRIM(ISNULL(sf.SPEC_DESC, '')) AS [Description],
                         RTRIM(ISNULL(sf.SPEC_FORM_REF, '')) AS [Reference]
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
                         RTRIM(ISNULL(pc.CASE_DESC, '')) AS [Description]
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
                         RTRIM(ISNULL(vqd.VIEW_QUERY_DESCRIPTION, '')) AS [Description]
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
                         RTRIM(d.DWG_TITLE) AS [Title]
                  FROM <DOMAIN>.DRAWING d
                  WHERE d.DWG_TYPE_ID=10""",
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
               ISNULL(RTRIM(it.FUNC_TYPE_NAME), ''), ISNULL(RTRIM(loc.CMPNT_LOC_NAME), ''),
               ISNULL(RTRIM(mfr.CMPNT_MFR_NAME), '')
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
        SELECT d.DWG_ID, RTRIM(d.DWG_NAME), RTRIM(d.DWG_NUM), RTRIM(d.DWG_DESC),
               ISNULL(RTRIM(dt.DWG_TYPE_NAME), 'P&ID / Drawing')
        FROM <DOMAIN>.COMPONENT c
        JOIN <DOMAIN>.DRAWING d ON c.DWG_ID=d.DWG_ID
        LEFT JOIN <DOMAIN>.DRAWING_TYPE dt ON d.DWG_TYPE_ID=dt.DWG_TYPE_ID
        WHERE c.CMPNT_ID={cid} AND RTRIM(d.DWG_NAME) != ''
        UNION ALL
        SELECT cd.CMPNT_DOC_ID, RTRIM(cd.DOCUMENT_NAME), '', RTRIM(cd.DOCUMENT_DESCRIPTION),
               'Reference Document'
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
        r = q(f"""SELECT TOP 1 l.LOOP_ID, RTRIM(l.LOOP_NAME), RTRIM(l.LOOP_NUM), RTRIM(l.LOOP_SUFF),
                         RTRIM(l.LOOP_SERV), RTRIM(l.OLD_LOOP_NAME),
                         RTRIM(lp.LOOP_PROC_NAME), RTRIM(lt.LOOP_TYPE_NAME), RTRIM(lf.LOOP_FUNC_NAME),
                         RTRIM(lc.CRITICALITY_NAME), RTRIM(e.EQUIP_NAME), RTRIM(d.DWG_NAME),
                         CAST(l.LOOP_NOTE AS NVARCHAR(MAX)),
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
                  WHERE l.LOOP_ID={oid}""")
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
        return render_tpl(PROPS_LOOP_HTML, oid=oid, f=f, admin=admin, domain=DOMAIN, saved=False,
                          loop_procs=ensure_option_present(get_ref_options("loop_proc"), f.get("LOOP_PROC_ID"), f.get("LOOP_PROC_NAME")),
                          loop_types=ensure_option_present(get_ref_options("loop_type"), f.get("LOOP_TYPE_ID"), f.get("LOOP_TYPE_NAME")),
                          loop_funcs=ensure_option_present(get_ref_options("loop_func"), f.get("LOOP_FUNC_ID"), f.get("LOOP_FUNC_NAME")),
                          loop_criticalities=ensure_option_present(get_ref_options("criticality"), f.get("LOOP_CRITICALITY_ID"), f.get("CRITICALITY_NAME")),
                          drawings=ensure_option_present(get_ref_options("drawings", uid), f.get("DWG_ID"), f.get("DWG_NAME")),
                          equipments=ensure_option_present(get_ref_options("equipments", uid), f.get("LOOP_EQUIP_ID"), f.get("EQUIP_NAME")))

    elif kind == "tag":
        r = q(f"""SELECT TOP 1 c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV), RTRIM(l.LOOP_NAME),
                         c.LOOP_ID,
                         RTRIM(it.FUNC_TYPE_NAME), RTRIM(loc.CMPNT_LOC_NAME), RTRIM(io.CMPNT_SYS_IO_TYPE_NAME),
                         RTRIM(cert.CMPNT_CERTIF_NAME), RTRIM(mfr.CMPNT_MFR_NAME), RTRIM(md.CMPNT_MOD_NAME),
                         RTRIM(line.LINE_NUM), RTRIM(d.DWG_NAME),
                         c.REQUIRES_POWER_SUPPLY, RTRIM(c.ON_SIGNAL_STATE_DESC), RTRIM(c.OFF_SIGNAL_STATE_DESC),
                         RTRIM(c.OLD_CMPNT_NAME), c.CMPNT_SEQ, CAST(c.CMPNT_NOTE AS NVARCHAR(MAX)),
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
                  WHERE c.CMPNT_ID={oid}""")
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
                          lines=ensure_option_present(get_ref_options("lines", uid), f.get("LINE_ID"), f.get("LINE_NUM")))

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
                "CHG_DATE=GETDATE()"
            ]
            if proc_id.isdigit(): sets.append(f"LOOP_PROC_ID={proc_id}")
            if type_id.isdigit(): sets.append(f"LOOP_TYPE_ID={type_id}")
            if func_id.isdigit(): sets.append(f"LOOP_FUNC_ID={func_id}")
            if crit_id.isdigit(): sets.append(f"LOOP_CRITICALITY_ID={crit_id}")
            if dwg_id.isdigit(): sets.append(f"DWG_ID={dwg_id}")
            if equip_id.isdigit(): sets.append(f"LOOP_EQUIP_ID={equip_id}")

            sql = f"UPDATE <DOMAIN>.LOOP SET {', '.join(sets)} WHERE LOOP_ID={lid}"
            q_exec(sql)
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
                "CHG_DATE=GETDATE()"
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
            append_audit("COMPONENT", cid, {"CMPNT_NAME": name, "CMPNT_SERV": serv, "CMPNT_NOTE": note})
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
                "CHG_DATE=GETDATE()"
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


SYSTEM_PROMPT_TEMPLATE = """You are SmartAI Assistant, an expert Instrumentation & Control (I&C) engineering AI assistant integrated directly into SmartAI for Tangguh LNG.
SSOT Database: SQL Server DELL380, Database CLIENT, Domain {domain}.
User: {user} | Write Permission: {admin_status} | System Admin: {sys_admin_status} | Domain Admin: {proj_admin_status}.

STRUKTUR DATABASE UTAMA TANGGUH ({domain}):
- Area: {domain}.PLANT_AREA (kolom: AREA_ID, AREA_NAME, AREA_NOTE). Area proyek: E-EXISTING, L-PRODUCT LOADING, R-ONSHORE RECEIVING FACILITY, S-PRODUCT STORAGE, T-LNG TRAIN, U-UTILITIES, X-INFRASTRUCTURE.
  Query: SELECT AREA_NAME FROM {domain}.PLANT_AREA WHERE AREA_ID NOT IN (0, 1)
- Unit: {domain}.PLANT_AREA_UNIT (kolom: UNIT_ID, UNIT_NAME, UNIT_NUM, AREA_ID). Contoh: 010, 011, 016, 021, 022, 023, 043, 161, 162.
  Query: SELECT u.UNIT_NAME, a.AREA_NAME FROM {domain}.PLANT_AREA_UNIT u JOIN {domain}.PLANT_AREA a ON u.AREA_ID=a.AREA_ID WHERE u.AREA_ID NOT IN (0,1)
- Tag / Instrumen: {domain}.COMPONENT (kolom: CMPNT_ID, CMPNT_NAME, CMPNT_SERV, UNIT_ID, LOOP_ID, CMPNT_TYPE_ID, CMPNT_MFR_ID, DWG_ID, LINE_ID, EQUIP_ID)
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
- Drawing P&ID: {domain}.DRAWING (kolom: DWG_ID, DWG_NAME, DWG_TITLE)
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
    vault_base = "C:/Users/Putri/AI OS/Hermes Brain"
    raw_dir = os.path.join(vault_base, "0-raw")
    os.makedirs(raw_dir, exist_ok=True)

    now = datetime.datetime.now()
    ts_str = now.strftime("%Y-%m-%d-%H-%M")
    filename = f"{ts_str}.md"
    filepath = os.path.join(raw_dir, filename)
    counter = 1
    while os.path.exists(filepath):
        filename = f"{ts_str}-{counter}.md"
        filepath = os.path.join(raw_dir, filename)
        counter += 1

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
"""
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
        import sqlite3
        conn = sqlite3.connect('C:/Users/Putri/AppData/Roaming/9router/db/data.sqlite')
        cur = conn.cursor()
        cur.execute("SELECT key FROM apiKeys WHERE isActive=1 LIMIT 1")
        row = cur.fetchone()
        conn.close()
        return row[0] if row else ""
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
        proj_admin_status=proj_admin_status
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

        # Extract SQL blocks (strip obsidian and export blocks first)
        reply_for_sql = re.sub(r"```(?:obsidian:save|obsidian|file:export|export)\s*[\s\S]*?```", "", reply, flags=re.IGNORECASE)
        exec_blocks = re.findall(r"```(?:sql:execute|sql)?\s*([\s\S]*?)```", reply_for_sql, re.IGNORECASE)
        filtered_blocks = []
        for b in exec_blocks:
            raw = b.strip()
            if re.search(r"\b(SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", raw, re.IGNORECASE):
                filtered_blocks.append(raw)

        if not filtered_blocks and not obsidian_blocks and not export_blocks:
            raw_strip = reply_for_sql.strip()
            if re.match(r"^(?:SELECT|UPDATE|INSERT|DELETE|ALTER|DROP|CREATE|MERGE|EXEC)\b", raw_strip, re.IGNORECASE):
                filtered_blocks.append(raw_strip)

        # If no SQL blocks and no Obsidian/export blocks, LLM produced its final analysis!
        if not filtered_blocks and not obsidian_blocks and not export_blocks:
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
            stmts = [s.strip() for s in blk.split(";") if s.strip()]
            for s in stmts:
                s_clean = auto_qualify(s, DOMAIN)
                is_select = s_clean.strip().upper().startswith("SELECT")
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
    return jsonify(staging_engine.get_pending_proposals())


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
    return jsonify(staging_engine.get_audit_history(limit))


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
            rows = q(f"SELECT u.USER_ID, u.IN_USER_NAME, ISNULL(g.USER_GROUP_NAME, '-'), ISNULL(pu.PROJECT_ADMIN_FLG, '0') "
                     f"FROM <DOMAIN>.INTOOLS_USER u "
                     f"LEFT JOIN <DOMAIN>.PROJECT_USER pu ON u.USER_ID=pu.USER_ID "
                     f"LEFT JOIN <DOMAIN>.USER_GROUP g ON pu.GROUP_ID=g.GROUP_ID "
                     f"ORDER BY u.USER_ID")
            headers = ["User ID", "SPI Username", "User Group", "Domain Admin Flag"]
            return jsonify({"title": f"Domain Users ({DOMAIN}.INTOOLS_USER & PROJECT_USER)", "headers": headers, "rows": rows or []})
        elif mode == "dom_groups":
            rows = q(f"SELECT GROUP_ID, USER_GROUP_NAME, ISNULL(GROUP_LEVEL, ''), ISNULL(GROUP_NOTE, '') FROM <DOMAIN>.USER_GROUP ORDER BY GROUP_ID")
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
        elif mode == "staging_pending":
            rows = q("SELECT CHANGE_ID, ISNULL(BATCH_ID, '-'), CHANGE_TYPE, TARGET_ENTITY, TARGET_KEY_VAL, DIFF_SUMMARY, ENGINEERING_RULE_CHECK, STATUS, PROPOSED_BY, CONVERT(VARCHAR, CREATED_AT, 120) FROM LNG.SMARTAI_STAGING WHERE STATUS = 'PROPOSED' ORDER BY CHANGE_ID DESC")
            headers = ["Change ID", "Batch ID", "Type", "Entity", "Target Key", "Diff Summary", "Rule Check", "Status", "Proposed By", "Created At"]
            return jsonify({"title": "Pending Staging Proposals (LNG.SMARTAI_STAGING)", "headers": headers, "rows": rows or []})
        elif mode == "staging_audit":
            rows = q("SELECT TOP 100 AUDIT_ID, ISNULL(BATCH_ID, '-'), CHANGE_ID, ACTION_TYPE, TARGET_TABLE, RECORD_IDENTIFIER, EXECUTED_BY, EXECUTION_STATUS, CONVERT(VARCHAR, EXECUTED_AT, 120), ISNULL(SPI_VERIFIED, 1) FROM LNG.SMARTAI_AUDIT ORDER BY AUDIT_ID DESC")
            headers = ["Audit ID", "Batch ID", "Change ID", "Action", "Table", "Record Key", "Executed By", "Status", "Executed At", "SPI Verified"]
            return jsonify({"title": "Staging & Audit Log (LNG.SMARTAI_AUDIT)", "headers": headers, "rows": rows or []})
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
.node{display:inline-flex;align-items:center;gap:4px;padding:1px 3px;cursor:pointer;border:1px solid transparent;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:inherit;text-decoration:none;}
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
  top: 0;
  left: 0;
  bottom: 0;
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
    top: 0;
    left: 0;
    bottom: 0;
    width: 84% !important;
    max-width: 320px !important;
    min-width: 260px !important;
    z-index: 100;
    background: #ECE9D8;
    box-shadow: 4px 0 20px rgba(0,0,0,0.5);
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
    top: 0;
    right: 0;
    bottom: 0;
    width: 84% !important;
    max-width: 320px !important;
    min-width: 260px !important;
    z-index: 100;
    background: #ECE9D8;
    box-shadow: -4px 0 20px rgba(0,0,0,0.5);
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
      <div onclick="tgChat()">AI Chat Assistant</div>
      <div onclick="openFilterModal('loops', 'Loops')">Filter Definition...</div>
    </div></div>
    {% if sys_admin or proj_admin %}
    <div class="menuitem">Administration<div class="dd">
      <div onclick="openAdminModal('sys_users')">&#128101; System Users</div>
      <div onclick="openAdminModal('sys_projects')">&#127969; Domains & Projects</div>
      <div onclick="openAdminModal('dom_users')">&#128100; Domain Users</div>
      <div onclick="openAdminModal('dom_groups')">&#128276; User Groups</div>
      <div onclick="openAdminModal('dom_hierarchy')">&#127968; Plant Hierarchy</div>
      <div onclick="openAdminModal('staging_pending')">&#128221; Staging Proposals</div>
      <div onclick="openAdminModal('staging_audit')">&#128203; Staging & Audit Log</div>
    </div></div>
    {% endif %}
    <div class="menuitem">Window<div class="dd">
      <div onclick="tgPane('leftdock')">Domain Explorer</div>
      <div onclick="openRefExplorer()">Reference Explorer</div>
      <div onclick="tgChat()">AI Chat Assistant</div>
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
  <button class="tbtn" id="btn-chat-toolbar" onclick="tgChat()" title="SmartAI Chat Assistant">&#129302; AI Chat</button>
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
  if (window.innerWidth <= 900) {
    closeMobileDrawers();
  }
  if (kind) {
    if (kind === 'areas_plant') { activeFilterKind = 'areas'; }
    else if (kind === 'units_area') { activeFilterKind = 'units'; }
    else { activeFilterKind = kind; }
    openGrid(kind, params);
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
  if (window.innerWidth <= 900) {
    closeMobileDrawers();
  }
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
function openPropsItem(props, id){
  if (props === 'loop') openLoop(id);
  else if (props === 'tag') openTag(id);
  else if (props === 'cstag') openCSTag(id);
}
function closeDlg(){ document.getElementById('dlgslot').innerHTML = ''; }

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
    // Fallback to server-rendered admin data
    htmx.ajax('GET', '/api/admin/data?mode=' + mode, '#dlgslot');
    return;
  }
  document.getElementById('dlgslot').innerHTML = modalHtml;
  if (mode === 'staging_pending') refreshStagingPending();
  else if (mode === 'staging_audit') refreshStagingAudit();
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
  'tags': { title: 'Instruments (Tags)', icon: '🏷️' },
  'loops': { title: 'Loops', icon: '🔄' },
  'cables_unit': { title: 'Cables', icon: '🔌' },
  'panels_cat': { title: 'Panels by Category', icon: '📁' },
  'uncoupled_cs_tags': { title: 'Uncoupled CS Tags', icon: '⚡' },
  'units_area': { title: 'Units', icon: '🏭' },
  'areas_plant': { title: 'Areas', icon: '🌐' },
  'loop_instruments': { title: 'Loop Instruments', icon: '🔄' },
  'tag_documents': { title: 'Tag Documents', icon: '📄' }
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

function openGrid(kind, extra, customTitle){
  var meta = KIND_META[kind] || { title: kind, icon: '📊' };
  var title = customTitle || meta.title;
  var tabId = kind + (extra ? '_' + extra.replace(/[^a-zA-Z0-9]/g, '_') : '');
  var u = '/grid?kind=' + kind + (extra ? '&' + extra : '');
  openWorkspaceTab(tabId, title, u, meta.icon, true);
}

function selectUnit(uid, uname, aname, el){
  document.querySelectorAll('.unit-node').forEach(function(n){ n.classList.remove('active-unit'); });
  if (el) el.classList.add('active-unit');
  fetch('/api/select_unit', {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'unit_id=' + encodeURIComponent(uid)
  }).then(function(){
    openGrid('tags', 'unit=' + uid, (uname ? 'Tags (' + uname + ')' : 'Instruments'));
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
    openWorkspaceTab('tags_unit_' + curUnit, 'Instruments (Tags)', '/grid?kind=tags&unit=' + curUnit, '🏷️', false);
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

function toggleFolderNode(el, folderId){
  var f = document.getElementById(folderId);
  if (!f) return;
  var isOpen = (f.style.display !== 'none');
  if (isOpen) {
    f.style.display = 'none';
    el.innerHTML = '&#9656;';
    el.classList.remove('open');
  } else {
    f.style.display = 'block';
    el.innerHTML = '&#9662;';
    el.classList.add('open');
  }
}

function selectUnitNode(el, uid, uname, aname){
  if (window.innerWidth <= 900) closeMobileDrawers();
  document.querySelectorAll('#leftdock .node.sel').forEach(function(n){ n.classList.remove('sel'); });
  if (el) el.classList.add('sel');
  fetch('/api/select_unit', {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'unit_id=' + encodeURIComponent(uid)
  }).then(function(){
    var sub = document.getElementById('unit-children-' + uid);
    if (sub && sub.style.display === 'none') {
      var row = sub.previousElementSibling;
      var tg = row ? row.querySelector('.toggle') : null;
      if (tg) toggleSubNode(tg, 'unit', uid);
    }
    openGrid('tags', 'unit=' + uid, (uname ? 'Tags (' + uname + ')' : 'Instruments'));
    var hPath = document.getElementById('header-unit-path');
    if (hPath) hPath.textContent = '{{ domain }} \\ ' + (aname || 'AREA') + ' \\ ' + uname;
  });
}

function selectLoopItem(el, lid, lname, count){
  selectChildNode(el, count);
  showLoopDetail(lid, lname);
  openWorkspaceTab('loop_' + lid, 'Loop ' + lname, '/grid?kind=loop_instruments&loop_id=' + lid, '🔄', true);
}

function selectTagItem(el, cid, cname, count){
  selectChildNode(el, count);
  showTagDetail(cid, cname);
  openPropsItem('tag', cid);
}

// ------------------------------------------------------------ Filter Definition Modal Dialog (SPI Desktop clone)
var FILTER_PROP_MAP = {
  'Area': ['Changed by', 'Intermediate Plant Group Name', 'Intermediate Plant Group Note'],
  'Unit': ['Lowest Plant Group Name', 'Lowest Plant Group Number', 'Changed by'],
  'Loop': ['Loop Number', 'Service', 'Meas Var', 'Type', 'Function', 'Criticality'],
  'Instrument': ['Tag Number', 'Service', 'Type', 'Location', 'Manufacturer', 'Model'],
  'Control System Tag': ['CS Tag Name', 'Description', 'Card I/O Type', 'Channel'],
  'Panel': ['Panel Name', 'Category', 'Location', 'Description'],
  'Cable': ['Cable No', 'Description', 'Length']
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
  curFilterConfig.scopeId = unitOrAreaId || '';
  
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
  var props = FILTER_PROP_MAP[curFilterConfig.currentType] || ['Name'];
  if (curFilterConfig.currentType === 'Area') {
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
        '<button type="button" class="filter-top-btn" onclick="clearFilterAction()" title="Clear active filter">' +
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
            '<label style="color:#888;"><input type="checkbox" disabled> Current lowest plant hierarchy level</label>' +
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
    '<select class="filter-prop-select">' + propOpts + '</select>' +
    '<select class="filter-op-select">' + opOpts + '</select>' +
    '<div class="filter-val-wrap">' +
      '<input type="text" class="filter-val-input" value="' + (val ? val.replace(/"/g, '&quot;') : '') + '">' +
      '<span class="filter-val-clear" title="Clear text" onclick="clearRowInput(this)">&#10005;</span>' +
    '</div>' +
    '<select class="filter-comb-select">' +
      '<option value="AND"' + combAndSel + '>And</option>' +
      '<option value="OR"' + combOrSel + '>Or</option>' +
    '</select>' +
    '<button type="button" class="btn-filter-del" title="Remove row" onclick="removeFilterConditionRow(this)">&#10005;</button>' +
  '</div>';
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

function executeFilter(){
  var container = document.getElementById('filter_rows_container') || document.getElementById('filter-rows-container');
  if (!container) return;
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
    closeDlg();
    htmx.ajax('GET', '/api/tree', '#treebody');
    var gctx = document.getElementById('gridctx');
    if (gctx) {
      var k = gctx.dataset.kind;
      if ((curFilterConfig.target === 'plant' && k === 'areas_plant') ||
          (curFilterConfig.target === 'area' && k === 'units_area') ||
          (curFilterConfig.target === 'loops' && k === 'loops') ||
          (curFilterConfig.target === 'tags' && k === 'tags')) {
        openGrid(k);
      }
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
    closeDlg();
    htmx.ajax('GET', '/api/tree', '#treebody');
    var gctx = document.getElementById('gridctx');
    if (gctx) {
      var k = gctx.dataset.kind;
      if ((curFilterConfig.target === 'plant' && k === 'areas_plant') ||
          (curFilterConfig.target === 'area' && k === 'units_area') ||
          (curFilterConfig.target === 'loops' && k === 'loops') ||
          (curFilterConfig.target === 'tags' && k === 'tags')) {
        openGrid(k);
      }
    }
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
    {% for c in cols %}<th onclick="openGrid('{{ kind }}', 'unit={{ unit }}&area={{ area }}&sort={{ c }}')">{{ c }}</th>{% endfor %}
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

      <!-- Footer Buttons (Matches step015) -->
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:space-between;align-items:center;">
        <div style="display:flex;gap:4px;">
          {% if admin %}<button type="submit" class="tbtn" style="font-weight:bold;min-width:65px;">OK</button>{% endif %}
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
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-pwr')">Power Supply</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-assoc')">Associations</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-ctab')">Custom Tables</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-cfld')">Custom Fields</button>
      <button type="button" class="ptab-btn" onclick="switchPropsTab(this, 'ptab-sym')">Associate Symbols</button>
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

      <!-- Tab Pane 2: Power Supply -->
      <div id="ptab-pwr" class="ptab-pane" style="display:none;min-height:220px;">
        <label><input type="checkbox" {% if f.REQUIRES_POWER_SUPPLY=='1' %}checked{% endif %} {% if not admin %}disabled{% endif %}> Tag requires external power supply</label>
        <div style="margin-top:10px;display:grid;grid-template-columns:120px 1fr;gap:6px;align-items:center;">
          <span>Supply Voltage:</span><input value="24 VDC" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Power Consumption:</span><input value="1.2 W" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Power Source:</span><input value="Marshalling Rack PDB" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
        </div>
      </div>

      <!-- Tab Pane 3: Associations -->
      <div id="ptab-assoc" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="display:grid;grid-template-columns:140px 1fr;gap:6px;align-items:center;">
          <span>Control System Tag:</span><input value="{{ f.CMPNT_NAME }}" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Field Junction Box:</span><input value="023-JB-3101" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Terminal Strip:</span><input value="TS-01 (Terminals 1-2)" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>Multi-cable:</span><input value="023-C-31001-M" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
        </div>
      </div>

      <!-- Tab Pane 4: Custom Tables -->
      <div id="ptab-ctab" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;">No custom tables assigned to this instrument component.</div>
      </div>

      <!-- Tab Pane 5: Custom Fields -->
      <div id="ptab-cfld" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="display:grid;grid-template-columns:140px 1fr;gap:6px;align-items:center;">
          <span>UDF_CRITICALITY:</span><input value="SIL-2" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>UDF_HAZARDOUS_ZONE:</span><input value="Zone 1 / IIC / T4" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
          <span>UDF_IP_RATING:</span><input value="IP66 / IP67" style="padding:2px 4px;" {% if not admin %}readonly class="ro"{% endif %}>
        </div>
      </div>

      <!-- Tab Pane 6: Associate Symbols -->
      <div id="ptab-sym" class="ptab-pane" style="display:none;min-height:220px;">
        <div style="color:#666;">CAD Block symbol: <b>TRANSMITTER_FLOW_DP</b></div>
      </div>

      <!-- Footer Buttons (Matches step081) -->
      <div style="margin-top:10px;padding-top:6px;border-top:1px solid #ACA899;display:flex;justify-content:space-between;align-items:center;">
        <div style="display:flex;gap:4px;">
          {% if admin %}<button type="submit" class="tbtn" style="font-weight:bold;min-width:65px;">OK</button>{% endif %}
          <button type="button" class="tbtn" onclick="closeDlg()" style="min-width:65px;">Cancel</button>
          <button type="button" class="tbtn" style="min-width:65px;" {% if not admin %}disabled{% endif %}>Apply</button>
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

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8765, debug=False)
