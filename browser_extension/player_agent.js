/**
 * Modular Video Player & Season/Episode Control Agent for Friday Browser Bridge (MV3 Service Worker module).
 * Handles inspect_player, control_video, and select_player_episode.
 */

async function probeTabFullscreen(tabId) {
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: () => Boolean(document.fullscreenElement),
    });
    return (res || []).some((item) => Boolean(item && item.result));
  } catch {
    return false;
  }
}

function isTrailerUrl(u) {
  return /(?:\/t(?:\?|$)|[?&]trailer=1|youtube\.com\/embed)/i.test(String(u || ""));
}

function rankVideoFrames(framesRes) {
  const list = (framesRes || []).filter((r) => r && r.result && r.result.found);
  list.sort((a, b) => {
    const ra = a.result;
    const rb = b.result;
    const aTr = isTrailerUrl(ra.frame_href) ? 1 : 0;
    const bTr = isTrailerUrl(rb.frame_href) ? 1 : 0;
    if (aTr !== bTr) return aTr - bTr;
    const aScore = (!ra.paused && ra.has_src ? 4 : 0) + (ra.has_src ? 2 : 0);
    const bScore = (!rb.paused && rb.has_src ? 4 : 0) + (rb.has_src ? 2 : 0);
    if (bScore !== aScore) return bScore - aScore;
    const areaA = (ra.rect?.width || 0) * (ra.rect?.height || 0);
    const areaB = (rb.rect?.width || 0) * (rb.rect?.height || 0);
    return areaB - areaA;
  });
  return list;
}

function pickBestPlayerState(framesRes, visibleOnly = false) {
  let best = null;
  let bestScore = -1;
  for (const r of framesRes || []) {
    const st = r && r.result;
    if (!st || !st.found) continue;
    if (isTrailerUrl(st.frame_href)) continue;
    if (visibleOnly && !st.frame_visible) continue;
    const richness =
      ((st.available_seasons?.length || 0) +
        (st.available_episodes?.length || 0) +
        (st.available_translations?.length || 0)) *
      10;
    const hasCurrent = (st.current_season > 0 ? 50 : 0) + (st.current_episode > 0 ? 50 : 0);
    const visibleBonus = st.frame_visible ? 100000 : 0;
    const areaScore = Math.min(99, Math.floor((st.frame_area || 0) / 10000));
    const score = visibleBonus + richness + hasCurrent + areaScore;
    if (!best || score > bestScore) {
      bestScore = score;
      best = { frameId: r.frameId, ...st };
    }
  }
  return best;
}

async function activateHiddenPlayerTab(tabId, preferredHost) {
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId, frameIds: [0] },
      func: (prefHost) => {
        const isTr = (u) => /(?:\/t(?:\?|$)|[?&]trailer=1|youtube\.com\/embed)/i.test(String(u || ""));
        const getHost = (u) => {
          try {
            return new URL(u).hostname.replace(/^www\./i, "").toLowerCase();
          } catch {
            return "";
          }
        };
        const cands = [];
        for (const f of document.querySelectorAll("iframe")) {
          const src = f.getAttribute("src") || f.getAttribute("data-src") || "";
          if (!src.startsWith("http") || isTr(src)) continue;
          const rc = f.getBoundingClientRect();
          const cs = window.getComputedStyle(f);
          const hidden = rc.width < 200 || rc.height < 120 || cs.display === "none" || cs.visibility === "hidden";
          if (!hidden) continue;
          const host = getHost(src);
          let score = 0;
          if (prefHost && host === prefHost) score += 100;
          if (/(?:token_movie=|alloha|stravers)/i.test(src)) score += 60;
          else if (/(?:kodik|collaps|hdvb|lumex|voidboost|cdnmovies|bazon)/i.test(src)) score += 40;
          else if (/[?&](?:season|episode)=/i.test(src) || /\/embed\//i.test(src)) score += 20;
          if (score > 0) cands.push({ f, src, score });
        }
        if (cands.length === 0) return { activated: false };
        cands.sort((a, b) => b.score - a.score);
        const picked = cands[0];
        const fr = picked.f;
        const ds = fr.getAttribute("data-src") || "";
        if ((!fr.getAttribute("src") || fr.getAttribute("src") === "about:blank") && ds.startsWith("http")) {
          fr.setAttribute("src", ds);
        }
        const panel = fr.closest('[data-tab-content], .tabs-block__content, .tab-content, .tab-pane, [class*="tab-content" i]');
        if (!panel) return { activated: false };

        let btn = null;
        let tabKey =
          panel.getAttribute("data-tab-content") ||
          panel.getAttribute("data-tab") ||
          panel.getAttribute("id") ||
          "";
        const isTrailerBtn = (b) => /трейлер|trailer/i.test((b && b.textContent) || "");
        if (tabKey) {
          const escKey = tabKey.replace(/"/g, '\\"');
          const sels = [
            `[data-tab="${escKey}"]`,
            `[data-target="${escKey}"]`,
            `[data-target="#${escKey}"]`,
            `[aria-controls="${escKey}"]`,
            `[href="#${escKey}"]`,
          ];
          for (const sel of sels) {
            const match = Array.from(document.querySelectorAll(sel)).find((b) => !isTrailerBtn(b));
            if (match) {
              btn = match;
              break;
            }
          }
        }
        if (!btn) {
          const wrap = panel.closest(".tabs-block, .tabs, #player-section, .player-tabs");
          if (wrap) {
            const panels = Array.from(wrap.querySelectorAll('[data-tab-content], .tabs-block__content, .tab-content, .tab-pane'));
            const idx = panels.indexOf(panel);
            const btns = Array.from(
              wrap.querySelectorAll('.tabs-block__select > *, .tab-btn, .tab-nav > *, .nav-tabs > *, [role="tab"]')
            ).filter((b) => !panel.contains(b));
            if (idx >= 0 && idx < btns.length && !isTrailerBtn(btns[idx])) {
              btn = btns[idx];
            }
          }
        }
        if (!btn) return { activated: false };
        btn.click();
        try {
          fr.scrollIntoView({ behavior: "instant", block: "center" });
        } catch {}
        return { activated: true, tab_key: tabKey, src: picked.src };
      },
      args: [String(preferredHost || "")],
    });
    return res && res[0] && res[0].result ? res[0].result : { activated: false };
  } catch {
    return { activated: false };
  }
}

async function scrollIframeIntoView(tabId, frameHref) {
  try {
    await chrome.scripting.executeScript({
      target: { tabId, frameIds: [0] },
      func: (href) => {
        const isTr = (u) => /(?:\/t(?:\?|$)|[?&]trailer=1|youtube\.com\/embed)/i.test(String(u || ""));
        const iframes = Array.from(document.querySelectorAll("iframe")).filter((f) => {
          const r = f.getBoundingClientRect();
          return r.width >= 200 && r.height >= 120;
        });
        let target = null;
        if (href) {
          const base = String(href).split("?")[0];
          target = iframes.find((f) => f.src && (f.src === href || (base && f.src.startsWith(base))));
        }
        if (!target && iframes.length > 0) {
          const mainPool = iframes.filter((f) => !isTr(f.src));
          const pool = mainPool.length > 0 ? mainPool : iframes;
          pool.sort((a, b) => {
            const ra = a.getBoundingClientRect();
            const rb = b.getBoundingClientRect();
            return rb.width * rb.height - ra.width * ra.height;
          });
          target = pool[0];
        }
        if (target) {
          target.scrollIntoView({ behavior: "instant", block: "center" });
          return true;
        }
        return false;
      },
      args: [frameHref || ""],
    });
    await new Promise((rv) => setTimeout(rv, 80));
  } catch {}
}

async function handleInspectPlayer(params) {
  const tab = await getActiveTab(params.tab_id);
  let season = 0;
  let episode = 0;
  let availableSeasons = [];
  let availableEpisodes = [];
  let translation = "";
  let availableTranslations = [];
  try {
    const pRes = await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true },
      func: injectedInspectPlayerState,
    });
    const bestP = pickBestPlayerState(pRes, false);
    if (bestP) {
      season = Number(bestP.current_season || 0);
      episode = Number(bestP.current_episode || 0);
      availableSeasons = bestP.available_seasons || [];
      availableEpisodes = bestP.available_episodes || [];
      translation = String(bestP.current_translation || "").trim();
      availableTranslations = Array.isArray(bestP.available_translations) ? bestP.available_translations : [];
    }
  } catch {}
  let currentTime = 0;
  let duration = 0;
  let paused = true;
  let hasVideo = false;
  let hasSrc = false;
  try {
    const vRes = await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true },
      func: injectedControlVideo,
      args: ["status", null],
    });
    const vCands = rankVideoFrames(vRes);
    if (vCands.length > 0) {
      const vst = vCands[0].result;
      hasVideo = true;
      hasSrc = Boolean(vst.has_src);
      currentTime = Number(vst.current_time || 0);
      duration = Number(vst.duration || 0);
      paused = Boolean(vst.paused);
    }
  } catch {}
  return {
    status: "ok",
    tab_id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    season,
    episode,
    available_seasons: availableSeasons,
    available_episodes: availableEpisodes,
    translation,
    available_translations: availableTranslations,
    current_time: currentTime,
    duration,
    paused,
    has_video: hasVideo,
    has_src: hasSrc,
  };
}

