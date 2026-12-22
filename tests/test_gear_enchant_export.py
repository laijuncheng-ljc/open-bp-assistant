from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from open_bp.evaluator import PersonalizedEvaluator
from open_bp.knowledge import load_knowledge_pack, verify_pack_integrity
from open_bp.profile import HeroConfig, UserProfile, make_default_profile
from open_bp.server import create_server
from open_bp.state import SLOT_STRIDE


class TestGearEnchantAndExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_knowledge_pack(verify_hashes=True)

    def _build_ev(self, map_id: int, sample: dict, profile) -> tuple[PersonalizedEvaluator, tuple[int, ...], tuple[int, ...]]:
        entries = {}
        for side in (0, 1):
            for idx, hid in enumerate(sample["boxes"][side]):
                entries[side * SLOT_STRIDE + idx] = {"slot_id": side * SLOT_STRIDE + idx, "hero_id": hid}
        ev = PersonalizedEvaluator(entries, map_id, sample["side"], self.pack, profile)
        own_five = tuple(ev.box[sample["side"]][:5])
        enemy_five = tuple(ev.box[1 - sample["side"]][:5])
        return ev, own_five, enemy_five

    def test_pack_contains_11_enchants_and_passes_integrity(self) -> None:
        res = verify_pack_integrity(self.pack.pack_dir)
        self.assertTrue(res["ok"])
        enchants = [v for v in self.pack.variants if v.get("category") == "enchant"]
        self.assertEqual(len(enchants), 11)
        for v in self.pack.variants:
            self.assertTrue(bool(v.get("short_label")), f"Missing short_label for {v.get('variant_id')}")
            if v.get("category") == "enchant":
                self.assertEqual(v.get("exclusive_group"), "enchant_key")
        for vid in (
            "enchant_breeze", "enchant_full_moon", "enchant_clock", "enchant_rough_sea",
            "enchant_magic", "enchant_thorns", "enchant_steel", "enchant_hard_rock",
            "enchant_tree", "enchant_crystal", "enchant_ice",
            "tiara_wind", "head_anti_aoe", "weapon_range_staff", "weapon_burst_breaker",
            "acc_boots", "perfume_utility", "anti_silence_accessory", "acc_burst_emblem", "acc_survival_guard",
        ):
            self.assertIn(vid, self.pack.variants_by_id)

    def test_map_and_tolerance_gear_enchant_scoring_and_antisymmetry(self) -> None:
        sample = self.pack.sample_draft(0)
        own_box = list(sample["boxes"][sample["side"]])

        p_rush = make_default_profile(self.pack)
        p_rush.own_box = list(own_box)
        p_rush.tolerance = 0.88
        p_rush.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        p_rush.heroes[str(own_box[0])].variants = ["tiara_wind", "enchant_breeze", "acc_boots"]
        p_rush.heroes[str(own_box[1])].variants = ["enchant_rough_sea"]

        p_poke = make_default_profile(self.pack)
        p_poke.own_box = list(own_box)
        p_poke.tolerance = 0.88
        p_poke.heroes = {str(h): HeroConfig(tier="playable", star=6) for h in own_box}
        p_poke.heroes[str(own_box[0])].variants = ["weapon_range_staff", "enchant_clock"]
        p_poke.heroes[str(own_box[1])].variants = ["enchant_magic"]

        # On rush map (11), rush gear gets map bonus while poke gear does not.
        ev_rush_m11, own_five, enemy_five = self._build_ev(11, sample, p_rush)
        ev_poke_m11, _, _ = self._build_ev(11, sample, p_poke)
        self.assertAlmostEqual(ev_rush_m11.compare(own_five, enemy_five), -ev_rush_m11.compare(enemy_five, own_five), places=10)
        diff_rush_map = ev_rush_m11.compare(own_five, enemy_five) - ev_poke_m11.compare(own_five, enemy_five)

        # On choke/poke map (13), poke gear gets map bonus while rush gear does not.
        ev_rush_m13, _, _ = self._build_ev(13, sample, p_rush)
        ev_poke_m13, _, _ = self._build_ev(13, sample, p_poke)
        self.assertAlmostEqual(ev_poke_m13.compare(own_five, enemy_five), -ev_poke_m13.compare(enemy_five, own_five), places=10)
        diff_poke_map = ev_poke_m13.compare(own_five, enemy_five) - ev_rush_m13.compare(own_five, enemy_five)

        self.assertGreater(diff_rush_map + diff_poke_map, 0.0)

        # Steady (basic, low tolerance) must favor stable_stat over high_variance relative to ceiling (advanced, high tolerance).
        p_steady_gear = make_default_profile(self.pack)
        p_steady_gear.own_box = list(own_box)
        p_steady_gear.heroes = {str(h): HeroConfig(tier="playable", star=6, variants=["enchant_steel"]) for h in own_box}
        p_var_gear = make_default_profile(self.pack)
        p_var_gear.own_box = list(own_box)
        p_var_gear.heroes = {str(h): HeroConfig(tier="playable", star=6, variants=["enchant_breeze"]) for h in own_box}

        p_steady_gear.tolerance = 0.12
        p_var_gear.tolerance = 0.12
        ev_s_low, own_f, en_f = self._build_ev(11, sample, p_steady_gear)
        ev_v_low, _, _ = self._build_ev(11, sample, p_var_gear)
        gap_low = ev_s_low.compare(own_f, en_f) - ev_v_low.compare(own_f, en_f)

        p_steady_gear.tolerance = 0.88
        p_var_gear.tolerance = 0.88
        ev_s_high, _, _ = self._build_ev(11, sample, p_steady_gear)
        ev_v_high, _, _ = self._build_ev(11, sample, p_var_gear)
        gap_high = ev_s_high.compare(own_f, en_f) - ev_v_high.compare(own_f, en_f)

        self.assertGreater(gap_low, gap_high)

    def test_http_export_import_and_auto_gear_keep_secrets_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server, ctx = create_server(host="127.0.0.1", port=0, data_dir=tmp)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def req(path: str, method: str = "GET", body: dict | None = None):
                    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
                    headers = {"Content-Type": "application/json"} if data is not None else {}
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                    with urllib.request.urlopen(r, timeout=10) as resp:
                        return resp.read().decode("utf-8"), dict(resp.headers.items())

                boot_txt, _ = req("/api/bootstrap")
                prof = json.loads(boot_txt)["profile"]
                own = list(prof["own_box"])
                secret_key = "sk-never-export-this-secret-88888"

                # Set API key + customize hero 0, clear variants on others so auto-gear only fills empty heroes.
                prof["llm_settings"] = {
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-4o-mini",
                    "api_key": secret_key,
                }
                for i, hid in enumerate(own):
                    prof["heroes"][str(hid)] = {
                        "tier": "core" if i == 0 else "playable",
                        "star": 6,
                        "variants": ["enchant_thorns", "acc_survival_guard"] if i == 0 else [],
                        "note": "主力反伤" if i == 0 else "",
                    }
                req("/api/profile", "POST", {"profile": prof, "reason": "setup"})

                # 1. Auto-gear fills empty heroes WITHOUT overwriting hero 0.
                ag_txt, _ = req("/api/profile/auto-gear", "POST", {"overwrite": False})
                ag = json.loads(ag_txt)
                self.assertTrue(ag["ok"])
                self.assertEqual(ag["filled_count"], len(own) - 1)
                self.assertEqual(ag["profile"]["heroes"][str(own[0])]["variants"], ["enchant_thorns", "acc_survival_guard"])

                # 2. Export produces readable portable JSON with zero API key / llm_settings leakage.
                exp_txt, exp_hdrs = req("/api/profile/export")
                self.assertIn("attachment", exp_hdrs.get("Content-Disposition", ""))
                self.assertNotIn(secret_key, exp_txt)
                self.assertNotIn("llm_settings", exp_txt)
                exp = json.loads(exp_txt)
                self.assertEqual(exp["export_format"], "open-bp-box-v1")
                self.assertEqual(exp["heroes"][str(own[0])]["tier_label"], "偏好")
                self.assertIn("荆棘", "".join(exp["heroes"][str(own[0])]["variant_labels"]))

                # 3. Modify box locally, then import exported JSON -> restores box & gear while preserving local secret!
                modified = dict(ag["profile"])
                modified["own_box"] = own[:5]
                modified["preset"] = "fast_rush"
                req("/api/profile", "POST", {"profile": modified, "reason": "mutate"})

                imp_txt, _ = req("/api/profile/import", "POST", {"data": exp})
                imp = json.loads(imp_txt)
                self.assertTrue(imp["ok"])
                self.assertEqual(len(imp["profile"]["own_box"]), len(own))
                self.assertEqual(imp["profile"]["heroes"][str(own[0])]["variants"], ["enchant_thorns", "acc_survival_guard"])
                self.assertTrue(imp["profile"]["llm_settings"]["has_api_key"])
                self.assertEqual(ctx.store.load().llm_settings["api_key"], secret_key)
                self.assertTrue(any("import" in s["id"] for s in imp["snapshots"]))

                # 4. Backend exclusive_group deduplication (dog_boots & acc_boots share accessory_key; enchants share enchant_key)
                dup_payload = dict(exp)
                dup_payload["heroes"] = dict(exp["heroes"])
                dup_payload["heroes"]["37"] = {
                    "tier": "core",
                    "star": 6,
                    "variants": ["enchant_breeze", "enchant_clock", "dog_boots", "acc_boots", "butterfly_range_staff"],
                    "note": "去重测试",
                }
                dup_txt, _ = req("/api/profile/import", "POST", {"data": dup_payload})
                dup_res = json.loads(dup_txt)
                self.assertEqual(dup_res["profile"]["heroes"]["37"]["variants"], ["enchant_clock", "acc_boots"])

                prof_from_dict = UserProfile.from_dict(
                    {"own_box": [37], "heroes": {"37": {"variants": ["dog_boots", "dog_perfume", "enchant_breeze", "enchant_full_moon"]}}},
                    self.pack,
                )
                self.assertEqual(prof_from_dict.heroes["37"].variants, ["dog_perfume", "enchant_full_moon"])

                # 5. Reject invalid/empty import JSON with HTTP 400 without wiping current box!
                box_before = list(dup_res["profile"]["own_box"])
                for bad_json in ({}, {"foo": 1}, {"own_box": [], "heroes": {}}):
                    with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                        req("/api/profile/import", "POST", {"data": bad_json})
                    self.assertEqual(ctx_err.exception.code, 400)
                self.assertEqual(ctx.store.load().own_box, box_before)
            finally:
                server.shutdown()
                server.server_close()

    def test_frontend_iconic_dedupe_flush_race_and_preset_autosave_in_node(self) -> None:
        app_js = Path(__file__).resolve().parents[1] / "web" / "app.js"
        variants_json = self.pack.pack_dir / "variants.json"
        presets_json = self.pack.pack_dir / "presets.json"
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const variantsDoc = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const presetsDoc = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));

