import { $, apiPost, esc, showToast } from './api.js';
import { loadState, setBadge } from './state.js';

let _musicPriority = ['spotify', 'yandex_music', 'youtube_music', 'soundcloud', 'vk_music', 'apple_music'];

export function musicBrandSvg(id, size = 18) {
  const s = Number(size || 18);
  if (id === 'spotify') {
    return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none" stroke="#1DB954" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9.5"/><path d="M8 14.8c2.6-.9 5.5-.8 8 .2"/><path d="M7.2 11.5c3.2-1.1 6.8-1 9.6.3"/><path d="M6.6 8.3c3.7-1.2 7.8-1.1 10.8.4"/></svg>`;
  }
  if (id === 'yandex_music') {
    return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none"><circle cx="12" cy="12" r="9.5" stroke="#FFCC00" stroke-width="2"/><path d="M9.5 16.5V7.8l6.8-1.3v8.4" stroke="#FFCC00" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/><circle cx="7.8" cy="16.5" r="1.8" fill="#FFCC00"/><circle cx="14.5" cy="15.1" r="1.8" fill="#FFCC00"/></svg>`;
  }
  if (id === 'youtube_music') {
    return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none"><circle cx="12" cy="12" r="9.5" stroke="#FF0033" stroke-width="2"/><circle cx="12" cy="12" r="5.5" stroke="#FF0033" stroke-width="1.3" opacity="0.65"/><polygon points="10.2,9 15.6,12 10.2,15" fill="#FF0033"/></svg>`;
  }
  if (id === 'soundcloud') {
    return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none" stroke="#FF5500" stroke-width="2" stroke-linecap="round"><path d="M3.5 14.5v-2"/><path d="M6.5 15.5v-4.5"/><path d="M9.5 15.5V9"/><path d="M12.5 15.5V7.5c2.2 0 3.7 1.3 4.2 3.1a3.1 3.1 0 0 1 .8 6.1H12.5"/></svg>`;
  }
  if (id === 'vk_music') {
    return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none" stroke="#0077FF" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="5"/><path d="M7.5 9.5c.6 3.5 2.4 5.5 5 5.5V9.5"/><path d="M12.5 12.2l3.8-2.7"/><path d="M12.5 12.2l3.8 2.8"/></svg>`;
  }
  if (id === 'apple_music') {
    return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none" stroke="#FA243C" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="5"/><path d="M10 15.5V8.5l5-1v6.8"/><circle cx="8.5" cy="15.5" r="1.5" fill="#FA243C"/><circle cx="13.5" cy="14.3" r="1.5" fill="#FA243C"/></svg>`;
  }
  return `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`;
}

