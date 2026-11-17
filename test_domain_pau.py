from app import app, q

client = app.test_client()
rows = q("SELECT RTRIM(USER_PASSWORD) FROM SPI_DBAMN.INTOOLS_USER WHERE IN_USER_NAME='ADMIN'")
pwd = rows[0][0]
r_login = client.post('/login', data={'username': 'ADMIN', 'password': pwd})
assert r_login.status_code == 302, f"Login failed: {r_login.status_code}"

r_picker = client.get('/')
html = r_picker.get_data(as_text=True)
assert 'TLNG' in html, 'TLNG missing from PAU HTML'
assert 'LNG' in html, 'LNG missing from PAU HTML'
assert 'id="d"' in html, 'Domain select missing'

r_sel = client.post('/api/select_unit', data={'domain': 'TLNG', 'unit_id': '8081058'})
assert r_sel.status_code == 200, f'select_unit failed: {r_sel.data}'
with client.session_transaction() as s:
    assert s['domain'] == 'TLNG'
    assert s['unit'] == '8081058'

r_shell = client.get('/')
shell_html = r_shell.get_data(as_text=True)
assert 'TLNG' in shell_html, 'TLNG missing from shell HTML'
print('MULTI-DOMAIN PAU VERIFIED OK')
