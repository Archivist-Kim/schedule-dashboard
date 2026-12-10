# -*- coding: utf-8 -*-
"""연구 소식 수집: 모닝 브리핑이 보내 주는 [연구소식] 메일을 읽어
기록관리 소식과 해외 저널 소식 두 묶음으로 돌려준다.

원칙
- 메일은 읽기만 한다. 라벨을 건드리지 않으므로 읽음 표시가 바뀌지 않는다.
- 믿는 것은 본문 끝의 JSON 블록 하나다. 사람이 읽는 마크다운 부분은 해석하지 않는다.
- 한 번 읽은 것은 이 컴퓨터에 캐시한다. 메일을 못 읽는 날에도 마지막 것을 보여 준다.
- 링크는 메일 본문에 실제로 들어 있던 것만 쓴다. 주소를 짐작해 만들지 않는다.
"""
import base64
import json
import os
import re
from datetime import datetime

from google_api import GoogleError
from mail import GMAIL, gmail_can_read

SUBJECT = "[연구소식]"
LOOK_DAYS = 30                     # 이 안에서 가장 최근 한 통을 찾는다
MAX_ITEMS = 12                     # 한 섹션이 이보다 길면 자른다
MAX_TEXT = 600                     # 요약 한 건의 글자 수 상한
KEYS = ("records", "journals")
FIELDS = ("title", "orig", "source", "date", "url", "summary")
THREAD_LINK = "https://mail.google.com/mail/u/0/#inbox/"

_FENCE = re.compile(r"```[ \t]*(?:json)?[ \t]*\r?\n(.*?)```", re.S)
_HTTP = re.compile(r"^https?://", re.I)
_TAG = re.compile(r"<[^>]+>")


def _b64(s):
    """지메일은 본문을 urlsafe base64 로 준다. 패딩이 빠져 올 때가 있다."""
    s = str(s or "")
    pad = (-len(s)) % 4
    try:
        return base64.urlsafe_b64decode(s + ("=" * pad)).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return ""


def _plain(part):
    """본문 트리에서 평문을 꺼낸다. 없으면 html 에서 태그만 떼어 쓴다."""
    if not isinstance(part, dict):
        return ""
    mime = str(part.get("mimeType", ""))
    data = (part.get("body") or {}).get("data")
    if data and mime == "text/plain":
        return _b64(data)
    out = ""
    for p in part.get("parts") or []:
        out = _plain(p)
        if out:
            return out
    if data and mime == "text/html":
        return _TAG.sub("", _b64(data))
    return ""


def _block(text):
    """본문에서 JSON 블록을 꺼낸다. 여러 개면 마지막 것을 쓴다."""
    for raw in reversed(_FENCE.findall(text or "")):
        try:
            d = json.loads(raw.strip())
        except ValueError:
            continue
        if isinstance(d, dict) and any(k in d for k in KEYS):
            return d
    return None


def _clean(v):
    return " ".join(str(v or "").split())[:MAX_TEXT]


def _one(d):
    """항목 하나를 화면에 내보낼 모양으로 다듬는다. 제목이 없으면 버린다."""
    if not isinstance(d, dict):
        return None
    out = {k: _clean(d.get(k)) for k in FIELDS}
    if not out["title"]:
        return None
    if not _HTTP.match(out["url"]):      # 주소 같지 않으면 링크를 걸지 않는다
        out["url"] = ""
    if out["orig"] == out["title"]:
        out["orig"] = ""
    return out


def _items(d, key):
    raw = d.get(key)
    if not isinstance(raw, list):
        return []
    return [x for x in (_one(v) for v in raw[:MAX_ITEMS]) if x][:MAX_ITEMS]


def cache_file(store):
    return os.path.join(store, "research_news.json")


def _read_cache(store):
    try:
        with open(cache_file(store), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("date") else None


def _write_cache(store, d):
    try:
        os.makedirs(store, exist_ok=True)
        tmp = cache_file(store) + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cache_file(store))
    except OSError:
        pass                              # 캐시는 거들기만 한다. 실패해도 넘어간다


def _fallback(store, state, error=""):
    """메일을 못 읽었을 때 마지막으로 받은 것을 돌려준다."""
    old = _read_cache(store)
    if old:
        old = dict(old)
        old["state"] = "cached"
        old["error"] = error
        return old
    return {"state": state, "error": error, "date": "", "records": [], "journals": []}


def collect(g, store):
    """[연구소식] 메일 가장 최근 한 통을 읽어 두 섹션으로 돌려준다."""
    if not gmail_can_read(g):
        return _fallback(store, "off", "지메일 읽기 권한이 없다.")
    try:
        q = 'subject:"%s" newer_than:%dd' % (SUBJECT, LOOK_DAYS)
        found = g.api("GET", GMAIL + "/messages",
                      {"q": q, "maxResults": 1}).get("messages", [])
        if not found:
            return _fallback(store, "none",
                             "최근 %d일 안에 %s 메일이 없다." % (LOOK_DAYS, SUBJECT))
        msg = g.api("GET", GMAIL + "/messages/" + found[0]["id"], {"format": "full"})
    except GoogleError as e:
        return _fallback(store, "error", str(e)[:200])
    except Exception as e:  # noqa: BLE001  연결 끊김, 응답 깨짐 등
        return _fallback(store, "error", str(e)[:200])

    text = _plain(msg.get("payload") or {})
    block = _block(text)
    if not block:
        return _fallback(store, "error", "메일을 찾았지만 JSON 블록을 읽지 못했다.")

    hdr = {h.get("name", "").lower(): h.get("value", "")
           for h in ((msg.get("payload") or {}).get("headers") or [])}
    day = _clean(block.get("date"))
    if not re.fullmatch(r"20\d\d-\d\d-\d\d", day):
        m = re.search(r"20\d\d-\d\d-\d\d", hdr.get("subject", ""))
        day = m.group(0) if m else ""
    out = {"state": "ok", "error": "", "date": day,
           "link": THREAD_LINK + str(msg.get("threadId", "")),
           "fetched": datetime.now().strftime("%H:%M:%S"),
           "records": _items(block, "records"), "journals": _items(block, "journals")}
    if out["records"] or out["journals"]:
        _write_cache(store, out)
    return out
