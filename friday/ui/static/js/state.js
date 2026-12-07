import { $, apiGet, apiPost, showToast, updateRangeFill } from './api.js';
import { isAppearanceDirty, saveAppearance, discardAppearance } from './appearance.js';
import { applyI18nToDom, setI18nBundle, tr } from './i18n.js';
import { jumpToSetting } from './nav.js';

const _stateListeners = [];
let _lastState = null;
const _dirtySections = new Set();
let _savingSettings = false;

export function onStateLoaded(cb) {
  if (typeof cb === 'function') _stateListeners.push(cb);
}

export function setBadge(id, on, txtOn = '✓ Активен', txtOff = 'Не задан') {
  const el = $(id);
  if (!el) return;
  el.textContent = on ? txtOn : txtOff;
  el.className = 'status-tag' + (on ? ' on' : '');
}

export function setDirty(on, section = 'settings') {
  if (on) {
    _dirtySections.add(section || 'settings');
  } else if (section === 'all') {
    _dirtySections.clear();
  } else if (section) {
    _dirtySections.delete(section);
  }
  const anyDirty = _dirtySections.size > 0 || isAppearanceDirty();
  const bar = $('saveBar');
  const dot = $('dirtyDot');
  const txt = $('dirtyTxt');
  if (!bar || !dot || !txt) return;
  bar.classList.toggle('visible', anyDirty);
  bar.classList.toggle('dirty', anyDirty);
  if (anyDirty) {
    dot.className = 'dot';
    txt.textContent = tr('unsaved') || 'Есть несохранённые изменения';
    txt.style.color = '#fcd34d';
  } else {
    dot.className = 'dot ok';
    txt.textContent = tr('saved') || 'Сохранено';
    txt.style.color = 'var(--muted)';
  }
}

