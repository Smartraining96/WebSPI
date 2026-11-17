"""Self-check: SPI / SmartAI portal endpoints against live SSOT."""
import os
import glob
import sys
import unittest.mock as mock
sys.path.insert(0, r"C:\Users\Putri\AppData\Local\hermes-new\skills\spi\spi-environment\scripts")
from app import app, q

c = app.test_client()

# 1. Login page test
r_login = c.get("/login")
assert r_login.status_code == 200 and b"SmartAI" in r_login.data, "login brand failed"

# 2. Main shell with session
with c.session_transaction() as s:
    s["user"] = "DBA"
    s["admin"] = True
    s["unit"] = "163575"

r = c.get("/")
assert r.status_code == 200 and b"SmartAI Instrumentation" in r.data, "shell title failed"
html = r.data.decode()

# UI Layout, Resizers, Drawers, Mobile Menu
assert "resizer-left" in html, "resizer-left missing"
assert "resizer-right" in html, "resizer-right missing"
assert "mobile-main-drawer" in html, "mobile navigation drawer missing"
assert "right-chat-pane" in html, "chat pane missing"
assert "right-ref-pane" in html, "reference pane missing"
assert "Unit ID" not in html, "Unit ID still present in status bar"

# 3. Subcategories for Panels by Category
for subcat in ["panels_jb", "panels_mr", "panels_dcs", "panels_plc", "panels_safety", "panels_telecom"]:
    r_cat = c.get(f"/grid?kind={subcat}&unit=163575&page=1")
    assert r_cat.status_code == 200 and b"row(s)" in r_cat.data, f"grid {subcat} failed"

# 4. Tree structure
r_tree = c.get("/api/tree")
assert r_tree.status_code == 200 and b"Panels by Category" in r_tree.data, "tree panels missing"

# 5. AI Chat Endpoint Validation
# Unsupported provider rejection (Gemini removed, only 9router supported)
r_chat_badprov1 = c.post("/api/chat", json={"message": "hello", "provider": "gemini"})
assert r_chat_badprov1.status_code == 400 and "tidak didukung" in r_chat_badprov1.get_json()["error"], "api_chat gemini rejection check failed"

r_chat_badprov2 = c.post("/api/chat", json={"message": "hello", "provider": "claude"})
assert r_chat_badprov2.status_code == 400 and "tidak didukung" in r_chat_badprov2.get_json()["error"], "api_chat claude rejection check failed"

# Missing message (9router)
r_chat_nomsg = c.post("/api/chat", json={"provider": "9router"})
assert r_chat_nomsg.status_code == 400 and "Pesan kosong" in r_chat_nomsg.get_json()["error"], "api_chat empty msg check failed"

# Models list endpoint check
r_models = c.get("/api/models")
assert r_models.status_code == 200 and isinstance(r_models.get_json().get("models"), list), "api_models endpoint check failed"

# Read-only user DML interception
with c.session_transaction() as s:
    s["user"] = "GUEST"
    s["admin"] = False

with mock.patch("app.call_llm", return_value="Here is update:\n```sql:execute\nUPDATE LNG.CONTROL_SYSTEM_TAG SET CS_TAG_DESCRIPTION='X' WHERE CS_TAG_ID=1;\n```"):
    res_ro = c.post("/api/chat", json={"provider": "9router", "message": "update"})
    assert "CRUD Rejection" in res_ro.get_json().get("reply", ""), "read-only DML interception failed"

# Admin user DML interception (routes to 3-tier Staging Sandbox)
with c.session_transaction() as s:
    s["user"] = "DBA"
    s["admin"] = True

with mock.patch("app.call_llm", return_value="Run query:\n```sql:execute\nUPDATE LNG.CONTROL_SYSTEM_TAG SET CS_TAG_DESCRIPTION='Admin OK' WHERE CS_TAG_ID=1;\n```"):
    res_adm = c.post("/api/chat", json={"api_key": "mock", "provider": "9router", "message": "query"})
    assert ("Usulan Perubahan Data" in res_adm.get_json().get("reply", "") or "Staging" in res_adm.get_json().get("reply", "")), "admin DML staging interception failed"
    assert res_adm.get_json().get("dml_result") is not None, "admin DML should return dml_result"

