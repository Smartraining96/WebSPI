# ponytail: spi_client — Oracle 100.103.3.70:1521/INTOOLS + MSSQL dell380:1433/CLIENT.
# Two backends, selected per-request by env["SPI_BACKEND"] ("mssql" or oracle default).
import os
import re
import threading
try:
    import oracledb
except Exception:
    oracledb = None
try:
    import pyodbc
except Exception:
    pyodbc = None

def load_env(path=None):
    env = {}
    for p in [path, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
              os.path.join(os.path.dirname(os.path.abspath(__file__)), "env_compaq.env")]:
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        env[k.strip()] = v.strip()
    env.update({k: os.environ[k] for k in os.environ if k.startswith(("SPI_", "MSSQL_", "MSSQL2_"))})
    return env

ENV = load_env()
_pool = None

def _pool_get():
    global _pool
    if _pool is None:
        _pool = oracledb.create_pool(
            user=ENV["SPI_DB_USER"],
            password=ENV["SPI_DB_PASS"],
            host=ENV.get("SPI_DB_HOST", "100.103.3.70"),
            port=int(ENV.get("SPI_DB_PORT", "1521")),
            service_name=ENV.get("SPI_DB_SERVICE", "INTOOLS"),
            min=1, max=4, increment=1,
        )
    return _pool

# ---------------------------------------------------------------- Oracle path
def _tsql_to_oracle(sql):
    s = sql
    m = re.search(r"\bTOP\s+(\d+)\b", s, re.I)
    if m:
        s = re.sub(r"\bTOP\s+\d+\s*", "", s, count=1, flags=re.I)
        s = s.rstrip().rstrip(";") + f" FETCH FIRST {m.group(1)} ROWS ONLY"
    s = re.sub(r"\bISNULL\(", "NVL(", s, flags=re.I)
    s = re.sub(r"\bCAST\(([^()]*)\s+AS\s+VARCHAR(?:\(\d+\))?\)", r"CAST(\1 AS VARCHAR2(4000))", s, flags=re.I)
    s = re.sub(r"\bGETDATE\(\)", "SYSDATE", s, flags=re.I)
    s = re.sub(r"\bLEN\(", "LENGTH(", s, flags=re.I)
    # INFORMATION_SCHEMA.TABLES -> ALL_TABLES
    s = re.sub(
        r"SELECT\s+TABLE_NAME\s+FROM\s+INFORMATION_SCHEMA\.TABLES\s+WHERE\s+TABLE_SCHEMA\s*=\s*'([^']+)'",
        r"SELECT TABLE_NAME FROM ALL_TABLES WHERE OWNER='\1'", s, flags=re.I)
    # INFORMATION_SCHEMA.COLUMNS -> ALL_TAB_COLUMNS
    s = re.sub(
        r"SELECT\s+(.+?)\s+FROM\s+INFORMATION_SCHEMA\.COLUMNS\s+WHERE\s+TABLE_NAME\s*=\s*'([^']+)'(\s+AND\s+TABLE_SCHEMA\s*=\s*'([^']+)')?",
        lambda m: f"SELECT {m.group(1)} FROM ALL_TAB_COLUMNS WHERE TABLE_NAME='{m.group(2)}'" + (f" AND OWNER='{m.group(4)}'" if m.group(4) else ""),
        s, flags=re.I)
    # Admin catalog: SPI_DBAMN.x -> admin schema env
    admin = ENV.get("SPI_ADMIN_SCHEMA", ENV.get("SPI_DOMAIN", "LNG"))
    s = re.sub(r"\bSPI_DBAMN\.", admin + ".", s, flags=re.I)
    # INTOOLS_USER login id: quoted-string literal on USER_ID -> IN_USER_NAME (USER_ID is NUMBER in Oracle)
    s = re.sub(r"(?<![.\w])USER_ID\s*=\s*'([^']*)'", r"IN_USER_NAME='\1'", s, flags=re.I)
    # Bracketed aliases: AS [Tag Number] -> AS "Tag Number"
    s = re.sub(r"\[([A-Za-z0-9_ #&/%()+.-]+)\]", r'"\1"', s)
    # Oracle: empty-string literal '' is NULL -> `RTRIM(x) != ''` matches nothing.
    # LENGTH-based form avoids '' literals (ORA-12704 on NVARCHAR columns).
    s = re.sub(r"(RTRIM\([^()]*\))\s*!=\s*''", r"NVL(LENGTH(\1), -1) > 0", s)
    # CONVERT(nvarchar[(n)|max], expr) -> CAST(expr AS VARCHAR2(4000)); leave 3-arg datetime CONVERT alone
    s = re.sub(r"CONVERT\(\s*N?VARCHAR\s*(?:\(\s*(?:MAX|\d+)\s*\))?\s*,\s*([^,()]*)\s*\)",
               r"CAST(\1 AS VARCHAR2(4000))", s, flags=re.I)
    # String concat: X + '%' -> X || '%'
    s = re.sub(r"(\)\s*)\+\s*'", r"\1|| '", s)
    s = re.sub(r"'%\s*\+\s*(?=[A-Za-z(])", r"'% || ", s)
    # CONCAT(a,b,c) -> a||b||c (Oracle CONCAT only 2 args), nested-safe
    for _ in range(20):
        m = re.search(r"\bCONCAT\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)", s, flags=re.I)
        if not m:
            break
        args = _split_args(m.group(1))
        s = s[:m.start()] + " || ".join(a.strip() for a in args) + s[m.end():]
    # SUBSTRING(c, off, len) -> SUBSTR(c, off, len)
    s = re.sub(r"\bSUBSTRING\s*\(([^()]+),\s*([^()]+),\s*([^()]+)\)",
               r"SUBSTR(\1, \2, \3)", s, flags=re.I)
    return s

