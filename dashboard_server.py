# -*- coding: utf-8 -*-
"""일정 대시보드 서버. 127.0.0.1 에서만 듣는다. 표준 라이브러리만 쓴다.

실행: python dashboard_server.py [--no-browser]
"""
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import collect  # noqa: E402
import mail  # noqa: E402
import snapshot  # noqa: E402
from google_api import Google, GoogleError  # noqa: E402

CONFIG_PATH = os.path.join(HERE, "config.json")
_CONFIG_MTIME = 0.0


def load_config(force=False):
    """config.json 을 읽는다. 파일이 바뀌었으면 다시 읽는다.
    설정을 고친 뒤 서버를 껐다 켜지 않아도 되게 하려는 것이다.
    포트만은 시작할 때 값을 쓰므로 바꾸면 다시 띄워야 한다."""
    global CONFIG, _CONFIG_MTIME
    try:
        m = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return CONFIG
    if force or m != _CONFIG_MTIME:
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                CONFIG = json.load(f)
            _CONFIG_MTIME = m
        except (OSError, ValueError):
            pass            # 고치는 중이면 예전 값을 그대로 쓴다
    return CONFIG


CONFIG = {}
load_config(force=True)
PORT = int(CONFIG.get("port", 8766))
STORE = os.path.join(os.environ.get("LOCALAPPDATA", HERE), "일정대시보드")


def find_vault():
    v = CONFIG.get("vault", {})
    cands = [os.environ.get("DASHBOARD_VAULT", ""),
             v.get("machines", {}).get(os.environ.get("COMPUTERNAME", ""), ""),
             v.get("default", "")]
    home = os.path.expanduser("~")
    name = CONFIG.get("obsidian_vault_name", "MyVault")
    cands += [os.path.join(home, "iCloud", "iCloudDrive", "iCloud~md~obsidian", name),
              os.path.join(home, "iCloudDrive", "iCloud~md~obsidian", name)]
    for c in cands:
        if c and os.path.isdir(c):
            return os.path.normpath(c)
    raise SystemExit("볼트 폴더를 찾지 못했다. config.json 의 vault 항목에 경로를 적어야 한다.")


VAULT = find_vault()
G = Google(VAULT, STORE)
LISTS = {s["id"]: s for s in CONFIG.get("lists", [])}

_cache = {}
_cache_lock = threading.Lock()
CACHE_TTL = 300


def get_data(day, refresh=False):
    key = day.isoformat()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and not refresh and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
    data = collect.collect(load_config(), VAULT, G, day)
    with _cache_lock:
        _cache[key] = (time.time(), data)
        for k in [k for k, v in _cache.items() if time.time() - v[0] > 3600]:
            _cache.pop(k, None)
    return data


_mail = {"ts": 0, "data": None}
_mail_lock = threading.Lock()
MAIL_TTL = 600


def get_mail(refresh=False, univ_retry=False):
    with _mail_lock:  # 한 번에 한 접속만. A대학 서버를 겹쳐 두드리지 않는다.
        if _mail["data"] and not refresh and time.time() - _mail["ts"] < MAIL_TTL:
            return _mail["data"]
        _mail["data"] = mail.collect(load_config(), VAULT, G, HERE, STORE, univ_retry)
        _mail["ts"] = time.time()
        return _mail["data"]


_auto_done = set()


def auto_snapshot_yesterday():
    """어제 일일노트에 대시보드 기록이 없으면 한 번 남긴다. 하루에 한 번만 시도한다."""
    if not load_config().get("snapshot", {}).get("auto_yesterday", True):
        return
    y = date.today() - timedelta(days=1)
    if y in _auto_done:
        return
    _auto_done.add(y)
    try:
        if G.connected() and not snapshot.has_block(CONFIG, VAULT, y):
            snapshot.take(CONFIG, VAULT, G, y)
    except Exception:  # noqa: BLE001  기록 실패가 화면을 막지 않게 한다
        pass


def drop_cache():
    with _cache_lock:
        _cache.clear()


def parse_day(s):
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        return date.today()