async function cdpRequestIframeFullscreen(sendCmd, tabId, frameHref) {
  const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));
  let frameList = [];
  try {
    await sendCmd("Page.enable");
    const treeRes = await sendCmd("Page.getFrameTree");
    const collectFrames = (node) => {
      if (!node) return;
      if (node.frame && node.frame.id) {
        frameList.push({ id: node.frame.id, url: String(node.frame.url || "") });
      }
      if (Array.isArray(node.childFrames)) {
        for (const ch of node.childFrames) collectFrames(ch);
      }
    };
    collectFrames(treeRes && treeRes.frameTree);
  } catch {
    return null;
  }
  if (frameList.length === 0) return null;

  const baseHref = frameHref ? String(frameHref).split("?")[0] : "";
  const playerRe = /(stravers|alloha|kodik|voidboost|collaps|ashdi|hdvb|player|embed)/i;
  const scored = frameList.map((f, idx) => {
    let score = idx === 0 ? 0 : 10;
    if (frameHref && f.url === frameHref) score = 100;
    else if (baseHref && f.url && f.url.startsWith(baseHref)) score = 80;
    else if (f.url && playerRe.test(f.url)) score = 50;
    else if (f.url && f.url.startsWith("http")) score = 20;
    return { f, score };
  });
  scored.sort((a, b) => b.score - a.score);

  const fsExpr = `(async () => {
    function qAll(root, sel) {
      const out = [];
      try { out.push(...root.querySelectorAll(sel)); } catch {}
      try {
        for (const el of root.querySelectorAll("*")) {
          if (el.shadowRoot) out.push(...qAll(el.shadowRoot, sel));
        }
      } catch {}
      return out;
    }
    const vids = qAll(document, "video").filter((v) => {
      const r = v.getBoundingClientRect();
      return r.width >= 120 && r.height >= 80;
    });
    vids.sort((a, b) => {
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      return rb.width * rb.height - ra.width * ra.height;
    });
    const v = vids[0] || qAll(document, "video")[0] || null;
    if (!v) return false;
    const waitMs = (ms) => new Promise((rv) => setTimeout(rv, ms));
    try {
      const vr = v.getBoundingClientRect();
      v.dispatchEvent(new MouseEvent("mousemove", { bubbles: true, clientX: vr.left + vr.width / 2, clientY: vr.top + vr.height / 2 }));
      await waitMs(80);
    } catch {}
    const nativeBtns = [
      ...qAll(document, ".ytp-fullscreen-button, [data-allplay='fullscreen'], [data-plyr='fullscreen'], .vjs-fullscreen-control, .jw-icon-fullscreen"),
      ...qAll(document, "button, [role='button'], div, pjsdiv"),
    ];
    const seenBtns = new Set();
    for (const btn of nativeBtns) {
      if (!btn || seenBtns.has(btn)) continue;
      seenBtns.add(btn);
      const r = btn.getBoundingClientRect();
      if (r.width < 10 || r.height < 10 || r.width > 120 || r.height > 80) continue;
      const m = ((btn.getAttribute("aria-label") || "") + " " + (btn.getAttribute("title") || "") + " " + (btn.className || "") + " " + (btn.id || "")).toLowerCase();
      if (/(fullscreen|full-screen|полный экран|весь экран|на весь экран)/.test(m) && !/exit|выход|свернуть/.test(m)) {
        try {
          btn.click();
          await waitMs(120);
          if (document.fullscreenElement) return true;
        } catch {}
      }
    }
    const wrap = v.closest(".html5-video-player, .player, .video-player, .plyr, .video-js, .jwplayer, [class*='player']");
    const rootFallback = window !== window.top ? document.documentElement : null;
    for (const el of [wrap, rootFallback, v]) {
      if (el && typeof el.requestFullscreen === "function") {
        try { await el.requestFullscreen(); return true; } catch {}
      }
    }
    if (typeof v.webkitEnterFullscreen === "function") {
      try { v.webkitEnterFullscreen(); return true; } catch {}
    }
    return false;
  })()`;

  for (const item of scored.slice(0, 6)) {
    try {
      const iso = await sendCmd("Page.createIsolatedWorld", {
        frameId: item.f.id,
        worldName: "friday_fs",
      });
      const ctxId = iso && iso.executionContextId;
      if (!ctxId) continue;
      await sendCmd("Runtime.evaluate", {
        contextId: ctxId,
        expression: fsExpr,
        userGesture: true,
        awaitPromise: true,
        returnByValue: true,
      });
      await sleep(140);
      if (await probeTabFullscreen(tabId)) {
        return "cdp_user_gesture";
      }
    } catch {}
  }
  return null;
}

async function handleControlVideo(params) {
  const tab = await getActiveTab(params.tab_id);
  const action = String(params.action || "toggle").toLowerCase();
  const rawSeconds = params.seconds;
  const parsedSeconds = rawSeconds !== undefined && rawSeconds !== null && rawSeconds !== "" ? Number(rawSeconds) : null;
  const seconds = typeof parsedSeconds === "number" && Number.isFinite(parsedSeconds) ? parsedSeconds : null;
  const preferredMethod = String(params.preferred_method || "").toLowerCase();

  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedControlVideo,
    args: [action, seconds],
  });

  const anyFullscreen = (results || []).some((item) => item && item.result && item.result.frame_fullscreen);
  const ranked = rankVideoFrames(results);

  if (action === "quality") {
    const qHit = (results || []).find((item) => item && item.result && item.result.quality_set);
    if (qHit) {
      return {
        status: "ok",
        action: "quality",
        tab_id: tab.id,
        frame_id: qHit.frameId,
        quality: Number(qHit.result.quality || 0),
        available_qualities: Array.isArray(qHit.result.available_qualities) ? qHit.result.available_qualities : [],
      };
    }
    const qProbe = (ranked.length > 0 ? ranked[0] : (results || []).find((item) => item && item.result && item.result.found)) || null;
    const availQ = qProbe && Array.isArray(qProbe.result?.available_qualities) ? qProbe.result.available_qualities : [];
    return {
      status: "not_found",
      action: "quality",
      tab_id: tab.id,
      available_qualities: availQ,
      message: availQ.length
        ? `Не удалось переключить качество (доступны: ${availQ.join(", ")}).`
        : "Не удалось найти переключатель качества в этом плеере.",
    };
  }

  if (ranked.length > 0) {
    const bestR = ranked[0];
    const res = {
      status: "ok",
      tab_id: tab.id,
      frame_id: bestR.frameId,
      ...bestR.result,
      was_fullscreen: Boolean(bestR.result.was_fullscreen || anyFullscreen),
      fullscreen: Boolean(
        bestR.result.fullscreen ||
          (action !== "fullscreen" && action !== "exit_fullscreen" && anyFullscreen) ||
          (action === "fullscreen" && anyFullscreen)
      ),
      verified_playing: Boolean(!bestR.result.paused && (bestR.result.has_src || Number(bestR.result.ready_state || 0) >= 2)),
    };

    if (res.needs_physical_click) {
      if (bestR.frameId !== 0) {
        await scrollIframeIntoView(tab.id, res.frame_href);
      }
      const coords = await computeScreenCoords(tab.id, bestR.frameId, res.rect, res.frame_href);
      res.screen_coords = coords;
      const btnCoords = res.btn_rect
        ? await computeScreenCoords(tab.id, bestR.frameId, res.btn_rect, res.frame_href)
        : null;
      if (btnCoords) {
        res.btn_coords = btnCoords;
      }
      const playBtnCoords = res.play_btn_rect
        ? await computeScreenCoords(tab.id, bestR.frameId, res.play_btn_rect, res.frame_href)
        : null;
      if (playBtnCoords) {
        res.play_btn_coords = playBtnCoords;
      }

      if (chrome.debugger && (action === "fullscreen" || (coords && (action === "play" || action === "toggle" || action === "unmute")))) {
        const cdpDone = await withDebugger(tab.id, async (sendCmd) => {
          const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));
          if (action === "unmute") {
            if (!btnCoords || !coords) return null;
            await sendCmd("Input.dispatchMouseEvent", { type: "mouseMoved", x: coords.vpX, y: coords.vpY });
            await sleep(90);
            await cdpTrustedClick(sendCmd, btnCoords.vpX, btnCoords.vpY, 1);
            await sleep(160);
            try {
              await chrome.scripting.executeScript({
                target: { tabId: tab.id, frameIds: [bestR.frameId] },
                func: () => {
                  const v = document.querySelector("video");
                  if (!v) return;
                  if (v.muted) v.muted = false;
                  if (typeof v.volume === "number" && v.volume < 0.05) v.volume = 1.0;
                  if (v.paused) v.play().catch(() => {});
                },
              });
            } catch {}
            try {
              const uRes = await chrome.scripting.executeScript({
                target: { tabId: tab.id, frameIds: [bestR.frameId] },
                func: injectedControlVideo,
                args: ["status", null],
              });
              const uSt = uRes && uRes[0] ? uRes[0].result : null;
              return { method: "cdp_unmute_button", state: uSt };
            } catch {
              return { method: "cdp_unmute_button", state: null };
            }
          }
          if (action === "fullscreen") {
            const order = ["button", "double_click", "key_f", "user_gesture"];
            if (preferredMethod && order.includes(preferredMethod)) {
              order.splice(order.indexOf(preferredMethod), 1);
              order.unshift(preferredMethod);
            }
            for (const m of order) {
              if (m === "user_gesture") {
                const ug = await cdpRequestIframeFullscreen(sendCmd, tab.id, res.frame_href || "");
                if (ug) return ug;
              } else if (m === "button") {
                if (!coords) continue;
                await sendCmd("Input.dispatchMouseEvent", { type: "mouseMoved", x: coords.vpX, y: coords.vpY });
                await sleep(160);
                let liveBtn = btnCoords;
                if (!liveBtn) {
                  try {
                    const bRes = await chrome.scripting.executeScript({
                      target: { tabId: tab.id, frameIds: [bestR.frameId] },
                      func: () => {
                        const qAll = (r, sel) => {
                          const out = [];
                          try { out.push(...r.querySelectorAll(sel)); } catch {}
                          for (const e of (r.querySelectorAll ? r.querySelectorAll("*") : [])) {
                            if (e.shadowRoot) out.push(...qAll(e.shadowRoot, sel));
                          }
                          return out;
                        };
                        for (const el of qAll(document, "[data-allplay='fullscreen'], [data-plyr='fullscreen'], [class*='fullscreen' i], button, [role='button'], div, span, pjsdiv")) {
                          const rc = el.getBoundingClientRect();
                          if (rc.width < 12 || rc.height < 12 || rc.width > 120 || rc.height > 80) continue;
                          const cs = window.getComputedStyle(el);
                          if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") continue;
                          const meta = `${el.getAttribute("data-allplay") || ""} ${el.getAttribute("data-plyr") || ""} ${el.getAttribute("aria-label") || ""} ${el.getAttribute("title") || ""} ${el.className || ""} ${el.id || ""}`.toLowerCase();
                          if (/(fullscreen|full-screen|полный экран|весь экран|на весь экран)/.test(meta) && !/exit|выход/.test(meta)) {
                            return { left: rc.left, top: rc.top, width: rc.width, height: rc.height };
                          }
                        }
                        return null;
                      },
                    });
                    const foundRect = bRes && bRes[0] ? bRes[0].result : null;
                    if (foundRect) liveBtn = await computeScreenCoords(tab.id, bestR.frameId, foundRect, res.frame_href);
                  } catch {}
                }
                if (!liveBtn) continue;
                await cdpTrustedClick(sendCmd, liveBtn.vpX, liveBtn.vpY, 1);
                await sleep(220);
                if (await probeTabFullscreen(tab.id)) return "cdp_fullscreen_button";
              } else if (m === "key_f") {
                if (!coords) continue;
                await cdpTrustedClick(sendCmd, coords.vpX, coords.vpY, 1);
                await sleep(80);
                await cdpTrustedKey(sendCmd, "f");
                await sleep(220);
                if (await probeTabFullscreen(tab.id)) return "cdp_key_f";
              } else {
                if (!coords) continue;
                await cdpTrustedClick(sendCmd, coords.vpX, coords.vpY, 2);
                await sleep(220);
                if (await probeTabFullscreen(tab.id)) return "cdp_double_click";
              }
            }
            return null;
          }

          const firstTarget = playBtnCoords || coords;
          await cdpTrustedClick(sendCmd, firstTarget.vpX, firstTarget.vpY, 1);
          let methodName = playBtnCoords ? "cdp_play_overlay" : "cdp_play_click";
          for (let poll = 0; poll < 5; poll++) {
            await sleep(320);
            let pst = null;
            try {
              const pRes = await chrome.scripting.executeScript({
                target: { tabId: tab.id, frameIds: [bestR.frameId] },
                func: injectedControlVideo,
                args: ["status", null],
              });
              pst = pRes && pRes[0] ? pRes[0].result : null;
            } catch {}
            if (pst && pst.found && !pst.paused && (pst.has_src || Number(pst.ready_state || 0) >= 2)) {
              return { method: methodName, state: pst };
            }
            if (poll === 1 && pst && pst.paused && Number(pst.ready_state || 0) < 2) {
              await cdpTrustedClick(sendCmd, coords.vpX, coords.vpY, 1);
              methodName = "cdp_play_retry";
            }
          }
          let lastSt = null;
          try {
            const pRes = await chrome.scripting.executeScript({
              target: { tabId: tab.id, frameIds: [bestR.frameId] },
              func: injectedControlVideo,
              args: ["status", null],
            });
            lastSt = pRes && pRes[0] ? pRes[0].result : null;
          } catch {}
          return { method: methodName, state: lastSt };
        });

        if (cdpDone) {
          res.needs_physical_click = false;
          if (action === "fullscreen") {
            res.fullscreen = true;
            res.frame_fullscreen = true;
            res.fullscreen_triggered = cdpDone;
          } else {
            const stObj = typeof cdpDone === "object" ? cdpDone.state : null;
            res.play_triggered = typeof cdpDone === "object" ? cdpDone.method : cdpDone;
            if (stObj && stObj.found) {
              res.paused = Boolean(stObj.paused);
              res.muted = Boolean(stObj.muted);
              res.volume = typeof stObj.volume === "number" ? stObj.volume : 1;
              res.current_time = stObj.current_time;
              res.duration = stObj.duration;
              res.has_src = Boolean(stObj.has_src);
              res.ready_state = Number(stObj.ready_state || 0);
              res.verified_playing = Boolean(!res.paused && (res.has_src || res.ready_state >= 2));
            }
          }
        }
      }
    }
    return res;
  }

  // Fallback: player is an iframe without a loaded <video> yet; scroll largest non-trailer iframe into view and wake it
  if (action === "fullscreen" || action === "play" || action === "toggle") {
    await scrollIframeIntoView(tab.id, "");
    const coords = await computeScreenCoords(tab.id, -1, null, "");
    if (coords && chrome.debugger) {
      await withDebugger(tab.id, async (sendCmd) => {
        await cdpTrustedClick(sendCmd, coords.vpX, coords.vpY, action === "fullscreen" ? 2 : 1);
        return true;
      });
      await new Promise((rv) => setTimeout(rv, 500));
      try {
        const probeRes = await chrome.scripting.executeScript({
          target: { tabId: tab.id, allFrames: true },
          func: injectedControlVideo,
          args: ["status", null],
        });
        const probeRanked = rankVideoFrames(probeRes);
        if (probeRanked.length > 0) {
          if (action === "fullscreen" && !params._woke && !probeRanked[0].result.fullscreen) {
            return await handleControlVideo({ ...params, _woke: true });
          }
          const p0 = probeRanked[0];
          return {
            status: "ok",
            tab_id: tab.id,
            frame_id: p0.frameId,
            ...p0.result,
            play_triggered: "cdp_iframe_wake",
            verified_playing: Boolean(!p0.result.paused && (p0.result.has_src || Number(p0.result.ready_state || 0) >= 2)),
          };
        }
      } catch {}
    }
    if (coords) {
      return {
        status: "iframe_fallback",
        tab_id: tab.id,
        needs_physical_click: true,
        screen_coords: coords,
        message: "Видео-тег ещё не активен, возвращены координаты области видеоплеера.",
      };
    }
  }

  return { status: "no_video", tab_id: tab.id, message: "На этой странице не найдено активное видео." };
}