def spi_query(sql, env=None):
    e = env or ENV
    if _is_mssql(e):
        return _mssql_query(_oracle_to_mssql(sql), e)
    sql = _tsql_to_oracle(sql)
    pool = _pool_get()
    with pool.acquire() as cn:
        with cn.cursor() as cur:
            try:
                cur.execute(sql)
            except Exception:
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sql_errors.log"), "a") as lg:
                    lg.write("----\n" + sql + "\n")
                raise
            if cur.description:
                return [list(r) for r in cur.fetchall()]
            return []

def _ensure_current_info(cur, cn):
    """SPI triggers (e.g. TR_U_COMPONENT -> P_pause_triggers) do
    SELECT PAUSE_AT_FLG FROM CURRENT_INFO WHERE SESSION_ID = USERENV('SESSIONID').
    A WebSPI pool session has no row -> NO_DATA_FOUND -> ORA-20595 on every DML.
    Mirror what the SPI UI does: register this session with pause flags off."""
    dom = ENV.get("SPI_DOMAIN", "LNG")
    cur.execute("SELECT USERENV('SESSIONID') FROM DUAL")
    sid = cur.fetchone()[0]
    cur.execute(f"SELECT COUNT(*) FROM {dom}.CURRENT_INFO WHERE SESSION_ID = :s", s=sid)
    if cur.fetchone()[0] == 0:
        cur.execute(
            f"INSERT INTO {dom}.CURRENT_INFO "
            "(SESSION_ID, USER_NAME, PROJ_ID, ROW_ID, PAUSE_AT_FLG, PAUSE_TR_FLG) "
            "VALUES (:s, :u, :p, 1, 0, 0)",
            s=sid, u=ENV.get("SPI_DB_USER", "DBA"),
            p=int(ENV.get("SPI_PROJ_ID", "4001")))
        cn.commit()

def _null_defaults(sql, params):
    """ISNULL(:x, 'lit') / COALESCE(:x, 'lit') where :x is None -> the literal.

    FreeTDS loses the type of a NULL parameter, so such a bind can match nothing
    on MSSQL. Replacing the wrapper with a bare '(...)' keeps the SQL valid on
    both engines (Oracle never reaches here with a NULL default bind).
    """
    for name, val in (params or {}).items():
        if val is None:
            sql = re.sub(r"(?i)\b(?:ISNULL|COALESCE)\s*\(\s*:%s\s*," % re.escape(name), "(", sql)
    return sql


