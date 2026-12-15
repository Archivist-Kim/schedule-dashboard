# -*- coding: utf-8 -*-
"""일정 대시보드 서버. 127.0.0.1 에서만 듣는다. 표준 라이브러리만 쓴다.

실행: python dashboard_server.py [--no-browser]
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import date, datetime, time as dtime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import collect  # noqa: E402
import mail  # noqa: E402
import research  # noqa: E402
import snapshot  # noqa: E402
import suggest  # noqa: E402
from google_api import CAL_EVENTS, Google, GoogleError  # noqa: E402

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
        d = mail.collect(load_config(), VAULT, G, HERE, STORE, univ_retry)
        # 연구 소식도 같은 지메일 접속으로 함께 가져온다. 실패해도 메일 쪽은 그대로 쓴다.
        try:
            d["news"] = research.collect(G, STORE)
        except Exception as e:  # noqa: BLE001
            d["news"] = {"state": "error", "error": str(e)[:200],
                         "date": "", "records": [], "journals": []}
        _mail["data"] = d
        _mail["ts"] = time.time()
        return _mail["data"]


NO_WINDOW = 0x08000000  # 보조 도구를 부를 때 검은 창이 번쩍이지 않게 한다


def _python_exe():
    """콘솔 없이 도는 pythonw 로 서버가 돌아도 출력을 받을 수 있는 python.exe 를 찾는다."""
    exe = sys.executable
    cand = os.path.join(os.path.dirname(exe), "python.exe")
    return cand if os.path.isfile(cand) else exe


def pick_target(kind):
    """고르기 창을 띄우고 고른 경로를 돌려준다. 닫으면 빈 문자열."""
    r = subprocess.run([_python_exe(), os.path.join(HERE, "pick_target.py"), kind],
                       capture_output=True, text=True, encoding="utf-8",
                       creationflags=NO_WINDOW, timeout=600)
    return (r.stdout or "").strip()


def grab_icon(target, slug):
    """대상의 아이콘을 icons/<slug>.png 로 뽑는다."""
    out = os.path.join(HERE, "icons", slug + ".png")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", os.path.join(HERE, "extract_icon.ps1"),
                        "-Target", target, "-Out", out],
                       capture_output=True, text=True, creationflags=NO_WINDOW, timeout=120)
    if not os.path.isfile(out):
        raise ValueError("아이콘을 뽑지 못했다: " + (r.stderr or "")[:160])
    return slug


def save_quick(items):
    """config.json 에서 이 기기의 빠른 실행 목록(quick_machines[컴퓨터이름])만 바꿔 다시 쓴다.
    다른 기기의 목록과 예전 공용 목록(quick)은 건드리지 않는다."""
    if not collect.MACHINE:
        raise ValueError("컴퓨터 이름을 알 수 없어 기기별 목록을 저장하지 못한다.")
    cfg = load_config(force=True)
    cfg = dict(cfg)
    per = dict(cfg.get("quick_machines", {}))
    per[collect.MACHINE] = items
    cfg["quick_machines"] = per
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)
    load_config(force=True)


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


def event_payload(body):
    """일정 하나를 구글이 받는 모양으로 만든다. 새로 넣을 때와 고칠 때가 같다."""
    title = " ".join(str(body.get("title", "")).split())
    if not title:
        raise ValueError("제목이 비어 있다.")
    day = date.fromisoformat(str(body["date"]))
    st, en = str(body.get("time") or ""), str(body.get("endTime") or "")
    patch = {"summary": title}
    if body.get("allDay") or not st:
        # 종일 일정. 구글은 끝 날짜를 다음 날로 적는다.
        days = max(1, int(body.get("days") or 1))
        patch["start"] = {"date": day.isoformat()}
        patch["end"] = {"date": (day + timedelta(days=days)).isoformat()}
    else:
        for v in (st, en) if en else (st,):
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v):
                raise ValueError("시간 형식이 맞지 않는다.")
        s0 = datetime.combine(day, dtime.fromisoformat(st.zfill(5)))
        if not en:
            s1 = s0 + timedelta(hours=1)   # 끝을 비우면 한 시간짜리로 둔다
        else:
            s1 = datetime.combine(day, dtime.fromisoformat(en.zfill(5)))
            if s1 <= s0:   # 끝이 시작보다 이르면 다음 날로 넘어간 것으로 본다
                s1 += timedelta(days=1)
        tz = datetime.now().astimezone().tzinfo
        patch["start"] = {"dateTime": s0.replace(tzinfo=tz).isoformat()}
        patch["end"] = {"dateTime": s1.replace(tzinfo=tz).isoformat()}
    return patch


def _recent_mail_rows():
    """지금 읽어 둔 메일을 한 줄씩 펼친다. 답장 밀린 것과 안 읽은 최근 것."""
    with _mail_lock:
        d = _mail["data"]
    if not d:
        return []
    rows = list(d.get("waiting", []))
    for b in d.get("boxes", []):
        rows += list(b.get("unreadRecent", []))
    return rows


def _find_mail(text):
    """출처가 적혀 있지 않은 항목의 원문 메일을 글귀로 더듬어 찾는다.

    제목이 글귀 안에 들어 있으면 그 메일로 본다. 연락할 사람 목록은 이름만
    적혀 있으므로 보낸 사람 이름도 본다. 못 찾으면 그냥 없는 것으로 둔다.
    """
    flat = "".join(str(text).split())
    if not flat:
        return None
    best = None
    for r in _recent_mail_rows():
        subj = "".join(str(r.get("subject", "")).split())
        who = "".join(str(r.get("from", "")).split())
        by_subject = len(subj) > 6 and subj[:40] in flat
        by_sender = len(who) > 1 and who in flat
        if by_subject and by_sender:
            return r                      # 둘 다 맞으면 더 볼 것 없다
        if best is None and (by_subject or by_sender):
            best = r                      # 한쪽만 맞는 것은 더 나은 것이 없을 때만 쓴다
    return best


def respond_context(kind, text, src, list_id=""):
    """대응 초안에 넣을 거리를 모은다. 글을 쓰는 것은 화면 쪽 일이다.

    kind 는 어느 칸의 줄인지다. list, event, task, mail 넷 가운데 하나다.
    메일 줄은 어느 통인지 분명하므로 화면이 src 로 집어 준다. 나머지는
    적어 둔 글귀로 원문 메일을 더듬어 찾아 본다. 일정과 할 일에는 원문이
    없는 것이 보통이고, 그때는 화면이 아는 것만 가지고 초안을 쓴다.
    """
    text = str(text).strip()
    if not text:
        raise ValueError("어떤 항목인지 알 수 없다.")
    out = {"kind": kind, "list": list_id,
           "title": (LISTS.get(list_id) or {}).get("title", ""),
           "text": text, "today": date.today().isoformat(), "mail": None, "note": "",
           # 초안을 넣어 둘 수 있는 메일함. 화면이 고를 거리를 준다.
           "boxes": mail.draftable_boxes(VAULT, G)}
    box = uid = msgid = ""
    if str(src).startswith("mail:"):
        bits = str(src).split(":", 3)
        if len(bits) == 4:
            box, uid, msgid = bits[1], bits[2], bits[3]
    # 메일 줄은 화면이 집어 주고, 소식은 브리핑 메일에서 뽑은 것이라 원문을 더듬지 않는다
    if not box and kind not in ("mail", "news"):
        hit = _find_mail(text)
        if hit:
            box = str(hit.get("box", ""))
            uid, msgid = str(hit.get("uid", "")), str(hit.get("msgid", ""))
            out["note"] = "출처가 적혀 있지 않아 제목으로 찾은 메일이다."
    if box:
        try:
            out["mail"] = mail.read_body(VAULT, G, box, msgid, uid)
        except Exception as e:  # noqa: BLE001  원문이 없어도 초안은 쓸 수 있다
            out["note"] = "원문을 읽지 못했다: " + str(e)[:160]
    return out


_folders = {"at": 0.0, "list": []}


def note_folders():
    """노트를 넣을 폴더 목록. 볼트를 훑는 일이라 5분 동안은 담아 둔 것을 쓴다."""
    now = time.time()
    if not _folders["list"] or now - _folders["at"] > 300:
        _folders["list"] = collect.note_folders(VAULT)
        _folders["at"] = now
    return _folders["list"]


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
            if u.path == "/api/quick/icons":
                # 아이콘 그림을 한 번에 돌려준다. 앱판은 파일 경로로 못 읽으므로
                # 이렇게 받아 쓴다. 쪽이 열릴 때 한 번만 부른다.
                out = {}
                for q in collect.my_quick(load_config()):
                    name = str(q.get("icon", ""))
                    f = os.path.join(HERE, "icons", name + ".png")
                    if name and os.path.isfile(f):
                        with open(f, "rb") as fh:
                            out[name] = "data:image/png;base64," + base64.b64encode(fh.read()).decode()
                return self._send(200, out)
            if u.path.startswith("/icons/") and u.path.endswith(".png"):
                # 빠른 실행 아이콘. icons 폴더 안의 png 만 내보낸다.
                name = os.path.basename(u.path)
                full = os.path.join(HERE, "icons", name)
                if os.path.dirname(full) != os.path.join(HERE, "icons") or not os.path.isfile(full):
                    return self._send(404, {"error": "not found"})
                with open(full, "rb") as f:
                    return self._send(200, f.read(), "image/png")
            if u.path == "/api/data":
                day = parse_day(q.get("date", [""])[0])
                if day == date.today():
                    threading.Thread(target=auto_snapshot_yesterday, daemon=True).start()
                return self._send(200, get_data(day, refresh=q.get("refresh", ["0"])[0] == "1"))
            if u.path == "/api/mail":
                d = get_mail(refresh=q.get("refresh", ["0"])[0] == "1",
                             univ_retry=q.get("univ_retry", ["0"])[0] == "1")
                # 목록에 넣을 만한 것을 함께 골라 보낸다. 메일과 할 일, 일정을 한자리에서
                # 봐야 뽑히므로 여기서 만든다. 캐시에는 담지 않는다. 목록이 바뀌면 달라진다.
                out = dict(d)
                try:
                    out["suggest"] = suggest.build(HERE, get_data(date.today()),
                                                   d.get("waiting", []))
                except Exception as e:  # noqa: BLE001  제안이 막혀도 메일은 보여 준다
                    out["suggest"] = {"contacts": [], "waiting": [], "error": str(e)[:200]}
                return self._send(200, out)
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
                # cal=1 이면 일정 수정, 삭제 권한을 더 받는다.
                if q.get("cal", ["0"])[0] == "1" or CAL_EVENTS in have:
                    extra.append(CAL_EVENTS)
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
                dl = str(body.get("deadline") or "")
                if dl:
                    dl = date.fromisoformat(dl).isoformat()
                lid, tid = str(body["list"]), str(body["id"])
                dest = str(body.get("newList") or "").strip()
                if dest and dest != lid:
                    # 분류를 바꾸면 먼저 옮긴다. 식별자는 그대로라 이어서 고칠 수 있다.
                    G.task_move(lid, tid, dest)
                    lid = dest
                G.task_update(lid, tid, title, due, dl)
            elif path == "/api/launch":
                # config.json 의 이 기기 목록에 적힌 것만 연다. 화면이 보낸 경로는 쓰지 않는다.
                items = collect.my_quick(load_config())
                i = int(body.get("i", -1))
                if not 0 <= i < len(items):
                    raise ValueError("그런 바로가기가 없다.")
                target = items[i].get("path", "")
                if not os.path.exists(target):
                    raise ValueError("대상을 찾지 못했다: " + target)
                os.startfile(target)  # noqa: S606
                return self._send(200, {"ok": True, "name": items[i].get("name", "")})
            elif path == "/api/quick/add":
                kind = "dir" if str(body.get("kind", "")) == "dir" else "file"
                target = pick_target(kind)
                if not target:
                    return self._send(200, {"ok": True, "cancelled": True})
                target = os.path.normpath(target)
                if not os.path.exists(target):
                    raise ValueError("고른 대상을 찾지 못했다.")
                cfg = load_config(force=True)
                items = collect.my_quick(cfg)
                if any(os.path.normcase(q.get("path", "")) == os.path.normcase(target) for q in items):
                    raise ValueError("이미 들어 있다.")
                used = collect.all_quick_icons(cfg)
                n = 1
                while ("quick-%d" % n) in used:
                    n += 1
                slug = grab_icon(target, "quick-%d" % n)
                base = os.path.basename(target.rstrip("\\/")) or target
                name = base if os.path.isdir(target) else os.path.splitext(base)[0]
                items.append({"name": name, "icon": slug, "path": target})
                save_quick(items)
                drop_cache()
                return self._send(200, {"ok": True, "name": name})
            elif path == "/api/quick/remove":
                items = collect.my_quick(load_config(force=True))
                i = int(body.get("i", -1))
                if not 0 <= i < len(items):
                    raise ValueError("그런 바로가기가 없다.")
                gone = items.pop(i)
                save_quick(items)
                drop_cache()
                return self._send(200, {"ok": True, "name": gone.get("name", "")})
            elif path == "/api/event/update":
                cal_id, ev_id = str(body["cal"]), str(body["id"])
                payload = event_payload(body)   # 옮기기 전에 내용부터 따져 본다
                dest = str(body.get("newCal") or "").strip()
                if dest and dest != cal_id:
                    G.event_move(cal_id, ev_id, dest)
                    cal_id = dest
                G.event_update(cal_id, ev_id, payload)
            elif path == "/api/event/add":
                cal_id = str(body.get("cal") or "").strip()
                if not cal_id:
                    raise ValueError("어느 달력에 넣을지 골라야 한다.")
                G.event_insert(cal_id, event_payload(body))
            elif path == "/api/event/delete":
                # 구글 캘린더 휴지통으로 간다. 영구 삭제가 아니다.
                G.event_delete(str(body["cal"]), str(body["id"]))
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
                dl = str(body.get("deadline") or "")
                if dl:
                    dl = date.fromisoformat(dl).isoformat()
                lid = body.get("list") or CONFIG.get("default_tasklist") or "@default"
                G.task_add(lid, title, due.isoformat() if due else None, dl)
                drop_cache()
                return self._send(200, {"ok": True, "due": due.isoformat() if due else "",
                                        "title": title, "deadline": dl})
            elif path == "/api/list/add":
                collect.list_add(VAULT, LISTS[body["list"]], str(body.get("text", "")),
                                 str(body.get("src", "")))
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
            elif path == "/api/respond":
                # 대응 초안에 넣을 거리를 모은다. 글은 여기서 쓰지 않는다.
                # 모델을 부르는 것은 화면 쪽이고, 서버는 근거만 갖춰 준다.
                return self._send(200, respond_context(
                    str(body.get("kind", "list")), str(body.get("text", "")),
                    str(body.get("src", "")), str(body.get("list", ""))))
            elif path == "/api/note/folders":
                # 노트를 넣을 폴더 목록. 볼트를 훑으므로 잠시 담아 둔다.
                return self._send(200, {"folders": note_folders()})
            elif path == "/api/note/save":
                # 볼트에 노트 한 장을 새로 만든다. 있는 노트는 건드리지 않는다.
                r = collect.note_create(VAULT, str(body.get("folder", "")),
                                        str(body.get("title", "")), str(body.get("body", "")),
                                        str(body.get("source", "")))
                return self._send(200, {"ok": True, "note": r})
            elif path == "/api/draft/save":
                # 초안을 임시 보관함에 넣는다. 보내지 않는다.
                r = mail.save_draft(VAULT, G, str(body.get("box", "")),
                                    str(body.get("to", "")), str(body.get("cc", "")),
                                    str(body.get("subject", "")), str(body.get("body", "")),
                                    str(body.get("inReplyTo", "")),
                                    str(body.get("references", "")))
                return self._send(200, {"ok": True, "saved": r})
            elif path == "/api/suggest/skip":
                # 제안 하나를 넘긴다. 목록에는 넣지 않고 다시 올리지만 않는다.
                suggest.skip(HERE, str(body.get("key", "")))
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
            elif path == "/api/mail/trash-many":
                # 고른 것을 한꺼번에 휴지통으로 옮긴다. 영구 삭제는 하지 않는다.
                raw = body.get("items")
                if not isinstance(raw, list) or not raw:
                    raise ValueError("고른 메일이 없다.")
                if len(raw) > 50:
                    raise ValueError("한 번에 50통까지만 옮긴다.")
                items = [{"id": str(x.get("id", "")), "box": str(x.get("box", "")),
                          "msgid": str(x.get("msgid", "")), "uid": str(x.get("uid", ""))}
                         for x in raw if isinstance(x, dict) and str(x.get("id", ""))]
                if not items:
                    raise ValueError("고른 메일이 없다.")
                res = mail.trash_many(VAULT, G, items)
                gone = {r["id"] for r in res if r["ok"]}
                with _mail_lock:
                    d = _mail["data"]
                    if d and gone:
                        d["waiting"] = [w for w in d["waiting"] if w["id"] not in gone]
                        for b in d["boxes"]:
                            keep = [r for r in b.get("unreadRecent", []) if r["id"] not in gone]
                            dropped = len(b.get("unreadRecent", [])) - len(keep)
                            b["unreadRecent"] = keep
                            if dropped and isinstance(b.get("unread"), int):
                                b["unread"] = max(0, b["unread"] - dropped)
                return self._send(200, {"ok": True, "results": res, "done": len(gone)})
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


def install_local_bridge():
    """다리와 설정을 이 컴퓨터에도 한 벌 둔다.

    앱은 요청마다 bridge.py 를 돌리는데, 그 파일이 구글 드라이브에 있어서
    드라이브가 잠깐 끊기면 앱이 통째로 멈춘다. 사본이 있으면 그동안에도
    이미 떠 있는 서버와 주고받을 수 있다. 본체 자리는 옆에 적어 둔다.
    """
    try:
        os.makedirs(STORE, exist_ok=True)
        for name in ("bridge.py", "config.json"):
            src, dst = os.path.join(HERE, name), os.path.join(STORE, name)
            if not os.path.isfile(src):
                continue
            # 내용이 같으면 건드리지 않는다. 드라이브에 쓸데없는 변경을 남기지 않는다
            try:
                if open(dst, "rb").read() == open(src, "rb").read():
                    continue
            except OSError:
                pass
            shutil.copyfile(src, dst)
        with open(os.path.join(STORE, "app_dir.txt"), "w", encoding="utf-8") as f:
            f.write(HERE)
    except OSError:
        pass          # 사본을 못 두어도 본체는 그대로 돈다


def main():
    install_local_bridge()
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
