import { $, apiPost, showToast, updateRangeFill } from './api.js';

const STORAGE_KEY = 'friday_appearance_v1';

const _DEFAULT_CFG = {
  theme: 'obsidian',
  accent: '#e4e4e7',
  glass: 72,
  glow: 28,
  island_style: 'glass',
  island_accent: '',
  island_opacity: 94,
  island_scale: 100,
  island_position: 'top',
};

const _PREVIEW_STATES = {
  listening: { text: 'Слушаю тебя...', defaultColor: '#38bdf8', wave: true },
  thinking: { text: 'Думаю над ответом...', defaultColor: '#a78bfa', wave: false },
  speaking: { text: 'Отвечаю голосом...', defaultColor: '#34d399', wave: true },
  done: { text: 'Готово! · 0.9с', defaultColor: '#34d399', wave: false },
};

let _cfg = { ..._DEFAULT_CFG };
let _savedCfg = { ..._DEFAULT_CFG };
let _dirty = false;
let _previewState = 'listening';
const _dirtyListeners = [];

export function onAppearanceDirty(cb) {
  if (typeof cb === 'function') _dirtyListeners.push(cb);
}

export function isAppearanceDirty() {
  return _dirty;
}

function _notifyDirty(flag) {
  for (const cb of _dirtyListeners) {
    try { cb(flag); } catch (_e) {}
  }
}

function _parseHex(hex) {
  const m = /^#([0-9a-fA-F]{6})$/.exec(String(hex || '').trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function _shadeHex(hex, delta) {
  const rgb = _parseHex(hex);
  if (!rgb) return '#a1a1aa';
  const clamped = rgb.map((v) => Math.max(0, Math.min(255, Math.round(v + delta))));
  return '#' + clamped.map((v) => v.toString(16).padStart(2, '0')).join('');
}

function _contrastText(hex) {
  const rgb = _parseHex(hex);
  if (!rgb) return '#09090b';
  const lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2];
  return lum > 154 ? '#09090b' : '#ffffff';
}

function _syncPreviewBox() {
  const pill = $('islandPreviewPill');
  const txt = $('islandPreviewText');
  const bars = $('islandPreviewBars');
  const dot = $('islandPreviewDot');
  const stage = $('islandPreviewStage');
  if (!pill) return;

  const stMeta = _PREVIEW_STATES[_previewState] || _PREVIEW_STATES.listening;
  const effectiveAccent = _cfg.island_accent || ((_previewState === 'listening' || _previewState === 'thinking') ? _cfg.accent : stMeta.defaultColor);

  pill.style.setProperty('--island-accent', effectiveAccent);
  pill.style.opacity = String(Math.max(0.65, Math.min(1, _cfg.island_opacity / 100)));
  pill.style.transform = `scale(${(_cfg.island_scale / 100).toFixed(2)})`;

  if (_cfg.island_style === 'oled') {
    pill.style.background = 'rgba(0, 0, 0, 0.96)';
    pill.style.borderColor = 'rgba(255, 255, 255, 0.14)';
  } else if (_cfg.island_style === 'graphite') {
    pill.style.background = 'rgba(28, 28, 33, 0.92)';
    pill.style.borderColor = 'rgba(255, 255, 255, 0.18)';
  } else if (_cfg.island_style === 'neon') {
    pill.style.background = 'rgba(12, 12, 16, 0.90)';
    pill.style.borderColor = effectiveAccent;
  } else {
    pill.style.background = 'rgba(18, 18, 23, 0.78)';
    pill.style.borderColor = 'rgba(255, 255, 255, 0.24)';
  }

  if (stage) {
    stage.style.justifyContent = _cfg.island_position === 'bottom' ? 'flex-end' : 'flex-start';
  }
  if (txt) txt.textContent = stMeta.text;
  if (bars) bars.style.display = stMeta.wave ? 'inline-flex' : 'none';
  if (dot) dot.style.display = stMeta.wave ? 'none' : 'block';

  document.querySelectorAll('[data-island-state]').forEach((btn) => {
    btn.classList.toggle('active', btn.getAttribute('data-island-state') === _previewState);
  });
}

