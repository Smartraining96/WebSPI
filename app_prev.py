"""SPI Web Portal — SPI desktop UI mirror over the SSOT DB (CLIENT / LNG).

Flow (per Fahri msg 543/552):
  login (DB-checked, per-user access rights)
    -> empty workspace + "Select Unit" dialog
    -> unit active + Tools > Domain Explorer | Reference Explorer
    -> Domain Explorer grid, unit-scoped, filterable at every level
    -> loop / tag properties window (editable)
  Main area stays empty until something is opened. EDE is a menu item only,
  activated in a later exercise.
Read/write through the DB; every save is audited to ui-observations/edits-*.jsonl.
"""
import os, sys, re, json, datetime
sys.path.insert(0, r"C:\Users\Putri\AppData\Local\hermes-new\skills\spi\spi-environment\scripts")
from flask import Flask, request, render_template_string, jsonify, session, redirect
from spi_client import spi_query, load_env

app = Flask(__name__)
ENV = load_env()
DOMAIN = ENV.get("SPI_DOMAIN", "LNG")
PLANT_ID = "6001"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OBS_DIR = os.path.join(BASE_DIR, "ui-observations")

SECRET_FILE = os.path.join(BASE_DIR, ".session_secret")
if os.path.exists(SECRET_FILE):
    app.secret_key = open(SECRET_FILE, "rb").read()
else:
    app.secret_key = os.urandom(32)
    open(SECRET_FILE, "wb").write(app.secret_key)

def render_tpl(html, **kw):
    kw.setdefault("css", CSS)
    return render_template_string(html, **kw)


ALNUM = re.compile(r"^[A-Za-z0-9 _\-./%&#]*$")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
UNIT_RE = re.compile(r"^\d+$")

NAME_COL = {"COMPONENT": "CMPNT_NAME", "LOOP": "LOOP_NAME", "LINE": "LINE_NUM",
            "PANEL": "PANEL_NAME", "CABLE": "CABLE_NAME", "DRAWING": "DWG_NUM"}


def q(sql):
    rows = spi_query(sql, ENV)
    return [[("" if v is None or str(v).strip() in ("NULL", "") else str(v).strip()) for v in row]
            for row in rows]


def run(sql):
    spi_query(sql, ENV)


def cs(s):
    return (s or "").replace("'", "''")


