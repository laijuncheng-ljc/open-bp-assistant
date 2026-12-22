"""Build a portable, no-console Windows desktop .exe bundle with PyInstaller.

Includes bundled hero portraits in assets/portraits/ while strictly excluding
user_data/ so personal profiles and credentials stay out of the bundle.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if shutil.which("pyinstaller") is None:
        try:
            import PyInstaller  # noqa: F401
        except ImportError:
            print("PyInstaller is not installed. Run: python -m pip install pyinstaller pywebview")
            return 1

    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"
    entry = ROOT / "open_bp_app.pyw"
    sep = ";" if sys.platform == "win32" else ":"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noconsole",
        "--onedir",
        "--name",
        "OpenBPAssistant",
        "--paths",
        str(ROOT / "src"),
        "--add-data",
        f"{ROOT / 'web'}{sep}web",
        "--add-data",
        f"{ROOT / 'knowledge_pack'}{sep}knowledge_pack",
        "--add-data",
        f"{ROOT / 'assets' / 'portraits'}{sep}assets/portraits",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        str(entry),
    ]
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode == 0:
        print(f"Built portable desktop app: {dist_dir / 'OpenBPAssistant' / 'OpenBPAssistant.exe'}")
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
