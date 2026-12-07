import { $, apiGet, apiPost, showToast } from './api.js';
import { applyAppearance, discardAppearance, saveAppearance } from './appearance.js';
import { renderCompatModelWarning } from './brain.js';
import { switchUiLanguage } from './i18n.js';
import { showTab } from './nav.js';
import { loadState } from './state.js';

const _OB_DISMISS_KEY = 'friday_onboarding_dismissed_v1';
const _OB_DRAFT_KEY = 'friday_onboarding_draft_v1';
const _OB_MODE_STEPS = {
  full: [1, 2, 3, 4, 5, 6],
  quick: [1, 2, 3, 6],
};

const _OB_PROVIDER_META = {
  gemini: {
    placeholder: 'AIzaSy... (ключ Gemini)',
    hint: 'Бесплатный ключ Google AI Studio (aistudio.google.com). В РФ/РБ может потребоваться прокси.',
  },
  groq: {
    placeholder: 'gsk_... (ключ Groq)',
    hint: 'Быстрый и бесплатный старт (console.groq.com) на Qwen 3 / GPT-OSS / Whisper. В РФ нужен VPN или прокси (через SmartDNS возвращает 403).',
  },
  openai_compat: {
    label: 'API-ключ (Z.ai / DeepSeek / Ollama)',
    placeholder: 'Ключ Z.ai (id.secret) / DeepSeek (или пусто для Ollama)',
    hint: 'Z.ai (glm-4.5-flash) работает в РФ бесплатно без карты и VPN; также DeepSeek, OpenRouter и локальные Ollama / LM Studio.',
  },
  hybrid: {
    label: 'Ключ основной модели',
    placeholder: 'API-ключ основной модели',
    hint: 'Гибридный режим: основная модель ведёт диалог, дополнительная страхует при сбое или ускоряет простые команды.',
  },
};

const _OB_PROVIDER_SHORT = {
  gemini: 'Google Gemini',
  groq: 'Groq LPU',
  openai_compat: 'Z.ai / OpenAI-compat',
};

function _obIsLocalCompatUrl(u) {
  const s = String(u || '').trim();
  if (!s) return false;
  if (/^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0|192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(s)) {
    return true;
  }
  return /:(11434|1234)(?:\/|$)/.test(s);
}

function _obDetectCompatPreset(u) {
  const s = String(u || '').toLowerCase();
  if (s.includes(':11434') || s.includes('ollama')) return 'ollama';
  if (s.includes(':1234') || s.includes('lmstudio')) return 'lmstudio';
  if (s.includes('api.z.ai') || s.includes('bigmodel.cn')) return 'zai';
  if (s.includes('deepseek.com')) return 'deepseek';
  if (s.includes('api.openai.com')) return 'openai';
  if (s.includes('openrouter.ai')) return 'openrouter';
  return 'custom';
}

const _OB_ENGINEER_LABELS = {
  claude_code: 'Claude Code CLI',
  codex: 'OpenAI Codex CLI',
  gemini_cli: 'Gemini CLI',
};

let _obStep = 1;
let _obMode = 'full';
let _obLastState = null;
let _obAutoChecked = false;
let _obProvider = 'gemini';
let _obNetMode = 'auto';
let _obThemeChanged = false;
let _obProxyTouched = false;
let _obNetTouched = false;
let _obCompatWarnBound = false;
let _obDetectedLocal = null;
let _obMicTimer = null;
let _obMicProbing = false;
let _obVpTimer = null;
let _obVpActive = false;
let _obDraft = null;
let _obDraftBound = false;

function _obReadDraft() {
  if (_obDraft && typeof _obDraft === 'object') return _obDraft;
  try {
    const raw = sessionStorage.getItem(_OB_DRAFT_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') {
        _obDraft = parsed;
        return parsed;
      }
    }
  } catch (_e) {}
  return null;
}

function _obSaveDraft() {
  const modal = $('onboardingModal');
  if (modal && modal.style.display === 'none') return;
  const draft = {
    step: _obStep,
    mode: _obMode,
    provider: _obProvider,
    hybrid_primary: $('ob_hybrid_primary')?.value || 'gemini',
    hybrid_secondary: $('ob_hybrid_secondary')?.value || 'openai_compat',
    hybrid_role: $('ob_hybrid_role')?.value || 'fallback_only',
    net_mode: _obNetMode,
    net_touched: _obNetTouched,
    proxy_touched: _obProxyTouched,
    user_name: $('ob_user_name')?.value || '',
    assistant_name: $('ob_assistant_name')?.value || '',
    api_key: $('ob_api_key')?.value || '',
    secondary_api_key: $('ob_secondary_api_key')?.value || '',
    compat_url: $('ob_compat_url')?.value || '',
    compat_model: $('ob_compat_model')?.value || '',
    compat_preset: $('ob_compat_preset')?.value || '',
    proxy: $('ob_proxy')?.value || '',
    smart_dns: $('ob_smart_dns')?.value || '',
    mic_device: $('ob_mic_device')?.value ?? '',
    audio_mode: $('ob_audio_mode')?.value || 'headphones',
    stt_provider: $('ob_stt_provider')?.value || 'gigaam',
    deepgram_api_key: $('ob_deepgram_api_key')?.value || '',
    tts_engine: $('ob_tts_engine')?.value || 'edge',
    fish_api_key: $('ob_fish_api_key')?.value || '',
    fish_voice_id: $('ob_fish_voice_id')?.value || '',
    fish_model: $('ob_fish_model')?.value || 's2.1-pro-free',
    music_primary: $('ob_music_primary')?.value || '',
    engineer_backend: $('ob_engineer_backend')?.value || '',
    pi_tone: $('ob_pi_tone')?.value || 'concise',
    pi_city: $('ob_pi_city')?.value || '',
    pi_occupation: $('ob_pi_occupation')?.value || '',
    pi_media_sites: $('ob_pi_media_sites')?.value || '',
    pi_avoid: $('ob_pi_avoid')?.value || '',
    pi_preview: $('ob_pi_preview')?.value || '',
  };
  _obDraft = draft;
  try { sessionStorage.setItem(_OB_DRAFT_KEY, JSON.stringify(draft)); } catch (_e) {}
}

function _obClearDraft() {
  _obDraft = null;
  try { sessionStorage.removeItem(_OB_DRAFT_KEY); } catch (_e) {}
}

