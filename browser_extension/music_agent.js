/**
 * Modular Browser Music Adapter for Friday Browser Bridge (MV3 Service Worker module).
 * Supports Yandex Music, YouTube Music, SoundCloud, VK Music, and Spotify Web.
 */

const MUSIC_SERVICES = {
  yandex_music: {
    domains: ["music.yandex.ru", "music.yandex.com"],
    home: "https://music.yandex.ru/",
    searchUrl: (q) => `https://music.yandex.ru/search?text=${encodeURIComponent(q)}`,
  },
  youtube_music: {
    domains: ["music.youtube.com"],
    home: "https://music.youtube.com/",
    searchUrl: (q) => `https://music.youtube.com/search?q=${encodeURIComponent(q)}`,
  },
  soundcloud: {
    domains: ["soundcloud.com"],
    home: "https://soundcloud.com/",
    searchUrl: (q) => `https://soundcloud.com/search/sounds?q=${encodeURIComponent(q)}`,
  },
  vk_music: {
    domains: ["vk.com", "vk.ru"],
    pathHint: /\/(?:audio|music|artist|playlist)/i,
    home: "https://vk.com/audio",
    searchUrl: (q) => `https://vk.com/audio?q=${encodeURIComponent(q)}`,
  },
  spotify: {
    domains: ["open.spotify.com"],
    home: "https://open.spotify.com/",
    searchUrl: (q) => `https://open.spotify.com/search/${encodeURIComponent(q)}`,
  },
  apple_music: {
    domains: ["music.apple.com", "beta.music.apple.com"],
    home: "https://music.apple.com/",
    searchUrl: (q) => `https://music.apple.com/search?term=${encodeURIComponent(q)}`,
  },
};

function classifyMusicTabUrl(rawUrl) {
  let u;
  try {
    u = new URL(String(rawUrl || ""));
  } catch {
    return "";
  }
  const host = u.hostname.replace(/^www\./i, "").toLowerCase();
  for (const [svcId, cfg] of Object.entries(MUSIC_SERVICES)) {
    const hostMatch = cfg.domains.some((d) => host === d || host.endsWith("." + d));
    if (!hostMatch) continue;
    if (cfg.pathHint && !cfg.pathHint.test(u.pathname + u.search)) continue;
    return svcId;
  }
  return "";
}

async function listOpenMusicTabs(targetService = "") {
  const allTabs = await chrome.tabs.query({});
  const matched = [];
  for (const t of allTabs) {
    const svc = classifyMusicTabUrl(t.url);
    if (!svc) continue;
    if (targetService && svc !== targetService) continue;
    matched.push({ tab: t, service: svc });
  }
  matched.sort((a, b) => {
    const aScore = (a.tab.audible ? 4 : 0) + (a.tab.active ? 2 : 0);
    const bScore = (b.tab.audible ? 4 : 0) + (b.tab.active ? 2 : 0);
    return bScore - aScore;
  });
  return matched;
}

async function handleMusicStatus(_params) {
  const items = await listOpenMusicTabs("");
  return {
    status: "ok",
    tabs: items.map(({ tab, service }) => ({
      service,
      tab_id: tab.id,
      active: Boolean(tab.active),
      audible: Boolean(tab.audible),
      title: (tab.title || "").slice(0, 120),
      url: (tab.url || "").slice(0, 200),
    })),
  };
}

async function handleMusicControl(params) {
  const service = String(params.service || "").trim().toLowerCase();
  const action = String(params.action || "toggle").trim().toLowerCase();
  const tabIdParam = Number(params.tab_id || 0);

  let targetTab = null;
  let resolvedService = service;

  if (tabIdParam > 0) {
    try {
      const t = await chrome.tabs.get(tabIdParam);
      if (t) {
        targetTab = t;
        resolvedService = classifyMusicTabUrl(t.url) || service;
      }
    } catch {}
  }

  if (!targetTab) {
    const candidates = await listOpenMusicTabs(service);
    if (candidates.length > 0) {
      targetTab = candidates[0].tab;
      resolvedService = candidates[0].service;
    }
  }

  if (!targetTab) {
    return {
      status: "not_found",
      error: service
        ? `Вкладка ${service} не открыта в браузере.`
        : "В браузере не открыто ни одной музыкальной вкладки.",
    };
  }

  const execRes = await chrome.scripting.executeScript({
    target: { tabId: targetTab.id, frameIds: [0] },
    func: injectedMusicControl,
    args: [resolvedService, action],
  });
  const out = execRes && execRes[0] ? execRes[0].result : null;
  if (!out || out.error) {
    return {
      status: "error",
      service: resolvedService,
      tab_id: targetTab.id,
      error: (out && out.error) || "Не удалось управлять плеером во вкладке.",
    };
  }
  return {
    status: "ok",
    source: "browser_music",
    service: resolvedService,
    tab_id: targetTab.id,
    audible: Boolean(targetTab.audible),
    ...out,
  };
}

