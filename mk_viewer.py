import sys, time
sys.path.insert(0, '/root/.hermes/cache/scratch/WebSPI')
import spi_client
spi_client.load_env()
pool = spi_client._pool_get()
t0 = time.time()
def log(m): print(f"[{time.time()-t0:5.1f}s] {m}", flush=True)

with pool.acquire() as cn:
    with cn.cursor() as cur:
        try:
            cur.execute("INSERT INTO SPI_DBAMN.INTOOLS_USER (USER_ID,SITE_ID,CHG_NUM,CHG_STATUS,CHG_DATE,DEPARTMENT_ID,USER_PASSWORD,USER_NAME,USER_INITIAL,USER_DATE_REGISTRATION,IN_USER_NAME,SYSTEM_ADMIN_FLG,NT_LOGIN_FLG,API_FLG) VALUES (4214,2014,0,'W',SYSDATE,4104,'123','VIEWER','VW',SYSDATE,'VIEWER','0','0','0')")
            log(f"user inserted {cur.rowcount}")
            cur.execute("INSERT INTO LNG.USER_GROUP (GROUP_ID,PROJ_ID,SITE_ID,CHG_NUM,CHG_STATUS,USER_NAME,CHG_DATE,USER_GROUP_NAME,GROUP_DESC) VALUES (16449451,4001,2014,0,'W','DBA',SYSDATE,'VIEW','View Only - domain/plant/unit')")
            log(f"group inserted {cur.rowcount}")
            cur.execute("INSERT INTO LNG.PROJECT_USER (USER_ID,PROJ_ID,SITE_ID,CHG_NUM,GROUP_ID,CHG_STATUS,CHG_DATE,USER_NAME,PROJECT_ADMIN_FLG) VALUES (4214,4001,2014,0,16449451,'W',SYSDATE,'VIEWER','0')")
            log(f"projuser inserted {cur.rowcount}")
            cur.execute("SELECT ENTITY_ID,PPAU_ID,SITE_ID,PROJ_ID,ENG_PROJ_ID FROM LNG.GROUP_PRIVILEGY WHERE GROUP_ID=0")
            admin = cur.fetchall()
            log(f"admin rows fetched {len(admin)}")
            rows = [(16449451, e, p, '1', s, pr, 0, 'W', 'DBA', ep) for (e, p, s, pr, ep) in admin]
            cur.executemany("INSERT INTO LNG.GROUP_PRIVILEGY (GROUP_ID,ENTITY_ID,PPAU_ID,PRIVILEGY,SITE_ID,PROJ_ID,CHG_NUM,CHG_STATUS,USER_NAME,ENG_PROJ_ID) VALUES (:1,:2,:3,:4,:5,:6,:7,:8,:9,:10)", rows)
            log(f"priv inserted {cur.rowcount}")
            cn.commit()
            log("COMMITTED")
        except Exception as e:
            cn.rollback()
            log(f"ROLLBACK: {e}")
            raise
        # verify in same connection
        cur.execute("SELECT COUNT(*) FROM LNG.GROUP_PRIVILEGY WHERE GROUP_ID=16449451")
        log(f"priv count={cur.fetchone()[0]}")
        cur.execute("SELECT COUNT(*) FROM LNG.GROUP_PRIVILEGY WHERE GROUP_ID=16449451 AND PRIVILEGY<>'1'")
        log(f"non-view rows={cur.fetchone()[0]} (must be 0)")
        cur.execute("SELECT COUNT(*) FROM LNG.GROUP_PRIVILEGY WHERE GROUP_ID=16449451 AND ENTITY_ID IN (1,2) AND PRIVILEGY IN ('2','3')")
        log(f"write-capable={cur.fetchone()[0]} (must be 0)")
        cur.execute("SELECT COUNT(*) FROM LNG.GROUP_PRIVILEGY WHERE GROUP_ID=16449451 AND PPAU_ID IN (1,6001,8081058)")
        log(f"domain/plant/unit2500 nodes={cur.fetchone()[0]}")
log("DONE")