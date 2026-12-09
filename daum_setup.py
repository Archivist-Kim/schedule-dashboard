# -*- coding: utf-8 -*-
"""다음 메일 계정을 윈도우 자격 증명 관리자에 넣는다.

실행: python daum_setup.py
비밀번호는 화면에 찍히지 않고, 이 폴더나 config.json 에도 저장되지 않는다.
윈도우 자격 증명 관리자(제어판 > 사용자 계정 > 자격 증명 관리자)에
"ilgeong-daum" 이라는 이름으로 들어간다. 지우려면 거기서 지운다.

미리 할 일: 다음 메일 웹에서 환경설정 > IMAP/SMTP 를 켠다.
2단계 인증을 쓰면 일반 비밀번호 대신 앱 비밀번호를 만들어 쓴다.
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashboard_server as D   # noqa: E402  볼트 경로를 찾으려고 불러온다
import mail                    # noqa: E402


def main():
    vault = D.VAULT
    P = mail._univ(vault)

    print("다음 메일 계정을 저장한다. 중간에 멈추려면 Ctrl+C 를 누른다.")
    user = input("아이디 또는 메일 주소 (예: hong@daum.net): ").strip()
    if not user:
        print("아무것도 적지 않았다. 그만둔다.")
        return 1
    pw = getpass.getpass("비밀번호 (화면에 보이지 않는다): ")
    if not pw:
        print("비밀번호가 비었다. 그만둔다.")
        return 1

    print("접속을 시험한다...")
    try:
        M = mail.daum_connect(user, pw)
    except Exception as e:  # noqa: BLE001
        print("접속하지 못했다:", str(e)[:300])
        print()
        print("확인할 것")
        print("  1. 다음 메일 웹에서 환경설정 > IMAP/SMTP 가 켜져 있는가")
        print("  2. 2단계 인증을 쓴다면 앱 비밀번호를 만들어 적었는가")
        print("  3. 아이디에 @daum.net 까지 적었는가")
        return 1
    try:
        M.select("INBOX", readonly=True)
        n = len(P.search_uids(M, unread_only=True))
        print(f"접속했다. 안 읽은 메일 {n}통.")
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass

    P.cred_write(mail.DAUM_TARGET, user, pw)
    print("자격 증명을 저장했다.")

    # config.json 의 스위치를 켠다
    import json
    cp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    with open(cp, encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("mail", {}).get("daum"):
        cfg.setdefault("mail", {})["daum"] = True
        with open(cp, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        print("config.json 의 다음 메일 스위치를 켰다.")

    # 거부 기록이 남아 있으면 지운다
    try:
        os.remove(os.path.join(D.STORE, "daum_auth_block.json"))
        print("예전 인증 실패 기록을 지웠다.")
    except OSError:
        pass

    print()
    print("끝났다. 대시보드를 다시 열면 메일 확인에 다음 메일이 나온다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