function _obBindDraftListeners() {
  if (_obDraftBound) return;
  _obDraftBound = true;
  const modal = $('onboardingModal');
  if (!modal || typeof modal.addEventListener !== 'function') return;
  modal.addEventListener('input', () => _obSaveDraft());
  modal.addEventListener('change', () => _obSaveDraft());
}

function _obRefreshCompatWarning(ollamaInfo = null) {
  const warnEl = $('obCompatWarning');
  if (!warnEl) return;
  const pri = $('ob_hybrid_primary')?.value || 'gemini';
  const sec = $('ob_hybrid_secondary')?.value || 'openai_compat';
  const compatActive = _obProvider === 'openai_compat' || (_obProvider === 'hybrid' && (pri === 'openai_compat' || sec === 'openai_compat'));
  if (!compatActive) {
    warnEl.style.display = 'none';
    return;
  }
  renderCompatModelWarning(
    warnEl,
    $('ob_compat_model')?.value || '',
    $('ob_compat_url')?.value || '',
    '',
    ollamaInfo
  );
}

function _obHasAiConfigured(d) {
  if (!d) return false;
  return (d.api_keys || []).length > 0 || !!d.has_groq_key || !!d.openai_compat_configured;
}

export function applyOnboardingState(d) {
  _obLastState = d || null;
  if (_obAutoChecked || !d) return;
  _obAutoChecked = true;
  const hasAi = _obHasAiConfigured(d);
  if (!d.onboarding_done && !hasAi) {
    try { localStorage.removeItem(_OB_DISMISS_KEY); } catch (_e) {}
    openOnboardingWizard(1);
  } else {
    document.body?.classList?.remove('ob-first-run');
  }
}

function _obActiveSteps() {
  return _OB_MODE_STEPS[_obMode] || _OB_MODE_STEPS.full;
}

export function obSelectMode(mode) {
  _obMode = mode === 'quick' ? 'quick' : 'full';
  document.querySelectorAll('.ob-mode-card[data-ob-mode]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-mode') === _obMode);
  });
  obGoStep(_obStep);
}

export function obGoStep(step) {
  const steps = _obActiveSteps();
  let target = Math.max(1, Math.min(6, Number(step || 1)));
  if (!steps.includes(target)) target = steps[0];
  _obStep = target;

  const pos = Math.max(0, steps.indexOf(_obStep));
  const total = steps.length;

  document.querySelectorAll('.ob-step-pane[data-ob-step]').forEach((el) => {
    const s = Number(el.getAttribute('data-ob-step') || 0);
    el.classList.toggle('active', s === _obStep);
  });
  document.querySelectorAll('.ob-step-dot[data-ob-step]').forEach((el) => {
    const s = Number(el.getAttribute('data-ob-step') || 0);
    const inFlow = steps.includes(s);
    const sPos = steps.indexOf(s);
    el.classList.toggle('ob-hidden-step', !inFlow);
    el.classList.toggle('active', s === _obStep);
    el.classList.toggle('done', inFlow && sPos >= 0 && sPos < pos);
  });

  const fill = $('obProgressFill');
  if (fill) fill.style.width = `${Math.round(((pos + 1) / total) * 100)}%`;
  const counter = $('obStepCounter');
  if (counter) counter.textContent = `Шаг ${pos + 1} из ${total}`;

  const prevBtn = $('obBtnPrev');
  const skipBtn = $('obBtnSkipStep');
  const nextBtn = $('obBtnNext');
  const finBtn = $('obBtnFinish');
  if (prevBtn) prevBtn.style.visibility = pos > 0 ? 'visible' : 'hidden';
  if (skipBtn) skipBtn.style.display = (_obStep === 4 || _obStep === 5) ? 'inline-flex' : 'none';
  if (nextBtn) nextBtn.style.display = pos < total - 1 ? 'inline-flex' : 'none';
  if (finBtn) finBtn.style.display = pos === total - 1 ? 'inline-flex' : 'none';
  _obSaveDraft();
}

export function obNextStep() {
  const steps = _obActiveSteps();
  const idx = steps.indexOf(_obStep);
  if (idx >= 0 && idx < steps.length - 1) obGoStep(steps[idx + 1]);
}

export function obPrevStep() {
  const steps = _obActiveSteps();
  const idx = steps.indexOf(_obStep);
  if (idx > 0) obGoStep(steps[idx - 1]);
}

export function obSelectTheme(theme, accent) {
  _obThemeChanged = true;
  const baseApp = (_obLastState && _obLastState.ui_appearance) || {};
  applyAppearance({ ...baseApp, theme, accent }, false);
  document.querySelectorAll('.ob-theme-tile[data-ob-theme]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-theme') === theme);
  });
}

export function obSelectLang(lang) {
  const code = lang === 'en' ? 'en' : 'ru';
  document.querySelectorAll('.ob-lang-btn[data-ob-lang]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-lang') === code);
  });
  switchUiLanguage(code);
}

