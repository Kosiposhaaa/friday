import { $, apiGet, apiPost, markSavedInput, showToast, updateRangeFill } from './api.js';
import { tr } from './i18n.js';
import { loadState, setBadge } from './state.js';

let _vpTimer = null;
let _lastVpState = null;

export function syncTtsEngineUI() {
  const eng = $('tts_engine')?.value || 'edge';
  const box = $('fishAudioBox');
  if (box) box.style.display = eng === 'fish' ? 'block' : 'none';
  const vWrap = $('ttsVoiceWrap');
  const vSel = $('tts_voice');
  if (vWrap && vSel) {
    if (eng === 'fish') {
      vWrap.style.display = 'none';
    } else {
      vWrap.style.display = 'block';
      let firstVis = null;
      let curOk = false;
      for (const opt of vSel.options) {
        const de = opt.getAttribute('data-engine') || 'edge';
        const show = de === eng;
        opt.hidden = !show;
        opt.disabled = !show;
        if (show && !firstVis) firstVis = opt.value;
        if (show && opt.value === vSel.value) curOk = true;
      }
      if (!curOk && firstVis) vSel.value = firstVis;
    }
  }
  const stt = $('stt_provider')?.value || 'auto';
  const wk = $('wake_engine')?.value || 'auto';
  const gBox = $('googleVoiceKeyBox');
  if (gBox) {
    const needG = stt === 'google_live' || stt === 'gemini' || stt === 'auto' || wk === 'google_live' || eng === 'gemini';
    gBox.style.display = needG ? 'block' : 'none';
  }
  const dgBox = $('deepgramVoiceKeyBox');
  if (dgBox) {
    const needDg = stt === 'deepgram' || stt === 'auto' || wk === 'deepgram' || wk === 'auto';
    dgBox.style.display = needDg ? 'block' : 'none';
  }
  const gaBox = $('gigaamModelBox');
  if (gaBox) {
    gaBox.style.display = stt === 'gigaam' ? 'block' : 'none';
  }
}

let _gigaamPollTimer = null;

export function renderGigaamStatus(st) {
  const badge = $('badgeGigaam');
  const btn = $('btnDownloadGigaam');
  const info = $('gigaamDlInfo');
  if (!badge) return;
  if (st?.installed) {
    badge.textContent = '✓ Установлена';
    badge.className = 'status-tag on';
    if (btn) btn.style.display = 'none';
    if (info) info.textContent = 'Готова к локальному распознаванию.';
    if (_gigaamPollTimer) { clearInterval(_gigaamPollTimer); _gigaamPollTimer = null; }
  } else if (st?.downloading) {
    badge.textContent = `Скачивание ${st.progress_pct || 0}%`;
    badge.className = 'status-tag';
    if (btn) btn.disabled = true;
    if (info) info.textContent = `${st.downloaded_mb || 0} / ${st.total_mb || 247.5} МБ`;
  } else {
    badge.textContent = st?.error ? 'Ошибка' : 'Не скачана';
    badge.className = 'status-tag';
    if (btn) { btn.style.display = ''; btn.disabled = false; }
    if (info) info.textContent = st?.error || 'Нажми «Скачать модель» (~247 МБ).';
    if (_gigaamPollTimer) { clearInterval(_gigaamPollTimer); _gigaamPollTimer = null; }
  }
}

export async function downloadGigaam() {
  const res = await apiPost('/api/gigaam/download', {});
  renderGigaamStatus(res);
  showToast('Скачивание GigaAM-v4 запущено...');
  if (_gigaamPollTimer) clearInterval(_gigaamPollTimer);
  _gigaamPollTimer = setInterval(async () => {
    try {
      const st = await apiGet('/api/gigaam/status');
      renderGigaamStatus(st);
    } catch (_) {}
  }, 1200);
}

export async function testVoice() {
  await apiPost('/api/test_voice', {});
  showToast('Тест голоса запущен');
}

