# -*- coding: utf-8 -*-
"""연락할 사람과 회신·전달 대기 목록에 넣을 만한 것을 골라 둔다.

원칙
- 고르기만 한다. 볼트 노트에 쓰는 것은 사용자가 "넣기"를 누를 때다. 노트를
  저절로 고치지 않으므로 아이클라우드 충돌본 걱정도 없다.
- 판단 근거는 이 컴퓨터가 이미 들고 있는 것뿐이다. 바깥에 묻지 않는다.
- 왜 떴는지 한 줄로 밝힌다. 근거를 모르면 지울지 말지도 정하지 못한다.
- 한 번 넘긴 것은 다시 올리지 않는다. 넘긴 기록은 일정대시보드 폴더에 둔다.
"""
import json
import os
import re
from datetime import date, timedelta

SKIP_FILE = "suggest_skip.json"
SKIP_DAYS = 180                 # 넘긴 기록을 이만큼 지나면 버린다
MAX_EACH = 8                    # 한 묶음에 이보다 많이 올리지 않는다

# 할 일 제목에 이 말이 있으면 사람을 찾아 연락할 일로 본다.
CONTACT_WORDS = ("연락", "전화", "통화", "문의", "만나", "뵙", "답장", "회신")
# 할 일 제목에 이 말이 있으면 회신하거나 넘겨야 할 일로 본다.
REPLY_WORDS = ("회신", "답장", "전달", "송부", "보내", "제출", "넘기")

# 사람 이름으로 보지 않을 보낸 사람. 단체 발송은 메일 쪽에서 이미 걸러지지만
# 사람 이름 자리에 기관이 들어오는 경우가 남는다.
NOT_PERSON = ("팀", "센터", "학회", "협회", "포럼", "뉴스", "레터", "운영", "관리자",
              "고객", "알림", "공지", "지원", "사무국", "커뮤니티", "구독",
              "team", "news", "noreply", "no-reply", "support", "info", "admin")
# 이름 뒤에 흔히 붙는 직함과 조사. 떼고 남는 것이 두 글자 이상일 때만 뗀다.
TITLES = ("교수님", "선생님", "박사님", "원장님", "과장님", "계장님", "팀장님", "조교님",
          "교수", "선생", "박사", "원장", "과장", "계장", "팀장", "조교", "대표", "소장",
          "실장", "국장", "님")
PARTICLES = ("에게서", "한테서", "에게", "한테", "께서", "께", "이랑", "랑", "하고", "와", "과")

# 직함으로 시작하는 낱말. '박사', '계장님께' 처럼 이름이 아닌 토막을 가려낸다.
_TITLE_TOKEN = re.compile(
    r"^(교수|선생|박사|원장|과장|계장|팀장|조교|대표|소장|실장|국장|조교수|부교수)(님)?")
# 사람 이름으로 받아들일 모양: 한글 두에서 네 글자, 또는 로마자 두 낱말.
_KO_NAME = re.compile(r"^[가-힣]{2,4}$")
_EN_NAME = re.compile(r"^[A-Z][a-z]+(?:[ -][A-Z][a-z]+)+$")


# ───────────── 넘긴 기록 ─────────────
def skip_path(here):
    return os.path.join(here, SKIP_FILE)


def load_skips(here):
    try:
        with open(skip_path(here), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def skip(here, key):
    """제안 하나를 넘긴 것으로 적어 둔다. 오래된 기록은 그때 함께 버린다."""
    key = str(key).strip()
    if not key:
        raise ValueError("넘길 제안을 찾지 못했다.")
    d = load_skips(here)
    cut = (date.today() - timedelta(days=SKIP_DAYS)).isoformat()
    d = {k: v for k, v in d.items() if isinstance(v, str) and v >= cut}
    d[key] = date.today().isoformat()
    tmp = skip_path(here) + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, skip_path(here))
    return len(d)


# ───────────── 이름 다듬기 ─────────────
def _strip_tail(name, words):
    """이름 뒤에 붙은 직함이나 조사를 뗀다. 떼고 나서 두 글자가 안 되면 그냥 둔다."""
    for w in words:
        if name.endswith(w) and len(name) - len(w) >= 2:
            return name[:-len(w)]
    return name


def _looks_like_name(n):
    """사람 이름으로 받아들일 모양인지. 기관명을 사람으로 보지 않으려는 것이다."""
    return bool(_KO_NAME.match(n) or _EN_NAME.match(n))


def person_name(raw):
    """보낸 사람 표시 이름에서 쓸 만한 사람 이름을 꺼낸다. 아니면 빈 문자열.

    이름처럼 생긴 것만 받는다. '기록과 사회', '아카디아 커뮤니티 포럼' 같은
    기관명이 연락할 사람으로 올라오면 목록이 금세 못 쓰게 된다.
    """
    n = " ".join(str(raw or "").split()).strip("\"'<> ")
    if not n or "@" in n or len(n) > 20:
        return ""
    if any(w in n.lower() for w in NOT_PERSON):
        return ""
    n = _strip_tail(_strip_tail(n, PARTICLES), TITLES).strip()
    return n if _looks_like_name(n) else ""


