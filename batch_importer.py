import io
import re
import csv
import json
import datetime
import openpyxl
import staging_engine
from staging_engine import q, propose_change, commit_batch, reject_batch

COLUMN_SYNONYMS = {
    # Tags / Component
    "cmpnt_name": ["tag", "tag_name", "tag_number", "tag_no", "instrument", "instrument_tag", "tagname", "cmpnt_name"],
    "cmpnt_serv": ["service", "description", "deskripsi", "cmpnt_serv", "service_description"],
    "loop_name": ["loop", "loop_name", "loop_tag", "loopname"],
    "cmpnt_modifier": ["modifier", "cmpnt_modifier", "func_modifier"],
    "lrv": ["lrv", "range_min", "min_range", "range_low", "min"],
    "urv": ["urv", "range_max", "max_range", "range_high", "max"],
    "egu": ["unit", "units", "egu", "eng_unit"],
    # Cables
    "cable_num": ["cable", "cable_no", "cable_number", "cable_num", "cable_name", "cable_tag"],
    "cable_desc": ["cable_desc", "cable_description", "cable_func"],
    # Panels / JBs
    "panel_name": ["panel", "panel_name", "jb", "jb_name", "jb_tag", "junction_box"],
    "panel_type": ["panel_type", "jb_type"],
    # Explicit action
    "action": ["action", "aksi", "operation", "mode"]
}


def normalize_header(header):
    if not header:
        return ""
    h = str(header).strip().lower().replace(" ", "_").replace("-", "_").replace(".", "")
    for canonical, synonyms in COLUMN_SYNONYMS.items():
        if h in synonyms or h == canonical:
            return canonical.upper()
    return h.upper()


def parse_file_to_rows(file_bytes, filename):
    """
    Parses an uploaded Excel (.xlsx/.xlsm) or CSV file into a list of row dicts.
    """
    rows = []
    fname = filename.lower()
    
    if fname.endswith(".csv") or fname.endswith(".txt"):
        try:
            content = file_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = file_bytes.decode("latin-1")
        
        f = io.StringIO(content)
        # Sniff delimiter
        sample = content[:2048]
        delim = ","
        if ";" in sample and sample.count(";") > sample.count(","):
            delim = ";"
        elif "\t" in sample and sample.count("\t") > sample.count(","):
            delim = "\t"
            
        reader = csv.reader(f, delimiter=delim)
        raw_headers = next(reader, None)
        if not raw_headers:
            return []
        
        norm_headers = [normalize_header(h) for h in raw_headers]
        for line_no, row_vals in enumerate(reader, start=2):
            if not row_vals or not any(row_vals):
                continue
            item = {}
            for i, val in enumerate(row_vals):
                if i < len(norm_headers) and norm_headers[i]:
                    v = str(val).strip() if val is not None else ""
                    if v != "":
                        item[norm_headers[i]] = v
            if item:
                item["_SOURCE_LINE"] = line_no
                rows.append(item)

    else:
        # Excel format (.xlsx, .xlsm, .xltx)
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        for sheetname in wb.sheetnames:
            ws = wb[sheetname]
            iter_rows = ws.iter_rows(values_only=True)
            raw_headers = next(iter_rows, None)
            if not raw_headers:
                continue
            norm_headers = [normalize_header(h) for h in raw_headers]
            for line_no, row_vals in enumerate(iter_rows, start=2):
                if not row_vals or not any(v is not None and str(v).strip() != "" for v in row_vals):
                    continue
                item = {}
                for i, val in enumerate(row_vals):
                    if i < len(norm_headers) and norm_headers[i]:
                        if val is not None:
                            v = str(val).strip()
                            if v != "":
                                item[norm_headers[i]] = v
                if item:
                    item["_SOURCE_SHEET"] = sheetname
                    item["_SOURCE_LINE"] = line_no
                    rows.append(item)

    return rows


def check_identifier_exists(table, key_col, key_val):
    """Checks if an entity already exists in the SSOT."""
    try:
        val_esc = str(key_val).replace("'", "''")
        res = q(f"SELECT COUNT(*) FROM LNG.{table} WHERE {key_col} = '{val_esc}'")
        if res and res[0] and res[0][0] is not None:
            return int(res[0][0]) > 0
    except Exception:
        pass
    return False