function matchesTranslationFuzzy(requested, candidate) {
  const clean = (s) =>
    String(s || "")
      .toLowerCase()
      .replace(/[«»"'().,!?:;]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  const req = clean(requested);
  const cand = clean(candidate);
  if (!req || !cand) return false;
  const reqCompact = req.replace(/[\s_-]+/g, "");
  const candCompact = cand.replace(/[\s_-]+/g, "");
  if (
    cand === req ||
    cand.includes(req) ||
    req.includes(cand) ||
    (reqCompact.length >= 3 && (candCompact.includes(reqCompact) || reqCompact.includes(candCompact)))
  ) {
    return true;
  }
  const groups = [
    ["lostfilm", "lost film", "лостфилм", "лост фильм", "лост"],
    ["alexfilm", "alex film", "алексфилм", "алекс фильм", "алекс"],
    ["jaskier", "жаскьер", "яскер", "джейскер", "джаскер"],
    ["кубик", "кубик в кубе", "kubik"],
    ["amedia", "амедиа", "амедия"],
    ["дубляж", "дублирован", "полный дубляж", "dub", "пифагор", "мостфильм"],
    ["субтитры", "сабы", "sub", "subs", "оригинал с субтитрами"],
    ["оригинал", "orig", "original", "english", "английск"],
    ["украин", "ukrainian", "укр"],
    ["fox", "фокс"],
    ["newstudio", "new studio", "ньюстудио", "нью студио"],
    ["hdrezka", "hd rezka", "резка", "rezka"],
    ["coldfilm", "cold film", "колдфилм", "колд фильм"],
    ["rhs", "red head sound", "redheadsound", "ред хед саунд", "редхед"],
  ];
  for (const grp of groups) {
    const reqHit = grp.some((g) => req.includes(g) || reqCompact.includes(g.replace(/[\s_-]+/g, "")));
    const candHit = grp.some((g) => cand.includes(g) || candCompact.includes(g.replace(/[\s_-]+/g, "")));
    if (reqHit && candHit) {
      return true;
    }
  }
  return false;
}

async function handleSelectPlayerEpisode(params) {
  const tab = await getActiveTab(params.tab_id);
  const season = Number(params.season || 0);
  const episode = Number(params.episode || 0);
  const relative = Number(params.relative || 0);
  const translation = String(params.translation || "").trim();
  const wantAutoplay = params.autoplay !== false;
  const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));

  const inspectAll = async (visibleOnly = false) => {
    try {
      const res = await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: injectedInspectPlayerState,
      });
      return pickBestPlayerState(res, visibleOnly);
    } catch {
      return null;
    }
  };

  let tabActivated = false;
  let stVis = await inspectAll(true);
  let stAny = stVis || (await inspectAll(false));
  if (!stAny) {
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id, frameIds: [0] },
        func: () => {
          const el = document.querySelector('video, iframe[src*="http"], iframe[data-src*="http"], #player, .player, [class*="player" i]');
          if (el) {
            try { el.scrollIntoView({ behavior: "instant", block: "center" }); } catch {}
          }
          document.querySelectorAll("iframe[data-src]").forEach((f) => {
            const ds = f.getAttribute("data-src") || "";
            if ((!f.getAttribute("src") || f.getAttribute("src") === "about:blank") && ds.startsWith("http")) {
              f.setAttribute("src", ds);
            }
          });
        },
      });
    } catch {}
    for (let w0 = 0; w0 < 3 && !stAny; w0++) {
      await sleep(400);
      stVis = await inspectAll(true);
      stAny = stVis || (await inspectAll(false));
    }
  }
  if (!stVis) {
    const act = await activateHiddenPlayerTab(tab.id, (stAny && stAny.player_host) || "");
    if (act && act.activated) {
      for (let w1 = 0; w1 < 4 && !stVis; w1++) {
        await sleep(w1 === 0 ? 450 : 250);
        stVis = await inspectAll(true);
      }
      if (!stAny) stAny = stVis || (await inspectAll(false));
      tabActivated = Boolean(stVis);
    }
  }
  const st0 = stVis || stAny;
  const curSeason = st0 ? Number(st0.current_season || 0) : 0;
  const curEpisode = st0 ? Number(st0.current_episode || 0) : 0;
  const curTranslation = st0 ? String(st0.current_translation || "").trim() : "";
  const availSeasons = st0 && Array.isArray(st0.available_seasons) ? st0.available_seasons : [];
  const availTranslations = st0 && Array.isArray(st0.available_translations) ? st0.available_translations : [];

  if (season > 0 && availSeasons.length > 0 && !availSeasons.includes(season)) {
    return {
      status: "not_available",
      tab_id: tab.id,
      requested_season: season,
      available_seasons: availSeasons,
      reason: `На этом сайте ${season}-й сезон недоступен (доступны сезоны: ${availSeasons.join(", ")}).`,
    };
  }

  if (translation && availTranslations.length > 0 && !availTranslations.some((c) => matchesTranslationFuzzy(translation, c))) {
    return {
      status: "not_available",
      tab_id: tab.id,
      requested_translation: translation,
      available_translations: availTranslations,
      reason: `Озвучка «${translation}» не найдена. Доступны: ${availTranslations.slice(0, 8).join(", ")}.`,
    };
  }

  let targetEpisode = episode;
  if (targetEpisode <= 0 && relative !== 0 && curEpisode > 0) {
    targetEpisode = Math.max(1, curEpisode + relative);
  }
  const effectiveSeason = season > 0 ? season : curSeason;
  const effectiveEpisode = targetEpisode > 0 ? targetEpisode : (season > 0 ? 1 : curEpisode);

  if (
    st0 &&
    st0.frame_visible &&
    (season > 0 || targetEpisode > 0 || translation) &&
    (season <= 0 || curSeason === season) &&
    (targetEpisode <= 0 || curEpisode === targetEpisode) &&
    (!translation || matchesTranslationFuzzy(translation, curTranslation))
  ) {
    return {
      status: "ok",
      tab_id: tab.id,
      frame_id: st0.frameId,
      player_host: st0.player_host || "",
      tab_activated: tabActivated,
      method: "already_selected",
      verified: true,
      verified_season: curSeason,
      verified_episode: curEpisode,
      verified_translation: curTranslation,
    };
  }

  // Resolve Alloha numeric translation ID (requested dubbing OR preserve current dubbing across episode switches)
  let allohaTransId = "";
  let curAllohaTransId = "";
  const transMap =
    st0 && st0.available_translation_map && typeof st0.available_translation_map === "object"
      ? st0.available_translation_map
      : null;
  if (transMap) {
    if (translation) {
      for (const [lbl, tid] of Object.entries(transMap)) {
        if (tid && matchesTranslationFuzzy(translation, lbl)) {
          allohaTransId = String(tid);
          break;
        }
      }
    } else if (curTranslation) {
      for (const [lbl, tid] of Object.entries(transMap)) {
        if (tid && matchesTranslationFuzzy(curTranslation, lbl)) {
          curAllohaTransId = String(tid);
          break;
        }
      }
    }
  }

  // Pass 1 (Dynamic player_host + Alloha/Kodik/HDVB atomic URL-param switch): clear iframe localStorage so saveTime:1 does not snap back!
  const knownHost =
    st0 && st0.player_host && (st0.engine === "alloha" || st0.engine === "select" || !st0.engine)
      ? st0.player_host
      : "";
  if ((effectiveSeason > 0 || effectiveEpisode > 0 || allohaTransId) && (!translation || Boolean(allohaTransId))) {
    const hasPlayerFrame = await chrome.scripting.executeScript({
      target: { tabId: tab.id, frameIds: [0] },
      func: (prefHost) => {
        const isTr = (u) => /(?:\/t(?:\?|$)|[?&]trailer=1|youtube\.com\/embed)/i.test(String(u || ""));
        const getHost = (u) => {
          try {
            return new URL(u).hostname.replace(/^www\./i, "").toLowerCase();
          } catch {
            return "";
          }
        };
        return Array.from(document.querySelectorAll("iframe")).some((f) => {
          const rc = f.getBoundingClientRect();
          const cs = window.getComputedStyle(f);
          const src = f.src || f.getAttribute("data-src") || "";
          const inPlayerBox = Boolean(f.closest('#player, .player, [class*="player" i]'));
          const host = getHost(src);
          return (
            rc.width >= 240 &&
            rc.height >= 160 &&
            cs.display !== "none" &&
            cs.visibility !== "hidden" &&
            src.startsWith("http") &&
            !isTr(src) &&
            ((prefHost && host === prefHost) ||
              /(?:token_movie=|alloha|stravers|kodik|collaps|hdvb|lumex|voidboost)/i.test(src) ||
              /[?&](?:season|episode)=/i.test(src) ||
              (inPlayerBox && /\/embed\//i.test(src)))
          );
        });
      },
      args: [knownHost],
    });
    if (hasPlayerFrame && hasPlayerFrame[0] && hasPlayerFrame[0].result) {
      try {
        await chrome.scripting.executeScript({
          target: { tabId: tab.id, allFrames: true },
          func: (prefHost) => {
            try {
              const curHost = String(window.location.hostname || "").replace(/^www\./i, "").toLowerCase();
              const isPlayerFrame =
                (prefHost && curHost === prefHost) ||
                /(?:alloha|stravers)/i.test(curHost) ||
                Boolean(document.querySelector('.select[data-select*="season"], .select[data-select*="episode"]'));
              if (!isPlayerFrame || window.self === window.top) return false;
              try {
                const ls = window.localStorage;
                if (ls) {
                  const keep = {};
                  for (let i = 0; i < ls.length; i++) {
                    const k = ls.key(i);
                    if (k && /(?:allplay|quality|plyr|volume|muted|speed|caption|subtitle|lang)/i.test(k)) {
                      let val = ls.getItem(k);
                      if (/^(?:allplay|plyr)$/i.test(k) && val) {
                        try {
                          const obj = JSON.parse(val);
                          if (obj && typeof obj === "object") {
                            obj.muted = false;
                            if (typeof obj.volume === "number" && obj.volume < 0.05) obj.volume = 1;
                            val = JSON.stringify(obj);
                          }
                        } catch {}
                      }
                      keep[k] = val;
                    }
                  }
                  ls.clear();
                  for (const [k, v] of Object.entries(keep)) {
                    if (v !== null && v !== undefined) ls.setItem(k, String(v));
                  }
                }
              } catch {}
              try { window.sessionStorage?.clear(); } catch {}
              return true;
            } catch {
              return false;
            }
          },
          args: [knownHost],
        });
      } catch {}

      const urlRes = await chrome.scripting.executeScript({
        target: { tabId: tab.id, frameIds: [0] },
        func: (sNum, epNum, transId, curTransId, autoPlay, prefHost) => {
          const isTr = (u) => /(?:\/t(?:\?|$)|[?&]trailer=1|youtube\.com\/embed)/i.test(String(u || ""));
          const getHost = (u) => {
            try {
              return new URL(u).hostname.replace(/^www\./i, "").toLowerCase();
            } catch {
              return "";
            }
          };
          const iframes = Array.from(document.querySelectorAll("iframe")).filter((f) => {
            const rc = f.getBoundingClientRect();
            const cs = window.getComputedStyle(f);
            const src = f.src || f.getAttribute("data-src") || "";
            return (
              rc.width >= 240 &&
              rc.height >= 160 &&
              cs.display !== "none" &&
              cs.visibility !== "hidden" &&
              src.startsWith("http") &&
              !isTr(src)
            );
          });
          const players = iframes.filter((f) => {
            const src = f.src || f.getAttribute("data-src") || "";
            const inPlayerBox = Boolean(f.closest('#player, .player, [class*="player" i]'));
            const host = getHost(src);
            return (
              (prefHost && host === prefHost) ||
              /(?:token_movie=|alloha|stravers|kodik|collaps|hdvb|lumex|voidboost)/i.test(src) ||
              /[?&](?:season|episode)=/i.test(src) ||
              (inPlayerBox && /\/embed\//i.test(src))
            );
          });
          if (players.length === 0) return { switched: false };
          players.sort((a, b) => {
            const aPref = prefHost && getHost(a.src || "") === prefHost ? 1 : 0;
            const bPref = prefHost && getHost(b.src || "") === prefHost ? 1 : 0;
            if (bPref !== aPref) return bPref - aPref;
            const ra = a.getBoundingClientRect();
            const rb = b.getBoundingClientRect();
            return rb.width * rb.height - ra.width * ra.height;
          });
          const fr = players[0];
          try {
            const curSrc = fr.src || fr.getAttribute("data-src") || "";
            const u = new URL(curSrc);
            if (sNum > 0) u.searchParams.set("season", String(sNum));
            if (epNum > 0) u.searchParams.set("episode", String(epNum));
            if (transId) u.searchParams.set("translation", String(transId));
            else if (curTransId && !u.searchParams.has("translation")) u.searchParams.set("translation", String(curTransId));
            if (autoPlay) u.searchParams.set("autoplay", "1");
            if (u.toString() === curSrc) {
              u.searchParams.set("_r", String(Date.now() % 100000));
            }
            const nextUrl = u.toString();
            const host = u.hostname.replace(/^www\./i, "").toLowerCase();
            fr.src = nextUrl;
            return { switched: true, reloaded: true, src: nextUrl, player_host: host };
          } catch {
            return { switched: false };
          }
        },
        args: [effectiveSeason, effectiveEpisode, allohaTransId, curAllohaTransId, wantAutoplay, knownHost],
      });

      const uOut = urlRes && urlRes[0] ? urlRes[0].result : null;
      if (uOut && uOut.switched) {
        let lastState = null;
        for (let attempt = 0; attempt < 20; attempt++) {
          await sleep(attempt === 0 ? 450 : 250);
          lastState = await inspectAll(true);
          if (!lastState) continue;
          const sOk = effectiveSeason <= 0 || lastState.current_season === effectiveSeason;
          const eOk = effectiveEpisode <= 0 || lastState.current_episode === effectiveEpisode;
          const tOk = !translation || !lastState.current_translation || matchesTranslationFuzzy(translation, lastState.current_translation);
          if (sOk && eOk && tOk) {
            await sleep(500);
            const stableState = await inspectAll(true);
            const stillS = !stableState || effectiveSeason <= 0 || stableState.current_season === effectiveSeason;
            const stillE = !stableState || effectiveEpisode <= 0 || stableState.current_episode === effectiveEpisode;
            const stillT = !stableState || !translation || !stableState.current_translation || matchesTranslationFuzzy(translation, stableState.current_translation);
            if (stillS && stillE && stillT) {
              const stFinal = stableState || lastState;
              return {
                status: "ok",
                tab_id: tab.id,
                frame_id: stFinal.frameId,
                player_host: uOut.player_host || stFinal.player_host || "",
                tab_activated: tabActivated,
                method: "iframe_url_params",
                season: effectiveSeason,
                episode: effectiveEpisode,
                verified_season: stFinal.current_season,
                verified_episode: stFinal.current_episode,
                verified_translation: stFinal.current_translation || "",
                verified: true,
              };
            }
            break;
          }
          if (
            effectiveSeason > 0 &&
            lastState.available_seasons?.length > 0 &&
            !lastState.available_seasons.includes(effectiveSeason)
          ) {
            return {
              status: "not_available",
              tab_id: tab.id,
              requested_season: effectiveSeason,
              available_seasons: lastState.available_seasons,
              reason: `На этом сайте ${effectiveSeason}-й сезон недоступен (доступны: ${lastState.available_seasons.join(", ")}).`,
            };
          }
          if (
            sOk &&
            effectiveEpisode > 0 &&
            lastState.available_episodes?.length > 0 &&
            !lastState.available_episodes.includes(effectiveEpisode)
          ) {
            return {
              status: "not_available",
              tab_id: tab.id,
              requested_season: effectiveSeason,
              requested_episode: effectiveEpisode,
              available_episodes: lastState.available_episodes,
              reason: `В ${effectiveSeason || "этом"} сезоне ${effectiveEpisode}-я серия недоступна (доступно до ${Math.max(...lastState.available_episodes)}).`,
            };
          }
        }
      }
    }
  }

  // Pass 2 (DOM switching fallback for HDRezka / Kodik / <select> or when Pass 1 didn't settle)
  const domRes = await (async () => {
    const pickPass2Hit = (results) => {
      for (const r of results || []) {
        const res = r && r.result;
        if (res && res.found) {
          return { frameId: r.frameId, ...res };
        }
      }
      return null;
    };
    const runPass2Exec = async (sArg, eArg, relArg, trArg) => {
      if (st0 && st0.frame_visible && typeof st0.frameId === "number") {
        try {
          const directRes = await chrome.scripting.executeScript({
            target: { tabId: tab.id, frameIds: [st0.frameId] },
            func: injectedSelectEpisode,
            args: [sArg, eArg, relArg, trArg],
          });
          const hit = pickPass2Hit(directRes);
          if (hit) return hit;
        } catch {}
      }
      const results = await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: injectedSelectEpisode,
        args: [sArg, eArg, relArg, trArg],
      });
      return pickPass2Hit(results);
    };

    const eReq = targetEpisode || episode;
    let matchedPass2 = null;

    if (season > 0 && (eReq > 0 || relative !== 0)) {
      // Step 2A: Switch season (+ translation) first and wait for player to rebuild episode list
      let sRes = await runPass2Exec(season, 0, 0, translation);
      if (!sRes) return null;
      let stMid = null;
      for (let w = 0; w < 5; w++) {
        await sleep(350);
        stMid = await inspectAll(true);
        if (stMid && Number(stMid.current_season || 0) === season) {
          break;
        }
      }
      if (stMid && Number(stMid.current_season || 0) > 0 && Number(stMid.current_season || 0) !== season) {
        sRes = (await runPass2Exec(season, 0, 0, "")) || sRes;
        for (let w = 0; w < 4; w++) {
          await sleep(350);
          stMid = await inspectAll(true);
          if (stMid && Number(stMid.current_season || 0) === season) {
            break;
          }
        }
      }
      await sleep(350);
      // Step 2B: Now select episode in the refreshed season DOM (with 1 retry if list just reset to ep 1)
      let eRes = await runPass2Exec(0, eReq, relative, "");
      if (eReq > 0) {
        await sleep(350);
        const stCheck = await inspectAll(true);
        const curECheck = Number(stCheck?.current_episode || 0);
        if (curECheck > 0 && curECheck !== eReq) {
          await sleep(450);
          eRes = (await runPass2Exec(0, eReq, relative, "")) || eRes;
        }
      }
      matchedPass2 = eRes
        ? {
            ...eRes,
            season_ok: sRes.season_ok && (!stMid || Number(stMid.current_season || 0) === 0 || Number(stMid.current_season || 0) === season),
            translation_ok: sRes.translation_ok,
            verified_season: (stMid && Number(stMid.current_season || 0) > 0 ? Number(stMid.current_season) : sRes.verified_season) || 0,
            verified_translation: sRes.verified_translation || translation,
          }
        : sRes;
    } else {
      matchedPass2 = await runPass2Exec(season, eReq, relative, translation);
    }
    if (!matchedPass2) return null;

    let stAfter = null;
    for (let w = 0; w < 4; w++) {
      await sleep(w === 0 ? 450 : 350);
      stAfter = await inspectAll(true);
      if (!stAfter) continue;
      const curS = Number(stAfter.current_season || 0);
      const curE = Number(stAfter.current_episode || 0);
      const sReady = season <= 0 || curS === 0 || curS === season;
      const eReady = eReq <= 0 || curE === 0 || curE === eReq;
      if (sReady && eReady) break;
    }
    const sAfter = stAfter ? Number(stAfter.current_season || 0) : Number(matchedPass2.verified_season || 0);
    const eAfter = stAfter ? Number(stAfter.current_episode || 0) : Number(matchedPass2.verified_episode || 0);
    const tAfter = stAfter ? String(stAfter.current_translation || "").trim() : String(matchedPass2.verified_translation || "").trim();

    const sOk =
      matchedPass2.season_ok !== false &&
      (season <= 0 ||
        (sAfter > 0
          ? sAfter === season
          : matchedPass2.season_ok === true && Number(matchedPass2.verified_season || 0) === season));
    const eOk =
      matchedPass2.episode_ok !== false &&
      (eReq <= 0 ||
        (eAfter > 0
          ? eAfter === eReq
          : matchedPass2.episode_ok === true && Number(matchedPass2.verified_episode || 0) === eReq));
    const tOk =
      matchedPass2.translation_ok !== false &&
      (!translation || !tAfter || matchesTranslationFuzzy(translation, tAfter));

    if (!sOk || !eOk || !tOk) {
      const descParts = [];
      if (season > 0 && !sOk) descParts.push(`${season}-й сезон`);
      if (eReq > 0 && !eOk) descParts.push(`${eReq}-ю серию`);
      if (translation && !tOk) descParts.push(`озвучку «${translation}»`);
      return {
        status: "unverified",
        verified: false,
        tab_id: tab.id,
        frame_id: matchedPass2.frameId,
        player_host: stAfter?.player_host || st0?.player_host || "",
        tab_activated: tabActivated,
        current_season: sAfter,
        current_episode: eAfter,
        current_translation: tAfter,
        requested_season: season,
        requested_episode: eReq,
        requested_translation: translation,
        reason: `Плеер не подтвердил переключение (${descParts.join(", ") || "цель не изменилась"}) — возможно, мешает реклама или нужен ручной клик.`,
      };
    }

    return {
      status: "ok",
      tab_id: tab.id,
      frame_id: matchedPass2.frameId,
      player_host: stAfter?.player_host || st0?.player_host || "",
      tab_activated: tabActivated,
      ...matchedPass2,
      verified_season: sAfter || matchedPass2.verified_season || season,
      verified_episode: eAfter || matchedPass2.verified_episode || eReq,
      verified_translation: tAfter || matchedPass2.verified_translation || translation,
      verified: true,
    };
  })();

  if (domRes) {
    return domRes;
  }

  return { status: "not_found", tab_id: tab.id, season, episode, relative, translation };
}

