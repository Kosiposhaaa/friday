import { $, apiGet, apiPost, esc, showToast } from './api.js';

let _activeTab = 'live';
const _tabListeners = [];
const _subTabListeners = [];
let _fileSearchTimer = null;
let _lastPaletteQuery = '';

const _TAB_ALIASES = {
  engineer: { tab: 'brain', subGroup: 'brain', subTab: 'engineer' },
  memory: { tab: 'brain', subGroup: 'brain', subTab: 'memory' },
  mcp: { tab: 'apps', subGroup: 'apps', subTab: 'mcp' },
  plugins: { tab: 'apps', subGroup: 'apps', subTab: 'plugins' },
  appearance: { tab: 'health', subGroup: 'health', subTab: 'appearance' },
};

export function closeSidebar() {
  document.body.classList.remove('sidebar-drawer-open');
}

export function toggleSidebar() {
  if (window.innerWidth <= 780) {
    document.body.classList.toggle('sidebar-drawer-open');
    return;
  }
  const collapsed = document.body.classList.toggle('sidebar-collapsed');
  try { localStorage.setItem('friday_sidebar_collapsed', collapsed ? '1' : '0'); } catch (_e) {}
}

export function getActiveTab() {
  return _activeTab;
}

export function onTabChange(cb) {
  if (typeof cb === 'function') _tabListeners.push(cb);
}

export function onSubTabChange(cb) {
  if (typeof cb === 'function') _subTabListeners.push(cb);
}

export function getActiveSubTab(group) {
  const active = document.querySelector(`.sub-tab[data-sub-group="${group}"].active`);
  if (active) return active.getAttribute('data-sub') || '';
  const first = document.querySelector(`.sub-tab[data-sub-group="${group}"]`);
  return first ? (first.getAttribute('data-sub') || '') : '';
}

export function showSubTab(group, name, btn) {
  const host = btn?.closest('.tab-pane') || document.querySelector(`.sub-tabs[data-sub-group="${group}"]`)?.closest('.tab-pane') || document;
  host.querySelectorAll(`.sub-tab[data-sub-group="${group}"]`).forEach((b) => b.classList.remove('active'));
  host.querySelectorAll(`.sub-pane[data-sub-group="${group}"]`).forEach((p) => p.classList.remove('active'));
  if (btn) btn.classList.add('active');
  else host.querySelector(`.sub-tab[data-sub-group="${group}"][data-sub="${name}"]`)?.classList.add('active');
  host.querySelector(`.sub-pane[data-sub-group="${group}"][data-sub="${name}"]`)?.classList.add('active');
  try { localStorage.setItem('friday_sub_' + group, name); } catch (_e) {}

  for (const cb of _subTabListeners) {
    try { cb(group, name); } catch (_e) {}
  }
}

export function restoreSubTabs() {
  document.querySelectorAll('.sub-tabs[data-sub-group]').forEach((bar) => {
    const grp = bar.getAttribute('data-sub-group');
    if (!grp) return;
    try {
      const saved = localStorage.getItem('friday_sub_' + grp);
      if (saved && bar.querySelector(`.sub-tab[data-sub="${saved}"]`)) {
        showSubTab(grp, saved);
      }
    } catch (_e) {}
  });
}

