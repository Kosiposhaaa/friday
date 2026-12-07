import { $, apiGet, apiPost, esc, markSavedInput, showToast } from './api.js';
import { loadState, setBadge } from './state.js';

let _ayuQrTimer = null;
let _tgCallQrTimer = null;

function parseTagList(raw) {
  return String(raw || '').split(/[,;\n]+/).map((s) => s.trim()).filter(Boolean);
}

function renderTagChips(raw, wrapId, badgeId, emptyHtml, removeFn, countTextFn) {
  const wrap = $(wrapId);
  const badge = $(badgeId);
  const items = parseTagList(raw);
  if (badge) {
    badge.textContent = items.length ? countTextFn(items.length) : 'Пусто';
    badge.className = 'status-tag' + (items.length ? ' on' : '');
  }
  if (!wrap) return;
  wrap.innerHTML = '';
  if (!items.length) {
    wrap.innerHTML = `<span style="font-size:12px;color:var(--muted);">${emptyHtml}</span>`;
    return;
  }
  items.forEach((v, idx) => {
    const chip = document.createElement('span');
    chip.className = 'vip-chip';
    let kind = 'Имя';
    if (v === '*') kind = 'Все';
    else if (/^-?\d+$/.test(v)) kind = 'ID';
    else if (v.startsWith('@')) kind = '@';
    chip.innerHTML = `<span>${esc(v)}</span><span class="vip-tag">${kind}</span><button type="button" title="Удалить" onclick="${removeFn}(${idx})">✕</button>`;
    wrap.appendChild(chip);
  });
}

export function renderVipChips(raw) {
  renderTagChips(
    raw,
    'ayuVipChips',
    'ayuVipCountBadge',
    'Список пуст — добавь имя, @username, ID или *.',
    'removeVipEntry',
    (n) => `${n} VIP`
  );
}

export function renderCameoChips(raw) {
  renderTagChips(
    raw,
    'ayuCameoChips',
    'ayuCameoCountBadge',
    'Пусто — вызов Пятницы в чатах отключён.',
    'removeCameoEntry',
    (n) => `${n} в списке`
  );
}

async function addListEntry(addId, inpId, renderFn, saveFn) {
  const addEl = $(addId);
  const inp = $(inpId);
  const val = (addEl?.value || '').trim();
  if (!val) return;
  const items = parseTagList(inp?.value || '');
  if (!items.some((x) => x.toLowerCase() === val.toLowerCase())) items.push(val);
  if (inp) inp.value = items.join(', ');
  if (addEl) addEl.value = '';
  renderFn(inp?.value || '');
  await saveFn();
}

async function removeListEntry(idx, inpId, renderFn, saveFn) {
  const inp = $(inpId);
  const items = parseTagList(inp?.value || '');
  if (idx < 0 || idx >= items.length) return;
  items.splice(idx, 1);
  if (inp) inp.value = items.join(', ');
  renderFn(inp?.value || '');
  await saveFn();
}

export async function addVipEntry() {
  await addListEntry('ayuVipAddInput', 'ayugram_vip_contacts', renderVipChips, saveTgCreds);
}

export async function removeVipEntry(idx) {
  await removeListEntry(idx, 'ayugram_vip_contacts', renderVipChips, saveTgCreds);
}

export async function addCameoEntry() {
  await addListEntry('ayuCameoAddInput', 'ayugram_cameo_contacts', renderCameoChips, saveAyuCameo);
}

export async function removeCameoEntry(idx) {
  await removeListEntry(idx, 'ayugram_cameo_contacts', renderCameoChips, saveAyuCameo);
}

export async function saveAyuCameo() {
  const enabled = !!$('ayugram_cameo_enabled')?.checked;
  const contacts = ($('ayugram_cameo_contacts')?.value || '').trim();
  renderCameoChips(contacts);
  const d = await apiPost('/api/ayugram/cameo', { enabled, contacts });
  if (d.ok) { showToast('Настройки цитаты Пятницы сохранены!'); loadState(); }
  else showToast(d.error || 'Ошибка');
}