const _OB_COMPAT_PRESET_DEFAULTS = {
  zai: { url: 'https://api.z.ai/api/paas/v4', model: 'glm-4.5-flash' },
  deepseek: { url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
  openrouter: { url: 'https://openrouter.ai/api/v1', model: 'google/gemini-2.5-flash' },
  openai: { url: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
  ollama: { url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:14b' },
  lmstudio: { url: 'http://127.0.0.1:1234/v1', model: 'local-model' },
  custom: { url: '', model: '' },
};

export function obOnCompatPresetChange() {
  const preset = $('ob_compat_preset')?.value || 'zai';
  const presetsFromState = (_obLastState && _obLastState.openai_compat_presets) || {};
  const meta = presetsFromState[preset] || _OB_COMPAT_PRESET_DEFAULTS[preset];
  if (meta) {
    const defUrl = meta.base_url !== undefined ? meta.base_url : (meta.url || '');
    if ($('ob_compat_url') && (defUrl || preset !== 'custom')) $('ob_compat_url').value = defUrl;
    if ($('ob_compat_model') && meta.model) $('ob_compat_model').value = meta.model;
  }
  const msg = $('obKeyTestMsg');
  if (msg) {
    msg.textContent = '';
    msg.style.color = 'var(--muted)';
  }
  _obRefreshCompatWarning();
  _obSaveDraft();
}

export function obSyncHybridUI() {
  const isHy = _obProvider === 'hybrid';
  const hyBox = $('obHybridBox');
  const compatBox = $('obCompatFields');
  const secKeyBox = $('obSecondaryKeyBox');
  const roleBox = $('obHybridRoleBox');
  if (hyBox) hyBox.style.display = isHy ? 'block' : 'none';

  let pri = _obProvider;
  let sec = 'none';
  if (isHy) {
    const priSel = $('ob_hybrid_primary');
    const secSel = $('ob_hybrid_secondary');
    pri = priSel?.value || 'gemini';
    if (secSel) {
      for (const opt of secSel.options) {
        opt.disabled = opt.value === pri;
      }
      if (secSel.value === pri) secSel.value = 'none';
      sec = secSel.value || 'none';
    }
    if (roleBox) roleBox.style.display = sec !== 'none' ? 'block' : 'none';
  }

  const compatActive = isHy ? (pri === 'openai_compat' || sec === 'openai_compat') : (_obProvider === 'openai_compat');
  if (compatBox) compatBox.style.display = compatActive ? 'block' : 'none';

  const priMeta = _OB_PROVIDER_META[pri] || _OB_PROVIDER_META.gemini;
  if ($('obKeyLabel')) {
    $('obKeyLabel').textContent = isHy ? `Ключ основной модели (${_OB_PROVIDER_SHORT[pri] || pri})` : (priMeta.label || 'API-ключ');
  }
  if ($('obKeyHint')) $('obKeyHint').textContent = priMeta.hint;
  if ($('ob_api_key')) $('ob_api_key').placeholder = priMeta.placeholder;

  if (secKeyBox) {
    const showSec = isHy && sec !== 'none';
    secKeyBox.style.display = showSec ? 'block' : 'none';
    if (showSec) {
      const secMeta = _OB_PROVIDER_META[sec] || _OB_PROVIDER_META.openai_compat;
      if ($('obSecondaryKeyLabel')) $('obSecondaryKeyLabel').textContent = `Ключ доп. модели (${_OB_PROVIDER_SHORT[sec] || sec})`;
      if ($('ob_secondary_api_key')) $('ob_secondary_api_key').placeholder = secMeta.placeholder;
      if ($('obSecondaryKeyHint')) $('obSecondaryKeyHint').textContent = secMeta.hint;
    }
  }
  const msg2 = $('obSecondaryKeyTestMsg');
  if (msg2) { msg2.textContent = ''; msg2.style.color = 'var(--muted)'; }
  _obRefreshCompatWarning();
}

export function obSelectProvider(prov) {
  const p = _OB_PROVIDER_META[prov] ? prov : 'gemini';
  _obProvider = p;
  document.querySelectorAll('.ob-prov-btn[data-ob-prov]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-prov') === p);
  });
  const msg = $('obKeyTestMsg');
  if (msg) {
    msg.textContent = '';
    msg.style.color = 'var(--muted)';
  }
  obSyncHybridUI();
}

export function obSelectNetMode(mode, markTouched = true) {
  const m = ['smartdns', 'proxy'].includes(mode) ? mode : 'auto';
  _obNetMode = m;
  if (markTouched) _obNetTouched = true;
  document.querySelectorAll('.ob-prov-btn[data-ob-net]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-net') === m);
  });
  if ($('obSmartDnsBox')) $('obSmartDnsBox').style.display = m === 'smartdns' ? 'block' : 'none';
  if (m === 'smartdns' && $('ob_smart_dns') && !$('ob_smart_dns').value.trim()) {
    $('ob_smart_dns').value = 'auto';
  }
  if ($('obProxyDetails')) $('obProxyDetails').style.display = m === 'proxy' ? 'block' : 'none';
  const hint = $('obNetModeHint');
  if (hint) {
    if (m === 'smartdns') {
      hint.textContent = 'SmartDNS меняет DNS только для ИИ-запросов (Gemini, Groq, OpenAI, OpenRouter) — удобно в РФ без системного VPN.';
    } else if (m === 'proxy') {
      hint.textContent = 'Трафик пойдёт через твой локальный прокси-клиент (v2rayN / Clash / Hiddify).';
    } else {
      hint.textContent = 'Автоматически подхватит TUN VPN или системный прокси Windows.';
    }
  }
}

export function obMarkNetTouched() {
  _obNetTouched = true;
}

export function obMarkProxyTouched() {
  _obProxyTouched = true;
  _obNetTouched = true;
}

export function obApplyProxyPreset(url) {
  if ($('ob_proxy')) $('ob_proxy').value = url || '';
  obSelectNetMode('proxy', true);
  _obProxyTouched = true;
}

export function obApplySmartDnsPreset(val) {
  if ($('ob_smart_dns')) $('ob_smart_dns').value = val || '';
  obSelectNetMode('smartdns', true);
}

export function obSelectAudioMode(mode) {
  const val = mode === 'speakers' ? 'speakers' : 'headphones';
  if ($('ob_audio_mode')) $('ob_audio_mode').value = val;
  document.querySelectorAll('.ob-audio-btn[data-ob-audio]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-audio') === val);
  });
}

export function obSyncSttProviderUI() {
  const stt = ($('ob_stt_provider')?.value || 'gigaam').trim();
  const dgBox = $('obDeepgramBox');
  if (dgBox) dgBox.style.display = stt === 'deepgram' ? 'block' : 'none';
  const hint = $('obSttHint');
  if (hint) {
    if (stt === 'deepgram') {
      hint.textContent = 'Облачный стриминг Deepgram Nova-3 — высокая точность для любых языков при наличии ключа.';
    } else if (stt === 'google_live') {
      hint.textContent = 'Потоковое распознавание через Gemini Live WebSocket (использует твой ключ Gemini).';
    } else {
      hint.textContent = 'GigaAM-v4 работает локально на ПК — быстро, бесплатно и без VPN.';
    }
  }
}

export function obSyncTtsEngineUI() {
  const eng = ($('ob_tts_engine')?.value || 'edge').trim();
  const box = $('obFishAudioBox');
  if (box) box.style.display = eng === 'fish' ? 'block' : 'none';
  const hint = $('obTtsHint');
  if (hint) {
    if (eng === 'fish') {
      hint.textContent = 'Укажи API-ключ и Voice ID (Reference ID) с fish.audio — клон голоса заработает сразу.';
    } else if (eng === 'gemini') {
      hint.textContent = 'Использует нативный голос Gemini Audio через твой ключ Gemini.';
    } else {
      hint.textContent = 'Edge TTS работает сразу из коробки без доп. ключей.';
    }
  }
}

