# -*- coding: utf-8 -*-
"""하루 기록을 볼트의 일일노트에 남기고(스냅샷), 디스코드 보고용 일정 요약을 만든다.

일일노트 쓰기 원칙
- 노트가 없으면 표준 프런트매터로 새로 만든다.
- 노트가 있으면 %%DASH-START%% 와 %%DASH-END%% 사이만 바꾼다. 그 밖의 글(메모 등)은 건드리지 않는다.
- 같은 날을 여러 번 저장해도 블록 하나만 남는다.

명령줄:  python snapshot.py                오늘
         python snapshot.py --yesterday    어제
         python snapshot.py --date 2026-12-08
         python snapshot.py --brief        디스코드용 요약만 출력(쓰지 않음)
"""
import os
import re
import sys
from datetime import date, datetime, timedelta

import collect

START, END = "%%DASH-START%%", "%%DASH-END%%"
MEMO_HEAD = re.compile(r"(?m)^## .*메모.*$")
WD = "월화수목금토일"


def _ev_line(e):
    t = "종일" if e["allDay"] else e["time"] + (" ~ " + e["endTime"] if e["endTime"] else "")
    loc = f", {e['location']}" if e.get("location") else ""
    return f"{t} {e['title']} ({e['cal']}{loc})"


def _all_tasks(data):
    t = data["tasks"]
    return t["today"] + t["overdue"] + t["upcoming"] + t["nodate"]


def summarize(data):
    """화면 자료에서 그날의 기록에 쓸 것만 추린다."""
    day = data["date"]
    tasks = _all_tasks(data)
    return {
        "events": data["events"]["today"],
        "done": [r for r in tasks if r["done"] and r.get("completed") == day],
        "left": [r for r in data["tasks"]["today"] if not r["done"]],
        "overdue": [r for r in data["tasks"]["overdue"] if not r["done"]],
        "outputs": data["outputs"],
        "connected": data["google"]["connected"] and not data["google"]["error"],
    }


def build_block(data):
    s = summarize(data)
    out = [START, "## 📅 일정"]
    if not s["connected"]:
        out.append("- (구글 연결이 없어 일정과 할 일을 읽지 못했다)")
    else:
        out += [f"- {_ev_line(e)}" for e in s["events"]] or ["- (없음)"]
        out += ["", "## ✅ 할 일", "### 마친 일"]
        out += [f"- [x] {r['title']} ({r['listTitle']})" for r in s["done"]] or ["- (없음)"]
        out += ["", "### 남은 일"]
        out += [f"- [ ] {r['title']} ({r['listTitle']})" for r in s["left"]] or ["- (없음)"]
        if s["overdue"] and data["date"] >= data["today"]:  # 지난 날을 뒤늦게 기록할 때는 지금 기준의 밀린 일을 적지 않는다
            out += ["", f"### 밀린 일 {len(s['overdue'])}건"]
            out += [f"- [ ] {r['due']} {r['title']} ({r['listTitle']})" for r in s["overdue"]]
    o = s["outputs"]
    out += ["", "## 🗂 손댄 문서"]
    lines = []
    for it in o["items"]:
        name = it["name"]
        lines.append(f"- {it['time']} [[{name[:-3]}]]" if name.lower().endswith(".md") else f"- {it['time']} {name}")
    out += lines or ["- (없음)"]
    if o["total"] > len(o["items"]):
        out.append(f"- 그 밖에 {o['total'] - len(o['items'])}건")
    out += ["", f"대시보드 기록 {datetime.now():%Y-%m-%d %H:%M}", END]
    return "\n".join(out)


def note_path(cfg, vault, day):
    return os.path.join(vault, cfg.get("daily_notes_dir", "07. Area/Daily Notes"), day.isoformat() + ".md")


def has_block(cfg, vault, day):
    return START in collect.read_text(note_path(cfg, vault, day))


def write_note(cfg, vault, day, block):
    """(경로, 새로 만들었는지)를 돌려준다."""
    path = note_path(cfg, vault, day)
    d = day.isoformat()
    if not os.path.isfile(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        body = (f"---\ntitle: {d}\ntype: daily\nric: none\ntags: [daily]\ncssclasses: [daily]\n"
                f"created: {d}\nupdated: {date.today().isoformat()}\nrelated:\n---\n\n# {d}\n\n"
                f"{block}\n\n---\n\n## 📝 메모\n- \n")
        collect._write(path, body, "\n")
        return path, True
    nl = collect._newline_of(path)
    cur = collect.read_text(path).replace("\r\n", "\n")
    i, j = cur.find(START), cur.find(END)
    if i >= 0 and j > i:
        new = cur[:i] + block + cur[j + len(END):]
    else:
        m = MEMO_HEAD.search(cur)
        if m:
            head = cur[:m.start()].rstrip("\n")
            sep = "" if head.endswith("---") else "\n\n---"
            new = head + "\n\n" + block + sep + "\n\n" + cur[m.start():]
        else:
            new = cur.rstrip("\n") + "\n\n" + block + "\n"
    collect._write(path, collect._touch_updated(new), nl)
    return path, False


def take(cfg, vault, g, day):
    data = collect.collect(cfg, vault, g, day)
    path, created = write_note(cfg, vault, day, build_block(data))
    return {"path": os.path.relpath(path, vault).replace("\\", "/"), "created": created,
            "connected": data["google"]["connected"]}


# ───────────── 디스코드 보고용 요약 ─────────────
def build_brief(cfg, vault, g, day=None, limit=8):
    day = day or date.today()
    data = collect.collect(cfg, vault, g, day)
    if not data["google"]["connected"]:
        return "▫️ 오늘 일정: 이 기기에 대시보드 구글 연결이 없다"
    if data["google"]["error"]:
        return f"▫️ 오늘 일정: 읽지 못했다({data['google']['error'][:80]})"
    s = summarize(data)
    out = [f"🗓️ **오늘 일정** {len(s['events'])}건"]
    out += [f"> {_ev_line(e)}" for e in s["events"][:limit]]
    if len(s["events"]) > limit:
        out.append(f"> 그 밖에 {len(s['events']) - limit}건")
    out.append(f"✅ **오늘 할 일** {len(s['left'])}건" + (f", 밀린 일 {len(s['overdue'])}건" if s["overdue"] else ""))
    out += [f"> {r['title']}" for r in s["left"][:limit]]
    tomorrow = (day + timedelta(days=1)).isoformat()
    nxt = [e for e in data["events"]["upcoming"] if e["start"] == tomorrow]
    if nxt:
        out.append(f"-# 내일({WD[(day.weekday() + 1) % 7]}) 일정 {len(nxt)}건: " + ", ".join(e["title"] for e in nxt[:5]))
    return "\n".join(out)


def main(argv):
    import dashboard_server as s  # 설정, 볼트 위치, 구글 연결을 같이 쓴다
    if "--brief" in argv:
        print(build_brief(s.CONFIG, s.VAULT, s.G))
        return 0
    day = date.today()
    if "--yesterday" in argv:
        day -= timedelta(days=1)
    if "--date" in argv:
        day = date.fromisoformat(argv[argv.index("--date") + 1])
    r = take(s.CONFIG, s.VAULT, s.G, day)
    print(("새로 만들었다: " if r["created"] else "기록 블록을 갱신했다: ") + r["path"])
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main(sys.argv[1:]))
