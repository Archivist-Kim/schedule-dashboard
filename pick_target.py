# -*- coding: utf-8 -*-
"""빠른 실행에 더할 프로그램이나 폴더를 고르는 창을 띄운다.

대시보드 서버가 짧게 불러 쓰는 보조 도구다. 고른 경로를 한 줄로 찍고 끝난다.
고르지 않고 닫으면 아무것도 찍지 않는다.

    python pick_target.py file   프로그램 고르기
    python pick_target.py dir    폴더 고르기
"""
import sys
import tkinter as tk
from tkinter import filedialog


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else "file"
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # 대시보드 창에 가리지 않게 앞으로 올린다
    if kind == "dir":
        path = filedialog.askdirectory(title="빠른 실행에 더할 폴더를 고르세요")
    else:
        path = filedialog.askopenfilename(
            title="빠른 실행에 더할 프로그램을 고르세요",
            filetypes=[("프로그램과 바로가기", "*.exe;*.lnk;*.bat;*.cmd"), ("모든 파일", "*.*")])
    root.destroy()
    if path:
        sys.stdout.write(path)


if __name__ == "__main__":
    main()
