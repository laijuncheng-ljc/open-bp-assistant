"""Repository structure, import allowlist, and manifest integrity check."""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED_TOP_IMPORTS = (
    set(sys.stdlib_module_names)
    | {"open_bp", "numpy", "PIL", "webview", "PyInstaller", "__future__"}
)

FORBIDDEN_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".zip", ".dll", ".exe", ".so", ".pyd", ".gz"}
SKIP_DIRS = {".git", "__pycache__", "user_data", ".pytest_cache", "dist", "build"}


def _audit_python_imports(path: Path, rel: Path, issues: list[str]) -> None:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(rel))
    except SyntaxError as exc:
        issues.append(f"Python syntax error in {rel}: {exc}")
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top not in ALLOWED_TOP_IMPORTS:
                    issues.append(f"Disallowed import '{alias.name}' in {rel}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top not in ALLOWED_TOP_IMPORTS:
                    issues.append(f"Disallowed from-import '{node.module}' in {rel}")


def main() -> int:
    issues: list[str] = []

    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if path.is_dir():
            continue

        if path.suffix.lower() in FORBIDDEN_EXTENSIONS:
            is_builtin_portrait = (
                rel.parent.as_posix() == "assets/portraits"
                and path.suffix.lower() == ".png"
                and path.stem.isdigit()
            )
            if not is_builtin_portrait:
                issues.append(f"Unexpected asset/binary file: {rel}")
        if path.suffix.lower() == ".dat" and rel.as_posix() not in (
            "knowledge_pack/model.dat",
            "knowledge_pack/skin_templates.dat",
        ):
            issues.append(f"Unexpected data file: {rel}")

        if path.suffix.lower() in (".py", ".pyw"):
            _audit_python_imports(path, rel, issues)

    manifest_path = ROOT / "knowledge_pack" / "manifest.json"
    if not manifest_path.is_file():
        issues.append("Missing knowledge_pack/manifest.json")
    else:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for rel, meta in (manifest.get("files") or {}).items():
            fpath = ROOT / "knowledge_pack" / rel
            if not fpath.is_file():
                issues.append(f"Missing manifest file: knowledge_pack/{rel}")
                continue
            raw = fpath.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            expected = meta.get("sha256")
            if digest != expected and fpath.suffix.lower() == ".json":
                digest = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
            if digest != expected:
                issues.append(f"SHA-256 mismatch: knowledge_pack/{rel}")

    if issues:
        print("AUDIT FAILED:")
        for item in issues:
            print("  -", item)
        return 1

    print(f"AUDIT PASSED: {ROOT.name} verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
