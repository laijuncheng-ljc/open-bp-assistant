from __future__ import annotations

import base64
import io
import json
import tempfile
import threading
import unittest
import urllib.request

from open_bp.server import create_server
from open_bp.vision import VISION_AVAILABLE


class TestHttpApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.server, self.ctx = create_server(host="127.0.0.1", port=0, data_dir=self._tmp.name)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_bootstrap_solve_drills_and_llm_disabled(self) -> None:
        boot = self._get("/api/bootstrap")
        self.assertEqual(boot["pack"]["pack_id"], "open-bp-pack")
        self.assertEqual(len(boot["profile"]["own_box"]), 15)

        # Solve sample step 3
        sample = boot["catalog"]["samples"][0]
        res = self._post(
            "/api/solve",
            {"state": {"map": sample["map"], "side": sample["side"], "boxes": sample["boxes"], "steps": sample["steps"][:2]}},
        )
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(len(res["result"]["scenarios"]), 1)
        self.assertIn("basic", res["result"])
        self.assertIn("advanced", res["result"])
        self.assertEqual(len(res["result"]["basic"]["own"]), 5)
        self.assertEqual(len(res["result"]["advanced"]["own"]), 5)

        # Drills
        drills = self._get("/api/drills")
        self.assertEqual(len(drills["drills"]), 3)
        d0 = drills["drills"][0]
        alt_id = d0["alternatives"][0]["hero_id"]
        applied = self._post("/api/drills/apply", {"drill_id": d0["id"], "chosen_hero_id": alt_id, "action_kind": "rule", "note": "习惯"})
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["diff"])

        # LLM disabled cleanly
        chk = self._post("/api/llm/checkup", {})
        self.assertTrue(chk["disabled"])

        # Static HTML served
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=5) as r:
            html = r.read().decode("utf-8")
            self.assertIn("Open BP", html)

    @unittest.skipUnless(VISION_AVAILABLE, "pillow/numpy not installed")
    def test_vision_calibrate_and_recognize_endpoint(self) -> None:
        from PIL import Image, ImageDraw

        w, h = 480, 270
        img = Image.new("RGB", (w, h), (15, 20, 25))
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 60, 80, 120], fill=(220, 80, 80))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        cal = self._post("/api/vision/calibrate", {"image_base64": b64, "side": 0, "slot": 0, "hero_id": 37})
        self.assertTrue(cal["ok"])
        self.assertIn(37, cal["templates"])

        rec = self._post("/api/vision/recognize", {"image_base64": b64, "threshold": 0.7, "include_preview": True})
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["sides"]["0"][0]["hero_id"], 37)
        self.assertTrue(rec.get("preview_base64"))

        wins = self._get("/api/vision/windows")
        self.assertTrue(wins["ok"])
        self.assertIn("windows", wins)
        self.assertIsInstance(wins["windows"], list)

    def test_builtin_portraits_served_and_preserved_on_calibrate(self) -> None:
        from pathlib import Path

        health = self._get("/api/health")
        self.assertTrue(health["ok"])
        self.assertGreaterEqual(health["template_count"], 270)

        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/vision/template/37.png", timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers.get("Content-Type"), "image/png")
            data = r.read()
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))

        if VISION_AVAILABLE:
            from PIL import Image, ImageDraw

            img = Image.new("RGB", (480, 270), (15, 20, 25))
            draw = ImageDraw.Draw(img)
            draw.rectangle([20, 60, 80, 120], fill=(20, 220, 80))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")

            cal = self._post("/api/vision/calibrate", {"image_base64": b64, "side": 0, "slot": 0, "hero_id": 37})
            self.assertTrue(cal["ok"])
            user_tpl_dir = Path(self._tmp.name) / "cv_templates"
            self.assertTrue((user_tpl_dir / "37_skin1.png").is_file())
            self.assertFalse((user_tpl_dir / "37.png").exists())

    def test_ui_ready_and_windows_edge_app_launch(self) -> None:
        import sys
        from unittest import mock

        from open_bp import desktop

        self.assertFalse(self.ctx.ui_ready.is_set())
        boot = self._get("/api/bootstrap")
        self.assertEqual(boot["pack"]["pack_id"], "open-bp-pack")
        self.assertTrue(self.ctx.ui_ready.is_set())

        args = desktop._edge_app_args(
            r"C:\Edge\msedge.exe",
            "http://127.0.0.1:8790/",
            r"C:\tmp\profile",
            100,
            50,
            380,
            720,
        )
        self.assertIn("--app=http://127.0.0.1:8790/", args)
        self.assertIn("--proxy-bypass-list=127.0.0.1;localhost", args)

        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(
            desktop, "_launch_edge_app_or_browser", return_value=0
        ) as launch_mock:
            # Ensure launch_desktop never imports webview/clr on Windows by default
            rc = desktop.launch_desktop(data_dir=self._tmp.name)
            self.assertEqual(rc, 0)
            launch_mock.assert_called_once()

    def test_heartbeat_and_f5_safe_bye_keep_server_alive(self) -> None:
        import time
        from unittest import mock

        from open_bp import desktop

        # 1. /api/desktop/bye sets client_bye_at; /api/ping and GET / clear it (F5 reload safety)
        bye_res = self._post("/api/desktop/bye", {})
        self.assertTrue(bye_res["ok"])
        self.assertIsNotNone(self.ctx.client_bye_at)

        ping_res = self._get("/api/ping")
        self.assertTrue(ping_res["ok"])
        self.assertIsNone(self.ctx.client_bye_at)

        self._post("/api/desktop/bye", {})
        self.assertIsNotNone(self.ctx.client_bye_at)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=5) as r:
            self.assertEqual(r.status, 200)
        self.assertIsNone(self.ctx.client_bye_at)

        # 2. Fast-exiting Edge launcher stub stays alive while pinging, exits ~2.5s after /api/desktop/bye
        self.ctx.ui_ready.set()
        self.ctx.last_client_seen = time.monotonic()
        self.ctx.client_bye_at = None

        class _FastStubProc:
            def wait(self) -> int:
                return 0

        ctrl = desktop._WindowController(initial_on_top=False)
        t0 = time.monotonic()

        def _client_sim() -> None:
            time.sleep(0.4)
            self._get("/api/ping")
            time.sleep(0.4)
            self._post("/api/desktop/bye", {})

        sim = threading.Thread(target=_client_sim, daemon=True)
        sim.start()
        with mock.patch.object(desktop, "_find_edge_or_chrome", return_value=r"C:\Edge\msedge.exe"), mock.patch.object(
            desktop.subprocess, "Popen", return_value=_FastStubProc()
        ):
            rc = desktop._launch_edge_app_or_browser(
                f"http://127.0.0.1:{self.port}/", 0, 0, 380, 720, False, ctrl, self.ctx
            )
        elapsed = time.monotonic() - t0
        sim.join(timeout=2)
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(elapsed, 2.8)
        self.assertLess(elapsed, 6.5)


if __name__ == "__main__":
    unittest.main()