export async function toggleAyuAway(enabled) {
  const reason = ($('ayugram_away_reason')?.value || '').trim();
  const signature = ($('ayugram_away_signature')?.value || '').trim();
  const d = await apiPost('/api/ayugram/away', { enabled: !!enabled, reason, signature });
  if (d.ok) {
    showToast(d.away_mode ? 'Режим «Я отошёл» (автоответчик VIP) включён' : 'Автоответчик VIP выключен');
    loadState();
  } else {
    showToast(d.error || 'Ошибка');
  }
}

export async function saveAyuAwaySettings() {
  const reason = ($('ayugram_away_reason')?.value || '').trim();
  const signature = ($('ayugram_away_signature')?.value || '').trim();
  const d = await apiPost('/api/ayugram/away', { reason, signature });
  if (d.ok) { showToast('Статус и подпись автоответчика сохранены!'); loadState(); }
  else showToast(d.error || 'Ошибка');
}

export async function saveTgCreds() {
  const api_id = ($('tg_api_id')?.value || '').trim();
  const api_hash = ($('tg_api_hash')?.value || '').trim();
  const telegram_proxy = ($('tg_proxy')?.value || '').trim();
  const confirm_send = !!$('ayugram_confirm_send')?.checked;
  const vip_contacts = ($('ayugram_vip_contacts')?.value || '').trim();
  const vip_voice = !!$('ayugram_vip_voice')?.checked;
  const voice_transcribe = !!$('ayugram_voice_transcribe')?.checked;
  renderVipChips(vip_contacts);
  const d = await apiPost('/api/ayugram/creds', {
    api_id,
    api_hash,
    telegram_proxy,
    confirm_send,
    vip_contacts,
    vip_voice,
    voice_transcribe,
  });
  if (d.ok) { showToast('Настройки AyuGram сохранены!'); loadState(); }
  else showToast(d.error || 'Ошибка');
}

function renderAyuQr(st) {
  const box = $('ayuQrBox');
  const msg = $('ayuQrMsg');
  const wrap = $('ayuQrImgWrap');
  const img = $('ayuQrImg');
  const pwdRow = $('ayuQrPwdRow');
  const btn = $('btnStartAyuQr');
  if (!box) return;
  if (!st || st.state === 'idle') {
    box.style.display = 'none';
    if (btn) btn.disabled = false;
    return;
  }
  box.style.display = 'block';
  msg.textContent = st.message || '';
  msg.style.color = st.state === 'authorized' ? 'var(--ok)' : (st.state === 'error' ? 'var(--err)' : '#e5e7eb');
  if (st.qr_svg) { img.src = st.qr_svg; wrap.style.display = 'flex'; }
  else { wrap.style.display = 'none'; }
  pwdRow.style.display = st.state === 'needs_password' ? 'flex' : 'none';
  if (st.state === 'authorized') {
    if (_ayuQrTimer) { clearTimeout(_ayuQrTimer); _ayuQrTimer = null; }
    if (btn) btn.disabled = false;
    if ($('ayu_qr_label')) $('ayu_qr_label').value = '';
    if ($('ayu_qr_pwd')) $('ayu_qr_pwd').value = '';
    showToast(st.message || 'Аккаунт AyuGram подключён!');
    setTimeout(() => { box.style.display = 'none'; loadState(); }, 1600);
  } else if (st.state === 'error') {
    if (_ayuQrTimer) { clearTimeout(_ayuQrTimer); _ayuQrTimer = null; }
    if (btn) btn.disabled = false;
  }
}

export async function pollAyuQr() {
  try {
    const st = await apiGet('/api/ayugram/qr_status');
    renderAyuQr(st);
    if (st.state === 'waiting_scan' || st.state === 'needs_password') {
      _ayuQrTimer = setTimeout(pollAyuQr, 900);
    }
  } catch (_e) {
    _ayuQrTimer = setTimeout(pollAyuQr, 1500);
  }
}

export async function startAyuQr() {
  const label = ($('ayu_qr_label')?.value || '').trim();
  const btn = $('btnStartAyuQr');
  if (btn) btn.disabled = true;
  if (_ayuQrTimer) { clearTimeout(_ayuQrTimer); _ayuQrTimer = null; }
  try {
    const d = await apiPost('/api/ayugram/qr_start', { label });
    if (!d || !d.ok) {
      if (btn) btn.disabled = false;
      showToast((d && d.error) || 'Не удалось создать QR');
      return;
    }
    renderAyuQr(d);
    pollAyuQr();
  } catch (_e) {
    if (btn) btn.disabled = false;
    showToast('Ошибка соединения с панелью');
  }
}

