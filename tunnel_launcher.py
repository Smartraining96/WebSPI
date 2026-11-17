#!/usr/bin/env python3
"""SmartAI Tunnel Launcher with Telegram Notification.

Starts Cloudflare Tunnel or Microsoft DevTunnel for SmartAI Webapp (port 8765)
and automatically dispatches the public URL to Telegram.
"""

import sys
import os
import subprocess
import re
import time
import urllib.request
import urllib.parse
import json
from datetime import datetime

PORT = 8765
ENV_PATH = r"C:\Users\Putri\AppData\Local\hermes-new\.env"
CLOUDFLARED_BIN = r"C:\Program Files (x86)\cloudflared\cloudflared.exe"

def load_telegram_creds():
    token = None
    chat_id = "925035438"
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("TELEGRAM_BOT_TOKEN="):
                    token = line.split("=", 1)[1].strip()
                elif line.startswith("TELEGRAM_HOME_CHANNEL="):
                    chat_id = line.split("=", 1)[1].strip()
    return token, chat_id

def send_telegram(token, chat_id, text):
    if not token or not chat_id:
        print("[!] Telegram credentials not found in hermes config.")
        return False
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "Markdown"
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("ok", False)
    except Exception as e:
        print(f"[!] Gagal mengirim pesan ke Telegram: {e}")
        return False

def run_tunnel(provider):
    token, chat_id = load_telegram_creds()

    if provider.lower() in ("cf", "cloudflare", "cloudflared"):
        name = "Cloudflare Tunnel"
        bin_path = CLOUDFLARED_BIN if os.path.exists(CLOUDFLARED_BIN) else "cloudflared"
        cmd = [bin_path, "tunnel", "--url", f"http://127.0.0.1:{PORT}"]
        url_regex = r"https://[a-zA-Z0-9-]+\.trycloudflare\.com"
    elif provider.lower() in ("dt", "devtunnel", "microsoft"):
        name = "Microsoft DevTunnel"
        cmd = ["devtunnel", "host", "-p", str(PORT), "--allow-anonymous"]
        url_regex = r"https://[a-zA-Z0-9\.\-]+\.devtunnels\.ms[^\s]*"
    else:
        print(f"[!] Provider tidak dikenal: {provider}")
        sys.exit(1)

    print(f"\n[*] Memulai {name} untuk port {PORT}...")
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )
    except Exception as e:
        print(f"[!] Gagal menjalankan {cmd[0]}: {e}")
        sys.exit(1)

    url_found = None
    try:
        while True:
            line = proc.stdout.readline()
            if not line and proc.poll() is not None:
                break
            line_str = line.rstrip()
            print(f"[{name[:2]}] {line_str}")

            if not url_found:
                m = re.search(url_regex, line_str)
                if m:
                    url_found = m.group(0).rstrip(".")
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    print("\n" + "="*60)
                    print(f"  PUBLIC URL TERSEDIA: {url_found}")
                    print("="*60 + "\n")

                    # Send to Telegram
                    msg = (
                        f"🚀 *SmartAI Webapp Online!*\n\n"
                        f"🔗 *URL*: {url_found}\n"
                        f"🛡️ *Provider*: {name}\n"
                        f"📌 *Port*: {PORT}\n"
                        f"⏱️ *Waktu*: {now_str}\n\n"
                        f"_Siap diakses dari luar jaringan local/mobile._"
                    )
                    sent = send_telegram(token, chat_id, msg)
                    if sent:
                        print(f"[✓] Notifikasi berhasil dikirim ke Telegram ({chat_id})!\n")
                    else:
                        print("[!] Gagal mengirim notifikasi Telegram.\n")

    except KeyboardInterrupt:
        print("\n[*] Menghentikan tunnel...")
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("[✓] Tunnel ditutup.")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python tunnel_launcher.py <cloudflare|devtunnel>")
        sys.exit(1)
    run_tunnel(sys.argv[1])