export function openOnboardingWizard(step = null) {
  const d = _obLastState || {};
  const draft = _obReadDraft();
  _obThemeChanged = false;
  _obProxyTouched = !!(draft && draft.proxy_touched);
  _obNetTouched = !!(draft && draft.net_touched);
  _obBindDraftListeners();

  if ($('ob_user_name')) $('ob_user_name').value = (draft && draft.user_name !== undefined) ? draft.user_name : ((d.user_profile && d.user_profile.full_name) || '');
  if ($('ob_assistant_name')) $('ob_assistant_name').value = (draft && draft.assistant_name) ? draft.assistant_name : (d.assistant_name || 'Пятница');

  const lang = d.ui_language === 'en' ? 'en' : 'ru';
  document.querySelectorAll('.ob-lang-btn[data-ob-lang]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-lang') === lang);
  });

  const curTheme = (d.ui_appearance && d.ui_appearance.theme) || 'obsidian';
  document.querySelectorAll('.ob-theme-tile[data-ob-theme]').forEach((el) => {
    el.classList.toggle('active', el.getAttribute('data-ob-theme') === curTheme);
  });

  const alreadySet = $('obKeyAlreadySet');
  if (alreadySet) alreadySet.style.display = _obHasAiConfigured(d) ? 'flex' : 'none';
  if ($('ob_api_key')) $('ob_api_key').value = (draft && draft.api_key) ? draft.api_key : '';
  if ($('ob_secondary_api_key')) $('ob_secondary_api_key').value = (draft && draft.secondary_api_key) ? draft.secondary_api_key : '';
  if ($('ob_hybrid_primary')) $('ob_hybrid_primary').value = (draft && draft.hybrid_primary) || d.hybrid_primary || 'gemini';
  if ($('ob_hybrid_secondary')) $('ob_hybrid_secondary').value = (draft && draft.hybrid_secondary) || d.hybrid_secondary || 'openai_compat';
  if ($('ob_hybrid_role')) $('ob_hybrid_role').value = (draft && draft.hybrid_role) || d.hybrid_role || 'fallback_only';
  const initUrl = (draft && draft.compat_url) ? draft.compat_url : (d.openai_compat_base_url || 'https://api.z.ai/api/paas/v4');
  const initMdl = (draft && draft.compat_model) ? draft.compat_model : (d.openai_compat_model || 'glm-4.5-flash');
  if ($('ob_compat_url')) $('ob_compat_url').value = initUrl;
  if ($('ob_compat_model')) $('ob_compat_model').value = initMdl;
  if ($('ob_compat_preset')) {
    $('ob_compat_preset').value = (draft && draft.compat_preset) || d.openai_compat_preset || _obDetectCompatPreset(initUrl);
  }
  if (!_obCompatWarnBound) {
    _obCompatWarnBound = true;
    const _clearObTestMsg = () => {
      const mEl = $('obKeyTestMsg');
      if (mEl) { mEl.textContent = ''; mEl.style.color = 'var(--muted)'; }
    };
    $('ob_compat_model')?.addEventListener('input', () => { _obRefreshCompatWarning(); _clearObTestMsg(); });
    $('ob_compat_url')?.addEventListener('input', () => { _obRefreshCompatWarning(); _clearObTestMsg(); });
    $('ob_api_key')?.addEventListener('input', _clearObTestMsg);
    $('ob_secondary_api_key')?.addEventListener('input', () => {
      const m2 = $('obSecondaryKeyTestMsg');
      if (m2) { m2.textContent = ''; m2.style.color = 'var(--muted)'; }
    });
  }
  if ($('ob_proxy')) $('ob_proxy').value = (draft && draft.proxy !== undefined) ? draft.proxy : (d.proxy || '');
  if ($('ob_smart_dns')) $('ob_smart_dns').value = (draft && draft.smart_dns !== undefined) ? draft.smart_dns : (d.smart_dns || '');
  const initNet = (draft && draft.net_mode) ? draft.net_mode : (d.net_mode === 'smartdns' ? 'smartdns' : (d.net_mode === 'proxy' ? 'proxy' : 'auto'));
  obSelectNetMode(initNet, _obNetTouched);
  obSelectProvider((draft && draft.provider) || d.llm_provider || 'gemini');

  const micSel = $('ob_mic_device');
  if (micSel) {
    micSel.innerHTML = '';
    const defOpt = document.createElement('option');
    defOpt.value = '';
    defOpt.textContent = 'Системный микрофон по умолчанию';
    micSel.appendChild(defOpt);
    for (const m of (d.mics || [])) {
      const o = document.createElement('option');
      o.value = String(m.index);
      o.textContent = `${m.name || 'Микрофон'} (#${m.index})`;
      micSel.appendChild(o);
    }
    micSel.value = (draft && draft.mic_device !== undefined) ? draft.mic_device : (d.mic_device != null ? String(d.mic_device) : '');
  }
  obSelectAudioMode((draft && draft.audio_mode) || d.audio_mode || 'headphones');
  const rawStt = (draft && draft.stt_provider) ? draft.stt_provider : (d.stt_provider || 'gigaam');
  const normStt = ['deepgram', 'google_live'].includes(rawStt) ? rawStt : 'gigaam';
  if ($('ob_stt_provider')) $('ob_stt_provider').value = normStt;
  if ($('ob_deepgram_api_key')) $('ob_deepgram_api_key').value = (draft && draft.deepgram_api_key !== undefined) ? draft.deepgram_api_key : '';
  const obBadgeDg = $('obBadgeDgKey');
  if (obBadgeDg) {
    obBadgeDg.textContent = d.has_deepgram_key ? 'Задан' : 'Не задан';
    obBadgeDg.className = 'status-tag' + (d.has_deepgram_key ? ' on' : '');
  }
  obSyncSttProviderUI();
  if ($('ob_tts_engine')) $('ob_tts_engine').value = (draft && draft.tts_engine) || d.tts_engine || 'edge';
  if ($('ob_fish_api_key')) $('ob_fish_api_key').value = (draft && draft.fish_api_key !== undefined) ? draft.fish_api_key : '';
  if ($('ob_fish_voice_id')) $('ob_fish_voice_id').value = (draft && draft.fish_voice_id !== undefined) ? draft.fish_voice_id : (d.fish_voice_id || '');
  if ($('ob_fish_model')) $('ob_fish_model').value = (draft && draft.fish_model) ? draft.fish_model : (d.fish_model || 's2.1-pro-free');
  const obBadgeFish = $('obBadgeFishKey');
  if (obBadgeFish) {
    obBadgeFish.textContent = d.has_fish_key ? 'Задан' : 'Не задан';
    obBadgeFish.className = 'status-tag' + (d.has_fish_key ? ' on' : '');
  }
  obSyncTtsEngineUI();

  if (draft) {
    if ($('ob_pi_tone') && draft.pi_tone) $('ob_pi_tone').value = draft.pi_tone;
    if ($('ob_pi_city') && draft.pi_city !== undefined) $('ob_pi_city').value = draft.pi_city;
    if ($('ob_pi_occupation') && draft.pi_occupation !== undefined) $('ob_pi_occupation').value = draft.pi_occupation;
    if ($('ob_pi_media_sites') && draft.pi_media_sites !== undefined) $('ob_pi_media_sites').value = draft.pi_media_sites;
    if ($('ob_pi_avoid') && draft.pi_avoid !== undefined) $('ob_pi_avoid').value = draft.pi_avoid;
    if ($('ob_pi_preview') && draft.pi_preview !== undefined) $('ob_pi_preview').value = draft.pi_preview;
  }

  const extBadge = $('obExtStatusBadge');
  if (extBadge) {
    extBadge.textContent = d.bridge_connected ? '✓ Подключено' : 'Не подключено';
    extBadge.className = 'status-tag' + (d.bridge_connected ? ' on' : '');
  }
  if ($('obExtPathTxt')) $('obExtPathTxt').textContent = d.extension_dir || 'browser_extension';

  const musicSel = $('ob_music_primary');
  if (musicSel) {
    const prio = (d.music_hub && d.music_hub.priority) || [];
    const first = prio[0] || 'spotify';
    if (Array.from(musicSel.options).some((o) => o.value === first)) {
      musicSel.value = first;
    }
  }

  const engSel = $('ob_engineer_backend');
  const engHint = $('obEngineerHint');
  const engBox = $('obEngineerBox');
  if (engSel) {
    const rawBackends = d.engineer_status && d.engineer_status.backends;
    const backends = Array.isArray(rawBackends)
      ? rawBackends
      : (rawBackends && typeof rawBackends === 'object' ? Object.values(rawBackends) : []);
    const avail = backends.filter((b) => b && b.available && b.id !== 'builtin');
    engSel.innerHTML = '';
    const optAuto = document.createElement('option');
    optAuto.value = 'auto';
    optAuto.textContent = 'Авто (CLI если найден, иначе встроенный)';
    engSel.appendChild(optAuto);
    const optBuiltin = document.createElement('option');
    optBuiltin.value = 'builtin';
    optBuiltin.textContent = 'Встроенный инженер Пятницы (всегда готов)';
    engSel.appendChild(optBuiltin);
    for (const b of avail) {
      const o = document.createElement('option');
      o.value = b.id;
      o.textContent = _OB_ENGINEER_LABELS[b.id] || b.label || b.name || b.id;
      engSel.appendChild(o);
    }
    const engSt = d.engineer_status || {};
    const curEng = engSt.configured || engSt.effective || engSt.backend || 'auto';
    engSel.value = Array.from(engSel.options).some((o) => o.value === curEng) ? curEng : 'auto';
    if (engBox) engBox.style.display = 'block';
    if (engHint) {
      engHint.textContent = avail.length
        ? `Найдены CLI-агенты: ${avail.map((b) => b.label || _OB_ENGINEER_LABELS[b.id] || b.id).join(', ')}`
        : 'Внешние CLI (Claude Code / Codex / Gemini) не найдены — используется встроенный агент.';
    }
  }

  const modal = $('onboardingModal');
  if (modal) modal.style.display = 'flex';
  const targetStep = (step !== null && step !== undefined) ? Number(step) : (draft && draft.step ? Number(draft.step) : 1);
  _obStep = targetStep;
  obSelectMode((draft && draft.mode) || _obMode || 'full');
  obGoStep(targetStep);
  _obProbeLocalEnv();
}