def process_batch_upload(file_bytes, filename, user="SmartAI", auto_stage=True):
    """
    Parses uploaded batch data, runs engineering validation, determines INSERT vs UPDATE,
    creates staging proposals with a unique BATCH_ID, and returns summary.
    """
    parsed_rows = parse_file_to_rows(file_bytes, filename)
    if not parsed_rows:
        return {
            "status": "EMPTY",
            "message": "File kosong atau tidak ditemukan data valid.",
            "total_rows": 0,
            "items": []
        }

    batch_id = f"BATCH-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
    items = []
    insert_count = 0
    update_count = 0
    delete_count = 0
    valid_count = 0
    error_count = 0

    for row in parsed_rows:
        line_ref = f"{row.get('_SOURCE_SHEET', '')}:{row.get('_SOURCE_LINE', '')}".strip(":")
        
        # 1. Determine entity, table, and identifier
        entity = "TAG"
        table = "COMPONENT"
        key_val = ""
        key_col = "CMPNT_NAME"

        if "CABLE_NUM" in row:
            entity = "CABLE"
            table = "CABLE"
            key_val = row["CABLE_NUM"]
            key_col = "CABLE_NUM"
        elif "PANEL_NAME" in row:
            entity = "PANEL"
            table = "PANEL"
            key_val = row["PANEL_NAME"]
            key_col = "PANEL_NAME"
        elif "LOOP_NAME" in row and "CMPNT_NAME" not in row:
            entity = "LOOP"
            table = "LOOP"
            key_val = row["LOOP_NAME"]
            key_col = "LOOP_NAME"
        elif "CMPNT_NAME" in row:
            entity = "TAG"
            table = "COMPONENT"
            key_val = row["CMPNT_NAME"]
            key_col = "CMPNT_NAME"
        else:
            # Fallback: find first non-system column
            for k, v in row.items():
                if not k.startswith("_") and k != "ACTION":
                    key_val = v
                    break

        if not key_val:
            items.append({
                "line": line_ref,
                "status": "SKIPPED",
                "notes": "Tidak ditemukan kolom pengenal utama (Tag/Cable/Panel)."
            })
            error_count += 1
            continue

        # 2. Determine Action (INSERT, UPDATE, DELETE)
        explicit_action = str(row.get("ACTION", "")).upper().strip()
        if explicit_action in ("INSERT", "UPDATE", "DELETE"):
            action = explicit_action
        else:
            exists = check_identifier_exists(table, key_col, key_val)
            action = "UPDATE" if exists else "INSERT"

        # 3. Clean proposal data payload
        prop_data = {}
        for k, v in row.items():
            if k.startswith("_") or k == "ACTION":
                continue
            # Type cast numbers
            if k in ("LRV", "URV"):
                try:
                    prop_data[k] = float(v) if "." in str(v) else int(v)
                except ValueError:
                    prop_data[k] = v
            else:
                prop_data[k] = v

        # 4. Propose or Validate
        if auto_stage:
            try:
                res = propose_change(
                    user=user,
                    change_type=action,
                    target_entity=entity,
                    target_table=table,
                    target_key=key_val,
                    proposed_data=prop_data,
                    notes=f"Batch: {filename} (Baris {line_ref})",
                    batch_id=batch_id
                )
                cid = res.get("change_id")
                eng_check = res.get("engineering_rule_check", "PASSED")
                eng_notes = res.get("rule_check_notes", "")
                
                if eng_check == "BLOCKED":
                    error_count += 1
                else:
                    valid_count += 1
                    if action == "INSERT": insert_count += 1
                    elif action == "UPDATE": update_count += 1
                    elif action == "DELETE": delete_count += 1

                items.append({
                    "change_id": cid,
                    "line": line_ref,
                    "action": action,
                    "entity": entity,
                    "table": table,
                    "identifier": key_val,
                    "rule_check": eng_check,
                    "rule_notes": eng_notes,
                    "diff": res.get("diff_summary", "")
                })
            except Exception as e:
                error_count += 1
                items.append({
                    "line": line_ref,
                    "action": action,
                    "identifier": key_val,
                    "status": "ERROR",
                    "notes": str(e)
                })
        else:
            valid_count += 1
            items.append({
                "line": line_ref,
                "action": action,
                "identifier": key_val,
                "data": prop_data
            })

    return {
        "status": "PROPOSED",
        "batch_id": batch_id,
        "filename": filename,
        "total_rows": len(parsed_rows),
        "valid_count": valid_count,
        "error_count": error_count,
        "insert_count": insert_count,
        "update_count": update_count,
        "delete_count": delete_count,
        "can_commit": (error_count == 0 and valid_count > 0),
        "items": items
    }