_SPEC_COLS: dict[str, object] = {}


def fix_cols(sql: str, env=None) -> str:
    """MSSQL only: heal columns the Oracle schema has but this server does not.

    Rewrites `ALIAS.COL` that the aliased table lacks, preferring a same-suffix
    column on that table, then the column on another table already joined here,
    and finally NULL. Lets one report SQL run on both servers.
    """
    e = env or ENV
    if not _is_mssql(e):
        return sql
    idx = _col_index(e)
    if not idx or not idx.get("t"):
        return sql
    aliases = {m.group(2).upper(): m.group(1).split(".")[-1].upper()
               for m in re.finditer(r"(?:FROM|JOIN)\s+([A-Za-z0-9_.]+)\s+([A-Za-z][A-Za-z0-9_]*)", sql)}
    for m in re.finditer(r"\b([A-Z][A-Z0-9_]{0,3})\.([A-Z][A-Z0-9_]{2,})", sql):
        al, col = m.group(1).upper(), m.group(2).upper()
        tbl = aliases.get(al)
        if not tbl or col in idx["t"].get(tbl, ()):
            continue
        sub = None
        cands = [c for c in idx["t"].get(tbl, ()) if c.endswith(col)]
        if len(cands) == 1:
            sub = "%s.%s" % (al, cands[0])
        elif cands:
            sub = "%s.%s" % (al, sorted(cands, key=len)[-1])
        else:
            for t in idx["c"].get(col, ()):
                al2 = next((a for a, tt in aliases.items() if tt == t and a != al), None)
                if al2:
                    sub = "%s.%s" % (al2, col)
                    break
        if sub is None:
            sub = "NULL"
        sql = re.sub(r"\b%s\.%s\b" % (al, col), sub, sql)
    return sql


def _col_index(env=None):
    """{'t': {TABLE: {COL}}, 'c': {COL: (TABLE,)}} for one domain, cached."""
    e = env or ENV
    key = "idx:" + (_mssql_dsn(e) if _is_mssql(e) else str(e.get("SPI_DOMAIN")))
    if key not in _SPEC_COLS:
        t: dict[str, set] = {}
        try:
            rows = spi_query(
                "SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA='%s'" % str(e.get("SPI_DOMAIN") or "TLNG"), e) or []
            for r in rows:
                t.setdefault(str(r[0]).upper(), set()).add(str(r[1]).upper())
        except Exception:
            t = {}
        c: dict[str, list] = {}
        for tbl in sorted(t):
            for col in t[tbl]:
                c.setdefault(col, []).append(tbl)
        _SPEC_COLS[key] = {"t": t, "c": {k: tuple(v) for k, v in c.items()}}
    return _SPEC_COLS[key]


def spec_udf_cols(env=None):
    """SPEC_UDF_* columns that actually exist on SPEC_SHEET_DATA (per env, cached)."""
    e = env or ENV
    key = _mssql_dsn(e) if _is_mssql(e) else str(e.get("SPI_DOMAIN"))
    if key not in _SPEC_COLS:
        try:
            rows = spi_query(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA='%s' AND TABLE_NAME='SPEC_SHEET_DATA'"
                % str(e.get("SPI_DOMAIN") or "TLNG"), e) or []
            _SPEC_COLS[key] = {str(r[0]) for r in rows}
        except Exception:
            _SPEC_COLS[key] = set()
    return _SPEC_COLS[key]


def fix_spec_cols(sql: str, env=None) -> str:
    """MSSQL only: SPEC_SHEET_DATA lacks some SPEC_UDF_* that Oracle has.

    Rewrite `S.SPEC_UDF_x` to an ADD_SPEC1 lookup (that table holds the values
    here), or to NULL when the column exists nowhere, so one overlay SQL keeps
    working on both servers.
    """
    have = spec_udf_cols(env)
    if not have:
        return sql
    for col in sorted(set(re.findall(r"\bS\.(SPEC_UDF_\w+)", sql))):
        if col in have:
            continue
        repl = ("(SELECT MAX(A.%s) FROM TLNG.ADD_SPEC1 A WHERE A.CMPNT_ID = S.CMPNT_ID)" % col
                if col in spec_add_cols(env) else "NULL")
        sql = re.sub(r"\bS\.%s\b" % col, repl, sql)
    return sql


