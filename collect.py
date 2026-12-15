# -*- coding: utf-8 -*-
"""수집기: 구글 캘린더와 태스크, 볼트, 자동화 상태를 읽어 하루치 화면 자료를 만든다."""
import os
import re
import subprocess
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta

from google_api import CAL_EVENTS, GoogleError, NotConnected

WD = "월화수목금토일"
MACHINE = os.environ.get("COMPUTERNAME", "")


def my_quick(cfg):
    """이 기기의 빠른 실행 목록. 기기마다 quick_machines[컴퓨터이름] 에 따로 둔다.
    아직 없으면 예전 공용 목록(quick)에서 이 기기에 실제로 있는 것만 보여 준다.
    띠에 넣거나 빼는 순간 이 목록이 이 기기 몫으로 저장된다."""
    own = cfg.get("quick_machines", {}).get(MACHINE)
    if own is not None:
        return list(own)
    return [q for q in cfg.get("quick", []) if os.path.exists(q.get("path", ""))]


def all_quick_icons(cfg):
    """모든 기기의 띠에서 쓰는 아이콘 이름. 새 아이콘 이름이 겹치지 않게 한다."""
    used = {q.get("icon", "") for q in cfg.get("quick", [])}
    for items in cfg.get("quick_machines", {}).values():
        used |= {q.get("icon", "") for q in items}
    return used


def local_tz():
    return datetime.now().astimezone().tzinfo


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


# ───────────── 구글 캘린더 ─────────────
def _event_row(ev, cal, tz):
    s, e = ev.get("start", {}), ev.get("end", {})
    row = {
        "id": ev.get("id"), "title": ev.get("summary") or "(제목 없음)",
        "cal": cal.get("summaryOverride") or cal.get("summary", ""),
        "color": cal.get("backgroundColor", ""),
        "location": ev.get("location", ""), "link": ev.get("htmlLink", ""),
        # 고칠 수 있는지. 읽기 전용으로 받아 보는 달력(생일, 공유받은 것)은 뺀다.
        "calId": cal.get("id", ""),
        "canEdit": cal.get("accessRole") in ("owner", "writer"),
        "repeat": bool(ev.get("recurringEventId")),
        # 초대받고 아직 참석 여부를 답하지 않은 일정인지. 회신 대기 제안의 근거가 된다.
        "needsRsvp": any(a.get("self") and a.get("responseStatus") == "needsAction"
                         for a in (ev.get("attendees") or [])),
    }
    if "date" in s:
        row.update(allDay=True, start=s["date"], end=e.get("date", s["date"]), time="", endTime="")
    else:
        try:
            st = datetime.fromisoformat(s["dateTime"]).astimezone(tz)
            en = datetime.fromisoformat(e["dateTime"]).astimezone(tz)
        except (KeyError, ValueError):
            return None
        end_day = en.date()
        if en.time() == dtime.min and en.date() > st.date():
            end_day = en.date() - timedelta(days=1)
        row.update(allDay=False, start=st.date().isoformat(),
                   end=(end_day + timedelta(days=1)).isoformat(),
                   time=st.strftime("%H:%M"), endTime=en.strftime("%H:%M"))
    return row


def collect_calendar(g, day, horizon, exclude):
    tz = local_tz()
    t0 = datetime.combine(day, dtime.min, tz)
    t1 = t0 + timedelta(days=horizon + 1)
    cals = [c for c in g.calendars()
            if c.get("selected", True) is not False and not c.get("hidden")
            and (c.get("summaryOverride") or c.get("summary", "")) not in exclude]

    def fetch(c):
        try:
            return c, g.events(c["id"], t0.isoformat(), t1.isoformat()), None
        except GoogleError as e:
            return c, [], str(e)

    rows, errors = [], []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for c, evs, err in ex.map(fetch, cals):
            if err:
                errors.append(f"{c.get('summary', '')}: {err}")
            for ev in evs:
                if ev.get("status") == "cancelled":
                    continue
                r = _event_row(ev, c, tz)
                if r:
                    rows.append(r)
    d = day.isoformat()
    rows.sort(key=lambda r: (r["start"], not r["allDay"], r["time"], r["title"]))
    today = [r for r in rows if r["start"] <= d < r["end"]]
    today.sort(key=lambda r: (not r["allDay"], r["time"], r["title"]))
    upcoming = [r for r in rows if r["start"] > d]
    # 일정을 새로 넣을 수 있는 달력만 추려 보낸다. 읽기 전용(공휴일, 달의 위상)은 뺀다.
    writable = [{"id": c["id"], "name": c.get("summaryOverride") or c.get("summary", ""),
                 "color": c.get("backgroundColor", ""), "primary": bool(c.get("primary"))}
                for c in cals if c.get("accessRole") in ("owner", "writer")]
    writable.sort(key=lambda c: (not c["primary"], c["name"]))
    return {"today": today, "upcoming": upcoming, "errors": errors, "cals": writable}