// --- Injected page scripts (self-contained, run inside each frame) ---

function injectedInspectPlayerState() {
  let host = "";
  let frameHref = "";
  try {
    host = window.location.hostname.replace(/^www\./i, "").toLowerCase();
    frameHref = String(window.location.href || "");
  } catch {}
  const frameVisible = (window.innerWidth || 0) >= 180 && (window.innerHeight || 0) >= 100;
  const frameArea = (window.innerWidth || 0) * (window.innerHeight || 0);
  const extractNum = (txt) => {
    const m = String(txt || "").match(/\d{1,3}/);
    return m ? Number(m[0]) : 0;
  };
  const collectNums = (box) => {
    if (!box) return [];
    const nums = new Set();
    for (const el of box.querySelectorAll(".select__drop-item, [data-id], option, button, li")) {
      if (el.classList && el.classList.contains("select__item")) continue;
      const did = Number(el.getAttribute("data-id") || "");
      const num = Number.isFinite(did) && did > 0 && did <= 500 ? did : extractNum(el.textContent);
      if (num > 0 && num <= 500) nums.add(num);
    }
    return Array.from(nums).sort((a, b) => a - b);
  };
  const collectTexts = (box) => {
    if (!box) return [];
    const out = [];
    const seen = new Set();
    for (const el of box.querySelectorAll(".select__drop-item, option, button, li, [data-translator_id], .b-translator__item")) {
      if (el.classList && el.classList.contains("select__item")) continue;
      const txt = String(el.textContent || "").replace(/\s+/g, " ").trim();
      if (txt && !seen.has(txt)) {
        seen.add(txt);
        out.push(txt);
      }
    }
    return out;
  };
  const readActiveNum = (box) => {
    if (!box) return 0;
    const active = box.querySelector(".select__drop-item.active");
    const did = Number(active?.getAttribute("data-id") || "");
    if (Number.isFinite(did) && did > 0 && did <= 500) return did;
    return extractNum(active?.textContent) || extractNum(box.querySelector(".select__item-text")?.textContent);
  };

  const collectTransMap = (box) => {
    const tmap = {};
    if (!box) return tmap;
    for (const el of box.querySelectorAll(".select__drop-item")) {
      const txt = String(el.textContent || "").replace(/\s+/g, " ").trim();
      const rawId = String(el.getAttribute("data-id") || "").trim().replace(/^t/i, "");
      if (txt && /^\d+$/.test(rawId) && !(txt in tmap)) {
        tmap[txt] = rawId;
      }
    }
    return tmap;
  };

  const seasonBox = document.querySelector('.select[data-select*="season"], [data-select^="season"]');
  const epBox = document.querySelector('.select[data-select*="episode"], [data-select^="episode"]');
  const trBox = document.querySelector('.select[data-select*="translation"], .select[data-select*="voice"], .select[data-select*="translator"]');
  if (seasonBox || epBox || trBox) {
    const curS = readActiveNum(seasonBox);
    const curE = readActiveNum(epBox);
    const curT = String(
      trBox?.querySelector(".select__drop-item.active")?.textContent ||
        trBox?.querySelector(".select__item-text")?.textContent ||
        ""
    )
      .replace(/\s+/g, " ")
      .trim();
    return {
      found: true,
      engine: "alloha",
      player_host: host,
      frame_href: frameHref,
      frame_visible: frameVisible,
      frame_area: frameArea,
      current_season: curS,
      current_episode: curE,
      available_seasons: collectNums(seasonBox),
      available_episodes: collectNums(epBox),
      current_translation: curT,
      available_translations: collectTexts(trBox),
      available_translation_map: collectTransMap(trBox),
    };
  }

  const selects = Array.from(document.querySelectorAll("select"));
  if (selects.length > 0) {
    const findSel = (re) =>
      selects.find((s) =>
        re.test(`${s.name || ""} ${s.id || ""} ${s.className || ""} ${Array.from(s.options).slice(0, 3).map((o) => o.text).join(" ")}`)
      );
    const sSel = findSel(/сезон|season/i);
    const eSel = findSel(/сери|эпизод|episode/i);
    const tSel = findSel(/озвуч|перевод|voice|translat/i);
    if (sSel || eSel || tSel) {
      const readOptNum = (sel) => {
        if (!sel || sel.selectedIndex < 0) return 0;
        const o = sel.options[sel.selectedIndex];
        return o ? extractNum(o.text) || extractNum(o.value) : 0;
      };
      const curT = tSel && tSel.selectedIndex >= 0 ? String(tSel.options[tSel.selectedIndex]?.text || "").replace(/\s+/g, " ").trim() : "";
      return {
        found: true,
        engine: "select",
        player_host: host,
        frame_href: frameHref,
        frame_visible: frameVisible,
        frame_area: frameArea,
        current_season: readOptNum(sSel),
        current_episode: readOptNum(eSel),
        available_seasons: sSel ? collectNums(sSel) : [],
        available_episodes: eSel ? collectNums(eSel) : [],
        current_translation: curT,
        available_translations: tSel ? collectTexts(tSel) : [],
      };
    }
  }

  // 3. HDRezka / FanFilm / Kinogo / generic data-attribute & class-based season/episode/translator controls
  const sNodes = Array.from(document.querySelectorAll('[data-season_id], [data-season], .b-simple_season__item'));
  const eNodes = Array.from(document.querySelectorAll('[data-episode_id], [data-episode], .b-simple_episode__item'));
  const tNodes = Array.from(document.querySelectorAll('.b-translator__item, [data-translator_id]'));
  if (sNodes.length > 0 || eNodes.length > 0 || tNodes.length > 0) {
    const nodeNum = (el, attrs) => {
      for (const a of attrs) {
        const v = Number(el.getAttribute(a) || "");
        if (Number.isFinite(v) && v > 0 && v <= 500) return v;
      }
      return extractNum(el.textContent);
    };
    const isActiveNode = (el) =>
      el.classList.contains("active") ||
      el.classList.contains("selected") ||
      el.classList.contains("current") ||
      el.getAttribute("aria-selected") === "true" ||
      el.getAttribute("aria-current") === "true";

    const readAttrs = (nodes, attrs) => {
      const nums = new Set();
      let cur = 0;
      for (const el of nodes) {
        const n = nodeNum(el, attrs);
        if (n > 0 && n <= 500) {
          nums.add(n);
          if (isActiveNode(el)) cur = n;
        }
      }
      return { cur, avail: Array.from(nums).sort((a, b) => a - b) };
    };
    const sInfo = readAttrs(sNodes, ["data-season_id", "data-season"]);
    const eInfo = readAttrs(eNodes, ["data-episode_id", "data-episode"]);
    const tList = [];
    let curT = "";
    for (const el of tNodes) {
      const txt = String(el.textContent || "").replace(/\s+/g, " ").trim();
      if (!txt) continue;
      if (!tList.includes(txt)) tList.push(txt);
      if (isActiveNode(el)) curT = txt;
    }
    return {
      found: true,
      engine: "rezka",
      player_host: host,
      frame_href: frameHref,
      frame_visible: frameVisible,
      frame_area: frameArea,
      current_season: sInfo.cur,
      current_episode: eInfo.cur,
      available_seasons: sInfo.avail,
      available_episodes: eInfo.avail,
      current_translation: curT,
      available_translations: tList,
    };
  }
  return { found: false };
}

