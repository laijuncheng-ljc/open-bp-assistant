"""Build a portable, zero-.NET Windows desktop .exe bundle and release ZIP.

Uses Windows built-in Edge/Chrome --app= slim sidebar mode (zero pythonnet /
Python.Runtime.dll / Zone.Identifier issues) and strictly excludes user_data/.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "OpenBPAssistant"
ZIP_NAME = "OpenBPAssistant-Windows-x64.zip"
FALLBACK_CMD_NAME = "网页模式启动(备用).cmd"


def _write_fallback_cmd(bundle_dir: Path) -> None:
    content = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "cd /d \"%~dp0\"\r\n"
        "echo 正在以网页模式启动 Open BP Assistant...\r\n"
        "start \"\" \"%~dp0OpenBPAssistant.exe\" --web\r\n"
    )
    (bundle_dir / FALLBACK_CMD_NAME).write_bytes(content.encode("utf-8"))


def _package_zip(bundle_dir: Path, zip_path: Path) -> tuple[int, str]:
    if zip_path.exists():
        zip_path.unlink()
    count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(bundle_dir.rglob("*")):
            if not file_path.is_file():
                continue
            rel_inside = file_path.relative_to(bundle_dir)
            if any(part in ("user_data", "__pycache__") for part in rel_inside.parts):
                continue
            zf.write(file_path, arcname=(Path(APP_NAME) / rel_inside).as_posix())
            count += 1
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (zip_path.with_name(f"{zip_path.name}.sha256")).write_text(f"{sha}  {zip_path.name}\n", encoding="utf-8")
    return count, sha


def main() -> int:
    if shutil.which("pyinstaller") is None:
        try:
            import PyInstaller  # noqa: F401
        except ImportError:
            print("PyInstaller is not installed. Run: python -m pip install pyinstaller")
            return 1

    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"
    bundle_dir = dist_dir / APP_NAME
    exe_path = bundle_dir / f"{APP_NAME}.exe"
    zip_path = dist_dir / ZIP_NAME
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
        APP_NAME,
        "--paths",
        str(ROOT / "src"),
        "--add-data",
        f"{ROOT / 'web'}{sep}web",
        "--add-data",
        f"{ROOT / 'knowledge_pack'}{sep}knowledge_pack",
        "--add-data",
        f"{ROOT / 'assets' / 'portraits'}{sep}assets/portraits",
        "--exclude-module",
        "webview",
        "--exclude-module",
        "pythonnet",
        "--exclude-module",
        "clr_loader",
        "--exclude-module",
        "clr",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        str(entry),
    ]
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        return res.returncode

    if not exe_path.is_file():
        print(f"ERROR: Missing built executable: {exe_path}")
        return 1
    if (bundle_dir / "user_data").exists():
        print(f"ERROR: Refusing to package user_data inside {bundle_dir}")
        return 1

    _write_fallback_cmd(bundle_dir)

    with tempfile.TemporaryDirectory() as tmp:
        report_file = Path(tmp) / "self_test.json"
        print(f"Running frozen self-test: {exe_path} --self-test")
        st = subprocess.run([str(exe_path), "--self-test", str(report_file)], cwd=str(bundle_dir), timeout=90)
        if not report_file.is_file():
            print(f"ERROR: Frozen self-test did not produce report (exit={st.returncode})")
            return 1
        report = json.loads(report_file.read_text(encoding="utf-8"))
        print("SELF_TEST_REPORT:", json.dumps(report, ensure_ascii=False))
        if st.returncode != 0 or not report.get("ok"):
            print("ERROR: Frozen self-test failed!")
            return 1

    file_count, sha = _package_zip(bundle_dir, zip_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        bad_dotnet = [n for n in names if "python.runtime.dll" in n.lower() or "webview2loader.dll" in n.lower()]
        bad_user = [n for n in names if "user_data" in n.lower()]
        if bad_dotnet:
            print(f"ERROR: Unexpected .NET/WebView2 DLLs in ZIP: {bad_dotnet}")
            return 1
        if bad_user:
            print(f"ERROR: Unexpected user_data files in ZIP: {bad_user}")
            return 1

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"Built portable desktop app: {exe_path}")
    print(f"Packaged release ZIP: {zip_path} ({file_count} files, {size_mb:.2f} MB, SHA256={sha})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