const els = {};
function makeEl(id) {
  const el = {
    id, value: '', textContent: '', hidden: false, open: false, placeholder: '',
    dataset: {}, style: {}, _html: '', _qsa: {},
    classList: { toggle() {}, add() {}, remove() {} },
    setAttribute() {}, addEventListener() {},
    showModal() { this.open = true; }, close() { this.open = false; }, focus() {},
    querySelector() { return null; },
    querySelectorAll(sel) { return this._qsa[sel] || []; },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return this._html; },
    set(val) {
      this._html = String(val || '');
      if (id === 'hero-editor') {
        const btns = [];
        const re = /data-toggle-vid="([^"]+)"/g;
        let m;
        while ((m = re.exec(this._html)) !== null) {
          btns.push({ dataset: { toggleVid: m[1] } });
        }
        this._qsa['button[data-toggle-vid]'] = btns;
        const combos = [];
        const cre = /data-combo-idx="(\d+)"/g;
        while ((m = cre.exec(this._html)) !== null) {
          combos.push({ dataset: { comboIdx: m[1] } });
        }
        this._qsa['button[data-combo-idx]'] = combos;
      } else if (id === 'cfg-gear-brush-bar') {
        const btns = [];
        const re = /data-gear-brush="([^"]+)"/g;
        let m;
        while ((m = re.exec(this._html)) !== null) {
          btns.push({ dataset: { gearBrush: m[1] } });
        }
        this._qsa['[data-gear-brush]'] = btns;
      } else if (id === 'cfg-own-grid') {
        const tiles = [];
        const re = /data-box-hid="(\d+)"/g;
        let m;
        while ((m = re.exec(this._html)) !== null) {
          tiles.push({ dataset: { boxHid: m[1] } });
        }
        this._qsa['[data-box-hid]'] = tiles;
      } else if (id === 'preset-list') {
        const btns = [];
        const re = /data-preset="([^"]+)"/g;
        let m;
        while ((m = re.exec(this._html)) !== null) {
          btns.push({ dataset: { preset: m[1] } });
        }
        this._qsa['.preset-btn'] = btns;
      }
    },
  });
  return el;
}

