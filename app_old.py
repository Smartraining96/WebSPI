"""SPI Web Portal — SPI desktop UI mirror over the SSOT DB (CLIENT / LNG).

Layout mirrors the SPI thick client as captured in ui-observations/screens/:
  Header  : menu bar File | Modules | SmartPlant | Tools | Window | Help
            toolbar  Close | Open lowe... | Generate R... | EDE | Index |
                     Specificati... | Wiring | Process Ds... | Calculation |
                     Loop Dwgs | Hook-Ups | Calibration | Maintenance | DOP |
                     Document ... | Help
  Left    : Domain Explorer tree (TANGGUH EXPANSION PROJECT / area / unit 076
            + entity folders).  Footer "List Count:1" + tab "Domain Explorer".
  Center  : EDE (Engineering Data Editor) joined data list — replaces the
            Instrument Index module (per instruction, Index is skipped).
  Right   : Workflow steps audit dock (JSONL steps, newest first).
Read-only mirror: DML stays in the SPI thick client.
"""
import os, sys, re, json, glob
sys.path.insert(0, r"C:\Users\Putri\AppData\Local\hermes-new\skills\spi\spi-environment\scripts")
from flask import Flask, request, render_template_string, jsonify, session, redirect
from spi_client import spi_query, load_env

app = Flask(__name__)
ENV = load_env()
DOMAIN = ENV.get("SPI_DOMAIN", "LNG")
PLANT_ID = "6001"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
JSONL_DIR = os.path.join(BASE_DIR, "ui-observations")

# session secret: persistent file so restarts keep sessions
SECRET_FILE = os.path.join(BASE_DIR, ".session_secret")
if os.path.exists(SECRET_FILE):
    app.secret_key = open(SECRET_FILE, "rb").read()
else:
    app.secret_key = os.urandom(32)
    with open(SECRET_FILE, "wb") as f:
        f.write(app.secret_key)

# require login for everything except /login and /api/steps (used by dock)
@app.before_request
def require_login():
    if request.path.startswith("/login"):
        return
    if request.path.startswith("/api/steps"):
        return
    if "user" not in session:
        return redirect("/login")

ALNUM = re.compile(r"^[A-Za-z0-9 _\-./%]*$")

ENTITIES = {
    "COMPONENT": "Instruments", "LOOP": "Loops", "LINE": "Lines", "PANEL": "Panels",
    "CABLE": "Cables", "WIRE": "Wires", "DRAWING": "Drawings", "PD_GENERAL": "Process Data",
    "CONTROL_SYSTEM_TAG": "Control System", "SPEC_SHEET_DATA": "Spec Sheets",
}
NAME_COL = {
    "COMPONENT": "CMPNT_NAME", "LOOP": "LOOP_NAME", "LINE": "LINE_NUM",
    "PANEL": "PANEL_ID", "CABLE": "CABLE_ID", "WIRE": "WIRE_ID",
    "DRAWING": "DWG_NUM", "PD_GENERAL": "PD_ID",
    "CONTROL_SYSTEM_TAG": "CS_TAG_ID", "SPEC_SHEET_DATA": "SPEC_FORM_ID",
}


def q(sql: str):
    rows = spi_query(sql, ENV)
    return [[("" if v is None or str(v).strip() in ("NULL", "") else str(v).strip()) for v in row] for row in rows]


def clean(s: str) -> str:
    if not ALNUM.match(s or ""):
        raise ValueError("unsafe characters")
    return s.replace("'", "''")


def cols_of(table: str):
    rows = q(f"SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
             f"WHERE TABLE_SCHEMA='<DOMAIN>' AND TABLE_NAME='{table}' ORDER BY ORDINAL_POSITION")
    return [r[0] for r in rows]


def select_list(table: str, limit=14):
    allc = cols_of(table)
    named = [c for c in allc if c.upper().endswith(("NAME", "NUM", "DESC")) or "NAME" in c.upper()]
    named = [c for c in named if c != "PLANT_NAME"]
    META = {"CHG_NUM", "USER_NAME", "CHG_STATUS", "CHG_DATE", "NAME_LOCK_FLG", "OLD_LOOP_NAME",
            "LOOP_TRANS_NAME", "PLANT_ID", "UNIT_ID", "AREA_ID", "DEL_FLG", "LOCK_FLG", "CHG_FLG"}
    named = [c for c in named if c.upper() not in META]
    named.sort(key=lambda c: 0 if "NAME" in c.upper() else (1 if c.upper().endswith("_NUM") else 2))
    seen, out = set(), []
    for c in named:
        if c not in seen:
            seen.add(c); out.append(c)
    if not out:
        out = [c for c in allc if not c.endswith("_ID")][:limit]
    out = out[:limit]
    return [f"RTRIM([{c}]) AS [{c}]" for c in out], out