function renderMusicHub(hub) {
  if (!hub || typeof hub !== 'object') return;
  if (Array.isArray(hub.priority) && hub.priority.length) {
    _musicPriority = hub.priority.slice();
  }

  const np = hub.now_playing || {};
  const titleEl = $('musicNowTitle');
  const metaEl = $('musicNowMeta');
  const iconEl = $('musicNowIcon');
  const toggleBtn = $('btnMusicToggle');

  if (titleEl && metaEl) {
    if (np.display) {
      titleEl.textContent = np.display;
      const stateLabel = np.is_playing ? 'Играет сейчас' : 'На паузе';
      const provLabel = np.provider_label || 'Плеер';
      metaEl.textContent = `${provLabel} · ${stateLabel}`;
    } else {
      titleEl.textContent = 'Ничего не играет';
      metaEl.textContent = 'Открой Spotify, Яндекс Музыку, YouTube Music, SoundCloud, VK, Apple Music или AIMP';
    }
  }
  if (iconEl) {
    iconEl.innerHTML = musicBrandSvg(np.provider || _musicPriority[0] || '', 19);
  }
  if (toggleBtn) {
    toggleBtn.innerHTML = np.is_playing
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="15" height="15"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="15" height="15"><polygon points="6 4 20 12 6 20 6 4"/></svg>';
  }

  const listEl = $('musicPriorityList');
  if (!listEl) return;
  const provs = Array.isArray(hub.providers) ? hub.providers : [];
  if (!provs.length) {
    listEl.innerHTML = '<div style="font-size:12px;color:var(--muted);">Загрузка списка сервисов...</div>';
    return;
  }

  listEl.innerHTML = '';
  provs.forEach((p, idx) => {
    const row = document.createElement('div');
    row.className = 'music-prov-row' + (p.is_primary ? ' primary' : '');
    const badgeHtml = p.is_primary ? '<span class="music-prov-badge">Основной</span>' : '';
    const statusCls = p.connected ? 'music-prov-status online' : 'music-prov-status';
    const upDisabled = idx === 0 ? 'disabled style="opacity:.35;pointer-events:none;"' : '';
    const dnDisabled = idx === provs.length - 1 ? 'disabled style="opacity:.35;pointer-events:none;"' : '';
    const starBtn = p.is_primary
      ? ''
      : `<button class="btn sec" type="button" style="padding:4px 9px;font-size:11px;" onclick="setPrimaryMusic('${esc(p.id)}')">Сделать #1</button>`;
    row.innerHTML = `
      <span class="music-prov-rank">#${idx + 1}</span>
      <span class="music-prov-icon">${musicBrandSvg(p.id, 18)}</span>
      <span class="music-prov-meta">
        <span class="music-prov-name">${esc(p.name)}${badgeHtml}</span>
        <span class="${statusCls}">${esc(p.status_text || 'через браузер')}</span>
      </span>
      <span class="music-prov-actions">
        ${starBtn}
        <button class="music-mini-btn" type="button" title="Выше" ${upDisabled} onclick="moveMusicPriority('${esc(p.id)}', -1)">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="13" height="13"><polyline points="18 15 12 9 6 15"/></svg>
        </button>
        <button class="music-mini-btn" type="button" title="Ниже" ${dnDisabled} onclick="moveMusicPriority('${esc(p.id)}', 1)">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="13" height="13"><polyline points="6 9 12 15 18 9"/></svg>
        </button>
      </span>`;
    listEl.appendChild(row);
  });

  const brBox = $('musicDesktopBridgesBox');
  if (brBox) {
    const db = hub.desktop_bridges || {};
    const ya = db.yandex_cdp || {};
    const ytm = db.ytm_desktop || {};
    const aimp = db.aimp || {};
    const chips = [
      {
        label: ya.connected ? `Я.Музыка CDP :${ya.port || 9225}` : (ya.installed ? 'Я.Музыка Desktop: CDP не вкл.' : 'Я.Музыка Desktop: не найдена'),
        on: !!ya.connected,
      },
      {
        label: ytm.connected ? `YT Music API :${ytm.port || 26538}` : 'YT Music Desktop API: офлайн',
        on: !!ytm.connected,
      },
      {
        label: aimp.connected ? 'AIMP IPC: активен' : 'AIMP: не запущен',
        on: !!aimp.connected,
      },
    ];
    const tagsHtml = chips.map((c) => (
      `<span style="display:inline-flex;align-items:center;gap:5px;font-size:11px;padding:3px 8px;border-radius:999px;border:1px solid ${c.on ? 'rgba(34,197,94,.45)' : 'var(--border)'};color:${c.on ? 'var(--ok)' : 'var(--muted)'};background:rgba(255,255,255,.03);">${esc(c.label)}</span>`
    )).join('');
    const yaBtn = (ya.installed && !ya.connected)
      ? '<button class="btn sec" type="button" id="btnLaunchYandexCdp" onclick="launchYandexDesktopCdp()" style="padding:4px 10px;font-size:11px;flex-shrink:0;">Запустить Я.Музыку с CDP</button>'
      : '';
    brBox.innerHTML = `<div style="display:flex;flex-wrap:wrap;gap:6px;">${tagsHtml}</div>${yaBtn}`;
  }
}