async function injectedSelectEpisode(season, episode, relative, translation) {
  if (window.self !== window.top && ((window.innerWidth || 0) < 180 || (window.innerHeight || 0) < 100)) {
    return { found: false, hidden: true };
  }
  const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));
  const clickEl = (el) => {
    if (!el) return;
    try { el.focus?.(); } catch {}
    try { el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    try { el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
    el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
    el.click();
  };
  const extractNum = (txt) => {
    const m = String(txt || "").match(/\d{1,3}/);
    return m ? Number(m[0]) : 0;
  };
  const matchesTrans = (requested, candidate) => {
    const clean = (s) =>
      String(s || "")
        .toLowerCase()
        .replace(/[«»"'().,!?:;]+/g, " ")
        .replace(/\s+/g, " ")
        .trim();
    const req = clean(requested);
    const cand = clean(candidate);
    if (!req || !cand) return false;
    const reqCompact = req.replace(/[\s_-]+/g, "");
    const candCompact = cand.replace(/[\s_-]+/g, "");
    if (
      cand === req ||
      cand.includes(req) ||
      req.includes(cand) ||
      (reqCompact.length >= 3 && (candCompact.includes(reqCompact) || reqCompact.includes(candCompact)))
    ) {
      return true;
    }
    const groups = [
      ["lostfilm", "lost film", "лостфилм", "лост фильм", "лост"],
      ["alexfilm", "alex film", "алексфилм", "алекс фильм", "алекс"],
      ["jaskier", "жаскьер", "яскер", "джейскер", "джаскер"],
      ["кубик", "кубик в кубе", "kubik"],
      ["amedia", "амедиа", "амедия"],
      ["дубляж", "дублирован", "полный дубляж", "dub", "пифагор", "мостфильм"],
      ["субтитры", "сабы", "sub", "subs", "оригинал с субтитрами"],
      ["оригинал", "orig", "original", "english", "английск"],
      ["украин", "ukrainian", "укр"],
      ["fox", "фокс"],
      ["newstudio", "new studio", "ньюстудио", "нью студио"],
      ["hdrezka", "hd rezka", "резка", "rezka"],
      ["coldfilm", "cold film", "колдфилм", "колд фильм"],
      ["rhs", "red head sound", "redheadsound", "ред хед саунд", "редхед"],
    ];
    return groups.some(
      (grp) =>
        grp.some((g) => req.includes(g) || reqCompact.includes(g.replace(/[\s_-]+/g, ""))) &&
        grp.some((g) => cand.includes(g) || candCompact.includes(g.replace(/[\s_-]+/g, "")))
    );
  };
  const findBox = (kind) => document.querySelector(`.select[data-select*="${kind}"], [data-select^="${kind}"]`);
  const transReq = String(translation || "").trim();

  // 1. Alloha / stravers custom dropdowns (re-query DOM dynamically in case season change replaces epBox!)
  const trBoxInitial = document.querySelector('.select[data-select*="translation"], .select[data-select*="voice"], .select[data-select*="translator"]');
  let seasonBox = findBox("season");
  let epBox = findBox("episode");

  const pickAlloha = async (box, num) => {
    if (!box || num <= 0) return false;
    const trigger = box.querySelector(".select__item");
    if (trigger && !box.classList.contains("active")) {
      clickEl(trigger);
      await sleep(150);
    }
    const rawItems = Array.from(box.querySelectorAll(".select__drop-item, [data-id], button, li"));
    const items = rawItems.filter((it) => !trigger || (it !== trigger && !trigger.contains(it)));
    let target = items.find((it) => {
      const did = Number(it.getAttribute("data-id") || "");
      return Number.isFinite(did) && did > 0 && did <= 500 && did === num;
    });
    if (!target) {
      const reNum = new RegExp(`(?:^|\\b)0?${num}(?:\\b|$)`);
      target = items.find((it) => reNum.test((it.textContent || "").trim()));
    }
    if (!target) return false;
    try { target.scrollIntoView({ block: "nearest" }); } catch {}
    target.click();
    await sleep(250);
    const activeAfter = extractNum(box.querySelector(".select__drop-item.active")?.textContent);
    const labelAfter = extractNum(box.querySelector(".select__item-text")?.textContent);
    if (activeAfter !== num && labelAfter !== num) {
      clickEl(target);
      await sleep(180);
    }
    return true;
  };

  const pickAllohaTranslation = async (box, reqText) => {
    if (!box || !reqText) return { ok: false, text: "" };
    const trigger = box.querySelector(".select__item");
    if (trigger) {
      clickEl(trigger);
      await sleep(160);
    }
    const rawItems = Array.from(box.querySelectorAll(".select__drop-item, button, li"));
    const items = rawItems.filter((it) => !trigger || (it !== trigger && !trigger.contains(it)));
    const target = items.find((it) => matchesTrans(reqText, it.textContent || ""));
    if (!target) return { ok: false, text: "" };
    try { target.scrollIntoView({ block: "nearest" }); } catch {}
    clickEl(target);
    await sleep(550);
    const picked = String(
      box.querySelector(".select__drop-item.active")?.textContent ||
        box.querySelector(".select__item-text")?.textContent ||
        target.textContent ||
        ""
    )
      .replace(/\s+/g, " ")
      .trim();
    return { ok: true, text: picked };
  };

  if (seasonBox || epBox || (transReq && trBoxInitial)) {
    let transOk = !transReq;
    let verifiedTrans = "";
    if (transReq && trBoxInitial) {
      const tPick = await pickAllohaTranslation(trBoxInitial, transReq);
      transOk = tPick.ok && (!tPick.text || matchesTrans(transReq, tPick.text));
      verifiedTrans = tPick.text;
      seasonBox = findBox("season");
      epBox = findBox("episode");
    }

    let seasonOk = season <= 0;
    if (season > 0 && seasonBox) {
      const prevEpHtml = epBox ? epBox.innerHTML : "";
      await pickAlloha(seasonBox, season);
      for (let w = 0; w < 12; w++) {
        await sleep(150);
        const freshSeasonBox = findBox("season") || seasonBox;
        const curS = extractNum(freshSeasonBox.querySelector(".select__item-text")?.textContent);
        const freshEpBox = findBox("episode");
        const epChanged = !freshEpBox || freshEpBox.innerHTML !== prevEpHtml;
        seasonOk = curS === season;
        if (seasonOk && (!episode || (epChanged && w >= 2) || w >= 6)) break;
      }
      epBox = findBox("episode");
    }

    let epTarget = episode;
    if (epTarget <= 0 && relative !== 0 && epBox) {
      const activeEl = epBox.querySelector(".select__drop-item.active");
      const rawDid = Number(activeEl?.getAttribute("data-id") || "");
      const activeId = Number.isFinite(rawDid) && rawDid > 0 && rawDid <= 500 ? rawDid : 0;
      const curEp = activeId || extractNum(activeEl?.textContent) || extractNum(epBox.querySelector(".select__item-text")?.textContent);
      if (curEp > 0) epTarget = Math.max(1, curEp + relative);
    }

    let epOk = (episode <= 0 && relative === 0);
    if (epTarget > 0 && epBox) {
      await pickAlloha(epBox, epTarget);
      await sleep(500);
      const freshEpBox = findBox("episode") || epBox;
      const curE = extractNum(freshEpBox.querySelector(".select__item-text")?.textContent);
      epOk = curE === epTarget;
    }

    return {
      found: true,
      method: "alloha_dom",
      season_ok: seasonOk,
      episode_ok: epOk,
      translation_ok: transOk,
      verified_season: extractNum(findBox("season")?.querySelector(".select__item-text")?.textContent),
      verified_episode: extractNum(findBox("episode")?.querySelector(".select__item-text")?.textContent),
      verified_translation: verifiedTrans,
    };
  }

  // 2. Native <select> elements for season/episode/translation
  const selects = Array.from(document.querySelectorAll("select"));
  if (selects.length > 0) {
    const findSelectByWord = (re) =>
      selects.find((s) =>
        re.test(`${s.name || ""} ${s.id || ""} ${s.className || ""} ${Array.from(s.options).slice(0, 3).map((o) => o.text).join(" ")}`)
      );
    const sSel = findSelectByWord(/сезон|season/i);
    const eSel = findSelectByWord(/сери|эпизод|episode/i);
    const tSel = findSelectByWord(/озвуч|перевод|voice|translat/i);
    if (sSel || eSel || (transReq && tSel)) {
      let transOk = !transReq;
      let verifiedTrans = "";
      if (transReq && tSel) {
        const optT = Array.from(tSel.options).find((o) => matchesTrans(transReq, o.text));
        if (optT) {
          tSel.value = optT.value;
          tSel.dispatchEvent(new Event("input", { bubbles: true }));
          tSel.dispatchEvent(new Event("change", { bubbles: true }));
          await sleep(450);
          transOk = true;
          verifiedTrans = String(optT.text || "").replace(/\s+/g, " ").trim();
        }
      }
      let seasonOk = season <= 0;
      if (season > 0 && sSel) {
        const opt = Array.from(sSel.options).find((o) => extractNum(o.text) === season || String(o.value) === String(season));
        if (opt) {
          sSel.value = opt.value;
          sSel.dispatchEvent(new Event("input", { bubbles: true }));
          sSel.dispatchEvent(new Event("change", { bubbles: true }));
          await sleep(450);
          seasonOk = true;
        }
      }
      let epTarget = episode;
      if (epTarget <= 0 && relative !== 0 && eSel) {
        const curOpt = eSel.options[eSel.selectedIndex];
        const curEp = curOpt ? extractNum(curOpt.text) : 0;
        if (curEp > 0) epTarget = Math.max(1, curEp + relative);
      }
      let epOk = (episode <= 0 && relative === 0);
      if (epTarget > 0 && eSel) {
        const opt = Array.from(eSel.options).find((o) => extractNum(o.text) === epTarget || String(o.value) === String(epTarget));
        if (opt) {
          eSel.value = opt.value;
          eSel.dispatchEvent(new Event("input", { bubbles: true }));
          eSel.dispatchEvent(new Event("change", { bubbles: true }));
          await sleep(400);
          epOk = true;
        }
      }
      if ((season > 0 && seasonOk) || (epTarget > 0 && epOk) || (transReq && transOk)) {
        return {
          found: true,
          method: "native_select",
          season_ok: seasonOk,
          episode_ok: epOk,
          translation_ok: transOk,
          verified_translation: verifiedTrans,
        };
      }
    }
  }

  // 3. Universal DOM switcher (HDRezka, FanFilm, Kodik/VideoCDN buttons, tabs, pills, dropdown triggers)
  const isVisible = (el) => {
    if (!el || typeof el.getBoundingClientRect !== "function") return false;
    const rc = el.getBoundingClientRect();
    if (rc.width < 10 || rc.height < 10) return false;
    const cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  };
  const matchesTargetNum = (el, num, attrs) => {
    for (const a of attrs) {
      const av = String(el.getAttribute(a) || "").trim();
      if (av && Number(av) === num) return true;
    }
    const rawTxt = (el.getAttribute("aria-label") || el.textContent || "").replace(/\s+/g, " ").trim();
    if (!rawTxt || rawTxt.length > 42) return false;
    const exactNumRe = new RegExp(`^(?:0?${num}|(?:сезон|серия|эпизод)\\s+0?${num}|0?${num}\\s+(?:сезон|серия|серии|эпизод))$`, "i");
    if (exactNumRe.test(rawTxt)) return true;
    return extractNum(rawTxt) === num && /^\s*(?:№\s*)?0?\d{1,3}(?:\s*(?:серия|сезон|эпизод))?\s*$/i.test(rawTxt);
  };
  const clickDomTarget = async (kind, num) => {
    if (num <= 0) return false;
    const directSelectors =
      kind === "season"
        ? [`[data-season_id="${num}"]`, `[data-season="${num}"]`, ".b-simple_season__item"]
        : [`[data-episode_id="${num}"]`, `[data-episode="${num}"]`, ".b-simple_episode__item"];
    const attrs = kind === "season" ? ["data-season_id", "data-season", "data-id", "data-num", "data-index"] : ["data-episode_id", "data-episode", "data-id", "data-num", "data-index"];

    for (const sel of directSelectors) {
      const candidates = Array.from(document.querySelectorAll(sel)).filter((el) => matchesTargetNum(el, num, attrs));
      const vis = candidates.find(isVisible) || candidates[0];
      if (vis) {
        try { vis.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch {}
        clickEl(vis);
        return true;
      }
    }

    const containerSelector =
      kind === "season"
        ? '[class*="season" i], [id*="season" i], [data-type*="season" i], [aria-label*="сезон" i]'
        : '[class*="episode" i], [id*="episode" i], [class*="series" i], [class*="seria" i], [data-type*="episode" i], [aria-label*="сери" i]';
    const containers = Array.from(document.querySelectorAll(containerSelector)).filter(isVisible);
    for (const box of containers) {
      const items = Array.from(box.querySelectorAll("button, a, li, span, div"));
      const matchEl = items.find(
        (el) => el.children.length <= 2 && isVisible(el) && matchesTargetNum(el, num, attrs)
      );
      if (matchEl) {
        try { matchEl.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch {}
        clickEl(matchEl);
        return true;
      }
    }
    return false;
  };

  let universalTransOk = !transReq;
  let universalSwitchedT = false;
  let universalTransText = "";
  if (transReq) {
    const tNodes = Array.from(document.querySelectorAll('.b-translator__item, [data-translator_id]')).filter(isVisible);
    const tEl = tNodes.find((el) => matchesTrans(transReq, el.textContent || ""));
    if (tEl) {
      try { tEl.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch {}
      clickEl(tEl);
      await sleep(550);
      universalSwitchedT = true;
      universalTransOk = true;
      universalTransText = String(tEl.textContent || "").replace(/\s+/g, " ").trim();
    }
  }

  const readActiveUniversal = (kind) => {
    const sel =
      kind === "season"
        ? '[data-season_id].active, [data-season].active, [data-season_id].selected, [data-season].selected, .b-simple_season__item.active, [class*="season" i] .active, [class*="season" i] [aria-selected="true"]'
        : '[data-episode_id].active, [data-episode].active, [data-episode_id].selected, [data-episode].selected, .b-simple_episode__item.active, [class*="episode" i] .active, [class*="episode" i] [aria-selected="true"]';
    const el = document.querySelector(sel);
    if (!el) return 0;
    const attrName = kind === "season" ? ["data-season_id", "data-season", "data-id"] : ["data-episode_id", "data-episode", "data-id"];
    for (const a of attrName) {
      const n = Number(el.getAttribute(a) || "");
      if (Number.isFinite(n) && n > 0 && n <= 500) return n;
    }
    return extractNum(el.textContent);
  };

  let universalSeasonOk = season <= 0;
  let universalSwitchedS = false;
  let verifiedUniversalS = 0;
  if (season > 0) {
    universalSwitchedS = await clickDomTarget("season", season);
    if (universalSwitchedS) {
      await sleep(750);
      const actS = readActiveUniversal("season");
      verifiedUniversalS = actS || season;
      universalSeasonOk = actS === 0 || actS === season;
    }
  }

  let epTargetUni = episode;
  if (epTargetUni <= 0 && relative !== 0) {
    const curEp = readActiveUniversal("episode");
    if (curEp > 0) epTargetUni = Math.max(1, curEp + relative);
  }

  let universalEpOk = episode <= 0 && relative === 0;
  let universalSwitchedE = false;
  let verifiedUniversalE = 0;
  if (epTargetUni > 0) {
    universalSwitchedE = await clickDomTarget("episode", epTargetUni);
    if (universalSwitchedE) {
      await sleep(500);
      const actE = readActiveUniversal("episode");
      verifiedUniversalE = actE || epTargetUni;
      universalEpOk = actE === 0 || actE === epTargetUni;
    }
  }

  if (universalSwitchedS || universalSwitchedE || universalSwitchedT) {
    return {
      found: true,
      method: "universal_dom",
      season_ok: universalSeasonOk,
      episode_ok: universalEpOk,
      translation_ok: universalTransOk,
      verified_season: season > 0 && universalSeasonOk ? verifiedUniversalS : 0,
      verified_episode: epTargetUni > 0 && universalEpOk ? verifiedUniversalE : 0,
      verified_translation: universalTransText,
    };
  }

  return { found: false };
}

async function injectedControlVideo(action, seconds) {
  function queryAllDeep(root, selector) {
    const out = [];
    try {
      out.push(...root.querySelectorAll(selector));
    } catch {}
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const el of all) {
      if (el.shadowRoot) {
        out.push(...queryAllDeep(el.shadowRoot, selector));
      }
    }
    return out;
  }

  const wasFullscreen = Boolean(document.fullscreenElement);
  const videos = queryAllDeep(document, "video").filter((v) => {
    const rc = v.getBoundingClientRect();
    return rc.width >= 80 && rc.height >= 60;
  });
  if (videos.length === 0) return { found: false, frame_fullscreen: wasFullscreen };

  videos.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    return rb.width * rb.height - ra.width * ra.height;
  });
  const v = videos[0];
  if (action === "play" || action === "toggle" || action === "fullscreen") {
    try {
      v.scrollIntoView({ behavior: "instant", block: "center" });
    } catch {}
  }
  const rc = v.getBoundingClientRect();
  const rect = { left: rc.left, top: rc.top, width: rc.width, height: rc.height };
  let btnRect = null;
  let playBtnRect = null;
  let needsPhysicalClick = false;
  let hasFullscreenBtn = false;
  let alreadyFullscreen = false;
  let qualitySet = false;
  let chosenQuality = 0;
  let availableQualities = [];

  const findVisiblePlayBtn = () => {
    const sels = [
      ".allplay__control--overlaid",
      "button[data-allplay='play']",
      ".plyr__control--overlaid",
      "button[data-plyr='play']",
      ".vjs-big-play-button",
      ".play-btn",
      ".pjs-play",
      "[aria-label*='play' i]",
      "[aria-label*='воспроизвести' i]",
    ];
    for (const sel of sels) {
      for (const b of queryAllDeep(document, sel)) {
        const brc = b.getBoundingClientRect();
        const cs = window.getComputedStyle(b);
        if (brc.width >= 16 && brc.height >= 16 && cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0") {
          return { left: brc.left, top: brc.top, width: brc.width, height: brc.height };
        }
      }
    }
    return null;
  };

  const hasDur = Number.isFinite(v.duration) && v.duration > 0;
  const hasSrc = Boolean(v.currentSrc || v.src);

  try {
    if (action === "status") {
      // Read-only probe
    } else if (action === "play") {
      if (!hasSrc) {
        needsPhysicalClick = true;
        playBtnRect = findVisiblePlayBtn();
      } else {
        await v.play();
      }
    } else if (action === "pause") {
      v.pause();
    } else if (action === "toggle") {
      if (v.paused) {
        if (!hasSrc) {
          needsPhysicalClick = true;
          playBtnRect = findVisiblePlayBtn();
        } else {
          await v.play();
        }
      } else {
        v.pause();
      }
    } else if (action === "mute") {
      v.muted = true;
    } else if (action === "unmute") {
      for (const lsKey of ["allplay", "plyr"]) {
        try {
          const rawSt = window.localStorage?.getItem(lsKey);
          if (!rawSt) continue;
          const obj = JSON.parse(rawSt);
          if (obj && typeof obj === "object") {
            obj.muted = false;
            if (typeof obj.volume === "number" && obj.volume < 0.05) obj.volume = 1;
            window.localStorage.setItem(lsKey, JSON.stringify(obj));
          }
        } catch {}
      }
      v.muted = false;
      if (typeof v.volume === "number" && v.volume < 0.05) {
        v.volume = 1.0;
      }
      if (typeof Event === "function" && typeof v.dispatchEvent === "function") {
        try { v.dispatchEvent(new Event("volumechange")); } catch {}
      }
      await new Promise((rv) => setTimeout(rv, 60));
      if (v.muted || (typeof v.volume === "number" && v.volume < 0.05)) {
        const muteBtn = queryAllDeep(document, '[data-allplay="mute"], [data-plyr="mute"], .ytp-mute-button, [aria-label*="mute" i], [aria-label*="звук" i]')[0];
        if (muteBtn) {
          try { muteBtn.click(); } catch {}
          if (v.muted) {
            const mrc = muteBtn.getBoundingClientRect();
            if (mrc && mrc.width >= 10 && mrc.height >= 10) {
              needsPhysicalClick = true;
              btnRect = { left: mrc.left, top: mrc.top, width: mrc.width, height: mrc.height };
            }
          }
        }
      }
    } else if (action === "seek") {
      if (typeof seconds === "number" && Number.isFinite(seconds) && seconds >= 0) {
        const targetTime = hasDur ? Math.min(v.duration, seconds) : seconds;
        v.currentTime = Math.max(0, targetTime);
      }
    } else if (action === "forward") {
      const delta = typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0 ? seconds : 15;
      const targetTime = hasDur ? Math.min(v.duration, (v.currentTime || 0) + delta) : (v.currentTime || 0) + delta;
      v.currentTime = Math.max(0, targetTime);
    } else if (action === "backward") {
      const delta = typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0 ? seconds : 15;
      v.currentTime = Math.max(0, (v.currentTime || 0) - delta);
    } else if (action === "speed") {
      const rawRate = typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0 ? seconds : 1.0;
      const rate = Math.max(0.25, Math.min(4.0, Math.round(rawRate * 100) / 100));
      v.playbackRate = rate;
    } else if (action === "quality") {
      const waitMs = (ms) => new Promise((rv) => setTimeout(rv, ms));
      const targetQ = typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds) : 0;
      const parseQualityNum = (txt, val) => {
        const s = String(txt || "").toLowerCase();
        if (/(?:4k|4к|uhd|2160)/.test(s)) return 2160;
        if (/(?:2k|2к|1440)/.test(s)) return 1440;
        if (/(?:full\s*hd|fhd|фулл\s*хд)/.test(s)) return 1080;
        const m = s.match(/\b(2160|1440|1080|720|480|360|240)\b/);
        if (m) return Number(m[1]);
        const nv = Number(val || "");
        return Number.isFinite(nv) && nv >= 144 && nv <= 4320 ? Math.round(nv) : 0;
      };
      const pickQuality = (rawList) => {
        const uniq = new Map();
        for (const it of rawList) {
          if (it && it.q > 0 && !uniq.has(it.q)) uniq.set(it.q, it);
        }
        const sorted = Array.from(uniq.values()).sort((a, b) => b.q - a.q);
        availableQualities = sorted.map((x) => x.q);
        if (sorted.length === 0) return null;
        if (targetQ <= 0) return sorted[0];
        return sorted.find((x) => x.q === targetQ) || sorted.find((x) => x.q < targetQ) || sorted[0];
      };

      // 1. Allplay (Alloha/stravers) & Plyr quality menu
      let plyrBtns = queryAllDeep(document, '[data-allplay="quality"], [data-plyr="quality"]');
      if (plyrBtns.length === 0) {
        const gear = queryAllDeep(document, '[data-allplay="settings"], [data-plyr="settings"]')[0];
        if (gear) {
          gear.click();
          await waitMs(140);
          const qMenu = queryAllDeep(
            document,
            '[data-allplay="settings"] ~ div button, .allplay__menu button, [data-plyr="settings"] ~ div button, .plyr__menu button, [role="menuitem"]'
          ).find((b) => /качество|quality/i.test((b.textContent || "").trim()));
          if (qMenu) {
            qMenu.click();
            await waitMs(140);
          }
          plyrBtns = queryAllDeep(document, '[data-allplay="quality"], [data-plyr="quality"]');
        }
      }
      if (plyrBtns.length > 0) {
        const picked = pickQuality(plyrBtns.map((el) => ({ el, q: parseQualityNum(el.textContent, el.getAttribute("value")) })));
        if (picked) {
          picked.el.click();
          qualitySet = true;
          chosenQuality = picked.q;
          await waitMs(80);
          const openGear = queryAllDeep(
            document,
            '[data-allplay="settings"][aria-expanded="true"], [data-plyr="settings"][aria-expanded="true"]'
          )[0];
          if (openGear) {
            try { openGear.click(); } catch {}
          }
          for (const lsKey of ["allplay", "plyr"]) {
            try {
              const rawSt = window.localStorage?.getItem(lsKey);
              if (!rawSt && lsKey !== "plyr") continue;
              const obj = rawSt ? JSON.parse(rawSt) : {};
              if (obj && typeof obj === "object") {
                obj.quality = picked.q;
                window.localStorage.setItem(lsKey, JSON.stringify(obj));
              }
            } catch {}
          }
        }
      }

      // 2. YouTube player quality menu
      if (!qualitySet) {
        const ytGear = queryAllDeep(document, ".ytp-settings-button")[0];
        if (ytGear) {
          ytGear.click();
          await waitMs(140);
          const ytQRow = queryAllDeep(document, ".ytp-panel-menu .ytp-menuitem").find((el) =>
            /качество|quality/i.test((el.textContent || "").trim())
          );
          if (ytQRow) {
            ytQRow.click();
            await waitMs(140);
            const ytOpts = queryAllDeep(document, ".ytp-quality-menu .ytp-menuitem").map((el) => ({
              el,
              q: parseQualityNum(el.textContent, ""),
            }));
            const picked = pickQuality(ytOpts);
            if (picked) {
              picked.el.click();
              qualitySet = true;
              chosenQuality = picked.q;
            }
          }
        }
      }

      // 3. Native <select> or generic Video.js / player quality controls
      if (!qualitySet) {
        for (const sel of queryAllDeep(document, "select")) {
          const opts = Array.from(sel.options || []).map((o) => ({ o, q: parseQualityNum(o.textContent, o.value) }));
          const qOpts = opts.filter((x) => x.q > 0);
          const looksLikeQuality = /качество|quality|res|hd/i.test(`${sel.name || ""} ${sel.id || ""} ${sel.className || ""}`) || qOpts.length >= 2;
          if (looksLikeQuality && qOpts.length > 0) {
            const picked = pickQuality(qOpts);
            if (picked) {
              sel.value = picked.o.value;
              sel.dispatchEvent(new Event("input", { bubbles: true }));
              sel.dispatchEvent(new Event("change", { bubbles: true }));
              qualitySet = true;
              chosenQuality = picked.q;
              break;
            }
          }
        }
      }
      if (!qualitySet) {
        const qTrigger = queryAllDeep(
          document,
          '.vjs-quality-selector button, [aria-label*="quality" i], [aria-label*="качество" i], [title*="качество" i]'
        )[0];
        if (qTrigger) {
          qTrigger.click();
          await waitMs(120);
          const opts = queryAllDeep(document, '.vjs-menu-item, [role="menuitemradio"], [role="menuitem"], [role="option"], li, button')
            .filter((el) => el !== qTrigger && el.getBoundingClientRect().width >= 10)
            .map((el) => ({ el, q: parseQualityNum(el.textContent, el.getAttribute("data-value") || el.getAttribute("value")) }));
          const picked = pickQuality(opts);
          if (picked) {
            picked.el.click();
            qualitySet = true;
            chosenQuality = picked.q;
          }
        }
      }
    } else if (action === "exit_fullscreen") {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      }
    } else if (action === "fullscreen") {
      if (document.fullscreenElement) {
        alreadyFullscreen = true;
      } else {
        needsPhysicalClick = true;
        try {
          v.dispatchEvent(
            new MouseEvent("mousemove", {
              bubbles: true,
              clientX: rc.left + rc.width / 2,
              clientY: rc.top + rc.height / 2,
            })
          );
        } catch {}
        for (const fsBtn of queryAllDeep(
          document,
          ".ytp-fullscreen-button, [data-allplay='fullscreen'], .allplay__controls [data-allplay='fullscreen'], [data-plyr='fullscreen'], .plyr__controls [data-plyr='fullscreen'], .vjs-fullscreen-control, .jw-icon-fullscreen, [class*='fullscreen' i]"
        )) {
          const brc = fsBtn.getBoundingClientRect();
          const metaFs = `${fsBtn.getAttribute("aria-label") || ""} ${fsBtn.getAttribute("title") || ""} ${fsBtn.className || ""}`.toLowerCase();
          if (brc.width >= 10 && brc.height >= 10 && brc.width <= 120 && brc.height <= 80 && !/exit|выход/.test(metaFs)) {
            btnRect = { left: brc.left, top: brc.top, width: brc.width, height: brc.height };
            hasFullscreenBtn = true;
            break;
          }
        }
        if (!btnRect) {
          const candidates = queryAllDeep(document, "button, [role='button'], div, span, pjsdiv");
          for (const btn of candidates) {
            const brc = btn.getBoundingClientRect();
            if (brc.width < 12 || brc.height < 12 || brc.width > 120 || brc.height > 80) continue;
            const meta = `${btn.getAttribute("aria-label") || ""} ${btn.getAttribute("title") || ""} ${btn.className || ""} ${btn.id || ""}`.toLowerCase();
            if (/(fullscreen|full-screen|полный экран|весь экран|на весь экран)/.test(meta) && !/exit|выход/.test(meta)) {
              btnRect = { left: brc.left, top: brc.top, width: brc.width, height: brc.height };
              hasFullscreenBtn = true;
              break;
            }
          }
        }
      }
    }
  } catch {
    if (action === "play" || action === "toggle" || action === "fullscreen") {
      needsPhysicalClick = true;
      if ((action === "play" || action === "toggle") && !playBtnRect) {
        playBtnRect = findVisiblePlayBtn();
      }
    }
  }

  const curFullscreen = Boolean(document.fullscreenElement);
  return {
    found: true,
    action,
    paused: Boolean(v.paused),
    muted: Boolean(v.muted),
    volume: typeof v.volume === "number" && Number.isFinite(v.volume) ? Math.round(v.volume * 100) / 100 : 1,
    has_src: Boolean(v.currentSrc || v.src),
    ready_state: Number(v.readyState || 0),
    current_time: Math.round((v.currentTime || 0) * 10) / 10,
    duration: Number.isFinite(v.duration) ? Math.round(v.duration) : 0,
    playback_rate: Number((v.playbackRate || 1.0).toFixed(2)),
    quality_set: qualitySet,
    quality: chosenQuality,
    available_qualities: availableQualities,
    was_fullscreen: wasFullscreen,
    already_fullscreen: alreadyFullscreen,
    frame_fullscreen: curFullscreen,
    fullscreen: curFullscreen,
    needs_physical_click: needsPhysicalClick,
    has_fullscreen_btn: hasFullscreenBtn,
    rect,
    btn_rect: btnRect,
    play_btn_rect: playBtnRect,
    frame_href: window.location.href,
  };
}

async function handleOpenVideoIndex(params) {
  const tab = await getActiveTab(params.tab_id);
  const index = Math.max(1, Math.min(30, Number(params.index) || 1));
  const res = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [0] },
    args: [index],
    func: (idx) => {
      const seen = new Set();
      const items = [];
      const selectors = [
        "ytd-video-renderer a#video-title[href*='/watch?v=']",
        "ytd-rich-item-renderer a#video-title-link[href*='/watch?v=']",
        "ytd-rich-item-renderer a#thumbnail[href*='/watch?v=']",
        "ytd-compact-video-renderer a#video-title[href*='/watch?v=']",
        "a[href*='/watch?v=']",
        "a[href*='/video-'], a[href*='/video/']",
      ];
      for (const sel of selectors) {
        for (const el of document.querySelectorAll(sel)) {
          if (el.closest("ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, #masthead, [hidden]")) continue;
          const rc = el.getBoundingClientRect();
          if (rc.width < 10 || rc.height < 10) continue;
          const rawHref = el.href || el.getAttribute("href") || "";
          if (!rawHref || /\/shorts\/|adservice|doubleclick/i.test(rawHref)) continue;
          let fullUrl = rawHref;
          try {
            fullUrl = new URL(rawHref, window.location.origin).href;
          } catch {}
          const vidM = fullUrl.match(/[?&]v=([^&]+)/);
          const key = vidM ? `yt:${vidM[1]}` : fullUrl.split("#")[0];
          if (seen.has(key)) continue;
          seen.add(key);
          const card = el.closest("ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, ytd-grid-video-renderer");
          const cardTitleEl = card ? card.querySelector("#video-title-link, a#video-title, #video-title, h3 a") : null;
          let title = (cardTitleEl?.getAttribute("title") || cardTitleEl?.textContent || el.getAttribute("title") || el.getAttribute("aria-label") || el.textContent || "")
            .replace(/\s+/g, " ")
            .trim();
          if (/^\d{1,2}:\d{2}(?::\d{2})?$/.test(title)) {
            title = "";
          }
          items.push({ url: fullUrl, title: title.slice(0, 120), top: rc.top, left: rc.left });
        }
        if (items.length >= idx) break;
      }
      const picked = items[idx - 1] || null;
      return { found: Boolean(picked), total: items.length, picked };
    },
  });
  const payload = res && res[0] && res[0].result;
  if (!payload || !payload.found || !payload.picked) {
    return { status: "not_found", index, total: payload?.total || 0, error: `Видео №${index} не найдено на странице.` };
  }
  await chrome.tabs.update(tab.id, { url: payload.picked.url, active: true });
  if (tab.windowId) {
    try { await chrome.windows.update(tab.windowId, { focused: true }); } catch {}
  }
  return { status: "ok", index, total: payload.total, tab_id: tab.id, url: payload.picked.url, title: payload.picked.title };
}
