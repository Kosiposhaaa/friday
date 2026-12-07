import { $, apiPost, showToast } from './api.js';

let _i18nLang = 'ru';
let _i18nStrings = {};
let _i18nMap = {};
const _i18nOrigText = new WeakMap();
const _i18nOrigAttr = new WeakMap();
const _i18nListeners = [];

export function getUiLang() {
  return _i18nLang || 'ru';
}

export function onLanguageChanged(cb) {
  if (typeof cb === 'function') _i18nListeners.push(cb);
}

export function tr(key, vars) {
  let raw = _i18nStrings[key];
  if (typeof raw !== 'string') return '';
  if (vars && typeof vars === 'object') {
    for (const [k, v] of Object.entries(vars)) {
      raw = raw.replaceAll(`{${k}}`, String(v ?? ''));
    }
  }
  return raw;
}

export function setI18nBundle(lang, uiDict) {
  _i18nLang = String(lang || 'ru').trim().toLowerCase() || 'ru';
  const dict = (uiDict && typeof uiDict === 'object') ? uiDict : {};
  _i18nStrings = (dict.strings && typeof dict.strings === 'object') ? dict.strings : {};
  _i18nMap = (dict.text_map && typeof dict.text_map === 'object') ? dict.text_map : {};
  window.__INITIAL_I18N__ = { lang_code: _i18nLang, strings: _i18nStrings, text_map: _i18nMap };
  if (document.documentElement) {
    document.documentElement.lang = _i18nLang;
  }
  const btn = $('btnLangToggle');
  if (btn) btn.textContent = _i18nLang.toUpperCase();
}

function _isSkippedNode(node) {
  const el = node.parentElement;
  if (!el) return true;
  const tag = (el.tagName || '').toUpperCase();
  if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'CODE' || tag === 'PRE') return true;
  if (el.closest?.('.msg-row, .step-pill, #healthLogBox, #xrayTracesList, #keysList, #memoryList, #skillsList, #cronJobsList, #subagentsList, #routinesList')) {
    return true;
  }
  if (el.hasAttribute('data-i18n-skip') || el.id === 'btnLangToggle') return true;
  return false;
}

export function applyI18nToDom() {
  if (!document.body) return;
  const map = _i18nMap || {};

  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node) {
    if (!_isSkippedNode(node)) {
      let orig = _i18nOrigText.get(node);
      if (orig === undefined) {
        orig = node.nodeValue || '';
        if (orig.trim()) _i18nOrigText.set(node, orig);
      }
      if (orig && orig.trim()) {
        const m = orig.match(/^(\s*)([\s\S]*?)(\s*)$/);
        const lead = m ? m[1] : '';
        const core = (m ? m[2] : orig).replace(/\s+/g, ' ').trim();
        const trail = m ? m[3] : '';
        const translated = map[core];
        if (typeof translated === 'string' && translated) {
          node.nodeValue = lead + translated + trail;
        } else if (!Object.keys(map).length) {
          node.nodeValue = orig;
        }
      }
    }
    node = walker.nextNode();
  }

  document.querySelectorAll('[placeholder], [title], [aria-label]').forEach((el) => {
    if (el.id === 'btnLangToggle') return;
    let saved = _i18nOrigAttr.get(el);
    if (!saved) {
      saved = {
        placeholder: el.getAttribute('placeholder'),
        title: el.getAttribute('title'),
        ariaLabel: el.getAttribute('aria-label'),
      };
      _i18nOrigAttr.set(el, saved);
    }
    if (saved.placeholder) {
      const trPh = map[saved.placeholder.trim()];
      el.setAttribute('placeholder', trPh || saved.placeholder);
    }
    if (saved.title) {
      const trTi = map[saved.title.trim()];
      el.setAttribute('title', trTi || saved.title);
    }
    if (saved.ariaLabel) {
      const trAria = map[saved.ariaLabel.trim()];
      el.setAttribute('aria-label', trAria || saved.ariaLabel);
    }
  });

  const btn = $('btnLangToggle');
  if (btn) btn.textContent = _i18nLang.toUpperCase();
}

export function initI18n() {
  const init = window.__INITIAL_I18N__;
  if (init && typeof init === 'object') {
    setI18nBundle(init.lang_code || 'ru', init);
    applyI18nToDom();
  }
}

export async function switchUiLanguage(lang) {
  const target = String(lang || 'ru').trim().toLowerCase();
  if (!target) return;
  try {
    const res = await apiPost('/api/language', { ui_language: target });
    if (res && res.ok) {
      setI18nBundle(res.ui_language || target, res.i18n || {});
      applyI18nToDom();
      if ($('ui_language')) $('ui_language').value = res.ui_language || target;
      for (const cb of _i18nListeners) {
        try { await cb(res); } catch (_e) {}
      }
      showToast(tr('lang_switched') || 'Language updated');
    } else {
      showToast((res && res.error) || 'Failed to change language');
    }
  } catch (_e) {
    showToast(tr('no_connection') || 'Connection error');
  }
}

export function toggleUiLanguage() {
  return switchUiLanguage(getUiLang() === 'ru' ? 'en' : 'ru');
}
