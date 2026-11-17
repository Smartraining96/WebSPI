import os
import sys
import time
import json
import hashlib
import datetime
import ctypes
from ctypes import wintypes
from PIL import ImageGrab

user32 = ctypes.windll.user32
REC_DIR = r"C:\Users\Putri\AI OS\agent-work\webapp\ui-observations\screens\live_record"
STOP_FILE = os.path.join(REC_DIR, "STOP")
LOG_FILE = os.path.join(REC_DIR, "record_log.jsonl")

os.makedirs(REC_DIR, exist_ok=True)
if os.path.exists(STOP_FILE):
    try:
        os.remove(STOP_FILE)
    except Exception:
        pass

class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]

def get_window_details(hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    buff = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buff, length + 1)
    title = buff.value

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = max(0, rect.right - rect.left)
    h = max(0, rect.bottom - rect.top)

    return {
        "hwnd": hwnd,
        "pid": pid.value,
        "title": title,
        "rect": [rect.left, rect.top, rect.right, rect.bottom],
        "width": w,
        "height": h
    }

def slugify(text):
    text = "".join(c if c.isalnum() else "_" for c in text.lower()).strip("_")
    return text[:40] or "dialog"

def run_recorder():
    seq = 0
    last_title = None
    last_hash = None
    last_snap_time = 0

    print("SPI Desktop Recorder Started", flush=True)

    while True:
        if os.path.exists(STOP_FILE):
            print("Stop signal detected. Exiting recorder.", flush=True)
            break

        time.sleep(1.0)

        fg_hwnd = user32.GetForegroundWindow()
        if not fg_hwnd:
            continue

        details = get_window_details(fg_hwnd)
        # Check if window belongs to intools.exe (PID 808 or title matches SPI patterns)
        t_low = details["title"].lower()
        is_spi = (details["pid"] == 808 or 
                  "intools" in t_low or 
                  "smart instrumentation" in t_low or 
                  "domain administration" in t_low or 
                  "filter definition" in t_low or 
                  "logon" in t_low)

        now = time.time()
        # Capture on title change, or if SPI window is active and at least 3 seconds have passed
        should_check = is_spi and (details["title"] != last_title or (now - last_snap_time >= 3.0))

        if should_check:
            try:
                # Capture full screen
                im = ImageGrab.grab()
                # Fast hash of the thumbnail to detect visual state change
                thumb = im.resize((160, 90))
                im_hash = hashlib.md5(thumb.tobytes()).hexdigest()

                # If title changed OR visual content changed
                if details["title"] != last_title or im_hash != last_hash:
                    seq += 1
                    slug = slugify(details["title"])
                    ts_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    fname = f"step{seq:03d}_{slug}_{ts_str}.png"
                    fpath = os.path.join(REC_DIR, fname)

                    # Save full screenshot
                    im.save(fpath, "PNG")

                    entry = {
                        "seq": seq,
                        "timestamp": datetime.datetime.now().isoformat(),
                        "file": fname,
                        "window_title": details["title"],
                        "pid": details["pid"],
                        "rect": details["rect"],
                        "width": details["width"],
                        "height": details["height"]
                    }

                    with open(LOG_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(entry) + "\n")

                    print(f"Captured #{seq}: {details['title']} -> {fname}", flush=True)

                    last_title = details["title"]
                    last_hash = im_hash
                    last_snap_time = now

            except Exception as e:
                print(f"Capture error: {e}", flush=True)

if __name__ == "__main__":
    run_recorder()
