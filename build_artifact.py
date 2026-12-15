# -*- coding: utf-8 -*-
"""index.html(원본 화면)에서 아티팩트 데스크톱 앱판 artifact/index.html 을 만든다.

원본은 로컬 서버에 fetch 로 묻는다. 아티팩트판은 그 자리에서 bridge.py 를 돌려
같은 서버에 같은 요청을 보낸다. 화면 코드는 건드리지 않고 통신 계층만 갈아 끼운다.

고칠 자리를 못 찾으면 바로 멈춘다(원본이 바뀌었다는 뜻이므로 조용히 넘어가면 안 된다).

    python build_artifact.py
"""
import datetime
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "index.html")
OUT_DIR = os.path.join(HERE, "artifact")
OUT = os.path.join(OUT_DIR, "index.html")

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
    PORT = int(json.load(f).get("port", 8766))

APP_DIR_JS = HERE.replace("\\", "\\\\")
STAMP = datetime.datetime.now().strftime("%m-%d %H:%M")

HEAD_EXTRA = '''<meta name="claude:search" content="구글 캘린더와 구글 태스크, 옵시디언 볼트, 메일을 한 화면에 모아 보는 하루 일정 대시보드. 오늘 일정과 할 일, 마감기한, 연락할 사람, 회신 대기, 앞으로 2주 일정, 손댄 문서를 보여 주고 할 일을 더하거나 체크한다. 설치한 데스크톱 앱 창에서 이 컴퓨터의 파이썬을 통해 자료를 읽는다. 일일 계획표, 하루 노트, 투두 보드와 비슷한 화면이다.">
<script type="application/json" id="claude-artifacts-manifest">{"permissions": ["full-access", "notifications", "menu-bar"]}</script>'''