function _obStopLiveProbes() {
  _obMicProbing = false;
  if (_obMicTimer) { clearTimeout(_obMicTimer); _obMicTimer = null; }
  const btn = $('obBtnMicProbe');
  if (btn) btn.textContent = 'Проверить микрофон';
  if (_obVpTimer) { clearTimeout(_obVpTimer); _obVpTimer = null; }
  if (_obVpActive) {
    _obVpActive = false;
    apiPost('/api/voiceprint/cancel', {}).catch(() => {});
  }
}

export function closeOnboardingWizard(markDone = false, opts = {}) {
  const keepTheme = !!(opts && opts.keepTheme);
  if (!keepTheme) _obSaveDraft();
  _obStopLiveProbes();
  if (_obThemeChanged && !keepTheme) {
    discardAppearance();
    _obThemeChanged = false;
  }
  const modal = $('onboardingModal');
  if (modal) modal.style.display = 'none';
  document.body?.classList?.remove('ob-first-run');
  if (markDone) {
    try { localStorage.setItem(_OB_DISMISS_KEY, '1'); } catch (_e) {}
    apiPost('/api/onboarding/complete', { done: true }).catch(() => {});
  }
}

async function _obProbeLocalEnv() {
  try {
    const res = await apiGet('/api/onboarding/probe');
    if (!res || !res.ok) return;
    _obDetectedLocal = res;
    const banner = $('obOllamaBanner');
    const txt = $('obOllamaBannerTxt');
    if (!banner || !txt) return;
    const ol = res.ollama || {};
    const lm = res.lmstudio || {};
    if (ol.running) {
      const models = Array.isArray(ol.models) ? ol.models : [];
      txt.textContent = models.length
        ? `Найдена локальная Ollama (моделей: ${models.length}, например ${models[0]})`
        : 'Найдена локальная Ollama на 127.0.0.1:11434';
      banner.style.display = 'flex';
    } else if (lm.running) {
      const models = Array.isArray(lm.models) ? lm.models : [];
      txt.textContent = models.length
        ? `Найдена локальная LM Studio (${models[0]})`
        : 'Найдена локальная LM Studio на 127.0.0.1:1234';
      banner.style.display = 'flex';
    } else {
      banner.style.display = 'none';
    }
  } catch (_e) {}
}

