import { $, apiPost, esc, markSavedInput, showToast } from './api.js';
import { getUiLang, tr } from './i18n.js';
import { setDirty } from './state.js';

function _renderKeysList(keys, activeIdx = 0) {
  const kl = $('keysList');
  if (!kl) return;
  kl.innerHTML = '';
  const list = Array.isArray(keys) ? keys : [];
  const act = Number(activeIdx || 0);
  if (!list.length) {
    kl.innerHTML = `<div style="color:var(--muted);font-size:12px;">${esc(tr('no_keys_added') || 'Ключи не добавлены')}</div>`;
    return;
  }
  for (const item of list) {
    const isAct = item.index === act;
    const badge = isAct ? ` <span style="color:#4ade80;font-size:11px;font-weight:600;">${esc(tr('key_active') || '[активный]')}</span>` : '';
    const div = document.createElement('div');
    div.className = 'list-item';
    div.innerHTML = `<span>#${item.index + 1} <code>${esc(item.masked)}</code>${badge}</span><button class="btn danger" type="button" onclick="delPoolKey(${item.index})">✕</button>`;
    kl.appendChild(div);
  }
}

export async function addPoolKey() {
  const inp = $('new_pool_key');
  const key = (inp?.value || '').trim();
  if (!key) { showToast('Введи API-ключ'); return; }
  const d = await apiPost('/api/keys/add', { key });
  if (d.ok) {
    if (inp) inp.value = '';
    const keys = d.api_keys || [];
    _lastKeyCount = keys.length;
    _renderKeysList(keys, Number(d.active_key_index || 0));
    _syncSubagentSliderHint($('max_subagents')?.value || 1, _lastKeyCount);
    _invalidateProvider('gemini');
    showToast('Ключ добавлен в пул!');
  } else {
    showToast(d.error || 'Ошибка');
  }
}

export async function delPoolKey(idx) {
  const d = await apiPost('/api/keys/delete', { index: idx });
  if (d.ok) {
    const keys = d.api_keys || [];
    _lastKeyCount = keys.length;
    _renderKeysList(keys, Number(d.active_key_index || 0));
    _syncSubagentSliderHint($('max_subagents')?.value || 1, _lastKeyCount);
    _invalidateProvider('gemini');
    showToast('Ключ удалён');
  } else {
    showToast(d.error || 'Ошибка');
  }
}

let _brandListenerBound = false;
let _subagentSliderBound = false;
let _compatWarnListenersBound = false;
let _providerCheckListenersBound = false;
let _lastKeyCount = 0;
let _compatPresets = {};
let _lastCompatHasKey = false;
let _lastCompatConfigured = false;
let _lastGroqHasKey = false;
let _lastDgHasKey = false;
let _lastOllamaInfo = null;

const _VERIFIED_STORAGE_KEY = 'friday_verified_providers_v1';
let _verifiedProviders = {};
const _providerFailState = {};
try {
  const savedV = sessionStorage.getItem(_VERIFIED_STORAGE_KEY);
  if (savedV) _verifiedProviders = JSON.parse(savedV) || {};
} catch (_e) {
  _verifiedProviders = {};
}

function _persistVerifiedMap() {
  try { sessionStorage.setItem(_VERIFIED_STORAGE_KEY, JSON.stringify(_verifiedProviders)); } catch (_e) {}
}

function _setHonestBadge(id, kind, text) {
  const el = $(id);
  if (!el) return;
  el.textContent = text;
  el.className = 'status-tag' + (kind === 'on' ? ' on' : kind === 'warn' ? ' warn' : kind === 'err' ? ' err' : '');
}

function _providerSig(prov) {
  if (prov === 'gemini') {
    const newK = ($('new_pool_key')?.value || '').trim();
    return `${($('model')?.value || '').trim()}|pool:${_lastKeyCount}|typed:${newK ? newK.slice(-6) : ''}`;
  }
  if (prov === 'groq') {
    const newK = ($('groq_api_key')?.value || '').trim();
    return `${($('groq_model')?.value || '').trim()}|has:${_lastGroqHasKey}|typed:${newK ? newK.slice(-6) : ''}`;
  }
  if (prov === 'deepgram') {
    const newK = ($('deepgram_api_key')?.value || '').trim();
    return `has:${_lastDgHasKey}|typed:${newK ? newK.slice(-6) : ''}`;
  }
  const newK = ($('openai_compat_api_key')?.value || '').trim();
  const preset = ($('openai_compat_preset')?.value || '').trim();
  const url = ($('openai_compat_base_url')?.value || '').trim();
  const mdl = ($('openai_compat_model')?.value || '').trim();
  return `${preset}|${url}|${mdl}|has:${_lastCompatHasKey}|cfg:${_lastCompatConfigured}|typed:${newK ? newK.slice(-6) : ''}`;
}