const doc = {
  getElementById(id) { if (!els[id]) els[id] = makeEl(id); return els[id]; },
  querySelectorAll() { return []; },
  addEventListener(ev, fn) { if (ev === 'DOMContentLoaded') fn(); },
};

const sampleBox0 = [37,99261,99290,99287,99291,99293,99272,99283,99281,99285,99237,99292,99273,99225,99294];
const sampleBox1 = [99279,99216,99225,99287,99251,99281,99261,99278,99290,99244,99293,99283,99285,99272,99237];
let serverProfile = {
  own_box: sampleBox0.slice(),
  heroes: { '37': { tier: 'playable', star: 6, variants: [], note: '' }, '99261': { tier: 'playable', star: 6, variants: [], note: '' } },
  preset: 'balanced',
  must_ban: [],
  rules_overlay: [],
  llm_settings: { base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', has_api_key: false },
};
const calls = [];
async function fakeFetch(url, opts) {
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  calls.push({ url, body });
  if (url === '/api/bootstrap') {
    return {
      ok: true, status: 200,
      async json() {
        return {
          pack: { pack_id: 'open-bp-pack', version: '1.0' },
          profile: JSON.parse(JSON.stringify(serverProfile)),
          vision: { available: true, templates: [] },
          desktop: { enabled: false, on_top: false },
          variants: variantsDoc.variants,
          hero_profiles: variantsDoc.hero_profiles,
          presets: presetsDoc.presets,
          catalog: {
            maps: { '11': '激斗空舰', '13': '环流孤丘' },
            heroes: Object.fromEntries([...sampleBox0, ...sampleBox1].map((h) => [String(h), 'H' + h])),
            samples: [{ map: 11, side: 0, boxes: [sampleBox0, sampleBox1], steps: [] }],
          },
          rules: Array.from({length: 20}, (_, i) => ({ sequence: i+1, active_side: i%2, target_side: (i+1)%2, action_type: i%3===0?'Ban':'Pick', target_count: 1 })),
          weight_heroes: sampleBox0,
          snapshots: [],
        };
      },
    };
  }
  if (url === '/api/profile') {
    serverProfile = JSON.parse(JSON.stringify(body.profile));
    return { ok: true, status: 200, async json() { return { ok: true, profile: JSON.parse(JSON.stringify(serverProfile)), snapshots: [] }; } };
  }
  if (url === '/api/solve') {
    return { ok: true, status: 200, async json() { return { ok: true, result: { basic: { own: sampleBox0.slice(0,5) }, advanced: { own: sampleBox0.slice(0,5) } } }; } };
  }
  if (url === '/api/vision/windows') {
    return { ok: true, status: 200, async json() { return { windows: [] }; } };
  }
  return { ok: true, status: 200, async json() { return { ok: true }; } };
}

let timerCount = 0;
const sandbox = {
  document: doc, fetch: fakeFetch,
  setTimeout: () => { timerCount += 1; return timerCount; },
  clearTimeout() {},
  FileReader: function(){},
  Math, Number, String, Boolean, Array, Object, Set, Map, JSON, Promise, console,
};
vm.runInNewContext(code, sandbox);

(async () => {
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  // Switch to config view (selectedHeroId defaults to 37 古巨拉)
  await els['tab-view-config'].onclick();
  const dogVids = els['hero-editor'].querySelectorAll('button[data-toggle-vid]').map((b) => b.dataset.toggleVid);
  if (!dogVids.includes('dog_boots') || !dogVids.includes('dog_perfume')) throw new Error('Missing dog iconic variants: ' + dogVids);
  if (dogVids.includes('acc_boots') || dogVids.includes('perfume_utility')) throw new Error('Duplicate generic variants shown on dog: ' + dogVids);

  // Lock acc_boots gear brush & click 古巨拉 -> MUST resolve to dog_boots!
  calls.length = 0;
  const accBrush = els['cfg-gear-brush-bar'].querySelectorAll('[data-gear-brush]').find((b) => b.dataset.gearBrush === 'acc_boots');
  if (!accBrush) throw new Error('Missing acc_boots brush pill');
  accBrush.onclick();
  const dogTile = els['cfg-own-grid'].querySelectorAll('[data-box-hid]').find((t) => t.dataset.boxHid === '37');
  dogTile.onclick();

  // Immediately switch back to BP tab WITHOUT waiting for 320ms debounce -> MUST flush /api/profile BEFORE /api/solve!
  await els['tab-view-bp'].onclick();
  const profIdx = calls.findIndex((c) => c.url === '/api/profile');
  const solveIdx = calls.findIndex((c) => c.url === '/api/solve');
  if (profIdx < 0 || solveIdx < 0 || profIdx > solveIdx) {
    throw new Error('Race condition: expected /api/profile before /api/solve, got calls=' + JSON.stringify(calls.map((c) => c.url)));
  }
  const savedDogVars = calls[profIdx].body.profile.heroes['37'].variants;
  if (!savedDogVars.includes('dog_boots') || savedDogVars.includes('acc_boots')) {
    throw new Error('Expected acc_boots brush on dog to save dog_boots, got ' + JSON.stringify(savedDogVars));
  }

  // Verify 蝴姆巴巴 (99261) hides duplicate weapon_range_staff & weapon_burst_breaker
  await els['tab-view-config'].onclick();
  accBrush.onclick(); // unlock gear brush
  const bflyTile = els['cfg-own-grid'].querySelectorAll('[data-box-hid]').find((t) => t.dataset.boxHid === '99261');
  bflyTile.onclick();
  const bflyVids = els['hero-editor'].querySelectorAll('button[data-toggle-vid]').map((b) => b.dataset.toggleVid);
  if (!bflyVids.includes('butterfly_range_staff') || !bflyVids.includes('butterfly_burst')) throw new Error('Missing butterfly iconic variants: ' + bflyVids);
  if (bflyVids.includes('weapon_range_staff') || bflyVids.includes('weapon_burst_breaker')) throw new Error('Duplicate generic weapon pills on butterfly: ' + bflyVids);

  // Verify clicking a preset schedules auto-save and flushes cleanly!
  calls.length = 0;
  const presetBtn = els['preset-list'].querySelectorAll('.preset-btn')[1];
  presetBtn.onclick();
  await els['tab-view-bp'].onclick();
  if (!calls.some((c) => c.url === '/api/profile' && c.body.reason === 'set_preset')) {
    throw new Error('Expected preset click to auto-save!');
  }
  console.log('SELF_AUDIT_NODE_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", harness, str(app_js), str(variants_json), str(presets_json)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node self-audit harness failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertIn("SELF_AUDIT_NODE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