export function renderVoiceprintStatus(st) {
  const badge = $('vpStatusBadge');
  const btnEnroll = $('btnVpEnroll');
  const btnApp = $('btnVpAppend');
  const btnTest = $('btnVpTest');
  const btnClr = $('btnVpClear');
  if (!badge) return;
  const enrolled = !!st.enrolled;
  const cnt = Number(st.sample_count || 0);
  if (enrolled && st.needs_reenroll) {
    badge.textContent = `Активен (${cnt} слепк. · лучше перезаписать)`;
    badge.className = 'status-tag';
    badge.style.color = '#fbbf24';
    badge.style.borderColor = 'rgba(251, 191, 36, 0.45)';
  } else if (enrolled) {
    badge.textContent = `Активен (${cnt} слепк.)`;
    badge.className = 'status-tag on';
    badge.style.color = '';
    badge.style.borderColor = '';
  } else {
    badge.textContent = 'Не записан';
    badge.className = 'status-tag';
    badge.style.color = '';
    badge.style.borderColor = '';
  }
  if (btnEnroll) {
    btnEnroll.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/></svg><span>${enrolled ? 'Перезаписать голос' : 'Настроить голос'}</span>`;
  }
  if (btnApp) btnApp.style.display = enrolled ? 'inline-flex' : 'none';
  if (btnTest) btnTest.style.display = enrolled ? 'inline-flex' : 'none';
  if (btnClr) btnClr.style.display = enrolled ? 'inline-flex' : 'none';
}

export function renderVpSession(st) {
  _lastVpState = st || null;
  const box = $('vpLiveBox');
  const stepEl = $('vpLiveStep');
  const dotsEl = $('vpWizardDots');
  const phraseEl = $('vpLivePhrase');
  const pr = $('vpLivePrompt');
  const bar = $('vpLiveBar');
  const msg = $('vpLiveMsg');
  const btnTrig = $('btnVpStepTrigger');
  const btnFin = $('btnVpWizardFinish');
  const resEl = $('vpTestResult');
  const btns = [$('btnVpEnroll'), $('btnVpAppend'), $('btnVpTest'), $('btnVpClear')];

  if (st && st.engine) renderVoiceprintStatus(st.engine);
  if (!st || st.phase === 'idle') {
    if (box) box.style.display = 'none';
    if (btnTrig) btnTrig.style.display = 'none';
    if (btnFin) btnFin.style.display = 'none';
    btns.forEach((b) => { if (b) b.disabled = false; });
    return;
  }
  btns.forEach((b) => { if (b) b.disabled = !!st.active; });

  if (st.active) {
    if (box) box.style.display = 'block';
    const isWiz = st.mode === 'wizard' && Number(st.total_steps || 0) > 0;
    const qSuffix = isWiz && st.quality_label ? ` · Качество: ${st.quality_label} (${st.quality_pct || 0}%)` : '';
    if (stepEl) stepEl.textContent = (isWiz ? (st.step_title || '') : (st.mode === 'test' ? 'Проверка голоса' : 'Запись голоса')) + qSuffix;
    if (dotsEl) {
      dotsEl.innerHTML = '';
      if (isWiz) {
        const tot = Number(st.total_steps || 0);
        const cur = Number(st.step_index || 0);
        const doneCnt = Number(st.steps_done || 0);
        for (let i = 0; i < tot; i++) {
          const dot = document.createElement('span');
          const bg = i < doneCnt ? '#4ade80' : (i === cur ? '#a78bfa' : 'rgba(255,255,255,.16)');
          const ring = i === cur ? '0 0 0 3px rgba(167,139,250,.28)' : 'none';
          dot.style.cssText = `width:8px;height:8px;border-radius:50%;background:${bg};box-shadow:${ring};display:inline-block;transition:all .2s;`;
          dotsEl.appendChild(dot);
        }
      }
    }
    if (phraseEl) {
      if (isWiz && st.step_phrase) {
        phraseEl.style.display = 'block';
        phraseEl.textContent = `«${st.step_phrase}»`;
      } else {
        phraseEl.style.display = 'none';
      }
    }
    if (pr) pr.textContent = st.prompt || '';
    if (bar) bar.style.width = Math.max(0, Math.min(100, Number(st.progress || 0))) + '%';
    const rmsTag = st.last_rms ? ` (громкость RMS: ${st.last_rms})` : '';
    if (msg) {
      msg.textContent = (st.message || '') + rmsTag;
      msg.style.color = st.phase === 'retry' ? '#fca5a5' : (st.phase === 'recording' ? '#6ee7b7' : 'var(--text-2)');
    }
    const needTrig = st.phase === 'waiting_trigger' || st.phase === 'retry';
    if (btnTrig) {
      btnTrig.style.display = needTrig ? 'inline-flex' : 'none';
      btnTrig.textContent = st.phase === 'retry' ? 'Повторить шаг (Пробел)' : 'Записать шаг (Пробел)';
    }
    if (btnFin) btnFin.style.display = needTrig && st.can_finish_early ? 'inline-flex' : 'none';
    if (resEl) resEl.style.display = 'none';
    return;
  }

  if (_vpTimer) { clearTimeout(_vpTimer); _vpTimer = null; }
  if (box) box.style.display = 'none';
  if (btnTrig) btnTrig.style.display = 'none';
  if (btnFin) btnFin.style.display = 'none';

  if (st.phase === 'done') {
    if (st.mode === 'test' && resEl) {
      resEl.style.display = 'block';
      resEl.textContent = st.message || '';
      resEl.style.color = st.test_verified ? 'var(--ok)' : 'var(--err)';
    } else {
      if (resEl) {
        resEl.style.display = 'block';
        resEl.textContent = st.message || 'Отпечаток сохранён!';
        resEl.style.color = 'var(--ok)';
      }
      showToast('Отпечаток голоса настроен!');
    }
    loadState();
  } else if (st.phase === 'error') {
    if (resEl) {
      resEl.style.display = 'block';
      resEl.textContent = st.message || st.error || 'Ошибка';
      resEl.style.color = 'var(--err)';
    }
    showToast(st.error || 'Ошибка отпечатка голоса');
  }
}

export async function pollVp() {
  try {
    const st = await apiGet('/api/voiceprint/status');
    renderVpSession(st);
    if (st.active) _vpTimer = setTimeout(pollVp, 220);
  } catch (_e) {
    _vpTimer = setTimeout(pollVp, 600);
  }
}

export async function startVpWizard() {
  if (_vpTimer) { clearTimeout(_vpTimer); _vpTimer = null; }
  const d = await apiPost('/api/voiceprint/wizard_start', {});
  if (!d.ok) { showToast(d.error || 'Не удалось запустить мастер'); return; }
  pollVp();
}

export async function triggerVpStep() {
  const d = await apiPost('/api/voiceprint/wizard_step', {});
  if (d.ok) pollVp();
}

export async function finishVpWizard() {
  const d = await apiPost('/api/voiceprint/wizard_finish', {});
  if (!d.ok) showToast(d.error || 'Ошибка');
  else pollVp();
}

export async function startVpEnroll(append) {
  if (_vpTimer) { clearTimeout(_vpTimer); _vpTimer = null; }
  const d = await apiPost('/api/voiceprint/enroll', { append: !!append });
  if (!d.ok) { showToast(d.error || 'Не удалось начать запись'); return; }
  pollVp();
}

export async function startVpTest() {
  if (_vpTimer) { clearTimeout(_vpTimer); _vpTimer = null; }
  const d = await apiPost('/api/voiceprint/test', {});
  if (!d.ok) { showToast(d.error || 'Не удалось запустить тест'); return; }
  pollVp();
}

export async function cancelVp() {
  await apiPost('/api/voiceprint/cancel', {});
  if (_vpTimer) { clearTimeout(_vpTimer); _vpTimer = null; }
  renderVpSession({ phase: 'idle' });
}

export async function clearVp() {
  const d = await apiPost('/api/voiceprint/clear', {});
  const resEl = $('vpTestResult');
  if (resEl) resEl.style.display = 'none';
  if (d.ok) { showToast('Отпечаток голоса удалён'); loadState(); }
}

export function applyVoiceState(d) {
  if ($('tts_enabled')) $('tts_enabled').checked = !!d.tts_enabled;
  if ($('wake_enabled')) $('wake_enabled').checked = !!d.wake_enabled;
  if ($('wake_engine')) $('wake_engine').value = d.wake_engine || 'auto';

  const ws = Number(d.wake_sensitivity || 0.5);
  const wsElInp = $('wake_sensitivity');
  if (wsElInp) {
    wsElInp.value = ws.toFixed(2);
    updateRangeFill(wsElInp);
  }
  if ($('wake_sens_val')) $('wake_sens_val').textContent = ws.toFixed(2);

  if ($('voiceprint_enabled')) $('voiceprint_enabled').checked = d.voiceprint_enabled !== false;
  const vpThr = Number(d.voiceprint_threshold || 0.58);
  const vpThrEl = $('voiceprint_threshold');
  if (vpThrEl) {
    vpThrEl.value = vpThr.toFixed(2);
    updateRangeFill(vpThrEl);
  }
  if ($('vp_thr_val')) $('vp_thr_val').textContent = Math.round(vpThr * 100) + '%';
  renderVoiceprintStatus(d.voiceprint_status || {});

  const wst = d.wake_status || {};
  const wsEl = $('wakeStatus');
  if (wsEl) {
    if (d.google_live) {
      wsEl.textContent = 'Активен живой поток: Google Gemini Live STT ✓';
      wsEl.style.color = 'var(--ok)';
    } else if (d.deepgram_live) {
      wsEl.textContent = 'Активен живой поток: Deepgram Nova-3 Live ✓';
      wsEl.style.color = 'var(--ok)';
    } else if (d.has_deepgram_key && (d.wake_engine === 'auto' || d.wake_engine === 'deepgram') && d.stt_provider !== 'groq' && d.stt_provider !== 'gemini') {
      wsEl.textContent = 'Готов: Deepgram Nova-3 (ключ сохранён)';
      wsEl.style.color = 'var(--ok)';
    } else if (d.stt_provider === 'google_live' || d.wake_engine === 'google_live') {
      wsEl.textContent = 'Выбран Google Gemini Live STT (подключается...)';
      wsEl.style.color = 'var(--warn)';
    } else if (wst.has_custom_tars) {
      wsEl.textContent = 'Активна локальная модель: ' + wst.active_model + ' ✓';
      wsEl.style.color = 'var(--ok)';
    } else {
      wsEl.textContent = 'Локальная модель: ' + (wst.active_model || 'hey_jarvis') + ' (или выбери Google Live / Deepgram)';
      wsEl.style.color = 'var(--muted)';
    }
  }

  if ($('ui_sounds')) $('ui_sounds').checked = !!d.ui_sounds;
  if ($('short_reply_chime')) $('short_reply_chime').checked = d.short_reply_chime !== false;
  if ($('tts_streaming')) $('tts_streaming').checked = d.tts_streaming !== false;
  if ($('audio_ducking')) $('audio_ducking').checked = !!d.audio_ducking;
  if ($('aec_enabled')) $('aec_enabled').checked = d.aec_enabled !== false;

  const aecEl = $('aecStatus');
  if (aecEl) {
    const ast = d.aec_status || {};
    if (!d.aec_enabled) { aecEl.textContent = 'Эхоподавление выключено.'; aecEl.style.color = 'var(--muted)'; }
    else if (ast.active) { aecEl.textContent = 'Активно: ' + (ast.loopback_device || 'WASAPI Loopback') + ' ✓'; aecEl.style.color = 'var(--ok)'; }
    else if (ast.available === false) { aecEl.textContent = 'Модули AEC не установлены' + (ast.error ? ': ' + ast.error : ''); aecEl.style.color = 'var(--warn)'; }
    else { aecEl.textContent = ast.error ? ('Ожидание: ' + ast.error) : 'Готово к запуску'; aecEl.style.color = 'var(--muted)'; }
  }

  if ($('audio_mode')) $('audio_mode').value = d.audio_mode || 'speakers';
  if ($('dialog_window')) $('dialog_window').value = d.dialog_window ?? 0;
  if ($('tts_engine')) $('tts_engine').value = d.tts_engine || 'edge';
  if ($('stt_provider')) $('stt_provider').value = d.stt_provider || 'auto';
  if ($('tts_voice')) $('tts_voice').value = d.tts_voice || (d.ui_language === 'en' ? 'en-US-AriaNeural' : 'ru-RU-SvetlanaNeural');
  renderGigaamStatus(d.gigaam_status || {});
  syncTtsEngineUI();

  setBadge('badgeFishKey', !!d.has_fish_key, tr('badge_saved') || '✓ Сохранён', tr('badge_unset') || 'Не задан');
  setBadge('badgeVoiceKey', !!d.has_voice_key, tr('badge_saved') || '✓ Сохранён', tr('badge_unset') || 'Не задан');

  markSavedInput($('fish_audio_api_key'), !!d.has_fish_key, tr('key_saved_hint') || '✓ Fish API Key сохранён (введи новый для замены)', 'Fish Audio API Key');
  if ($('fish_audio_voice_id')) $('fish_audio_voice_id').value = d.fish_voice_id || '';
  if ($('fish_audio_model')) $('fish_audio_model').value = d.fish_model || 's2.1-pro-free';
  if ($('tts_ai_fx')) $('tts_ai_fx').checked = d.tts_ai_fx !== false;

  const spd = Number(d.tts_speed || 1.0);
  const spdInp = $('tts_speed');
  if (spdInp) {
    spdInp.value = spd.toFixed(2);
    updateRangeFill(spdInp);
  }
  if ($('tts_speed_val')) $('tts_speed_val').textContent = spd.toFixed(2) + 'x';
  if ($('reply_style')) $('reply_style').value = d.reply_style || 'concise';

  markSavedInput($('voice_api_key'), !!d.has_voice_key, tr('key_saved_hint') || '✓ Ключ сохранён (введи новый для замены)', 'AIzaSy...');

  const mic = $('mic_device');
  if (mic) {
    mic.innerHTML = `<option value="">${tr('mic_default_win') || 'По умолчанию Windows (WASAPI + Voice Clarity)'}</option>`;
    for (const dev of (d.mics || [])) {
      const o = document.createElement('option');
      o.value = String(dev.index);
      o.textContent = `[${dev.index}] ${dev.name}`;
      if (d.mic_device === dev.index) o.selected = true;
      mic.appendChild(o);
    }
  }
}

export function initVoiceHotkeys() {
  document.addEventListener('keydown', (ev) => {
    if (!_lastVpState || !_lastVpState.active) return;
    if (_lastVpState.phase !== 'waiting_trigger' && _lastVpState.phase !== 'retry') return;
    const tag = (document.activeElement?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (ev.code === 'Space') {
      ev.preventDefault();
      triggerVpStep();
    }
  });
}