# ───────────── 구글 태스크 ─────────────
def _local_day(stamp):
    """구글이 준 완료 시각(UTC)을 이곳 날짜로 바꾼다."""
    if not stamp:
        return ""
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(local_tz()).date().isoformat()
    except ValueError:
        return stamp[:10]



def _task_deadline(t):
    """구글 태스크의 마감기한(읽기 전용 필드)을 (날짜, 시간)으로 꺼낸다.

    앱에서 마감기한을 넣으면 {"date": {"year":…, "month":…, "day":…}} 로 내려온다.
    시간까지 실리는 형태({"dateTime": "…"})가 오면 그쪽도 받아 둔다.
    """
    d = t.get("deadline")
    if not isinstance(d, dict):
        return "", ""
    dt = d.get("dateTime")
    if isinstance(dt, str) and dt:
        local = _to_local(dt)
        return local[:10], local[11:16]
    part = d.get("date")
    if isinstance(part, dict) and part.get("year"):
        try:
            return date(int(part["year"]), int(part["month"]), int(part["day"])).isoformat(), ""
        except (ValueError, KeyError, TypeError):
            return "", ""
    if isinstance(part, str) and part:
        return part[:10], ""
    return "", ""


def _to_local(stamp):
    """RFC3339 문자열을 이 기기 시간대의 'YYYY-MM-DDTHH:MM' 으로."""
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(local_tz()).isoformat()
    except ValueError:
        return stamp


def collect_tasks(g, day):
    tz = local_tz()
    since = datetime.combine(day, dtime.min, tz).isoformat()
    lists = g.tasklists()

    def fetch(tl):
        open_ = g.tasks_open(tl["id"])
        done = [t for t in g.tasks_done_since(tl["id"], since) if t.get("status") == "completed"]
        return tl, open_ + done

    rows = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for tl, items in ex.map(fetch, lists):
            for t in items:
                if t.get("deleted") or not (t.get("title") or "").strip():
                    continue
                # 기한. 구글은 날짜만 주고 시간은 T00:00:00.000Z 로 깎아 보낸다.
                # 혹시 시간이 실려 오면(앞으로 바뀔 경우) 그때는 기기 시간대로 바꿔 쓴다.
                raw_due = t.get("due") or ""
                due, due_time = raw_due[:10], ""
                if raw_due and not raw_due.endswith("T00:00:00.000Z"):
                    local = _to_local(raw_due)
                    due, due_time = local[:10], local[11:16]
                deadline, deadline_time = _task_deadline(t)
                rows.append({
                    "id": t["id"], "list": tl["id"], "listTitle": tl.get("title", ""),
                    "title": t["title"].strip(), "notes": (t.get("notes") or "")[:300],
                    "due": due, "dueTime": due_time,
                    "deadline": deadline, "deadlineTime": deadline_time,
                    "done": t.get("status") == "completed",
                    "completed": _local_day(t.get("completed")),
                    "sub": bool(t.get("parent")), "link": t.get("webViewLink", ""),
                    "pos": t.get("position", ""),
                })
    d = day.isoformat()
    def hhmm(r):  # 시간은 구글이 준 값이 있으면 그것을, 없으면 제목의 "(14:00)" 표기를 쓴다
        if r["dueTime"]:
            return r["dueTime"].replace(":", "")
        t = r["title"]
        m = (re.search(r"\((\d{1,2}):(\d{2})\)$", t)       # 제목 (14:00)
             or re.search(r"\s(\d{1,2}):(\d{2})$", t)            # 제목 14:00
             or re.match(r"(\d{1,2}):(\d{2})\s", t))             # 14:00 제목 (예전 표기)
        return m.group(1).zfill(2) + m.group(2) if m else "9999"
    def key(r):
        return (r["due"] or "9999", hhmm(r), r["listTitle"], r["pos"])
    def key_nodate(r):  # 기한이 없으면 마감기한이 가까운 것부터
        return (r["deadline"] or "9999", hhmm(r), r["listTitle"], r["pos"])
    out = {
        "today": sorted([r for r in rows if r["due"] == d], key=key),
        "overdue": sorted([r for r in rows if r["due"] and r["due"] < d], key=key),
        "upcoming": sorted([r for r in rows if r["due"] > d], key=key),
        "nodate": sorted([r for r in rows if not r["due"]], key=key_nodate),
        "lists": [{"id": tl["id"], "title": tl.get("title", "")} for tl in lists],
    }
    return out