# Verify SELECT does NOT return staging DML card
with mock.patch("app.call_llm", return_value="Query area:\n```sql:execute\nSELECT AREA_NAME FROM LNG.PLANT_AREA WHERE AREA_ID NOT IN (0,1);\n```"):
    res_sel = c.post("/api/chat", json={"api_key": "mock", "provider": "9router", "message": "areas"})
    assert "Usulan Perubahan Data" not in res_sel.get_json().get("reply", ""), "SELECT should not claim DML staging"
    assert res_sel.get_json().get("dml_result") is None, "SELECT should have None dml_result"

    # Check 17: VIEWER user login & read-only enforcement
    vclient = app.test_client()
    res_vlogin = vclient.post('/login', data={'username': 'VIEWER', 'password': '123'})
    with vclient.session_transaction() as sess:
        assert sess.get('user') == 'VIEWER', f"Expected user VIEWER, got {sess.get('user')}"
        assert sess.get('group') in ('VIEWER', 'View Only'), f"Expected group VIEWER or View Only, got {sess.get('group')}"
        assert sess.get('admin') is False, f"Expected admin False for VIEWER, got {sess.get('admin')}"

    # Attempt save as VIEWER
    res_vsave = vclient.post('/props/tag/370628', data={'cmpnt_serv': 'HACK'})
    assert "Read-only access: save rejected." in res_vsave.get_data(as_text=True), "Save should be rejected for VIEWER"

    # Check 18: DBA strict database password verification & rejection
    dbaclient = app.test_client()
    # Bad passwords must be rejected with 401 and empty session
    for bad_pwd in ['', 'SQL', 'SPEL', 'DBA', '123', 'wrongpassword']:
        r_bad = dbaclient.post('/login', data={'username': 'DBA', 'password': bad_pwd})
        assert r_bad.status_code == 401, f"Expected 401 for bad DBA password {bad_pwd!r}, got {r_bad.status_code}"
        with dbaclient.session_transaction() as s:
            assert 'user' not in s and s.get('admin') is None, "Session must be empty on bad password"

    # Correct database password for DBA
    row_dba = q("SELECT RTRIM(USER_PASSWORD) FROM SPI_DBAMN.INTOOLS_USER WHERE SYSTEM_ADMIN_FLG='1'")
    r_ok = dbaclient.post('/login', data={'username': 'DBA', 'password': row_dba[0][0]})
    assert r_ok.status_code == 302, f"Expected 302 for valid DBA login, got {r_ok.status_code}"
    with dbaclient.session_transaction() as s:
        assert s.get('user') == 'DBA' and s.get('admin') is True, "Valid DBA must have admin=True"

    # Check 19: Agentic ReAct tool loop (Query execution -> LLM analysis -> Direct final result)
    agent_client = app.test_client()
    agent_client.post('/login', data={'username': 'DBA', 'password': row_dba[0][0]})

    turns_received = []
    def mock_agent_call(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        turns_received.append(len(msgs))
        if len(turns_received) == 1:
            # Turn 1: LLM requests database data
            return "```sql:execute\nSELECT COUNT(*) FROM LNG.PLANT_AREA WHERE AREA_ID NOT IN (0,1)\n```"
        else:
            # Turn 2: LLM analyzes the database execution result and outputs final answer
            last_msg = msgs[-1]["content"]
            assert "[Hasil Eksekusi Database SSOT]" in last_msg, "LLM must receive SSOT DB rows in conversation"
            return "Total area proyek aktif: 7 area."

    with mock.patch("app.call_llm", side_effect=mock_agent_call):
        res_agent = agent_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Berapa total area proyek aktif?",
            "history": []
        })
        assert res_agent.status_code == 200
        reply_agent = res_agent.get_json().get("reply", "")
        assert reply_agent == "Total area proyek aktif: 7 area.", f"Unexpected agent reply: {reply_agent}"
        assert len(turns_received) == 2, f"Expected 2 turns for ReAct agent loop, got {len(turns_received)}"

    # Check 20: Obsidian memory save tool (Admin write permitted, non-admin rejected)
    # 20a: Viewer/non-admin rejected
    view_client = app.test_client()
    view_client.post('/login', data={'username': 'VIEWER', 'password': ''})

    def mock_viewer_save(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        return "```obsidian:save\nJudul: Test Note\nCatatan rahasia viewer\n```"

    with mock.patch("app.call_llm", side_effect=mock_viewer_save):
        res_v_save = view_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Simpan ke obsidian",
            "history": []
        })
        assert res_v_save.status_code == 200
        reply_v = res_v_save.get_json().get("reply", "")
        assert "Akses Ditolak" in reply_v, f"Expected rejection for non-admin save, got: {reply_v}"

    # 20b: Admin write permitted
    admin_turns = []
    def mock_admin_save(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        admin_turns.append(len(msgs))
        if len(admin_turns) == 1:
            return "```obsidian:save\nJudul: Test Catatan Webapp\nIsi catatan uji coba memory obsidian dari DBA\n```"
        else:
            last_msg = msgs[-1]["content"]
            assert "[Hasil Eksekusi Obsidian Vault]" in last_msg
            return "Memory berhasil disimpan ke Obsidian (0-raw/test.md)."

    with mock.patch("app.call_llm", side_effect=mock_admin_save), \
         mock.patch("app.save_to_obsidian_vault", return_value="0-raw/test.md") as mock_save:
        res_a_save = agent_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Simpan catatan ke obsidian",
            "history": []
        })
        assert res_a_save.status_code == 200
        reply_a = res_a_save.get_json().get("reply", "")
        assert "Memory berhasil disimpan" in reply_a
        assert len(admin_turns) == 2
        assert mock_save.called, "save_to_obsidian_vault must be invoked"

    # Check 21: SPI_DBAMN access restriction & Domain/System Admin identification
    # 21a: Real Domain/System Admin 'ADMIN' login verification
    adm_client = app.test_client()
    row_adm = q("SELECT RTRIM(USER_PASSWORD) FROM SPI_DBAMN.INTOOLS_USER WHERE IN_USER_NAME='ADMIN'")
    r_adm_login = adm_client.post('/login', data={'username': 'ADMIN', 'password': row_adm[0][0]})
    assert r_adm_login.status_code == 302, f"Expected 302 for valid ADMIN login, got {r_adm_login.status_code}"
    with adm_client.session_transaction() as s:
        assert s.get('user') == 'ADMIN', f"Expected user ADMIN, got {s.get('user')}"
        assert s.get('sys_admin') is True, "User ADMIN must be sys_admin"
        assert s.get('proj_admin') is True, "User ADMIN must be proj_admin for LNG"
        assert s.get('admin') is True, "User ADMIN must have admin=True"

    # 21b: VIEWER attempting to query SPI_DBAMN in chat is rejected
    def mock_viewer_spi_dbamn(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        return "```sql:execute\nSELECT USER_ID, USER_NAME FROM SPI_DBAMN.INTOOLS_USER\n```"

    with mock.patch("app.call_llm", side_effect=mock_viewer_spi_dbamn):
        res_v_dbamn = view_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Cek data di SPI_DBAMN",
            "history": []
        })
        assert res_v_dbamn.status_code == 200
        reply_v_dbamn = res_v_dbamn.get_json().get("reply", "")
        assert "Akses Ditolak" in reply_v_dbamn and "SPI_DBAMN" in reply_v_dbamn, f"Expected SPI_DBAMN rejection, got: {reply_v_dbamn}"

    # 21c: ADMIN can query SPI_DBAMN
    def mock_admin_spi_dbamn(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        if len(msgs) <= 1:
            return "```sql:execute\nSELECT COUNT(*) FROM SPI_DBAMN.INTOOLS_USER\n```"
        else:
            return "Total user di katalog SPI_DBAMN: 3 user."

    with mock.patch("app.call_llm", side_effect=mock_admin_spi_dbamn):
        res_a_dbamn = adm_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Berapa total user di SPI_DBAMN?",
            "history": []
        })
        assert res_a_dbamn.status_code == 200
        reply_a_dbamn = res_a_dbamn.get_json().get("reply", "")
        assert "Total user di katalog SPI_DBAMN: 3 user." in reply_a_dbamn

    # Check 22: Attachment parsing & multimodal injection (PDF, Excel, Word, PPT, Image, Voice)
    import io, base64, openpyxl, docx
    # 22a: Create Excel attachment
    wb_test = openpyxl.Workbook()
    ws_test = wb_test.active
    ws_test.title = 'TestSchedule'
    ws_test.append(['TAG', 'SERVICE', 'STATUS'])
    ws_test.append(['023-PIT-32108', 'INL FEED GAS', 'COMMISSIONED'])
    buf_xl = io.BytesIO()
    wb_test.save(buf_xl)
    b64_xl = base64.b64encode(buf_xl.getvalue()).decode('utf-8')

    # 22b: Create Word attachment
    doc_test = docx.Document()
    doc_test.add_paragraph("Instrument spec: transmitter requires 4-20mA HART.")
    buf_doc = io.BytesIO()
    doc_test.save(buf_doc)
    b64_doc = base64.b64encode(buf_doc.getvalue()).decode('utf-8')

    received_user_content = []
    def mock_att_call(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        received_user_content.append(msgs[-1]["content"])
        return "Dokumen dan data lampiran berhasil dianalisa."

    with mock.patch("app.call_llm", side_effect=mock_att_call):
        res_att = adm_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Analisa kedua file ini:",
            "attachments": [
                {
                    "name": "schedule.xlsx",
                    "type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "data": b64_xl
                },
                {
                    "name": "spec.docx",
                    "type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "data": b64_doc
                }
            ],
            "history": []
        })
        assert res_att.status_code == 200
        reply_att = res_att.get_json().get("reply", "")
        assert "Dokumen dan data lampiran berhasil dianalisa." in reply_att

        # Verify extracted content was provided to LLM
        first_content = str(received_user_content[0])
        assert "023-PIT-32108" in first_content, "Excel rows must be extracted and passed to LLM"
        assert "COMMISSIONED" in first_content, "Excel content must be present"
        assert "transmitter requires 4-20mA HART" in first_content, "Word content must be present"

    # Check 23: Admin module endpoints (requires sys_admin or proj_admin)
    # 23a: System users (SPI_DBAMN) - only sys_admin
    res_sys = adm_client.get("/api/admin/data?mode=sys_users")
    assert res_sys.status_code == 200
    sys_data = res_sys.get_json()
    assert sys_data.get("title") == "System Users (SPI_DBAMN.INTOOLS_USER)"
    assert len(sys_data.get("rows", [])) >= 3
    assert sys_data.get("headers") == ["User ID", "DBMS Role", "SPI Username", "Initial", "System Admin", "Dept ID"]

    # 23b: Domain users - admin access
    res_dom = adm_client.get("/api/admin/data?mode=dom_users")
    assert res_dom.status_code == 200
    dom_data = res_dom.get_json()
    assert "Domain Users" in dom_data.get("title", "")
    assert len(dom_data.get("rows", [])) >= 3

    # 23c: User groups
    res_grp = adm_client.get("/api/admin/data?mode=dom_groups")
    assert res_grp.status_code == 200
    grp_data = res_grp.get_json()
    assert "User Groups" in grp_data.get("title", "")
    assert len(grp_data.get("rows", [])) == 11

    # 23d: Plant hierarchy
    res_hier = adm_client.get("/api/admin/data?mode=dom_hierarchy")
    assert res_hier.status_code == 200
    hier_data = res_hier.get_json()
    assert "Plant Hierarchy" in hier_data.get("title", "")
    assert len(hier_data.get("rows", [])) >= 5

    # 23e: Admin export
    res_exp = adm_client.get("/api/admin/export?mode=dom_users")
    assert res_exp.status_code == 302
    assert "/exports/dom_users_" in res_exp.location

    # 23f: VIEWER rejected from admin endpoints
    res_v_admin = view_client.get("/api/admin/data?mode=dom_users")
    assert res_v_admin.status_code == 403

    # Check 24: AI Chat file export tool (file:export block)
    def mock_export_call(prov, mod, key, url, msgs, sys_prompt, timeout=60):
        if len(msgs) <= 1:
            return "```file:export\nfilename: test_export.xlsx\nformat: xlsx\ntitle: Test Export\nquery: SELECT PANEL_NAME, LOCATION FROM LNG.PANEL WHERE UNIT_ID='163575'\n```"
        else:
            return "File Excel berhasil dibuat dan tersedia untuk diunduh."

    with mock.patch("app.call_llm", side_effect=mock_export_call):
        res_exp = adm_client.post("/api/chat", json={
            "provider": "9router",
            "message": "Export panel list to Excel",
            "history": []
        })
        assert res_exp.status_code == 200
        exp_reply = res_exp.get_json().get("reply", "")
        assert "File" in exp_reply and ("test_export" in exp_reply or ".xlsx" in exp_reply)
        exp_files = res_exp.get_json().get("files", [])
        assert len(exp_files) == 1
        assert exp_files[0]["filename"] == "test_export.xlsx"
        assert exp_files[0]["url"].startswith("/exports/")

print("ALL 24 CHECKS PASSED")