export async function submitAyuPassword() {
  const password = $('ayu_qr_pwd')?.value || '';
  if (!password) return;
  const d = await apiPost('/api/ayugram/qr_password', { password });
  if (!d.ok) { showToast(d.error || 'Ошибка 2FA'); pollAyuQr(); return; }
  renderAyuQr(d);
}

export async function cancelAyuQr() {
  if (_ayuQrTimer) { clearTimeout(_ayuQrTimer); _ayuQrTimer = null; }
  await apiPost('/api/ayugram/qr_cancel', {});
  renderAyuQr({ state: 'idle' });
}

export async function removeAyuAccount(label) {
  const d = await apiPost('/api/ayugram/remove', { label });
  if (d.ok) { showToast('Аккаунт отключён: ' + label); loadState(); }
  else showToast(d.error || 'Ошибка');
}

export async function saveRemoteBot() {
  const bot_token = ($('tg_bot_token')?.value || '').trim();
  const owner_id = ($('tg_bot_owner_id')?.value || '').trim();
  const weather_city = ($('weather_city')?.value || '').trim();
  const d = await apiPost('/api/remote_bot', { bot_token, owner_id, weather_city });
  if (d.ok) { showToast('Настройки бота и города сохранены!'); loadState(); }
  else showToast(d.error || 'Ошибка');
}

export function renderTgCallState(st, targetVal) {
  const badge = $('badgeTgCall');
  const tgtInp = $('tg_call_target');
  const relayUrlInp = $('tg_call_relay_url');
  const relayTokInp = $('tg_call_relay_token');
  const info = $('tgCallInfo');
  const btnQr = $('btnStartTgCallQr');
  const btnDial = $('btnTgCallDial');
  const btnHang = $('btnTgCallHangup');
  const btnDisc = $('btnTgCallDisconnect');
  if (!badge) return;

  if (tgtInp && document.activeElement !== tgtInp) tgtInp.value = (st && st.target !== undefined ? st.target : targetVal) || '';
  if (relayUrlInp && document.activeElement !== relayUrlInp && st && st.relay_url !== undefined) relayUrlInp.value = st.relay_url || '';
  if (relayTokInp && st) {
    markSavedInput(
      relayTokInp,
      !!st.relay_token_set,
      '✓ Токен релея сохранён (введи новый для замены)',
      'Секретный токен релея (FRIDAY_RELAY_TOKEN)'
    );
  }

  const isRelay = !!(st && st.mode === 'vps_relay');
  const relayConn = !!(st && st.relay_connected);
  const conn = !!(st && st.connected);
  const inCall = !!(st && st.in_call);
  const acc = (st && st.account) || {};

  if (isRelay) {
    if (!relayConn) { badge.textContent = 'VPS не на связи'; badge.className = 'status-tag'; }
    else if (inCall) { badge.textContent = '● В разговоре (VPS)'; badge.className = 'status-tag on'; }
    else if (conn) { badge.textContent = '● VPS подключён'; badge.className = 'status-tag on'; }
    else { badge.textContent = 'VPS: нужен QR'; badge.className = 'status-tag'; }
  } else if (inCall) {
    badge.textContent = '● В разговоре';
    badge.className = 'status-tag on';
  } else if (conn) {
    badge.textContent = '● На связи';
    badge.className = 'status-tag on';
  } else if (st && st.configured) {
    badge.textContent = 'Подключается...';
    badge.className = 'status-tag';
  } else {
    badge.textContent = 'Не подключён';
    badge.className = 'status-tag';
  }

  if (info) {
    if (isRelay) {
      if (!relayConn) {
        info.textContent = `Нет подключения к VPS-релею (${st.relay_url || ''}). Проверь туннель и токен.`;
        info.style.color = 'var(--warn)';
      } else if (conn) {
        const uname = acc.username ? ` (@${acc.username})` : '';
        const tgtTxt = st.resolved_target ? ` · Цель: ${st.resolved_target}` : ' · Укажи кому звонить или User ID в боте';
        info.textContent = `VPS-релей на связи · Аккаунт: ${acc.name || 'Пятница'}${uname}${tgtTxt}` + (inCall ? ' · Идёт голосовой звонок' : '');
        info.style.color = 'var(--ok)';
      } else {
        info.textContent = 'VPS-релей на связи. Нажми «Подключить аккаунт Пятницы по QR» (или скопируй friday_call.session на VPS).';
        info.style.color = 'var(--warn)';
      }
    } else if (st && st.available === false) {
      info.textContent = 'Модуль py-tgcalls не загружен: ' + (st.error || '');
      info.style.color = 'var(--err)';
    } else if (conn) {
      const uname = acc.username ? ` (@${acc.username})` : '';
      const tgtTxt = st.resolved_target ? ` · Цель: ${st.resolved_target}` : ' · Укажи кому звонить или User ID в боте';
      info.textContent = `Аккаунт: ${acc.name || 'Пятница'}${uname}${tgtTxt}` + (inCall ? ' · Идёт голосовой звонок' : '');
      info.style.color = 'var(--ok)';
    } else if (st && st.configured) {
      info.textContent = 'Сессия найдена, подключаю звонилку...';
      info.style.color = 'var(--warn)';
    } else {
      info.textContent = 'Аккаунт для звонков ещё не подключён.';
      info.style.color = 'var(--muted)';
    }
  }

  if (btnQr) {
    btnQr.textContent = conn ? 'Переподключить аккаунт по QR' : 'Подключить аккаунт Пятницы по QR';
    btnQr.disabled = isRelay && !relayConn;
  }
  if (btnDial) btnDial.style.display = conn && !inCall ? 'inline-flex' : 'none';
  if (btnHang) btnHang.style.display = inCall ? 'inline-flex' : 'none';
  if (btnDisc) btnDisc.style.display = conn || (st && st.configured) ? 'inline-flex' : 'none';

  const mh = $('tgMissionHistory');
  if (mh) {
    const missions = Array.isArray(st && st.last_missions) ? st.last_missions : [];
    const activeM = st && st.active_mission;
    const rows = [];
    if (activeM) {
      rows.push(`<div class="list-item"><div><div><b>Активный звонок: ${esc(activeM.contact || '')}</b> <span class="status-tag on">В процессе</span></div><div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(activeM.mission || '')}</div></div></div>`);
    }
    for (const ms of missions) {
      rows.push(`<div class="list-item"><div><div><b>${esc(ms.contact || '')}</b> <span style="font-size:11px;color:var(--muted);">${esc(ms.finished_at || '')}</span></div><div style="font-size:12px;color:var(--text-2);margin-top:2px;">${esc(ms.summary || '')}</div></div></div>`);
    }
    mh.innerHTML = rows.length ? rows.join('') : 'Итоги звонков-поручений будут появляться здесь и в Telegram.';
  }
}

