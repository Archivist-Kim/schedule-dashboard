# -*- coding: utf-8 -*-
"""아티팩트 데스크톱 앱과 로컬 대시보드 서버 사이의 다리.

    python bridge.py GET  "/api/data?date=2026-12-09"
    python bridge.py POST "/api/task/toggle"   < (본문 JSON 을 표준입력으로)

서버가 안 떠 있으면 먼저 띄운다. 표준출력 첫 줄에 HTTP 상태, 그 다음 줄부터 본문.
새로 만드는 통신 규약이 아니라 이미 있는 라우트를 그대로 중계하기만 한다.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

# 호출한 쪽이 -X utf8 을 안 붙였어도 한글이 깨지지 않게 직접 정한다.
for _stream in (sys.stdout, sys.stdin):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

with open(os.path.join(HERE, "config.json"), encoding="utf-8") as _f:
    PORT = int(json.load(_f).get("port", 8766))
BASE = "http://127.0.0.1:%d" % PORT


def listening():
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def start_server():
    """창 없이 서버를 띄우고 응답할 때까지 기다린다."""
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(exe):
        exe = sys.executable
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    # --no-browser: 앱이 화면을 맡으므로 브라우저 창까지 열지 않는다.
    subprocess.Popen([exe, os.path.join(HERE, "dashboard_server.py"), "--no-browser"],
                     cwd=HERE, creationflags=flags,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):  # 최대 20초
        time.sleep(0.5)
        if listening():
            return True
    return False


def main():
    method = (sys.argv[1] if len(sys.argv) > 1 else "GET").upper()
    path = sys.argv[2] if len(sys.argv) > 2 else "/api/data"
    if not path.startswith("/"):
        path = "/" + path

    if not listening() and not start_server():
        return 503, json.dumps({"error": "대시보드 서버를 띄우지 못했다"}, ensure_ascii=False)

    data = None
    if method == "POST":
        raw = sys.stdin.read()
        data = (raw or "{}").encode("utf-8")

    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as exc:
        return 599, json.dumps({"error": "%s: %s" % (type(exc).__name__, exc)},
                               ensure_ascii=False)


status, body = main()

try:  # 호출 기록. 앱이 다리를 실제로 부르는지 확인하는 용도.
    _args = (time.strftime("%Y-%m-%d %H:%M:%S"),
             sys.argv[1] if len(sys.argv) > 1 else "?",
             sys.argv[2] if len(sys.argv) > 2 else "?", status, len(body))
    with open(os.path.join(HERE, "bridge.log"), "a", encoding="utf-8") as _lg:
        _lg.write("%s  %s %s  -> %s  %dB" % _args + chr(10))
except Exception:
    pass

print(status)
print(body)