export function showTab(name, btn) {
  const alias = !btn ? _TAB_ALIASES[name] : null;
  if (alias) name = alias.tab;
  if (!document.querySelector('.tab-pane#tab-' + name)) name = 'live';
  _activeTab = name;
  document.querySelectorAll('.tab-pane').forEach((p) => p.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach((b) => b.classList.remove('active'));
  document.querySelector('.tab-pane#tab-' + name)?.classList.add('active');
  document.querySelector('.main')?.classList.toggle('chat-active', name === 'live');
  if (btn) btn.classList.add('active');
  else document.querySelector(`.nav-btn[data-tab="${name}"]`)?.classList.add('active');

  if (alias) {
    showSubTab(alias.subGroup, alias.subTab);
  }

  try { sessionStorage.setItem('friday_tab', name); } catch (_e) {}
  closeSidebar();

  for (const cb of _tabListeners) {
    try { cb(name); } catch (_e) {}
  }
}

export function openCommandPalette(initialQuery = '') {
  const ov = $('cmdPaletteOverlay');
  const inp = $('cmdPaletteInput');
  if (!ov || !inp) return;
  ov.style.display = 'flex';
  if (initialQuery) inp.value = initialQuery;
  _renderPaletteResults(inp.value);
  requestAnimationFrame(() => {
    inp.focus();
    inp.select();
  });
}

export function closeCommandPalette() {
  const ov = $('cmdPaletteOverlay');
  if (ov) ov.style.display = 'none';
}

async function _openPcFile(pathStr, reveal = false) {
  closeCommandPalette();
  try {
    const res = await apiPost('/api/files/open', { path: pathStr, reveal });
    if (!res?.ok) showToast(res?.error || 'Не удалось открыть файл');
  } catch (_e) {
    showToast('Ошибка открытия файла');
  }
}

function _renderPaletteResults(query, fileMatches = null) {
  const box = $('cmdPaletteResults');
  if (!box) return;
  const q = (query || '').trim().toLowerCase();
  const settingHits = (q
    ? SEARCH_INDEX.filter((item) => `${item.title} ${item.path} ${item.kw}`.toLowerCase().includes(q))
    : SEARCH_INDEX.slice(0, 6)
  ).slice(0, 6);

  box.innerHTML = '';
  if (settingHits.length) {
    const sec = document.createElement('div');
    sec.className = 'cmd-section-title';
    sec.textContent = q ? 'Настройки' : 'Быстрый переход';
    box.appendChild(sec);
    for (const h of settingHits) {
      const row = document.createElement('div');
      row.className = 'cmd-row';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cmd-item-btn';
      btn.innerHTML = `<span class="cmd-item-title">${esc(h.title)}</span><span class="cmd-item-sub">${esc(h.path)}</span>`;
      btn.addEventListener('click', () => {
        closeCommandPalette();
        jumpToSetting(h.tab, h.subG, h.sub, h.card);
      });
      row.appendChild(btn);
      box.appendChild(row);
    }
  }

  if (Array.isArray(fileMatches) && fileMatches.length) {
    const secF = document.createElement('div');
    secF.className = 'cmd-section-title';
    secF.textContent = 'Файлы на ПК';
    box.appendChild(secF);
    for (const f of fileMatches) {
      const row = document.createElement('div');
      row.className = 'cmd-row';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cmd-item-btn';
      const fIcon = f.is_dir
        ? '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;opacity:.8;"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>'
        : '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;opacity:.8;"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/></svg>';
      btn.innerHTML = `<span class="cmd-item-title" style="display:inline-flex;align-items:center;gap:6px;">${fIcon}<span>${esc(f.name)}</span></span><span class="cmd-item-sub">${esc(f.path)}</span>`;
      btn.addEventListener('click', () => _openPcFile(f.path, false));
      const rev = document.createElement('button');
      rev.type = 'button';
      rev.className = 'cmd-reveal-btn';
      rev.title = 'Показать в Проводнике';
      rev.textContent = 'Папка';
      rev.addEventListener('click', (ev) => {
        ev.stopPropagation();
        _openPcFile(f.path, true);
      });
      row.appendChild(btn);
      row.appendChild(rev);
      box.appendChild(row);
    }
  } else if (q && fileMatches === null && q.length >= 2) {
    const loading = document.createElement('div');
    loading.className = 'cmd-section-title';
    loading.textContent = 'Поиск файлов на ПК...';
    box.appendChild(loading);
  }

  if (!box.children.length) {
    const empty = document.createElement('div');
    empty.style.cssText = 'padding:14px;font-size:12.5px;color:var(--muted);text-align:center;';
    empty.textContent = 'Ничего не найдено — введи имя файла или раздела (голос, telegram, mcp)';
    box.appendChild(empty);
  }
}

export function jumpToSetting(tab, subGroup, subTab, cardId) {
  showTab(tab);
  if (subGroup && subTab) showSubTab(subGroup, subTab);
  if (cardId) {
    requestAnimationFrame(() => {
      const el = document.getElementById(cardId);
      if (!el) return;
      const acc = el.closest('details.acc');
      if (acc) acc.open = true;
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.classList.remove('flash-highlight');
      void el.offsetWidth;
      el.classList.add('flash-highlight');
    });
  }
}

const SEARCH_INDEX = [
  { title: 'Чат и отправка команд', path: 'Чат и лента', tab: 'live', card: 'liveFeed', kw: 'чат лента команда текст озвучка стоп сводка' },
  { title: 'Озвучка (Edge-TTS, Fish Audio, Gemini)', path: 'Голос → Озвучка', tab: 'voice', subG: 'voice', sub: 'tts', card: 'cardTts', kw: 'tts голос озвучка edge fish audio gemini скорость стиль chime приглушать громкость pedalboard' },
  { title: 'Микрофон и распознавание речи (STT)', path: 'Голос → Микрофон и речь', tab: 'voice', subG: 'voice', sub: 'stt', card: 'cardStt', kw: 'stt микрофон deepgram google live groq whisper wake word активация колонки наушники окно диалога чувствительность gigaam' },
  { title: 'Отпечаток голоса (Voiceprint)', path: 'Голос → Отпечаток голоса', tab: 'voice', subG: 'voice', sub: 'voiceprint', card: 'voiceprintCard', kw: 'voiceprint отпечаток голоса биометрия тембр алиса мастер' },
  { title: 'Личность, язык и слова активации', path: 'Интеллект → Модели и ключи', tab: 'brain', subG: 'brain', sub: 'models', card: 'cardAssistantIdentity', kw: 'имя ассистента язык интерфейс пол род слова активации wake words' },
  { title: 'Нейросеть, прокси и потоки', path: 'Интеллект → Модели и ключи', tab: 'brain', subG: 'brain', sub: 'models', card: 'cardBrainModel', kw: 'модели gemini groq hybrid гибрид openrouter ollama deepseek прокси socks5 шаги max_steps субагенты потоки free tier' },
  { title: 'API-ключи (Gemini, Groq, Deepgram)', path: 'Интеллект → Модели и ключи', tab: 'brain', subG: 'brain', sub: 'models', card: 'cardBrainKeys', kw: 'api key ключ пул ротация groq deepgram gemini env' },
  { title: 'Запомненные факты', path: 'Интеллект → Память и профиль', tab: 'brain', subG: 'brain', sub: 'memory', card: 'cardMemoryFacts', kw: 'память факты заметки' },
  { title: 'О себе (profile.md) и личная карточка', path: 'Интеллект → Память и профиль', tab: 'brain', subG: 'brain', sub: 'memory', card: 'cardUserProfile', kw: 'profile.md профиль карточка фио телефон email адрес дата рождения' },
  { title: 'Локальный Recall (память экрана)', path: 'Интеллект → Память и профиль', tab: 'brain', subG: 'brain', sub: 'memory', card: 'cardRecall', kw: 'recall память экрана история сайты окна sqlite поиск' },
  { title: 'Быстрые сценарии (рутины)', path: 'Интеллект → Сценарии и автозадачи', tab: 'brain', subG: 'brain', sub: 'automation', card: 'cardRoutines', kw: 'пресеты рутины сценарии макросы быстрые команды' },
  { title: 'Сейвы рабочего стола (F5 / F9)', path: 'ПК и сервисы → Музыка, ПК и почта', tab: 'apps', subG: 'apps', sub: 'pc', card: 'cardDesktopScenes', kw: 'сейвы рабочего стола сцены f5 f9 окна вкладки' },
  { title: 'Навыки (SKILL.md)', path: 'Интеллект → Сценарии и автозадачи', tab: 'brain', subG: 'brain', sub: 'automation', card: 'cardSkills', kw: 'навыки скиллы skill.md самообучение рецепты' },
  { title: 'Автозадачи (Cron)', path: 'Интеллект → Сценарии и автозадачи', tab: 'brain', subG: 'brain', sub: 'automation', card: 'cardCronJobs', kw: 'автозадачи cron расписание субагенты фоновые задачи делегирование напоминания' },
  { title: 'Фоновый Инженер (Claude Code / Codex / Встроенный)', path: 'Интеллект → Инженер', tab: 'brain', subG: 'brain', sub: 'engineer', card: 'cardEngineer', kw: 'инженер claude code codex gemini cli код проекты скрипты фон без мыши' },
  { title: 'AyuGram (MTProto + QR-вход)', path: 'Telegram → Аккаунты', tab: 'telegram', subG: 'tg', sub: 'accounts', card: 'cardTgAccounts', kw: 'telegram ayugram mtproto qr 2fa api_id api_hash аккаунты подтверждение' },
  { title: 'VIP-контакты, автоответчик и ГС', path: 'Telegram → VIP и ответы', tab: 'telegram', subG: 'tg', sub: 'vip', card: 'cardTgVip', kw: 'vip контакты автоответчик я отошёл подпись голосовые кружки расшифровка' },
  { title: 'Вызов Пятницы цитатой в чате (Cameo)', path: 'Telegram → VIP и ответы', tab: 'telegram', subG: 'tg', sub: 'vip', card: 'cardTgCameo', kw: 'cameo цитата вызов в чате белый список' },
  { title: 'Telegram-бот для управления с телефона', path: 'Telegram → Бот', tab: 'telegram', subG: 'tg', sub: 'bot', card: 'cardTgBot', kw: 'бот телефон botfather user id город погода сводка /menu' },
  { title: 'Голосовые звонки в Telegram и VPS-релей', path: 'Telegram → Звонки', tab: 'telegram', subG: 'tg', sub: 'calls', card: 'tgCallCard', kw: 'звонки voip vps релей relay py-tgcalls позвонить qr' },
  { title: 'Музыка везде (приоритет плееров и Spicetify)', path: 'Приложения → Музыка, ПК и почта', tab: 'apps', subG: 'apps', sub: 'pc', card: 'cardSpotify', kw: 'музыка везде приоритет spotify spicetify яндекс музыка youtube music soundcloud vk smtc треки' },
  { title: 'ПК, файлы и авто-режим для игр', path: 'Приложения → Музыка, ПК и почта', tab: 'apps', subG: 'apps', sub: 'pc', card: 'cardPcTools', kw: 'игры режим игр vscode everything файлы звук pycaw таймеры' },
  { title: 'Почта IMAP и Google Workspace', path: 'Приложения → Музыка, ПК и почта', tab: 'apps', subG: 'apps', sub: 'pc', card: 'cardMail', kw: 'почта imap yandex mail.ru google oauth gmail calendar drive' },
  { title: 'MCP-серверы и каталог Registry', path: 'Приложения → MCP-серверы', tab: 'apps', subG: 'apps', sub: 'mcp', card: 'cardMcpStore', kw: 'mcp плагины магазин registry github obsidian notion youtube fetch' },
  { title: 'Модули и плагины (вкл/выкл функций)', path: 'Приложения → Модули и плагины', tab: 'apps', subG: 'apps', sub: 'plugins', card: 'pluginsGrid', kw: 'модули плагины профили легкий режим международный отключить включить ayugram звонки' },
  { title: 'Автозапуск Windows', path: 'Система → Сервисы и запуск', tab: 'health', subG: 'health', sub: 'services', card: 'cardAutostart', kw: 'автозапуск windows старт запуск' },
  { title: 'Диагностика сервисов и журнал ошибок', path: 'Система → Сервисы и запуск', tab: 'health', subG: 'health', sub: 'services', card: 'healthServicesGrid', kw: 'диагностика здоровье сервисы логи ошибки журнал переподключить' },
  { title: 'Внешний вид, темы, стекло и Dynamic Island', path: 'Система → Оформление', tab: 'health', subG: 'health', sub: 'appearance', card: 'cardThemeAppearance', kw: 'тема внешний вид дизайн цвет жидкое стекло блюр dynamic island островок' },
  { title: 'Рентген мозга (Live Latency Inspector)', path: 'Система → Рентген мозга', tab: 'health', subG: 'health', sub: 'xray', card: 'cardLatencyXray', kw: 'рентген мозга latency inspector задержки миллисекунды vad stt llm tts маршрут' },
];

export function initNavigation() {
  try {
    if (localStorage.getItem('friday_sidebar_collapsed') === '1' && window.innerWidth > 780) {
      document.body.classList.add('sidebar-collapsed');
    }
  } catch (_e) {}

  const palInp = $('cmdPaletteInput');
  if (palInp) {
    palInp.addEventListener('input', () => {
      const val = palInp.value.trim();
      _lastPaletteQuery = val;
      _renderPaletteResults(val, val.length >= 2 ? null : []);
      clearTimeout(_fileSearchTimer);
      if (val.length >= 2) {
        _fileSearchTimer = setTimeout(async () => {
          try {
            const d = await apiGet(`/api/files/search?q=${encodeURIComponent(val)}&limit=6`);
            if (_lastPaletteQuery === val) {
              _renderPaletteResults(val, d?.results?.matches || []);
            }
          } catch (_e) {
            if (_lastPaletteQuery === val) _renderPaletteResults(val, []);
          }
        }, 210);
      }
    });
    palInp.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        closeCommandPalette();
      } else if (ev.key === 'Enter') {
        const first = $('cmdPaletteResults')?.querySelector('.cmd-item-btn');
        if (first) {
          ev.preventDefault();
          first.click();
        }
      }
    });
  }

  restoreSubTabs();
  try { localStorage.removeItem('friday_tab'); } catch (_e) {}
  let initialTab = 'live';
  const _hasTab = (t) => !!t && (!!_TAB_ALIASES[t] || !!document.querySelector('.tab-pane#tab-' + t));
  try {
    const qTab = new URLSearchParams(window.location.search).get('tab');
    const sessTab = sessionStorage.getItem('friday_tab');
    if (_hasTab(qTab)) initialTab = qTab;
    else if (_hasTab(sessTab)) initialTab = sessTab;
  } catch (_e) {}
  showTab(initialTab);
}