function updateTelemetryAndTopbar(d) {
  const agSt = d.ayugram_status || {};
  const agCnt = Number(agSt.connected_count || 0);
  const botSt = d.telegram_bot_status || {};
  const mcpInfo = d.mcp_installed || {};
  const mcpConn = Number(mcpInfo.connected_count || 0);
  const mcpTot = Number(mcpInfo.count || 0);

  if ($('bridgeDot')) $('bridgeDot').className = 'dot' + (d.bridge_connected ? ' ok' : '');
  if ($('bridgeTxt')) $('bridgeTxt').textContent = d.bridge_connected ? (tr('bridge_on') || 'Браузер подключён') : (tr('bridge_off') || 'Браузер не подключён');

  if ($('spDot') && $('spTxt')) {
    $('spDot').className = 'dot' + (d.spicetify_connected ? ' ok' : '');
    $('spTxt').textContent = d.spicetify_connected ? (tr('sp_on') || 'Spicetify подключён') : (tr('sp_off') || 'Spicetify не в сети');
  }

  if ($('agDot') && $('agTxt')) {
    $('agDot').className = 'dot' + (agCnt > 0 ? ' ok' : '');
    $('agTxt').textContent = agCnt > 0 ? (tr('ag_on', { cnt: agCnt }) || `AyuGram (${agCnt} акк.)`) : (tr('ag_off') || 'AyuGram не настроен');
  }

  if ($('tgBotDot') && $('tgBotTxt')) {
    $('tgBotDot').className = 'dot' + (botSt.running ? ' ok' : '');
    $('tgBotTxt').textContent = botSt.running ? (botSt.username ? `@${botSt.username}` : (tr('bot_on') || 'TG Бот онлайн')) : (tr('bot_off') || 'TG Бот не задан');
  }

  if ($('mcpDot') && $('mcpTxt')) {
    $('mcpDot').className = 'dot' + (mcpConn > 0 ? ' ok' : '');
    $('mcpTxt').textContent = mcpTot > 0 ? `MCP (${mcpConn}/${mcpTot})` : (tr('mcp_none') || 'MCP: 0 серверов');
  }

  const dgDot = $('dgDot');
  const dgTxt = $('dgTxt');
  if (dgDot && dgTxt) {
    if (d.google_live) {
      dgDot.className = 'dot ok';
      dgTxt.textContent = 'Google Live STT ✓';
    } else if (d.deepgram_live) {
      dgDot.className = 'dot ok';
      dgTxt.textContent = 'Deepgram Nova-3 Live ✓';
    } else if (d.stt_provider === 'google_live') {
      dgDot.className = 'dot';
      dgTxt.textContent = 'Google Live (ожидание)';
    } else if (d.has_deepgram_key) {
      dgDot.className = 'dot ok';
      dgTxt.textContent = 'Deepgram Nova-3 готов';
    } else {
      dgDot.className = 'dot';
      dgTxt.textContent = 'Потоковый STT не активен';
    }
  }

  const sDot = $('sidebarHealthDot');
  const sTxt = $('sidebarHealthTxt');
  if (sDot && sTxt) {
    const activeCnt = [d.bridge_connected, d.spicetify_connected, agCnt > 0, botSt.running].filter(Boolean).length;
    const hasAi = (d.api_keys || []).length > 0 || !!d.has_groq_key || !!d.openai_compat_configured;
    sDot.className = 'dot' + (hasAi ? ' ok' : '');
    sTxt.textContent = hasAi ? (tr('bridges_status', { active: activeCnt }) || `Готова · мосты ${activeCnt}/4`) : (tr('add_api_key') || 'Добавь API-ключ');
  }

  // Quickstart readiness strip: only show if mandatory AI API key is still missing
  const qs = $('quickstartStrip');
  const qsSteps = $('quickstartSteps');
  if (qs && qsSteps) {
    const hasAi = (d.api_keys || []).length > 0 || !!d.has_groq_key || !!d.openai_compat_configured;
    qs.classList.toggle('done', hasAi);
    if (!hasAi) {
      qsSteps.innerHTML = '';
      const wizBtn = document.createElement('button');
      wizBtn.type = 'button';
      wizBtn.className = 'qs-pill';
      wizBtn.textContent = 'Мастер настройки';
      wizBtn.addEventListener('click', () => window.openOnboardingWizard?.(1));
      qsSteps.appendChild(wizBtn);
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'qs-pill';
      b.textContent = tr('add_api_key_btn') || 'Добавить API-ключ (Gemini / Groq)';
      b.addEventListener('click', () => jumpToSetting('brain', 'brain', 'models', 'cardBrainKeys'));
      qsSteps.appendChild(b);
    }
  }
}

export function syncHealthServicesToIndicators(services) {
  if (!Array.isArray(services)) return;
  const byId = Object.fromEntries(services.filter((s) => s && s.id).map((s) => [s.id, s]));

  if (byId.browser && $('bridgeDot') && $('bridgeTxt')) {
    const ok = !!byId.browser.ok;
    $('bridgeDot').className = 'dot' + (ok ? ' ok' : '');
    $('bridgeTxt').textContent = ok ? (tr('bridge_on') || 'Браузер подключён') : (tr('bridge_off') || 'Браузер не подключён');
  }
  if (byId.spotify && $('spDot') && $('spTxt')) {
    const ok = !!byId.spotify.ok;
    $('spDot').className = 'dot' + (ok ? ' ok' : '');
    $('spTxt').textContent = ok ? (tr('sp_on') || 'Spicetify подключён') : (tr('sp_off') || 'Spicetify не в сети');
  }
  if (byId.ayugram && $('agDot') && $('agTxt')) {
    const ok = !!byId.ayugram.ok;
    $('agDot').className = 'dot' + (ok ? ' ok' : '');
    $('agTxt').textContent = ok ? (tr('ag_conn') || 'AyuGram подключён') : (tr('ag_off') || 'AyuGram не настроен');
  }
  if (byId.tg_bot && $('tgBotDot') && $('tgBotTxt')) {
    const ok = !!byId.tg_bot.ok;
    $('tgBotDot').className = 'dot' + (ok ? ' ok' : '');
    $('tgBotTxt').textContent = ok ? (byId.tg_bot.detail || tr('bot_on') || 'TG Бот онлайн') : (tr('bot_off') || 'TG Бот не задан');
  }

  const sDot = $('sidebarHealthDot');
  const sTxt = $('sidebarHealthTxt');
  if (sDot && sTxt) {
    const hasAi = !!(byId.llm && byId.llm.ok);
    const activeCnt = ['browser', 'spotify', 'ayugram', 'tg_bot'].filter((id) => byId[id] && byId[id].ok).length;
    sDot.className = 'dot' + (hasAi ? ' ok' : '');
    sTxt.textContent = hasAi ? (tr('bridges_status', { active: activeCnt }) || `Готова · мосты ${activeCnt}/4`) : (tr('add_api_key') || 'Добавь API-ключ');
  }
  const qs = $('quickstartStrip');
  if (qs && byId.llm && byId.llm.ok) {
    qs.classList.add('done');
  }
}