export function obApplyDetectedOllama() {
  const ol = (_obDetectedLocal && _obDetectedLocal.ollama) || {};
  const lm = (_obDetectedLocal && _obDetectedLocal.lmstudio) || {};
  obSelectProvider('openai_compat');
  if (ol.running) {
    const models = Array.isArray(ol.models) ? ol.models : [];
    if ($('ob_compat_url')) $('ob_compat_url').value = 'http://127.0.0.1:11434/v1';
    if ($('ob_compat_model') && models.length) $('ob_compat_model').value = models[0];
    if ($('ob_api_key')) $('ob_api_key').value = '';
    showToast('Подключена локальная Ollama');
  } else if (lm.running) {
    const models = Array.isArray(lm.models) ? lm.models : [];
    if ($('ob_compat_url')) $('ob_compat_url').value = 'http://127.0.0.1:1234/v1';
    if ($('ob_compat_model') && models.length) $('ob_compat_model').value = models[0];
    if ($('ob_api_key')) $('ob_api_key').value = '';
    showToast('Подключена локальная LM Studio');
  }
  _obRefreshCompatWarning();
  obTestKey();
}

export async function obToggleMicProbe() {
  const btn = $('obBtnMicProbe');
  const stEl = $('obMicMeterStatus');
  const fillEl = $('obMicMeterFill');
  if (_obMicProbing) {
    _obMicProbing = false;
    if (_obMicTimer) { clearTimeout(_obMicTimer); _obMicTimer = null; }
    if (btn) btn.textContent = 'Проверить микрофон';
    return;
  }
  _obMicProbing = true;
  if (btn) btn.textContent = 'Остановить';
  if (stEl) stEl.textContent = 'Слушаю — скажи любую фразу...';
  const startedAt = Date.now();

  const _step = async () => {
    if (!_obMicProbing) return;
    if (Date.now() - startedAt > 6000) {
      _obMicProbing = false;
      if (btn) btn.textContent = 'Проверить микрофон';
      return;
    }
    try {
      const dev = ($('ob_mic_device')?.value || '').trim();
      const q = dev ? `?device=${encodeURIComponent(dev)}` : '';
      const r = await apiGet('/api/mic/level' + q);
      if (r && r.ok) {
        const pct = Math.max(0, Math.min(100, Number(r.level_pct || 0)));
        if (fillEl) fillEl.style.width = `${pct}%`;
        if (stEl) {
          if (r.status === 'dead') {
            stEl.textContent = `Микрофон молчит (RMS: ${r.rms}) — проверь кнопку Mute или выбери другой`;
            stEl.style.color = 'var(--err)';
          } else if (r.status === 'quiet') {
            stEl.textContent = `Тихий сигнал (RMS: ${r.rms}) — попробуй говорить чуть громче`;
            stEl.style.color = 'var(--warn)';
          } else {
            stEl.textContent = `✓ Микрофон слышит отлично! (RMS: ${r.rms})`;
            stEl.style.color = 'var(--ok)';
          }
        }
      }
    } catch (_e) {}
    if (_obMicProbing) _obMicTimer = setTimeout(_step, 260);
  };
  _step();
}

function _obRenderVpStatus(st) {
  const titleEl = $('obVpTitle');
  const phraseEl = $('obVpPhrase');
  const barEl = $('obVpBar');
  const msgEl = $('obVpMsg');
  const badgeEl = $('obVpBadge');
  const btnStart = $('obBtnVpStart');
  const btnStep = $('obBtnVpStep');
  const btnFin = $('obBtnVpFinish');
  const btnCan = $('obBtnVpCancel');
  if (!st) return;

  _obVpActive = !!st.active;
  if (badgeEl && st.quality_label) {
    badgeEl.textContent = `${st.quality_label} (${st.quality_pct || 0}%)`;
    badgeEl.className = 'status-tag on';
  }
  if (st.active) {
    if (btnStart) btnStart.style.display = 'none';
    if (btnCan) btnCan.style.display = 'inline-flex';
    const needTrig = st.phase === 'waiting_trigger' || st.phase === 'retry';
    if (btnStep) {
      btnStep.style.display = needTrig ? 'inline-flex' : 'none';
      btnStep.textContent = st.phase === 'retry' ? 'Повторить шаг' : 'Записать шаг';
    }
    if (btnFin) btnFin.style.display = (needTrig && st.can_finish_early) ? 'inline-flex' : 'none';
    if (titleEl) titleEl.textContent = st.step_title || 'Запись голоса';
    if (phraseEl) {
      phraseEl.style.display = st.step_phrase ? 'block' : 'none';
      phraseEl.textContent = st.step_phrase ? `«${st.step_phrase}»` : '';
    }
    if (barEl) barEl.style.width = `${Math.max(0, Math.min(100, Number(st.progress || 0)))}%`;
    if (msgEl) {
      const rmsTag = st.last_rms ? ` (RMS: ${st.last_rms})` : '';
      msgEl.textContent = (st.message || '') + rmsTag;
      msgEl.style.color = st.phase === 'retry' ? '#fca5a5' : 'var(--text-2)';
    }
    return;
  }

  if (btnStart) btnStart.style.display = 'inline-flex';
  if (btnStep) btnStep.style.display = 'none';
  if (btnFin) btnFin.style.display = 'none';
  if (btnCan) btnCan.style.display = 'none';
  if (phraseEl) phraseEl.style.display = 'none';
  if (st.phase === 'done') {
    if (barEl) barEl.style.width = '100%';
    if (msgEl) {
      msgEl.textContent = st.message || 'Голос настроен!';
      msgEl.style.color = 'var(--ok)';
    }
  } else if (st.phase === 'error') {
    if (msgEl) {
      msgEl.textContent = st.error || st.message || 'Ошибка записи';
      msgEl.style.color = 'var(--err)';
    }
  }
}

