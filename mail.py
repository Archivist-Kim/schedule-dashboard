# -*- coding: utf-8 -*-
"""메일 수집: A대학 웹메일(IMAP)과 지메일의 안 읽은 건수, 답장이 밀린 메일 후보.

원칙
- A대학 메일함은 항상 readonly 로 연다. 읽음 표시를 바꾸지 않는다.
- A대학 접속은 tools/univmail_mcp_server.py 의 연결 함수를 그대로 쓴다
  (자격 증명은 윈도우 자격 증명 관리자, 인증 실패 시 잠금 방지 대기 포함).
- 머리글만 본다. 본문은 사용자가 "대응"을 눌러 초안을 쓸 때만 한 통씩 읽는다.
  그때도 readonly 와 BODY.PEEK 으로 가져오므로 읽음 표시는 그대로다.
"""
import base64
import email
import imaplib
import importlib.util
import json
import os
import re
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from email import policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid, parseaddr, parsedate_to_datetime
from html import unescape

from google_api import GoogleError

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
# 휴지통까지만 되는 권한이다. 영구 삭제에는 더 넓은 권한이 필요한데 받지 않는다.
GMAIL_MODIFY = "https://www.googleapis.com/auth/gmail.modify"


def gmail_can_read(g):
    sc = g.scopes()
    return GMAIL_SCOPE in sc or GMAIL_MODIFY in sc


def gmail_can_trash(g):
    return GMAIL_MODIFY in g.scopes()


def gmail_can_draft(g):
    """초안 저장도 휴지통과 같은 권한으로 된다. 따로 더 받을 것이 없다."""
    return GMAIL_MODIFY in g.scopes()
_FIELDS = ("(BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES "
           "LIST-UNSUBSCRIBE PRECEDENCE AUTO-SUBMITTED)] FLAGS)")
_BULK_LOCAL = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|newsletter|mailer|notice|notification|"
                         r"webmaster|bounce|marketing|news|info|admin|alert|support|help|event)", re.I)
_RE_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|답장|회신|전달)\s*[:：]|\[(?:re|fw|fwd|답장|회신|전달)\])\s*", re.I)
_MSGID = re.compile(r"<[^<>\s]+>")


def _dec(v):
    if not v:
        return ""
    try:
        return str(make_header(decode_header(str(v))))
    except Exception:  # noqa: BLE001
        return str(v)


def norm_subject(s):
    s = _dec(s)
    while True:
        n = _RE_PREFIX.sub("", s, count=1)
        if n == s:
            break
        s = n
    return re.sub(r"\s+", " ", s).strip().lower()


def _when(raw):
    try:
        return parsedate_to_datetime(raw).astimezone()
    except Exception:  # noqa: BLE001
        return None


def _addrs(*vals):
    return {a.lower() for _, a in getaddresses([str(v) for v in vals if v]) if a}


def is_bulk(h, me):
    """머리글만으로 단체 발송, 자동 발송 메일을 가려낸다."""
    name, addr = parseaddr(h.get("from", ""))
    addr = addr.lower()
    if not addr or addr == me:
        return True
    if h.get("list_unsub") or (h.get("precedence", "").lower() in ("bulk", "list", "junk")):
        return True
    if h.get("auto") and h["auto"].lower() != "no":
        return True
    if _BULK_LOCAL.search(addr.split("@")[0]):
        return True
    if re.match(r"\s*[\[(]?(광고|ad)[\])]", h.get("subject", ""), re.I):
        return True
    if me and me not in _addrs(h.get("to"), h.get("cc")):  # 숨은 참조로 받은 단체 메일
        return True
    return False


def _row(box, h, link=""):
    d = h.get("when")
    name, addr = parseaddr(h.get("from", ""))
    return {"box": box, "id": h.get("message_id") or f"{box}:{h.get('uid', '')}",
            "from": name or addr, "addr": addr, "subject": h.get("subject") or "(제목 없음)",
            "date": d.strftime("%Y-%m-%d %H:%M") if d else "",
            "days": (date.today() - d.date()).days if d else None,
            "unread": not h.get("seen", True), "link": link,
            "msgid": (h.get("message_id") or "").strip(), "uid": h.get("uid", "")}


# ───────────── A대학 (IMAP) ─────────────
_univ_mod = None