async function saveMusicOrder(nextOrder) {
  const d = await apiPost('/api/music/priority', { priority: nextOrder });
  if (d.ok && d.music_hub) {
    renderMusicHub(d.music_hub);
    showToast('Приоритет музыки обновлён');
  } else {
    showToast(d.error || 'Не удалось сохранить приоритет');
  }
}

export async function moveMusicPriority(id, delta) {
  const idx = _musicPriority.indexOf(id);
  const nextIdx = idx + Number(delta || 0);
  if (idx < 0 || nextIdx < 0 || nextIdx >= _musicPriority.length) return;
  const next = _musicPriority.slice();
  const [item] = next.splice(idx, 1);
  next.splice(nextIdx, 0, item);
  await saveMusicOrder(next);
}

export async function setPrimaryMusic(id) {
  if (!id) return;
  const next = [id, ..._musicPriority.filter((x) => x !== id)];
  await saveMusicOrder(next);
}

export async function musicControl(action, provider = '') {
  const d = await apiPost('/api/music/control', { action, provider });
  if (d.music_hub) renderMusicHub(d.music_hub);
  if (!d.ok && d.result?.error) showToast(d.result.error);
}

export async function installSpicetify() {
  const btn = $('btnInstallSpicetify');
  if (btn) btn.disabled = true;
  showToast('Устанавливаю расширение Spicetify...');
  try {
    const d = await apiPost('/api/spicetify/install', {});
    if (d.ok) { showToast(d.warning || 'Расширение установлено! Перезапусти Spotify.'); loadState(); }
    else showToast(d.error || d.stderr || 'Ошибка установки Spicetify');
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function launchYandexDesktopCdp() {
  const btn = $('btnLaunchYandexCdp');
  if (btn) btn.disabled = true;
  showToast('Запускаю Яндекс Музыку с фоновым CDP...');
  try {
    const d = await apiPost('/api/music/yandex_cdp_launch', {});
    if (d.music_hub) renderMusicHub(d.music_hub);
    if (d.ok) { showToast(d.message || 'Яндекс Музыка подключена по CDP'); loadState(); }
    else showToast(d.error || 'Не удалось запустить Яндекс Музыку с CDP');
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function saveGameWatcher() {
  const enabled = !!$('game_watcher_enabled')?.checked;
  const d = await apiPost('/api/game_watcher', { enabled });
  if (d.ok) showToast(enabled ? 'Игровой режим включён' : 'Игровой режим выключен');
}

export async function toggleAutostart(enabled) {
  const d = await apiPost('/api/autostart', { enabled: !!enabled });
  if (d.ok) {
    showToast(d.enabled ? 'Автозапуск с Windows включён (тихо в трей)' : 'Автозапуск с Windows выключен');
  } else {
    showToast(d.error || 'Не удалось изменить автозапуск');
    loadState();
  }
}

export async function connectGoogle() {
  const d = await apiPost('/api/google/auth', {});
  showToast(d.message || 'Открой браузер для входа в Google');
  setTimeout(loadState, 3000);
}

export async function addImap() {
  const label = ($('imap_label')?.value || '').trim();
  const email = ($('imap_email')?.value || '').trim();
  const password = ($('imap_pass')?.value || '').trim();
  const imap_host = ($('imap_host')?.value || '').trim();
  if (!label || !email || !password) return;
  const d = await apiPost('/api/imap/add', { label, email, password, imap_host });
  if (d.error) { showToast(d.error); return; }
  if ($('imap_label')) $('imap_label').value = '';
  if ($('imap_email')) $('imap_email').value = '';
  if ($('imap_pass')) $('imap_pass').value = '';
  if ($('imap_host')) $('imap_host').value = '';
  showToast('Ящик добавлен: ' + label);
  loadState();
}

export async function delImap(label) {
  await apiPost('/api/imap/delete', { label });
  loadState();
}

export function applyAppsState(d) {
  if ($('autostart_enabled')) $('autostart_enabled').checked = !!d.autostart_enabled;
  setBadge('badgeNativeGui', !!d.native_gui_available, 'Native GUI ✓', 'Браузер');
  const ngEl = $('nativeGuiStatus');
  if (ngEl) {
    ngEl.textContent = d.native_gui_available
      ? 'Настройки открываются в отдельном окне Windows (Edge WebView2). При запуске с Windows стартует тихо в трей.'
      : 'При автозапуске стартует тихо в системный трей без открытия окна настроек.';
  }
  setBadge('badgeSpicetify', !!d.spicetify_connected, '● Spicetify', 'SMTC + Браузер');
  const spEl = $('spStatusTxt');
  if (spEl) {
    if (d.spicetify_connected) {
      const np = d.spicetify_now_playing || {};
      const tr = np.title ? `${np.artist ? np.artist + ' — ' : ''}${np.title}` : 'ожидание трека';
      spEl.textContent = `Spicetify подключён в фоне! Сейчас в Spotify: ${tr}`;
      spEl.style.color = 'var(--ok)';
    } else {
      spEl.textContent = 'Spicetify (для фонового Spotify без фокуса) не подключён — остальные плееры и браузер работают автоматически.';
      spEl.style.color = 'var(--muted)';
    }
  }
  if (d.music_hub) {
    renderMusicHub(d.music_hub);
  }

  const devEl = $('devToolsStatus');
  if (devEl) {
    const ds = d.dev_status || {};
    const vsTxt = ds.vscode_ready ? '<span style="color:var(--ok);">✓ Готов</span>' : '<span style="color:var(--warn);">не найден code.cmd</span>';
    const projs = (ds.projects || []).slice(0, 8).join(', ') || 'нет папок в C:\\projects';
    const aud = (ds.audio_apps || []).map((a) => `${esc(a.process)} (${a.volume_percent}%)`).slice(0, 5).join(', ') || 'нет активного звука';
    const tCnt = Number(ds.timers_count || 0);
    const fsTxt = ds.everything_ready ? '<span style="color:var(--ok);">✓ Everything (es.exe)</span>' : '<span style="color:var(--ok);">✓ Локальный быстрый индекс</span>';
    devEl.innerHTML = `
      <div>• <b>VS Code CLI:</b> ${vsTxt}</div>
      <div>• <b>Поиск файлов:</b> ${fsTxt}</div>
      <div>• <b>Проекты:</b> ${esc(projs)}</div>
      <div>• <b>Звук по программам (pycaw):</b> ${aud}</div>
      <div>• <b>Активные таймеры:</b> ${tCnt}</div>
    `;
    if ($('game_watcher_enabled')) $('game_watcher_enabled').checked = ds.game_watcher_enabled !== false;
  }

  const gs = d.google_status || {};
  const gsEl = $('googleStatus');
  if (gsEl) {
    gsEl.textContent = gs.message || 'Не настроено';
    gsEl.style.color = gs.authenticated ? 'var(--ok)' : 'var(--muted)';
  }

  const il = $('imapList');
  if (il) {
    il.innerHTML = '';
    if (!(d.imap_accounts || []).length) il.textContent = 'Ящики пока не добавлены.';
    for (const acc of (d.imap_accounts || [])) {
      const div = document.createElement('div');
      div.className = 'list-item';
      const lbl = document.createElement('span');
      lbl.innerHTML = `<b>${esc(acc.label)}</b>: ${esc(acc.email)} <span style="color:var(--muted);font-size:11px;">(${esc(acc.imap_host)})</span>`;
      const btn = document.createElement('button');
      btn.className = 'btn danger';
      btn.type = 'button';
      btn.textContent = '✕';
      btn.addEventListener('click', () => delImap(acc.label));
      div.append(lbl, btn);
      il.appendChild(div);
    }
  }
}