async function handleMusicPlay(params) {
  const service = String(params.service || "yandex_music").trim().toLowerCase();
  const query = String(params.query || "").trim();
  const cfg = MUSIC_SERVICES[service];
  if (!cfg) {
    return { status: "error", error: `Неизвестный музыкальный сервис: ${service}` };
  }

  const targetUrl = query ? cfg.searchUrl(query) : cfg.home;
  const existing = await listOpenMusicTabs(service);
  let tab;
  if (existing.length > 0) {
    tab = await chrome.tabs.update(existing[0].tab.id, { url: targetUrl, active: false });
  } else {
    tab = await chrome.tabs.create({ url: targetUrl, active: true });
    if (tab && tab.windowId) {
      try {
        await chrome.windows.update(tab.windowId, { focused: false });
      } catch {}
    }
  }

  if (!tab || !tab.id) {
    return { status: "error", error: `Не удалось открыть вкладку ${service}.` };
  }

  await waitForTabComplete(tab.id, 4500);

  if (!query) {
    // Open home page and start/resume playback
    await new Promise((rv) => setTimeout(rv, 600));
    const ctrlRes = await handleMusicControl({ service, action: "play", tab_id: tab.id });
    return {
      status: "ok",
      source: "browser_music",
      service,
      tab_id: tab.id,
      url: targetUrl,
      clicked: ctrlRes.status === "ok",
      title: ctrlRes.title || tab.title || "",
    };
  }

  const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));
  let clickedOut = null;
  for (let attempt = 0; attempt < 9; attempt++) {
    try {
      const execRes = await chrome.scripting.executeScript({
        target: { tabId: tab.id, frameIds: [0] },
        func: injectedMusicPlayFirst,
        args: [service, query],
      });
      const res = execRes && execRes[0] ? execRes[0].result : null;
      if (res && res.clicked) {
        clickedOut = res;
        break;
      }
    } catch {}
    await sleep(450);
  }

  if (clickedOut && clickedOut.clicked) {
    return {
      status: "ok",
      source: "browser_music",
      service,
      tab_id: tab.id,
      query,
      clicked: true,
      matched: clickedOut.matched || query,
      url: clickedOut.url || targetUrl,
    };
  }

  return {
    status: "opened_search",
    source: "browser_music",
    service,
    tab_id: tab.id,
    query,
    clicked: false,
    matched: query,
    url: targetUrl,
  };
}

// --- Injected self-contained page scripts (run inside page main world) ---