def _univ(vault):
    global _univ_mod
    if _univ_mod is None:
        path = os.path.join(os.path.dirname(vault), "tools", "univmail_mcp_server.py")
        if not os.path.isfile(path):
            raise RuntimeError("tools/univmail_mcp_server.py 를 찾지 못했다.")
        spec = importlib.util.spec_from_file_location("univmail_mcp_server", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _univ_mod = mod
    return _univ_mod


def _imap_headers(P, M, uids):
    out = []
    for i in range(0, len(uids), 200):
        part = uids[i:i + 200]
        typ, data = M.uid("FETCH", ",".join(str(u) for u in part), _FIELDS)
        if typ != "OK" or not data:
            continue
        for meta, payload in P._fetch_records(data):
            m = re.search(r"UID (\d+)", meta)
            if not m:
                continue
            msg = email.message_from_bytes(payload, policy=policy.compat32)
            flags = re.search(r"FLAGS \(([^)]*)\)", meta)
            out.append({
                "uid": int(m.group(1)), "seen": "\\Seen" in (flags.group(1) if flags else ""),
                "from": _dec(msg.get("From")), "to": _dec(msg.get("To")), "cc": _dec(msg.get("Cc")),
                "subject": _dec(msg.get("Subject")), "when": _when(msg.get("Date")),
                "message_id": (msg.get("Message-ID") or "").strip(),
                "refs": _MSGID.findall((msg.get("In-Reply-To") or "") + " " + (msg.get("References") or "")),
                "list_unsub": msg.get("List-Unsubscribe") or "", "precedence": msg.get("Precedence") or "",
                "auto": msg.get("Auto-Submitted") or "",
            })
    return out


def pick_waiting(inbox, sent, me, min_days, max_days, box):
    """받은 메일 중 답장 흔적이 없는 것을 고른다. 보낸 메일의 In-Reply-To, References 가 1차 기준이고,
    없으면 같은 상대에게 같은 제목으로 그 뒤에 보낸 메일이 있는지를 본다."""
    replied_ids = {r for s in sent for r in s.get("refs", [])}
    replied_subj = {}
    for s in sent:
        for a in _addrs(s.get("to"), s.get("cc")):
            k = (a, norm_subject(s.get("subject")))
            if s.get("when") and (k not in replied_subj or s["when"] > replied_subj[k]):
                replied_subj[k] = s["when"]
    out = []
    for h in inbox:
        if not h.get("when") or is_bulk(h, me):
            continue
        age = (date.today() - h["when"].date()).days
        if age < min_days or age > max_days:
            continue
        if h.get("message_id") and h["message_id"] in replied_ids:
            continue
        k = (parseaddr(h["from"])[1].lower(), norm_subject(h["subject"]))
        if k in replied_subj and replied_subj[k] >= h["when"]:
            continue
        out.append(_row(box, h))
    return out


def _block_path(store):
    return os.path.join(store, "univ_auth_block.json")


def collect_univ(vault, min_days, max_days, store, force=False):
    P = _univ(vault)
    creds = P.get_credentials()
    if not creds or not creds[0]:
        return {"box": "A대학", "state": "error",
                "error": "저장된 A대학 메일 계정이 없다. tools 폴더의 univmail-setup.bat 으로 설정한다."}
    h = P._cred_hash(*creds)
    # 거부된 비밀번호로는 다시 두드리지 않는다(계정 잠금 방지). 비밀번호가 바뀌거나 직접 다시 시도할 때만 푼다.
    try:
        with open(_block_path(store), encoding="utf-8") as f:
            blk = json.load(f)
    except (OSError, ValueError):
        blk = {}
    if blk.get("h") == h and not force:
        return {"box": "A대학", "state": "blocked", "error": blk.get("msg", ""), "since": blk.get("d", "")}
    try:
        M, cfg = P.connect_imap()
    except Exception as e:  # noqa: BLE001
        if P._auth_looks_wrong(e):
            os.makedirs(store, exist_ok=True)
            with open(_block_path(store), "w", encoding="utf-8") as f:
                json.dump({"h": h, "msg": str(e)[:200], "d": date.today().isoformat()}, f, ensure_ascii=False)
            return {"box": "A대학", "state": "blocked", "error": str(e)[:200], "since": date.today().isoformat()}
        raise
    try:
        os.remove(_block_path(store))
    except OSError:
        pass
    me = (cfg.get("address") or "").lower()
    try:
        M.select("INBOX", readonly=True)
        unseen = len(P.search_uids(M, unread_only=True))
        inbox = _imap_headers(P, M, P.search_uids(M, since_days=max_days))
        M.select(P._quote(P.find_special(M, "sent")), readonly=True)
        sent = _imap_headers(P, M, P.search_uids(M, since_days=max_days + 1))
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass
    recent_unread = sorted((x for x in inbox if not x["seen"] and x["when"]),
                           key=lambda x: x["when"], reverse=True)
    return {"box": "A대학", "state": "ok", "unread": unseen,
            "unreadRecent": [_row("A대학", x) for x in recent_unread[:10]],
            "waiting": pick_waiting(inbox, sent, me, min_days, max_days, "A대학")}


# ───────────── 다음 메일 (IMAP) ─────────────
# 아이디와 비밀번호는 윈도우 자격 증명 관리자에 둔다. config.json 에는 넣지 않는다.
# 넣는 방법: python daum_setup.py
DAUM_TARGET = "ilgeong-daum"
DAUM_HOST, DAUM_PORT = "imap.daum.net", 993


def daum_credentials(vault):
    """저장해 둔 다음 메일 계정을 꺼낸다. 없으면 None."""
    P = _univ(vault)
    try:
        return P.cred_read(DAUM_TARGET)
    except Exception:  # noqa: BLE001  없거나 읽지 못함
        return None


def daum_connect(user, pw):
    ctx = ssl.create_default_context()
    M = imaplib.IMAP4_SSL(DAUM_HOST, DAUM_PORT, ssl_context=ctx)
    try:
        M.login(user, pw)
    except Exception:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass
        raise
    return M


def _daum_sent(P, M):
    """보낸 메일함을 연다. 이름이 달라 못 찾으면 None 을 돌려주고 그냥 넘어간다."""
    try:
        return P._quote(P.find_special(M, "sent"))
    except Exception:  # noqa: BLE001
        pass
    want = ("보낸편지함", "보낸 편지함", "보낸메일함", "보낸 메일함", "Sent", "Sent Messages")
    try:
        rows = P.list_folders(M)
    except Exception:  # noqa: BLE001
        return None
    for raw, disp, _flags in rows:
        if disp.strip() in want or raw.strip() in want:
            return P._quote(raw)
    return None


def collect_daum(vault, min_days, max_days, store, force=False):
    P = _univ(vault)          # IMAP 공용 도우미를 그대로 쓴다
    creds = daum_credentials(vault)
    if not creds or not creds[0]:
        return {"box": "다음", "state": "error",
                "error": "저장된 다음 메일 계정이 없다. daum_setup.py 를 한 번 실행한다."}
    user, pw = creds
    h = P._cred_hash(user, pw)
    # 거부된 비밀번호로 다시 두드리지 않는다(계정 잠금 방지).
    blk_path = os.path.join(store, "daum_auth_block.json")
    try:
        with open(blk_path, encoding="utf-8") as f:
            blk = json.load(f)
    except (OSError, ValueError):
        blk = {}
    if blk.get("h") == h and not force:
        return {"box": "다음", "state": "blocked", "error": blk.get("msg", ""), "since": blk.get("d", "")}
    try:
        M = daum_connect(user, pw)
    except Exception as e:  # noqa: BLE001
        if P._auth_looks_wrong(e) or "authentication" in str(e).lower():
            os.makedirs(store, exist_ok=True)
            with open(blk_path, "w", encoding="utf-8") as f:
                json.dump({"h": h, "msg": str(e)[:200], "d": date.today().isoformat()}, f, ensure_ascii=False)
            return {"box": "다음", "state": "blocked", "error": str(e)[:200], "since": date.today().isoformat()}
        raise
    try:
        os.remove(blk_path)
    except OSError:
        pass
    me = user.lower()
    if "@" not in me:
        me += "@daum.net"
    try:
        M.select("INBOX", readonly=True)
        unseen = len(P.search_uids(M, unread_only=True))
        inbox = _imap_headers(P, M, P.search_uids(M, since_days=max_days))
        box = _daum_sent(P, M)
        sent = []
        if box:
            M.select(box, readonly=True)
            sent = _imap_headers(P, M, P.search_uids(M, since_days=max_days + 1))
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass
    recent_unread = sorted((x for x in inbox if not x["seen"] and x["when"]),
                           key=lambda x: x["when"], reverse=True)
    return {"box": "다음", "state": "ok", "unread": unseen,
            "unreadRecent": [_row("다음", x) for x in recent_unread[:10]],
            "waiting": pick_waiting(inbox, sent, me, min_days, max_days, "다음")}


# ───────────── 지메일 (API) ─────────────
def _g_headers(msg):
    hd = {x["name"].lower(): x["value"] for x in msg.get("payload", {}).get("headers", [])}
    labels = msg.get("labelIds", [])
    when = None
    try:
        when = datetime.fromtimestamp(int(msg["internalDate"]) / 1000).astimezone()
    except (KeyError, ValueError):
        pass
    return {"uid": msg.get("id"), "seen": "UNREAD" not in labels, "sent": "SENT" in labels,
            "from": _dec(hd.get("from")), "to": _dec(hd.get("to")), "cc": _dec(hd.get("cc")),
            "subject": _dec(hd.get("subject")), "when": when,
            "message_id": (hd.get("message-id") or "").strip(),
            "list_unsub": hd.get("list-unsubscribe", ""), "precedence": hd.get("precedence", ""),
            "auto": hd.get("auto-submitted", "")}


_G_META = [("format", "metadata")] + [("metadataHeaders", h) for h in
                                      ("From", "To", "Cc", "Subject", "Message-ID", "List-Unsubscribe",
                                       "Precedence", "Auto-Submitted")]


def collect_gmail(g, min_days, max_days):
    if not g.connected():
        return {"box": "Gmail", "state": "noauth"}
    if not gmail_can_read(g):
        return {"box": "Gmail", "state": "noscope"}
    me = g.api("GET", GMAIL + "/profile").get("emailAddress", "").lower()
    unread = g.api("GET", GMAIL + "/labels/INBOX").get("threadsUnread", 0)
    skip = "-category:promotions -category:social -category:forums"
    ul = g.api("GET", GMAIL + "/messages", {"q": f"in:inbox is:unread newer_than:{max_days}d {skip}",
                                             "maxResults": 10}).get("messages", [])
    tl = g.api("GET", GMAIL + "/threads", {
        "q": f"in:inbox -from:me older_than:{min_days}d newer_than:{max_days}d {skip} -category:updates",
        "maxResults": 40}).get("threads", [])
    with ThreadPoolExecutor(max_workers=6) as ex:
        umsgs = list(ex.map(lambda m: g.api("GET", GMAIL + "/messages/" + m["id"], _G_META), ul))
        threads = list(ex.map(lambda t: g.api("GET", GMAIL + "/threads/" + t["id"], _G_META), tl))
    link = "https://mail.google.com/mail/u/0/#inbox/"
    unread_rows = [_row("Gmail", _g_headers(m), link + m.get("threadId", "")) for m in umsgs]
    waiting = []
    for th in threads:
        msgs = [_g_headers(m) for m in th.get("messages", [])]
        msgs = [m for m in msgs if m["when"]]
        if not msgs:
            continue
        last = max(msgs, key=lambda m: m["when"])
        if last["sent"] or parseaddr(last["from"])[1].lower() == me:
            continue  # 마지막 말을 내가 했다
        if is_bulk(last, me):
            continue
        age = (date.today() - last["when"].date()).days
        if age < min_days or age > max_days:
            continue
        waiting.append(_row("Gmail", last, link + th["id"]))
    return {"box": "Gmail", "state": "ok", "unread": unread, "unreadRecent": unread_rows,
            "waiting": waiting, "canTrash": gmail_can_trash(g)}


# ───────────── 넘긴 메일 기록 ─────────────
# ───────────── 휴지통으로 옮기기 ─────────────
# 영구 삭제는 하지 않는다. 메일함의 휴지통으로 옮기기만 한다.
TRASHABLE = ("A대학", "다음")


def _find_uid(M, msgid, uid):
    """메일 한 통의 UID 를 찾는다. 하나로 특정될 때만 돌려준다."""
    hits = []
    if msgid and not msgid.isascii():
        msgid = ""            # 메시지 번호는 원래 아스키다. 아니면 믿지 않는다
    if msgid:
        typ, data = M.uid("SEARCH", None, "HEADER", "Message-ID", msgid)
        if typ == "OK" and data and data[0]:
            hits = [int(x) for x in data[0].split()]
    if not hits and str(uid).isdigit():
        # 메시지 번호가 없는 메일은 UID 로 찾는다. 다만 그 UID 가 실제로 있는지
        # 확인해야 한다. 없는 UID 로 MOVE 하면 서버가 조용히 OK 를 주기 때문에,
        # 확인하지 않으면 옮기지도 않고 옮겼다고 말하게 된다.
        typ, data = M.uid("FETCH", str(uid), "(UID)")
        if typ == "OK" and data and data[0]:
            hits = [int(uid)]
    if len(hits) != 1:
        raise ValueError("그 메일을 찾지 못했다. 화면을 갱신한 뒤 다시 시도한다.")
    return str(hits[0])


def _imap_trash_one(P, M, msgid, uid):
    """한 통을 휴지통으로 옮긴다. 지울 대상이 하나로 특정될 때만 손댄다."""
    u = _find_uid(M, msgid, uid)
    trash = P._quote(P.find_special(M, "trash"))
    typ, _ = M.uid("MOVE", u, trash)          # 서버가 MOVE 를 알면 한 번에 끝난다
    if typ == "OK":
        return
    typ, _ = M.uid("COPY", u, trash)
    if typ != "OK":
        raise RuntimeError("휴지통으로 옮기지 못했다.")
    M.uid("STORE", u, "+FLAGS", "(\\Deleted)")
    M.expunge()                                # 받은 편지함에서만 지운다. 사본은 휴지통에 있다


def trash_mail(vault, g, box, msgid, uid):
    if box == "Gmail":
        if not gmail_can_trash(g):
            raise RuntimeError("지메일을 지울 권한이 없다. 화면의 \"지우기 권한 추가\"를 누른다.")
        if not str(uid).strip():
            raise ValueError("그 메일을 찾지 못했다. 화면을 갱신한 뒤 다시 시도한다.")
        g.api("POST", GMAIL + "/messages/" + str(uid).strip() + "/trash")
        return
    if box not in TRASHABLE:
        raise ValueError(box + " 메일함은 앱에서 지울 수 없다.")
    P = _univ(vault)
    if box == "다음":
        creds = daum_credentials(vault)
        if not creds or not creds[0]:
            raise RuntimeError("저장된 다음 메일 계정이 없다.")
        M = daum_connect(*creds)
    else:
        M, _cfg = P.connect_imap()
    try:
        M.select("INBOX", readonly=False)      # 쓰기로 연다. 본문은 읽지 않으니 읽음 표시는 그대로다
        _imap_trash_one(P, M, msgid, uid)
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def _imap_box_connect(vault, box, readonly=False):
    """A대학 또는 다음 메일함에 접속한다. readonly 면 읽음 표시를 바꾸지 않는다."""
    P = _univ(vault)
    if box == "다음":
        creds = daum_credentials(vault)
        if not creds or not creds[0]:
            raise RuntimeError("저장된 다음 메일 계정이 없다.")
        M = daum_connect(*creds)
    else:
        M, _cfg = P.connect_imap()
    M.select("INBOX", readonly=readonly)
    return P, M


def trash_many(vault, g, items):
    """여러 통을 한꺼번에 휴지통으로 옮긴다. 영구 삭제가 아니다.

    메일함마다 접속을 한 번만 연다. 한 통씩 지우면 IMAP 접속이 그만큼 열려
    느리고, 계정 잠금을 부르기도 한다.

    items 는 [{"id", "box", "msgid", "uid"}, …] 이다. 한 통이 실패해도 멈추지
    않고 나머지를 계속 옮긴다. 돌려주는 것은 통마다
    {"id", "ok", "error"} 한 줄씩이며, 보낸 순서를 지킨다.
    """
    out = {}
    groups = {}
    for it in items:
        groups.setdefault(str(it.get("box", "")), []).append(it)

    for box, rows in groups.items():
        if box == "Gmail":
            if not gmail_can_trash(g):
                for it in rows:
                    out[it["id"]] = "지메일을 지울 권한이 없다. 화면의 \"지우기 권한 추가\"를 누른다."
                continue
            for it in rows:
                uid = str(it.get("uid") or "").strip()
                try:
                    if not uid:
                        raise ValueError("그 메일을 찾지 못했다. 화면을 갱신한 뒤 다시 시도한다.")
                    g.api("POST", GMAIL + "/messages/" + uid + "/trash")
                    out[it["id"]] = ""
                except Exception as e:  # noqa: BLE001  한 통의 실패가 나머지를 막지 않는다
                    out[it["id"]] = str(e)[:200]
            continue

        if box not in TRASHABLE:
            for it in rows:
                out[it["id"]] = box + " 메일함은 앱에서 지울 수 없다."
            continue

        try:
            P, M = _imap_box_connect(vault, box)
        except Exception as e:  # noqa: BLE001  접속부터 막히면 그 메일함은 통째로 실패다
            for it in rows:
                out[it["id"]] = str(e)[:200]
            continue
        try:
            for it in rows:
                try:
                    _imap_trash_one(P, M, str(it.get("msgid") or ""), str(it.get("uid") or ""))
                    out[it["id"]] = ""
                except Exception as e:  # noqa: BLE001
                    out[it["id"]] = str(e)[:200]
        finally:
            try:
                M.logout()
            except Exception:  # noqa: BLE001
                pass

    return [{"id": it["id"], "ok": out.get(it["id"], "") == "",
             "error": out.get(it["id"], "")} for it in items]


# ───────────── 본문 읽기(대응 초안용) ─────────────
# 머리글만 보는 것이 이 모듈의 원칙이다. 여기만 예외인데, 사용자가 "대응"을 눌러
# 그 한 통의 답장을 쓰려 할 때만 부른다. 읽음 표시는 건드리지 않는다.

_DROP = re.compile(r"(?is)<(script|style|head)[^>]*>.*?</\1>")
_BREAK = re.compile(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>")
_TAGS = re.compile(r"(?s)<[^>]+>")


def _strip_html(s):
    """HTML 에서 글만 남긴다. 줄을 끊는 태그는 줄바꿈으로 바꾼다."""
    s = _DROP.sub(" ", s or "")
    s = _BREAK.sub("\n", s)
    return unescape(_TAGS.sub(" ", s))


def _tidy(s, limit):
    """공백을 정리하고 길면 자른다. 긴 메일을 통째로 모델에 보낼 까닭이 없다."""
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s[:limit] + ("\n…(뒷부분 줄임)" if len(s) > limit else "")


def _body_text(msg, limit):
    """평문을 먼저 찾고, 없으면 HTML 쪽에서 글만 추린다. 첨부는 건너뛴다."""
    plain = rich = ""
    for part in msg.walk():
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            body = part.get_content()
        except Exception:  # noqa: BLE001  인코딩이 깨진 메일도 버리지 않는다
            raw = part.get_payload(decode=True) or b""
            body = raw.decode(part.get_content_charset() or "utf-8", "replace")
        if ctype == "text/plain" and not plain:
            plain = body
        elif ctype == "text/html" and not rich:
            rich = body
    return _tidy(plain or _strip_html(rich), limit)


def _stamp(raw):
    """메일 머리글의 날짜를 사람이 읽는 꼴로. 못 읽으면 빈칸이다."""
    d = _when(raw)
    return d.strftime("%Y-%m-%d %H:%M") if d else ""


def read_body(vault, g, box, msgid, uid, limit=6000):
    """메일 한 통의 보낸 사람, 제목, 날짜, 본문을 읽는다.

    지메일은 raw 로 받아 같은 파서에 넣는다. IMAP 은 readonly 로 열고
    BODY.PEEK 으로 가져오므로 둘 다 읽음 표시가 바뀌지 않는다.
    """
    if box == "Gmail":
        if not gmail_can_read(g):
            raise RuntimeError("지메일을 읽을 권한이 없다.")
        mid = str(uid or "").strip()
        if not mid:
            raise ValueError("그 메일을 찾지 못했다.")
        m = g.api("GET", GMAIL + "/messages/" + mid + "?format=raw")
        blob = base64.urlsafe_b64decode(str(m.get("raw", "")) + "===")
        msg = email.message_from_bytes(blob, policy=policy.default)
    elif box in TRASHABLE:
        _P, M = _imap_box_connect(vault, box, readonly=True)
        try:
            u = _find_uid(M, str(msgid or ""), str(uid or ""))
            typ, data = M.uid("FETCH", u, "(BODY.PEEK[])")
            if typ != "OK" or not data or not data[0]:
                raise RuntimeError("본문을 가져오지 못했다.")
            msg = email.message_from_bytes(data[0][1], policy=policy.default)
        finally:
            try:
                M.logout()
            except Exception:  # noqa: BLE001
                pass
    else:
        raise ValueError(str(box) + " 메일함은 앱에서 본문을 읽지 않는다.")

    name, addr = parseaddr(msg.get("From", ""))
    return {"box": box, "from": _dec(name) or addr, "addr": addr,
            "to": _dec(msg.get("To", "")), "cc": _dec(msg.get("Cc", "")),
            "subject": _dec(msg.get("Subject", "")), "date": _stamp(msg.get("Date", "")),
            # 답장을 원래 글타래에 물리려면 이 둘이 있어야 한다
            "messageId": str(msg.get("Message-ID", "") or "").strip(),
            "references": str(msg.get("References", "") or "").strip(),
            "body": _body_text(msg, limit)}


# ───────────── 초안 저장 ─────────────
# 보내지 않는다. 임시 보관함에 넣어 둘 뿐이다. 보내는 것은 사람이 웹메일에서 한다.

def _build_msg(frm, to, cc, subject, body, in_reply_to="", references=""):
    """평문 메일 한 통을 짓는다. 한글이 들어가므로 utf-8 로 못 박는다."""
    msg = EmailMessage()
    if frm:
        msg["From"] = frm
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    domain = frm.split("@")[-1] if "@" in str(frm) else "localhost"
    msg["Message-ID"] = make_msgid(domain=domain)
    if in_reply_to:
        # 이 둘이 있어야 받는 쪽에서 원래 글타래에 붙는다
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = (references + " " + in_reply_to).strip() if references else in_reply_to
    msg.set_content(body, subtype="plain", charset="utf-8")
    return msg


def my_address(vault, g, box):
    """그 메일함에서 쓰는 내 주소. 모르면 빈칸이다."""
    try:
        if box == "Gmail":
            return str(g.api("GET", GMAIL + "/profile").get("emailAddress", ""))
        if box == "다음":
            u = (daum_credentials(vault) or ("",))[0] or ""
            return u if "@" in u else (u + "@daum.net" if u else "")
        M, cfg = _univ(vault).connect_imap()
        try:
            return str(cfg.get("address") or "")
        finally:
            try:
                M.logout()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001  주소를 몰라도 초안은 저장된다
        return ""


def draftable_boxes(vault, g):
    """지금 초안을 저장할 수 있는 메일함."""
    out = []
    if gmail_can_draft(g):
        out.append("Gmail")
    out.append("A대학")
    if daum_credentials(vault) and daum_credentials(vault)[0]:
        out.append("다음")
    return out


def save_draft(vault, g, box, to, cc, subject, body, in_reply_to="", references=""):
    """임시 보관함에 초안으로 넣는다. 보내지 않는다.

    A대학와 다음은 IMAP APPEND 로 임시 보관함에 넣고, 지메일은 초안 API 를 쓴다.
    어느 쪽이든 웹메일에서 열어 고치고 보내는 것은 사람이 한다.
    """
    to = " ".join(str(to or "").split())
    if not to:
        raise ValueError("받는 사람이 없다.")
    cc = " ".join(str(cc or "").split())
    subject = " ".join(str(subject or "").split()) or "(제목 없음)"
    body = str(body or "").strip()
    if not body:
        raise ValueError("본문이 비어 있다.")

    if box == "Gmail":
        if not gmail_can_draft(g):
            raise RuntimeError("지메일에 초안을 저장할 권한이 없다. "
                               "메일 확인 칸의 \"지우기 권한 추가\"를 누르면 같이 받는다.")
        frm = str(g.api("GET", GMAIL + "/profile").get("emailAddress", ""))
        msg = _build_msg(frm, to, cc, subject, body, in_reply_to, references)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip("=")
        d = g.api("POST", GMAIL + "/drafts", body={"message": {"raw": raw}})
        return {"box": box, "folder": "임시보관함", "to": to, "subject": subject,
                "id": str(d.get("id", ""))}

    if box not in TRASHABLE:
        raise ValueError(str(box) + " 메일함에는 초안을 저장할 수 없다.")

    P = _univ(vault)
    if box == "다음":
        creds = daum_credentials(vault)
        if not creds or not creds[0]:
            raise RuntimeError("저장된 다음 메일 계정이 없다.")
        M = daum_connect(*creds)
        frm = creds[0] if "@" in creds[0] else creds[0] + "@daum.net"
    else:
        M, cfg = P.connect_imap()
        frm = str(cfg.get("address") or "")
    try:
        folder = P.find_special(M, "drafts")
        msg = _build_msg(frm, to, cc, subject, body, in_reply_to, references)
        typ, resp = M.append(P._quote(folder), "(\\Seen \\Draft)",
                             imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        if typ != "OK":
            raise RuntimeError("임시 보관함에 저장하지 못했다: %s" % (resp,))
        # IMAP 폴더 이름은 UTF-7 로 적혀 있다. 그대로 두면 화면에 암호처럼 보인다.
        try:
            shown = P.utf7_decode(folder)
        except Exception:  # noqa: BLE001
            shown = folder
        return {"box": box, "folder": shown, "to": to, "subject": subject, "id": ""}
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def _dismiss_path(here):
    return os.path.join(here, "dismissed.json")


def load_dismissed(here):
    try:
        with open(_dismiss_path(here), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def dismiss(here, mid):
    d = load_dismissed(here)
    cut = (date.today() - timedelta(days=60)).isoformat()
    d = {k: v for k, v in d.items() if v >= cut}
    d[mid] = date.today().isoformat()
    tmp = _dismiss_path(here) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=0)
    os.replace(tmp, _dismiss_path(here))


# ───────────── 조립 ─────────────
def collect(cfg, vault, g, here, store, univ_retry=False):
    mc = cfg.get("mail", {})
    lo, hi = int(mc.get("reply_min_days", 2)), int(mc.get("reply_max_days", 14))

    def safe(box, fn):
        t0 = time.time()
        try:
            r = fn()
        except GoogleError as e:
            r = {"box": box, "state": "error", "error": str(e)}
        except Exception as e:  # noqa: BLE001  서버 점검, 인증 대기 등
            r = {"box": box, "state": "error", "error": str(e)[:300]}
        r["sec"] = round(time.time() - t0, 1)
        return r

    jobs = []
    if mc.get("univ", True):
        jobs.append(("A대학", lambda: collect_univ(vault, lo, hi, store, univ_retry)))
    if mc.get("gmail", True):
        jobs.append(("Gmail", lambda: collect_gmail(g, lo, hi)))
    if mc.get("daum", False):
        jobs.append(("다음", lambda: collect_daum(vault, lo, hi, store, univ_retry)))
    with ThreadPoolExecutor(max_workers=3) as ex:
        boxes = list(ex.map(lambda j: safe(*j), jobs))
    # 메일함마다 웹메일 주소를 붙인다. 지메일처럼 한 통씩 열 수는 없어도
    # 적어도 해당 메일함으로 바로 건너뛰게 한다.
    web = mc.get("webmail", {})
    for b in boxes:
        u = web.get(b.get("box", ""))
        if not u:
            continue
        b["url"] = u
        for r in b.get("unreadRecent", []) + b.get("waiting", []):
            if not r.get("link"):
                r["link"] = u
    for b in boxes:
        ok = b.get("box") in TRASHABLE or bool(b.get("canTrash"))
        for r in b.get("unreadRecent", []) + b.get("waiting", []):
            r["canTrash"] = ok
    gone = load_dismissed(here)
    waiting = [w for b in boxes for w in b.get("waiting", []) if w["id"] not in gone]
    waiting.sort(key=lambda w: w["date"])
    return {"generated": datetime.now().strftime("%H:%M:%S"), "minDays": lo, "maxDays": hi,
            "boxes": [{k: v for k, v in b.items() if k != "waiting"} for b in boxes],
            "waiting": waiting}