def split_due(text, base):
    """'원고 제출 2026-12-20까지' 같은 입력에서 기한을 떼어 낸다. (제목, 기한 또는 None)"""
    m = re.search(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", text)
    due = None
    if m:
        try:
            due = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            m = None
    if not m:
        m = re.search(r"(?<!\d)(\d{1,2})[/.](\d{1,2})(?!\d)", text) or re.search(r"(\d{1,2})월\s*(\d{1,2})일", text)
        if m:
            try:
                due = date(base.year, int(m.group(1)), int(m.group(2)))
                if due < base - timedelta(days=30):
                    due = due.replace(year=base.year + 1)
            except ValueError:
                due, m = None, None
    if not m:
        m2 = re.search(r"(오늘|내일|모레)", text)
        if m2 and text.strip().endswith((m2.group(1), m2.group(1) + "까지")):
            due = base + timedelta(days={"오늘": 0, "내일": 1, "모레": 2}[m2.group(1)])
            m = m2
    if not m:
        return text.strip(), None
    title = (text[:m.start()] + text[m.end():])
    title = re.sub(r"\s*까지\s*$", "", title)
    title = re.sub(r"[\s,:(\[\-~]+$", "", title).strip()
    title = re.sub(r"\s{2,}", " ", title)
    return (title or text.strip()), due


class H(BaseHTTPRequestHandler):
    server_version = "Dashboard/1.0"

    def log_message(self, *a):
        pass

    # ---- 응답 도우미 ----
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        return self.headers.get("Host", "") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    # ---- GET ----
    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/api/data":
                day = parse_day(q.get("date", [""])[0])
                if day == date.today():
                    threading.Thread(target=auto_snapshot_yesterday, daemon=True).start()
                return self._send(200, get_data(day, refresh=q.get("refresh", ["0"])[0] == "1"))
            if u.path == "/api/mail":
                return self._send(200, get_mail(refresh=q.get("refresh", ["0"])[0] == "1",
                                                 univ_retry=q.get("univ_retry", ["0"])[0] == "1"))
            if u.path == "/auth/start":
                # gmail=1 읽기만, gmail=modify 휴지통까지. 한 번 받은 권한은 계속 달고 간다.
                want = q.get("gmail", ["0"])[0]
                have = G.scopes()
                if want == "modify" or mail.GMAIL_MODIFY in have:
                    extra = [mail.GMAIL_MODIFY]
                elif want == "1" or mail.GMAIL_SCOPE in have:
                    extra = [mail.GMAIL_SCOPE]
                else:
                    extra = []
                url = G.start_login(f"http://127.0.0.1:{PORT}/", extra)
                _mail["ts"] = 0
                self.send_response(302)
                self.send_header("Location", url)
                self.end_headers()
                drop_cache()
                return None
            if u.path == "/api/ping":
                return self._send(200, {"ok": True, "app": "dashboard"})
            return self._send(404, {"error": "not found"})
        except GoogleError as e:
            return self._send(200, f"<meta charset=utf-8><p>{e}</p><p><a href='/'>돌아가기</a></p>".encode("utf-8"),
                              "text/html; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": str(e)})

    # ---- POST (쓰기) ----
    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        # 다른 웹 페이지가 몰래 보내는 요청을 막는다: JSON 본문과 같은 출처만 받는다.
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._send(415, {"error": "json only"})
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n).decode("utf-8")) if 0 < n < 65536 else {}
        except ValueError:
            return self._send(400, {"error": "bad json"})
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/task/toggle":
                G.task_set_done(str(body["list"]), str(body["id"]), bool(body["done"]))
            elif path == "/api/snapshot":
                r = snapshot.take(CONFIG, VAULT, G, parse_day(body.get("date")))
                return self._send(200, dict(r, ok=True))
            elif path == "/api/task/update":
                title = " ".join(str(body.get("title", "")).split())
                if not title:
                    raise ValueError("제목이 비어 있다.")
                due = str(body.get("due") or "")
                if due:
                    due = date.fromisoformat(due).isoformat()
                G.task_update(str(body["list"]), str(body["id"]), title, due)
            elif path == "/api/task/delete":
                G.task_delete(str(body["list"]), str(body["id"]))
            elif path == "/api/task/add":
                base = parse_day(body.get("date"))
                title, due = split_due(str(body.get("text", "")), base)
                if not title:
                    raise ValueError("내용이 비어 있다.")
                if body.get("due"):  # 날짜 칸에 직접 고른 값이 글 속의 날짜보다 우선한다
                    due = date.fromisoformat(str(body["due"]))
                elif body.get("today") and not due:
                    due = base
                tm = str(body.get("time") or "").strip()
                if tm:
                    if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", tm):
                        raise ValueError("시간 형식이 맞지 않는다.")
                    # 구글 태스크 API는 기한의 날짜만 저장한다. 시간은 제목 뒤에 적어 둔다.
                    # 뒤에 두어야 구글 태스크 앱에서 제목이 먼저 보인다.
                    title = title + "(" + tm.zfill(5) + ")"
                    if not due:
                        due = base
                lid = body.get("list") or CONFIG.get("default_tasklist") or "@default"
                G.task_add(lid, title, due.isoformat() if due else None)
                drop_cache()
                return self._send(200, {"ok": True, "due": due.isoformat() if due else "", "title": title})
            elif path == "/api/list/add":
                collect.list_add(VAULT, LISTS[body["list"]], str(body.get("text", "")))
            elif path == "/api/list/toggle":
                collect.list_toggle(VAULT, LISTS[body["list"]], int(body["line"]),
                                    str(body["raw"]), bool(body["done"]))
            elif path == "/api/list/update":
                collect.list_update(VAULT, LISTS[body["list"]], int(body["line"]),
                                    str(body["raw"]), str(body.get("text", "")))
            elif path == "/api/list/delete":
                collect.list_delete(VAULT, LISTS[body["list"]], int(body["line"]),
                                    str(body["raw"]))
            elif path == "/api/open":
                rel = str(body.get("path", ""))
                full = os.path.normpath(os.path.join(VAULT, rel))
                if os.path.commonpath([full, VAULT]) != VAULT or not os.path.isfile(full):
                    raise ValueError("볼트 안의 파일이 아니다.")
                os.startfile(full)  # noqa: S606
                return self._send(200, {"ok": True})
            elif path == "/api/mail/dismiss":
                mail.dismiss(HERE, str(body["id"]))
                with _mail_lock:
                    if _mail["data"]:
                        _mail["data"]["waiting"] = [w for w in _mail["data"]["waiting"] if w["id"] != str(body["id"])]
                return self._send(200, {"ok": True})
            elif path == "/api/mail/trash":
                # 휴지통으로 옮기기만 한다. 영구 삭제는 하지 않는다.
                mail.trash_mail(VAULT, G, str(body["box"]), str(body.get("msgid", "")),
                                str(body.get("uid", "")))
                mid = str(body.get("id", ""))
                with _mail_lock:
                    d = _mail["data"]
                    if d:
                        d["waiting"] = [w for w in d["waiting"] if w["id"] != mid]
                        for b in d["boxes"]:
                            b["unreadRecent"] = [r for r in b.get("unreadRecent", []) if r["id"] != mid]
                            if b.get("box") == str(body["box"]) and isinstance(b.get("unread"), int):
                                b["unread"] = max(0, b["unread"] - 1)
                return self._send(200, {"ok": True})
            elif path == "/api/google/disconnect":
                G.disconnect()
            else:
                return self._send(404, {"error": "not found"})
            drop_cache()
            return self._send(200, {"ok": True})
        except (KeyError, ValueError, GoogleError) as e:
            msg = "요청에 빠진 값이 있다: " + str(e) if isinstance(e, KeyError) else str(e)
            return self._send(400, {"error": msg})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": str(e)})


def main():
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        # 이미 떠 있으면 브라우저만 연다.
        if "--no-browser" not in sys.argv:
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{PORT}/")
        return
    srv.daemon_threads = True
    if "--no-browser" not in sys.argv:
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}/")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