PREAMBLE = '''
/* ─────────── 아티팩트판 전용: 로컬 파이썬을 거쳐 대시보드 서버와 주고받는다 ───────────
   원본 index.html 은 같은 출처의 서버에 fetch 로 묻는다. 이 페이지는 claude.ai 에서
   오므로 그 길이 막혀 있다. 대신 설치된 앱의 full-access 권한으로 bridge.py 를 돌려
   같은 요청을 중계한다. 아래 bridgeFetch 가 fetch 자리를 그대로 대신한다. */
const BUILD_STAMP = "%STAMP%";
const APP_DIR_BUILT = "%APP_DIR%";   /* 만든 컴퓨터의 폴더. 다른 컴퓨터에서는 아래에서 다시 찾는다 */
let APP_DIR = APP_DIR_BUILT;
const APP_PORT = %PORT%;
let DESKTOP = null, PY = "python";
/* 다리는 보통 구글 드라이브의 앱 폴더에 있다. 드라이브가 잠깐 끊기면 그 파일을
   부르지 못해 앱이 통째로 멈춘다. 서버가 이 컴퓨터에 받아 둔 사본을 뒤에 두고,
   앞의 것이 안 되면 사본으로 넘어간다. 서버가 이미 떠 있으면 사본만으로도 다 된다. */
const LOCAL_BRIDGE = "%LOCALAPPDATA%\\\\일정대시보드\\\\bridge.py";
let BRIDGE = null;   /* 지난번에 통한 다리. 다음부터 그것부터 부른다 */

async function execBridge(script, method, path, bodyText) {
  const cmd = PY + ' -X utf8 "' + script + '" ' + method + ' "' + path + '"';
  /* 사본을 부를 때 앱 폴더를 작업 폴더로 삼으면, 그 폴더가 없을 때 같이 넘어진다 */
  const cwd = script === LOCAL_BRIDGE ? "C:\\\\" : APP_DIR;
  const r = await DESKTOP.childProcess.exec(cmd, { cwd, timeout: 180000, input: bodyText || "" });
  const out = (r.stdout || "").replace(/^\\uFEFF/, "");
  const nl = out.indexOf("\\n");
  if (nl < 0) throw new Error(((r.stderr || "").trim() || "다리가 응답하지 않았다").slice(0, 300));
  const status = parseInt(out.slice(0, nl).trim(), 10) || 0;
  const body = out.slice(nl + 1).trim();
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => { try { return JSON.parse(body || "{}"); } catch (e) { return { error: body.slice(0, 300) }; } },
  };
}
async function runBridge(method, path, bodyText) {
  const all = [APP_DIR + "\\\\bridge.py", LOCAL_BRIDGE];
  const tries = BRIDGE ? [BRIDGE].concat(all.filter(x => x !== BRIDGE)) : all;
  let last = "";
  for (const script of tries) {
    try {
      const r = await execBridge(script, method, path, bodyText);
      BRIDGE = script;
      return r;
    } catch (e) {
      if (String(e.message).startsWith("EPERM"))
        throw new Error("파일과 명령 권한이 없다. 앱 메뉴의 권한에서 허용해야 한다.");
      last = e.message;
      BRIDGE = null;
    }
  }
  throw new Error("대시보드와 이어지지 않는다. 구글 드라이브가 끊겼는지 보고, 다시 붙은 뒤에 "
    + "창을 새로 고친다. (" + String(last).slice(0, 120) + ")");
}
function bridgeFetch(url, init) {
  return runBridge((init && init.method) || "GET", url, init && init.body);
}
/* 옵시디언과 브라우저는 샌드박스 안에서 못 연다. cmd 의 start 로 넘긴다. */
function shellOpen(uri) {
  return DESKTOP.childProcess.exec('start "" "' + uri + '"', { cwd: "C:\\\\", timeout: 15000 })
    .catch(e => toast("열지 못했다: " + e.message));
}
function openObsidian(file) {
  shellOpen("obsidian://open?vault=" + encodeURIComponent(S.data.vaultName) + "&file=" + encodeURIComponent(file));
}
function drawIcon() {
  const c = document.createElement("canvas");
  c.width = c.height = 256;
  const x = c.getContext("2d");
  x.fillStyle = "#e0492a"; x.beginPath(); x.roundRect(16, 28, 224, 200, 34); x.fill();
  x.fillStyle = "#fff";    x.beginPath(); x.roundRect(40, 76, 176, 128, 18); x.fill();
  x.fillStyle = "#e0492a";
  for (let r = 0; r < 2; r++) for (let col = 0; col < 4; col++) {
    x.beginPath(); x.roundRect(60 + col * 36, 100 + r * 40, 22, 22, 6); x.fill();
  }
  x.fillStyle = "#1d1c1a";
  x.beginPath(); x.roundRect(72, 16, 24, 48, 12); x.fill();
  x.beginPath(); x.roundRect(160, 16, 24, 48, 12); x.fill();
  return c.toDataURL("image/png");
}
function screenMsg(html) {
  document.body.innerHTML = '<div style="max-width:620px;margin:14vh auto;padding:0 24px;'
    + 'font:15px/1.7 Pretendard,\\'Malgun Gothic\\',system-ui,sans-serif;color:var(--text)">' + html + '</div>';
}
/* 앱 창은 브라우저가 아니다. 바깥 주소를 그대로 열면 화면이 통째로 넘어간다.
   메일 바로가기와 구글 로그인은 기본 브라우저로 내보낸다. */
document.addEventListener("click", e => {
  const a = e.target.closest && e.target.closest("a[href]");
  if (!a) return;
  const href = a.getAttribute("href") || "";
  if (!/^https?:/i.test(href)) return;
  e.preventDefault();
  e.stopPropagation();
  shellOpen(href);
}, true);

/* 이 컴퓨터에서 일정대시보드 폴더가 어디인지 찾는다.
   구글 드라이브의 드라이브 문자와 폴더 이름이 기기마다 다를 수 있어 몇 군데를 훑는다.
   찾은 자리는 기억해 두고 다음부터 바로 쓴다. */
function appDirCandidates() {
  const tail = APP_DIR_BUILT.replace(/^[A-Za-z]:/, "");
  const tails = [tail];
  const en = tail.replace("내 드라이브", "My Drive");
  if (en !== tail) tails.push(en);
  const out = [Prefs.get("appDir"), APP_DIR_BUILT];
  "GHIJKLDEF".split("").forEach(d => tails.forEach(t => out.push(d + ":" + t)));
  /* 맨 뒤에 둔다. 본체가 있으면 본체를 쓰고, 없을 때만 사본으로 연다 */
  out.push("%LOCALAPPDATA%\\\\일정대시보드");
  return out.filter((v, i, a) => v && a.indexOf(v) === i);
}
async function resolveAppDir() {
  const cands = appDirCandidates();
  /* 한글이 섞인 경로를 되받으면 글자가 깨질 수 있어 번호만 돌려받는다. */
  const probe = cands.map((d, i) => 'if exist "' + d + '\\\\bridge.py" echo #' + i).join(" & ");
  let r;
  try {
    r = await DESKTOP.childProcess.exec(probe, { cwd: "C:\\\\", timeout: 30000 });
  } catch (e) {
    if (String(e.message).startsWith("EPERM")) throw e;
    return null;
  }
  const m = (r.stdout || "").match(/#([0-9]+)/);
  if (!m || !cands[+m[1]]) return null;
  APP_DIR = cands[+m[1]];
  Prefs.set("appDir", APP_DIR);
  return APP_DIR;
}
/* 못 찾으면 직접 적게 한다. */
function askAppDir() {
  screenMsg('<h2 style="font-size:20px;margin:0 0 8px">일정대시보드 폴더를 찾지 못했다</h2>'
    + '<p style="color:var(--muted)">이 컴퓨터에서 bridge.py 가 들어 있는 폴더의 전체 경로를 적어 주십시오.</p>'
    + '<input id="adIn" style="width:100%;font:inherit;padding:9px 11px;border-radius:8px;'
    + 'border:1px solid var(--line);background:var(--card);color:var(--text)" placeholder="G:\\\\내 드라이브\\\\일정대시보드">'
    + '<button id="adGo" style="margin-top:10px;font:inherit;font-weight:600;padding:9px 18px;'
    + 'border-radius:8px;border:0;background:var(--accent);color:#fff;cursor:pointer">저장하고 열기</button>');
  const go = () => {
    const v = document.getElementById("adIn").value.trim().replace(/[\\\\/]+$/, "");
    if (!v) return;
    Prefs.set("appDir", v);
    location.reload();
  };
  document.getElementById("adGo").onclick = go;
  document.getElementById("adIn").onkeydown = e => { if (e.key === "Enter") go(); };
}
/* 파이썬을 어느 이름으로 부를 수 있는지 한 번만 정한다. */
async function pickPython() {
  for (const cand of ["python", "py -3"]) {
    try {
      const r = await DESKTOP.childProcess.exec(cand + ' -c "print(1)"', { cwd: "C:\\\\", timeout: 30000 });
      if (r.code === 0 && (r.stdout || "").trim() === "1") return cand;
    } catch (e) {
      if (String(e.message).startsWith("EPERM")) throw e;
    }
  }
  return null;
}
async function startApp() {
  let desktop = null;
  try { desktop = await claude.use("desktop"); } catch (e) {}
  if (!desktop || !desktop.fs) {
    const box = document.createElement("div");
    const state = await (desktop && desktop.install ? desktop.install.state() : Promise.resolve("unavailable"));
    const canOpen = state === "installed" && desktop && desktop.install.open;
    if (canOpen || state === "available") {
      screenMsg('<h2 style="font-size:20px;margin:0 0 8px">일정 대시보드</h2>'
        + '<p style="color:var(--muted)">' + (canOpen
          ? "이 컴퓨터에 앱이 설치돼 있다. 앱 창에서 열어야 볼트와 구글 자료를 읽는다."
          : "앱으로 설치하면 독립 창에서 쓸 수 있고, 이 컴퓨터의 볼트와 구글 자료를 읽는다.") + "</p>");
      const b = document.createElement("button");
      b.textContent = canOpen ? "앱으로 열기" : "앱으로 설치하기";
      b.style.cssText = "font:inherit;font-weight:600;padding:9px 18px;border-radius:8px;border:0;"
        + "background:var(--accent);color:#fff;cursor:pointer";
      b.onclick = () => desktop.install[canOpen ? "open" : "request"]().then(() => startApp(), () => {});
      document.body.firstChild.appendChild(b);
    } else {
      screenMsg('<h2 style="font-size:20px;margin:0 0 8px">일정 대시보드</h2>'
        + '<p style="color:var(--muted)">이 화면은 설치된 데스크톱 앱에서만 동작한다. '
        + '클로드 데스크톱 앱에서 이 아티팩트를 열어 "앱으로 설치"를 고른 뒤, 설치된 앱에서 열면 된다.</p>');
    }
    return;
  }
  DESKTOP = desktop;
  desktop.app.dock.setIcon(drawIcon()).catch(() => {});
  desktop.window.setOptions({ width: 1280, height: 880 }).catch(() => {});
  try {
    if (!await resolveAppDir()) { askAppDir(); return; }
    PY = await pickPython();
  } catch (e) {
    screenMsg('<h2 style="font-size:20px;margin:0 0 8px">권한이 필요하다</h2><p style="color:var(--muted)">'
      + '이 앱이 파일을 읽고 명령을 실행하도록 허용해야 자료를 가져온다. 앱 메뉴의 권한에서 켤 수 있다.</p>');
    return;
  }
  if (!PY) {
    screenMsg('<h2 style="font-size:20px;margin:0 0 8px">파이썬을 찾지 못했다</h2><p style="color:var(--muted)">'
      + 'python 과 py -3 둘 다 실행되지 않았다. 파이썬이 설치돼 있고 PATH 에 있는지 확인해야 한다.</p>');
    return;
  }
  await load(false);
  loadMail(false);
  syncPrefs();
  setupExtras();
}

/* ─────────── 설정을 아티팩트 서버에 두어 기기끼리 맞춘다 (db, user) ───────────
   data/users/<내 id>/ 아래는 소유자인 저에게도 안 보이는 자리다. 개인 설정에 맞다. */
let PREFS_DOC = null, PREFS_T = 0;
const prefsLocalSet = Prefs.set.bind(Prefs);

function prefsPayload() {
  return {
    hideDone: Prefs.get("hideDone") || "0",
    addList: Prefs.get("addList") || "",
    openState: Prefs.get("openState") || "{}",
    updated: Date.now(),
  };
}
Prefs.set = (k, v) => {   /* 이 기기에 적고, 잠시 모았다가 서버에도 적는다 */
  prefsLocalSet(k, v);
  if (!PREFS_DOC) return;
  clearTimeout(PREFS_T);
  PREFS_T = setTimeout(() => { PREFS_DOC.set(prefsPayload()).catch(() => {}); }, 900);
};
async function syncPrefs() {
  let db = null, user = null;
  try { db = await claude.use("db"); user = await claude.use("user"); } catch (e) { return; }
  if (!db || !user) return;
  const id = await user.id().catch(() => null);
  if (!id) return;
  PREFS_DOC = db.collection("data/users/" + id).doc("dashboardPrefs");
  const snap = await PREFS_DOC.get().catch(() => null);
  if (!snap || !snap.exists) return;          /* 비어 있으면 이 기기 값을 그대로 쓴다 */
  const d = snap.data() || {};
  if (typeof d.hideDone === "string") { prefsLocalSet("hideDone", d.hideDone); S.hideDone = d.hideDone === "1"; }
  if (typeof d.addList === "string") { prefsLocalSet("addList", d.addList); S.addList = d.addList; }
  if (typeof d.openState === "string") {
    prefsLocalSet("openState", d.openState);
    try { Object.assign(openState, JSON.parse(d.openState)); } catch (e) {}
  }
  if (S.data) render();
}

/* ─────────── 트레이 상주와 일정 알림 ───────────
   몇 분 전에 알릴지는 config.json 의 alarm 에서 온다. 회의로 보이는 것은 더 일찍 알린다. */
const notified = new Set();
let ALARM_T = 0, TRAY_TIP = "";

function minsUntil(hhmm) {
  const p = String(hhmm).split(":");
  const now = new Date();
  return (+p[0] * 60 + +p[1]) - (now.getHours() * 60 + now.getMinutes());
}
function alarmCfg() {
  const a = (S.data && S.data.alarm) || {};
  return {
    lead: +a.lead_min > 0 ? +a.lead_min : 10,
    meetLead: +a.meeting_lead_min > 0 ? +a.meeting_lead_min : 30,
    words: Array.isArray(a.meeting_words) ? a.meeting_words : [],
  };
}
/* 오늘 남은 시각 일정과 할 일을 이른 것부터. lead 는 각자 몇 분 전에 알릴지. */
function soonList() {
  if (!S.data || S.date !== S.data.today) return [];
  const cfg = alarmCfg();
  const isMeeting = (title, where) =>
    cfg.words.some(w => w && (title.includes(w) || (where || "").includes(w)));
  const out = [];
  (S.data.events.today || []).forEach(e => {
    if (e.allDay || !e.time) return;
    out.push({
      id: "e" + e.id, time: e.time, title: e.title,
      lead: isMeeting(e.title, e.location) ? cfg.meetLead : cfg.lead,
    });
  });
  (S.data.tasks.today || []).forEach(t => {
    if (t.done) return;
    const st = taskTime(t);
    if (!st.time) return;
    out.push({
      id: "t" + t.id, time: st.time, title: st.text,
      lead: isMeeting(st.text, t.notes) ? cfg.meetLead : cfg.lead,
    });
  });
  return out.filter(x => minsUntil(x.time) >= 0).sort((a, b) => a.time < b.time ? -1 : 1);
}
function trayIcon() {
  const c = document.createElement("canvas");
  c.width = c.height = 64;
  const x = c.getContext("2d");
  x.fillStyle = "#e0492a";
  x.beginPath(); x.roundRect(6, 12, 52, 46, 9); x.fill();
  x.fillStyle = "#fff";
  x.beginPath(); x.roundRect(12, 24, 40, 28, 5); x.fill();
  x.fillStyle = "#e0492a";
  x.beginPath(); x.roundRect(18, 6, 7, 14, 3); x.fill();
  x.beginPath(); x.roundRect(39, 6, 7, 14, 3); x.fill();
  return c.toDataURL("image/png");
}
async function refreshTray() {
  const next = soonList()[0];
  const tip = next ? next.time + " " + next.title : "오늘 남은 시각 일정 없음";
  if (tip === TRAY_TIP) return;
  TRAY_TIP = tip;
  await DESKTOP.tray.set({
    icon: trayIcon(),
    iconIsTemplate: false,
    title: "일정",
    toolTip: tip.slice(0, 100),
    menu: [
      { label: "대시보드 열기", click: () => DESKTOP.window.show().catch(() => {}) },
      { label: "일정 갱신", click: () => { DESKTOP.window.show().catch(() => {}); load(true); loadMail(true); } },
    ],
  }).catch(e => { TRAY_TIP = ""; showState("트레이 실패: " + e.message); });
}
/* 머리줄의 빌드 표시에 권한 상태를 같이 찍는다. 무엇이 막혔는지 눈으로 보려는 것이다. */
const PERM_WORD = { granted: "켜짐", prompt: "대기", denied: "거절", unavailable: "모름" };
function showState(extra) {
  const el = document.getElementById("build");
  if (!el) return;
  el.textContent = BUILD_STAMP + (extra ? " · " + extra : "");
}
function checkAlarms() {
  soonList().forEach(x => {
    const left = minsUntil(x.time);
    if (left > x.lead || notified.has(x.id)) return;
    notified.add(x.id);
    DESKTOP.notification.show({
      body: (left <= 0 ? "지금 " : left + "분 뒤 ") + x.time + "  " + x.title,
    }).catch(() => {});
  });
}
function dropPermBtn() {
  const b = document.getElementById("permBtn");
  if (b) b.remove();
}
function offerPerms(names, manage) {
  dropPermBtn();
  const ref = document.getElementById("hideDone");
  const b = document.createElement("button");
  b.id = "permBtn";
  b.className = ref ? ref.className.replace(" on", "") : "";
  b.textContent = manage ? "알림 권한 다시 보기" : "알림, 트레이 켜기";
  b.title = manage
    ? "거절한 적이 있다. 앱의 권한 창에서 다시 켤 수 있다."
    : "일정 시작 전 윈도우 알림과 작업 표시줄 트레이 상주를 켠다";
  if (ref) ref.after(b); else document.body.appendChild(b);
  b.onclick = async () => {
    try {
      if (manage) await DESKTOP.permissions.manage();
      else {
        const got = await DESKTOP.permissions.request(names);
        const bad = names.filter(n => got[n] !== "granted");
        if (bad.length) toast("아직 안 켜졌다: " + bad.map(n => n + "=" + got[n]).join(", "));
      }
    } catch (e) { toast("권한을 켜지 못했다: " + e.message); }
    EXTRA_TRIES = 0;
    setupExtras();
  };
}
/* 권한을 바로 묻지 않는다. 상태만 먼저 보고 단추를 띄운다.
   앱이 이 판을 아직 못 읽었으면 잠깐 "모름"으로 나오므로 몇 번 더 본다. */
let EXTRA_TRIES = 0;
async function setupExtras() {
  const NAMES = ["notifications", "menu-bar"];
  let st = {};
  try {
    st = await DESKTOP.permissions.state();
  } catch (e) {
    showState("권한 못 읽음: " + e.message);
    return;
  }
  showState("알림 " + (PERM_WORD[st["notifications"]] || st["notifications"] || "없음")
    + " · 트레이 " + (PERM_WORD[st["menu-bar"]] || st["menu-bar"] || "없음"));
  const ask = NAMES.filter(n => st[n] === "prompt");
  const unknown = NAMES.filter(n => !st[n] || st[n] === "unavailable");
  if (ask.length) return offerPerms(ask, false);
  if (unknown.length && EXTRA_TRIES < 8) {
    EXTRA_TRIES++;
    setTimeout(setupExtras, 3000);
    return;
  }
  const denied = NAMES.filter(n => st[n] === "denied");
  const missing = NAMES.filter(n => st[n] !== "granted");
  if (denied.length) offerPerms(denied, true);
  else if (missing.length) offerPerms(missing, false);   /* 모름으로 끝나도 눌러 볼 수 있게 둔다 */
  else dropPermBtn();

  const tray = st["menu-bar"] === "granted", note = st["notifications"] === "granted";
  if (tray) refreshTray();
  if (note) checkAlarms();
  clearInterval(ALARM_T);
  if (tray || note) {
    ALARM_T = setInterval(() => { if (note) checkAlarms(); if (tray) refreshTray(); }, 60000);
  }
}
'''.replace("%APP_DIR%", APP_DIR_JS).replace("%PORT%", str(PORT)).replace("%STAMP%", STAMP)

