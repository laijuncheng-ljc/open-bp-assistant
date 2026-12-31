"""No-console Windows desktop entry point for Open BP Assistant."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from open_bp.desktop import launch_desktop  # noqa: E402


def _run_self_test(report_path: str) -> int:
    import json
    import tempfile
    import threading
    import urllib.request

    from open_bp.server import create_server

    report: dict[str, object] = {
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "template_count": 0,
        "portrait_ok": False,
        "solve_ok": False,
        "edge_or_chrome_ok": False,
    }
    try:
        from open_bp.desktop import _find_edge_or_chrome

        browser_exe = _find_edge_or_chrome()
        report["edge_or_chrome_ok"] = bool(browser_exe)
        if browser_exe:
            report["browser_exe"] = browser_exe

        with tempfile.TemporaryDirectory() as tmp_dir:
            server, ctx = create_server(host="127.0.0.1", port=0, data_dir=tmp_dir)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{port}"
            try:
                with opener.open(f"{base}/api/health", timeout=10) as r:
                    health = json.loads(r.read().decode("utf-8"))
                report["template_count"] = int(health.get("template_count") or 0)
                report["skin_template_count"] = int(health.get("skin_template_count") or 0)
                report["vision_available"] = bool(health.get("vision_available"))
                expected_heroes = len(ctx.pack.catalog.get("heroes") or {})
                report["expected_heroes"] = expected_heroes

                portrait_checks = []
                for check_hid in (37, 99296, 99297):
                    with opener.open(f"{base}/api/vision/template/{check_hid}.png", timeout=10) as r:
                        png_bytes = r.read()
                    portrait_checks.append(r.status == 200 and png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                report["portrait_ok"] = all(portrait_checks)

                sample = ctx.pack.sample_draft(0)
                payload = json.dumps(
                    {
                        "state": {
                            "map": sample["map"],
                            "side": sample["side"],
                            "boxes": sample["boxes"],
                            "steps": sample["steps"][:2],
                        }
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                req = urllib.request.Request(
                    f"{base}/api/solve",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=20) as r:
                    solved = json.loads(r.read().decode("utf-8"))
                res = solved.get("result") or {}
                report["solve_ok"] = bool(
                    solved.get("ok")
                    and len((res.get("basic") or {}).get("own") or []) == 5
                    and len((res.get("advanced") or {}).get("own") or []) == 5
                )
            finally:
                server.shutdown()
                server.server_close()

        report["ok"] = bool(
            int(report["template_count"]) >= int(report.get("expected_heroes") or 277)
            and int(report.get("skin_template_count") or 0) >= 500
            and report.get("vision_available")
            and report["portrait_ok"]
            and report["solve_ok"]
            and report["edge_or_chrome_ok"]
        )
    except Exception as exc:
        report["error"] = repr(exc)

    Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


def _run_web_mode() -> int:
    import webbrowser

    from open_bp.server import create_server

    try:
        server, _ = create_server(host="127.0.0.1", port=8790)
    except OSError:
        server, _ = create_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "--self-test":
        raise SystemExit(_run_self_test(args[1]))
    if "--web" in args:
        raise SystemExit(_run_web_mode())
    raise SystemExit(launch_desktop(use_pywebview=("--pywebview" in args)))