def spec_add_cols(env=None):
    """SPEC_UDF_* columns present on ADD_SPEC1 (per env, cached)."""
    e = env or ENV
    key = "add:" + (_mssql_dsn(e) if _is_mssql(e) else str(e.get("SPI_DOMAIN")))
    if key not in _SPEC_COLS:
        try:
            rows = spi_query(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA='%s' AND TABLE_NAME='ADD_SPEC1'"
                % str(e.get("SPI_DOMAIN") or "TLNG"), e) or []
            _SPEC_COLS[key] = {str(r[0]) for r in rows}
        except Exception:
            _SPEC_COLS[key] = set()
    return _SPEC_COLS[key]


def spi_select_params(sql: str, params: dict | None = None, env=None,
                      schema: str | None = None) -> list[dict]:
    """Bound SELECT that runs on either backend (Oracle :name binds / MSSQL ? binds).

    '<DOMAIN>' and a leading 'TLNG.'/'LNG.' schema are rewritten to the active
    domain, and Oracle-only syntax is translated per backend, so one report SQL
    serves both servers. Returns a list of lower-cased column dicts.
    """
    e = env or ENV
    params = dict(params or {})
    dom = str(schema or e.get("SPI_DOMAIN") or "TLNG").strip().strip(".") or "TLNG"
    sql = sql.replace("<DOMAIN>.", dom + ".").replace("<DOMAIN>", dom)
    sql = re.sub(r"(?i)\b(?:TLNG|LNG)\.", dom + ".", sql)
    if _is_mssql(e):
        q = _oracle_to_mssql(sql)
        q = _null_defaults(q, params)
        order: list[str] = []

        def _b(m):
            order.append(m.group(1))
            return "?"

        q = re.sub(r":([A-Za-z_]\w*)", _b, q)
        vals = tuple(params.get(k) for k in order)
        for attempt in (0, 1):
            try:
                cur = _mssql_conn(e).cursor()
                cur.execute(q, vals)
                if not cur.description:
                    return []
                cols = [str(c[0]) for c in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
            except Exception:
                cn = getattr(_mssql_local, "conns", {}).pop(_mssql_dsn(e), None)
                if cn:
                    try:
                        cn.close()
                    except Exception:
                        pass
                if attempt:
                    raise
    q = _tsql_to_oracle(sql)
    used = set(re.findall(r":([A-Za-z_]\w*)", q))
    vals = {k: v for k, v in params.items() if k in used}
    pool = _pool_get()
    with pool.acquire() as cn:
        with cn.cursor() as cur:
            cur.execute(q, vals)
            cols = [str(d[0]).lower() for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]


def spi_exec(sql, env=None):
    e = env or ENV
    if _is_mssql(e):
        return _mssql_exec(sql, e)
    pool = _pool_get()
    with pool.acquire() as cn:
        with cn.cursor() as cur:
            _ensure_current_info(cur, cn)
            cur.execute(_tsql_to_oracle(sql))
            cn.commit()
            return cur.rowcount

def _qa_qualify(sql: str, e: dict) -> str:
    """Qualify EDE SQL without importing app (circular). app's richer helper wins."""
    try:
        from app import auto_qualify as _aq
        return _aq(sql, e.get("SPI_DOMAIN", "LNG"), e)
    except Exception:
        return sql.replace("<DOMAIN>", e.get("SPI_DOMAIN", "LNG"))


def spi_exec_params(sql: str, params: dict, env=None) -> int:
    """Bound UPDATE/INSERT. Oracle gets :vN dict binds, MSSQL gets ? tuple binds."""
    e = env or ENV
    sql = _qa_qualify(sql, e)
    names: list[str] = []

    def _n(m):
        names.append(m.group(1))
        return ":v%d" % (len(names) - 1)

    sql2 = re.sub(r":([A-Za-z_]\w*)", _n, sql)
    if _is_mssql(e):
        q = re.sub(r":v\d+", "?", _oracle_to_mssql(sql2))
        cn = _mssql_conn(e)
        cur = cn.cursor()
        cur.execute(q, tuple(params.get(n) for n in names))
        cn.commit()
        return cur.rowcount
    pool = _pool_get()
    with pool.acquire() as cn:
        with cn.cursor() as cur:
            _ensure_current_info(cur, cn)
            vals = {"v%d" % i: params.get(n) for i, n in enumerate(names)}
            cur.execute(_tsql_to_oracle(sql2), vals)
            cn.commit()
            return cur.rowcount


# ---------------------------------------------------------------- MSSQL path
def _is_mssql(env):
    return bool(env and env.get("SPI_BACKEND") == "mssql")

def _mssql_dsn(env):
    return ("DRIVER={FreeTDS};SERVER=%s;PORT=%s;DATABASE=%s;UID=%s;PWD=%s;"
            "TDS_Version=7.4;Encrypt=no" % (
                env.get("MSSQL_SERVER", "100.104.187.77"),
                env.get("MSSQL_PORT", "1433"),
                env.get("MSSQL_DATABASE", "CLIENT"),
                env.get("MSSQL_USER", "sa"),
                env.get("MSSQL_PASS", "")))

_mssql_local = threading.local()

def _mssql_conn(env):
    if pyodbc is None:
        raise RuntimeError("pyodbc is not installed")
    dsn = _mssql_dsn(env)
    cache = getattr(_mssql_local, "conns", None)
    if cache is None:
        cache = _mssql_local.conns = {}
    cn = cache.get(dsn)
    if cn is None:
        cn = pyodbc.connect(dsn, timeout=5, autocommit=True)
        cache[dsn] = cn
    return cn

def _mssql_query(sql, env):
    dsn = _mssql_dsn(env)
    for attempt in (0, 1):
        try:
            cur = _mssql_conn(env).cursor()
            cur.execute(sql)
            if cur.description:
                return [list(r) for r in cur.fetchall()]
            return []
        except Exception:
            cache = getattr(_mssql_local, "conns", {})
            cn = cache.pop(dsn, None)
            if cn:
                try:
                    cn.close()
                except Exception:
                    pass
            if attempt:
                raise

def _mssql_exec(sql, env):
    dsn = _mssql_dsn(env)
    for attempt in (0, 1):
        try:
            cur = _mssql_conn(env).cursor()
            cur.execute(sql)
            return cur.rowcount
        except Exception:
            cache = getattr(_mssql_local, "conns", {})
            cn = cache.pop(dsn, None)
            if cn:
                try:
                    cn.close()
                except Exception:
                    pass
            if attempt:
                raise

def _match_paren(s, op):
    depth = 0; i = op
    while i < len(s):
        c = s[i]
        if c == "'":
            i += 1
            while i < len(s):
                if s[i] == "'":
                    if i + 1 < len(s) and s[i + 1] == "'": i += 2; continue
                    break
                i += 1
        elif c == '(':
            depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0: return i
        i += 1
    return -1

def _split_args(s):
    out = []; depth = 0; cur = ''; i = 0
    while i < len(s):
        c = s[i]
        if c == "'":
            j = i + 1; cur += c
            while j < len(s):
                cur += s[j]
                if s[j] == "'":
                    if j + 1 < len(s) and s[j + 1] == "'": cur += s[j + 1]; j += 2; continue
                    break
                j += 1
            i = j + 1; continue
        if c == '(': depth += 1
        elif c == ')': depth -= 1
        if c == ',' and depth == 0:
            out.append(cur); cur = ''; i += 1; continue
        cur += c; i += 1
    out.append(cur)
    return out

def _read_operand_left(s, i):
    j = i
    while j > 0 and s[j - 1] == ' ': j -= 1
    end = j
    if j <= 0: return 0, ''
    if s[j - 1] == ')':
        depth = 0; k = j - 1
        while k >= 0:
            if s[k] == ')': depth += 1
            elif s[k] == '(':
                depth -= 1
                if depth == 0:
                    m = k
                    while m > 0 and (s[m - 1].isalnum() or s[m - 1] in '_.$'): m -= 1
                    return m, s[m:end]
            k -= 1
        return 0, s[:end]
    if s[j - 1] in ("'", '"'):
        q = s[j - 1]; k = j - 1
        while k > 0:
            if s[k - 1] == q:
                if k - 2 >= 0 and s[k - 2] == q: k -= 2; continue
                return k - 1, s[k - 1:end]
            k -= 1
        return 0, s[:end]
    k = j
    while k > 0 and (s[k - 1].isalnum() or s[k - 1] in '_.$'): k -= 1
    return k, s[k:end]

def _read_operand_right(s, i):
    while i < len(s) and s[i] == ' ': i += 1
    if i >= len(s): return i, ''
    if s[i] in ("'", '"'):
        q = s[i]; j = i + 1
        while j < len(s):
            if s[j] == q:
                if j + 1 < len(s) and s[j + 1] == q: j += 2; continue
                return j + 1, s[i:j + 1]
            j += 1
        return j, s[i:j]
    if s[i] == '(':
        cl = _match_paren(s, i)
        return (len(s), s[i:]) if cl < 0 else (cl + 1, s[i:cl + 1])
    j = i
    while j < len(s) and (s[j].isalnum() or s[j] in '_.$'): j += 1
    if j < len(s) and s[j] == '(':
        cl = _match_paren(s, j)
        if cl >= 0: return cl + 1, s[i:cl + 1]
    return j, s[i:j]

def _concat_convert(s):
    out = s; guard = 0
    while True:
        guard += 1
        if guard > 200: break
        idx = -1; i = 0
        while i < len(out) - 1:
            c = out[i]
            if c == "'":
                i += 1
                while i < len(out):
                    if out[i] == "'":
                        if i + 1 < len(out) and out[i + 1] == "'": i += 2; continue
                        i += 1; break
                    i += 1
                continue
            if c == '"':
                i += 1
                while i < len(out):
                    if out[i] == '"': i += 1; break
                    i += 1
                continue
            if c == '|' and out[i + 1] == '|': idx = i; break
            i += 1
        if idx < 0: break
        ls, left = _read_operand_left(out, idx)
        rs, right = _read_operand_right(out, idx + 2)
        if not left.strip() or not right.strip(): break
        out = out[:ls] + "CONCAT(" + left + "," + right + ")" + out[rs:]
    return out

def _to_char_convert(s):
    out = ''; i = 0
    while True:
        m = re.search(r"TO_CHAR\s*\(", s[i:], flags=re.I)
        if not m: out += s[i:]; break
        st = i + m.start(); op = i + m.end() - 1
        cl = _match_paren(s, op)
        if cl < 0: out += s[i:]; break
        parts = _split_args(s[op + 1:cl])
        x = parts[0].strip()
        fmt = parts[1].strip().strip("'") if len(parts) > 1 else ""
        style = "23" if fmt == "YYYY-MM-DD" else "120"
        out += s[i:st] + f"CONVERT(VARCHAR, {x}, {style})"
        i = cl + 1
    return out

def _dbms_lob_convert(s):
    out = ''; i = 0
    while True:
        m = re.search(r"DBMS_LOB\.SUBSTR\s*\(", s[i:], flags=re.I)
        if not m: out += s[i:]; break
        st = i + m.start(); op = i + m.end() - 1
        cl = _match_paren(s, op)
        if cl < 0: out += s[i:]; break
        parts = _split_args(s[op + 1:cl])
        if len(parts) >= 3:
            col = parts[0].strip(); ln = parts[1].strip(); off = parts[2].strip()
            out += s[i:st] + f"SUBSTRING({col}, {off}, {ln})"
        else:
            out += s[i:cl + 1]
        i = cl + 1
    return out

def _oracle_to_mssql(sql):
    s = sql
    s = re.sub(r"\bNVL\s*\(", "ISNULL(", s, flags=re.I)
    s = re.sub(r"\bSYSDATE\b", "GETDATE()", s, flags=re.I)
    s = re.sub(r"\bVARCHAR2\b", "VARCHAR", s, flags=re.I)
    s = re.sub(r"\bUSERENV\s*\(\s*'SESSIONID'\s*\)", "@@SPID", s, flags=re.I)
    # (SELECT ... ORDER BY ...) WHERE ROWNUM <= n -> (SELECT TOP n ... ORDER BY ...)
    s = re.sub(r"\(\s*(SELECT\s+(?:DISTINCT\s+)?)(.*?)(\s+ORDER\s+BY\s+[^)]*?)\s*\)\s*WHERE\s+ROWNUM\s*<=\s*(\d+)",
               lambda m: "(" + m.group(1) + "TOP " + m.group(4) + " " + m.group(2) + m.group(3) + ") x",
               s, flags=re.I | re.S)
    # SELECT ... FETCH FIRST n ROWS ONLY -> SELECT [DISTINCT] TOP n ...
    s = re.sub(r"SELECT\s+(DISTINCT\s+)?(.*?)\s+FETCH\s+FIRST\s+(\d+)\s+ROWS\s+ONLY\b",
               lambda m: "SELECT %sTOP %s %s" % (m.group(1) or "", m.group(3), m.group(2)),
               s, flags=re.I | re.S)
    # SELECT ... WHERE ROWNUM <= n -> SELECT [DISTINCT] TOP n ...
    s = re.sub(r"SELECT\s+(DISTINCT\s+)?(.*?)\s+WHERE\s+ROWNUM\s*<=\s*(\d+)",
               lambda m: "SELECT %sTOP %s %s" % (m.group(1) or "", m.group(3), m.group(2)),
               s, flags=re.I | re.S)
    s = _to_char_convert(s)
    s = _concat_convert(s)
    s = _dbms_lob_convert(s)
    # TRIM(x) -> LTRIM(RTRIM(x)): TRIM() is only available on SQL Server 2017+
    # and the FreeTDS/legacy builds here reject it (8180 could-not-be-prepared).
    for _ in range(6):
        m = re.search(r"\bTRIM\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)", s, flags=re.I)
        if not m:
            break
        s = s[:m.start()] + "LTRIM(RTRIM(" + m.group(1) + "))" + s[m.end():]
    # RTRIM/LTRIM on an ntext column is invalid on MSSQL (8116); cast first.
    def _cast_trim(m):
        inner = m.group(2).strip()
        if inner.upper().startswith("CAST(") or (inner.startswith("'") and inner.endswith("'")):
            return m.group(0)
        return "%s(CAST(%s AS NVARCHAR(4000)))" % (m.group(1), inner)
    for _ in range(6):
        s, n = re.subn(r"\b(RTRIM|LTRIM)\s*\(((?:[^()]|\([^()]*\))*)\)", _cast_trim, s)
        if not n:
            break
    # Oracle catalog -> MSSQL catalog
    s = re.sub(r"\bALL_TAB_COLUMNS\b", "INFORMATION_SCHEMA.COLUMNS", s, flags=re.I)
    s = re.sub(r"\bOWNER\s*=\s*'([^']*)'", r"TABLE_SCHEMA='\1'", s, flags=re.I)
    s = re.sub(r"\bORDER\s+BY\s+COLUMN_ID\b", "ORDER BY ORDINAL_POSITION", s, flags=re.I)
    # LIKE '...' ESCAPE 'x' -> T-SQL has no ESCAPE; x-lit -> [lit]
    s = re.sub(r"\bLIKE\s+'([^']*)'\s+ESCAPE\s+'([^']*)'",
               lambda m: "LIKE '" + (re.sub(re.escape(m.group(2)) + r"(.)", r"[\1]", m.group(1)) if m.group(2) else m.group(1)) + "'",
               s, flags=re.I)
    return s
