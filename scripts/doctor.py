#!/usr/bin/env python3
"""Environment check. Run once after installing the Skill.

  python3 doctor.py

Checks Python version, the openpyxl package, the Poppler command-line tools
(pdfinfo / pdftotext, needed for PDF), and optionally LibreOffice (only for
converting old .doc files). Prints the exact install command for anything
missing. Exit code 1 if a required item is missing.
"""
import importlib.util
import platform
import shutil
import subprocess
import sys

OS = platform.system()


def tip(mac, win, linux):
    return {"Darwin": mac, "Windows": win}.get(OS, linux)


def main():
    missing = 0
    print(f"系统：{OS} {platform.machine()}，Python {platform.python_version()}")

    if sys.version_info < (3, 9):
        missing += 1
        print("[缺] Python 版本太低，需要 3.9 或以上")
    else:
        print("[好] Python 版本")

    if importlib.util.find_spec("openpyxl"):
        print("[好] openpyxl（生成 Excel）")
    else:
        missing += 1
        print("[缺] openpyxl（生成 Excel）  安装：python3 -m pip install openpyxl")

    for tool in ("pdfinfo", "pdftotext"):
        if shutil.which(tool):
            ok = subprocess.run([tool, "-v"], capture_output=True, text=True)
            ver = (ok.stdout + ok.stderr).splitlines()[0] if (ok.stdout + ok.stderr) else ""
            print(f"[好] {tool}（读 PDF） {ver}")
        else:
            missing += 1
            print(f"[缺] {tool}（读 PDF）  安装：" + tip(
                "brew install poppler",
                "下载 Poppler for Windows，把 bin 目录加入 PATH（https://github.com/oschwartz10612/poppler-windows/releases）",
                "sudo apt install poppler-utils"))

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        print("[好] LibreOffice（把 .doc 转成 .docx，可选）")
    else:
        print("[可选] LibreOffice 未安装：只影响老式 .doc 文件，.docx 和 PDF 不受影响。"
              "需要时安装 LibreOffice，或用 Word/WPS 另存为 .docx")

    print()
    if missing:
        print(f"还缺 {missing} 项必需组件，装好后再运行一次本检查。")
        sys.exit(1)
    print("环境就绪，可以开始使用。")


if __name__ == "__main__":
    main()
