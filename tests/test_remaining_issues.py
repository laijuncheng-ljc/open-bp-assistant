from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from open_bp.knowledge import load_knowledge_pack
from open_bp.server import create_server


class TestRemainingProductAndSecurityIssues(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)
        cls.tmp = tempfile.TemporaryDirectory()
        # Pre-seed a legacy snapshot containing an inline plaintext secret to verify automatic scrubbing!
        snaps_dir = Path(cls.tmp.name) / "snapshots"
        snaps_dir.mkdir(parents=True, exist_ok=True)
        legacy_snap = {
            "profile_name": "旧快照",
            "own_box": [37, 99261],
            "heroes": {},
            "preset": "fast_rush",
            "llm_settings": {
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini",
                "api_key": "sk-legacy-leaked-in-snapshot-12345",
            },
        }
        (snaps_dir / "20261221_000000_000_legacy.json").write_text(
            json.dumps(legacy_snap, ensure_ascii=False), encoding="utf-8"
        )
        cls.server, cls.ctx = create_server(host="127.0.0.1", port=0, data_dir=cls.tmp.name)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _req(self, path: str, method: str = "GET", body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_per_endpoint_key_isolation_and_secret_free_snapshots(self) -> None:
        tmp_root = Path(self.tmp.name)
        legacy_file = tmp_root / "snapshots" / "20261221_000000_000_legacy.json"
        self.assertNotIn("sk-legacy-leaked-in-snapshot-12345", legacy_file.read_text(encoding="utf-8"))

        boot = self._req("/api/bootstrap")
        prof = boot["profile"]

        # 1. Save an API key for Service A (OpenAI)
        secret_a = "sk-service-A-secret-99999"
        prof["llm_settings"] = {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key": secret_a,
        }
        r1 = self._req("/api/profile", "POST", {"profile": prof, "reason": "set_key_a"})
        self.assertTrue(r1["profile"]["llm_settings"]["has_api_key"])
        self.assertEqual(r1["profile"]["llm_settings"]["api_key"], "")

        # Verify plaintext secret NEVER appears in user_profile.json, any snapshot, OR llm_credentials.json!
        for p in tmp_root.rglob("*.json"):
            self.assertNotIn(secret_a, p.read_text(encoding="utf-8"), f"Plaintext key leaked in {p.name}")

        # 2. Switch to Service B (DeepSeek) with blank api_key -> MUST NOT inherit Service A's key!
        prof_b = r1["profile"]
        prof_b["llm_settings"] = {
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
        }
        r2 = self._req("/api/profile", "POST", {"profile": prof_b, "reason": "switch_to_b"})
        self.assertFalse(r2["profile"]["llm_settings"]["has_api_key"])
        loaded_b = self.ctx.store.load()
        self.assertEqual(loaded_b.llm_settings["api_key"], "")

        # 3. Switch back to Service A with blank api_key -> Service A still remembers its own isolated key
        prof_a_again = r2["profile"]
        prof_a_again["llm_settings"] = {
            "base_url": "https://api.openai.com/v1/",
            "model": "gpt-4o",
            "api_key": "",
        }
        r3 = self._req("/api/profile", "POST", {"profile": prof_a_again, "reason": "back_to_a"})
        self.assertTrue(r3["profile"]["llm_settings"]["has_api_key"])
        self.assertEqual(self.ctx.store.load().llm_settings["api_key"], secret_a)
        snap_while_key_active = r3["snapshot_id"]

        # 4. Click "退回纯本地并清密钥" (clear_api_key=True) -> wipes all credentials; rollback MUST NOT resurrect key!
        prof_clear = r3["profile"]
        prof_clear["preset"] = "steady_turtle"
        prof_clear["llm_settings"] = {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key": "",
            "clear_api_key": True,
        }
        r4 = self._req("/api/profile", "POST", {"profile": prof_clear, "reason": "llm_clear"})
        self.assertFalse(r4["profile"]["llm_settings"]["has_api_key"])
        self.assertFalse((tmp_root / "llm_credentials.json").exists())

        rb = self._req("/api/profile/rollback", "POST", {"snapshot_id": snap_while_key_active})
        self.assertFalse(rb["profile"]["llm_settings"]["has_api_key"])
        self.assertEqual(self.ctx.store.load().llm_settings["api_key"], "")

    def test_frontend_vision_atomicity_and_raw_slot_calibration_in_node(self) -> None:
        app_js = Path(__file__).resolve().parents[1] / "web" / "app.js"
        # Syntax check + headless DOM harness test of applyVisionResponse & applyHeroFix
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');

const els = {};
function makeEl(id) {
  return {
    id, value: '', textContent: '', innerHTML: '', hidden: false, open: false, placeholder: '',
    dataset: {}, style: {},
    classList: { toggle() {}, add() {}, remove() {} },
    setAttribute() {}, addEventListener() {},
    showModal() { this.open = true; }, close() { this.open = false; }, focus() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
}
const doc = {
  getElementById(id) { if (!els[id]) els[id] = makeEl(id); return els[id]; },
  querySelectorAll() { return []; },
  addEventListener(ev, fn) { if (ev === 'DOMContentLoaded') fn(); },
};

const sampleBox0 = [37,99261,99290,99287,99291,99293,99272,99283,99281,99285,99237,99292,99273,99225,99294];
const sampleBox1 = [99279,99216,99225,99287,99251,99281,99261,99278,99290,99244,99293,99283,99285,99272,99237];
const rules = Array.from({length: 20}, (_, i) => ({
  sequence: i + 1,
  active_side: i % 2,
  target_side: (i + 1) % 2,
  action_type: (i % 3 === 0) ? 'Ban' : 'Pick',
  target_count: 1,
}));

const calls = [];
let nextVisionRes = null;

async function fakeFetch(url, opts) {
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  calls.push({ url, body });
  if (url === '/api/bootstrap') {
    return {
      ok: true, status: 200,
      async json() {
        return {
          pack: { pack_id: 'open-bp-pack', version: '1.0' },
          profile: { own_box: sampleBox0.slice(), heroes: {}, llm_settings: { base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', has_api_key: false } },
          vision: { available: true, templates: [] },
          desktop: { enabled: false, on_top: false },
          catalog: {
            maps: { '11': '激斗空舰', '13': '环流孤丘' },
            heroes: Object.fromEntries([...sampleBox0, ...sampleBox1].map((h) => [String(h), 'H' + h])),
            samples: [{ map: 11, side: 0, boxes: [sampleBox0, sampleBox1], steps: [] }],
          },
          rules,
          weight_heroes: sampleBox0,
          snapshots: [],
        };
      }
    };
  }
  if (url === '/api/vision/windows') {
    return { ok: true, status: 200, async json() { return { windows: [{ hwnd: 101, title: '梦幻模拟战', is_game: true, minimized: false, size: [1280, 720] }] }; } };
  }
  if (url === '/api/vision/recognize') {
    return { ok: true, status: 200, async json() { return nextVisionRes; } };
  }
  if (url === '/api/solve') {
    return { ok: true, status: 200, async json() { return { ok: true, result: { basic: { own: sampleBox0.slice(0,5) }, advanced: { own: sampleBox0.slice(0,5) } } }; } };
  }
  if (url === '/api/vision/calibrate') {
    return { ok: true, status: 200, async json() { return { ok: true, templates: [body.hero_id] }; } };
  }
  return { ok: true, status: 200, async json() { return { ok: true }; } };
}

const sandbox = { document: doc, fetch: fakeFetch, setTimeout: () => 1, clearTimeout() {}, FileReader: function(){}, Math, Number, String, Boolean, Array, Object, Set, JSON, Promise, console };
vm.runInNewContext(code, sandbox);

(async () => {
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  calls.length = 0;

  // Test Issue 1A: Failed symmetry anchor (<4 matched) MUST NOT call /api/solve and MUST disable stale advice!
  nextVisionRes = {
    ok: true, window: { hwnd: 101 }, symmetry_audit: { ok: false },
    sides: { '0': [], '1': [] }, raw_base64: 'data:image/png;base64,AAAA',
  };
  await els['btn-oneclick-capture'].onclick();
  if (calls.some((c) => c.url === '/api/solve')) throw new Error('Should NOT call /api/solve on failed anchor!');
  if (!els['solve-output'].innerHTML.includes('旧建议已停用')) throw new Error('Missing stale advice warning!');

  // Test Issue 1B: Single-side partial recognition MUST NOT mix old sample box with new side!
  calls.length = 0;
  const fullSide1 = sampleBox1.map((h, i) => ({ slot: i, status: 'available', matched: true, hero_id: h }));
  nextVisionRes = {
    ok: true, window: { hwnd: 101 }, symmetry_audit: { ok: true },
    detected_map_id: 13, detected_own_side: 1, inferred_sequence: 1,
    picked_counts: [0, 0], banned_counts: [0, 0],
    sides: { '0': [], '1': fullSide1 }, raw_base64: 'data:image/png;base64,BBBB',
  };
  await els['btn-oneclick-capture'].onclick();
  if (calls.some((c) => c.url === '/api/solve')) throw new Error('Should NOT auto-solve when only 1 side recognized!');

  // Test Issue 4: Slot 0 unrecognized skin while slots 1..14 matched -> fixing the unrecognized skin MUST calibrate raw slot 0 (never slot 14)!
  calls.length = 0;
  let capturedTiles0 = [];
  const roster0El = doc.getElementById('roster-0');
  roster0El.querySelectorAll = () => capturedTiles0;
  Object.defineProperty(roster0El, 'innerHTML', {
    set(html) {
      this._html = html;
      const re = /data-side="(\d+)" data-slot="(\d+)" data-hid="(\d+)"/g;
      capturedTiles0 = [];
      let m;
      while ((m = re.exec(html)) !== null) {
        capturedTiles0.push({ dataset: { side: m[1], slot: m[2], hid: m[3] } });
      }
    },
    get() { return this._html || ''; }
  });
  let fixOptions = [];
  const fixGridEl = doc.getElementById('fix-hero-grid');
  fixGridEl.querySelectorAll = () => fixOptions;
  Object.defineProperty(fixGridEl, 'innerHTML', {
    set(html) {
      this._html = html;
      const re = /data-pick-hid="(\d+)"/g;
      fixOptions = [];
      let m;
      while ((m = re.exec(html)) !== null) {
        fixOptions.push({ dataset: { pickHid: m[1] } });
      }
    },
    get() { return this._html || ''; }
  });

  // Side 0: 1 hero already picked (37 in picked column, stamped at raw slot 5), raw slot 0 is UNMATCHED skin, remaining slots matched!
  const side0Slots = sampleBox0.map((h, i) => {
    if (i === 0) return { slot: 0, status: 'available', matched: false, hero_id: 0 };
    if (i === 5) return { slot: 5, status: 'picked', matched: true, hero_id: 37 };
    return { slot: i, status: 'available', matched: true, hero_id: h };
  });
  nextVisionRes = {
    ok: true, window: { hwnd: 101 }, symmetry_audit: { ok: true },
    detected_map_id: 13, detected_own_side: 1, inferred_sequence: 4,
    picked_counts: [1, 1], banned_counts: [1, 1],
    picked_heroes: { '0': [37], '1': [sampleBox1[0]] },
    sides: {
      '0': side0Slots.map((s, idx) => idx === 14 ? { slot: 14, status: 'banned', matched: false, hero_id: 0 } : s),
      '1': fullSide1.map((s, idx) => idx === 0 ? { ...s, status: 'picked' } : (idx === 14 ? { slot: 14, status: 'banned', matched: false, hero_id: 0 } : s)),
    },
    raw_base64: 'data:image/png;base64,CCCC',
  };
  await els['btn-oneclick-capture'].onclick();
  if (!calls.some((c) => c.url === '/api/solve')) throw new Error('Should call /api/solve when both sides recognized!');

  // Find the unmatched skin tile (>=900000 and <920000) in roster-0: note its display slot is 1 (shifted after picked hero 37!), while its rawSlot in screenshot is 0!
  const skinTile = capturedTiles0.find((t) => Number(t.dataset.hid) >= 900000 && Number(t.dataset.hid) < 920000);
  if (!skinTile) throw new Error('Expected unmatched skin tile in roster-0');
  if (Number(skinTile.dataset.slot) !== 1) throw new Error('Expected shifted display slot=1, got ' + skinTile.dataset.slot);

  calls.length = 0;
  skinTile.onclick();
  // Pick hero 99244 (not in Side 0) to fix that skin tile!
  const pick99244 = fixOptions.find((o) => Number(o.dataset.pickHid) === 99244) || fixOptions[0];
  await pick99244.onclick();

  const calCall = calls.find((c) => c.url === '/api/vision/calibrate');
  if (!calCall) throw new Error('Expected /api/vision/calibrate call for clean available skin slot!');
  if (calCall.body.slot !== 0) {
    throw new Error('BUG 4 REGRESSION: calibrated wrong slot ' + calCall.body.slot + ' instead of rawSlot 0!');
  }

  // Also verify clicking the already-picked tile (display slot 0, stamped in scroll) fixes board ONLY and does NOT corrupt template!
  calls.length = 0;
  els['btn-toggle-fix'].onclick({ preventDefault(){}, stopPropagation(){} });
  capturedTiles0[0].onclick();
  await fixOptions[0].onclick();
  if (calls.some((c) => c.url === '/api/vision/calibrate')) {
    throw new Error('Stamped picked slot MUST NOT auto-save template!');
  }

  // Test sticky current-match lock & set-difference ban inference across subsequent screenshots!
  const roster1El = doc.getElementById('roster-1');
  let capturedTiles1 = [];
  roster1El.querySelectorAll = () => capturedTiles1;
  Object.defineProperty(roster1El, 'innerHTML', {
    set(html) {
      this._html = html;
      const re = /data-side="(\d+)" data-slot="(\d+)" data-hid="(\d+)"/g;
      capturedTiles1 = [];
      let m;
      while ((m = re.exec(html)) !== null) {
        capturedTiles1.push({ dataset: { side: m[1], slot: m[2], hid: m[3] } });
      }
    },
    get() { return this._html || ''; }
  });

  // Reset & capture Turn 1 where Side 1 slot 0 is misrecognized/unmatched; fix it to 99279 and verify Side 1 locks
  els['btn-reset-steps'].onclick();
  const s0_clean = sampleBox0.map((h, i) => ({ slot: i, status: 'available', matched: true, hero_id: h }));
  const s1_t1 = sampleBox1.map((h, i) => i === 0 ? { slot: 0, status: 'available', matched: false, hero_id: 0 } : { slot: i, status: 'available', matched: true, hero_id: h });
  nextVisionRes = {
    ok: true, window: { hwnd: 101 }, symmetry_audit: { ok: true },
    detected_map_id: 13, detected_own_side: 1, inferred_sequence: 1,
    picked_counts: [0, 0], banned_counts: [0, 0],
    picked_heroes: { '0': [], '1': [] },
    sides: { '0': s0_clean, '1': s1_t1 },
    raw_base64: 'data:image/png;base64,DDDD',
  };
  await els['btn-oneclick-capture'].onclick();
  // Lock both sides via fix on Side 1 slot 0 -> hero 99279 (already in sampleBox1[0], excluded by unmatched)
  capturedTiles1[0].onclick();
  const pick99279 = fixOptions.find((o) => Number(o.dataset.pickHid) === 99279);
  if (!pick99279) throw new Error('Expected 99279 in fix options');
  await pick99279.onclick();

  // Turn 3 screenshot: sampleBox1[0] (99279) is now banned under red stamp, and slot 1 is unmatched!
  const s1_t3 = sampleBox1.map((h, i) => {
    if (i === 1) return { slot: 1, status: 'available', matched: false, hero_id: 0 };
    if (i === 14) return { slot: 14, status: 'banned', matched: false, hero_id: 0 };
    return { slot: i, status: 'available', matched: true, hero_id: h };
  });
  calls.length = 0;
  nextVisionRes = {
    ok: true, window: { hwnd: 101 }, symmetry_audit: { ok: true },
    detected_map_id: 13, detected_own_side: 1, inferred_sequence: 3,
    picked_counts: [0, 0], banned_counts: [0, 1],
    picked_heroes: { '0': [], '1': [] },
    sides: { '0': s0_clean, '1': s1_t3 },
    raw_base64: 'data:image/png;base64,EEEE',
  };
  await els['btn-oneclick-capture'].onclick();
  const solveCall = calls.find((c) => c.url === '/api/solve');
  if (!solveCall) throw new Error('Expected /api/solve on Turn 3 locked screenshot');
  const box1After = solveCall.body.state.boxes[1];
  if (!box1After.includes(99279)) throw new Error('Locked roster lost manually fixed hero 99279!');
  if (box1After.some((h) => h >= 900000)) throw new Error('Locked roster should NOT contain anonymous placeholders: ' + JSON.stringify(box1After));
  console.log('NODE_HARNESS_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", harness, str(app_js)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node frontend harness failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn("NODE_HARNESS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