# ───────────── 볼트 목록 노트(연락할 사람, 메모 등) ─────────────
_ITEM = re.compile(r"^(\s*)- \[( |x|X)\] (.*)$")
_STAMP = re.compile(r"\s*%%(\d{4}-\d{2}-\d{2})%%\s*$")
# 어디서 온 항목인지 적어 두는 자리다. 옵시디언에서는 %% %% 안이라 보이지 않는다.
# 대응 초안을 쓸 때 원래 메일을 도로 찾는 데 쓴다. 모양은 mail:메일함:UID:메시지아이디.
_SRC = re.compile(r"\s*%%src:([^%]*)%%")


def list_read(vault, spec):
    path = os.path.join(vault, spec["file"])
    items = []
    for i, line in enumerate(read_text(path).splitlines()):
        m = _ITEM.match(line)
        if not m:
            continue
        raw = m.group(3)
        sm = _STAMP.search(raw)
        cm = _SRC.search(raw)
        items.append({"line": i, "raw": raw,
                      "text": _SRC.sub("", _STAMP.sub("", raw)).strip(),
                      "added": sm.group(1) if sm else "", "done": m.group(2) != " ",
                      "src": cm.group(1) if cm else ""})
    return {"id": spec["id"], "title": spec["title"], "file": spec["file"],
            "exists": os.path.isfile(path), "items": items}


def _touch_updated(text):
    """프런트매터의 updated 날짜를 오늘로 바꾼다(있을 때만)."""
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end < 0:
        return text
    head = re.sub(r"(?m)^updated:.*$", "updated: " + date.today().isoformat(), text[:end], count=1)
    return head + text[end:]


def _write(path, text, newline):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\r\n", "\n").replace("\n", newline))


def _newline_of(path):
    try:
        with open(path, "rb") as f:
            return "\r\n" if b"\r\n" in f.read(4096) else "\n"
    except OSError:
        return "\n"