export async function saveTgCallTarget() {
  const target = ($('tg_call_target')?.value || '').trim();
  const d = await apiPost('/api/tg_call/target', { target });
  if (d.ok) {
    showToast('Цель для звонков сохранена!');
    renderTgCallState(d.tg_call_status || {}, d.target || '');
  }
}

export async function saveTgCallRelay() {
  const relay_url = ($('tg_call_relay_url')?.value || '').trim();
  const tokInp = $('tg_call_relay_token');
  const relay_token = (tokInp?.value || '').trim();
  const d = await apiPost('/api/tg_call/relay', { relay_url, relay_token });
  if (d.ok) {
    if (tokInp) tokInp.value = '';
    showToast(relay_url ? 'VPS-релей сохранён, переподключаю...' : 'Релей очищен — локальный режим');
    renderTgCallState(d.tg_call_status || {});
    setTimeout(loadState, 1200);
  }
}

export async function clearTgCallRelay() {
  if ($('tg_call_relay_url')) $('tg_call_relay_url').value = '';
  if ($('tg_call_relay_token')) $('tg_call_relay_token').value = '';
  const d = await apiPost('/api/tg_call/relay', { relay_url: '', clear_token: true });
  if (d.ok) {
    showToast('Переключено на локальный режим');
    renderTgCallState(d.tg_call_status || {});
  }
}