def cols_of(table):
    return [r[0] for r in q(f"SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                            f"WHERE TABLE_SCHEMA='<DOMAIN>' AND TABLE_NAME='{table}' ORDER BY ORDINAL_POSITION")]


def can_edit():
    return bool(session.get("admin"))


# ---------------------------------------------------------------- auth
@app.before_request
def require_login():
    if request.path.startswith("/login"):
        return
    if "user" not in session:
        return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        u = cs((request.form.get("username") or "").strip())
        p = cs(request.form.get("password") or "")
        if u and p:
            # pass 1: SPI domain user (INTOOLS_USER), pass 2: project user (PROJECT_USER + USER_GROUP)
            iu = q(f"SELECT USER_ID, RTRIM(USER_NAME), RTRIM(USER_PASSWORD), RTRIM(SYSTEM_ADMIN_FLG) "
                   f"FROM <DOMAIN>.INTOOLS_USER WHERE UPPER(RTRIM(USER_NAME))=UPPER('{u}')")
            pu = q(f"SELECT pu.USER_ID, RTRIM(pu.USER_NAME), RTRIM(pu.USER_PASSWORD), "
                   f"RTRIM(pu.PROJECT_ADMIN_FLG), RTRIM(g.USER_GROUP_NAME), RTRIM(g.GROUP_LEVEL) "
                   f"FROM <DOMAIN>.PROJECT_USER pu "
                   f"LEFT JOIN <DOMAIN>.USER_GROUP g ON pu.GROUP_ID=g.GROUP_ID "
                   f"WHERE UPPER(RTRIM(pu.USER_NAME))=UPPER('{u}')")
            uid, su, admin = "", u, False
            if iu and iu[0][2] == p:
                uid, su = iu[0][0], iu[0][1]
                admin = iu[0][3] in ("1", "Y", "T")
            if pu:
                # project membership carries the access right even when the password came from INTOOLS_USER
                admin = admin or pu[0][3] in ("1", "Y", "T") or pu[0][5] == "0"
                session["group"] = pu[0][4]
                if pu[0][2] == p and not uid:
                    uid, su = pu[0][0], pu[0][1]
            if uid:
                session["user"], session["uid"], session["admin"] = su, uid, admin
                session.pop("unit", None)          # force unit selection after login
                return redirect("/")
        err = "Invalid username or password"
    return render_template_string(LOGIN_HTML, err=err, profile=ENV.get("SPI_DATABASE", "CLIENT"))


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


# ------------------------------------------------------------ hierarchy
def plants():
    return q("SELECT PLANT_ID, RTRIM(PLANT_NAME) FROM <DOMAIN>.PLANT WHERE PLANT_ID>1 ORDER BY PLANT_NAME")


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


def current_unit():
    """Active unit only — never 'all units'."""
    uid = re.sub(r"\D", "", str(session.get("unit", "")))
    return uid or None


# ------------------------------------------------------------ unit picker
@app.get("/")
def shell():
    if not current_unit():
        allunits = []
        for pid, pname in plants():
            for aid, aname in areas(pid):
                for uid, uname, unum in units(pid, aid):
                    allunits.append((pid, pname, aid, aname, uid, uname, unum))
        return render_tpl(PICKER_HTML, units=allunits, user=session.get("user"),
                                      domain=DOMAIN)
    info = unit_info(current_unit()) or {"path": ""}
    return render_tpl(SHELL_HTML, domain=DOMAIN, info=info, user=session.get("user"),
                      admin=can_edit(), group=session.get("group", ""))


@app.post("/unit")
def set_unit():
    uid = request.form.get("unit_id", "")
    if UNIT_RE.match(uid):
        session["unit"] = uid
    return redirect("/")


@app.post("/unit/clear")
def clear_unit():
    session.pop("unit", None)
    return redirect("/")


# ------------------------------------------------------------ domain tree
FOLDERS = [("fr", "Functional Requirement Tags"), ("loops", "Loops"), ("looplayouts", "Loop Layouts"),
           ("instruments", "Instruments"), ("cables", "Cables"), ("panels", "Panels"),
           ("drawings", "Drawings"), ("lines", "Lines"), ("pids", "P&IDs"), ("hookups", "Hook-Ups"),
           ("fieldbus", "Fieldbus Segments"), ("telecom", "Telecom Equipment"),
           ("electrical", "Electrical Equipment"), ("test", "Test Equipment")]


@app.get("/api/tree")
def api_tree():
    uid = current_unit()
    if not uid:
        return "<div style='padding:6px;color:#666'>No unit selected</div>"
    info = unit_info(uid) or {"unit": uid}
    out = [f'<ul class="tree"><li><span class="node open" onclick="tg(this)">'
           f'<span class="ic">&#127981;</span>{info["unit"]}</span><ul>']
    for kind, label in FOLDERS:
        out.append(f'<li><span class="node" hx-get="/api/children?kind={kind}" hx-target="#kids-{kind}" '
                   f'hx-swap="innerHTML" onclick="tg(this)"><span class="ic">&#128193;</span>{label}</span>'
                   f'<div id="kids-{kind}"></div></li>')
    out.append("</ul></li></ul>")
    return "".join(out)


@app.get("/api/children")
def api_children():
    uid = current_unit()
    kind = request.args.get("kind", "")
    if not uid or not UNIT_RE.match(uid):
        return ""
    if kind == "loops":
        rows = q(f"SELECT LOOP_ID, RTRIM(LOOP_NAME) FROM <DOMAIN>.LOOP WHERE UNIT_ID={uid} "
                 f"ORDER BY LOOP_NAME")
        items = "".join(f'<li><span class="node" onclick="openLoop({r[0]})">'
                        f'<span class="ic">&#8635;</span>{r[1]}</span></li>' for r in rows)
        return f'<ul>{items or "<li><span class=node>(none)</span></li>"}</ul>'
    if kind == "instruments":
        rows = q(f"SELECT t.FUNC_TYPE_NAME, COUNT(*) FROM <DOMAIN>.COMPONENT c "
                 f"JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
                 f"WHERE c.UNIT_ID={uid} GROUP BY t.FUNC_TYPE_NAME ORDER BY 1")
        items = "".join(f'<li><span class="node" hx-get="/grid?kind=tags&amp;type={cs(r[0])}" '
                        f'hx-target="#main"><span class="ic">&#128196;</span>{r[0]} '
                        f'<span style="color:#666">({r[1]})</span></span></li>' for r in rows)
        return f'<ul>{items or "<li><span class=node>(none)</span></li>"}</ul>'
    label = dict(FOLDERS).get(kind, kind)
    ent = {"cables": "CABLE", "panels": "PANEL", "drawings": "DRAWING", "lines": "LINE"}.get(kind)
    if ent:
        body = (f'<ul><li><span class="node" hx-get="/grid?kind=ent&amp;entity={ent}" '
                f'hx-target="#main"><span class="ic">&#128196;</span>{label} list</span></li></ul>')
    else:
        body = ('<ul><li><span class="node" onclick="msg(\'Module not exercised yet\')">'
                f'<span class="ic">&#128196;</span>{label}</span></li></ul>')
    return body


REF_TREE = [("Panels", ["Junction Boxes", "Marshalling Racks", "Cabinets", "Device Panels",
                        "DCS Panels", "PLC Panels", "Telecom Panels", "Safety System Panels"]),
            ("Cables", ["Wiring Equipment", "Hook-Up Item Libraries", "Macros", "Typical Loops",
                        "Typical Instruments", "Queries"]),
            ("Instruments", ["Instrument Types", "Spec Sheets", "Manufacturers", "Models"]),
            ("Loops", ["Loop Types", "Loop Functions", "Loop Templates"]),
            ("Documents", ["Drawing Types", "Drawing Block Types", "P&ID Register"])]


@app.get("/api/reference")
def api_reference():
    out = ['<ul class="tree">']
    for group, items in REF_TREE:
        out.append(f'<li><span class="node" onclick="tg(this)"><span class="ic">&#128193;</span>{group}</span><ul>')
        for it in items:
            out.append(f'<li><span class="node" onclick="msg(\'{it} — reference data not exercised yet\')">'
                       f'<span class="ic">&#128196;</span>{it}</span></li>')
        out.append("</ul></li>")
    out.append("</ul>")
    return "".join(out)


# ------------------------------------------------------------ grids
GRID_DEF = {
    "loops": {
        "title": "Loops",
        "sql": ("SELECT LOOP_ID, RTRIM(LOOP_NAME) AS [Loop No], RTRIM(LOOP_SERV) AS [Service], "
                "CAST(LOOP_NOTE AS nvarchar(2000)) AS [Note], RTRIM(CHG_STATUS) AS [Status], CHG_DATE AS [Changed] "
                "FROM <DOMAIN>.LOOP WHERE UNIT_ID={unit}"),
        "cols": ["Loop No", "Service", "Note", "Status", "Changed"],
        "filter": {"Loop No": "LOOP_NAME", "Service": "LOOP_SERV", "Note": "CAST(LOOP_NOTE AS nvarchar(2000))",
                   "Status": "CHG_STATUS"},
        "id": "LOOP_ID", "props": "loop"},
    "tags": {
        "title": "Instruments",
        "sql": ("SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME) AS [Tag Number], RTRIM(c.CMPNT_SERV) AS [Service], "
                "RTRIM(t.FUNC_TYPE_NAME) AS [Instrument Type], RTRIM(l.LOOP_NAME) AS [Loop No], "
                "RTRIM(loc.CMPNT_LOC_NAME) AS [Location], RTRIM(io.CMPNT_SYS_IO_TYPE_NAME) AS [I/O Type], "
                "RTRIM(c.CHG_STATUS) AS [Status] "
                "FROM <DOMAIN>.COMPONENT c "
                "LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
                "LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID "
                "LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID "
                "LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID "
                "WHERE c.UNIT_ID={unit}"),
        "cols": ["Tag Number", "Service", "Instrument Type", "Loop No", "Location", "I/O Type", "Status"],
        "filter": {"Tag Number": "c.CMPNT_NAME", "Service": "c.CMPNT_SERV",
                   "Instrument Type": "t.FUNC_TYPE_NAME", "Loop No": "l.LOOP_NAME",
                   "Location": "loc.CMPNT_LOC_NAME", "I/O Type": "io.CMPNT_SYS_IO_TYPE_NAME",
                   "Status": "c.CHG_STATUS"},
        "id": "CMPNT_ID", "props": "tag"},
}

OPS = {"contains": "LIKE", "=": "=", "<>": "<>", ">": ">", "<": "<", ">=": ">=", "<=": "<="}


def parse_filters(kind):
    """?f=Column|op|value (repeatable). Column whitelist from GRID_DEF."""
    whitelist = GRID_DEF[kind]["filter"]
    conds, applied = [], []
    for raw in request.args.getlist("f"):
        parts = raw.split("|")
        if len(parts) != 3:
            continue
        label, op, val = parts[0], parts[1], parts[2]
        col = whitelist.get(label)
        if not col or op not in OPS:
            continue
        col_sql = col if "." in col else f"[{col}]"
        if op == "contains":
            conds.append(f"{col_sql} LIKE '%{cs(val)}%'")
        else:
            lit = val if re.match(r"^-?\d+(\.\d+)?$", val) else f"'{cs(val)}'"
            conds.append(f"{col_sql} {OPS[op]} {lit}")
        applied.append((label, op, val))
    return conds, applied


@app.get("/grid")
def grid():
    kind = request.args.get("kind", "loops")
    uid = current_unit()
    if not uid:
        return "<div style='padding:8px;color:#a00'>Select a unit first</div>", 400
    if kind == "ent":
        return entity_grid(request.args.get("entity", "CABLE"), uid)
    if kind not in GRID_DEF:
        return "<div style='padding:8px;color:#a00'>Unknown grid</div>", 400

    d = GRID_DEF[kind]
    conds, applied = parse_filters(kind)
    type_filter = cs(request.args.get("type", ""))
    if type_filter:
        conds.append(f"RTRIM(t.FUNC_TYPE_NAME) = '{type_filter}'" if kind == "tags" else "1=1")
    where = " AND " + " AND ".join(conds) if conds else ""
    sort = request.args.get("sort", "")
    order = f" ORDER BY [{sort}]" if sort in d["cols"] else ""
    sql = d["sql"].format(unit=uid) + where + order
    try:
        rows = q(sql)
        err = ""
    except Exception as e:
        rows, err = [], str(e)[:300]
    return render_tpl(GRID_HTML, kind=kind, title=d["title"] + (
        f" — {type_filter}" if type_filter else ""), cols=d["cols"], rows=rows, err=err,
        applied=applied, idcol=0, props=d["props"], filter_cols=list(d["filter"].keys()),
        unit=uid, count=len(rows), admin=can_edit())


def entity_grid(entity, uid):
    if entity not in ("CABLE", "PANEL", "DRAWING", "LINE"):
        return "<div style='padding:8px;color:#a00'>Unknown entity</div>", 400
    cols = cols_of(entity)
    name = NAME_COL[entity] if NAME_COL.get(entity) in cols else cols[0]
    has_unit = "UNIT_ID" in cols
    head = [c for c in cols if c not in ("CHG_NUM", "SITE_ID", "PROJ_ID")][:12]
    if name not in head:
        head = [name] + head[:-1]
    conds = []
    applied = []
    whitelist = {c: c for c in head}
    for raw in request.args.getlist("f"):
        parts = raw.split("|")
        if len(parts) != 3 or parts[0] not in whitelist or parts[1] not in OPS:
            continue
        col, op, val = parts[0], parts[1], parts[2]
        if op == "contains":
            conds.append(f"[{col}] LIKE '%{cs(val)}%'")
        else:
            lit = val if re.match(r"^-?\d+(\.\d+)?$", val) else f"'{cs(val)}'"
            conds.append(f"[{col}] {OPS[op]} {lit}")
        applied.append((col, op, val))
    where = []
    if has_unit:
        where.append(f"UNIT_ID={uid}")
    where += conds
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    try:
        body = q(f"SELECT {', '.join('[' + c + ']' for c in head)} FROM <DOMAIN>.{entity}{wsql} "
                 f"ORDER BY [{name}]")
        err = ""
    except Exception as e:
        body, err = [], str(e)[:300]
    return render_tpl(GRID_HTML, kind="ent", title=f"{entity.title()}s", cols=head,
                                  rows=body, err=err, applied=applied, idcol=None, props=None,
                                  filter_cols=head, unit=uid, count=len(body), admin=can_edit())


# ------------------------------------------------------------ properties
@app.get("/props/loop/<int:lid>")
def props_loop(lid):
    r = q(f"SELECT LOOP_ID, RTRIM(LOOP_NAME), RTRIM(LOOP_SERV), CAST(LOOP_NOTE AS nvarchar(2000)), "
          f"RTRIM(CHG_STATUS), CHG_DATE, UNIT_ID FROM <DOMAIN>.LOOP WHERE LOOP_ID={lid}")
    if not r:
        return "<div style='padding:8px;color:#a00'>Loop not found</div>", 404
    f = dict(zip(["LOOP_ID", "LOOP_NAME", "LOOP_SERV", "LOOP_NOTE", "CHG_STATUS", "CHG_DATE", "UNIT_ID"], r[0]))
    return render_tpl(PROPS_HTML, kind="loop", oid=lid, f=f, admin=can_edit(), saved=False)


@app.get("/props/tag/<int:cid>")
def props_tag(cid):
    r = q(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV), CAST(c.CMPNT_NOTE AS nvarchar(2000)), "
          f"RTRIM(c.REMARK1), RTRIM(t.FUNC_TYPE_NAME), RTRIM(l.LOOP_NAME), "
          f"RTRIM(loc.CMPNT_LOC_NAME), RTRIM(io.CMPNT_SYS_IO_TYPE_NAME), RTRIM(c.CHG_STATUS) "
          f"FROM <DOMAIN>.COMPONENT c "
          f"LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
          f"LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID "
          f"LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID "
          f"LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID "
          f"WHERE c.CMPNT_ID={cid}")
    if not r:
        return "<div style='padding:8px;color:#a00'>Tag not found</div>", 404
    keys = ["CMPNT_ID", "CMPNT_NAME", "CMPNT_SERV", "CMPNT_NOTE", "REMARK1", "FUNC_TYPE", "LOOP_NAME",
            "LOC", "IO_TYPE", "CHG_STATUS"]
    return render_tpl(PROPS_HTML, kind="tag", oid=cid, f=dict(zip(keys, r[0])),
                                  admin=can_edit(), saved=False)


def audit(table, pk, oid, field, old, new):
    os.makedirs(OBS_DIR, exist_ok=True)
    rec = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "user": session.get("user"),
           "table": table, "pk": pk, "id": oid, "field": field, "old": old, "new": new}
    with open(os.path.join(OBS_DIR, "edits-%s.jsonl" % datetime.date.today()), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


@app.post("/props/loop/<int:lid>")
def save_loop(lid):
    if not can_edit():
        return "<div class='dlg'><div class='dt'>Loop</div><div class='db warn'>Access right: read-only for this login</div></div>", 403
    old = q(f"SELECT RTRIM(LOOP_NAME), RTRIM(LOOP_SERV), CAST(LOOP_NOTE AS nvarchar(2000)) FROM <DOMAIN>.LOOP WHERE LOOP_ID={lid}")
    if not old:
        return "not found", 404
    vals = {"LOOP_NAME": request.form.get("LOOP_NAME", "").strip(),
            "LOOP_SERV": request.form.get("LOOP_SERV", ""),
            "LOOP_NOTE": request.form.get("LOOP_NOTE", "")}
    if not vals["LOOP_NAME"]:
        return render_tpl(PROPS_HTML, kind="loop", oid=lid, f=dict(zip(
            ["LOOP_ID", "LOOP_NAME", "LOOP_SERV", "LOOP_NOTE", "CHG_STATUS", "CHG_DATE", "UNIT_ID"],
            q(f"SELECT LOOP_ID, RTRIM(LOOP_NAME), RTRIM(LOOP_SERV), CAST(LOOP_NOTE AS nvarchar(2000)), RTRIM(CHG_STATUS), "
              f"CHG_DATE, UNIT_ID FROM <DOMAIN>.LOOP WHERE LOOP_ID={lid}")[0])),
            admin=True, saved=False, err="Loop Number must not be empty"), 400
    sets = ", ".join(f"{k}='{cs(v)}'" for k, v in vals.items())
    run(f"UPDATE <DOMAIN>.LOOP SET {sets} WHERE LOOP_ID={lid}")
    for i, k in enumerate(vals):
        if old[0][i] != vals[k]:
            audit("LOOP", "LOOP_ID", lid, k, old[0][i], vals[k])
    r = q(f"SELECT LOOP_ID, RTRIM(LOOP_NAME), RTRIM(LOOP_SERV), CAST(LOOP_NOTE AS nvarchar(2000)), RTRIM(CHG_STATUS), "
          f"CHG_DATE, UNIT_ID FROM <DOMAIN>.LOOP WHERE LOOP_ID={lid}")
    f = dict(zip(["LOOP_ID", "LOOP_NAME", "LOOP_SERV", "LOOP_NOTE", "CHG_STATUS", "CHG_DATE", "UNIT_ID"], r[0]))
    return render_tpl(PROPS_HTML, kind="loop", oid=lid, f=f, admin=True, saved=True)


@app.post("/props/tag/<int:cid>")
def save_tag(cid):
    if not can_edit():
        return "<div class='dlg'><div class='dt'>Tag</div><div class='db warn'>Access right: read-only for this login</div></div>", 403
    old = q(f"SELECT RTRIM(CMPNT_NAME), RTRIM(CMPNT_SERV), CAST(CMPNT_NOTE AS nvarchar(2000)), RTRIM(REMARK1) "
            f"FROM <DOMAIN>.COMPONENT WHERE CMPNT_ID={cid}")
    if not old:
        return "not found", 404
    vals = {"CMPNT_NAME": request.form.get("CMPNT_NAME", "").strip(),
            "CMPNT_SERV": request.form.get("CMPNT_SERV", "")[:500],
            "CMPNT_NOTE": request.form.get("CMPNT_NOTE", "")[:2000],
            "REMARK1": request.form.get("REMARK1", "")[:2000]}
    if not vals["CMPNT_NAME"]:
        return ("<div class='dlg'><div class='dt'>Tag</div>"
                "<div class='db warn'>Tag Number must not be empty</div></div>"), 400
    sets = ", ".join(f"{k}='{cs(v)}'" for k, v in vals.items())
    run(f"UPDATE <DOMAIN>.COMPONENT SET {sets} WHERE CMPNT_ID={cid}")
    for i, k in enumerate(vals):
        if old[0][i] != vals[k]:
            audit("COMPONENT", "CMPNT_ID", cid, k, old[0][i], vals[k])
    r = q(f"SELECT c.CMPNT_ID, RTRIM(c.CMPNT_NAME), RTRIM(c.CMPNT_SERV), CAST(c.CMPNT_NOTE AS nvarchar(2000)), "
          f"RTRIM(c.REMARK1), RTRIM(t.FUNC_TYPE_NAME), RTRIM(l.LOOP_NAME), "
          f"RTRIM(loc.CMPNT_LOC_NAME), RTRIM(io.CMPNT_SYS_IO_TYPE_NAME), RTRIM(c.CHG_STATUS) "
          f"FROM <DOMAIN>.COMPONENT c "
          f"LEFT JOIN <DOMAIN>.INSTRUMENT_TYPE t ON c.CMPNT_FUNC_TYPE_ID=t.CMPNT_FUNC_TYPE_ID "
          f"LEFT JOIN <DOMAIN>.LOOP l ON c.LOOP_ID=l.LOOP_ID "
          f"LEFT JOIN <DOMAIN>.COMPONENT_LOCATION loc ON c.CMPNT_LOC_ID=loc.CMPNT_LOC_ID "
          f"LEFT JOIN <DOMAIN>.COMPONENT_SYS_IO_TYPE io ON c.CMPNT_SYS_IO_TYPE_ID=io.CMPNT_SYS_IO_TYPE_ID "
          f"WHERE c.CMPNT_ID={cid}")
    keys = ["CMPNT_ID", "CMPNT_NAME", "CMPNT_SERV", "CMPNT_NOTE", "REMARK1", "FUNC_TYPE", "LOOP_NAME",
            "LOC", "IO_TYPE", "CHG_STATUS"]
    return render_tpl(PROPS_HTML, kind="tag", oid=cid, f=dict(zip(keys, r[0])), admin=True, saved=True)


@app.get("/ede")
def ede():
    return ("<div style='padding:12px;color:#555'>EDE module is not active yet — "
            "it will be exercised later.</div>")


# ============================================================ templates
CSS = """
*{box-sizing:border-box}
body{margin:0;font-family:Tahoma,'Segoe UI',sans-serif;font-size:11px;background:#808080;
     height:100vh;display:flex;flex-direction:column;overflow:hidden;color:#000}
.menubar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;align-items:center;padding:1px 2px;position:relative;z-index:50}
.menuitem{padding:2px 8px;cursor:default;border:1px solid transparent;position:relative}
.menuitem:hover{background:#B6BDD2;border-color:#0A246A}
.menuitem .dd{display:none;position:absolute;left:0;top:100%;min-width:190px;background:#FFF;border:1px solid #0A246A;
     box-shadow:2px 2px 4px rgba(0,0,0,.3);z-index:60}
.menuitem:hover .dd{display:block}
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
.dock-left{width:280px;flex:0 0 280px}
.center{flex:1}
.dock-right{width:250px;flex:0 0 250px}
.pane-title{background:linear-gradient(to right,#0A246A,#A6CAF0);color:#fff;font-weight:bold;
            padding:2px 5px;display:flex;justify-content:space-between;align-items:center;font-size:11px}
.pane-title span.x{cursor:pointer;font-weight:normal}
.pane-body{flex:1;overflow:auto;background:#fff}
.pane-foot{background:#ECE9D8;border-top:1px solid #919B9C;padding:1px 5px;font-size:10px;
           display:flex;justify-content:space-between;align-items:center}
.tree{padding:4px;list-style:none;margin:0;font-size:11px}
.tree ul{list-style:none;margin:0;padding-left:14px}
.tree li{padding:1px 0;white-space:nowrap}
.node{display:inline-flex;align-items:center;gap:4px;padding:1px 3px;cursor:pointer;border:1px solid transparent}
.node:hover{background:#E8EEF7;border-color:#B6BDD2}
.node.sel{background:#0A246A;color:#fff}
.node .ic{width:12px;display:inline-block;text-align:center}
.tabbar{background:#ECE9D8;border-bottom:1px solid #919B9C;display:flex;gap:2px;padding:2px 4px 0}
.tab{background:#D4D0C8;border:1px solid #919B9C;border-bottom:none;padding:3px 10px;font-size:11px;
     cursor:pointer;border-radius:3px 3px 0 0}
.tab.active{background:#fff;font-weight:bold}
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
.dlgwrap{position:fixed;inset:0;background:rgba(0,0,0,.18);z-index:200;display:flex;
         align-items:flex-start;justify-content:center;padding-top:70px}
.dlg{width:440px;background:#ECE9D8;border:1px solid #0A246A;box-shadow:3px 3px 8px rgba(0,0,0,.4)}
.dlg.wide{width:620px}
.dt{background:linear-gradient(to right,#0A246A,#A6CAF0);color:#fff;font-weight:bold;padding:2px 5px;
    display:flex;justify-content:space-between}
.dt .x{cursor:pointer;font-weight:normal}
.db{padding:8px}
.df{background:#ECE9D8;border-top:1px solid #919B9C;padding:5px;display:flex;justify-content:flex-end;gap:6px}
.df button{font-family:inherit;font-size:11px;padding:2px 12px;border:1px solid #919B9C;background:#ECE9D8;cursor:pointer}
.df button:hover{background:#FFE8A6}
.df button.pri{font-weight:bold;border-color:#0A246A}
label.row{display:flex;align-items:center;gap:6px;margin-bottom:5px}
label.row span{width:120px;color:#333}
label.row input,label.row select{flex:1;border:1px solid #7F9DB9;padding:2px 4px;font-size:11px;font-family:inherit}
.ro{background:#F5F5F5;color:#333}
.warn{color:#a00;font-weight:bold}
.ok{color:#060;font-weight:bold}
.note{color:#555;font-size:10px;margin-top:6px}
""".strip()

LOGIN_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>INTERGRAPH SMART INSTRUMENTATION</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:Tahoma,'Segoe UI',sans-serif;font-size:12px;background:#2F5C8F;
     height:100vh;display:flex;flex-direction:column;color:#000}
.titlebar{background:linear-gradient(to bottom,#3B74B8,#25548C);color:#fff;height:32px;
          display:flex;align-items:center;gap:6px;padding:0 8px;font-size:12px;
          font-weight:bold;letter-spacing:1px;text-transform:uppercase}
.titlebar .ico{width:18px;height:18px;background:#fff;color:#25548C;border-radius:3px;font-size:9px;
               font-weight:bold;display:flex;align-items:center;justify-content:center}
.titlebar .sp{margin-left:auto;display:flex;align-items:center;gap:8px;font-weight:normal;font-size:12px}
.titlebar .q{border:1px solid #fff;border-radius:9px;width:16px;height:16px;text-align:center;line-height:14px;font-size:10px}
.win{flex:1;display:flex;margin:0 6px 6px;border:1px solid #1B3F6B;overflow:hidden}
.left{flex:1;background:linear-gradient(135deg,#7FB6E0 0%,#3B74B8 45%,#1F4A7C 100%);position:relative}
.left .cube{position:absolute;left:12px;bottom:12px;width:26px;height:26px;
            background:linear-gradient(135deg,rgba(255,255,255,.5),rgba(255,255,255,.15));
            transform:rotate(45deg);border:1px solid rgba(255,255,255,.4)}
.right{width:370px;background:#fff;padding:80px 26px 0}
.lbl{margin:0 0 3px;color:#333}
input[type=text],input[type=password],select{width:100%;border:1px solid #7F9DB9;padding:3px 4px;
      font-size:12px;font-family:inherit;margin-bottom:14px;background:#fff}
.btn{width:100%;padding:4px;font-size:12px;font-family:inherit;border:1px solid #7F9DB9;
     background:#ECE9D8;cursor:pointer;margin-bottom:26px}
.btn:hover{background:#FFE8A6}
.prof{display:flex;align-items:center;gap:6px;color:#333;margin-bottom:6px}
select[disabled]{background:#ECE9D8;color:#666}
.err{color:#a00;margin:0 0 10px;font-size:11px;font-weight:bold}
.foot{font-size:10px;color:#666;margin-top:18px}
</style></head><body>
<div class="titlebar"><span class="ico">Ins</span><span>Intergraph Smart Instrumentation</span>
  <span class="sp"><span class="q">?</span><span style="opacity:.5">|</span><span>&#10005;</span></span></div>
<div class="win">
  <div class="left"><div class="cube"></div></div>
  <div class="right">
    <form method="post" action="/login">
      {% if err %}<div class="err">{{ err }}</div>{% endif %}
      <p class="lbl">Username</p>
      <input type="text" name="username" autocomplete="username" autofocus>
      <p class="lbl">Password</p>
      <input type="password" name="password" autocomplete="current-password">
      <button class="btn" type="submit">Login</button>
      <div class="prof"><span>&#708;</span><span>Profiles</span></div>
      <p class="lbl">Name</p>
      <select disabled><option>{{ profile }}</option></select>
      <div class="foot">Credentials are verified against the SPI database; access rights follow the
      logged-in SPI user. SSOT: {{ profile }}</div>
    </form>
  </div>
</div>
</body></html>"""

PICKER_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Smart Instrumentation - {{ domain }}</title><style>{{ css|safe }}</style></head><body>
<div class="menubar">
  <div class="menuitem">File</div><div class="menuitem">Modules</div>
  <div class="menuitem">SmartPlant</div><div class="menuitem">Tools</div>
  <div class="menuitem">Window</div><div class="menuitem">Help</div>
  <div class="right">Intergraph SmartPlant Instrumentation &middot; {{ domain }}</div>
</div>
<div class="toolbar">
  <button class="tbtn" disabled>Close</button><button class="tbtn" disabled>Open</button>
  <div class="sep"></div>
  <button class="tbtn" disabled>EDE</button>
  <button class="tbtn" disabled>Index</button>
  <div class="tsearch"><span>User:</span><b>{{ user }}</b></div>
</div>
<div class="workspace">
  <div class="dock center" style="background:#fff">
    <div class="pane-body"></div>
    <div class="pane-foot"><span>No unit selected</span><span>workspace empty</span></div>
  </div>
</div>
<div class="statusbar"><div>Ready</div><div>Select a unit to activate the workspace</div>
  <div>SSOT: {{ domain }}</div></div>

<div class="dlgwrap">
  <div class="dlg">
    <div class="dt"><span>Select Unit</span><span class="x">&#10005;</span></div>
    <form class="db" method="post" action="/unit">
      <label class="row"><span>Plant</span>
        <select name="plant" id="plant" onchange="fillArea()">
          {% for pid, pname, aid, aname, uid, uname, unum in units|unique(attribute='1') %}
          <option value="{{ pid }}">{{ pname }}</option>
          {% endfor %}
        </select></label>
      <label class="row"><span>Area</span><select name="area" id="area" onchange="fillUnit()"></select></label>
      <label class="row"><span>Unit No</span><select name="unit_id" id="unit"></select></label>
      <div class="note">Workspace opens empty; only the selected unit and its grids are loaded.</div>
      <div class="df"><button type="button" onclick="history.back()">Cancel</button>
        <button class="pri" type="submit">Open</button></div>
    </form>
  </div>
</div>
<script>
var DATA = {{ units|tojson }};
function opts(sel, arr) {
  sel.innerHTML = arr.map(function (o) { return '<option value="' + o[0] + '">' + o[1] + '</option>'; }).join('');
}
function plants() {
  var seen = {}, out = [];
  DATA.forEach(function (r) { if (!seen[r[0]]) { seen[r[0]] = 1; out.push([r[0], r[1]]); } });
  return out;
}
function fillArea() {
  var pid = document.getElementById('plant').value;
  var seen = {}, out = [];
  DATA.forEach(function (r) { if (r[0] === pid && !seen[r[2]]) { seen[r[2]] = 1; out.push([r[2], r[3]]); } });
  opts(document.getElementById('area'), out); fillUnit();
}
function fillUnit() {
  var pid = document.getElementById('plant').value, aid = document.getElementById('area').value;
  var out = DATA.filter(function (r) { return r[0] === pid && r[2] === aid; })
                .map(function (r) { return [r[4], r[5]]; });
  opts(document.getElementById('unit'), out);
}
opts(document.getElementById('plant'), plants()); fillArea();
</script>
</body></html>"""

SHELL_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Smart Instrumentation - {{ domain }}</title>
<script src="https://unpkg.com/htmx.org@2.0.0"></script>
<style>{{ css|safe }}</style></head><body>

<div class="menubar">
  <div class="menuitem">File<div class="dd">
    <div onclick="msg('Not exercised yet')">Open Lower Level...</div>
    <div onclick="msg('Not exercised yet')">Print</div>
    <div onclick="location.href='/logout'">Log Out</div>
  </div></div>
  <div class="menuitem">Modules<div class="dd">
    <div class="dis" title="EDE is exercised in a later session">Engineering Data Editor (EDE)</div>
    <div class="dis">Instrument Index (folded into EDE)</div>
  </div></div>
  <div class="menuitem">SmartPlant<div class="dd"><div class="dis">Not exercised yet</div></div></div>
  <div class="menuitem">Tools<div class="dd">
    <div onclick="tgPane('leftdock')">Domain Explorer</div>
    <div onclick="tgPane('rightdock')">Reference Explorer</div>
    <div onclick="msg('Not exercised yet')">Options...</div>
  </div></div>
  <div class="menuitem">Window<div class="dd">
    <div onclick="tgPane('leftdock')">Domain Explorer</div>
    <div onclick="tgPane('rightdock')">Reference Explorer</div>
    <div onclick="document.getElementById('main').innerHTML=''">Close All</div>
  </div></div>
  <div class="menuitem">Help<div class="dd"><div onclick="msg('SPI web mirror - SSOT CLIENT/LNG')">About</div></div></div>
  <div class="right">{{ user }}{% if group %} &middot; {{ group }}{% endif %}
    &middot; {{ 'write' if admin else 'read-only' }} &middot; {{ domain }}</div>
</div>

<div class="toolbar">
  <button class="tbtn" disabled>Close</button>
  <button class="tbtn" disabled>Open lowe...</button>
  <button class="tbtn" disabled>Generate R...</button>
  <div class="sep"></div>
  <button class="tbtn" disabled title="EDE is activated later, via Modules">EDE</button>
  <button class="tbtn" disabled title="Folded into EDE">Index</button>
  <button class="tbtn" disabled>Specificati...</button>
  <button class="tbtn" disabled>Wiring</button>
  <button class="tbtn" disabled>Process Ds...</button>
  <button class="tbtn" disabled>Calculation</button>
  <button class="tbtn" disabled>Loop Dwgs</button>
  <button class="tbtn" disabled>Hook-Ups</button>
  <div class="sep"></div>
  <button class="tbtn" onclick="tgPane('leftdock')">Domain Explorer</button>
  <button class="tbtn" onclick="tgPane('rightdock')">Reference Explorer</button>
  <button class="tbtn" onclick="clearUnit()" title="Close the active unit and pick another">Change Unit</button>
  <div class="tsearch"><span>Unit:</span><b>{{ info.unit }}</b></div>
</div>

<div class="workspace">
  <div class="dock dock-left" id="leftdock">
    <div class="pane-title"><span>Domain Explorer</span>
      <span class="x" onclick="tgPane('leftdock')">&#10005;</span></div>
    <div class="pane-body" id="treebody" hx-get="/api/tree" hx-trigger="load">
      <div style="padding:6px;color:#666">Loading Domain Explorer...</div>
    </div>
    <div class="pane-foot"><span>List Count:1</span><span>Domain Explorer</span></div>
  </div>

  <div class="dock center">
    <div class="tabbar"><div class="tab active" id="tabtitle">Workspace</div></div>
    <div class="pane-body" id="main" style="position:relative"></div>
    <div id="dlgslot"></div>
  </div>

  <div class="dock dock-right" id="rightdock">
    <div class="pane-title"><span>Reference Explorer</span>
      <span class="x" onclick="tgPane('rightdock')">&#10005;</span></div>
    <div class="pane-body" id="reftree" hx-get="/api/reference" hx-trigger="load">
      <div style="padding:6px;color:#666">Loading Reference Explorer...</div>
    </div>
    <div class="pane-foot"><span>List Count:74</span><span>Reference Explorer</span></div>
  </div>
</div>

<div class="statusbar">
  <div id="stmsg">Ready</div>
  <div>{{ info.path }}</div>
  <div>Unit {{ info.unit_id }}</div>
  <div>{{ user }} &middot; {{ 'write' if admin else 'read-only' }}</div>
</div>

<script>
function msg(t){ document.getElementById('stmsg').textContent = t; }
function tg(el){
  var ul = el.parentElement.querySelector('ul');
  if (ul) ul.style.display = (ul.style.display === 'none' ? '' : 'none');
}
function tgPane(id){
  var el = document.getElementById(id);
  el.style.display = (el.style.display === 'none' ? 'flex' : 'none');
}
function setTab(t){ document.getElementById('tabtitle').textContent = t; }
function openLoop(id){ setTab('Loop ' + id);
  htmx.ajax('GET','/props/loop/' + id,{target:'#dlgslot'}); }
function openTag(id){ setTab('Tag ' + id);
  htmx.ajax('GET','/props/tag/' + id,{target:'#dlgslot'}); }
function closeDlg(){ document.getElementById('dlgslot').innerHTML = ''; }
function clearUnit(){ var f=document.createElement('form'); f.method='post'; f.action='/unit/clear';
  document.body.appendChild(f); f.submit(); }
function openGrid(kind, extra){
  var u = '/grid?kind=' + kind + (extra ? '&' + extra : '');
  htmx.ajax('GET', u, {target:'#main'});
  setTab(kind);
}
</script>
</body></html>"""

GRID_HTML = """<div id="gridctx" data-kind="{{ kind }}" data-unit="{{ unit }}"></div>
<div class="gridbar">
  <b>{{ title }}</b>
  <span style="color:#666">{{ count }} row(s)</span>
  <button class="tbtn" onclick="showFilter()">Filter&#8230;</button>
  {% for a in applied %}<span style="background:#FFD485;border:1px solid #C28B23;padding:0 4px">
    {{ a[0] }} {{ a[1] }} {{ a[2] }}</span>{% endfor %}
  {% if applied %}<button class="tbtn" onclick="clearFilters()">Clear</button>{% endif %}
  <span style="margin-left:auto;color:#666">double-click a row to open properties</span>
</div>
{% if err %}<div style="padding:6px;color:#a00">{{ err }}</div>{% endif %}
<table class="g"><thead><tr>
{% for c in cols %}<th onclick="sortBy('{{ c }}')">{{ c }}</th>{% endfor %}
</tr></thead><tbody>
{% for r in rows %}
<tr {% if props %}ondblclick="open{{ 'Loop' if props=='loop' else 'Tag' }}({{ r[0] }})"{% endif %}>
{% for v in r %}<td>{{ v }}</td>{% endfor %}
</tr>
{% endfor %}
{% if not rows %}<tr><td colspan="{{ cols|length }}" style="color:#666">No rows</td></tr>{% endif %}
</tbody></table>

<div id="filterdlg" style="display:none">
  <div class="dlgwrap" onclick="if(event.target===this)hideFilter()">
    <div class="dlg">
      <div class="dt"><span>Filter Definition</span><span class="x" onclick="hideFilter()">&#10005;</span></div>
      <div class="db">
        <label class="row"><span>Field</span>
          <select id="fcol">{% for c in filter_cols %}<option>{{ c }}</option>{% endfor %}</select></label>
        <label class="row"><span>Operator</span>
          <select id="fop"><option value="contains">contains</option><option value="=">=</option>
          <option value="<>">&lt;&gt;</option><option value="&gt;">&gt;</option>
          <option value="&lt;">&lt;</option><option value="&gt;=">&gt;=</option>
          <option value="&lt;=">&lt;=</option></select></label>
        <label class="row"><span>Value</span><input id="fval" placeholder="e.g. 31208"></label>
        <div class="note">Filters apply to the active unit only. Repeat Filter to add a condition.</div>
      </div>
      <div class="df"><button onclick="hideFilter()">Cancel</button>
        <button class="pri" onclick="applyFilter()">OK</button></div>
    </div>
  </div>
</div>

<script>
function currentParams(){
  var p = new URLSearchParams({kind: document.getElementById('gridctx').dataset.kind});
  var u = new URL(location.href).searchParams;
  u.getAll('f').forEach(function(v){ p.append('f', v); });
  if (u.get('type')) p.set('type', u.get('type'));
  if (u.get('entity')) p.set('entity', u.get('entity'));
  return p;
}
function showFilter(){ document.getElementById('filterdlg').style.display = ''; }
function hideFilter(){ document.getElementById('filterdlg').style.display = 'none'; }
function applyFilter(){
  var p = currentParams();
  p.append('f', document.getElementById('fcol').value + '|' +
                document.getElementById('fop').value + '|' +
                document.getElementById('fval').value);
  htmx.ajax('GET', '/grid?' + p.toString(), {target:'#main'});
  hideFilter();
}
function clearFilters(){ var p = currentParams();
  htmx.ajax('GET', '/grid?' + p.toString(), {target:'#main'}); }
function sortBy(col){ var p = currentParams(); p.set('sort', col);
  htmx.ajax('GET', '/grid?' + p.toString(), {target:'#main'}); }
</script>"""

PROPS_HTML = """<div class="dlgwrap" onclick="if(event.target===this)closeDlg()">
  <div class="dlg wide">
    <div class="dt"><span>{{ 'Loop Number Properties' if kind=='loop' else 'Tag Number Properties' }}
      &mdash; {{ f.LOOP_NAME if kind=='loop' else f.CMPNT_NAME }}</span>
      <span class="x" onclick="closeDlg()">&#10005;</span></div>
    <form class="db" method="post" action="/props/{{ kind }}/{{ oid }}"
          hx-post="/props/{{ kind }}/{{ oid }}" hx-target="#dlgslot">
      {% if saved %}<div class="ok" style="margin-bottom:6px">Saved.</div>{% endif %}
      {% if err %}<div class="warn" style="margin-bottom:6px">{{ err }}</div>{% endif %}
      {% if not admin %}<div class="warn" style="margin-bottom:6px">Read-only: this login has no
        write access right.</div>{% endif %}
      {% if kind == 'loop' %}
        <label class="row"><span>Loop Number</span>
          <input name="LOOP_NAME" value="{{ f.LOOP_NAME }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Service</span>
          <input name="LOOP_SERV" value="{{ f.LOOP_SERV }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Note</span>
          <input name="LOOP_NOTE" value="{{ f.LOOP_NOTE }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Status</span><input class="ro" value="{{ f.CHG_STATUS }}" readonly></label>
        <label class="row"><span>Changed</span><input class="ro" value="{{ f.CHG_DATE }}" readonly></label>
        <label class="row"><span>Unit ID</span><input class="ro" value="{{ f.UNIT_ID }}" readonly></label>
      {% else %}
        <label class="row"><span>Tag Number</span>
          <input name="CMPNT_NAME" value="{{ f.CMPNT_NAME }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Service</span>
          <input name="CMPNT_SERV" value="{{ f.CMPNT_SERV }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Note</span>
          <input name="CMPNT_NOTE" value="{{ f.CMPNT_NOTE }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Remark 1</span>
          <input name="REMARK1" value="{{ f.REMARK1 }}" {% if not admin %}readonly class="ro"{% endif %}></label>
        <label class="row"><span>Instrument Type</span><input class="ro" value="{{ f.FUNC_TYPE }}" readonly></label>
        <label class="row"><span>Loop No</span><input class="ro" value="{{ f.LOOP_NAME }}" readonly></label>
        <label class="row"><span>Location</span><input class="ro" value="{{ f.LOC }}" readonly></label>
        <label class="row"><span>I/O Type</span><input class="ro" value="{{ f.IO_TYPE }}" readonly></label>
        <label class="row"><span>Status</span><input class="ro" value="{{ f.CHG_STATUS }}" readonly></label>
      {% endif %}
      <div class="note">Writes go straight to {{ domain }} through the SPI schema; each change is appended
        to ui-observations/edits-&lt;date&gt;.jsonl.</div>
      <div class="df"><button type="button" onclick="closeDlg()">Cancel</button>
        {% if admin %}<button class="pri" type="submit">Apply</button>{% endif %}</div>
    </form>
  </div>
</div>"""


@app.after_request
def inject_css(resp):
    return resp


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8765")), threaded=True)