def list_add(vault, spec, text, src=""):
    """항목 한 줄을 넣는다. src 를 주면 출처를 숨은 주석으로 함께 적는다."""
    text = " ".join(text.split())
    if not text:
        raise ValueError("내용이 비어 있다.")
    path = os.path.join(vault, spec["file"])
    today = date.today().isoformat()
    # 주석 구분자와 겹치는 % 는 뺀다. 남겨 두면 주석이 엉뚱한 데서 끊긴다.
    src = " ".join(str(src or "").replace("%", "").split())
    line = f"- [ ] {text}{(' %%src:' + src + '%%') if src else ''} %%{today}%%"
    if not os.path.isfile(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        title = os.path.splitext(os.path.basename(path))[0]
        # cssclasses: dashboard 는 볼트 스니펫이 취소선과 날짜 주석 숨김을 거는 표시다.
        body = (f"---\ntitle: {title}\ntype: reference\nric: none\nstatus: active\n"
                f"cssclasses:\n  - dashboard\n"
                f"tags:\n  - system\n  - schedule\ncreated: {today}\nupdated: {today}\nrelated: []\n---\n\n"
                f"# {spec['title']}\n\n"
                "일정 대시보드가 읽고 쓰는 목록이다. 옵시디언에서 직접 고쳐도 된다.\n\n"
                f"{line}\n")
        _write(path, body, "\n")
        return
    nl = _newline_of(path)
    cur = read_text(path)
    if not cur.endswith("\n"):
        cur += "\n"
    _write(path, _touch_updated(cur + line + "\n"), nl)


def _locate(lines, line_no, raw):
    """줄 번호와 원문이 함께 맞는 줄을 찾는다.

    옵시디언에서 위쪽 줄을 지우면 번호가 밀린다. 그때는 같은 원문이 딱 하나일 때만
    그 줄로 본다. 여럿이면 어느 것인지 알 수 없으니 손대지 않는다.
    """
    if 0 <= line_no < len(lines):
        m = _ITEM.match(lines[line_no].rstrip("\r"))
        if m and m.group(3) == raw:
            return line_no
    hits = [i for i, l in enumerate(lines)
            if (mm := _ITEM.match(l.rstrip("\r"))) and mm.group(3) == raw]
    if len(hits) != 1:
        raise ValueError("노트가 그사이 바뀌었다. 화면을 갱신한 뒤 다시 시도한다.")
    return hits[0]


def _edit_line(vault, spec, line_no, raw, make):
    """항목 한 줄을 찾아 make(m) 가 돌려준 값으로 바꾼다. None 이면 그 줄을 지운다."""
    path = os.path.join(vault, spec["file"])
    nl = _newline_of(path)
    lines = read_text(path).split("\n")
    idx = _locate(lines, line_no, raw)
    new = make(_ITEM.match(lines[idx].rstrip("\r")))
    if new is None:
        del lines[idx]
    else:
        lines[idx] = new
    _write(path, _touch_updated("\n".join(lines)), nl)


def list_toggle(vault, spec, line_no, raw, done):
    """줄 번호와 원문이 함께 맞을 때만 그 줄의 체크 상태를 바꾼다."""
    _edit_line(vault, spec, line_no, raw,
               lambda m: f"{m.group(1)}- [{'x' if done else ' '}] {m.group(3)}")


def list_update(vault, spec, line_no, raw, text):
    """항목의 글만 바꾼다. 체크 상태와 넣은 날짜는 그대로 둔다."""
    text = " ".join(text.split())
    if not text:
        raise ValueError("내용이 비어 있다.")

    def make(m):
        # 출처와 넣은 날짜는 글과 함께 지워지면 안 된다. 떼어 두었다가 도로 붙인다.
        sm = _STAMP.search(m.group(3))
        cm = _SRC.search(m.group(3))
        return (f"{m.group(1)}- [{m.group(2)}] {text}"
                f"{cm.group(0) if cm else ''}{sm.group(0) if sm else ''}")

    _edit_line(vault, spec, line_no, raw, make)


def list_delete(vault, spec, line_no, raw):
    """항목 줄을 노트에서 지운다."""
    _edit_line(vault, spec, line_no, raw, lambda m: None)


# ───────────── 연구 과제 ─────────────
# ───────────── 노트 만들기 ─────────────
# 대응 창에서 쓴 글을 볼트에 노트 한 장으로 남긴다. 있는 노트는 건드리지 않는다.

# 노트를 넣을 데가 아닌 폴더. 시스템, 첨부, 조테로, 서식은 빼고 보여 준다.
_NO_NOTE_DIRS = {"00. System", "04. Assets", "05. Zotero", "06. Templates", "Tags"}
# 윈도 파일 이름에 못 쓰는 글자. 대괄호는 옵시디언 링크와 겹쳐 따로 바꾼다.
_BAD_NAME = re.compile(r'[\\/:*?"<>|]')
_DATED = re.compile(r"\(\d{4}-\d{2}-\d{2}\)$")


def note_folders(vault, depth=3):
    """노트를 넣을 만한 폴더를 훑는다. 볼트 뿌리부터 depth 단계까지다."""
    out = []
    root = os.path.abspath(vault)

    def walk(here, rel, level):
        try:
            entries = sorted(os.scandir(here), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if not e.is_dir() or e.name.startswith("."):
                continue
            sub = (rel + "/" + e.name) if rel else e.name
            if sub in _NO_NOTE_DIRS or e.name in _NO_NOTE_DIRS:
                continue
            out.append(sub)
            if level < depth:
                walk(e.path, sub, level + 1)

    walk(root, "", 1)
    return out


def note_name(title):
    """제목을 파일 이름으로 바꾼다. 날짜가 안 붙어 있으면 오늘 날짜를 붙인다."""
    t = unicodedata.normalize("NFC", " ".join(str(title).split()))
    # 대괄호는 옵시디언에서 링크로 읽히므로 둥근 괄호로 바꾼다
    t = t.replace("[", "(").replace("]", ")")
    t = _BAD_NAME.sub(" ", t).strip(" .")
    t = " ".join(t.split())
    if not t:
        raise ValueError("노트 제목이 비어 있다.")
    if not _DATED.search(t):
        t += "(" + date.today().isoformat() + ")"
    return t[:120]


def note_create(vault, folder, title, body, source=""):
    """볼트에 노트 한 장을 새로 만든다. 같은 이름이 있으면 덮지 않고 멈춘다."""
    root = os.path.abspath(vault)
    parts = [p for p in str(folder or "").replace("\\", "/").split("/") if p]
    # 거슬러 올라가는 경로는 조용히 고쳐 쓰지 않고 거절한다. 어디에 쓰는지가 분명해야 한다
    if any(p == ".." for p in parts) or os.path.isabs(str(folder or "")):
        raise ValueError("볼트 밖에는 쓰지 않는다.")
    rel = "/".join(parts)
    base = os.path.abspath(os.path.join(root, rel))
    if os.path.commonpath([root, base]) != root:
        raise ValueError("볼트 밖에는 쓰지 않는다.")
    body = str(body or "").strip()
    if not body:
        raise ValueError("노트에 담을 글이 없다.")
    name = note_name(title)
    path = os.path.join(base, name + ".md")
    if os.path.exists(path):
        raise ValueError("같은 이름의 노트가 이미 있다: " + name)
    today = date.today().isoformat()
    head = (f"---\ntitle: {name}\ntype: reference\nric: none\nstatus:\n"
            f"tags:\n  - dashboard\ncreated: {today}\nupdated: {today}\nrelated: []\n---\n\n"
            f"# {name}\n\n")
    tail = ("\n\n---\n\n" + source.strip() + "\n") if str(source).strip() else "\n"
    os.makedirs(base, exist_ok=True)
    _write(path, head + body + tail, "\n")
    return {"name": name, "path": (rel + "/" if rel else "") + name + ".md"}


_DOC_EXTS = {"md", "docx", "hwp", "hwpx", "pptx", "xlsx", "pdf"}


def _walk(root, skip_dirs=()):
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if e.path not in skip_dirs:
                            stack.append(e.path)
                    else:
                        yield e
        except OSError:
            continue


def collect_projects(vault, projects_dir):
    root = os.path.join(vault, projects_dir)
    now = datetime.now()
    out = []
    try:
        dirs = [e for e in os.scandir(root) if e.is_dir() and not e.name.startswith(".")]
    except OSError:
        return out
    for d in dirs:
        latest, latest_m, week, total = None, 0, 0, 0
        for e in _walk(d.path):
            if e.name.rsplit(".", 1)[-1].lower() not in _DOC_EXTS or e.name.startswith("_"):
                continue
            try:
                m = e.stat().st_mtime
            except OSError:
                continue
            total += 1
            if (now - datetime.fromtimestamp(m)).days < 7:
                week += 1
            if m > latest_m:
                latest, latest_m = e, m
        row = {"name": d.name, "total": total, "week": week, "latest": "", "latestPath": "",
               "latestDate": "", "days": None}
        if latest:
            lm = datetime.fromtimestamp(latest_m)
            row.update(latest=latest.name, latestPath=os.path.relpath(latest.path, vault).replace("\\", "/"),
                       latestDate=lm.date().isoformat(), days=(now.date() - lm.date()).days)
        out.append(row)
    out.sort(key=lambda r: (r["days"] is None, r["days"] if r["days"] is not None else 0, r["name"]))
    return out


# ───────────── 그날의 산출물 ─────────────
def collect_outputs(vault, day, exclude_dirs, exts, limit=30):
    skip = {os.path.normpath(os.path.join(vault, x)) for x in exclude_dirs}
    exts = {x.lower() for x in exts}
    rows = []
    for e in _walk(vault, skip):
        if e.name.rsplit(".", 1)[-1].lower() not in exts:
            continue
        if re.search(r" \d\.\w+$", e.name):  # iCloud 충돌 사본
            continue
        try:
            m = datetime.fromtimestamp(e.stat().st_mtime)
        except OSError:
            continue
        if m.date() != day:
            continue
        rel = os.path.relpath(e.path, vault).replace("\\", "/")
        rows.append({"name": e.name, "path": rel, "folder": os.path.dirname(rel), "time": m.strftime("%H:%M")})
    rows.sort(key=lambda r: r["time"], reverse=True)
    return {"items": rows[:limit], "total": len(rows)}


# ───────────── 문헌 파이프라인, 자동화 상태 ─────────────
def _last_entry(text):
    ents = re.findall(r"^- (\d{4}-\d{2}-\d{2})(?: \d{2}:\d{2})? · (.+)$", text, re.M)
    return ents[-1] if ents else None


def _ago(d):
    try:
        n = (date.today() - date.fromisoformat(d)).days
    except ValueError:
        return d
    return "오늘" if n == 0 else "어제" if n == 1 else f"{n}일 전"


def collect_automation(vault):
    sysd = os.path.join(vault, "00. System")
    today = date.today().isoformat()
    rows = []

    t = read_text(os.path.join(sysd, "_상태 - 문헌요약 실행기록.md"))
    m = re.search(rf"^- {today} · (\S+)", t, re.M)
    if m:
        rows.append({"name": "문헌요약(Zotero)", "state": "ok", "text": f"오늘 완료, {m.group(1)}"})
    else:
        last = _last_entry(t)
        rows.append({"name": "문헌요약(Zotero)", "state": "warn",
                     "text": "오늘 실행 기록 없음" + (f" (마지막 {_ago(last[0])})" if last else "")})

    state = os.path.join(vault, "01. Reference Notes", "Notion", ".notion_state.json")
    if os.path.exists(state):
        mt = datetime.fromtimestamp(os.path.getmtime(state))
        ok = mt.date() == date.today()
        rows.append({"name": "노션 반입", "state": "ok" if ok else "idle",
                     "text": f"상태 갱신 {mt:%H:%M}" if ok else f"마지막 갱신 {_ago(mt.date().isoformat())}"})

    for name, fn, stale in (("B아카이브 색인(주간)", "_상태 - B아카이브색인 실행기록.md", 8),
                            ("네이버 블로그 반입", "_상태 - 네이버블로그 반입기록.md", 8),
                            ("볼트 백업(반월)", "_상태 - 볼트백업 실행기록.md", 17)):
        last = _last_entry(read_text(os.path.join(sysd, fn)))
        if not last:
            continue
        d, desc = last
        short = re.split(r"\s*\(", desc, maxsplit=1)[0].strip()
        short = short if len(short) <= 70 else short[:70] + "…"
        try:
            age = (date.today() - date.fromisoformat(d)).days
        except ValueError:
            age = 0
        state_ = "warn" if ("실패" in desc.split("(")[0] or age > stale) else "ok" if age == 0 else "idle"
        rows.append({"name": name, "state": state_, "text": f"{_ago(d)}, {short}"})

    if sys.platform == "win32":
        try:
            out = subprocess.run(["schtasks", "/query", "/tn", "통합검색_색인갱신", "/fo", "LIST", "/v"],
                                 capture_output=True, timeout=15,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if out.returncode == 0:
                text = out.stdout.decode("cp949", errors="ignore")
                run = re.search(r"(?:마지막 실행 시간|Last Run Time):\s*(.+)", text)
                res = re.search(r"(?:마지막 결과|Last Result):\s*(\S+)", text)
                ok = bool(res) and res.group(1) in ("0", "0x0")
                rows.append({"name": "전문검색 색인(매시)", "state": "ok" if ok else "warn",
                             "text": f"최근 {run.group(1).strip() if run else '?'}, 결과 {res.group(1) if res else '?'}"})
        except Exception:  # noqa: BLE001
            pass
    return rows


def collect_pipeline(vault):
    rows = []
    t = read_text(os.path.join(vault, "05. Zotero", "NotebookLM", "_NotebookLM 대기열.md"))
    m = re.search(r"신규\s*(\d+)편.*?미처리\s*(\d+)편.*?기준일\s*([0-9-]+)", t, re.S)
    if m:
        new, backlog, base = m.groups()
        rows.append({"name": "NotebookLM 대기열", "state": "warn" if int(backlog) else "ok",
                     "text": f"신규 {new}편, 미처리 {backlog}편 (기준일 {base}, 수동 처리 대상)",
                     "path": "05. Zotero/NotebookLM/_NotebookLM 대기열.md"})
    # 최근 7일 안에 들어온 문헌노트 수
    cnt, latest = 0, []
    ref = os.path.join(vault, "05. Zotero")
    now = datetime.now()
    for e in _walk(ref):
        if not e.name.endswith(".md") or e.name.startswith("_"):
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        born = datetime.fromtimestamp(st.st_ctime)
        if born.year > 2000 and (now - born).days < 7:
            cnt += 1
            latest.append((born, e))
    if cnt:
        latest.sort(key=lambda x: x[0], reverse=True)
        rows.append({"name": "최근 7일 새 문헌노트", "state": "idle", "text": f"{cnt}건",
                     "notes": [{"name": e.name[:-3], "path": os.path.relpath(e.path, vault).replace("\\", "/"),
                                "date": b.strftime("%m-%d")} for b, e in latest[:8]]})
    return rows


# ───────────── 전체 조립 ─────────────
def collect(cfg, vault, g, day):
    data = {
        "date": day.isoformat(), "weekday": WD[day.weekday()], "today": date.today().isoformat(),
        "generated": datetime.now().strftime("%H:%M:%S"),
        "vaultName": cfg.get("obsidian_vault_name", "MyVault"),
        "google": {"connected": g.connected(), "error": "",
                   "canEditEvents": CAL_EVENTS in g.scopes()},
        "events": {"today": [], "upcoming": [], "errors": [], "cals": []},
        "tasks": {"today": [], "overdue": [], "upcoming": [], "nodate": [], "lists": []},
        "horizon": int(cfg.get("horizon_days", 14)),
    }
    if data["google"]["connected"]:
        try:
            with ThreadPoolExecutor(max_workers=2) as ex:
                fe = ex.submit(collect_calendar, g, day, data["horizon"], set(cfg.get("calendars_exclude", [])))
                ft = ex.submit(collect_tasks, g, day)
                data["events"] = fe.result()
                data["tasks"] = ft.result()
        except NotConnected as e:
            data["google"] = {"connected": False, "error": str(e), "canEditEvents": False}
        except GoogleError as e:
            data["google"]["error"] = str(e)
    data["alarm"] = cfg.get("alarm", {})
    # 빠른 실행. 실제 경로는 서버만 안다. 화면에는 이름과 아이콘만 준다.
    data["quick"] = [{"name": q.get("name", ""), "icon": q.get("icon", "")}
                     for q in my_quick(cfg)]
    data["lists"] = [list_read(vault, s) for s in cfg.get("lists", [])]
    data["projects"] = collect_projects(vault, cfg.get("projects_dir", "02. Projects"))
    data["outputs"] = collect_outputs(vault, day, cfg.get("outputs_exclude_dirs", []),
                                      cfg.get("outputs_exts", ["md"]))
    data["pipeline"] = collect_pipeline(vault)
    data["automation"] = collect_automation(vault)
    return data