function injectedMusicControl(service, action) {
  const isVisible = (el) => {
    if (!el || typeof el.getBoundingClientRect !== "function") return false;
    const rc = el.getBoundingClientRect();
    if (rc.width < 4 || rc.height < 4) return false;
    const cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  };
  const findFirst = (sels) => {
    for (const sel of sels) {
      let list = [];
      try {
        list = Array.from(document.querySelectorAll(sel));
      } catch {
        continue;
      }
      const vis = list.find(isVisible);
      if (vis) return vis;
      if (list.length > 0) return list[0];
    }
    return null;
  };
  const clickBtn = (el) => {
    if (!el) return false;
    try { el.focus?.(); } catch {}
    try { el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    try { el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
    el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
    el.click();
    return true;
  };
  const readText = (sels) => {
    for (const sel of sels) {
      try {
        const el = document.querySelector(sel);
        const txt = (el && (el.innerText || el.textContent) ? (el.innerText || el.textContent) : "").replace(/\s+/g, " ").trim();
        if (txt) return txt;
      } catch {}
    }
    return "";
  };

  const SELECTORS = {
    yandex_music: {
      play: ['[data-test-id="PLAY_BUTTON"]', 'button[aria-label*="Воспроизв" i]', 'button[aria-label*="Слушать" i]', '.player-controls__btn_play'],
      pause: ['[data-test-id="PAUSE_BUTTON"]', 'button[aria-label*="Пауза" i]', '.player-controls__btn_pause'],
      toggle: ['[data-test-id="PAUSE_BUTTON"]', '[data-test-id="PLAY_BUTTON"]', '.player-controls__btn_play', 'button[aria-label*="Пауза" i]', 'button[aria-label*="Воспроизв" i]'],
      next: ['[data-test-id="NEXT_TRACK_BUTTON"]', 'button[aria-label*="Следующ" i]', '.player-controls__btn_next'],
      prev: ['[data-test-id="PREVIOUS_TRACK_BUTTON"]', 'button[aria-label*="Предыдущ" i]', '.player-controls__btn_prev'],
      like: ['[data-test-id="LIKE_BUTTON"]', 'button[aria-label*="Нравит" i]', '.player-controls .d-like'],
      title: ['[data-test-id="TRACK_TITLE"]', '[class*="Meta_title"]', '.track__title'],
      artist: ['[data-test-id="TRACK_ARTIST"]', '[class*="Meta_artists"]', '.track__artists'],
    },
    youtube_music: {
      play: ['ytmusic-player-bar #play-pause-button', '#play-pause-button'],
      pause: ['ytmusic-player-bar #play-pause-button', '#play-pause-button'],
      toggle: ['ytmusic-player-bar #play-pause-button', '#play-pause-button'],
      next: ['ytmusic-player-bar .next-button', '.next-button'],
      prev: ['ytmusic-player-bar .previous-button', '.previous-button'],
      like: ['ytmusic-player-bar ytmusic-like-button-renderer #button-shape-like button', 'ytmusic-like-button-renderer tp-yt-paper-icon-button.like'],
      title: ['ytmusic-player-bar .title'],
      artist: ['ytmusic-player-bar .byline a', 'ytmusic-player-bar .byline'],
    },
    soundcloud: {
      play: ['.playControls .playControl', '.playControl'],
      pause: ['.playControls .playControl', '.playControl'],
      toggle: ['.playControls .playControl', '.playControl'],
      next: ['.playControls .skipControl__next', '.skipControl__next'],
      prev: ['.playControls .skipControl__previous', '.skipControl__previous'],
      like: ['.playControls .playbackSoundBadge__like', '.playbackSoundBadge__like'],
      title: ['.playbackSoundBadge__titleLink'],
      artist: ['.playbackSoundBadge__lightLink'],
    },
    vk_music: {
      play: ['.top_audio_player_play', '.audio_page_player_play', '[data-testid="audio-player-play-pause"]'],
      pause: ['.top_audio_player_play', '.audio_page_player_play', '[data-testid="audio-player-play-pause"]'],
      toggle: ['.top_audio_player_play', '.audio_page_player_play', '[data-testid="audio-player-play-pause"]'],
      next: ['.top_audio_player_next', '.audio_page_player_next'],
      prev: ['.top_audio_player_prev', '.audio_page_player_prev'],
      like: ['.audio_page_player_add', '.top_audio_player_add'],
      title: ['.top_audio_player_title', '.audio_page_player_title'],
      artist: [],
    },
    spotify: {
      play: ['[data-testid="control-button-playpause"]'],
      pause: ['[data-testid="control-button-playpause"]'],
      toggle: ['[data-testid="control-button-playpause"]'],
      next: ['[data-testid="control-button-skip-forward"]'],
      prev: ['[data-testid="control-button-skip-back"]'],
      like: ['[data-testid="add-button"]', 'button[aria-label*="Save to Your Library" i]', 'button[aria-label*="Добавить в медиатеку" i]'],
      title: ['[data-testid="context-item-link"]'],
      artist: ['[data-testid="context-item-info-artist"]'],
    },
    apple_music: {
      play: ['button[aria-label*="Play" i]', 'button[aria-label*="Воспроизвести" i]', 'amp-playback-controls-play'],
      pause: ['button[aria-label*="Pause" i]', 'button[aria-label*="Пауза" i]', 'amp-playback-controls-play'],
      toggle: ['button[aria-label*="Play" i]', 'button[aria-label*="Pause" i]', 'button[aria-label*="Воспроизвести" i]', 'button[aria-label*="Пауза" i]'],
      next: ['button[aria-label*="Next" i]', 'button[aria-label*="Следующ" i]'],
      prev: ['button[aria-label*="Previous" i]', 'button[aria-label*="Предыдущ" i]'],
      like: ['button[aria-label*="Love" i]', 'button[aria-label*="Favorite" i]', 'button[aria-label*="Нравится" i]'],
      title: ['.web-chrome-playback-lcd__song-name-scroll-inner', '[data-testid="track-title"]'],
      artist: ['.web-chrome-playback-lcd__sub-copy-scroll-inner', '[data-testid="track-subtitle"]'],
    },
  };

  const cfg = SELECTORS[service] || SELECTORS.yandex_music;
  const mediaEl = document.querySelector("audio, video");
  let isPlaying = false;
  if (mediaEl) {
    isPlaying = !mediaEl.paused && !mediaEl.ended;
  } else {
    const pauseBtn = findFirst(cfg.pause || []);
    const aria = ((pauseBtn && (pauseBtn.getAttribute("aria-label") || pauseBtn.title)) || "").toLowerCase();
    const cls = ((pauseBtn && pauseBtn.className) || "").toString().toLowerCase();
    if (/пауза|pause|playing/.test(aria + " " + cls)) {
      isPlaying = true;
    }
  }

  let acted = false;
  if (action === "status") {
    acted = true;
  } else if (action === "play") {
    if (mediaEl && !mediaEl.paused) {
      acted = true;
    } else {
      const btn = findFirst(cfg.play || []);
      acted = clickBtn(btn);
      if (!acted && mediaEl) {
        try { mediaEl.play(); acted = true; } catch {}
      }
    }
  } else if (action === "pause") {
    if (mediaEl && mediaEl.paused) {
      acted = true;
    } else {
      const btn = findFirst(cfg.pause || []);
      acted = clickBtn(btn);
      if (!acted && mediaEl) {
        try { mediaEl.pause(); acted = true; } catch {}
      }
    }
  } else if (action === "toggle" || action === "play_pause") {
    const btn = findFirst(cfg.toggle || []);
    acted = clickBtn(btn);
    if (!acted && mediaEl) {
      if (mediaEl.paused) { try { mediaEl.play(); acted = true; } catch {} }
      else { try { mediaEl.pause(); acted = true; } catch {} }
    }
  } else if (action === "next" || action === "prev" || action === "like") {
    const btn = findFirst(cfg[action] || []);
    acted = clickBtn(btn);
  }

  if (!acted && action !== "status") {
    return { error: `Кнопка "${action}" не найдена на странице ${service}.` };
  }

  let title = readText(cfg.title || []);
  let artist = readText(cfg.artist || []);
  if (!title) {
    title = (document.title || "").replace(/\s*[—|-]\s*(Яндекс Музыка|YouTube Music|SoundCloud|VK|Spotify|Apple Music).*$/i, "").trim();
  }
  const finalPlaying = mediaEl ? !mediaEl.paused : (action === "play" ? true : action === "pause" ? false : isPlaying);

  return {
    action,
    acted,
    is_playing: finalPlaying,
    title: title.slice(0, 120),
    artist: artist.slice(0, 80),
  };
}

function injectedMusicPlayFirst(service, _query) {
  const isVisible = (el) => {
    if (!el || typeof el.getBoundingClientRect !== "function") return false;
    const rc = el.getBoundingClientRect();
    if (rc.width < 10 || rc.height < 10) return false;
    const cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  };
  const isInsidePlayerBar = (el) =>
    Boolean(el.closest && el.closest('ytmusic-player-bar, .playControls, [data-testid="now-playing-widget"], [class*="PlayerBar"]'));

  const clickTarget = (el) => {
    try { el.scrollIntoView({ behavior: "instant", block: "center" }); } catch {}
    try { el.focus?.(); } catch {}
    try { el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    try { el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
    el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
    el.click();
  };

  const RESULT_SELECTORS = {
    yandex_music: [
      'main [data-test-id="TRACK_ROW"] [data-test-id="PLAY_BUTTON"]',
      'main [data-test-id="TRACK_ROW"] button',
      '.d-track .d-track__start-column button',
      '.d-track__play',
      '[class*="Search"] [data-test-id="PLAY_BUTTON"]',
      '[class*="CommonTrack"] button',
    ],
    youtube_music: [
      'ytmusic-card-shelf-renderer ytmusic-play-button-renderer',
      'ytmusic-responsive-list-item-renderer ytmusic-play-button-renderer',
      'ytmusic-shelf-renderer ytmusic-play-button-renderer',
    ],
    soundcloud: [
      '.searchList__item .sc-button-play',
      '.soundList__item .sc-button-play',
      '.searchItem button[title*="Play" i]',
      '.searchItem .playButton',
    ],
    vk_music: [
      '.audio_row__play_btn',
      '.audio_row .audio_row__cover',
      '[data-testid="music-track-row"] button',
      '.audio_row',
    ],
    spotify: [
      '[data-testid="top-result-card"] [data-testid="play-button"]',
      '[data-testid="tracklist-row"] button[aria-label*="Play" i]',
      '[data-testid="tracklist-row"] button[aria-label*="Воспроизвести" i]',
    ],
    apple_music: [
      '[data-testid="top-results-grid"] button[aria-label*="Play" i]',
      '[data-testid="tracks-shelf"] button[aria-label*="Play" i]',
      'main button[aria-label*="Play" i]',
      'main button[aria-label*="Воспроизвести" i]',
    ],
  };

  const sels = RESULT_SELECTORS[service] || [];
  for (const sel of sels) {
    let nodes = [];
    try {
      nodes = Array.from(document.querySelectorAll(sel));
    } catch {
      continue;
    }
    const target = nodes.find((el) => isVisible(el) && !isInsidePlayerBar(el));
    if (target) {
      const row = target.closest('[data-test-id="TRACK_ROW"], ytmusic-responsive-list-item-renderer, ytmusic-card-shelf-renderer, .d-track, .audio_row, .searchList__item, [data-testid="tracklist-row"]');
      const label = (row ? (row.innerText || "").replace(/\s+/g, " ").trim().slice(0, 100) : "");
      clickTarget(target);
      return { clicked: true, matched: label, url: window.location.href };
    }
  }
  return { clicked: false };
}