export function applyAppearance(cfg, markSaved = true) {
  _cfg = { ..._DEFAULT_CFG, ...(cfg || {}) };
  const root = document.documentElement;
  root.dataset.theme = _cfg.theme || 'obsidian';

  const a1 = _parseHex(_cfg.accent) ? _cfg.accent : _DEFAULT_CFG.accent;
  const a2 = _shadeHex(a1, -28);
  root.style.setProperty('--a1', a1);
  root.style.setProperty('--a2', a2);
  root.style.setProperty('--btn-text', _contrastText(a1));

  const glassPct = Math.max(0, Math.min(100, Number(_cfg.glass ?? 72)));
  const blurPx = Math.round(8 + (glassPct / 100) * 30);
  const cardAlpha = (0.86 - (glassPct / 100) * 0.42).toFixed(2);
  const sideAlpha = (0.94 - (glassPct / 100) * 0.30).toFixed(2);
  const winAlpha = (0.92 - (glassPct / 100) * 0.44).toFixed(2);
  root.style.setProperty('--glass-blur', `${blurPx}px`);
  root.style.setProperty('--card-alpha', cardAlpha);
  root.style.setProperty('--side-alpha', sideAlpha);
  root.style.setProperty('--win-alpha', winAlpha);

  const glowPct = Math.max(0, Math.min(100, Number(_cfg.glow ?? 28)));
  root.style.setProperty('--glow-opacity', (glowPct / 100).toFixed(2));

  document.querySelectorAll('.theme-tile[data-theme-preset]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-theme-preset') === _cfg.theme);
  });
  document.querySelectorAll('#themeAccentSwatches .swatch').forEach((el) => {
    el.classList.toggle('active', (el.getAttribute('data-color') || '').toLowerCase() === a1.toLowerCase());
  });
  document.querySelectorAll('#islandAccentSwatches .swatch').forEach((el) => {
    const val = (el.getAttribute('data-color') || '').toLowerCase();
    el.classList.toggle('active', val === String(_cfg.island_accent || '').toLowerCase());
  });

  if ($('ui_accent_picker')) $('ui_accent_picker').value = a1;
  if ($('ui_glass_range')) { $('ui_glass_range').value = String(glassPct); updateRangeFill($('ui_glass_range')); }
  if ($('valGlass')) $('valGlass').textContent = `${glassPct}%`;
  if ($('ui_glow_range')) { $('ui_glow_range').value = String(glowPct); updateRangeFill($('ui_glow_range')); }
  if ($('valGlow')) $('valGlow').textContent = `${glowPct}%`;

  if ($('island_style')) $('island_style').value = _cfg.island_style;
  if ($('ui_island_accent_picker') && _parseHex(_cfg.island_accent)) {
    $('ui_island_accent_picker').value = _cfg.island_accent;
  }
  if ($('ui_island_opacity_range')) { $('ui_island_opacity_range').value = String(_cfg.island_opacity); updateRangeFill($('ui_island_opacity_range')); }
  if ($('valIslandOpacity')) $('valIslandOpacity').textContent = `${_cfg.island_opacity}%`;
  if ($('ui_island_scale_range')) { $('ui_island_scale_range').value = String(_cfg.island_scale); updateRangeFill($('ui_island_scale_range')); }
  if ($('valIslandScale')) $('valIslandScale').textContent = `${_cfg.island_scale}%`;
  if ($('island_position')) $('island_position').value = _cfg.island_position;

  _syncPreviewBox();
  if (markSaved) {
    _savedCfg = { ..._cfg };
    _dirty = false;
    _notifyDirty(false);
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(_cfg)); } catch (_e) {}
  } else {
    _dirty = JSON.stringify(_cfg) !== JSON.stringify(_savedCfg);
    _notifyDirty(_dirty);
  }
}

export async function saveAppearance() {
  const res = await apiPost('/api/appearance', _cfg);
  if (res?.ok && res.ui_appearance) {
    applyAppearance({ ..._DEFAULT_CFG, ...res.ui_appearance }, true);
  } else {
    applyAppearance(_cfg, true);
  }
  return res;
}

export function discardAppearance() {
  applyAppearance(_savedCfg, true);
}

export function initAppearance() {
  if (window.__INITIAL_APPEARANCE__ && typeof window.__INITIAL_APPEARANCE__ === 'object') {
    applyAppearance(window.__INITIAL_APPEARANCE__, true);
    return;
  }
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      applyAppearance(JSON.parse(raw), true);
      return;
    }
  } catch (_e) {}
  applyAppearance(_DEFAULT_CFG, true);
}

export function syncAppearanceFromState(state) {
  if (state && state.ui_appearance && typeof state.ui_appearance === 'object') {
    const nextCfg = { ..._DEFAULT_CFG, ...state.ui_appearance };
    if (_dirty) {
      _savedCfg = nextCfg;
      return;
    }
    if (JSON.stringify(nextCfg) === JSON.stringify(_cfg)) return;
    applyAppearance(nextCfg, true);
  }
}

export function setThemePreset(name) {
  applyAppearance({ ..._cfg, theme: name }, false);
}

export function setAccentColor(hex) {
  applyAppearance({ ..._cfg, accent: hex }, false);
}

export function setIslandAccentColor(hex) {
  applyAppearance({ ..._cfg, island_accent: hex || '' }, false);
}

export function updateAppearanceField(key, val, _immediate = false) {
  applyAppearance({ ..._cfg, [key]: val }, false);
}

export function setIslandPreviewState(state) {
  _previewState = state || 'listening';
  _syncPreviewBox();
}

export async function previewRealIsland() {
  try {
    await apiPost('/api/island/preview', {
      state: _previewState,
      text: (_PREVIEW_STATES[_previewState] || _PREVIEW_STATES.listening).text,
    });
    showToast('Островок показан');
  } catch (_e) {
    showToast('Не удалось показать островок');
  }
}

export function resetAppearance() {
  applyAppearance(_DEFAULT_CFG, false);
  showToast('Нажми «Сохранить», чтобы применить сброс');
}