# (찾을 것, 바꿀 것, 몇 번 나와야 하는가)
EDITS = [
    ('>일일노트 기록</button>',
     '>일일노트 기록</button>'
     '<span class="m" id="build" style="margin-left:4px"'
     ' title="이 화면이 만들어진 시각과 알림, 트레이 권한 상태. 앱이 옛 판을 들고 있는지 여기서 안다.">'
     + STAMP + '</span>', 1),

    ("<title>일정 대시보드</title>",
     "<title>일정 대시보드</title>\n" + HEAD_EXTRA, 1),

    ("async function post(url, body) {",
     PREAMBLE + "\nasync function post(url, body) {", 1),

    ("const r = await fetch(url, { method: \"POST\"",
     "const r = await bridgeFetch(url, { method: \"POST\"", 1),

    ('const r = await fetch("/api/data?date="',
     'const r = await bridgeFetch("/api/data?date="', 1),

    ('const r = await fetch("/api/mail"',
     'const r = await bridgeFetch("/api/mail"', 1),

    ('const r = await fetch("/api/quick/icons");',
     'const r = await bridgeFetch("/api/quick/icons");', 1),

    ('if (/\\.md$/i.test(p)) location.href = "obsidian://open?vault=" + encodeURIComponent(S.data.vaultName) + "&file=" + encodeURIComponent(p.replace(/\\.md$/i, ""));',
     'if (/\\.md$/i.test(p)) openObsidian(p.replace(/\\.md$/i, ""));', 1),

    ('location.href = "obsidian://open?vault=" + encodeURIComponent(S.data.vaultName) + "&file=" + encodeURIComponent(r.path.replace(/\\.md$/i, ""));',
     'openObsidian(r.path.replace(/\\.md$/i, ""));', 1),

    ('href="/auth/start?gmail=modify"',
     'href="http://127.0.0.1:%d/auth/start?gmail=modify"' % PORT, 1),

    ('href="/auth/start?gmail=1"',
     'href="http://127.0.0.1:%d/auth/start?gmail=1"' % PORT, 1),

    ('href="/auth/start?cal=1"',
     'href="http://127.0.0.1:%d/auth/start?cal=1"' % PORT, 1),

    ('href="/auth/start"',
     'href="http://127.0.0.1:%d/auth/start"' % PORT, 1),

    ("load(false).then(() => loadMail(false));",
     "startApp();", 1),
]


def main():
    html = io.open(SRC, encoding="utf-8").read()
    for old, new, want in EDITS:
        got = html.count(old)
        if got != want:
            raise SystemExit("고칠 자리를 %d번 찾았다(%d번이어야 한다): %s" % (got, want, old[:70]))
        html = html.replace(old, new, want)

    for leftover in ('fetch("/api', "fetch(url,", 'location.href = "obsidian'):
        if leftover in html:
            raise SystemExit("바꾸지 못한 자리가 남았다: " + leftover)

    os.makedirs(OUT_DIR, exist_ok=True)
    io.open(OUT, "w", encoding="utf-8", newline="\n").write(html)
    print("만들었다: %s  (%d바이트)" % (OUT, len(html.encode("utf-8"))))


main()
