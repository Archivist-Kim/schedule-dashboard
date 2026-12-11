# -*- coding: utf-8 -*-
"""구글 캘린더, 태스크 연동 (표준 라이브러리만 사용).

- OAuth 클라이언트 ID와 시크릿은 복사해 두지 않고, 볼트의 구글 캘린더 플러그인 설정
  (.obsidian/plugins/google-calendar/data.json)에서 실행할 때마다 읽는다.
- 로그인 토큰은 기기별로 %LOCALAPPDATA%\\일정대시보드\\google_token.json 에 둔다.
- 리디렉션 주소는 플러그인용으로 이미 등록된 http://127.0.0.1:42813/callback 을 같이 쓴다.
"""
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/tasks",
]
# 일정을 고치고 지우려면 따로 받아야 하는 권한. 사용자가 눌러서 더할 때만 붙인다.
CAL_EVENTS = "https://www.googleapis.com/auth/calendar.events"
REDIRECT_HOST = "127.0.0.1"
REDIRECT_PORT = 42813
REDIRECT = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}/callback"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CAL = "https://www.googleapis.com/calendar/v3"
TASKS = "https://tasks.googleapis.com/tasks/v1"


class GoogleError(Exception):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.status = status


class NotConnected(GoogleError):
    pass


class Google:
    def __init__(self, vault, store_dir):
        self.vault = vault
        self.store_dir = store_dir
        self.token_path = os.path.join(store_dir, "google_token.json")
        self._access = None
        self._expires = 0
        self._lock = threading.Lock()
        self._login_srv = None

    # ---- 클라이언트, 토큰 ----
    def client(self):
        for plugin in ("google-calendar", "obsidian-google-tasks"):
            p = os.path.join(self.vault, ".obsidian", "plugins", plugin, "data.json")
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
                cid, sec = d.get("googleClientId"), d.get("googleClientSecret")
                if cid and sec:
                    return cid, sec
            except (OSError, ValueError):
                continue
        raise GoogleError("볼트의 구글 캘린더 플러그인 설정에서 OAuth 클라이언트 정보를 찾지 못했다.")

    def _load(self):
        try:
            with open(self.token_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self, tok):
        os.makedirs(self.store_dir, exist_ok=True)
        tmp = self.token_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(tok, f)
        os.replace(tmp, self.token_path)

    def connected(self):
        return bool(self._load().get("refresh_token"))

    def scopes(self):
        return set((self._load().get("scope") or "").split())

    def disconnect(self):
        self._access = None
        try:
            os.remove(self.token_path)
        except OSError:
            pass

    def _post_token(self, fields):
        data = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                err = json.loads(body).get("error", body)
            except ValueError:
                err = body[:200]
            raise GoogleError(f"토큰 요청 실패: {err}", e.code)
        except urllib.error.URLError as e:
            raise GoogleError(f"구글 서버에 닿지 못했다: {e.reason}")

    def _access_token(self, force=False):
        with self._lock:
            if not force and self._access and time.time() < self._expires - 60:
                return self._access
            tok = self._load()
            rt = tok.get("refresh_token")
            if not rt:
                raise NotConnected("구글 계정이 연결되어 있지 않다.")
            cid, sec = self.client()
            try:
                r = self._post_token({
                    "client_id": cid, "client_secret": sec,
                    "refresh_token": rt, "grant_type": "refresh_token",
                })
            except GoogleError as e:
                if "invalid_grant" in str(e):
                    self.disconnect()
                    raise NotConnected("구글 로그인이 만료되었다. 다시 연결해야 한다.")
                raise
            self._access = r["access_token"]
            self._expires = time.time() + int(r.get("expires_in", 3600))
            return self._access

    # ---- 로그인 흐름 ----
    def start_login(self, after_url, extra_scopes=()):
        """구글 동의 화면 주소를 돌려주고, 콜백을 받을 임시 서버를 5분 동안 띄운다."""
        cid, _ = self.client()
        state = secrets.token_urlsafe(16)
        g = self

        prev = self._login_srv
        if prev is not None:
            prev.done = True
            time.sleep(1.3)

        class CB(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path != "/callback":
                    self.send_error(404)
                    return
                q = urllib.parse.parse_qs(u.query)
                msg = ""
                ok = False
                if q.get("state", [""])[0] != state:
                    msg = "state 값이 맞지 않는다. 대시보드에서 다시 연결을 눌러야 한다."
                elif "code" not in q:
                    msg = "구글이 승인 코드를 주지 않았다: " + q.get("error", ["알 수 없음"])[0]
                else:
                    try:
                        g._exchange(q["code"][0])
                        ok = True
                    except Exception as e:  # noqa: BLE001
                        msg = str(e)
                if ok:
                    self.send_response(302)
                    self.send_header("Location", after_url)
                    self.end_headers()
                else:
                    body = ("<meta charset=utf-8><p>구글 연결 실패</p><p>" + msg + "</p>").encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                self.server.done = True

        try:
            srv = HTTPServer((REDIRECT_HOST, REDIRECT_PORT), CB)
        except OSError:
            raise GoogleError(
                f"포트 {REDIRECT_PORT}을 다른 프로그램이 쓰고 있다. "
                "옵시디언에서 구글 로그인 창이 열려 있으면 닫고 다시 시도한다.")
        srv.timeout = 1
        srv.done = False
        self._login_srv = srv

        def loop():
            end = time.time() + 300
            while not srv.done and time.time() < end:
                srv.handle_request()
            srv.server_close()
            if g._login_srv is srv:
                g._login_srv = None

        threading.Thread(target=loop, daemon=True).start()
        return AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": cid,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "scope": " ".join(list(SCOPES) + [x for x in extra_scopes if x not in SCOPES]),
            "include_granted_scopes": "true",
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        })

    def _exchange(self, code):
        cid, sec = self.client()
        r = self._post_token({
            "client_id": cid, "client_secret": sec, "code": code,
            "grant_type": "authorization_code", "redirect_uri": REDIRECT,
        })
        if not r.get("refresh_token"):
            raise GoogleError("구글이 갱신 토큰을 주지 않았다. 다시 연결을 시도한다.")
        self._save({"refresh_token": r["refresh_token"], "scope": r.get("scope", ""),
                    "saved": int(time.time())})
        with self._lock:
            self._access = r.get("access_token")
            self._expires = time.time() + int(r.get("expires_in", 3600))

    # ---- API 호출 ----
    def api(self, method, url, params=None, body=None, _retry=True):
        if params:
            url = url + "?" + urllib.parse.urlencode(params)
        data = None
        headers = {"Authorization": "Bearer " + self._access_token()}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 401 and _retry:
                self._access_token(force=True)
                return self.api(method, url.split("?")[0] if params else url, params, body, _retry=False)
            text = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(text)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = text[:200]
            raise GoogleError(f"구글 API 오류({e.code}): {msg}", e.code)
        except urllib.error.URLError as e:
            raise GoogleError(f"구글 서버에 닿지 못했다: {e.reason}")

    def paged(self, url, params):
        items = []
        params = dict(params)
        for _ in range(20):
            r = self.api("GET", url, params)
            items.extend(r.get("items", []))
            tok = r.get("nextPageToken")
            if not tok:
                break
            params["pageToken"] = tok
        return items

    # ---- 캘린더 ----
    def calendars(self):
        return self.paged(CAL + "/users/me/calendarList", {"maxResults": 250})

    def events(self, cal_id, time_min, time_max):
        return self.paged(
            CAL + "/calendars/" + urllib.parse.quote(cal_id, safe="") + "/events",
            {"timeMin": time_min, "timeMax": time_max, "singleEvents": "true",
             "orderBy": "startTime", "maxResults": 250})

    # ---- 태스크 ----
    def _event_url(self, cal_id, event_id):
        return (CAL + "/calendars/" + urllib.parse.quote(cal_id, safe="") +
                "/events/" + urllib.parse.quote(event_id, safe=""))

    def event_update(self, cal_id, event_id, body):
        """바꿀 항목만 담아 보낸다(PATCH). 건드리지 않은 항목은 그대로 남는다."""
        return self.api("PATCH", self._event_url(cal_id, event_id), body=body)

    def event_insert(self, cal_id, body):
        """새 일정을 만든다."""
        return self.api("POST", CAL + "/calendars/" + urllib.parse.quote(cal_id, safe="") + "/events",
                        body=body)

    def event_move(self, cal_id, event_id, dest_id):
        """일정을 다른 달력으로 옮긴다. 주관하는 달력이 바뀌는 것이라 id 는 그대로다."""
        return self.api("POST", self._event_url(cal_id, event_id) + "/move",
                        params={"destination": dest_id})

    def event_delete(self, cal_id, event_id):
        """구글 캘린더에서 지운다. 지운 일정은 캘린더 휴지통으로 간다."""
        return self.api("DELETE", self._event_url(cal_id, event_id))

    def tasklists(self):
        return self.paged(TASKS + "/users/@me/lists", {"maxResults": 100})

    def tasks_open(self, list_id):
        return self.paged(TASKS + "/lists/" + urllib.parse.quote(list_id, safe="") + "/tasks",
                          {"showCompleted": "false", "maxResults": 100})

    def tasks_done_since(self, list_id, since):
        return self.paged(TASKS + "/lists/" + urllib.parse.quote(list_id, safe="") + "/tasks",
                          {"showCompleted": "true", "showHidden": "true",
                           "completedMin": since, "maxResults": 100})

    def task_set_done(self, list_id, task_id, done):
        url = (TASKS + "/lists/" + urllib.parse.quote(list_id, safe="") +
               "/tasks/" + urllib.parse.quote(task_id, safe=""))
        body = {"status": "completed"} if done else {"status": "needsAction", "completed": None}
        return self.api("PATCH", url, body=body)

    def _task_url(self, list_id, task_id):
        return (TASKS + "/lists/" + urllib.parse.quote(list_id, safe="") +
                "/tasks/" + urllib.parse.quote(task_id, safe=""))

    @staticmethod
    def _deadline_body(day):
        """'2026-12-20' 을 구글이 받는 마감기한 모양으로. 빈 값이면 None, 곧 지우기다.

        마감기한은 태스크 API 문서에 없는 필드지만 실제로 읽고 쓴다. 받아 주는
        모양은 {"date": {"year": …, "month": …, "day": …}} 하나뿐이다. 날짜만
        남고, dateTime 으로 보내면 거부 없이 무시되므로 쓰지 않는다.
        """
        if not day:
            return None
        y, m, d = (int(x) for x in str(day)[:10].split("-"))
        return {"date": {"year": y, "month": m, "day": d}}

    def task_update(self, list_id, task_id, title, due, deadline=""):
        """제목, 기한, 마감기한을 바꾼다. 날짜 칸이 비어 있으면 그 날짜를 지운다."""
        body = {"title": title, "due": (due + "T00:00:00.000Z") if due else None,
                "deadline": self._deadline_body(deadline)}
        return self.api("PATCH", self._task_url(list_id, task_id), body=body)

    def task_move(self, list_id, task_id, dest_list):
        """할 일을 다른 목록으로 옮긴다.

        식별자가 그대로 남고 기한, 마감기한, 메모, 완료 여부도 따라간다.
        옮기고 나면 원래 목록에는 남지 않는다.
        """
        return self.api("POST", self._task_url(list_id, task_id) +
                        "/move?destinationTasklist=" + urllib.parse.quote(dest_list, safe=""))

    def task_delete(self, list_id, task_id):
        return self.api("DELETE", self._task_url(list_id, task_id))

    def task_add(self, list_id, title, due=None, deadline=""):
        body = {"title": title}
        if due:
            body["due"] = due + "T00:00:00.000Z"
        if deadline:
            body["deadline"] = self._deadline_body(deadline)
        return self.api("POST", TASKS + "/lists/" + urllib.parse.quote(list_id, safe="") + "/tasks",
                        body=body)