async function _obPollVp() {
  try {
    const st = await apiGet('/api/voiceprint/status');
    _obRenderVpStatus(st);
    if (st && st.active) _obVpTimer = setTimeout(_obPollVp, 240);
  } catch (_e) {}
}

export async function obStartVp() {
  if (_obVpTimer) { clearTimeout(_obVpTimer); _obVpTimer = null; }
  const res = await apiPost('/api/voiceprint/wizard_start', {});
  if (!res || !res.ok) {
    showToast((res && res.error) || 'Не удалось запустить запись');
    return;
  }
  _obPollVp();
}

export async function obStepVp() {
  await apiPost('/api/voiceprint/wizard_step', {});
  _obPollVp();
}

export async function obFinishVp() {
  const r = await apiPost('/api/voiceprint/wizard_finish', {});
  if (r && !r.ok) showToast(r.error || 'Не удалось завершить');
  else _obPollVp();
}

export async function obCancelVp() {
  await apiPost('/api/voiceprint/cancel', {});
  _obVpActive = false;
  if (_obVpTimer) { clearTimeout(_obVpTimer); _obVpTimer = null; }
  _obRenderVpStatus({ active: false, phase: 'idle' });
}

function _obCollectProfileAnswers() {
  return {
    name: ($('ob_user_name')?.value || '').trim(),
    tone: ($('ob_pi_tone')?.value || 'concise').trim(),
    occupation: ($('ob_pi_occupation')?.value || '').trim(),
    media_sites: ($('ob_pi_media_sites')?.value || '').trim(),
    city: ($('ob_pi_city')?.value || '').trim(),
    avoid: ($('ob_pi_avoid')?.value || '').trim(),
  };
}

export async function obPreviewProfile() {
  try {
    const res = await apiPost('/api/profile/interview_build', {
      answers: _obCollectProfileAnswers(),
      save: false,
    });
    if (res && res.ok && $('ob_pi_preview')) {
      $('ob_pi_preview').value = res.preview_md || '';
      showToast(res.preview_md ? 'Предпросмотр собран (0 токенов)' : 'Заполни хотя бы одно поле');
    }
  } catch (_e) {}
}

export function obCopyExtPath() {
  const pathTxt = ($('obExtPathTxt')?.textContent || 'browser_extension').trim();
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(pathTxt)
      .then(() => showToast('Путь к папке скопирован'))
      .catch(() => showToast('Не удалось скопировать'));
  }
}

export async function obTestKey(slot = 'primary') {
  const isSec = slot === 'secondary';
  const msg = $(isSec ? 'obSecondaryKeyTestMsg' : 'obKeyTestMsg');
  const keyInp = $(isSec ? 'ob_secondary_api_key' : 'ob_api_key');
  const targetProv = _obProvider === 'hybrid'
    ? (isSec ? ($('ob_hybrid_secondary')?.value || 'none') : ($('ob_hybrid_primary')?.value || 'gemini'))
    : _obProvider;
  if (targetProv === 'none') return;

  if (msg) {
    msg.style.color = 'var(--muted)';
    msg.textContent = 'Проверяю ключ...';
  }
  const isCompat = targetProv === 'openai_compat';
  const compatUrl = isCompat ? ($('ob_compat_url')?.value || '').trim() : '';
  const compatModel = isCompat ? ($('ob_compat_model')?.value || '').trim() : '';
  try {
    const res = await apiPost('/api/onboarding/test_key', {
      provider: targetProv,
      api_key: (keyInp?.value || '').trim(),
      base_url: compatUrl,
      model: compatModel,
      net_mode: _obNetMode,
      smart_dns: _obNetMode === 'smartdns' ? (($('ob_smart_dns')?.value || '').trim() || 'auto') : ($('ob_smart_dns')?.value || '').trim(),
      proxy: _obNetMode === 'proxy' ? ($('ob_proxy')?.value || '').trim() : '',
    });
    if (!msg) return;
    if (res && res.ok) {
      const cnt = Number(res.models_count ?? (Array.isArray(res.models) ? res.models.length : 0));
      const ms = Math.round(Number(res.latency_ms || 0));
      msg.style.color = 'var(--ok)';
      msg.textContent = isCompat && res.model_verified && compatModel
        ? `✓ Ключ и модель ${compatModel} подтверждены (${ms} мс)`
        : `✓ Подключено (${ms} мс, моделей: ${cnt})`;
      if (isCompat) _obRefreshCompatWarning(res.ollama_info || null);
    } else {
      msg.style.color = 'var(--err)';
      const errTxt = (res && res.error) || 'нет ответа';
      msg.textContent = `✕ Ошибка: ${errTxt}`;
      if (_obNetMode === 'auto' && /регион|прокси|connect|timeout|location/i.test(errTxt)) {
        obSelectNetMode('smartdns', false);
      }
    }
  } catch (_e) {
    if (msg) {
      msg.style.color = 'var(--err)';
      msg.textContent = '✕ Ошибка соединения с панелью';
    }
  }
}

function _obCollectTtsPayload() {
  const eng = ($('ob_tts_engine')?.value || 'edge').trim();
  const payload = {
    tts_enabled: true,
    tts_engine: eng,
    audio_mode: ($('ob_audio_mode')?.value || 'headphones').trim(),
    mic_device: ($('ob_mic_device')?.value || '').trim(),
  };
  if (eng === 'fish') {
    const fKey = ($('ob_fish_api_key')?.value || '').trim();
    const fVoice = ($('ob_fish_voice_id')?.value || '').trim();
    const fModel = ($('ob_fish_model')?.value || 's2.1-pro-free').trim();
    if (fKey) payload.fish_audio_api_key = fKey;
    payload.fish_audio_voice_id = fVoice;
    if (fModel) payload.fish_audio_model = fModel;
  }
  return payload;
}

export async function obGreetTest() {
  try {
    const payload = _obCollectTtsPayload();
    await apiPost('/api/settings', payload);
    await apiPost('/api/test_voice', {});
    showToast('Тест голоса запущен');
  } catch (_e) {
    showToast('Не удалось запустить тест голоса');
  }
}

export async function obOpenExtensionFolder() {
  try {
    const res = await apiPost('/api/onboarding/open_extension_folder', {});
    if (res && res.ok) showToast('Папка browser_extension открыта в Проводнике');
    else showToast((res && res.error) || 'Не удалось открыть папку');
  } catch (_e) {
    showToast('Не удалось открыть папку');
  }
}