function renderTgCallQr(st) {
  const box = $('tgCallQrBox');
  const msg = $('tgCallQrMsg');
  const wrap = $('tgCallQrImgWrap');
  const img = $('tgCallQrImg');
  const pwdRow = $('tgCallQrPwdRow');
  const btn = $('btnStartTgCallQr');
  if (!box) return;
  if (!st || st.state === 'idle') {
    box.style.display = 'none';
    if (btn) btn.disabled = false;
    return;
  }
  box.style.display = 'block';
  msg.textContent = st.message || '';
  msg.style.color = st.state === 'authorized' ? 'var(--ok)' : (st.state === 'error' ? 'var(--err)' : '#e5e7eb');
  if (st.qr_svg) { img.src = st.qr_svg; wrap.style.display = 'flex'; }
  else { wrap.style.display = 'none'; }
  pwdRow.style.display = st.state === 'needs_password' ? 'flex' : 'none';
  if (st.state === 'authorized') {
    if (_tgCallQrTimer) { clearTimeout(_tgCallQrTimer); _tgCallQrTimer = null; }
    if (btn) btn.disabled = false;
    if ($('tg_call_qr_pwd')) $('tg_call_qr_pwd').value = '';
    showToast(st.message || 'Аккаунт для звонков подключён!');
    setTimeout(() => { box.style.display = 'none'; loadState(); }, 1500);
  } else if (st.state === 'error') {
    if (_tgCallQrTimer) { clearTimeout(_tgCallQrTimer); _tgCallQrTimer = null; }
    if (btn) btn.disabled = false;
  }
}

export async function pollTgCallQr() {
  try {
    const st = await apiGet('/api/tg_call/qr_status');
    renderTgCallQr(st);
    if (st.state === 'waiting_scan' || st.state === 'needs_password' || st.state === 'starting') {
      _tgCallQrTimer = setTimeout(pollTgCallQr, 900);
    }
  } catch (_e) {
    _tgCallQrTimer = setTimeout(pollTgCallQr, 1500);
  }
}

export async function startTgCallQr() {
  const btn = $('btnStartTgCallQr');
  if (btn) btn.disabled = true;
  if (_tgCallQrTimer) { clearTimeout(_tgCallQrTimer); _tgCallQrTimer = null; }
  try {
    const d = await apiPost('/api/tg_call/qr_start', {});
    if (!d || !d.ok) {
      if (btn) btn.disabled = false;
      showToast((d && d.error) || 'Не удалось создать QR');
      return;
    }
    renderTgCallQr(d);
    pollTgCallQr();
  } catch (_e) {
    if (btn) btn.disabled = false;
    showToast('Ошибка соединения с панелью');
  }
}

export async function submitTgCallPassword() {
  const password = $('tg_call_qr_pwd')?.value || '';
  if (!password) return;
  const d = await apiPost('/api/tg_call/qr_password', { password });
  if (!d.ok) { showToast(d.error || 'Ошибка 2FA'); pollTgCallQr(); return; }
  renderTgCallQr(d);
}

export async function cancelTgCallQr() {
  if (_tgCallQrTimer) { clearTimeout(_tgCallQrTimer); _tgCallQrTimer = null; }
  await apiPost('/api/tg_call/qr_cancel', {});
  renderTgCallQr({ state: 'idle' });
}

export async function dialTgCall() {
  showToast('Набираю тебя в Telegram...');
  const d = await apiPost('/api/tg_call/dial', {});
  if (d.ok) { showToast('Звонок пошёл!'); loadState(); }
  else showToast(d.error || 'Не удалось позвонить');
}

export async function startTgMissionCall() {
  const contact = ($('tg_mission_contact')?.value || '').trim();
  const mission = ($('tg_mission_text')?.value || '').trim();
  if (!contact || !mission) {
    showToast('Укажи контакт и цель звонка');
    return;
  }
  showToast(`Звоню ${contact} с поручением...`);
  const d = await apiPost('/api/tg_call/mission', { contact, mission });
  if (d && d.ok) {
    showToast('Звонок запущен — итог придёт в Telegram');
    loadState();
  } else {
    showToast((d && d.error) || 'Не удалось позвонить');
  }
}

export async function hangupTgCall() {
  await apiPost('/api/tg_call/hangup', {});
  showToast('Звонок сброшен');
  loadState();
}

export async function disconnectTgCall() {
  await apiPost('/api/tg_call/disconnect', {});
  showToast('Аккаунт звонков отключён');
  loadState();
}