function _isProviderConfiguredNow(prov) {
  if (prov === 'gemini') return _lastKeyCount > 0 || !!($('new_pool_key')?.value || '').trim();
  if (prov === 'groq') return _lastGroqHasKey || !!($('groq_api_key')?.value || '').trim();
  if (prov === 'deepgram') return _lastDgHasKey || !!($('deepgram_api_key')?.value || '').trim();
  const preset = ($('openai_compat_preset')?.value || '').trim();
  const url = ($('openai_compat_base_url')?.value || '').trim();
  const hasKey = _lastCompatHasKey || !!($('openai_compat_api_key')?.value || '').trim();
  if (_isLocalCompatTarget(url, preset)) return !!url || _lastCompatConfigured;
  return hasKey && !!url;
}

function _refreshProviderBadge(prov) {
  const badgeMap = {
    gemini: 'badgeGeminiStatus',
    groq: 'badgeGroqKey',
    openai_compat: 'badgeCompatKey',
    deepgram: 'badgeDgKey',
  };
  const bId = badgeMap[prov];
  if (!bId) return;
  if (!_isProviderConfiguredNow(prov)) {
    _setHonestBadge(bId, 'none', prov === 'openai_compat' ? (tr('badge_not_set') || 'Не настроен') : (tr('badge_unset') || 'Не задан'));
    return;
  }
  const sig = _providerSig(prov);
  if (_providerFailState[prov] && _providerFailState[prov] === sig) {
    _setHonestBadge(bId, 'err', '✕ Ошибка');
    return;
  }
  if (_verifiedProviders[prov] && _verifiedProviders[prov] === sig) {
    _setHonestBadge(bId, 'on', '✓ Проверено');
    return;
  }
  _setHonestBadge(bId, 'warn', 'Не проверен');
}

function _refreshAllProviderBadges() {
  for (const p of ['gemini', 'openai_compat', 'groq', 'deepgram']) {
    _refreshProviderBadge(p);
  }
}

function _invalidateProvider(prov) {
  delete _verifiedProviders[prov];
  delete _providerFailState[prov];
  _persistVerifiedMap();
  _refreshProviderBadge(prov);
  const msgIds = {
    gemini: 'geminiTestStatus',
    groq: 'groqTestStatus',
    openai_compat: 'compatTestStatus',
    deepgram: 'dgTestStatus',
  };
  const msgEl = $(msgIds[prov]);
  if (msgEl && _isProviderConfiguredNow(prov)) {
    msgEl.style.color = 'var(--muted)';
    msgEl.textContent = 'Настройки изменены — нажми «Проверить» для проверки ключа и модели.';
  } else if (msgEl) {
    msgEl.textContent = '';
  }
}

function _isOllamaCompatTarget(baseUrl, preset) {
  const u = String(baseUrl || '').toLowerCase();
  return preset === 'ollama' || u.includes(':11434') || u.includes('ollama');
}