export async function loadState() {
  let d = null;
  try {
    d = await apiGet('/api/state');
  } catch (err) {
    console.error('[friday] loadState failed:', err);
    return null;
  }
  if (!d || d.ok === false) {
    if (d && d.error) console.error('[friday] /api/state error:', d.error);
    return null;
  }
  _lastState = d;
  if (d && d.i18n) {
    setI18nBundle(d.ui_language || 'ru', d.i18n);
    applyI18nToDom();
  }
  updateTelemetryAndTopbar(d);
  for (const cb of _stateListeners) {
    try { cb(d); } catch (err) { console.error('[friday] state listener failed:', err); }
  }
  document.querySelectorAll('input[type="range"]').forEach(updateRangeFill);
  setDirty(false, 'all');
  return d;
}

export async function discardChanges() {
  discardAppearance();
  for (const id of [
    'tg_api_id', 'tg_api_hash', 'tg_bot_token', 'tg_call_relay_token',
    'voice_api_key', 'groq_api_key', 'deepgram_api_key', 'fish_audio_api_key', 'openai_compat_api_key',
  ]) {
    if ($(id)) $(id).value = '';
  }
  await loadState();
  showToast(tr('discard_toast') || 'Изменения отменены');
}

export async function saveSettings() {
  if (_savingSettings) return;
  _savingSettings = true;
  const saveBtn = $('saveBarSaveBtn');
  const prevBtnText = saveBtn ? saveBtn.textContent : '';
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.textContent = 'Сохраняю...';
  }
  const payload = {
    tts_enabled: !!$('tts_enabled')?.checked,
    wake_enabled: !!$('wake_enabled')?.checked,
    wake_engine: $('wake_engine')?.value || 'auto',
    wake_sensitivity: Number($('wake_sensitivity')?.value || 0.5),
    voiceprint_enabled: !!$('voiceprint_enabled')?.checked,
    voiceprint_threshold: Number($('voiceprint_threshold')?.value || 0.58),
    ui_sounds: !!$('ui_sounds')?.checked,
    short_reply_chime: !!$('short_reply_chime')?.checked,
    tts_streaming: $('tts_streaming')?.checked !== false,
    audio_ducking: !!$('audio_ducking')?.checked,
    aec_enabled: !!$('aec_enabled')?.checked,
    audio_mode: $('audio_mode')?.value || 'speakers',
    dialog_window: $('dialog_window')?.value === '' ? 0 : Number($('dialog_window')?.value || 0),
    tts_engine: $('tts_engine')?.value || 'edge',
    fish_audio_api_key: $('fish_audio_api_key')?.value.trim() || '',
    fish_audio_voice_id: $('fish_audio_voice_id')?.value.trim() || '',
    fish_audio_model: $('fish_audio_model')?.value || 's2.1-pro-free',
    tts_ai_fx: !!$('tts_ai_fx')?.checked,
    tts_voice: $('tts_voice')?.value || '',
    tts_speed: Number($('tts_speed')?.value || 1.0),
    reply_style: $('reply_style')?.value || 'concise',
    voice_api_key: $('voice_api_key')?.value.trim() || '',
    groq_api_key: $('groq_api_key')?.value.trim() || '',
    deepgram_api_key: $('deepgram_api_key')?.value.trim() || '',
    mic_device: $('mic_device')?.value || '',
    assistant_name: $('assistant_name')?.value.trim() || '',
    assistant_gender: $('assistant_gender')?.value || 'female',
    wake_words: $('wake_words')?.value.trim() || '',
    model: $('model')?.value || '',
    llm_provider: $('llm_provider')?.value || 'hybrid',
    hybrid_primary: $('hybrid_primary')?.value || 'gemini',
    hybrid_secondary: $('hybrid_secondary')?.value || 'groq',
    hybrid_role: $('hybrid_role')?.value || 'fast_and_fallback',
    groq_model: $('groq_model')?.value || 'qwen/qwen3.8-27b',
    openai_compat_preset: $('openai_compat_preset')?.value || 'zai',
    openai_compat_base_url: $('openai_compat_base_url')?.value.trim() || '',
    openai_compat_model: $('openai_compat_model')?.value.trim() || '',
    openai_compat_api_key: $('openai_compat_api_key')?.value.trim() || '',
    ollama_num_ctx: Number($('ollama_num_ctx')?.value || 0),
    stt_provider: $('stt_provider')?.value || 'auto',
    ui_language: $('ui_language')?.value || 'ru',
    speech_language: $('speech_language')?.value || 'ru',
    net_mode: $('net_mode')?.value || 'auto',
    proxy_bypass_lan: $('proxy_bypass_lan') ? !!$('proxy_bypass_lan').checked : true,
    proxy: $('proxy')?.value || '',
    smart_dns: ($('smart_dns')?.value || '').trim(),
    max_steps: Number($('max_steps')?.value || 35),
    max_subagents: Number($('max_subagents')?.value || 1),
    auto_skill_learning: $('auto_skill_learning')?.checked !== false,
    engineer_backend: $('engineer_backend')?.value || 'auto',
    engineer_workdir: ($('engineer_workdir')?.value || '').trim(),
    engineer_timeout_sec: Number($('engineer_timeout_sec')?.value || 300),
    engineer_confirm: $('engineer_confirm')?.checked !== false,
    engineer_model: ($('engineer_model_preset')?.value === '__custom__'
      ? ($('engineer_model_custom')?.value || '').trim()
      : ($('engineer_model_preset')?.value || '').trim()),
    engineer_effort: $('engineer_effort')?.value || 'default',
    engineer_net_mode: $('engineer_net_mode')?.value || 'direct',
    engineer_proxy: ($('engineer_proxy')?.value || '').trim(),
  };

  const _postErrors = [];
  const _checkedPost = async (url, body) => {
    const res = await apiPost(url, body);
    if (!res || res.ok === false) {
      _postErrors.push((res && res.error) || `Ошибка запроса ${url}`);
    }
    return res;
  };

  try {
    if (_dirtySections.has('settings') || (!_dirtySections.size && !isAppearanceDirty())) {
      await _checkedPost('/api/settings', payload);
    }
    if (isAppearanceDirty()) {
      const appRes = await saveAppearance();
      if (!appRes || appRes.ok === false) {
        _postErrors.push((appRes && appRes.error) || 'Ошибка сохранения темы');
      }
    }
    if (_lastState) {
      const autoEl = $('autostart_enabled');
      if (autoEl && !!autoEl.checked !== !!_lastState.autostart_enabled) {
        await _checkedPost('/api/autostart', { enabled: !!autoEl.checked });
      }
      const gwEl = $('game_watcher_enabled');
      const gwPrev = !!(_lastState.dev_status && _lastState.dev_status.game_watcher_enabled);
      if (gwEl && !!gwEl.checked !== gwPrev) {
        await _checkedPost('/api/game_watcher', { enabled: !!gwEl.checked });
      }

      const ag = _lastState.ayugram_status || {};
      const apiId = ($('tg_api_id')?.value || '').trim();
      const apiHash = ($('tg_api_hash')?.value || '').trim();
      const tgProxy = ($('tg_proxy')?.value || '').trim();
      const confirmSend = $('ayugram_confirm_send') ? !!$('ayugram_confirm_send').checked : ag.confirm_send !== false;
      const vipContacts = ($('ayugram_vip_contacts')?.value || '').trim();
      const vipVoice = $('ayugram_vip_voice') ? !!$('ayugram_vip_voice').checked : ag.vip_voice !== false;
      const voiceTranscribe = $('ayugram_voice_transcribe') ? !!$('ayugram_voice_transcribe').checked : ag.voice_transcribe !== false;
      if (
        apiId || apiHash ||
        tgProxy !== (_lastState.telegram_proxy || '').trim() ||
        confirmSend !== (ag.confirm_send !== false) ||
        vipContacts !== (ag.vip_contacts || '').trim() ||
        vipVoice !== (ag.vip_voice !== false) ||
        voiceTranscribe !== (ag.voice_transcribe !== false)
      ) {
        await _checkedPost('/api/ayugram/creds', {
          api_id: apiId,
          api_hash: apiHash,
          telegram_proxy: tgProxy,
          confirm_send: confirmSend,
          vip_contacts: vipContacts,
          vip_voice: vipVoice,
          voice_transcribe: voiceTranscribe,
        });
      }

      const awayEnabled = $('ayugram_away_mode') ? !!$('ayugram_away_mode').checked : !!ag.away_mode;
      const awayReason = ($('ayugram_away_reason')?.value || '').trim();
      const awaySig = ($('ayugram_away_signature')?.value || '').trim();
      if (
        awayEnabled !== !!ag.away_mode ||
        awayReason !== (ag.away_reason || '').trim() ||
        awaySig !== (ag.away_signature || '').trim()
      ) {
        await _checkedPost('/api/ayugram/away', { enabled: awayEnabled, reason: awayReason, signature: awaySig });
      }

      const cameoEnabled = $('ayugram_cameo_enabled') ? !!$('ayugram_cameo_enabled').checked : ag.cameo_enabled !== false;
      const cameoContacts = ($('ayugram_cameo_contacts')?.value || '').trim();
      if (
        cameoEnabled !== (ag.cameo_enabled !== false) ||
        cameoContacts !== (ag.cameo_contacts || '').trim()
      ) {
        await _checkedPost('/api/ayugram/cameo', { enabled: cameoEnabled, contacts: cameoContacts });
      }

      const botSt = _lastState.telegram_bot_status || {};
      const botToken = ($('tg_bot_token')?.value || '').trim();
      const ownerId = ($('tg_bot_owner_id')?.value || '').trim();
      const weatherCity = ($('weather_city')?.value || '').trim();
      const prevOwner = botSt.owner_id ? String(botSt.owner_id) : '';
      if (botToken || ownerId !== prevOwner || weatherCity !== (_lastState.weather_city || '').trim()) {
        await _checkedPost('/api/remote_bot', { bot_token: botToken, owner_id: ownerId, weather_city: weatherCity });
      }

      const callSt = _lastState.tg_call_status || {};
      const callTarget = ($('tg_call_target')?.value || '').trim();
      const prevTarget = String(callSt.target !== undefined ? callSt.target : (_lastState.tg_call_target || '')).trim();
      if ($('tg_call_target') && callTarget !== prevTarget) {
        await _checkedPost('/api/tg_call/target', { target: callTarget });
      }
      const relayUrl = ($('tg_call_relay_url')?.value || '').trim();
      const relayToken = ($('tg_call_relay_token')?.value || '').trim();
      if (($('tg_call_relay_url') && relayUrl !== (callSt.relay_url || '').trim()) || relayToken) {
        await _checkedPost('/api/tg_call/relay', { relay_url: relayUrl, relay_token: relayToken });
      }
    }
  } catch (err) {
    console.error('[friday] saveSettings failed:', err);
    showToast(`Ошибка сохранения: ${err && err.message ? err.message : 'нет связи'}`);
    return;
  } finally {
    _savingSettings = false;
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.textContent = prevBtnText || 'Сохранить';
    }
  }

  if (_postErrors.length) {
    showToast(`Не всё сохранено: ${_postErrors[0]}`);
  } else {
    showToast(tr('save_toast') || 'Настройки сохранены');
  }
  setTimeout(loadState, 250);
}