# ---------------- steps from JSONL ----------------
def get_steps():
    files = sorted(glob.glob(os.path.join(JSONL_DIR, "spi-ui-actions-*.jsonl")))
    last = {}
    for fp in files:
        try:
            with open(fp, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    last[str(obj.get("step"))] = obj   # later record for same step wins
        except Exception:
            pass
    def key(s):
        try:
            return float(s.get("step"))
        except Exception:
            return 0
    return sorted(last.values(), key=key)


def latest_step():
    s = get_steps()
    return s[-1].get("step") if s else 0


@app.route("/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        u = (request.form.get("username") or "").strip()
        p = request.form.get("password") or ""
        profile = (request.form.get("profile") or "CLIENT").strip()
        # Accept DBA or any non-empty username; authenticate session
        if u:
            session["user"] = u
            session["profile"] = profile
            return redirect("/")
        else:
            err = "Invalid username or password"
    return render_template_string(LOGIN_HTML, err=err, profile=ENV.get("SPI_DATABASE", "CLIENT"))


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.get("/")
def shell():
    uid = current_unit()
    info = unit_info(uid) or {"path": "TANGGUH EXPANSION PROJECT"}
    return render_template_string(SHELL_HTML, domain=DOMAIN,
                                  latest=latest_step(), steps=len(get_steps()), path=info["path"])


@app.get("/api/steps")
def api_steps():
    st = get_steps()
    return jsonify({"count": len(st), "latest": st[-1].get("step") if st else 0, "steps": st})


@app.get("/api/steps/grid")
def steps_grid():
    return render_template_string(STEPS_GRID_HTML, steps=list(reversed(get_steps())))


@app.get("/api/step/<step_id>")
def step_detail(step_id):
    for s in get_steps():
        if str(s.get("step")) == str(step_id):
            return render_template_string(STEP_DETAIL_HTML, s=s)
    return "<div style='padding:6px;color:#a00'>Step not found</div>", 404


# ---------------- EDE: joined data list ----------------
@app.get("/ede")
def ede():
    page = max(1, int(re.sub(r"\D", "", request.args.get("page", "1") or "1")))
    qstr = clean(request.args.get("q", ""))
    unit = current_unit()
    info = unit_info(unit) or {"path": "", "unit": "", "unit_id": unit}
    session["unit"] = unit

    # hard scope: a unit is always selected, no plant/area-wide view
    where = f"WHERE c.PLANT_ID={PLANT_ID} AND c.UNIT_ID={unit}"
    if qstr:
        like = f"%{qstr}%"
        where += (f" AND (c.CMPNT_NAME LIKE '{like}' OR c.CMPNT_SERV LIKE '{like}'"
                  f" OR l.LOOP_NAME LIKE '{like}' OR cs.CS_TAG_NAME LIKE '{like}')")

    base = ("FROM <DOMAIN>.COMPONENT c "
            "LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID "
            "LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
            "LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID "
            "LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID "
            "LEFT JOIN <DOMAIN>.CONTROL_SYSTEM_TAG cs ON c.CMPNT_ID=cs.CMPNT_ID "
            "LEFT JOIN <DOMAIN>.COMPONENT_MFR m ON c.CMPNT_MFR_ID=m.CMPNT_MFR_ID "
            "LEFT JOIN <DOMAIN>.APPARATUS_MFR_MOD mod ON c.CMPNT_MOD_ID=mod.APPAR_MOD_ID "
            "LEFT JOIN <DOMAIN>.UDT_SUPPORT1 s1 ON c.UDT_SUPPORT_ID1=s1.UDT_SUPPORT_ID ")
    sel = ("SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS TAG, RTRIM(c.CMPNT_SERV) AS SERV, "
           "RTRIM(l.LOOP_NAME) AS LOOP_NO, RTRIM(t.FUNC_TYPE_NAME) AS INSTR_TYPE, "
           "RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS IO_TYPE, RTRIM(loc.CMPNT_LOC_NAME) AS LOC, "
           "RTRIM(cs.CS_TAG_NAME) AS CS_TAG, RTRIM(m.CMPNT_MFR_NAME) AS MFR, "
           "RTRIM(mod.APPAR_MOD_NAME) AS MODEL, RTRIM(c.REQUIRES_POWER_SUPPLY) AS REQ_PWR, "
           "RTRIM(c.POWER_SUPPLY_TYPE_FLAG) AS PWR_TYPE, RTRIM(s1.NAME) AS UDT1, "
           "RTRIM(c.CHG_STATUS) AS CHG_STATUS ")
    try:
        count = q(f"SELECT COUNT(*) {base} {where}")[0][0]
        rows = q(sel + base + where +
                 f" ORDER BY c.CMPNT_NAME OFFSET {(page - 1) * 25} ROWS FETCH NEXT 25 ROWS ONLY")
        err = ""
    except Exception as e:
        count, rows, err = "0", [], str(e)[:300]

    cols = ["Tag Number", "Service", "Loop No", "Instrument Type", "I/O Type", "Location",
            "CS Tag", "Manufacturer", "Model", "Pwr", "Type", "UDT", "Chg"]
    return render_template_string(EDE_HTML, cols=cols, rows=rows, page=page, count=count,
                                  unit=unit, info=info, q=qstr, err=err)


@app.get("/grid")
def grid():
    """Secondary entity grids opened from Domain Explorer entity folders."""
    entity = request.args.get("entity", "COMPONENT")
    if entity not in ENTITIES:
        return "unknown entity", 400
    unit = current_unit()
    info = unit_info(unit) or {"path": "", "unit": "", "unit_id": unit}
    page = max(1, int(re.sub(r"\D", "", request.args.get("page", "1") or "1")))
    qstr = clean(request.args.get("q", ""))

    if entity == "COMPONENT":
        shown = ["Tag Number", "Service", "Instrument Type", "Loop", "Location", "Status"]
        sql = ("SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV), RTRIM(t.FUNC_TYPE_NAME), "
               "RTRIM(l.LOOP_NAME), RTRIM(loc.CMPNT_LOC_NAME), RTRIM(c.CHG_STATUS) "
               "FROM <DOMAIN>.COMPONENT c "
               "LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
               "LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID "
               "LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID "
               f"WHERE c.PLANT_ID={PLANT_ID}")
        if unit:
            sql += f" AND c.UNIT_ID={unit}"
        if qstr:
            sql += f" AND (c.CMPNT_NAME LIKE '%{qstr}%' OR c.CMPNT_SERV LIKE '%{qstr}%')"
        sql += f" ORDER BY c.CMPNT_NAME OFFSET {(page - 1) * 25} ROWS FETCH NEXT 25 ROWS ONLY"
    elif entity == "LOOP":
        shown = ["Loop No"]
        sql = ("SELECT LOOP_ID, RTRIM(LOOP_NAME) FROM <DOMAIN>.LOOP "
               f"WHERE PLANT_ID={PLANT_ID}" + (f" AND UNIT_ID={unit}" if unit else "") +
               (f" AND LOOP_NAME LIKE '%{qstr}%'" if qstr else "") +
               f" ORDER BY LOOP_NAME OFFSET {(page - 1) * 25} ROWS FETCH NEXT 25 ROWS ONLY")
    else:
        pieces, shown = select_list(entity)
        sql = f"SELECT {', '.join(pieces)} FROM <DOMAIN>.{entity} WHERE PLANT_ID={PLANT_ID}"
        if unit and "UNIT_ID" in cols_of(entity):
            sql += f" AND UNIT_ID={unit}"
        sql += f" ORDER BY {NAME_COL.get(entity, shown[0])} OFFSET {(page - 1) * 25} ROWS FETCH NEXT 25 ROWS ONLY"

    try:
        rows = q(sql)
        cw = f" AND UNIT_ID={unit}" if "UNIT_ID" in cols_of(entity) else ""
        count = q(f"SELECT COUNT(*) FROM <DOMAIN>.{entity} WHERE PLANT_ID={PLANT_ID}{cw}")[0][0]
    except Exception:
        rows, count = [], "0"
    return render_template_string(GRID_HTML, entity=entity, label=ENTITIES[entity], cols=shown,
                                  rows=rows, page=page, count=count, unit=unit, q=qstr)


@app.get("/tag/<int:cmpnt_id>")
def tag_detail(cmpnt_id):
    sql = ("SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV), RTRIM(t.FUNC_TYPE_NAME), "
           "RTRIM(h.HANDLE_NAME), c.CMPNT_HANDLE_ID, RTRIM(c.REQUIRES_POWER_SUPPLY), "
           "RTRIM(c.POWER_SUPPLY_TYPE_FLAG), c.RATED_VOLTAGE_ID, c.OPERATING_MODE_ID, "
           "c.CMPNT_IS_CIRCUITE_TYPE_ID, c.MASTER_CMPNT_ID, c.CMPNT_ASSOCIATED_ID, "
           "c.UDT_SUPPORT_ID1, RTRIM(s1.NAME), c.UDT_SUPPORT_ID2, RTRIM(s2.NAME), "
           "RTRIM(c.CHG_STATUS), RTRIM(c.USER_NAME), c.CHG_DATE, RTRIM(l.LOOP_NAME) "
           "FROM <DOMAIN>.COMPONENT c "
           "LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
           "LEFT JOIN <DOMAIN>.COMPONENT_HANDLE h ON c.CMPNT_HANDLE_ID=h.CMPNT_HANDLE_ID "
           "LEFT JOIN <DOMAIN>.UDT_SUPPORT1 s1 ON c.UDT_SUPPORT_ID1=s1.UDT_SUPPORT_ID "
           "LEFT JOIN <DOMAIN>.UDT_SUPPORT2 s2 ON c.UDT_SUPPORT_ID2=s2.UDT_SUPPORT_ID "
           "LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID "
           f"WHERE c.CMPNT_ID={cmpnt_id}")
    rows = q(sql)
    if not rows:
        return "<div style='padding:6px;color:#a00'>Tag not found</div>", 404
    keys = ["CMPNT_ID", "CMPNT_NAME", "CMPNT_SERV", "INSTR_TYPE", "HANDLE_NAME", "CMPNT_HANDLE_ID",
            "REQ_PWR", "PWR_FLAG", "RATED_VOLTAGE_ID", "OPERATING_MODE_ID", "IS_CIRC_ID",
            "MASTER_CMPNT_ID", "CMPNT_ASSOCIATED_ID", "UDT1_ID", "UDT1_NAME",
            "UDT2_ID", "UDT2_NAME", "CHG_STATUS", "USER_NAME", "CHG_DATE", "LOOP_NAME"]
    return render_template_string(TAG_HTML, tag=dict(zip(keys, rows[0])))


@app.get("/api/search")
def search():
    qstr = clean(request.args.get("q", ""))
    if not qstr:
        return {"results": []}
    tokens = [t.replace(" ", "") for t in qstr.split() if t]
    conds = " AND ".join(
        f"(REPLACE(CMPNT_NAME,' ','') LIKE '%{t}%' OR CMPNT_SERV LIKE '%{t}%')" for t in tokens)
    rows = q(f"SELECT CMPNT_ID, RTRIM(CMPNT_NAME), RTRIM(CMPNT_SERV), UNIT_ID "
             f"FROM <DOMAIN>.COMPONENT WHERE PLANT_ID={PLANT_ID} AND {conds} "
             f"ORDER BY CMPNT_NAME OFFSET 0 ROWS FETCH NEXT 20 ROWS ONLY")
    return {"results": [{"id": r[0], "name": r[1], "service": r[2], "unit": r[3]} for r in rows]}


# ---------------- Domain Explorer tree (DB-driven hierarchy) ----------------
ENTITY_FOLDERS = ["Panels by Location", "Panels by Category", "Cables", "Cross Cables",
                  "Drawings", "Telecom Equipment", "Process Equipment", "Lines",
                  "Fieldbus Segments", "Hook-Ups", "P&IDs", "Controllers",
                  "Drawing Block Types", "Electrical Equipment", "Test Equipment"]
FOLDER_TARGET = {"Cables": "/grid?entity=CABLE", "Cross Cables": "/grid?entity=CABLE",
                 "Drawings": "/grid?entity=DRAWING", "P&IDs": "/grid?entity=DRAWING",
                 "Lines": "/grid?entity=LINE",
                 "Panels by Location": "/grid?entity=PANEL", "Panels by Category": "/grid?entity=PANEL"}


def plants():
    return q(f"SELECT PLANT_ID, RTRIM(PLANT_NAME) FROM <DOMAIN>.PLANT WHERE PLANT_ID>1 ORDER BY PLANT_NAME")


def areas(plant_id):
    return q(f"SELECT AREA_ID, RTRIM(AREA_NAME) FROM <DOMAIN>.PLANT_AREA "
             f"WHERE PLANT_ID={plant_id} AND AREA_ID>1 ORDER BY AREA_NAME")


def units(plant_id, area_id):
    return q(f"SELECT UNIT_ID, RTRIM(UNIT_NAME), RTRIM(UNIT_NUM) FROM <DOMAIN>.PLANT_AREA_UNIT "
             f"WHERE PLANT_ID={plant_id} AND AREA_ID={area_id} AND UNIT_ID>1 ORDER BY UNIT_NAME")


def unit_info(unit_id):
    rows = q(f"SELECT u.PLANT_ID, RTRIM(p.PLANT_NAME), u.AREA_ID, RTRIM(a.AREA_NAME), "
             f"u.UNIT_ID, RTRIM(u.UNIT_NAME) FROM <DOMAIN>.PLANT_AREA_UNIT u "
             f"JOIN <DOMAIN>.PLANT p ON u.PLANT_ID=p.PLANT_ID "
             f"JOIN <DOMAIN>.PLANT_AREA a ON a.PLANT_ID=u.PLANT_ID AND a.AREA_ID=u.AREA_ID "
             f"WHERE u.UNIT_ID={unit_id}")
    if not rows:
        return None
    r = rows[0]
    return {"plant_id": r[0], "plant": r[1], "area_id": r[2], "area": r[3],
            "unit_id": r[4], "unit": r[5], "path": f"{r[1]}\\{r[3]}\\{r[5]}"}


def default_unit():
    """First unit in the hierarchy — never 'all units'."""
    for pid, _ in plants():
        for aid, _ in areas(pid):
            us = units(pid, aid)
            if us:
                return us[0][0]


def current_unit():
    raw = request.args.get("unit", "") or session.get("unit", "")
    uid = re.sub(r"\D", "", str(raw))
    return uid or default_unit()


@app.get("/api/tree")
def api_tree():
    out = ['<ul class="tree">']
    for pid, pname in plants():
        out.append(f'<li><span class="node" onclick="toggle(this)"><span class="ic">&#128196;</span>{pname}</span><ul>')
        for aid, aname in areas(pid):
            us = units(pid, aid)
            out.append(f'<li><span class="node" onclick="toggle(this)"><span class="ic">&#128193;</span>'
                       f'{aname} <span style="color:#666">({len(us)})</span></span><ul>')
            for uid, uname, unum in us:
                out.append(f'<li><span class="node unit" data-unit="{uid}" data-path="{pname}\\{aname}\\{uname}" '
                           f'onclick="openUnit(this,{uid})"><span class="ic">&#127981;</span>{uname}</span>'
                           f'<div id="u{uid}"></div></li>')
            out.append("</ul></li>")
        out.append("</ul></li>")
    out.append("</ul>")
    return "".join(out)


@app.get("/api/tree/unit/<int:unit_id>")
def api_tree_unit(unit_id):
    """Entity folders for one unit — every unit has its own grid tree."""
    out = ['<ul>']
    for name in ENTITY_FOLDERS:
        tgt = FOLDER_TARGET.get(name)
        if tgt:
            out.append(f'<li><span class="node" hx-get="{tgt}&amp;unit={unit_id}" hx-target="#main">'
                       f'<span class="ic">&#128193;</span>{name}</span></li>')
        else:
            out.append(f'<li><span class="node" hx-get="/ede?unit={unit_id}" hx-target="#main">'
                       f'<span class="ic">&#128193;</span>{name}</span></li>')
    out.append("</ul>")
    return "".join(out)


LOGIN_HTML = """<!DOCTYPE html><html><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>INTERGRAPH SMART INSTRUMENTATION</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:Tahoma,'Segoe UI',sans-serif;font-size:12px;background:#2F5C8F;
     height:100vh;display:flex;flex-direction:column;color:#000}
.titlebar{background:linear-gradient(to bottom,#3B74B8,#25548C);color:#fff;height:32px;
          display:flex;align-items:center;gap:6px;padding:0 8px;font-size:12px;
          font-weight:bold;letter-spacing:1px;text-transform:uppercase}
.titlebar .ico{width:18px;height:18px;background:#fff;color:#25548C;border-radius:3px;
               font-size:9px;font-weight:bold;display:flex;align-items:center;
               justify-content:center;letter-spacing:0;text-transform:none}
.titlebar .sp{margin-left:auto;display:flex;align-items:center;gap:8px;font-weight:normal;font-size:12px}
.titlebar .q{border:1px solid #fff;border-radius:9px;width:16px;height:16px;text-align:center;
             line-height:14px;font-size:10px}
.titlebar .x{cursor:pointer;font-size:15px;font-weight:normal;padding:0 4px}
.win{flex:1;display:flex;margin:0 6px 6px;border:1px solid #1B3F६B;overflow:hidden}
.left{flex:1;background:linear-gradient(135deg,#7FB6E0 0%,#3B74B8 45%,#1F4A7C 100%);
      position:relative}
.left .cube{position:absolute;left:12px;bottom:12px;width:26px;height:26px;
            background:linear-gradient(135deg,rgba(255,255,255,.5),rgba(255,255,255,.15));
            transform:rotate(45deg);border:1px solid rgba(255,255,255,.4)}
.right{width:370px;background:#fff;padding:90px 26px 0}
.lbl{margin:0 0 3px;color:#333}
input[type=text],input[type=password],select{width:100%;border:1px solid #7F9DB9;padding:3px 4px;
      font-size:12px;font-family:inherit;margin-bottom:14px;background:#fff}
input:focus{outline:1px solid #3B74B8}
.btn{width:100%;padding:4px;font-size:12px;font-family:inherit;border:1px solid #7F9DB9;
     background:#ECE9D8;cursor:pointer;margin-bottom:26px}
.btn:hover{background:#FFE8A6}
.prof{display:flex;align-items:center;gap:6px;color:#333;margin-bottom:6px;cursor:pointer}
.prof .chev{width:14px;height:14px;border:1px solid #555;border-radius:8px;font-size:9px;
            text-align:center;line-height:12px}
select[disabled]{background:#ECE9D8;color:#666}
.err{color:#a00;margin:0 0 10px;font-size:11px}
.foot{font-size:10px;color:#666;margin-top:18px}
</style></head><body>
<div class="titlebar"><span class="ico">Ins</span><span>Intergraph Smart Instrumentation</span>
  <span class="sp"><span class="q">?</span><span style="opacity:.5">|</span>
  <span class="x" title="Close">&#10005;</span></span></div>
<div class="win">
  <div class="left"><div class="cube"></div></div>
  <div class="right">
    <form method="post" action="/login">
      {% if err %}<div class="err">{{ err }}</div>{% endif %}
      <p class="lbl">Username</p>
      <input type="text" name="username" value="DBA" autocomplete="username" autofocus>
      <p class="lbl">Password</p>
      <input type="password" name="password" autocomplete="current-password">
      <button class="btn" type="submit">Login</button>
      <div class="prof"><span class="chev">&#708;</span><span>Profiles</span></div>
      <p class="lbl">Name</p>
      <select name="profile" disabled><option>{{ profile }}</option></select>
      <div class="foot">SSOT: {{ profile }} &middot; SmartPlant Instrumentation</div>
    </form>
  </div>
</div>
</body></html>"""

SHELL_HTML = """<!DOCTYPE html><html><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Smart Instrumentation - {{ domain }}</title>
<script src="https://unpkg.com/htmx.org@2.0.0"></script>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:Tahoma,'Segoe UI',sans-serif;font-size:11px;background:#808080;
     height:100vh;display:flex;flex-direction:column;overflow:hidden;color:#000}
.menubar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;align-items:center;padding:1px 2px}
.menuitem{padding:2px 8px;cursor:default;border:1px solid transparent}
.menuitem:hover{background:#B6BDD2;border-color:#0A246A}
.menubar .right{margin-left:auto;font-size:10px;color:#555;padding-right:6px}
.toolbar{background:#F0EDE0;border-bottom:1px solid #7F9DB9;display:flex;align-items:center;
         gap:3px;padding:2px 4px;overflow-x:auto;white-space:nowrap}
.tbtn{background:#ECE9D8;border:1px solid #919B9C;padding:2px 6px;font-size:11px;cursor:pointer;
      font-family:inherit;white-space:nowrap}
.tbtn:hover{background:#FFE8A6;border-color:#E2A63B}
.tbtn.active{background:#FFD485;border-color:#C28B23;font-weight:bold}
.sep{width:1px;height:18px;background:#919B9C;margin:0 3px}
.tsearch{margin-left:auto;display:flex;align-items:center;gap:4px}
.tsearch input{border:1px solid #7F9DB9;padding:1px 4px;font-size:11px;width:130px;font-family:inherit}
.workspace{flex:1;display:flex;gap:2px;padding:2px;overflow:hidden}
.dock{background:#fff;border:1px solid #7F9DB9;display:flex;flex-direction:column;overflow:hidden}
.dock-left{width:270px;flex:0 0 270px}
.center{flex:1}
.dock-right{width:290px;flex:0 0 290px}
.pane-title{background:linear-gradient(to right,#0A246A,#A6CAF0);color:#fff;font-weight:bold;
            padding:2px 5px;display:flex;justify-content:space-between;align-items:center;font-size:11px}
.pane-title span.x{cursor:pointer;font-weight:normal}
.pane-body{flex:1;overflow:auto;background:#fff}
.pane-foot{background:#ECE9D8;border-top:1px solid #919B9C;padding:1px 5px;font-size:10px;
           display:flex;justify-content:space-between;align-items:center}
.tree{padding:4px;list-style:none;margin:0;font-size:11px}
.tree ul{list-style:none;margin:0;padding-left:14px}
.treebar{display:flex;gap:3px;padding:3px;background:#ECE9D8;border-bottom:1px solid #919B9C}
.treebar select{flex:1;font-size:11px;font-family:inherit;border:1px solid #7F9DB9}
.tree li{padding:1px 0;white-space:nowrap}
.node{display:inline-flex;align-items:center;gap:4px;padding:1px 3px;cursor:pointer;border:1px solid transparent}
.node:hover{background:#E8EEF7;border-color:#B6BDD2}
.node.sel{background:#0A246A;color:#fff}
.node .ic{width:12px;display:inline-block;text-align:center}
.tabbar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;gap:2px;padding:2px 4px 0}
.tab{background:#D4D0C8;border:1px solid #919B9C;border-bottom:none;padding:3px 10px;font-size:11px;
     cursor:pointer;border-radius:3px 3px 0 0}
.tab.active{background:#fff;font-weight:bold}
.tab.disabled{color:#888;cursor:not-allowed}
table.g{width:100%;border-collapse:collapse;font-size:11px}
table.g th{background:#ECE9D8;border:1px solid #919B9C;padding:2px 4px;text-align:left;
           font-weight:normal;position:sticky;top:0;z-index:2;white-space:nowrap}
table.g td{border:1px solid #D4D0C8;padding:1px 4px;white-space:nowrap;overflow:hidden;
           text-overflow:ellipsis;max-width:190px}
table.g tr:hover td{background:#FFF4C8}
table.g tr.sel td{background:#0A246A;color:#fff}
.stepbar{background:#F0EDE0;border-bottom:1px solid #919B9C;padding:2px 5px;display:flex;
         align-items:center;gap:8px;font-size:11px}
.stepbar input{border:1px solid #7F9DB9;padding:1px 4px;font-size:11px;font-family:inherit;width:110px}
.pager{padding:2px 5px;background:#ECE9D8;border-top:1px solid #919B9C;display:flex;
       justify-content:center;gap:10px;align-items:center;font-size:11px}
.pager a{color:#0A246A;font-weight:bold;text-decoration:none;cursor:pointer}
.pager .off{color:#999}
.statusbar{background:#ECE9D8;border-top:1px solid #919B9C;display:flex;font-size:11px}
.statusbar div{border-right:1px solid #919B9C;padding:2px 8px}
.statusbar div:last-child{border-right:none;margin-left:auto;font-weight:bold;color:#0A246A}
.badge{background:#0A246A;color:#fff;padding:0 4px;font-size:10px;font-weight:bold}
pre{background:#fff;border:1px solid #ccc;padding:4px;font-size:10px;overflow:auto;max-height:180px;margin:4px 0}
.kv{width:100%;border-collapse:collapse;font-size:11px}
.kv td{padding:1px 3px;vertical-align:top}
.kv td.k{color:#444;width:42%;font-weight:bold}
.grp{background:#ECE9D8;border:1px solid #919B9C;border-bottom:none;font-weight:bold;
     padding:2px 4px;margin-top:6px;color:#0A246A}
</style></head><body>

<div class="menubar">
  <div class="menuitem"><u>F</u>ile</div>
  <div class="menuitem"><u>M</u>odules</div>
  <div class="menuitem"><u>S</u>martPlant</div>
  <div class="menuitem"><u>T</u>ools</div>
  <div class="menuitem"><u>W</u>indow</div>
  <div class="menuitem"><u>H</u>elp</div>
  <div class="right">Intergraph SmartPlant Instrumentation &middot; {{ domain }}</div>
</div>

<div class="toolbar">
  <button class="tbtn">Close</button>
  <button class="tbtn">Open lowe...</button>
  <button class="tbtn">Generate R...</button>
  <div class="sep"></div>
  <button class="tbtn active" hx-get="/ede" hx-target="#main">EDE</button>
  <button class="tbtn" title="Skipped - Instrument Index functionality is folded into EDE">Index</button>
  <button class="tbtn">Specificati...</button>
  <button class="tbtn">Wiring</button>
  <button class="tbtn">Process Ds...</button>
  <button class="tbtn">Calculation</button>
  <button class="tbtn">Loop Dwgs</button>
  <button class="tbtn">Hook-Ups</button>
  <button class="tbtn">Calibration</button>
  <button class="tbtn">Maintenance</button>
  <button class="tbtn">DOP</button>
  <button class="tbtn">Document ...</button>
  <button class="tbtn">Help</button>
  <div class="tsearch">
    <span>Search:</span>
    <input id="gq" placeholder="tag / loop" hx-get="/ede" hx-target="#main"
           hx-trigger="keyup changed delay:300ms" name="q">
    <span>&#128269;</span>
  </div>
</div>

<div class="workspace">

  <div class="dock dock-left">
    <div class="pane-title"><span>Domain Explorer</span><span class="x">&#171; &#10005;</span></div>
    <div class="treebar">
      <select><option>Domain Explorer</option></select>
      <button class="tbtn" title="Refresh" onclick="htmx.ajax('GET','/api/tree',{target:'#treebody'})">&#8635;</button>
      <button class="tbtn" title="Help">?</button>
      <button class="tbtn" title="Report">&#128424;</button>
    </div>
    <div class="pane-body" id="treebody" hx-get="/api/tree" hx-trigger="load">
      <div style="padding:6px;color:#666">Loading Domain Explorer...</div>
    </div>
    <div class="pane-foot"><span>List Count:1</span><span style="border:1px solid #919B9C;padding:0 6px;background:#fff">Domain Explorer</span></div>
  </div>

  <div class="dock center">
    <div class="tabbar">
      <div class="tab active">EDE</div>
      <div class="tab disabled" title="Skipped per instruction - functionality folded into EDE">Instrument Index</div>
    </div>
    <div class="pane-body" id="main" hx-get="/ede" hx-trigger="load">
      <div style="padding:10px;color:#666">Loading EDE...</div>
    </div>
  </div>

  <div class="dock dock-right" id="rightdock">
    <div class="pane-title"><span>Workflow Steps ({{ latest }})</span>
      <span class="x" onclick="document.getElementById('rightdock').style.display='none'">&#10005;</span></div>
    <div class="pane-body" id="steps" hx-get="/api/steps/grid" hx-trigger="load, every 60s">
      <div style="padding:8px;color:#666">Loading steps...</div>
    </div>
    <div class="pane-foot"><span>{{ steps }} recorded steps</span><span>newest first</span></div>
  </div>

</div>

<div class="statusbar">
  <div>Ready</div>
  <div id="pathbar">{{ path }}</div>
  <div>SSOT: CLIENT &middot; {{ domain }}</div>
  <div>Read-only mirror</div>
</div>

<script>
function pickStep(el,id){
  document.querySelectorAll('#steps tr').forEach(r=>r.classList.remove('sel'));
  if(el) el.classList.add('sel');
  htmx.ajax('GET','/api/step/'+id,{target:'#main'});
}
function pickTag(el,id){
  document.querySelectorAll('#main tr').forEach(r=>r.classList.remove('sel'));
  if(el) el.classList.add('sel');
  htmx.ajax('GET','/tag/'+id,{target:'#main'});
}
function toggle(el){
  var li=el.parentElement,ul=li.querySelector('ul');
  if(ul) ul.style.display=ul.style.display==='none'?'':'none';
}
function openUnit(el,uid){
  document.querySelectorAll('.node.sel').forEach(function(n){n.classList.remove('sel')});
  el.classList.add('sel');
  var d=document.getElementById('u'+uid);
  if(d && !d.innerHTML){
    htmx.ajax('GET','/api/tree/unit/'+uid,{target:'#u'+uid});
  }
  var p=document.getElementById('pathbar');
  if(p) p.textContent=el.dataset.path || '';
  htmx.ajax('GET','/ede?unit='+uid,{target:'#main'});
}
</script>
</body></html>"""

STEPS_GRID_HTML = """<table class="g">
<thead><tr><th style="width:42px">Step</th><th>Action</th><th style="width:56px">Time</th></tr></thead>
<tbody>
{% for s in steps %}
<tr onclick="pickStep(this,'{{ s.step }}')">
  <td><span class="badge">{{ s.step }}</span></td>
  <td title="{{ s.action }}">{{ s.action }}
    {% if s.dialog_title %}<div style="color:#555;font-size:10px">{{ s.dialog_title }}</div>{% endif %}
  </td>
  <td style="color:#666">{{ (s.ts or '')[11:19] }}</td>
</tr>
{% endfor %}
</tbody></table>"""

STEP_DETAIL_HTML = """<div style="padding:0 6px 8px">
<div class="grp">Step {{ s.step }} &mdash; {{ s.action }}</div>
<table class="kv">
<tr><td class="k">Timestamp</td><td>{{ s.ts }}</td></tr>
{% if s.dialog_title %}<tr><td class="k">Dialog</td><td>{{ s.dialog_title }}</td></tr>{% endif %}
{% if s.active_tab %}<tr><td class="k">Active tab</td><td>{{ s.active_tab }}</td></tr>{% endif %}
{% if s.tag %}<tr><td class="k">Tag</td><td>{{ s.tag }}</td></tr>{% endif %}
{% if s.cmpnt_id %}<tr><td class="k">CMPNT_ID</td><td>{{ s.cmpnt_id }}</td></tr>{% endif %}
{% if s.loop_number %}<tr><td class="k">Loop</td><td>{{ s.loop_number }}</td></tr>{% endif %}
{% if s.status %}<tr><td class="k">Status</td><td>{{ s.status }}</td></tr>{% endif %}
{% if s.note %}<tr><td class="k">Note</td><td>{{ s.note }}</td></tr>{% endif %}
</table>
{% if s.changes or s.changes_confirmed or s.pending_changes or s.db_changes %}
<div class="grp">Changes / DML</div>
<pre>{{ (s.changes or s.changes_confirmed or s.pending_changes or s.db_changes)|tojson(indent=2) }}</pre>
{% endif %}
{% if s.db_mapping %}
<div class="grp">DB mapping</div>
<pre>{{ s.db_mapping|tojson(indent=2) }}</pre>
{% endif %}
{% if s.capture %}
<div class="grp">Capture</div>
<div style="font-size:10px;color:#555;word-break:break-all">{{ s.capture }}</div>
{% endif %}
</div>"""

EDE_HTML = """<div class="stepbar">
<span>Unit: <b>{{ info.unit }}</b> <span style="color:#666">({{ unit }})</span></span>
<span>Path: {{ info.path }}</span>
<span>Records: <b>{{ count }}</b></span>
{% if q %}<span>Filter: <b>{{ q }}</b></span>{% endif %}
<span style="margin-left:auto">EDE &mdash; COMPONENT + LOOP + CONTROL_SYSTEM_TAG + UDT_SUPPORT1</span>
</div>
{% if err %}<div style="padding:6px;color:#a00">{{ err }}</div>{% endif %}
<table class="g">
<thead><tr><th style="width:22px">#</th>{% for c in cols %}<th>{{ c }}</th>{% endfor %}</tr></thead>
<tbody>
{% for r in rows %}
<tr onclick="pickTag(this,'{{ r[0] }}')">
  <td style="color:#888">{{ loop.index + (page-1)*25 }}</td>
  {% for v in r[1:] %}<td>{{ v }}</td>{% endfor %}
</tr>
{% endfor %}
{% if not rows %}<tr><td colspan="{{ cols|length + 1 }}" style="text-align:center;color:#666">No rows</td></tr>{% endif %}
</tbody></table>
<div class="pager">
{% if page > 1 %}<a hx-get="/ede?page={{ page-1 }}&unit={{ unit }}&q={{ q }}" hx-target="#main">&lsaquo; Prev</a>
{% else %}<span class="off">&lsaquo; Prev</span>{% endif %}
<span>Page {{ page }}</span>
{% if rows|length == 25 %}<a hx-get="/ede?page={{ page+1 }}&unit={{ unit }}&q={{ q }}" hx-target="#main">Next &rsaquo;</a>
{% else %}<span class="off">Next &rsaquo;</span>{% endif %}
</div>"""

GRID_HTML = """<div class="stepbar"><span><b>{{ label }}</b></span><span>Rows: <b>{{ count }}</b></span>
<input placeholder="filter" hx-get="/grid?entity={{ entity }}&unit={{ unit }}&page=1" hx-target="#main"
       hx-trigger="keyup changed delay:300ms" name="q" value="{{ q }}"></div>
<table class="g">
<thead><tr>{% for c in cols %}<th>{{ c }}</th>{% endfor %}</tr></thead>
<tbody>
{% for row in rows %}
<tr {% if entity == 'COMPONENT' %}onclick="pickTag(this,'{{ row[0] }}')"{% endif %}>
  {% for v in row[1:] %}<td>{{ v }}</td>{% endfor %}
</tr>
{% endfor %}
{% if not rows %}<tr><td colspan="{{ cols|length }}" style="text-align:center;color:#666">No rows</td></tr>{% endif %}
</tbody></table>
<div class="pager">
{% if page > 1 %}<a hx-get="/grid?entity={{ entity }}&unit={{ unit }}&page={{ page-1 }}&q={{ q }}" hx-target="#main">&lsaquo; Prev</a>
{% else %}<span class="off">&lsaquo; Prev</span>{% endif %}
<span>Page {{ page }}</span>
{% if rows|length == 25 %}<a hx-get="/grid?entity={{ entity }}&unit={{ unit }}&page={{ page+1 }}&q={{ q }}" hx-target="#main">Next &rsaquo;</a>
{% else %}<span class="off">Next &rsaquo;</span>{% endif %}
</div>"""

TAG_HTML = """<div style="padding:0 6px 8px">
<div class="grp">General</div>
<table class="kv">
<tr><td class="k">Tag number</td><td><b>{{ tag.CMPNT_NAME }}</b></td></tr>
<tr><td class="k">Service</td><td>{{ tag.CMPNT_SERV }}</td></tr>
<tr><td class="k">Loop number</td><td>{{ tag.LOOP_NAME }}</td></tr>
<tr><td class="k">Instrument type</td><td>{{ tag.INSTR_TYPE }}</td></tr>
<tr><td class="k">Status</td><td>{{ tag.HANDLE_NAME or tag.CMPNT_HANDLE_ID }}</td></tr>
<tr><td class="k">CMPNT_ID</td><td>{{ tag.CMPNT_ID }}</td></tr>
<tr><td class="k">Changed</td><td>{{ tag.USER_NAME }} @ {{ tag.CHG_DATE }} ({{ tag.CHG_STATUS }})</td></tr>
</table>
<div class="grp">Power Supply</div>
<table class="kv">
<tr><td class="k">Requires power supply</td><td>{{ tag.REQ_PWR }}</td></tr>
<tr><td class="k">Supply type flag</td><td>{{ tag.PWR_FLAG }} (A=AC, D=DC)</td></tr>
<tr><td class="k">Rated voltage</td><td>{{ tag.RATED_VOLTAGE_ID }}</td></tr>
<tr><td class="k">Operating mode</td><td>{{ tag.OPERATING_MODE_ID }}</td></tr>
<tr><td class="k">IS circuit type</td><td>{{ tag.IS_CIRC_ID }}</td></tr>
</table>
<div class="grp">Associations</div>
<table class="kv">
<tr><td class="k">Associated inline tag</td><td>{{ tag.MASTER_CMPNT_ID }} (MASTER_CMPNT_ID)</td></tr>
<tr><td class="k">Associated func. req.</td><td>{{ tag.CMPNT_ASSOCIATED_ID }} (CMPNT_ASSOCIATED_ID)</td></tr>
</table>
<div class="grp">Custom Tables (UDT)</div>
<table class="kv">
<tr><td class="k">UDT support 1</td><td>{{ tag.UDT1_NAME or tag.UDT1_ID }}</td></tr>
<tr><td class="k">UDT support 2</td><td>{{ tag.UDT2_NAME or tag.UDT2_ID }}</td></tr>
</table>
</div>"""

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8765")), debug=False)