export async function obFinish(autoCommand = '') {
  const btn = $('obBtnFinish');
  if (btn) btn.disabled = true;
  try {
    if (_obThemeChanged) {
      const appRes = await saveAppearance();
      if (appRes && appRes.ok === false) {
        showToast(appRes.error || 'Не удалось сохранить тему');
        return;
      }
      _obThemeChanged = false;
    }

    const customProfileMd = ($('ob_pi_preview')?.value || '').trim();
    const ans = _obCollectProfileAnswers();
    const hasAnswers = !!(ans.occupation || ans.media_sites || ans.city || ans.avoid);
    if (customProfileMd || hasAnswers) {
      await apiPost('/api/profile/interview_build', {
        answers: ans,
        custom_md: customProfileMd,
        save: true,
      }).catch(() => {});
    }

    const payload = {
      ..._obCollectTtsPayload(),
      onboarding_done: true,
    };
    const sttProv = ($('ob_stt_provider')?.value || 'gigaam').trim();
    if (sttProv) payload.stt_provider = sttProv;
    const dgKey = ($('ob_deepgram_api_key')?.value || '').trim();
    if (sttProv === 'deepgram' && dgKey) payload.deepgram_api_key = dgKey;

    const astName = ($('ob_assistant_name')?.value || '').trim();
    if (astName) payload.assistant_name = astName;
    if (_obNetTouched || _obProxyTouched) {
      const obPx = ($('ob_proxy')?.value || '').trim();
      const obSdns = ($('ob_smart_dns')?.value || '').trim();
      if (_obNetMode === 'smartdns') {
        payload.net_mode = obSdns ? 'smartdns' : 'auto';
        payload.smart_dns = obSdns;
      } else if (_obNetMode === 'proxy') {
        payload.proxy = obPx;
        payload.net_mode = obPx && !['off', 'none', 'false', 'direct', '0'].includes(obPx.toLowerCase()) ? 'proxy' : 'auto';
      } else {
        payload.net_mode = 'auto';
      }
    }

    const rawKey = ($('ob_api_key')?.value || '').trim();
    const secKey = ($('ob_secondary_api_key')?.value || '').trim();
    const _applyProviderSave = async (pName, kVal) => {
      if (pName === 'gemini' && kVal) {
        const kRes = await apiPost('/api/keys/add', { key: kVal });
        if (!kRes || kRes.ok === false) {
          showToast((kRes && kRes.error) || 'Не удалось сохранить ключ Gemini');
          return false;
        }
      } else if (pName === 'groq' && kVal) {
        payload.groq_api_key = kVal;
      } else if (pName === 'openai_compat') {
        const cUrl = ($('ob_compat_url')?.value || '').trim();
        const cModel = ($('ob_compat_model')?.value || '').trim();
        const hasCompatKey = !!(_obLastState && _obLastState.has_openai_compat_key);
        if (kVal || _obIsLocalCompatUrl(cUrl) || hasCompatKey) {
          if (cUrl) {
            payload.openai_compat_base_url = cUrl;
            payload.openai_compat_preset = ($('ob_compat_preset')?.value || '').trim() || _obDetectCompatPreset(cUrl);
          }
          if (cModel) payload.openai_compat_model = cModel;
          if (kVal) payload.openai_compat_api_key = kVal;
        }
      }
      return true;
    };

    if (_obProvider === 'hybrid') {
      const priP = $('ob_hybrid_primary')?.value || 'gemini';
      const secP = $('ob_hybrid_secondary')?.value || 'openai_compat';
      const hyRole = $('ob_hybrid_role')?.value || 'fallback_only';
      payload.llm_provider = 'hybrid';
      payload.hybrid_primary = priP;
      payload.hybrid_secondary = secP;
      payload.hybrid_role = hyRole;
      if (!(await _applyProviderSave(priP, rawKey))) return;
      if (secP !== 'none' && secP !== priP) {
        if (!(await _applyProviderSave(secP, secKey))) return;
      }
    } else if (_obProvider === 'gemini' && rawKey) {
      payload.llm_provider = 'gemini';
      if (!(await _applyProviderSave('gemini', rawKey))) return;
    } else if (_obProvider === 'groq' && rawKey) {
      await _applyProviderSave('groq', rawKey);
      const hasGeminiKeys = !!(_obLastState && (_obLastState.api_keys || []).length > 0);
      payload.llm_provider = hasGeminiKeys ? 'hybrid' : 'groq';
    } else if (_obProvider === 'openai_compat') {
      const cUrl = ($('ob_compat_url')?.value || '').trim();
      const hasCompatKey = !!(_obLastState && _obLastState.has_openai_compat_key);
      if (rawKey || _obIsLocalCompatUrl(cUrl) || hasCompatKey) {
        payload.llm_provider = 'openai_compat';
        await _applyProviderSave('openai_compat', rawKey);
      }
    }

    const engBackend = ($('ob_engineer_backend')?.value || '').trim();
    if (engBackend) payload.engineer_backend = engBackend;

    const stRes = await apiPost('/api/settings', payload);
    if (!stRes || stRes.ok === false) {
      showToast((stRes && stRes.error) || 'Ошибка при сохранении настроек');
      return;
    }
    const obRes = await apiPost('/api/onboarding/complete', {
      done: true,
      user_name: ($('ob_user_name')?.value || '').trim(),
      music_primary: ($('ob_music_primary')?.value || '').trim(),
    });
    if (!obRes || obRes.ok === false) {
      showToast((obRes && obRes.error) || 'Ошибка завершения мастера');
      return;
    }

    try { localStorage.setItem(_OB_DISMISS_KEY, '1'); } catch (_e) {}
    _obClearDraft();
    closeOnboardingWizard(false, { keepTheme: true });
    await loadState();
    showTab('live');
    showToast('Пятница готова к работе!');
    if (typeof autoCommand === 'string' && autoCommand.trim()) {
      await apiPost('/api/chat/send', { text: autoCommand.trim(), speak: false, images: [] }).catch(() => {});
    }
  } catch (_e) {
    showToast('Ошибка при сохранении настроек');
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function obFinishAndTry(cmd) {
  await obFinish(cmd);
}