function _isLocalCompatTarget(baseUrl, preset) {
  const u = String(baseUrl || '').toLowerCase();
  return (
    preset === 'ollama' ||
    preset === 'lmstudio' ||
    /(?:localhost|127\.0\.0\.1|192\.168\.|10\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(u) ||
    u.includes(':11434') ||
    u.includes(':1234')
  );
}

export function renderCompatModelWarning(el, modelName, baseUrl, preset = '', ollamaInfo = null) {
  if (!el) return;
  const mdl = String(modelName || '').trim();
  const isLocal = _isLocalCompatTarget(baseUrl, preset);
  if (!mdl || (!isLocal && !ollamaInfo)) {
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }

  let paramSizeB = 0;
  const infoSize = ollamaInfo && ollamaInfo.parameter_size ? String(ollamaInfo.parameter_size) : '';
  const sizeSrc = `${infoSize} ${mdl}`;
  const m = sizeSrc.match(/(?:^|[:/_\-\s])(\d+(?:\.\d+)?)\s*b(?:\b|[_:\-])/i);
  if (m) {
    paramSizeB = parseFloat(m[1]);
  } else if (/(?:^|[:\-_])(?:mini|small|nano|tiny)(?:\b|$)/i.test(mdl)) {
    paramSizeB = 4;
  }

  const msgs = [];
  let level = 'info';

  if (ollamaInfo && ollamaInfo.supports_tools === false) {
    level = 'warn';
    msgs.push(`⚠ Модель <b>${esc(mdl)}</b> не поддерживает вызов инструментов (<code>tools</code>) — команды ПК и браузера работать не будут.`);
  }
  if (paramSizeB > 0 && paramSizeB <= 9.5) {
    level = 'warn';
    msgs.push(
      `⚠ <b>Ограничения локальной модели (~${paramSizeB}B):</b> простые команды (открыть, громкость, музыка, таймер) и обычный чат работают, ` +
      `но сложные многошаговые сценарии (веб-формы 2ГИС/YCLIENTS, редкие инструменты, длинный контекст) могут ошибаться. ` +
      `Для стабильной работы всех инструментов рекомендуются <b>14B–32B</b> (<code>qwen2.5:14b</code>, <code>qwen3:14b</code>) или облако (Gemini / Groq / OpenRouter).`
    );
  } else if (paramSizeB >= 10 && paramSizeB <= 15) {
    msgs.push(
      `ℹ Локальная модель (~${paramSizeB}B) уверенно справляется с большинством команд; для Ollama рекомендуется контекст от <b>16K</b> (~10–12 ГБ VRAM).`
    );
  }
  if (ollamaInfo && ollamaInfo.supports_vision === false) {
    msgs.push('Скриншоты и фото отключены (нет Vision; нужна VL-модель вроде <code>qwen2.5vl</code>).');
  }

  if (!msgs.length) {
    el.style.display = 'none';
    el.innerHTML = '';
    return;
  }

  if (level === 'warn') {
    el.style.background = 'rgba(245, 158, 11, 0.12)';
    el.style.border = '1px solid rgba(245, 158, 11, 0.35)';
    el.style.color = '#fcd34d';
  } else {
    el.style.background = 'rgba(56, 189, 248, 0.10)';
    el.style.border = '1px solid rgba(56, 189, 248, 0.28)';
    el.style.color = '#bae6fd';
  }
  el.innerHTML = msgs.join('<br>');
  el.style.display = 'block';
}

function _syncOllamaCtxVisibility() {
  const ctxBox = $('ollamaCtxBox');
  if (!ctxBox) return;
  const preset = $('openai_compat_preset')?.value || '';
  const url = $('openai_compat_base_url')?.value || '';
  ctxBox.style.display = _isOllamaCompatTarget(url, preset) ? 'block' : 'none';
}

function _refreshBrainCompatWarning(ollamaInfo = null) {
  if (ollamaInfo) _lastOllamaInfo = ollamaInfo;
  _syncOllamaCtxVisibility();
  const prov = $('llm_provider')?.value || 'gemini';
  const pri = $('hybrid_primary')?.value || 'gemini';
  const sec = $('hybrid_secondary')?.value || 'groq';
  const compatActive = prov === 'openai_compat' || (prov === 'hybrid' && (pri === 'openai_compat' || sec === 'openai_compat'));
  const warnEl = $('compatModelWarning');
  if (!warnEl) return;
  if (!compatActive) {
    warnEl.style.display = 'none';
    return;
  }
  renderCompatModelWarning(
    warnEl,
    $('openai_compat_model')?.value || '',
    $('openai_compat_base_url')?.value || '',
    $('openai_compat_preset')?.value || '',
    _lastOllamaInfo
  );
}

function _syncCompatKeyPlaceholder(preset, hasKey) {
  const isLocal = preset === 'ollama' || preset === 'lmstudio';
  let ph = 'sk-... (API-ключ)';
  if (isLocal) ph = 'Не нужен для локальной модели';
  else if (preset === 'zai') ph = 'Ключ Z.ai (id.secret с z.ai)';
  else if (preset === 'openrouter') ph = 'sk-or-...';
  markSavedInput(
    $('openai_compat_api_key'),
    !!hasKey,
    tr('key_saved_hint') || '✓ Ключ сохранён (введи новый для замены)',
    ph
  );
}

const _PROVIDER_LABELS = {
  gemini: 'Gemini',
  openai_compat: 'OpenAI-compat / Z.ai',
  groq: 'Groq LPU',
};

const _DEFAULT_COMPAT_PRESETS = {
  zai: { base_url: 'https://api.z.ai/api/paas/v4', model: 'glm-4.5-flash', local: false },
  openrouter: { base_url: 'https://openrouter.ai/api/v1', model: 'google/gemini-2.5-flash', local: false },
  deepseek: { base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', local: false },
  openai: { base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', local: false },
  ollama: { base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:14b', local: true },
  lmstudio: { base_url: 'http://127.0.0.1:1234/v1', model: 'local-model', local: true },
  custom: { base_url: '', model: '', local: false },
};

function _ensureCompatDefaultsPopulated() {
  const pSel = $('openai_compat_preset');
  const urlInp = $('openai_compat_base_url');
  const mdlInp = $('openai_compat_model');
  const preset = (pSel?.value || '').trim() || 'zai';
  if (pSel && !pSel.value) pSel.value = preset;
  const meta = _compatPresets[preset] || _DEFAULT_COMPAT_PRESETS[preset];
  if (meta && preset !== 'custom') {
    if (urlInp && !urlInp.value.trim() && meta.base_url) urlInp.value = meta.base_url;
    if (mdlInp && !mdlInp.value.trim() && meta.model) mdlInp.value = meta.model;
  }
  _syncCompatKeyPlaceholder(preset, _lastCompatHasKey);
  _refreshProviderBadge('openai_compat');
}

export function syncLlmProviderUI() {
  const prov = $('llm_provider')?.value || 'gemini';
  const hyBox = $('hybridConfigBox');
  const priSel = $('hybrid_primary');
  const secSel = $('hybrid_secondary');
  const roleSel = $('hybrid_role');
  const roleBox = $('hybridRoleBox');
  const sumEl = $('hybridRouteSummary');

  if (hyBox) hyBox.style.display = prov === 'hybrid' ? 'block' : 'none';

  const active = new Set();
  if (prov === 'hybrid') {
    const pri = priSel?.value || 'gemini';
    active.add(pri);
    if (secSel) {
      for (const opt of secSel.options) {
        opt.disabled = opt.value === pri;
      }
      if (secSel.value === pri) secSel.value = 'none';
    }
    const sec = secSel?.value || 'none';
    if (sec !== 'none') active.add(sec);
    if (roleBox) roleBox.style.display = sec !== 'none' ? 'block' : 'none';
    if (sumEl) {
      const priLbl = _PROVIDER_LABELS[pri] || pri;
      if (sec === 'none') {
        sumEl.textContent = `Работает только основная модель: ${priLbl}.`;
      } else {
        const secLbl = _PROVIDER_LABELS[sec] || sec;
        const role = roleSel?.value || 'fallback_only';
        sumEl.textContent = role === 'fast_and_fallback'
          ? `Умные задачи → ${priLbl} · быстрые команды и резерв → ${secLbl}`
          : `Основной мозг → ${priLbl} · при сбое резерв → ${secLbl}`;
      }
    }
  } else {
    active.add(prov);
  }

  if ($('providerCardGemini')) $('providerCardGemini').style.display = active.has('gemini') ? 'block' : 'none';
  if ($('openaiCompatBox')) $('openaiCompatBox').style.display = active.has('openai_compat') ? 'block' : 'none';
  if ($('providerCardGroq')) $('providerCardGroq').style.display = active.has('groq') ? 'block' : 'none';
  if (active.has('openai_compat')) _ensureCompatDefaultsPopulated();
  _refreshBrainCompatWarning();
}

export function syncNetModeUI() {
  const mode = $('net_mode')?.value || 'auto';
  const box = $('customProxyBox');
  if (box) box.style.display = mode === 'proxy' ? 'block' : 'none';
  const sdnsBox = $('smartDnsBox');
  if (sdnsBox) sdnsBox.style.display = mode === 'smartdns' ? 'block' : 'none';
  const hint = $('netModeHint');
  if (hint) {
    if (mode === 'proxy') {
      hint.textContent = 'Весь внешний трафик (LLM, голос, Telegram) пойдёт через указанный прокси с удалённым DNS.';
    } else if (mode === 'smartdns') {
      hint.textContent = 'Только облачные ИИ-API (Gemini, Groq, OpenAI, OpenRouter, Deepgram) резолвятся через указанный SmartDNS без системного VPN.';
    } else if (mode === 'direct') {
      hint.textContent = 'Принудительно напрямую (системный прокси Windows, SmartDNS и переменные среды игнорируются).';
    } else {
      hint.textContent = 'Подхватывает VPN (TUN), системный прокси Windows (v2rayN/Hiddify/Clash) или идёт напрямую.';
    }
  }
}

export function applyProxyPreset(url) {
  if ($('net_mode')) $('net_mode').value = 'proxy';
  if ($('proxy')) $('proxy').value = url || '';
  syncNetModeUI();
  setDirty(true, 'settings');
}

export function applySmartDnsPreset(val) {
  if ($('net_mode')) $('net_mode').value = 'smartdns';
  if ($('smart_dns')) $('smart_dns').value = val || '';
  syncNetModeUI();
  setDirty(true, 'settings');
}

export async function testNetworkConnection() {
  const out = $('netDiagResult');
  if (out) {
    out.style.color = 'var(--muted)';
    out.textContent = 'Проверяю связь (LLM, Edge-TTS, Telegram)...';
  }
  try {
    const res = await apiPost('/api/network/test', {
      net_mode: $('net_mode')?.value || 'auto',
      proxy: ($('proxy')?.value || '').trim(),
      smart_dns: ($('smart_dns')?.value || '').trim(),
    });
    if (!out) return;
    const checks = Array.isArray(res && res.checks) ? res.checks : [];
    const pills = checks.map((c) => {
      const cls = c.ok ? 'on' : '';
      const clr = c.ok ? '#4ade80' : '#f87171';
      return `<span class="status-tag ${cls}" style="color:${clr};margin-right:6px;margin-top:4px;display:inline-flex;">${esc(c.name)}: ${esc(c.detail || (c.ok ? 'OK' : 'Ошибка'))}</span>`;
    }).join('');
    const hint = res && res.hint ? `<div style="margin-top:5px;color:#fbbf24;">${esc(res.hint)}</div>` : '';
    out.innerHTML = (pills || `<span style="color:var(--err);">${esc((res && res.error) || 'Нет ответа')}</span>`) + hint;
  } catch (_e) {
    if (out) {
      out.style.color = 'var(--err)';
      out.textContent = 'Ошибка соединения с панелью.';
    }
  }
}

export function onOpenaiCompatPresetChange() {
  const preset = $('openai_compat_preset')?.value || 'openrouter';
  const meta = _compatPresets[preset];
  if (meta) {
    if ($('openai_compat_base_url') && (meta.base_url || preset !== 'custom')) {
      $('openai_compat_base_url').value = meta.base_url || '';
    }
    if ($('openai_compat_model') && meta.model) {
      $('openai_compat_model').value = meta.model;
    }
  }
  _lastOllamaInfo = null;
  _syncCompatKeyPlaceholder(preset, _lastCompatHasKey);
  _refreshBrainCompatWarning();
  _invalidateProvider('openai_compat');
}

export async function testOpenaiCompat() {
  const st = $('compatTestStatus');
  if (st) {
    st.style.color = 'var(--muted)';
    st.textContent = 'Проверяю ключ и модель...';
  }
  const d = await apiPost('/api/llm/test_compat', {
    base_url: ($('openai_compat_base_url')?.value || '').trim(),
    api_key: ($('openai_compat_api_key')?.value || '').trim(),
    model: ($('openai_compat_model')?.value || '').trim(),
  });
  const sig = _providerSig('openai_compat');
  if (d && d.ok) {
    delete _providerFailState.openai_compat;
    _verifiedProviders.openai_compat = sig;
    _persistVerifiedMap();
    _refreshProviderBadge('openai_compat');
    if (st) {
      const modelsList = Array.isArray(d.models) ? d.models : [];
      const cnt = modelsList.length;
      const locTag = d.local ? 'локально' : 'облако';
      const mdlInp = $('openai_compat_model');
      if (d.local && cnt > 0 && mdlInp) {
        const curMdl = mdlInp.value.trim();
        if (!curMdl || !modelsList.includes(curMdl)) {
          mdlInp.value = modelsList[0];
          _verifiedProviders.openai_compat = _providerSig('openai_compat');
          _persistVerifiedMap();
          setDirty(true, 'settings');
        }
      }
      const shownMdl = mdlInp?.value.trim() || d.model || (cnt > 0 ? modelsList[0] : '');
      st.style.color = 'var(--ok)';
      st.textContent = d.model_verified && shownMdl
        ? `✓ Ключ и модель ${shownMdl} работают (${d.latency_ms} мс, ${locTag})`
        : `✓ Подключено (${d.latency_ms} мс, ${locTag}, моделей: ${cnt})`;
      _refreshBrainCompatWarning(d.ollama_info || null);
    }
  } else {
    delete _verifiedProviders.openai_compat;
    _providerFailState.openai_compat = sig;
    _persistVerifiedMap();
    _refreshProviderBadge('openai_compat');
    if (st) {
      st.style.color = 'var(--danger, #f87171)';
      st.textContent = `✕ ${(d && d.error) || 'нет ответа'}`;
      _refreshBrainCompatWarning();
    }
  }
}

export async function testProvider(provider) {
  const prov = String(provider || '').trim().toLowerCase();
  const statusMap = {
    gemini: 'geminiTestStatus',
    groq: 'groqTestStatus',
    deepgram: 'dgTestStatus',
  };
  const st = $(statusMap[prov]);
  if (st) {
    st.style.color = 'var(--muted)';
    st.textContent = 'Проверяю подключение и модель...';
  }
  const payload = {
    provider: prov,
    net_mode: $('net_mode')?.value || 'auto',
    proxy: ($('proxy')?.value || '').trim(),
    smart_dns: ($('smart_dns')?.value || '').trim(),
  };
  if (prov === 'gemini') {
    payload.api_key = ($('new_pool_key')?.value || '').trim();
    payload.model = ($('model')?.value || '').trim();
  } else if (prov === 'groq') {
    payload.api_key = ($('groq_api_key')?.value || '').trim();
    payload.model = ($('groq_model')?.value || '').trim();
  } else if (prov === 'deepgram') {
    payload.api_key = ($('deepgram_api_key')?.value || '').trim();
  }

  let d = null;
  try {
    d = await apiPost('/api/llm/test_provider', payload);
  } catch (_e) {
    d = { ok: false, error: 'Ошибка соединения с панелью.' };
  }

  const sig = _providerSig(prov);
  if (d && d.ok) {
    delete _providerFailState[prov];
    _verifiedProviders[prov] = sig;
    _persistVerifiedMap();
    _refreshProviderBadge(prov);
    if (st) {
      st.style.color = 'var(--ok)';
      if (prov === 'deepgram') {
        st.textContent = `✓ Ключ Deepgram работает (${d.latency_ms || 0} мс)`;
      } else {
        const mdlNote = d.model_verified && payload.model ? ` · модель ${payload.model} доступна` : `, моделей: ${d.models_count || 0}`;
        st.textContent = `✓ Подключено (${d.latency_ms || 0} мс${mdlNote})`;
      }
    }
  } else {
    delete _verifiedProviders[prov];
    _providerFailState[prov] = sig;
    _persistVerifiedMap();
    _refreshProviderBadge(prov);
    if (st) {
      st.style.color = 'var(--danger, #f87171)';
      st.textContent = `✕ ${(d && d.error) || 'Ошибка проверки'}`;
    }
  }
}

function _syncSubagentSliderHint(val, keyCount) {
  const n = Math.max(1, Math.min(6, Number(val || 1)));
  const badge = $('maxSubagentsVal');
  if (badge) {
    if (n === 1) badge.textContent = tr('subagent_1') || '1 поток';
    else if (n <= 4) badge.textContent = tr('subagent_n_few', { n }) || `${n} потока`;
    else badge.textContent = tr('subagent_n_many', { n }) || `${n} потоков`;
  }
  const hint = $('maxSubagentsHint');
  if (!hint) return;
  if (n === 1) {
    hint.textContent = tr('subagent_free') || 'Free Tier режим: 1 фоновая задача (остальные ждут в очереди — минимум 429).';
  } else if (n <= 3) {
    hint.textContent = keyCount >= n
      ? (tr('subagent_bal_ok', { n, keys: keyCount }) || `Сбалансировано: ${n} параллельных потока распределяются по ${keyCount} ключам.`)
      : (tr('subagent_bal_warn', { n }) || `Средний режим (${n} потока): для Free Tier добавь ещё ключи Gemini или поставь 1.`);
  } else {
    hint.textContent = tr('subagent_turbo', { n }) || `Turbo (${n} потоков): рекомендуется платный биллинг Gemini или пул от ${n} ключей.`;
  }
}

export function applyAssistantBrand(rawName) {
  const lang = getUiLang();
  const defName = lang === 'en' ? 'Friday' : 'Пятница';
  let name = (rawName || '').trim() || defName;
  if (lang !== 'ru' && name === 'Пятница') name = 'Friday';
  document.title = name;
  document.querySelectorAll('[data-brand-name]').forEach((el) => {
    el.textContent = name;
  });
  if ($('chatInput')) $('chatInput').placeholder = tr('chat_placeholder', { name }) || `Напиши «${name}» или вставь фото (Ctrl+V)...`;
  if ($('voicePaneDesc')) $('voicePaneDesc').textContent = tr('voice_desc', { name }) || `Голос «${name}», микрофон и активация`;
  if ($('lblWakeAlways')) $('lblWakeAlways').textContent = tr('wake_always', { name }) || `Всегда слушать имя («${name}»)`;
  if ($('lblAutostart')) $('lblAutostart').textContent = tr('autostart_lbl', { name }) || `Запускать «${name}» вместе с Windows`;
  if ($('ayugram_away_signature')) $('ayugram_away_signature').placeholder = tr('away_sig', { name }) || `Подпись (— ${name})`;
}

export function applyBrainState(d) {
  const uiSel = $('ui_language');
  if (uiSel && Array.isArray(d.ui_languages) && d.ui_languages.length) {
    uiSel.innerHTML = '';
    for (const item of d.ui_languages) {
      const o = document.createElement('option');
      o.value = item.code;
      o.textContent = `${item.native_name} (${String(item.code || '').toUpperCase()})`;
      uiSel.appendChild(o);
    }
  }
  if (uiSel && d.ui_language) uiSel.value = d.ui_language;

  const spSel = $('speech_language');
  if (spSel && Array.isArray(d.speech_languages) && d.speech_languages.length) {
    spSel.innerHTML = '';
    for (const item of d.speech_languages) {
      const o = document.createElement('option');
      o.value = item.code;
      o.textContent = item.label || item.code;
      spSel.appendChild(o);
    }
  }
  if (spSel) spSel.value = d.speech_language || d.ui_language || 'ru';

  if ($('assistant_name')) {
    $('assistant_name').value = d.assistant_name || 'Пятница';
    if (!_brandListenerBound) {
      _brandListenerBound = true;
      $('assistant_name').addEventListener('input', (ev) => applyAssistantBrand(ev.target.value));
    }
  }
  if ($('assistant_gender')) $('assistant_gender').value = d.assistant_gender || 'female';
  applyAssistantBrand(d.assistant_name);
  if ($('wake_words')) $('wake_words').value = d.wake_words || '';
  if ($('llm_provider')) $('llm_provider').value = d.llm_provider || 'gemini';
  if ($('hybrid_primary')) $('hybrid_primary').value = d.hybrid_primary || 'gemini';
  if ($('hybrid_secondary')) $('hybrid_secondary').value = d.hybrid_secondary || 'groq';
  if ($('hybrid_role')) $('hybrid_role').value = d.hybrid_role || 'fast_and_fallback';
  _compatPresets = d.openai_compat_presets || _DEFAULT_COMPAT_PRESETS;
  if ($('openai_compat_preset')) $('openai_compat_preset').value = d.openai_compat_preset || 'zai';
  if ($('openai_compat_base_url')) $('openai_compat_base_url').value = d.openai_compat_base_url || '';
  if ($('openai_compat_model')) $('openai_compat_model').value = d.openai_compat_model || '';
  if ($('ollama_num_ctx')) $('ollama_num_ctx').value = String(d.ollama_num_ctx ?? 0);
  if (!_compatWarnListenersBound) {
    _compatWarnListenersBound = true;
    $('openai_compat_model')?.addEventListener('input', () => { _lastOllamaInfo = null; _refreshBrainCompatWarning(); });
    $('openai_compat_base_url')?.addEventListener('input', () => { _lastOllamaInfo = null; _refreshBrainCompatWarning(); });
  }
  _lastCompatHasKey = !!d.has_openai_compat_key;
  _lastCompatConfigured = !!d.openai_compat_configured;
  _lastGroqHasKey = !!d.has_groq_key;
  _lastDgHasKey = !!d.has_deepgram_key;
  _syncCompatKeyPlaceholder(d.openai_compat_preset || 'zai', _lastCompatHasKey);
  syncLlmProviderUI();
  if ($('groq_model')) $('groq_model').value = d.groq_model || 'qwen/qwen3.8-27b';
  if ($('net_mode')) $('net_mode').value = d.net_mode || 'auto';
  if ($('proxy_bypass_lan')) $('proxy_bypass_lan').checked = d.proxy_bypass_lan !== false;
  if ($('proxy')) $('proxy').value = d.proxy || '';
  if ($('smart_dns')) $('smart_dns').value = d.smart_dns || '';
  const netSnap = d.network_status || {};
  const netBadge = $('netStatusBadge');
  if (netBadge) {
    const bad = netSnap.source === 'windows_unreachable_fallback';
    if (netSnap.net_mode === 'smartdns') {
      netBadge.textContent = netSnap.configured_smart_dns ? `✓ SmartDNS: ${netSnap.configured_smart_dns}` : '⚠ SmartDNS не задан';
      netBadge.className = 'status-tag' + (netSnap.configured_smart_dns ? ' on' : '');
    } else {
      netBadge.textContent = netSnap.effective_proxy ? `✓ ${netSnap.effective_proxy}` : (bad ? '⚠ Прокси офлайн → напрямую' : '✓ Напрямую / VPN');
      netBadge.className = 'status-tag' + (!bad ? ' on' : '');
    }
  }
  syncNetModeUI();
  if ($('max_steps')) $('max_steps').value = d.max_steps || 10;
  _lastKeyCount = (d.api_keys || []).length;
  const subSl = $('max_subagents');
  if (subSl) {
    const val = Math.max(1, Math.min(6, Number(d.max_subagents || 1)));
    subSl.value = String(val);
    _syncSubagentSliderHint(val, _lastKeyCount);
    if (!_subagentSliderBound) {
      _subagentSliderBound = true;
      subSl.addEventListener('input', (ev) => _syncSubagentSliderHint(ev.target.value, _lastKeyCount));
    }
  }

  const ms = $('model');
  if (ms) {
    ms.innerHTML = '';
    for (const m of (d.models || [])) {
      const o = document.createElement('option');
      o.value = m;
      o.textContent = m;
      if (m === d.model) o.selected = true;
      ms.appendChild(o);
    }
  }

  markSavedInput($('groq_api_key'), !!d.has_groq_key, tr('key_saved_hint') || '✓ Ключ сохранён (введи новый для замены)', 'gsk_...');
  markSavedInput($('deepgram_api_key'), !!d.has_deepgram_key, tr('key_saved_hint') || '✓ Ключ сохранён (введи новый для замены)', 'Deepgram Nova-3');

  _refreshAllProviderBadges();
  if (!_providerCheckListenersBound) {
    _providerCheckListenersBound = true;
    $('model')?.addEventListener('change', () => _invalidateProvider('gemini'));
    $('new_pool_key')?.addEventListener('input', () => _invalidateProvider('gemini'));
    $('groq_model')?.addEventListener('change', () => _invalidateProvider('groq'));
    $('groq_api_key')?.addEventListener('input', () => _invalidateProvider('groq'));
    $('openai_compat_base_url')?.addEventListener('input', () => _invalidateProvider('openai_compat'));
    $('openai_compat_model')?.addEventListener('input', () => _invalidateProvider('openai_compat'));
    $('openai_compat_api_key')?.addEventListener('input', () => _invalidateProvider('openai_compat'));
    $('deepgram_api_key')?.addEventListener('input', () => _invalidateProvider('deepgram'));
  }

  _renderKeysList(d.api_keys || [], Number(d.active_key_index || 0));
}