def name_before(title, word):
    """'민주에게 연락' 처럼 어떤 말 앞에 붙은 사람 이름을 꺼낸다.

    앞쪽을 낱말로 끊어 뒤에서부터 본다. '이순영 박사 전화하기' 처럼 직함이
    끼어 있으면 그 낱말을 건너뛰고 더 앞을 본다.

    조사나 직함이 붙어 있을 때만 이름으로 받는다. 맨 낱말까지 받으면
    'KRI 논문 연계 문의' 의 '연계' 가 사람이 되어 목록이 못 쓰게 된다.
    두 글자 한글 낱말은 이름과 보통명사를 가릴 길이 없기 때문이다.
    """
    i = title.find(word)
    if i <= 0:
        return ""
    toks = title[:i].split()
    had_title = False
    while toks and _TITLE_TOKEN.match(toks[-1]):
        toks.pop()
        had_title = True
    if not toks:
        return ""
    tok = toks[-1]
    n = _strip_tail(_strip_tail(tok, PARTICLES), TITLES).strip()
    if n == tok and not had_title:     # 아무것도 안 붙었다. 이름인지 알 길이 없다
        return ""
    return n if _looks_like_name(n) else ""


# ───────────── 제안 고르기 ─────────────
def _have(items):
    """목록에 이미 있는 글귀. 띄어쓰기를 지워 견주기 쉽게 만든다."""
    return {"".join(i.get("text", "").split()) for i in items}


def _seen(have, text):
    """이미 들어 있는 항목과 겹치는지. 한쪽이 다른 쪽을 품고 있으면 겹친 것으로 본다."""
    flat = "".join(text.split())
    if not flat:
        return True
    return any(flat in h or h in flat for h in have if h)


def mail_src(m):
    """메일 한 통을 나중에 도로 찾을 수 있는 표로 만든다. 모양은 mail:메일함:UID:메시지아이디."""
    box = str(m.get("box", ""))
    if not box:
        return ""
    return "mail:%s:%s:%s" % (box, str(m.get("uid", "")), str(m.get("msgid", "")))


def _put(out, seen, have, key, text, why, src=""):
    """제안 한 줄을 담는다. 같은 근거나 같은 글귀는 한 번만 담는다.

    같은 사람이 메일을 두 통 보냈으면 이름이 두 번 떠서는 안 된다.
    """
    text = " ".join(str(text).split())
    flat = "".join(text.split())
    if not text or key in seen or flat in seen or _seen(have, text):
        return
    seen.add(key)
    seen.add(flat)
    out.append({"key": key, "text": text, "why": why, "src": src})


def contacts(waiting, tasks, have):
    """연락할 사람 제안. 답장이 밀린 상대와, 연락하라고 적어 둔 할 일에서 뽑는다."""
    out, keys = [], set()
    for m in waiting:
        n = person_name(m.get("from"))
        if not n:
            continue
        days = m.get("days")
        why = "%s 메일에 %s 답장이 없다: %s" % (
            m.get("box", ""), ("%d일째" % days) if isinstance(days, int) else "아직",
            m.get("subject", ""))
        _put(out, keys, have, "mail:" + str(m.get("id", "")), n, why[:160], mail_src(m))
    for t in tasks:
        if t.get("done"):
            continue
        title = t.get("title", "")
        for w in CONTACT_WORDS:
            n = name_before(title, w)
            if n:
                _put(out, keys, have, "task:" + str(t.get("id", "")), n,
                     "할 일에 적혀 있다: " + title[:80])
                break
    return out[:MAX_EACH]


def replies(waiting, tasks, events, have):
    """회신·전달 대기 제안. 밀린 메일, 회신이 걸린 할 일, 답하지 않은 초대에서 뽑는다."""
    out, keys = [], set()
    for m in waiting:
        who = person_name(m.get("from")) or m.get("from") or m.get("addr", "")
        days = m.get("days")
        _put(out, keys, have, "mail:" + str(m.get("id", "")),
             "%s 메일 회신: %s" % (who, m.get("subject", "")),
             "%s, %s 답장이 없다" % (m.get("box", ""),
                                 ("%d일째" % days) if isinstance(days, int) else "아직"),
             mail_src(m))
    for t in tasks:
        if t.get("done"):
            continue
        title = t.get("title", "")
        if any(w in title for w in REPLY_WORDS):
            _put(out, keys, have, "task:" + str(t.get("id", "")), title,
                 "할 일에 회신이나 전달이 걸려 있다")
    for e in events:
        if not e.get("needsRsvp"):
            continue
        _put(out, keys, have, "event:" + str(e.get("id", "")),
             "%s 참석 회신" % e.get("title", ""),
             "%s 일정 초대에 아직 답하지 않았다" % (e.get("start", "") or "")[:10])
    return out[:MAX_EACH]


def build(here, data, waiting):
    """두 목록의 제안을 한꺼번에 만든다. 넘긴 것과 이미 들어 있는 것은 뺀다.

    data 는 /api/data 가 돌려주는 그대로이고, waiting 은 답장 밀린 메일이다.
    목록 노트가 없으면 그 묶음은 비워 돌려준다.
    """
    skips = load_skips(here)
    lists = {l.get("id"): l for l in data.get("lists", [])}
    T = data.get("tasks", {})
    tasks = list(T.get("today", [])) + list(T.get("overdue", [])) + \
        list(T.get("upcoming", [])) + list(T.get("nodate", []))
    E = data.get("events", {})
    events = list(E.get("today", [])) + list(E.get("upcoming", []))

    def one(key, fn):
        spec = lists.get(key)
        if not spec:
            return []
        rows = []
        for r in fn(_have(spec.get("items", []))):
            full = key + "/" + r["key"]       # 넘긴 기록은 목록까지 묶어 구분한다
            if full not in skips:
                rows.append(dict(r, key=full))
        return rows

    return {"contacts": one("contacts", lambda h: contacts(waiting, tasks, h)),
            "waiting": one("waiting", lambda h: replies(waiting, tasks, events, h))}
