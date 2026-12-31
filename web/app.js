/* Open BP Assistant - Slim Vertical Sidebar HUD (Only 基础 & 进阶) */
(() => {
  const $ = (id) => document.getElementById(id);

  let boot = null;
  let profile = null;
  let selectedHeroId = null;
  let draftState = null;
  let pendingTargets = [];
  let lastVisionImageB64 = null;
  let lastEffectiveLayout = null;
  let detectedWindows = [];
  let templateSet = new Set();
  let fixMode = false;
  let fixTarget = null;
  let activeView = 'bp';
  let activeBrushTier = null; // null = click cycles tag; or 'core' | 'playable' | 'fallback' | 'pure_bait'
  let activeGearBrush = null; // variant_id for 1-click enchant/gear paint across the 15-hero box
  let activePoolFilter = 'hot';
  let autoSaveTimer = null;
  let pendingAutoSaveReason = null;
  let currentVisionFrameId = 0;
  let draftSlotOrigins = [Array(15).fill(null), Array(15).fill(null)];
  const CURRENT_MATCH_KEY = 'open_bp_current_match_v1';
  let heartbeatStarted = false;
  let matchRosterMemory = [
    { locked: false, ids: [], fixedRawSlots: {} },
    { locked: false, ids: [], fixedRawSlots: {} },
  ];
  const capturedSideCache = { 0: { ids: null, hits: 0 }, 1: { ids: null, hits: 0 } };

  function startDesktopHeartbeat() {
    if (heartbeatStarted) return;
    heartbeatStarted = true;
    const ping = () => {
      try {
        fetch('/api/ping', { cache: 'no-store' }).catch(() => {});
      } catch {
        // Ignore transient network errors during shutdown/reload.
      }
    };
    if (typeof setInterval === 'function') {
      setInterval(ping, 3000);
    }
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('pagehide', () => {
        try {
          if (typeof navigator !== 'undefined' && typeof navigator.sendBeacon === 'function') {
            navigator.sendBeacon('/api/desktop/bye', '');
          }
        } catch {
          // Ignore beacon errors.
        }
      });
    }
  }

  function resetMatchRosterMemory(side = null) {
    const empty = () => ({ locked: false, ids: [], fixedRawSlots: {} });
    if (side === 0 || side === 1) {
      matchRosterMemory[side] = empty();
    } else {
      matchRosterMemory = [empty(), empty()];
    }
    renderLockMatchButton();
  }

  function renderLockMatchButton() {
    const btn = $('btn-lock-match');
    if (!btn) return;
    const anyLocked = Boolean((matchRosterMemory[0] && matchRosterMemory[0].locked) || (matchRosterMemory[1] && matchRosterMemory[1].locked));
    const bothLocked = Boolean(matchRosterMemory[0] && matchRosterMemory[0].locked && matchRosterMemory[1] && matchRosterMemory[1].locked);
    btn.classList.toggle('active-lock', anyLocked);
    btn.textContent = bothLocked ? '已锁本局' : (anyLocked ? '半锁本局' : '锁本局');
    btn.title = anyLocked
      ? '已锁定当前对局盒子：后续截屏保留手动纠错并自动反推被禁英雄，点击解锁'
      : '锁定当前双方15人盒子，后续截屏只更新禁选不改英雄';
  }

  function persistCurrentMatch() {
    try {
      if (typeof localStorage === 'undefined' || !draftState) return;
      const anyLocked = Boolean(matchRosterMemory[0].locked || matchRosterMemory[1].locked);
      if (!anyLocked && !(draftState.steps && draftState.steps.length)) {
        localStorage.removeItem(CURRENT_MATCH_KEY);
        return;
      }
      localStorage.setItem(CURRENT_MATCH_KEY, JSON.stringify({
        draftState,
        matchRosterMemory,
        savedAt: Date.now(),
      }));
    } catch {
      // Ignore storage quota/privacy errors.
    }
  }

  function restoreCurrentMatch() {
    try {
      if (typeof localStorage === 'undefined') return false;
      const raw = localStorage.getItem(CURRENT_MATCH_KEY);
      if (!raw) return false;
      const saved = JSON.parse(raw);
      if (!saved || !saved.draftState || !Array.isArray(saved.draftState.boxes) || saved.draftState.boxes.length !== 2) {
        return false;
      }
      const b0 = saved.draftState.boxes[0];
      const b1 = saved.draftState.boxes[1];
      if (!Array.isArray(b0) || b0.length !== 15 || !Array.isArray(b1) || b1.length !== 15) return false;
      draftState = {
        map: Number(saved.draftState.map) || Number(Object.keys(boot.catalog.maps)[0]),
        side: saved.draftState.side === 1 ? 1 : 0,
        boxes: [b0.map(Number), b1.map(Number)],
        steps: Array.isArray(saved.draftState.steps) ? saved.draftState.steps.map((a) => (Array.isArray(a) ? a.map(Number) : [])) : [],
      };
      if (Array.isArray(saved.matchRosterMemory) && saved.matchRosterMemory.length === 2) {
        matchRosterMemory = [0, 1].map((i) => {
          const m = saved.matchRosterMemory[i] || {};
          return {
            locked: Boolean(m.locked && Array.isArray(m.ids) && m.ids.length === 15),
            ids: Array.isArray(m.ids) ? m.ids.map(Number).slice(0, 15) : [],
            fixedRawSlots: m.fixedRawSlots && typeof m.fixedRawSlots === 'object' ? { ...m.fixedRawSlots } : {},
          };
        });
      }
      return true;
    } catch {
      return false;
    }
  }

  function clearPersistedMatch() {
    try {
      if (typeof localStorage !== 'undefined') localStorage.removeItem(CURRENT_MATCH_KEY);
    } catch {
      // Ignore storage errors.
    }
  }

  const QUICK_GEAR_BRUSH_IDS = [
    'enchant_breeze', 'enchant_clock', 'enchant_full_moon', 'enchant_rough_sea',
    'enchant_thorns', 'tiara_wind', 'acc_boots', 'weapon_range_staff', 'anti_silence_accessory',
  ];

  function variantSpec(vid) {
    return (boot.variants || []).find((v) => v.variant_id === vid) || null;
  }

  function variantShortLabel(vid) {
    const spec = variantSpec(vid);
    if (!spec) return '';
    if (spec.short_label) return spec.short_label;
    return String(spec.label || vid).replace(/^[^·]*·\s*/, '').slice(0, 3);
  }

  function heroGearSummary(cfg) {
    const vids = (cfg && cfg.variants) || [];
    if (!vids.length) return '';
    const enchant = vids.find((v) => (variantSpec(v) || {}).category === 'enchant');
    const gear = vids.filter((v) => v !== enchant);
    const parts = [];
    if (enchant) parts.push(variantShortLabel(enchant));
    gear.slice(0, 1).forEach((v) => parts.push(variantShortLabel(v)));
    if (gear.length > 1) parts.push(`+${gear.length - 1}`);
    return parts.filter(Boolean).join('·');
  }

  function resolveIconicVariantId(hid, vid) {
    const h = Number(hid);
    if (h === 37 && vid === 'acc_boots') return 'dog_boots';
    if (h === 37 && vid === 'perfume_utility') return 'dog_perfume';
    if (h === 99261 && vid === 'weapon_range_staff') return 'butterfly_range_staff';
    if (h === 99261 && vid === 'weapon_burst_breaker') return 'butterfly_burst';
    return vid;
  }

  function toggleVariantOnHero(hid, vid, forceOn = null) {
    const resolvedVid = resolveIconicVariantId(hid, vid);
    const spec = variantSpec(resolvedVid);
    if (!spec) return false;
    if (!spec.universal && !(spec.applies_to_heroes || []).map(Number).includes(Number(hid))) {
      return false;
    }
    const cfg = heroConfig(hid);
    cfg.variants = Array.isArray(cfg.variants) ? cfg.variants.slice() : [];
    const hasNow = cfg.variants.includes(resolvedVid);
    const nextOn = forceOn === null ? !hasNow : Boolean(forceOn);
    if (nextOn) {
      if (spec.exclusive_group) {
        const sameGrp = new Set(
          (boot.variants || [])
            .filter((v) => v.exclusive_group === spec.exclusive_group)
            .map((v) => v.variant_id)
        );
        cfg.variants = cfg.variants.filter((x) => !sameGrp.has(x));
      }
      if (!cfg.variants.includes(resolvedVid)) cfg.variants.push(resolvedVid);
    } else {
      cfg.variants = cfg.variants.filter((x) => x !== resolvedVid);
    }
    return true;
  }

  function buildComboPresetsForHero(hid) {
    const hTags = new Set(((boot.hero_profiles && boot.hero_profiles[String(hid)]) || {}).tags || []);
    const combos = [];
    if (Number(hid) === 37) {
      combos.push({ label: '穿鞋强开', variants: ['dog_boots', 'enchant_breeze'] });
      combos.push({ label: '穿鞋反伤', variants: ['dog_boots', 'enchant_thorns'] });
      combos.push({ label: '香水阵地', variants: ['dog_perfume', 'enchant_tree'] });
      return combos;
    }
    if (Number(hid) === 99261) {
      combos.push({ label: '异材时钟', variants: ['butterfly_range_staff', 'enchant_clock'] });
      combos.push({ label: '异材清风', variants: ['butterfly_range_staff', 'enchant_breeze'] });
      combos.push({ label: '爆发满月', variants: ['butterfly_burst', 'enchant_full_moon'] });
      return combos;
    }
    if (hTags.has('wind_carrier')) {
      combos.push({ label: '天女清风', variants: ['tiara_wind', 'enchant_breeze'] });
      combos.push({ label: '天女时钟', variants: ['tiara_wind', 'enchant_clock'] });
    }
    if (hTags.has('tank')) {
      combos.push({ label: '荆棘保命', variants: ['enchant_thorns', 'acc_survival_guard'] });
      combos.push({ label: '钢铁抗压', variants: ['enchant_steel', 'head_anti_aoe'] });
    }
    if (hTags.has('healer')) {
      combos.push({ label: '水晶防沉默', variants: ['enchant_crystal', 'anti_silence_accessory'] });
      combos.push({ label: '满月防沉默', variants: ['enchant_full_moon', 'anti_silence_accessory'] });
    }
    if (hTags.has('control') || hTags.has('aoe')) {
      combos.push({ label: '时钟长手', variants: ['enchant_clock', 'weapon_range_staff'] });
      combos.push({ label: '魔术压血', variants: ['enchant_magic', 'acc_burst_emblem'] });
    }
    if (hTags.has('rush') || hTags.has('burst')) {
      combos.push({ label: '清风爆发', variants: ['enchant_breeze', 'acc_burst_emblem'] });
      combos.push({ label: '怒涛增速', variants: ['enchant_rough_sea', 'acc_boots'] });
    }
    if (!combos.length) {
      combos.push({ label: '满月稳健', variants: ['enchant_full_moon'] });
      combos.push({ label: '清风提速', variants: ['enchant_breeze'] });
    }
    return combos.slice(0, 3);
  }

  function resetSlotOrigins(side = null) {
    if (side === 0 || side === 1) {
      draftSlotOrigins[side] = Array(15).fill(null);
    } else {
      draftSlotOrigins = [Array(15).fill(null), Array(15).fill(null)];
    }
  }

  function normalizeBaseUrl(url) {
    const s = String(url || '').trim().replace(/\/+$/, '');
    return (s.startsWith('http://') || s.startsWith('https://')) ? s : 'https://api.openai.com/v1';
  }

  const TIERS = [
    { key: 'core', title: '偏好', short: '偏好', hint: '想用·优先选', cycleNext: 'playable' },
    { key: 'playable', title: '正常', short: '正常', hint: '标准参选', cycleNext: 'core' },
    { key: 'fallback', title: '低练度', short: '低练度', hint: '少选·仅兜底', cycleNext: 'pure_bait' },
    { key: 'pure_bait', title: '绝不用(Ban)', short: '绝不用', hint: '骗Ban·绝不选', cycleNext: 'playable' },
  ];
  const TIER_ORDER = ['playable', 'core', 'fallback', 'pure_bait'];
  const LINEUP_FILTERS = [
    { key: 'hot', label: '巅峰热门', tags: null },
    { key: 'all', label: '全部英雄', tags: null },
    { key: 'rush', label: '强开莽阵', tags: ['rush', 'entry_enabler'] },
    { key: 'wind', label: '天女提速', tags: ['wind_enabler', 'wind_carrier'] },
    { key: 'poke', label: '长手拉扯', tags: ['long_range', 'aoe'] },
    { key: 'turtle', label: '阵地防反', tags: ['tank', 'healer', 'dispel', 'attrition'] },
    { key: 'burst', label: '高爆收割', tags: ['burst', 'single_target'] },
    { key: 'control', label: '控制干扰', tags: ['control'] },
    { key: 'selected', label: '已进我盒', tags: null },
  ];

  const PALETTE = ['#2b7a78', '#3a6ea5', '#7c5295', '#b56576', '#4d8b55', '#c07a38', '#4a6fa5', '#9c4a5a'];

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
  }

  function toast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove('show'), 2200);
  }

  async function api(url, method = 'GET', body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function heroName(hid) {
    const n = Number(hid);
    if (n >= 920000) return '已禁用';
    if (n >= 900000) return '待校皮肤';
    return (boot.catalog.heroes && boot.catalog.heroes[String(hid)]) || `#${hid}`;
  }

  function heroConfig(hid) {
    const key = String(hid);
    if (!profile.heroes) profile.heroes = {};
    if (!profile.heroes[key]) {
      profile.heroes[key] = { tier: 'playable', star: 6, variants: [], note: '' };
    }
    return profile.heroes[key];
  }

  function heroBadgeSvg(hid) {
    const name = heroName(hid);
    const bg = PALETTE[Math.abs(Number(hid) * 31) % PALETTE.length];
    return `<svg class="badge-svg" viewBox="0 0 40 40" aria-hidden="true">
      <rect width="40" height="40" rx="20" fill="${bg}"/>
      <text x="20" y="24" text-anchor="middle" fill="#fff" font-size="13" font-weight="700" font-family="Microsoft YaHei,sans-serif">${esc(name.slice(0, 2))}</text>
    </svg>`;
  }

  function heroAvatarHtml(hid) {
    if (templateSet.has(Number(hid))) {
      return `<img src="/api/vision/template/${Number(hid)}.png?t=${templateSet.size}" alt="${esc(heroName(hid))}">`;
    }
    return heroBadgeSvg(hid);
  }

  function renderTopStatus() {
    $('pack-badge').textContent = boot.pack.version || 'S27';
    const llm = profile.llm_settings || {};
    const enabled = Boolean(llm.has_api_key || (llm.base_url || '').includes('11434'));
    $('mode-pill').textContent = enabled ? `AI: ${llm.model}` : '纯本地';
    $('mode-dot').classList.toggle('llm-on', enabled);
  }

  function currentRule() {
    return boot.rules[draftState.steps.length] || null;
  }

  function usedHeroSet(side) {
    const picked = new Set();
    const banned = new Set();
    draftState.steps.forEach((ids, idx) => {
      const r = boot.rules[idx];
      if (r.target_side !== side) return;
      ids.forEach((h) => (r.action_type === 'Pick' ? picked : banned).add(h));
    });
    return { picked, banned };
  }

  function renderDraft() {
    $('draft-map').value = String(draftState.map);
    $('draft-side').value = String(draftState.side);
    $('side0-role').textContent = draftState.side === 0 ? '我方' : '对手';
    $('side1-role').textContent = draftState.side === 1 ? '我方' : '对手';

    const r = currentRule();
    const banner = $('turn-banner');
    if (r) {
      const ownTurn = r.active_side === draftState.side;
      const who = ownTurn ? '我方' : '对手';
      const act = r.action_type === 'Pick' ? '选' : (r.target_count === 2 ? '双禁' : '禁');
      banner.textContent = `第${r.sequence}手 · ${who}${act}${r.target_count}`;
      banner.classList.toggle('enemy-turn', !ownTurn);
      $('btn-skip-ban').hidden = r.action_type !== 'Ban';
    } else {
      banner.textContent = '已完成';
      banner.classList.remove('enemy-turn');
      $('btn-skip-ban').hidden = true;
    }

    const pendEl = $('pending-selection');
    if (pendingTargets.length) {
      pendEl.textContent = `已点 ${pendingTargets.map(heroName).join('、')}（再点 1 人）`;
      pendEl.hidden = false;
    } else {
      pendEl.hidden = true;
    }

    [0, 1].forEach((s) => {
      const { picked, banned } = usedHeroSet(s);
      const isTarget = r && r.target_side === s;
      const box = draftState.boxes[s] || [];
      $(`roster-${s}`).innerHTML = box.map((hid, slotIdx) => {
        const cls = picked.has(hid) ? ' picked' : (banned.has(hid) ? ' banned' : '');
        const pend = isTarget && pendingTargets.includes(hid) ? ' selected' : '';
        const isOwnSide = s === draftState.side && hid < 900000;
        const ownTier = isOwnSide ? heroConfig(hid).tier : 'playable';
        const tierCls = ownTier === 'pure_bait' ? ' bait-flag' : (ownTier === 'core' ? ' pref-flag' : (ownTier === 'fallback' ? ' low-flag' : ''));
        const tierMini = ownTier === 'core'
          ? '<span class="tile-tier-mini core">偏好</span>'
          : (ownTier === 'fallback'
            ? '<span class="tile-tier-mini fallback">低练</span>'
            : (ownTier === 'pure_bait' ? '<span class="tile-tier-mini pure_bait">绝不用</span>' : ''));
        return `<div class="hero-tile${cls}${pend}${tierCls}" data-side="${s}" data-slot="${slotIdx}" data-hid="${hid}" title="${esc(heroName(hid))}（右键秒换纠错）">
          <div class="tile-face">${heroAvatarHtml(hid)}</div>
          <span class="tile-name">${esc(heroName(hid))}</span>
          ${tierMini}
        </div>`;
      }).join('');
      $(`roster-${s}`).querySelectorAll('.hero-tile').forEach((el) => {
        const sideNum = Number(el.dataset.side);
        const slotNum = Number(el.dataset.slot);
        const hidNum = Number(el.dataset.hid);
        el.onclick = () => {
          if (fixMode || hidNum >= 900000) {
            openFixDialog(sideNum, slotNum);
          } else {
            onClickDraftHero(sideNum, hidNum);
          }
        };
        el.oncontextmenu = (ev) => {
          ev.preventDefault();
          openFixDialog(sideNum, slotNum);
        };
      });
    });

    $('draft-timeline').innerHTML = boot.rules.map((rule, idx) => {
      const done = draftState.steps[idx];
      const cls = `tstep ${rule.action_type.toLowerCase()} ${idx === draftState.steps.length ? 'current' : ''} ${done ? 'done' : ''}`;
      const who = rule.active_side === draftState.side ? '我' : '敌';
      const shortTxt = done ? (done.length ? done.map((h) => heroName(h).slice(0, 2)).join('/') : '跳') : `${who}${rule.action_type === 'Pick' ? '选' : '禁'}`;
      return `<div class="${cls}" title="#${rule.sequence} ${done ? done.map(heroName).join('、') : shortTxt}">${esc(shortTxt)}</div>`;
    }).join('');
  }

  function onClickDraftHero(side, hid) {
    const r = currentRule();
    if (!r || r.target_side !== side) {
      toast('当前步骤目标在另一侧');
      return;
    }
    const { picked, banned } = usedHeroSet(side);
    if (picked.has(hid) || banned.has(hid)) return;
    if (pendingTargets.includes(hid)) {
      pendingTargets = pendingTargets.filter((x) => x !== hid);
    } else {
      pendingTargets.push(hid);
    }
    if (pendingTargets.length === r.target_count) {
      draftState.steps.push(pendingTargets.slice());
      pendingTargets = [];
      renderDraft();
      runSolve();
      return;
    }
    renderDraft();
  }

  function bpHeroTile(hid, locked) {
    const name = heroName(hid);
    return `<span class="draft-hero" title="${esc(name)}${locked ? '（已选）' : ''}">
      <span class="draft-face">${heroAvatarHtml(hid)}${locked ? '<span class="draft-lock">✓</span>' : ''}</span>
      <span class="draft-name">${esc(name)}</span>
    </span>`;
  }

  function openFixDialog(side, slotIdx, explicitRawSlot = null) {
    const sNum = Number(side);
    let displaySlot = Number(slotIdx);
    let origin = null;
    if (explicitRawSlot !== null && Number.isInteger(Number(explicitRawSlot))) {
      const rawNum = Number(explicitRawSlot);
      origin = { frameId: currentVisionFrameId, rawSlot: rawNum, cleanAvailable: true };
      const mappedIdx = (draftSlotOrigins[sNum] || []).findIndex((o) => o && o.rawSlot === rawNum);
      displaySlot = mappedIdx >= 0 ? mappedIdx : -1;
    } else {
      origin = (draftSlotOrigins[sNum] || [])[displaySlot] || null;
    }
    fixTarget = { side: sNum, slot: displaySlot, origin };
    const curHid = displaySlot >= 0 ? (draftState.boxes[sNum] || [])[displaySlot] : null;
    const labelIdx = explicitRawSlot !== null ? Number(explicitRawSlot) + 1 : displaySlot + 1;
    $('fix-title').textContent = `纠错：${sNum === 0 ? '先手' : '后手'} 第 ${labelIdx} 格${curHid ? `（当前：${heroName(curHid)}）` : ''}`;
    const canSaveSkin = Boolean(
      lastVisionImageB64 && origin && origin.cleanAvailable && origin.frameId === currentVisionFrameId && Number.isInteger(origin.rawSlot)
    );
    const subEl = $('fix-subtitle');
    if (subEl) {
      subEl.textContent = canSaveSkin
        ? `原图第 ${origin.rawSlot + 1} 格定位明确：点选后替换本局并自动记住皮肤模板`
        : '当前格无原图净头像定位：点选后仅修正本局阵容，不覆盖皮肤模板';
    }
    $('fix-search').value = '';
    renderFixHeroGrid('');
    if (!$('fix-dialog').open) $('fix-dialog').showModal();
    setTimeout(() => $('fix-search').focus(), 20);
  }

  function renderFixHeroGrid(query) {
    const q = (query || '').trim().toLowerCase();
    const usedInSide = new Set((draftState.boxes[fixTarget ? fixTarget.side : 0] || []).map(Number));
    const weightSet = new Set((boot.weight_heroes || []).map(Number));
    const allIds = Object.keys(boot.catalog.heroes || {}).map(Number);
    // Prioritize S27 common heroes first, then alphabetical/ID order.
    allIds.sort((a, b) => (weightSet.has(b) - weightSet.has(a)) || (a - b));
    const filtered = allIds.filter((hid) => {
      if (usedInSide.has(hid)) return false;
      if (!q) return true;
      return heroName(hid).toLowerCase().includes(q) || String(hid).includes(q);
    });
    const grid = $('fix-hero-grid');
    grid.innerHTML = filtered.slice(0, 90).map((hid) => `
      <div class="hero-tile" data-pick-hid="${hid}" title="${esc(heroName(hid))}">
        <div class="tile-face">${heroAvatarHtml(hid)}</div>
        <span class="tile-name">${esc(heroName(hid))}</span>
      </div>
    `).join('') || '<div class="muted" style="grid-column:1/-1">无匹配英雄</div>';
    grid.querySelectorAll('[data-pick-hid]').forEach((el) => {
      el.onclick = () => applyHeroFix(Number(el.dataset.pickHid));
    });
  }

  async function applyHeroFix(newHid) {
    if (!fixTarget || !newHid) return;
    const { side, slot, origin } = fixTarget;
    if (slot >= 0 && slot < 15) {
      const oldHid = draftState.boxes[side][slot];
      draftState.boxes[side][slot] = newHid;
      if (capturedSideCache[side] && capturedSideCache[side].ids) {
        capturedSideCache[side].ids[slot] = newHid;
      }
      // Also update any existing ban/pick step referencing oldHid on that side.
      draftState.steps.forEach((arr, idx) => {
        if (boot.rules[idx] && boot.rules[idx].target_side === side) {
          for (let i = 0; i < arr.length; i += 1) {
            if (arr[i] === oldHid) arr[i] = newHid;
          }
        }
      });
      // Lock this side's corrected 15-hero roster for the remainder of the current match.
      matchRosterMemory[side].ids = draftState.boxes[side].slice();
      matchRosterMemory[side].locked = true;
      if (origin && Number.isInteger(origin.rawSlot) && origin.rawSlot >= 0 && origin.rawSlot < 15) {
        matchRosterMemory[side].fixedRawSlots[String(origin.rawSlot)] = newHid;
      }
      renderLockMatchButton();
      persistCurrentMatch();
    }
    $('fix-dialog').close();
    renderDraft();
    runSolve();

    const canCalibrate = Boolean(
      lastVisionImageB64
      && origin
      && origin.cleanAvailable
      && origin.frameId === currentVisionFrameId
      && Number.isInteger(origin.rawSlot)
      && origin.rawSlot >= 0
      && origin.rawSlot < 15
    );
    if (canCalibrate) {
      try {
        const cal = await api('/api/vision/calibrate', 'POST', {
          image_base64: lastVisionImageB64,
          side,
          slot: origin.rawSlot,
          hero_id: newHid,
        });
        if (cal.ok) {
          templateSet = new Set((cal.templates || []).map(Number));
          $('vision-status').textContent = `本机模板 ${cal.templates.length} 个`;
          toast(`已换为 ${heroName(newHid)}（已记皮肤并锁定本局，再次截屏不会改掉）`);
          return;
        }
      } catch {
        // Ignore background skin-save failure; board fix already succeeded.
      }
    }
    toast(`已换为 ${heroName(newHid)}（已锁定本局，再次截屏不会改掉）`);
  }

  function renderStrip(modeKey, label, subLabel, item, ownPicked) {
    const banMove = item && item.own_ban;
    const pickMove = item && item.own_pick;
    const nowAct = item && item.current_own_action;

    const renderPills = (move, emptyText) => {
      const hs = (move && move.heroes) || [];
      if (!hs.length) return `<span class="muted">${esc(emptyText)}</span>`;
      return hs.map((hid) =>
        `<span class="move-pill"><span class="face">${heroAvatarHtml(hid)}</span><strong>${esc(heroName(hid))}</strong></span>`
      ).join('');
    };

    const banLabel = nowAct === 'Ban' ? '本手禁' : '建议禁';
    const pickLabel = nowAct === 'Pick' ? '本手选' : '建议选';
    const actionsHtml = (item && item.complete)
      ? `<div class="action-row is-now-pick"><span class="act-badge pick">完成</span><span class="muted">双方 5 人已选齐</span></div>`
      : `<div class="action-pair">
          <div class="action-row ${nowAct === 'Ban' ? 'is-now-ban' : ''}">
            <span class="act-badge ban">${esc(banLabel)}</span>
            <div class="move-heroes">${renderPills(banMove, '无需再禁')}</div>
          </div>
          <div class="action-row ${nowAct === 'Pick' ? 'is-now-pick' : ''}">
            <span class="act-badge pick">${esc(pickLabel)}</span>
            <div class="move-heroes">${renderPills(pickMove, '已选齐')}</div>
          </div>
        </div>`;

    const ownHtml = ((item && item.own) || []).map((hid) => bpHeroTile(hid, ownPicked.has(hid))).join('');
    return `<article class="advice-strip ${modeKey === 'advanced' ? 'is-advanced' : 'is-basic'}">
      <div class="advice-top">
        <span class="mode-tag">${esc(label)}</span>
        <span class="mode-sub">${esc(subLabel)}</span>
      </div>
      ${actionsHtml}
      <div class="lineup-five">${ownHtml}</div>
    </article>`;
  }

  function renderSolveResult(res) {
    const out = $('solve-output');
    const ownPicked = usedHeroSet(draftState.side).picked;
    const basic = res.basic || (res.scenarios && res.scenarios[0]) || {};
    const advanced = res.advanced || (res.scenarios && (res.scenarios[1] || res.scenarios[0])) || {};
    out.innerHTML =
      renderStrip('basic', '基础', '操作简单 · 公式化', basic, ownPicked) +
      renderStrip('advanced', '进阶', '操作要求高 · 上限向', advanced, ownPicked);
  }

  async function runSolve() {
    $('solve-output').innerHTML = '<div class="empty-stage">推演中...</div>';
    try {
      const res = await api('/api/solve', 'POST', { state: draftState });
      renderSolveResult(res.result);
    } catch (err) {
      $('solve-output').innerHTML = `<div class="alert-box warn">${esc(err.message)}</div>`;
    }
  }

  // ---- Direct View Switch & 15-Hero / 4-Standard Configuration Workspace ----
  async function switchView(view) {
    const nextView = view === 'config' ? 'config' : 'bp';
    const leavingConfig = activeView === 'config' && nextView === 'bp';
    activeView = nextView;
    $('view-bp').hidden = activeView !== 'bp';
    $('view-config').hidden = activeView !== 'config';
    $('tab-view-bp').classList.toggle('active', activeView === 'bp');
    $('tab-view-bp').setAttribute('aria-selected', String(activeView === 'bp'));
    $('tab-view-config').classList.toggle('active', activeView === 'config');
    $('tab-view-config').setAttribute('aria-selected', String(activeView === 'config'));
    if (activeView === 'config') {
      renderConfigWorkspace();
    } else {
      if (leavingConfig) await flushPendingAutoSave();
      renderDraft();
      runSolve();
    }
  }

  function tierMeta(tierKey) {
    return TIERS.find((t) => t.key === tierKey) || TIERS[1];
  }

  async function flushPendingAutoSave() {
    if (!pendingAutoSaveReason && !autoSaveTimer) return;
    if (autoSaveTimer) {
      clearTimeout(autoSaveTimer);
      autoSaveTimer = null;
    }
    const reason = pendingAutoSaveReason || 'auto_flush';
    pendingAutoSaveReason = null;
    const hint = $('cfg-save-hint');
    try {
      const res = await api('/api/profile', 'POST', { profile, reason });
      profile = res.profile;
      boot.snapshots = res.snapshots;
      if (hint) hint.textContent = '已自动保存';
      renderTopStatus();
    } catch {
      if (hint) hint.textContent = '点右侧保存';
    }
  }

  function scheduleAutoSave(reason = 'auto_box') {
    const hint = $('cfg-save-hint');
    if (hint) hint.textContent = '保存中...';
    pendingAutoSaveReason = reason;
    clearTimeout(autoSaveTimer);
    autoSaveTimer = setTimeout(() => {
      autoSaveTimer = null;
      flushPendingAutoSave();
    }, 320);
  }

  function updateBrushTip() {
    const tip = $('cfg-brush-tip');
    if (!tip) return;
    if (activeBrushTier) {
      tip.textContent = `已锁定「${tierMeta(activeBrushTier).title}」画笔：点下方盒内头像即可一键设为该标签（再点取消）`;
    } else if (activeGearBrush) {
      tip.textContent = `已锁定「${variantShortLabel(activeGearBrush)}」连刷：点盒内头像一键装上/卸下（同部位自动替换）`;
    } else {
      tip.textContent = '点上方标签或装备可锁定连刷；未锁定时点头像查看配装、点标签切换四档';
    }
  }

  function renderBrushBar() {
    const bar = $('cfg-brush-bar');
    if (!bar) return;
    bar.innerHTML = TIERS.map((t, idx) => `
      <button type="button" class="std-btn t-${t.key}${activeBrushTier === t.key ? ' active' : ''}" data-brush="${t.key}">
        <span>${idx + 1}. ${esc(t.short)}</span>
        <small>${esc(t.hint)}</small>
      </button>
    `).join('');
    bar.querySelectorAll('[data-brush]').forEach((btn) => {
      btn.onclick = () => {
        const k = btn.dataset.brush;
        activeBrushTier = activeBrushTier === k ? null : k;
        if (activeBrushTier) activeGearBrush = null;
        renderBrushBar();
        renderGearBrushBar();
        updateBrushTip();
      };
    });
  }

  function renderGearBrushBar() {
    const bar = $('cfg-gear-brush-bar');
    if (!bar) return;
    const ids = QUICK_GEAR_BRUSH_IDS.filter((vid) => variantSpec(vid));
    bar.innerHTML = ids.map((vid) => `
      <button type="button" class="gear-brush-pill${activeGearBrush === vid ? ' active' : ''}" data-gear-brush="${esc(vid)}" title="${esc((variantSpec(vid) || {}).label || vid)}">${esc(variantShortLabel(vid))}</button>
    `).join('');
    bar.querySelectorAll('[data-gear-brush]').forEach((btn) => {
      btn.onclick = () => {
        const vid = btn.dataset.gearBrush;
        activeGearBrush = activeGearBrush === vid ? null : vid;
        if (activeGearBrush) activeBrushTier = null;
        renderBrushBar();
        renderGearBrushBar();
        updateBrushTip();
      };
    });
  }

  function renderOwnBoxGrid() {
    const grid = $('cfg-own-grid');
    if (!grid) return;
    const own = (profile.own_box || []).map(Number).filter((x) => x > 0 && x < 900000).slice(0, 15);
    profile.own_box = own;
    const badge = $('cfg-count-badge');
    if (badge) {
      badge.textContent = `${own.length} / 15`;
      badge.classList.toggle('full', own.length === 15);
    }

    const cells = [];
    for (let i = 0; i < 15; i += 1) {
      const hid = own[i];
      if (hid) {
        const cfg = heroConfig(hid);
        const tm = tierMeta(cfg.tier);
        const gTxt = heroGearSummary(cfg);
        cells.push(`
          <div class="cfg-slot tier-${cfg.tier}${selectedHeroId === hid ? ' selected-focus' : ''}" data-box-hid="${hid}" title="${esc(heroName(hid))}${gTxt ? ' · ' + esc(gTxt) : ''}（点头像看配装，点标签切四档）">
            <button type="button" class="slot-del" data-del-hid="${hid}" title="从盒子移出">×</button>
            <div class="slot-face">${heroAvatarHtml(hid)}</div>
            <span class="slot-name">${esc(heroName(hid))}</span>
            <span class="slot-gear-mini">${esc(gTxt)}</span>
            <span class="slot-tag ${cfg.tier}" data-cycle-tier="${hid}" title="点击切换四档标签">${esc(tm.short)}</span>
          </div>
        `);
      } else {
        cells.push(`<div class="cfg-slot empty" data-empty-slot="${i}">+ 空位 ${i + 1}</div>`);
      }
    }
    grid.innerHTML = cells.join('');

    grid.querySelectorAll('[data-del-hid]').forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const hid = Number(btn.dataset.delHid);
        profile.own_box = profile.own_box.filter((x) => Number(x) !== hid);
        if (selectedHeroId === hid) selectedHeroId = profile.own_box[0] || null;
        renderOwnBoxGrid();
        renderPoolGrid();
        renderHeroEditor();
        scheduleAutoSave('remove_hero');
      };
    });

    grid.querySelectorAll('[data-cycle-tier]').forEach((tagEl) => {
      tagEl.onclick = (e) => {
        e.stopPropagation();
        const hid = Number(tagEl.dataset.cycleTier);
        selectedHeroId = hid;
        const cfg = heroConfig(hid);
        if (activeBrushTier) {
          cfg.tier = activeBrushTier;
        } else {
          const curIdx = TIER_ORDER.indexOf(cfg.tier);
          cfg.tier = TIER_ORDER[(curIdx + 1) % TIER_ORDER.length];
        }
        if (cfg.tier === 'fallback' && cfg.star > 4) cfg.star = 4;
        if (cfg.tier === 'pure_bait' && cfg.star > 4) cfg.star = 3;
        renderOwnBoxGrid();
        renderPoolGrid();
        renderHeroEditor();
        scheduleAutoSave('set_tier');
      };
    });

    grid.querySelectorAll('[data-box-hid]').forEach((el) => {
      el.onclick = () => {
        const hid = Number(el.dataset.boxHid);
        selectedHeroId = hid;
        const cfg = heroConfig(hid);
        if (activeBrushTier) {
          cfg.tier = activeBrushTier;
          if (cfg.tier === 'fallback' && cfg.star > 4) cfg.star = 4;
          if (cfg.tier === 'pure_bait' && cfg.star > 4) cfg.star = 3;
          scheduleAutoSave('set_tier');
        } else if (activeGearBrush) {
          const changed = toggleVariantOnHero(hid, activeGearBrush);
          if (changed) {
            scheduleAutoSave('paint_gear');
          } else {
            toast(`${heroName(hid)} 不适用「${variantShortLabel(activeGearBrush)}」`);
          }
        }
        renderOwnBoxGrid();
        renderPoolGrid();
        renderHeroEditor();
      };
    });

    grid.querySelectorAll('[data-empty-slot]').forEach((el) => {
      el.onclick = () => {
        const inp = $('cfg-hero-search');
        if (inp) inp.focus();
      };
    });
  }

  function renderFilterBar() {
    const bar = $('cfg-filter-bar');
    if (!bar) return;
    bar.innerHTML = LINEUP_FILTERS.map((f) => {
      const label = f.key === 'selected'
        ? `已进我盒 (${(profile.own_box || []).length})`
        : (f.key === 'all' ? `全部 (${Object.keys(boot.catalog.heroes || {}).length})` : f.label);
      return `<button type="button" class="filter-pill${activePoolFilter === f.key ? ' active' : ''}" data-f="${f.key}">${esc(label)}</button>`;
    }).join('');
    bar.querySelectorAll('[data-f]').forEach((btn) => {
      btn.onclick = () => {
        activePoolFilter = btn.dataset.f;
        renderFilterBar();
        renderPoolGrid();
      };
    });
  }

  function heroMatchesFilter(hid, filterKey) {
    if (filterKey === 'all') return true;
    if (filterKey === 'selected') return (profile.own_box || []).map(Number).includes(hid);
    const ladder = new Set((boot.ladder_heroes || boot.weight_heroes || []).map(Number));
    if (filterKey === 'hot') return ladder.has(hid);
    const fObj = LINEUP_FILTERS.find((x) => x.key === filterKey);
    if (!fObj || !fObj.tags) return true;
    const hProf = (boot.hero_profiles && boot.hero_profiles[String(hid)]) || {};
    const hTags = new Set(hProf.tags || []);
    return fObj.tags.some((t) => hTags.has(t));
  }

  function renderPoolGrid() {
    const grid = $('cfg-pool-grid');
    if (!grid) return;
    const q = (($('cfg-hero-search') && $('cfg-hero-search').value) || '').trim().toLowerCase();
    const ownSet = new Set((profile.own_box || []).map(Number));
    const ladderOrder = (boot.ladder_heroes || boot.weight_heroes || []).map(Number);
    const rankMap = new Map(ladderOrder.map((h, i) => [h, i]));
    const allIds = Object.keys(boot.catalog.heroes || {}).map(Number);
    allIds.sort((a, b) => {
      const ra = rankMap.has(a) ? rankMap.get(a) : 9999;
      const rb = rankMap.has(b) ? rankMap.get(b) : 9999;
      if (ra !== rb) return ra - rb;
      return a - b;
    });

    const filtered = allIds.filter((hid) => {
      if (q) {
        return heroName(hid).toLowerCase().includes(q) || String(hid).includes(q);
      }
      return heroMatchesFilter(hid, activePoolFilter);
    });

    const cntEl = $('cfg-pool-count');
    if (cntEl) cntEl.textContent = `共 ${filtered.length} 人`;
    renderFilterBar();

    grid.innerHTML = filtered.map((hid) => {
      const inBox = ownSet.has(hid);
      const cfg = heroConfig(hid);
      const tm = tierMeta(cfg.tier);
      return `
        <div class="pool-tile${inBox ? ' in-box' : ''}" data-pool-hid="${hid}" title="${esc(heroName(hid))}（点击${inBox ? '移出或改标签' : '加入我的盒子'}）">
          ${inBox ? '<span class="pool-check">✓</span>' : ''}
          <div class="tile-face">${heroAvatarHtml(hid)}</div>
          <span class="tile-name">${esc(heroName(hid))}</span>
          ${inBox ? `<span class="slot-tag ${cfg.tier}">${esc(tm.short)}</span>` : ''}
        </div>
      `;
    }).join('') || '<div class="muted" style="grid-column:1/-1;padding:10px 0;text-align:center">未找到匹配英雄</div>';

    grid.querySelectorAll('[data-pool-hid]').forEach((el) => {
      el.onclick = () => {
        const hid = Number(el.dataset.poolHid);
        const inBox = (profile.own_box || []).map(Number).includes(hid);
        if (inBox) {
          if (activeBrushTier && heroConfig(hid).tier !== activeBrushTier) {
            heroConfig(hid).tier = activeBrushTier;
            selectedHeroId = hid;
          } else {
            profile.own_box = profile.own_box.filter((x) => Number(x) !== hid);
            if (selectedHeroId === hid) selectedHeroId = profile.own_box[0] || null;
          }
        } else {
          if ((profile.own_box || []).length >= 15) {
            toast('盒子已满 15 人，请先点上方头像右上角 × 移出 1 人');
            return;
          }
          profile.own_box.push(hid);
          const cfg = heroConfig(hid);
          if (activeBrushTier) cfg.tier = activeBrushTier;
          selectedHeroId = hid;
        }
        renderOwnBoxGrid();
        renderPoolGrid();
        renderHeroEditor();
        scheduleAutoSave('toggle_pool_hero');
      };
    });
  }

  function renderTierBoard() {
    renderOwnBoxGrid();
    renderPoolGrid();
  }

  function renderConfigWorkspace() {
    renderBrushBar();
    renderGearBrushBar();
    updateBrushTip();
    renderOwnBoxGrid();
    renderFilterBar();
    renderPoolGrid();
    renderHeroEditor();
    renderPresetsAndRules();
  }

  function renderHeroEditor() {
    const box = $('hero-editor');
    if (!box) return;
    if (!selectedHeroId) {
      box.textContent = '点击上方盒内任意英雄，快速切换推荐套路、附魔与关键装备。';
      return;
    }
    const hid = selectedHeroId;
    const cfg = heroConfig(hid);
    const applicable = (boot.variants || []).filter((v) => {
      if (!v.universal && !(v.applies_to_heroes || []).map(Number).includes(hid)) return false;
      // Hide redundant generic equivalents on iconic heroes that have dedicated variants.
      if (Number(hid) === 37 && (v.variant_id === 'acc_boots' || v.variant_id === 'perfume_utility')) return false;
      if (Number(hid) === 99261 && (v.variant_id === 'weapon_range_staff' || v.variant_id === 'weapon_burst_breaker')) return false;
      return true;
    });
    const enchants = applicable.filter((v) => v.category === 'enchant');
    const gearItems = applicable.filter((v) => v.category !== 'enchant');
    const combos = buildComboPresetsForHero(hid);
    const tierOptions = TIERS.map((t) => `<option value="${t.key}" ${cfg.tier === t.key ? 'selected' : ''}>${t.title}</option>`).join('');
    const starOptions = [6, 5, 4, 3].map((s) => `<option value="${s}" ${cfg.star === s ? 'selected' : ''}>${s}★</option>`).join('');
    const curVars = new Set(cfg.variants || []);

    box.innerHTML = `
      <div class="loadout-hero-head">
        <div class="mini-face">${heroAvatarHtml(hid)}</div>
        <strong>${esc(heroName(hid))}</strong>
        <select id="ed-tier">${tierOptions}</select>
        <select id="ed-star">${starOptions}</select>
        <input type="text" id="ed-note" value="${esc(cfg.note || '')}" placeholder="备注（如：双防偏脆）" style="flex:1;min-width:84px">
      </div>
      <div class="loadout-section">
        <span class="loadout-label">一键套路</span>
        <div class="loadout-pills">
          ${combos.map((c, idx) => `<button type="button" class="combo-pill" data-combo-idx="${idx}">${esc(c.label)}</button>`).join('')}
          <button type="button" class="loadout-pill" id="btn-ed-clear-gear">清空配装</button>
        </div>
      </div>
      <div class="loadout-section">
        <span class="loadout-label">附魔（单选互斥）</span>
        <div class="loadout-pills">
          ${enchants.map((v) => `
            <button type="button" class="loadout-pill${curVars.has(v.variant_id) ? ' active' : ''}" data-toggle-vid="${esc(v.variant_id)}" title="${esc(v.tactical_note || v.label)}">${esc(variantShortLabel(v.variant_id))}</button>
          `).join('')}
        </div>
      </div>
      <div class="loadout-section">
        <span class="loadout-label">关键装备（同部位互斥）</span>
        <div class="loadout-pills">
          ${gearItems.map((v) => `
            <button type="button" class="loadout-pill${curVars.has(v.variant_id) ? ' active' : ''}" data-toggle-vid="${esc(v.variant_id)}" title="${esc(v.tactical_note || v.label)}">${esc(variantShortLabel(v.variant_id))}</button>
          `).join('')}
        </div>
      </div>
    `;
    $('ed-tier').onchange = (e) => {
      cfg.tier = e.target.value;
      renderTierBoard();
      scheduleAutoSave('edit_tier');
    };
    $('ed-star').onchange = (e) => {
      cfg.star = Number(e.target.value);
      renderTierBoard();
      scheduleAutoSave('edit_star');
    };
    $('ed-note').oninput = (e) => {
      cfg.note = e.target.value;
      scheduleAutoSave('edit_note');
    };
    $('btn-ed-clear-gear').onclick = () => {
      cfg.variants = [];
      renderHeroEditor();
      renderTierBoard();
      scheduleAutoSave('clear_hero_gear');
    };
    box.querySelectorAll('button[data-combo-idx]').forEach((btn) => {
      btn.onclick = () => {
        const combo = combos[Number(btn.dataset.comboIdx)];
        if (!combo) return;
        cfg.variants = [];
        combo.variants.forEach((vid) => toggleVariantOnHero(hid, vid, true));
        renderHeroEditor();
        renderTierBoard();
        scheduleAutoSave('apply_combo');
        toast(`已为 ${heroName(hid)} 套用「${combo.label}」`);
      };
    });
    box.querySelectorAll('button[data-toggle-vid]').forEach((btn) => {
      btn.onclick = () => {
        toggleVariantOnHero(hid, btn.dataset.toggleVid);
        renderHeroEditor();
        renderTierBoard();
        scheduleAutoSave('edit_gear');
      };
    });
  }

  function renderPresetsAndRules() {
    const pWrap = $('preset-list');
    const presetsList = Array.isArray(boot.presets) ? boot.presets : Object.values(boot.presets || {});
    pWrap.innerHTML = presetsList.map((p) => `
      <button class="preset-btn ${profile.preset === p.id ? 'active' : ''}" data-preset="${esc(p.id)}">
        <strong>${esc(p.name)}</strong>
      </button>
    `).join('');
    pWrap.querySelectorAll('.preset-btn').forEach((btn) => {
      btn.onclick = () => {
        profile.preset = btn.dataset.preset;
        renderPresetsAndRules();
        scheduleAutoSave('set_preset');
      };
    });

    $('must-ban-select').innerHTML = boot.weight_heroes.map((hid) => `<option value="${hid}">${esc(heroName(hid))}</option>`).join('');
    const mustBan = profile.must_ban || [];
    $('must-ban-tags').innerHTML = mustBan.map((hid) =>
      `<span class="chip danger">${esc(heroName(hid))} <a href="#" data-del-mb="${hid}" style="color:inherit;text-decoration:none">×</a></span>`
    ).join('') || '<span class="muted">无</span>';
    $('must-ban-tags').querySelectorAll('a[data-del-mb]').forEach((a) => {
      a.onclick = (e) => {
        e.preventDefault();
        profile.must_ban = (profile.must_ban || []).filter((x) => x !== Number(a.dataset.delMb));
        renderPresetsAndRules();
        scheduleAutoSave('remove_must_ban');
      };
    });

    $('rule-count').textContent = `${(profile.rules_overlay || []).length + mustBan.length} 条`;
    $('overlay-rules-list').innerHTML = (profile.rules_overlay || []).map((r) => `
      <div class="rule-item">
        <span>${esc(r.description || r.id)}</span>
        <button class="btn danger xs" data-del-rule="${esc(r.id)}">删</button>
      </div>
    `).join('');
    $('overlay-rules-list').querySelectorAll('button[data-del-rule]').forEach((b) => {
      b.onclick = () => {
        profile.rules_overlay = profile.rules_overlay.filter((r) => r.id !== b.dataset.delRule);
        renderPresetsAndRules();
        scheduleAutoSave('remove_rule');
      };
    });

    $('snapshot-select').innerHTML = (boot.snapshots || []).map((s) => `<option value="${esc(s.id)}">${esc(s.id)}</option>`).join('') || '<option value="">无快照</option>';
  }

  async function saveProfile(reason = 'manual') {
    clearTimeout(autoSaveTimer);
    autoSaveTimer = null;
    pendingAutoSaveReason = null;
    const res = await api('/api/profile', 'POST', { profile, reason });
    profile = res.profile;
    boot.snapshots = res.snapshots;
    if ($('cfg-save-hint')) $('cfg-save-hint').textContent = '已保存';
    renderTopStatus();
    renderOwnBoxGrid();
    renderPresetsAndRules();
    renderDraft();
    toast('盒子与偏好已保存生效');
    runSolve();
  }

  async function loadDrills() {
    const wrap = $('drills-list');
    wrap.innerHTML = '<div class="muted">生成考题中...</div>';
    try {
      const res = await api('/api/drills');
      wrap.innerHTML = res.drills.map((d) => {
        const rec = d.recommended;
        const altOpts = d.alternatives.map((a) => `<option value="${a.hero_id}">${esc(a.name)}</option>`).join('');
        return `<div class="drill-card">
          <strong>${esc(d.title)}</strong> <span class="chip">${esc(d.map_name)}</span>
          <div class="muted mt-xs">推荐：${rec.action === 'Pick' ? '选' : '禁'} ${esc(rec.names.join('、'))}</div>
          <div class="inline-form wrap mt-xs">
            <button class="btn primary xs" data-agree="${esc(d.id)}">同意</button>
            <select data-alt="${esc(d.id)}">${altOpts}</select>
            <select data-kind="${esc(d.id)}">
              <option value="rule">加规则</option>
              <option value="ban_must">必Ban</option>
              <option value="mark_core">真核</option>
              <option value="mark_bait">假核</option>
            </select>
            <button class="btn secondary xs" data-swap="${esc(d.id)}">换选</button>
          </div>
        </div>`;
      }).join('');
      wrap.querySelectorAll('button[data-agree]').forEach((b) => {
        b.onclick = async () => {
          const r = await api('/api/drills/apply', 'POST', { drill_id: b.dataset.agree, agree: true });
          toast(r.diff.join('；'));
        };
      });
      wrap.querySelectorAll('button[data-swap]').forEach((b) => {
        b.onclick = async () => {
          const id = b.dataset.swap;
          const hid = Number(wrap.querySelector(`select[data-alt="${id}"]`).value);
          const kind = wrap.querySelector(`select[data-kind="${id}"]`).value;
          const r = await api('/api/drills/apply', 'POST', { drill_id: id, chosen_hero_id: hid, action_kind: kind, note: '' });
          profile = r.profile;
          boot.snapshots = r.snapshots;
          renderTierBoard();
          renderPresetsAndRules();
          toast(r.diff.join('；'));
        };
      });
    } catch (err) {
      wrap.innerHTML = `<div class="alert-box warn">${esc(err.message)}</div>`;
    }
  }

  function updateLlmStatusUi() {
    const llm = (profile && profile.llm_settings) || {};
    const savedUrl = normalizeBaseUrl(llm.base_url);
    const savedHasKey = Boolean(llm.has_api_key);
    const curUrl = normalizeBaseUrl($('llm-url').value);
    const typedKey = ($('llm-key').value || '').trim();
    const isLocalLoopback = curUrl.includes('localhost') || curUrl.includes('127.0.0.1');
    const statusEl = $('llm-target-status');

    if (typedKey) {
      $('llm-key').placeholder = '已输入新密钥';
      if (statusEl) statusEl.textContent = `目标服务：${curUrl} · 保存后将为此地址单独加密绑定密钥`;
    } else if (curUrl === savedUrl && savedHasKey) {
      $('llm-key').placeholder = '当前地址已存密钥（留空保持不变）';
      if (statusEl) statusEl.textContent = `目标服务：${curUrl} · 已绑定该地址密钥`;
    } else if (curUrl !== savedUrl && savedHasKey) {
      $('llm-key').placeholder = '新地址未配密钥（不会继承旧地址密钥）';
      if (statusEl) statusEl.textContent = `目标服务：${curUrl} · 未绑定密钥（已隔离原地址密钥）`;
    } else if (isLocalLoopback) {
      $('llm-key').placeholder = '本机服务可免填密钥';
      if (statusEl) statusEl.textContent = `目标服务：${curUrl} · 本机接口`;
    } else {
      $('llm-key').placeholder = '未配置密钥（当前为纯本地模式）';
      if (statusEl) statusEl.textContent = '当前状态：纯本地模式（不发起任何外部请求）';
    }
  }

  function renderLlmAndPack() {
    const llm = profile.llm_settings || {};
    $('llm-url').value = normalizeBaseUrl(llm.base_url);
    $('llm-model').value = llm.model || 'gpt-4o-mini';
    $('llm-key').value = '';
    updateLlmStatusUi();
    if ($('pack-info')) {
      const p = boot.pack;
      $('pack-info').innerHTML = `<div><strong>${esc(p.pack_id)}</strong> <span class="chip accent">${esc(p.version)}</span></div>`;
    }
    if ($('user-data-path-hint') && boot.desktop && boot.desktop.data_dir) {
      $('user-data-path-hint').textContent = `配置自动保留目录（更新新版不丢失）：${boot.desktop.data_dir}`;
    }
  }

  function renderPatchPreview(targetEl, res) {
    if (res.disabled) {
      targetEl.innerHTML = `<div class="alert-box warn">${esc(res.reason || '未配置 API Key')}</div>`;
      return;
    }
    const diff = (res.diff_summary || []).map((line) => `<li>${esc(line)}</li>`).join('') || '<li>无变更</li>';
    targetEl.innerHTML = `<div class="diff-box"><ul>${diff}</ul><button class="btn primary xs" data-confirm-patch="1">确认应用</button></div>`;
    const btn = targetEl.querySelector('button[data-confirm-patch]');
    if (btn) {
      btn.onclick = async () => {
        const applied = await api('/api/profile/patch', 'POST', { patch: res.patch });
        profile = applied.profile;
        boot.snapshots = applied.snapshots;
        renderTierBoard();
        renderPresetsAndRules();
        toast(`已应用 ${applied.diff.length} 项变更`);
        targetEl.innerHTML = `<div class="alert-box ok">已生效</div>`;
      };
    }
  }

  async function init() {
    boot = await api('/api/bootstrap');
    profile = boot.profile;
    selectedHeroId = profile.own_box[0] || null;
    templateSet = new Set((boot.vision.templates || []).map(Number));

    // Desktop always-on-top toggle
    const onTopBtn = $('btn-ontop');
    if (boot.desktop && boot.desktop.enabled && onTopBtn) {
      let pinned = Boolean(boot.desktop.on_top);
      const syncPin = () => {
        onTopBtn.hidden = false;
        onTopBtn.classList.toggle('pinned', pinned);
        onTopBtn.title = pinned ? '已置顶（点击取消）' : '点击置顶';
      };
      syncPin();
      onTopBtn.onclick = async () => {
        const r = await api('/api/window/ontop', 'POST', { on_top: !pinned });
        pinned = Boolean(r.on_top);
        syncPin();
      };
    }

    // Direct top view tabs & remaining dialogs
    $('tab-view-bp').onclick = () => switchView('bp');
    $('tab-view-config').onclick = () => switchView('config');
    $('btn-open-vision').onclick = () => { refreshWindows(); $('vision-dialog').showModal(); };
    $('btn-open-settings').onclick = () => { renderLlmAndPack(); $('settings-dialog').showModal(); };
    document.querySelectorAll('[data-close]').forEach((b) => {
      b.onclick = () => $(b.dataset.close)?.close();
    });
    ['vision-dialog', 'settings-dialog', 'fix-dialog'].forEach((id) => {
      $(id)?.addEventListener('click', (e) => { if (e.target === $(id)) $(id).close(); });
    });
    $('cfg-hero-search').oninput = () => renderPoolGrid();
    $('btn-cfg-clear').onclick = () => {
      profile.own_box = [];
      selectedHeroId = null;
      renderOwnBoxGrid();
      renderPoolGrid();
      renderHeroEditor();
      scheduleAutoSave('clear_box');
      toast('已清空盒子，请从下方点选头像加入');
    };
    if ($('btn-cfg-auto-gear')) {
      $('btn-cfg-auto-gear').onclick = async () => {
        try {
          await flushPendingAutoSave();
          const res = await api('/api/profile/auto-gear', 'POST', { overwrite: false });
          profile = res.profile;
          boot.snapshots = res.snapshots;
          renderConfigWorkspace();
          toast(res.filled_count ? `已为 ${res.filled_count} 名英雄智能填充默认附魔与装备` : '盒内英雄均已有配装，未覆盖');
        } catch (err) {
          toast(err.message || '智能配装失败');
        }
      };
    }
    if ($('btn-cfg-export')) {
      $('btn-cfg-export').onclick = async () => {
        try {
          await flushPendingAutoSave();
          const res = await fetch('/api/profile/export', { cache: 'no-store' });
          if (!res.ok) throw new Error(`导出失败 (HTTP ${res.status})`);
          const text = await res.text();
          let downloaded = false;
          try {
            const blob = new Blob([text], { type: 'application/json;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'open-bp-box-config.json';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            downloaded = true;
          } catch {
            downloaded = false;
          }
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).catch(() => {});
          }
          toast(downloaded ? '已导出 open-bp-box-config.json（不含密钥）' : '已复制配置 JSON 到剪贴板（不含密钥）');
        } catch (err) {
          toast(err.message || '导出失败');
        }
      };
    }
    if ($('btn-cfg-import') && $('cfg-import-file')) {
      $('btn-cfg-import').onclick = () => {
        $('cfg-import-file').value = '';
        $('cfg-import-file').click();
      };
      $('cfg-import-file').onchange = (e) => {
        const file = e.target.files && e.target.files[0];
        if (!file) return;
        const reader = new FileReader();
        reader.onload = async () => {
          try {
            const data = JSON.parse(String(reader.result || '{}'));
            const res = await api('/api/profile/import', 'POST', { data });
            profile = res.profile;
            boot.snapshots = res.snapshots;
            selectedHeroId = (profile.own_box && profile.own_box[0]) || null;
            renderConfigWorkspace();
            renderTopStatus();
            toast(`已导入 ${profile.own_box.length} 名英雄配置（保留本机密钥设置）`);
          } catch (err) {
            toast(`导入失败：${err.message || 'JSON 格式错误'}`);
          }
        };
        reader.readAsText(file, 'utf-8');
      };
    }
    $('btn-cfg-from-draft').onclick = () => {
      const ownDraftIds = (draftState.boxes[draftState.side] || []).map(Number).filter((h) => h > 0 && h < 900000);
      if (!ownDraftIds.length) {
        toast('当前对局尚未识别到我方英雄');
        return;
      }
      profile.own_box = Array.from(new Set(ownDraftIds)).slice(0, 15);
      profile.own_box.forEach((h) => heroConfig(h));
      selectedHeroId = profile.own_box[0] || null;
      renderOwnBoxGrid();
      renderPoolGrid();
      renderHeroEditor();
      scheduleAutoSave('import_from_draft');
      toast(`已从当前对局导入 ${profile.own_box.length} 名英雄`);
    };
    $('fix-search').oninput = (e) => renderFixHeroGrid(e.target.value);
    $('btn-toggle-fix').onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      fixMode = !fixMode;
      $('btn-toggle-fix').classList.toggle('active-fix', fixMode);
      $('manual-drawer').classList.toggle('fix-mode', fixMode);
      toast(fixMode ? '纠错模式已开：点头像即换人，再点「纠错」退出' : '已退出纠错模式');
    };
    $('vision-preview').onclick = (e) => {
      if (!lastEffectiveLayout) return;
      const rect = e.target.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const nx = (e.clientX - rect.left) / rect.width;
      const ny = (e.clientY - rect.top) / rect.height;
      for (const sKey of ['0', '1']) {
        const boxes = lastEffectiveLayout[`side_${sKey}`] || [];
        for (let idx = 0; idx < boxes.length; idx += 1) {
          const b = boxes[idx];
          if (nx >= b[0] && nx <= b[2] && ny >= b[1] && ny <= b[3]) {
            $('cal-side').value = sKey;
            $('cal-slot').value = String(idx);
            openFixDialog(Number(sKey), idx, idx);
            return;
          }
        }
      }
    };

    $('draft-map').innerHTML = Object.entries(boot.catalog.maps).map(([mid, name]) =>
      `<option value="${mid}">${esc(name)}</option>`
    ).join('');
    $('cal-hero').innerHTML = boot.weight_heroes.map((hid) =>
      `<option value="${hid}">${esc(heroName(hid))}</option>`
    ).join('');
    $('vision-status').textContent = boot.vision.available
      ? `内置 ${boot.vision.templates.length} 英雄${boot.vision.skin_template_count ? ` · ${boot.vision.skin_template_count} 皮肤` : ''}`
      : '未安装 pillow/numpy';

    const s0 = boot.catalog.samples[0];
    draftState = {
      map: s0 ? s0.map : Number(Object.keys(boot.catalog.maps)[0]),
      side: s0 ? s0.side : 0,
      boxes: s0 ? [s0.boxes[0].slice(), s0.boxes[1].slice()] : [profile.own_box.slice(), profile.own_box.slice()],
      steps: s0 ? s0.steps.slice(0, 2) : [],
    };
    resetSlotOrigins();
    restoreCurrentMatch();
    renderLockMatchButton();
    startDesktopHeartbeat();

    renderTopStatus();
    renderDraft();
    renderLlmAndPack();
    runSolve();

    // Events - profile
    $('btn-save-profile').onclick = () => saveProfile('manual');
    $('btn-add-must-ban').onclick = () => {
      const hid = Number($('must-ban-select').value);
      profile.must_ban = profile.must_ban || [];
      if (hid && !profile.must_ban.includes(hid)) {
        profile.must_ban.push(hid);
        renderPresetsAndRules();
        scheduleAutoSave('add_must_ban');
      }
    };
    $('btn-rollback').onclick = async () => {
      const sid = $('snapshot-select').value;
      if (!sid) return;
      const res = await api('/api/profile/rollback', 'POST', { snapshot_id: sid });
      profile = res.profile;
      renderConfigWorkspace();
      toast('已回滚');
    };

    // Events - draft
    $('draft-map').onchange = (e) => { draftState.map = Number(e.target.value); persistCurrentMatch(); runSolve(); };
    $('draft-side').onchange = (e) => { draftState.side = Number(e.target.value); persistCurrentMatch(); renderDraft(); runSolve(); };
    if ($('btn-lock-match')) {
      $('btn-lock-match').onclick = (e) => {
        e.preventDefault();
        e.stopPropagation();
        const anyLocked = Boolean(matchRosterMemory[0].locked || matchRosterMemory[1].locked);
        if (anyLocked) {
          resetMatchRosterMemory();
          persistCurrentMatch();
          toast('已解锁本局盒子：下次截屏将重新识别双方阵容');
        } else {
          matchRosterMemory = [0, 1].map((sIdx) => ({
            locked: true,
            ids: (draftState.boxes[sIdx] || []).slice(0, 15),
            fixedRawSlots: {},
          }));
          renderLockMatchButton();
          persistCurrentMatch();
          toast('已锁定当前双方 15 人盒子：后续截屏保留纠错并自动反推被禁英雄');
        }
      };
    }
    $('btn-sync-own-box').onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const validOwn = (profile.own_box || []).map(Number).filter((h) => h > 0 && h < 900000).slice(0, 15);
      if (!validOwn.length) {
        switchView('config');
        toast('请先在「盒子偏好」中选择你的英雄');
        return;
      }
      let padSeq = draftState.side === 0 ? 900001 : 910001;
      while (validOwn.length < 15) {
        validOwn.push(padSeq);
        padSeq += 1;
      }
      draftState.boxes[draftState.side] = validOwn;
      resetSlotOrigins(draftState.side);
      matchRosterMemory[draftState.side] = { locked: true, ids: validOwn.slice(), fixedRawSlots: {} };
      draftState.steps = [];
      pendingTargets = [];
      renderLockMatchButton();
      persistCurrentMatch();
      renderDraft();
      runSolve();
      toast('已导入我的 15 人盒子并锁定本局');
    };
    $('btn-load-sample').onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const s = boot.catalog.samples[Math.floor(Math.random() * boot.catalog.samples.length)];
      draftState = { map: s.map, side: s.side, boxes: [s.boxes[0].slice(), s.boxes[1].slice()], steps: s.steps.slice(0, 2) };
      resetSlotOrigins();
      resetMatchRosterMemory();
      clearPersistedMatch();
      pendingTargets = [];
      renderDraft();
      runSolve();
    };
    $('btn-undo-step').onclick = () => { pendingTargets = []; draftState.steps.pop(); persistCurrentMatch(); renderDraft(); runSolve(); };
    $('btn-reset-steps').onclick = () => {
      pendingTargets = [];
      draftState.steps = [];
      resetMatchRosterMemory();
      clearPersistedMatch();
      renderDraft();
      runSolve();
      toast('已重置禁选并解除本局锁定');
    };
    $('btn-skip-ban').onclick = () => {
      const r = currentRule();
      if (r && r.action_type === 'Ban') {
        pendingTargets = [];
        draftState.steps.push([]);
        renderDraft();
        runSolve();
      }
    };

    // Events - vision
    async function refreshWindows() {
      try {
        const res = await api('/api/vision/windows');
        const sel = $('vision-window-select');
        const prev = sel.value;
        detectedWindows = res.windows || [];
        sel.innerHTML = detectedWindows.map((w) => {
          const prefix = w.is_game ? (w.minimized ? '[最小化] ' : '[游戏] ') : '';
          const sizeTxt = w.minimized ? '请还原' : `${w.size[0]}x${w.size[1]}`;
          return `<option value="${w.hwnd}">${prefix}${esc(w.title)} (${sizeTxt})</option>`;
        }).join('') || '<option value="">未检测到窗口</option>';
        const gameWin = detectedWindows.find((w) => w.is_game && !w.minimized);
        if (gameWin) sel.value = String(gameWin.hwnd);
        else if (prev && detectedWindows.some((w) => String(w.hwnd) === prev)) sel.value = prev;
      } catch {
        detectedWindows = [];
      }
    }

    function invalidateStaleAdvice(reasonMsg) {
      $('vision-result').textContent = reasonMsg;
      $('vision-live-text').textContent = reasonMsg;
      $('vision-live-bar').hidden = false;
      $('solve-output').innerHTML = `<div class="alert-box warn">
        <div><strong>旧建议已停用：</strong>${esc(reasonMsg)}</div>
        <div class="actions mt-xs"><button type="button" class="btn secondary xs" id="btn-manual-confirm-solve">按下方当前盒子手工推演</button></div>
      </div>`;
      const btn = $('btn-manual-confirm-solve');
      if (btn) btn.onclick = () => runSolve();
      toast(reasonMsg);
    }

    function applyVisionResponse(res) {
      if (!res || !res.ok) {
        invalidateStaleAdvice((res && res.error) || '识图失败，请确认游戏窗口后重试');
        return false;
      }
      const nextFrameId = currentVisionFrameId + 1;
      if (res.raw_base64) {
        lastVisionImageB64 = res.raw_base64;
        currentVisionFrameId = nextFrameId;
      }
      if (res.effective_layout) lastEffectiveLayout = res.effective_layout;
      const preview = $('vision-preview');
      if (res.preview_base64) {
        preview.src = res.preview_base64;
        preview.hidden = false;
      }
      const s0 = (res.sides && res.sides['0']) || [];
      const s1 = (res.sides && res.sides['1']) || [];
      const h0 = s0.filter((s) => s.matched).length;
      const h1 = s1.filter((s) => s.matched).length;
      const sym = res.symmetry_audit || {};
      if (res.window && sym.ok === false && (h0 + h1) < 4) {
        invalidateStaleAdvice('对称锚点校验未通过：请确认游戏已进入 BP 界面且未被遮挡');
        return false;
      }

      // Stage candidate boxes, slot origins, map, side, and steps atomically BEFORE modifying draftState!
      const stagedBoxes = [null, null];
      const stagedOrigins = [null, null];
      const pickedForSteps = { 0: [], 1: [] };
      const bannedForSteps = { 0: [], 1: [] };
      const anyMemLocked = Boolean(matchRosterMemory[0].locked || matchRosterMemory[1].locked);

      // If unlocked and incoming screenshot has <3 hero overlap with prior match on both sides, clear stale memory.
      if (!anyMemLocked) {
        let totalOverlap = 0;
        ['0', '1'].forEach((sKey) => {
          const sIdx = Number(sKey);
          const prevSet = new Set((draftState.boxes[sIdx] || []).filter((h) => h > 0 && h < 900000));
          const slots = (res.sides && res.sides[sKey]) || [];
          slots.forEach((x) => {
            if (x && x.matched && prevSet.has(Number(x.hero_id))) totalOverlap += 1;
          });
        });
        if (totalOverlap < 3) resetMatchRosterMemory();
      }

      ['0', '1'].forEach((sKey) => {
        const sIdx = Number(sKey);
        const slots = (res.sides && res.sides[sKey]) || [];
        const pCount = Number((res.picked_counts && res.picked_counts[sIdx]) || 0);
        const bCount = Number((res.banned_counts && res.banned_counts[sIdx]) || 0);
        const rawPickedIds = ((res.picked_heroes && res.picked_heroes[sKey]) || []).map((v) => Number(v || 0));
        const matchedAvail = slots.filter((x) => x.status === 'available' && x.matched && Number(x.hero_id || 0) > 0);
        const totalEvidence = matchedAvail.length + rawPickedIds.filter((x) => x > 0).length + pCount + bCount;

        if (totalEvidence >= 3) {
          const mem = matchRosterMemory[sIdx];
          const isMemLocked = Boolean(mem && mem.locked && Array.isArray(mem.ids) && mem.ids.length === 15);
          const memIds = isMemLocked ? mem.ids.slice() : null;
          const memSet = memIds ? new Set(memIds) : null;
          const fixedMap = (mem && mem.fixedRawSlots) || {};
          const prevPicked = [];
          (draftState.steps || []).forEach((arr, rIdx) => {
            const rule = boot.rules[rIdx];
            if (rule && rule.target_side === sIdx && rule.action_type === 'Pick') {
              arr.forEach((h) => { if (h && !prevPicked.includes(h)) prevPicked.push(h); });
            }
          });

          const unique = [];
          const origins = [];
          const seen = new Set();
          let skinSeq = sIdx === 0 ? 900001 : 910001;
          let banSeq = sIdx === 0 ? 920001 : 925001;
          const nextRemainingMem = () => (memIds ? memIds.find((h) => !seen.has(h)) : undefined);

          // 1. Add already-picked heroes from '上阵英雄' column (stamped in scroll -> origin=null so template never corrupted).
          for (let pi = 0; pi < pCount && unique.length < 15; pi += 1) {
            const phid = rawPickedIds[pi] || 0;
            if (isMemLocked) {
              let chosen = 0;
              if (phid > 0 && memSet.has(phid) && !seen.has(phid)) {
                chosen = phid;
              } else {
                const fromPrev = prevPicked.find((h) => memSet.has(h) && !seen.has(h));
                chosen = fromPrev || nextRemainingMem() || 0;
              }
              if (chosen > 0) {
                seen.add(chosen);
                unique.push(chosen);
                origins.push(null);
                pickedForSteps[sIdx].push(chosen);
                continue;
              }
            }
            if (phid > 0 && !seen.has(phid)) {
              seen.add(phid);
              unique.push(phid);
              origins.push(null);
              pickedForSteps[sIdx].push(phid);
            } else {
              while (seen.has(skinSeq)) skinSeq += 1;
              seen.add(skinSeq);
              unique.push(skinSeq);
              origins.push(null);
              pickedForSteps[sIdx].push(skinSeq);
              skinSeq += 1;
            }
          }

          // 2. Add unstamped 'available' slots in exact scan order, recording each tile's true rawSlot (0..14)!
          const targetAvailTotal = Math.max(0, 15 - bCount);
          for (let rawIdx = 0; rawIdx < slots.length; rawIdx += 1) {
            if (unique.length >= targetAvailTotal) break;
            const x = slots[rawIdx];
            if (!x || x.status === 'banned' || x.status === 'picked') continue;
            const rawSlot = Number.isInteger(Number(x.slot)) ? Number(x.slot) : rawIdx;
            const hid = Number(x.hero_id || 0);
            if (isMemLocked) {
              const pinnedHid = Number(fixedMap[String(rawSlot)] || 0);
              let chosen = 0;
              if (x.matched && hid > 0 && memSet.has(hid) && !seen.has(hid)) {
                chosen = hid;
              } else if (pinnedHid > 0 && memSet.has(pinnedHid) && !seen.has(pinnedHid)) {
                chosen = pinnedHid;
              } else if (x.matched && hid > 0 && !seen.has(hid)) {
                // Unknown hero from fresh vision on a locked side: defer to remaining locked heroes below.
                chosen = 0;
              }
              if (chosen > 0) {
                seen.add(chosen);
                unique.push(chosen);
                origins.push({ frameId: currentVisionFrameId, rawSlot, cleanAvailable: true });
                continue;
              }
              // Remember this rawSlot origin so we can backfill from remaining memIds below without losing calibration.
              unique.push(0);
              origins.push({ frameId: currentVisionFrameId, rawSlot, cleanAvailable: true });
              continue;
            }
            if (x.matched && hid > 0 && !seen.has(hid)) {
              seen.add(hid);
              unique.push(hid);
              origins.push({ frameId: currentVisionFrameId, rawSlot, cleanAvailable: true });
            } else {
              while (seen.has(skinSeq)) skinSeq += 1;
              seen.add(skinSeq);
              unique.push(skinSeq);
              origins.push({ frameId: currentVisionFrameId, rawSlot, cleanAvailable: true });
              skinSeq += 1;
            }
          }

          // 2b. Backfill any unresolved available placeholders from the locked 15-hero roster.
          if (isMemLocked) {
            for (let i = 0; i < unique.length; i += 1) {
              if (unique[i] === 0) {
                const rem = nextRemainingMem();
                if (rem !== undefined) {
                  seen.add(rem);
                  unique[i] = rem;
                } else {
                  while (seen.has(skinSeq)) skinSeq += 1;
                  seen.add(skinSeq);
                  unique[i] = skinSeq;
                  skinSeq += 1;
                }
              }
            }
          }

          // 3. Synthetic padding if fewer available slots were detected than targetAvailTotal (unknown origin -> null).
          while (unique.length < targetAvailTotal) {
            const rem = isMemLocked ? nextRemainingMem() : undefined;
            if (rem !== undefined) {
              seen.add(rem);
              unique.push(rem);
              origins.push(null);
              continue;
            }
            while (seen.has(skinSeq)) skinSeq += 1;
            seen.add(skinSeq);
            unique.push(skinSeq);
            origins.push(null);
            skinSeq += 1;
          }

          // 4. Stamped banned slots: when roster is locked, infer EXACT banned heroes by set-difference!
          while (unique.length < 15) {
            const rem = isMemLocked ? nextRemainingMem() : undefined;
            if (rem !== undefined) {
              seen.add(rem);
              unique.push(rem);
              origins.push(null);
              bannedForSteps[sIdx].push(rem);
              continue;
            }
            while (seen.has(banSeq)) banSeq += 1;
            seen.add(banSeq);
            unique.push(banSeq);
            origins.push(null);
            bannedForSteps[sIdx].push(banSeq);
            banSeq += 1;
          }

          stagedBoxes[sIdx] = unique;
          stagedOrigins[sIdx] = origins;
        }
      });

      if (!stagedBoxes[0] || !stagedBoxes[1]) {
        const missSide = !stagedBoxes[0] && !stagedBoxes[1] ? '双侧盒子均未识别' : (!stagedBoxes[0] ? '左侧先手盒子未完整识别' : '右侧后手盒子未完整识别');
        invalidateStaleAdvice(`${missSide}（左${h0}/15·右${h1}/15），为避免混用旧局面已暂停自动推演`);
        return false;
      }

      const nextMap = (res.detected_map_id && boot.catalog.maps[String(res.detected_map_id)])
        ? Number(res.detected_map_id)
        : draftState.map;
      const detOwn = res.detected_own_side !== undefined ? res.detected_own_side : res.detected_first_side;
      const nextSide = (detOwn === 0 || detOwn === 1) ? detOwn : draftState.side;

      const targetSeq = Math.max(1, Math.min(21, Number(res.inferred_sequence || 1)));
      const used = [new Set(), new Set()];
      const banQueue = [bannedForSteps[0].slice(), bannedForSteps[1].slice()];
      const pickQueue = [pickedForSteps[0].slice(), pickedForSteps[1].slice()];
      const nextSteps = [];
      for (let i = 0; i < targetSeq - 1 && i < boot.rules.length; i += 1) {
        const rule = boot.rules[i];
        const tSide = rule.target_side;
        const box = stagedBoxes[tSide];
        if (rule.action_type === 'Ban') {
          const availBans = banQueue[tSide].filter((h) => box.includes(h) && !used[tSide].has(h));
          if (availBans.length >= rule.target_count) {
            const chosen = availBans.slice(0, rule.target_count);
            chosen.forEach((h) => {
              used[tSide].add(h);
              banQueue[tSide].splice(banQueue[tSide].indexOf(h), 1);
            });
            nextSteps.push(chosen);
          } else {
            nextSteps.push([]);
          }
        } else {
          const picked = [];
          while (picked.length < rule.target_count && pickQueue[tSide].length) {
            const cand = pickQueue[tSide].shift();
            if (box.includes(cand) && !used[tSide].has(cand)) {
              used[tSide].add(cand);
              picked.push(cand);
            }
          }
          while (picked.length < rule.target_count) {
            const fb = box.find((h) => !used[tSide].has(h) && h < 920000) || box.find((h) => !used[tSide].has(h));
            if (!fb) break;
            used[tSide].add(fb);
            picked.push(fb);
          }
          nextSteps.push(picked);
        }
      }

      // Atomic commit of the validated dual-side snapshot!
      draftState = {
        map: nextMap,
        side: nextSide,
        boxes: stagedBoxes,
        steps: nextSteps,
      };
      draftSlotOrigins = stagedOrigins;
      pendingTargets = [];

      const mapTxt = boot.catalog.maps[String(draftState.map)] || '';
      const sideTxt = draftState.side === 0 ? '先手' : '后手';
      const stepTxt = `第${draftState.steps.length + 1}手`;
      const symBadge = sym.ok ? ' · ✓对称校验' : '';
      const lockBadge = (matchRosterMemory[0].locked || matchRosterMemory[1].locked) ? ' · 已锁本局' : '';
      const msg = `${mapTxt} · ${sideTxt}${stepTxt}（左${h0}/15·右${h1}/15${symBadge}${lockBadge}）`;
      $('vision-result').textContent = msg;
      $('vision-live-text').textContent = msg;
      $('vision-live-bar').hidden = false;
      toast(msg);
      persistCurrentMatch();
      renderLockMatchButton();
      renderDraft();
      return true;
    }

    async function oneClickCaptureGame(openPreview = false) {
      if (activeView !== 'bp') switchView('bp');
      $('vision-live-text').textContent = '截屏识别中...';
      $('vision-live-bar').hidden = false;
      const curSel = detectedWindows.find((w) => String(w.hwnd) === $('vision-window-select').value);
      if (!curSel || !curSel.is_game || curSel.minimized) await refreshWindows();
      const hwnd = $('vision-window-select').value;
      try {
        const res = await api('/api/vision/recognize', 'POST', {
          capture_window: true,
          hwnd: hwnd || null,
          include_preview: true,
        });
        const applied = applyVisionResponse(res);
        if (applied) await runSolve();
        if (openPreview && !$('vision-dialog').open) $('vision-dialog').showModal();
      } catch (err) {
        invalidateStaleAdvice(err.message || '截屏异常');
      }
    }

    refreshWindows();
    $('btn-vision-refresh-win').onclick = refreshWindows;
    $('btn-vision-grab-win').onclick = () => oneClickCaptureGame(true);
    $('btn-oneclick-capture').onclick = () => oneClickCaptureGame(false);
    $('btn-live-open-preview').onclick = () => { refreshWindows(); $('vision-dialog').showModal(); };
    $('btn-live-hide').onclick = () => { $('vision-live-bar').hidden = true; };
    $('vision-file').onchange = (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        currentVisionFrameId += 1;
        lastVisionImageB64 = reader.result;
        toast('截图已载入，请点「识别」');
      };
      reader.readAsDataURL(file);
    };
    $('btn-vision-grab').onclick = async () => {
      try {
        const res = await api('/api/vision/recognize', 'POST', { capture_screen: true, include_preview: true });
        if (applyVisionResponse(res)) await runSolve();
      } catch (err) {
        invalidateStaleAdvice(err.message || '全屏识别异常');
      }
    };
    $('btn-vision-run').onclick = async () => {
      if (!lastVisionImageB64) { toast('先选图'); return; }
      try {
        const res = await api('/api/vision/recognize', 'POST', { image_base64: lastVisionImageB64, include_preview: true });
        if (applyVisionResponse(res)) await runSolve();
      } catch (err) {
        invalidateStaleAdvice(err.message || '图片识别异常');
      }
    };
    $('btn-vision-cal').onclick = async () => {
      if (!lastVisionImageB64) { toast('先截屏或传图'); return; }
      const res = await api('/api/vision/calibrate', 'POST', {
        image_base64: lastVisionImageB64,
        side: Number($('cal-side').value),
        slot: Number($('cal-slot').value),
        hero_id: Number($('cal-hero').value),
      });
      if (!res.ok) { toast(res.error); return; }
      templateSet = new Set((res.templates || []).map(Number));
      $('vision-status').textContent = `本机模板 ${res.templates.length} 个`;
      const reRec = await api('/api/vision/recognize', 'POST', { image_base64: lastVisionImageB64, include_preview: true });
      if (applyVisionResponse(reRec)) await runSolve();
      toast(`已保存 ${res.name} 模板`);
    };

    // Events - drills & LLM
    $('btn-load-drills').onclick = loadDrills;
    $('llm-url').oninput = updateLlmStatusUi;
    $('llm-key').oninput = updateLlmStatusUi;
    $('btn-save-llm').onclick = async () => {
      profile.llm_settings = {
        base_url: normalizeBaseUrl($('llm-url').value),
        model: $('llm-model').value.trim(),
        api_key: $('llm-key').value.trim(),
        enable_live_commentary: false,
      };
      await saveProfile('llm_settings');
      renderLlmAndPack();
      toast('已保存接口与凭据配置');
    };
    $('btn-clear-llm').onclick = async () => {
      profile.llm_settings = { base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', api_key: '', clear_api_key: true, enable_live_commentary: false };
      await saveProfile('llm_clear');
      renderLlmAndPack();
      toast('已退回纯本地并清除全部历史密钥');
    };
    $('btn-llm-checkup').onclick = async () => {
      const el = $('checkup-output');
      el.textContent = '分析中...';
      const res = await api('/api/llm/checkup', 'POST', {});
      if (res.disabled) { el.innerHTML = `<div class="alert-box warn">${esc(res.reason)}</div>`; return; }
      el.innerHTML = (res.questions || []).map((q, i) => `<div>Q${i + 1}. ${esc(q.question)}</div>`).join('') || '无明显歧义';
    };
    $('btn-llm-compile').onclick = async () => {
      const text = $('llm-feedback').value.trim();
      if (!text) return;
      $('compile-preview').textContent = '编译中...';
      const res = await api('/api/llm/compile', 'POST', { text });
      renderPatchPreview($('compile-preview'), res);
    };
  }

  document.addEventListener('DOMContentLoaded', () => {
    init().catch((err) => toast(`初始化失败：${err.message}`));
  });
})();
