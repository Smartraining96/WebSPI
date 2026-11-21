# ponytail: stub spi_client — Oracle 100.103.3.70:1521/INTOOLS + T-SQL->Oracle adapter.
# Upgrade path: replace with real spi_client.py from user (MSSQL) or port all queries to PL/SQL.
import os
import re
import oracledb

def load_env(path=None):
    env = {}
    for p in [path, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")]:
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        env[k.strip()] = v.strip()
    env.update({k: os.environ[k] for k in os.environ if k.startswith("SPI_")})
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

def _tsql_to_oracle(sql):
    s = sql
    m = re.search(r"\bTOP\s+(\d+)\b", s, re.I)
    if m:
        s = re.sub(r"\bTOP\s+\d+\b", "", s, count=1, flags=re.I)
        s = s.rstrip().rstrip(";") + f" FETCH FIRST {m.group(1)} ROWS ONLY"
    s = re.sub(r"\bISNULL\(", "NVL(", s, flags=re.I)
    s = re.sub(r"\bCAST\(([^()]*)\s+AS\s+VARCHAR\)", r"CAST(\1 AS VARCHAR2(4000))", s, flags=re.I)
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
    return s

def spi_query(sql, env=None):
    e = env or ENV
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


def spi_exec(sql, env=None):
    pool = _pool_get()
    with pool.acquire() as cn:
        with cn.cursor() as cur:
            _ensure_current_info(cur, cn)
            cur.execute(_tsql_to_oracle(sql))
            cn.commit()
            return cur.rowcount
