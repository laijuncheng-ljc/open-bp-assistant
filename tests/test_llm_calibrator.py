from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from open_bp.knowledge import load_knowledge_pack
from open_bp.llm_calibrator import (
    comment_on_top3,
    compile_feedback_to_patch,
    generate_checkup_questions,
)
from open_bp.profile import make_default_profile


class _MockOpenAIState:
    last_payload: dict | None = None
    delay_sec: float = 0.0
    reply_content: str = "{}"


def _start_mock_server(state: _MockOpenAIState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            state.last_payload = body
            if state.delay_sec > 0:
                time.sleep(state.delay_sec)
            resp = {
                "choices": [
                    {
                        "message": {
                            "content": state.reply_content,
                        }
                    }
                ]
            }
            raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


class TestLLMCalibrator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def test_disabled_when_no_key(self) -> None:
        profile = make_default_profile(self.pack)
        self.assertFalse(profile.llm_enabled())
        self.assertTrue(generate_checkup_questions(profile, self.pack)["disabled"])
        self.assertTrue(compile_feedback_to_patch("test", profile, self.pack)["disabled"])
        self.assertTrue(comment_on_top3({"map": 18}, {"scenarios": []}, profile, self.pack)["disabled"])

    def test_ground_truth_injection_and_schema_clamping(self) -> None:
        state = _MockOpenAIState()
        state.reply_content = json.dumps(
            {
                "preset": "turtle_counter",
                "tolerance": 1.7,
                "hero_updates": {
                    "37": {"tier": "core", "variants": ["dog_perfume", "nonexistent_var"]},
                    "9999999": {"tier": "pure_bait"},
                },
                "add_rules": [
                    {
                        "id": "r_clamp",
                        "description": "克制测试",
                        "when": {"enemy_has_tags": ["rush", "fake_tag"]},
                        "effect": {"delta": 9.5},
                    }
                ],
            },
            ensure_ascii=False,
        )
        srv = _start_mock_server(state)
        try:
            port = srv.server_address[1]
            profile = make_default_profile(self.pack)
            profile.own_box[0] = 37
            profile.heroes["37"].variants = ["dog_boots"]
            profile.llm_settings = {
                "base_url": f"http://127.0.0.1:{port}/v1",
                "model": "mock-model",
                "api_key": "test-key",
                "enable_live_commentary": True,
            }
            res = compile_feedback_to_patch("我的狗改带香水", profile, self.pack)
            self.assertFalse(res["disabled"])
            # Verify ground-truth variant note was injected into prompt!
            prompt_blob = json.dumps(state.last_payload, ensure_ascii=False)
            self.assertIn("穿鞋突进流", prompt_blob)
            patch = res["patch"]
            self.assertEqual(patch["preset"], "turtle_counter")
            self.assertEqual(patch["tolerance"], 1.0)
            self.assertEqual(patch["hero_updates"]["37"]["variants"], ["dog_perfume"])
            self.assertNotIn("9999999", patch["hero_updates"])
            self.assertEqual(patch["add_rules"][0]["when"]["enemy_has_tags"], ["rush"])
            self.assertEqual(patch["add_rules"][0]["effect"]["delta"], 2.0)

            # Verify hard timeout graceful degradation on live commentary.
            state.delay_sec = 4.6
            cmt = comment_on_top3({"map": 18}, {"sequence": 3, "scenarios": []}, profile, self.pack)
            self.assertIsNone(cmt["comment"])
            self.assertTrue(cmt.get("fallback"))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