export function applyTelegramState(d) {
  const agSt = d.ayugram_status || {};
  const botSt = d.telegram_bot_status || {};

  setBadge('badgeTgCreds', !!agSt.has_api_creds, '✓ Сохранены', 'Не заданы');
  markSavedInput($('tg_api_id'), !!d.telegram_api_id_set, '✓ API ID сохранён', 'API ID (число)');
  markSavedInput($('tg_api_hash'), !!d.telegram_api_hash_set, '✓ API Hash сохранён', 'API Hash');
  const tgProxyEl = $('tg_proxy');
  if (tgProxyEl && document.activeElement !== tgProxyEl) tgProxyEl.value = d.telegram_proxy || '';
  setBadge('badgeTgProxy', !!d.telegram_proxy, '✓ Задан', 'По умолчанию');
  if ($('ayugram_confirm_send')) $('ayugram_confirm_send').checked = agSt.confirm_send !== false;
  if ($('ayugram_vip_contacts')) $('ayugram_vip_contacts').value = agSt.vip_contacts || '';
  renderVipChips(agSt.vip_contacts || '');

  if ($('ayugram_away_mode')) $('ayugram_away_mode').checked = !!agSt.away_mode;
  setBadge('badgeAyuAway', !!agSt.away_mode, '● Активен', 'Выкл');

  const awayReasonEl = $('ayugram_away_reason');
  if (awayReasonEl && document.activeElement !== awayReasonEl) awayReasonEl.value = agSt.away_reason || '';
  const awaySigEl = $('ayugram_away_signature');
  if (awaySigEl && document.activeElement !== awaySigEl) awaySigEl.value = agSt.away_signature || '';

  if ($('ayugram_cameo_enabled')) $('ayugram_cameo_enabled').checked = agSt.cameo_enabled !== false;
  const cameoInp = $('ayugram_cameo_contacts');
  if (cameoInp && document.activeElement !== cameoInp) cameoInp.value = agSt.cameo_contacts || '';
  const cameoItems = parseTagList(agSt.cameo_contacts || '');
  setBadge(
    'badgeAyuCameo',
    !!(agSt.cameo_enabled !== false && cameoItems.length),
    `● ${cameoItems.length} чат(а)`,
    agSt.cameo_enabled === false ? 'Выкл' : 'Список пуст'
  );
  renderCameoChips(agSt.cameo_contacts || '');

  if ($('ayugram_vip_voice')) $('ayugram_vip_voice').checked = agSt.vip_voice !== false;
  if ($('ayugram_voice_transcribe')) $('ayugram_voice_transcribe').checked = agSt.voice_transcribe !== false;

  markSavedInput($('tg_bot_token'), !!botSt.configured, '✓ Токен бота сохранён (введи новый для замены)', 'Bot Token от @BotFather');
  if ($('tg_bot_owner_id')) $('tg_bot_owner_id').value = botSt.owner_id ? String(botSt.owner_id) : '';
  if ($('weather_city')) $('weather_city').value = d.weather_city || '';
  setBadge(
    'badgeTgBot',
    !!botSt.running,
    botSt.username ? `● @${botSt.username}` : '● Онлайн',
    botSt.configured ? (botSt.last_error || 'Подключается...') : 'Не настроен'
  );

  renderTgCallState(d.tg_call_status || {}, d.tg_call_target || '');

  const ayuL = $('ayuAccountsList');
  if (ayuL) {
    ayuL.innerHTML = '';
    const accs = agSt.accounts || [];
    if (!accs.length) ayuL.textContent = 'Аккаунты пока не подключены. Нажми «Добавить по QR» ниже.';
    for (const a of accs) {
      const stTag = a.connected
        ? '<span style="color:var(--ok);font-size:11px;">● онлайн</span>'
        : '<span style="color:var(--warn);font-size:11px;">○ оффлайн</span>';
      const uname = a.username ? ` (@${esc(a.username)})` : '';
      const div = document.createElement('div');
      div.className = 'list-item';
      const lbl = document.createElement('span');
      lbl.innerHTML = `<b>${esc(a.label)}</b> — ${esc(a.name)}${uname} ${stTag}`;
      const btn = document.createElement('button');
      btn.className = 'btn danger';
      btn.type = 'button';
      btn.textContent = '✕';
      btn.addEventListener('click', () => removeAyuAccount(a.label));
      div.append(lbl, btn);
      ayuL.appendChild(div);
    }
  }
}
