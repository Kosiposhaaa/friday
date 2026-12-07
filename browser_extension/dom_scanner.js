/**
 * Modular DOM Scanner, Accessibility Tree & Interaction Agent for Friday Browser Bridge (MV3 Service Worker module).
 * Handles scan_page, scroll_page, click_dom, type_dom, read_text, scan_axtree, and run_selector.
 */

async function handleScanPage(params) {
  const tab = await getActiveTab(params.tab_id);
  const filterQuery = String(params.filter_query || "").trim().toLowerCase();
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedScanFrame,
    args: [filterQuery],
  });

  const elements = [];
  const videos = [];
  let topGeo = null;
  const iframes = [];

  for (const r of results || []) {
    if (!r || !r.result) continue;
    const fid = r.frameId;
    const res = r.result;
    if (fid === 0) {
      topGeo = res.geo || null;
      if (Array.isArray(res.iframes)) iframes.push(...res.iframes);
    }
    if (Array.isArray(res.videos)) {
      for (const v of res.videos) {
        videos.push({ frame_id: fid, ...v });
      }
    }
    if (Array.isArray(res.elements)) {
      for (const el of res.elements) {
        elements.push({
          ref: `${fid}:${el.id}`,
          frame_id: fid,
          tag: el.tag,
          text: el.text,
          extra: el.extra || "",
          score: el.score || 0,
        });
      }
    }
  }

  // Prioritize matching items and iframe player controls
  elements.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    return a.frame_id - b.frame_id;
  });

  const limited = elements.slice(0, 95);
  const lines = limited.map((e) => {
    const extra = e.extra ? ` (${e.extra})` : "";
    return `[${e.ref}] ${e.tag} "${e.text}"${extra}`;
  });

  return {
    tab_id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    frames_scanned: (results || []).length,
    videos,
    video_iframes: iframes.slice(0, 6),
    total_elements: limited.length,
    elements_text: lines.join("\n"),
    top_geo: topGeo,
    iframes_count: iframes.length,
  };
}

async function handleScrollPage(params) {
  const tab = await getActiveTab(params.tab_id);
  const direction = String(params.direction || "down").toLowerCase();
  const pixels = Math.max(120, Math.min(3000, Number(params.pixels || 650)));
  const execRes = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [0] },
    func: (dir, px) => {
      if (dir === "to_video") {
        const candidates = [
          ...document.querySelectorAll("video"),
          ...Array.from(document.querySelectorAll("iframe")).filter((f) => {
            const r = f.getBoundingClientRect();
            return r.width >= 240 && r.height >= 160;
          }),
        ];
        if (candidates.length > 0) {
          candidates.sort((a, b) => {
            const ra = a.getBoundingClientRect();
            const rb = b.getBoundingClientRect();
            return rb.width * rb.height - ra.width * ra.height;
          });
          candidates[0].scrollIntoView({ behavior: "instant", block: "center" });
          return { ok: true, scrolled_to: candidates[0].tagName.toLowerCase(), y: Math.round(window.scrollY) };
        }
        window.scrollBy({ top: px, behavior: "instant" });
        return { ok: true, scrolled_to: "fallback_down", y: Math.round(window.scrollY) };
      }
      if (dir === "top") window.scrollTo({ top: 0, behavior: "instant" });
      else if (dir === "bottom") window.scrollTo({ top: document.body.scrollHeight || 99999, behavior: "instant" });
      else if (dir === "up") window.scrollBy({ top: -px, behavior: "instant" });
      else window.scrollBy({ top: px, behavior: "instant" });
      return {
        ok: true,
        direction: dir,
        y: Math.round(window.scrollY),
        max_y: Math.round(document.body.scrollHeight || 0),
      };
    },
    args: [direction, pixels],
  });
  const out = execRes && execRes[0] ? execRes[0].result : null;
  return { status: "ok", tab_id: tab.id, ...(out || {}) };
}

async function handleClickDom(params) {
  const tab = await getActiveTab(params.tab_id);
  const frameId = Number(params.frame_id || 0);
  const domId = Number(params.dom_id);
  const physicalClick = Boolean(params.physical_click);

  const execRes = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [frameId] },
    func: injectedClickDom,
    args: [domId, physicalClick],
  });
  const out = execRes && execRes[0] ? execRes[0].result : null;
  if (!out || !out.ok) {
    throw new Error((out && out.error) || `Элемент ${frameId}:${domId} не найден.`);
  }

  // Try silent trusted CDP click first when physical click is requested; fallback to screen coords
  if (physicalClick) {
    const coords = await computeScreenCoords(tab.id, frameId, out.rect, out.frame_href);
    let cdpOk = false;
    if (coords && chrome.debugger) {
      const done = await withDebugger(tab.id, async (sendCmd) => {
        await cdpTrustedClick(sendCmd, coords.vpX, coords.vpY, 1);
        return true;
      });
      cdpOk = Boolean(done);
    }
    if (cdpOk) {
      out.cdp_clicked = true;
    } else {
      out.screen_coords = coords;
    }
  }
  return { status: "ok", tab_id: tab.id, ...out };
}

async function handleTypeDom(params) {
  const tab = await getActiveTab(params.tab_id);
  const frameId = Number(params.frame_id || 0);
  const domId = Number(params.dom_id);
  const text = String(params.text || "");
  const pressEnter = Boolean(params.press_enter);

  const execRes = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [frameId] },
    func: injectedTypeDom,
    args: [domId, text, pressEnter],
  });
  const out = execRes && execRes[0] ? execRes[0].result : null;
  if (!out || !out.ok) {
    throw new Error((out && out.error) || `Поле ${frameId}:${domId} не найдено.`);
  }
  return { status: "ok", tab_id: tab.id, ...out };
}

async function handleReadText(params) {
  const tab = await getActiveTab(params.tab_id);
  const maxChars = Math.max(500, Math.min(8000, Number(params.max_chars || 3500)));
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: () => {
      const main = document.querySelector("main, [role='main'], article") || document.body;
      if (!main) return "";
      return (main.innerText || "").replace(/\n{3,}/g, "\n\n").trim();
    },
  });
  const chunks = [];
  for (const r of results || []) {
    if (r && typeof r.result === "string" && r.result.trim()) {
      chunks.push(r.result.trim());
    }
  }
  const full = chunks.join("\n---\n");
  let preview = full;
  if (full.length > maxChars) {
    const headLen = Math.floor(maxChars * 0.6);
    const tailLen = Math.max(0, maxChars - headLen - 7);
    preview = full.slice(0, headLen).trimEnd() + "\n...\n" + full.slice(-tailLen).trimStart();
  }
  return {
    tab_id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    total_chars: full.length,
    text: preview,
  };
}

async function handleScanAxTree(params) {
  const tab = await getActiveTab(params.tab_id);
  const maxNodes = Math.max(20, Math.min(180, Number(params.max_nodes || 100)));
  const axRes = await withDebugger(tab.id, async (sendCmd) => {
    return await sendCmd("Accessibility.getFullAXTree", { depth: 6 });
  });
  if (!axRes || !Array.isArray(axRes.nodes)) {
    return { status: "unavailable", tab_id: tab.id, message: "CDP Accessibility tree недоступен." };
  }
  const targetRoles = new Set(["button", "link", "textbox", "combobox", "searchbox", "menuitem", "tab", "option", "slider", "heading"]);
  const lines = [];
  for (const node of axRes.nodes) {
    if (node.ignored) continue;
    const role = String(node.role && node.role.value ? node.role.value : "").toLowerCase();
    if (!targetRoles.has(role)) continue;
    const name = String(node.name && node.name.value ? node.name.value : "").replace(/\s+/g, " ").trim().slice(0, 80);
    if (!name) continue;
    lines.push(`[${role}] "${name}"`);
    if (lines.length >= maxNodes) break;
  }
  return {
    status: "ok",
    tab_id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    count: lines.length,
    nodes_text: lines.join("\n"),
  };
}

async function handleRunSelector(params) {
  const tab = await getActiveTab(params.tab_id);
  const selector = String(params.selector || "").trim();
  const action = String(params.action || "click").toLowerCase();
  const text = String(params.text || "");
  const pressEnter = Boolean(params.press_enter);
  const frameId = Number(params.frame_id ?? 0);
  if (!selector) {
    return { ok: false, reason: "empty_selector" };
  }
  const target = frameId >= 0 ? { tabId: tab.id, frameIds: [frameId] } : { tabId: tab.id, allFrames: true };
  const execRes = await chrome.scripting.executeScript({
    target,
    func: injectedRunSelector,
    args: [selector, action, text, pressEnter],
  });
  for (const r of execRes || []) {
    if (r && r.result && r.result.ok) {
      return { status: "ok", tab_id: tab.id, frame_id: r.frameId, ...r.result };
    }
  }
  return { ok: false, status: "not_found", tab_id: tab.id, reason: "selector_not_found", selector };
}

async function computeScreenCoords(tabId, frameId, localRect, frameHref) {
  const topRes = await chrome.scripting.executeScript({
    target: { tabId, frameIds: [0] },
    func: () => {
      const dpr = window.devicePixelRatio || 1;
      const chromeTop = Math.max(0, window.outerHeight - window.innerHeight);
      const chromeLeft = Math.max(0, Math.round((window.outerWidth - window.innerWidth) / 2));
      function collectIframes(root, out) {
        if (!root || !root.querySelectorAll) return;
        for (const fr of root.querySelectorAll("iframe")) {
          const rc = fr.getBoundingClientRect();
          if (rc.width >= 240 && rc.height >= 160) {
            out.push({
              src: fr.src || "",
              left: rc.left,
              top: rc.top,
              width: rc.width,
              height: rc.height,
            });
          }
        }
        for (const el of root.querySelectorAll("*")) {
          if (el.shadowRoot) collectIframes(el.shadowRoot, out);
        }
      }
      const iframes = [];
      collectIframes(document, iframes);
      return {
        screenX: window.screenX,
        screenY: window.screenY,
        chromeLeft,
        chromeTop,
        vpW: window.innerWidth || 1920,
        vpH: window.innerHeight || 1080,
        dpr,
        iframes,
      };
    },
  });
  const g = topRes && topRes[0] ? topRes[0].result : null;
  if (!g) return null;

  let cssX = 0;
  let cssY = 0;

  if (frameId === 0 && localRect) {
    cssX = localRect.left + localRect.width / 2;
    cssY = localRect.top + localRect.height / 2;
  } else {
    // Match iframe by src, hostname, or pick largest visible video iframe
    let targetIframe = null;
    if (frameHref) {
      const baseHref = String(frameHref).split("?")[0];
      targetIframe = g.iframes.find((f) => f.src && (f.src === frameHref || (baseHref && f.src.startsWith(baseHref))));
      if (!targetIframe) {
        try {
          const wantHost = new URL(frameHref).hostname.replace(/^www\./i, "").toLowerCase();
          if (wantHost) {
            targetIframe = g.iframes.find((f) => {
              try {
                return new URL(f.src).hostname.replace(/^www\./i, "").toLowerCase() === wantHost;
              } catch {
                return false;
              }
            });
          }
        } catch {}
      }
    }
    if (!targetIframe && g.iframes.length > 0) {
      g.iframes.sort((a, b) => b.width * b.height - a.width * a.height);
      targetIframe = g.iframes[0];
    }
    if (!targetIframe) return null;

    if (localRect && localRect.width > 0 && localRect.height > 0) {
      cssX = targetIframe.left + localRect.left + localRect.width / 2;
      cssY = targetIframe.top + localRect.top + localRect.height / 2;
    } else {
      cssX = targetIframe.left + targetIframe.width / 2;
      cssY = targetIframe.top + targetIframe.height / 2;
    }
  }

  const vpX = Math.max(1, Math.min(Math.max(1, (g.vpW || 1920) - 1), Math.round(cssX)));
  const vpY = Math.max(1, Math.min(Math.max(1, (g.vpH || 1080) - 1), Math.round(cssY)));
  const physX = Math.round((g.screenX + g.chromeLeft + cssX) * g.dpr);
  const physY = Math.round((g.screenY + g.chromeTop + cssY) * g.dpr);
  return { x: physX, y: physY, vpX, vpY };
}

// --- Injected page scripts (self-contained, run inside each frame) ---

function injectedScanFrame(filterQuery) {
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

  const videos = [];
  for (const v of queryAllDeep(document, "video")) {
    const rc = v.getBoundingClientRect();
    if (rc.width >= 80 && rc.height >= 60) {
      videos.push({
        paused: Boolean(v.paused),
        current_time: Math.round((v.currentTime || 0) * 10) / 10,
        duration: Number.isFinite(v.duration) ? Math.round(v.duration) : 0,
        muted: Boolean(v.muted),
        fullscreen: Boolean(document.fullscreenElement),
      });
    }
  }

  // Clear previous scan tags so stale IDs never linger
  for (const old of queryAllDeep(document, "[data-tars-id]")) {
    try {
      old.removeAttribute("data-tars-id");
    } catch {}
  }

  const isIframe = window !== window.top;
  const selectorList = [
    "a[href]",
    "button",
    "input",
    "textarea",
    "select",
    "option",
    "[contenteditable='true']",
    "[contenteditable='']",
    "[role='textbox']",
    "[role='button']",
    "[role='tab']",
    "[role='menuitem']",
    "[role='option']",
    "[onclick]",
    "[data-season]",
    "[data-episode]",
    "[data-seria]",
    "[data-series]",
    "[data-playlist]",
    "[data-num]",
    "[data-value]",
    "[data-id]",
    "[class*='season']",
    "[class*='episode']",
    "[class*='seria']",
    "[class*='playlist']",
    "[class*='pjs']",
    "li",
  ];
  if (isIframe) {
    selectorList.push("div", "span", "pjsdiv", "label");
  }
  const selector = selectorList.join(",");

  const nodes = queryAllDeep(document, selector);
  const elements = [];
  let nextId = 1;
  const seen = new Set();
  const seenTextPos = new Set();

  const tryAddElement = (el, { allowSpaCursor = false } = {}) => {
    if (elements.length >= 120) return;
    if (el.hasAttribute && el.hasAttribute("data-tars-id")) return;
    const rawTag = el.tagName.toLowerCase();
    const isEditable =
      el.isContentEditable ||
      el.getAttribute("contenteditable") === "true" ||
      el.getAttribute("contenteditable") === "" ||
      el.getAttribute("role") === "textbox";
    const tag = isEditable && rawTag !== "input" && rawTag !== "textarea" ? "textbox" : rawTag;

    // Filter noisy generic containers (li / div / span / pjsdiv / label / SPA clickable wrappers)
    if (allowSpaCursor || tag === "li" || tag === "div" || tag === "span" || tag === "pjsdiv" || tag === "label") {
      const maxChildren = allowSpaCursor ? 6 : 3;
      if (el.children && el.children.length > maxChildren) return;
      const style = window.getComputedStyle(el);
      const cls = String(el.className || "").toLowerCase();
      const hasPlayerAttr =
        el.hasAttribute("data-season") ||
        el.hasAttribute("data-episode") ||
        el.hasAttribute("data-seria") ||
        el.hasAttribute("data-series") ||
        el.hasAttribute("data-playlist") ||
        el.hasAttribute("data-num") ||
        el.hasAttribute("data-value") ||
        el.hasAttribute("onclick") ||
        /season|episode|seria|series|playlist|pjs|fullscreen|play/.test(cls);
      const isClickable = style.cursor === "pointer" || (!allowSpaCursor && hasPlayerAttr);
      if (!isClickable) return;
    }

    const rc = el.getBoundingClientRect();
    if (tag !== "option" && (rc.width < 8 || rc.height < 8)) return;
    if (tag !== "option" && (rc.bottom < -50 || rc.top > window.innerHeight + 1800)) return;

    const text = (
      el.getAttribute("aria-label") ||
      el.getAttribute("placeholder") ||
      el.getAttribute("data-placeholder") ||
      (tag === "option" ? el.textContent : el.innerText) ||
      el.getAttribute("title") ||
      el.value ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 80);

    if (!text && tag !== "input" && tag !== "textarea" && tag !== "select" && tag !== "textbox") return;
    if (tag === "input" && el.type === "hidden") return;

    const dedup = `${tag}|${text}|${Math.round(rc.left / 10)}|${Math.round(rc.top / 10)}`;
    const textPosDedup = `${text}|${Math.round(rc.left / 20)}|${Math.round(rc.top / 20)}`;
    if (seen.has(dedup) || (allowSpaCursor && text && seenTextPos.has(textPosDedup))) return;
    seen.add(dedup);
    if (text) seenTextPos.add(textPosDedup);

    const id = nextId++;
    el.setAttribute("data-tars-id", String(id));

    const clsMeta = String(el.className || "").toLowerCase();
    const isSeasonMeta = el.hasAttribute("data-season") || /season|сезон/i.test(clsMeta);
    const isEpMeta = el.hasAttribute("data-episode") || el.hasAttribute("data-seria") || el.hasAttribute("data-series") || el.hasAttribute("data-num") || /episode|seria|series|playlist/i.test(clsMeta);

    let extra = "";
    if (tag === "input") extra = el.type || "text";
    else if (tag === "textbox") extra = "contenteditable";
    else if (tag === "select") extra = `options:${el.options ? el.options.length : 0}`;
    else if (tag === "option" && el.selected) extra = "selected";
    else if (tag === "a" && el.href) extra = el.href.slice(0, 60);
    else if (isSeasonMeta) extra = "player-season";
    else if (isEpMeta) extra = "player-ep";
    else if (isIframe) extra = "player-ctrl";
    else if (allowSpaCursor) extra = "spa-btn";

    let score = 0;
    if (filterQuery) {
      const hay = `${text} ${extra}`.toLowerCase();
      if (hay.includes(filterQuery)) score += 10;
    }
    if (isIframe) score += 6;
    if (isIframe && /^\d{1,3}$/.test(text)) score += 8;
    if (tag === "textbox" || tag === "textarea" || tag === "input") score += 6;
    else if (tag === "select" || tag === "option" || tag === "button") score += 2;
    else if (allowSpaCursor) score += 1;
    if (/сезон|сери|эпизод|плейлист|season|episode|playlist|play|пуск|озвуч|fullscreen|экран|send|отправ|спроси|введите|prompt|message|услуг|запис|продолж|выбр/i.test(text)) score += 8;

    elements.push({ id, tag, text: text || `(${tag})`, extra, score });
  };

  for (const el of nodes) {
    tryAddElement(el);
    if (elements.length >= 120) break;
  }

  // SPA fallback (Angular/React widgets like YCLIENTS that use clickable <div>/custom elements without <button>/<a>)
  if (!isIframe && elements.length < 15) {
    const spaNodes = queryAllDeep(document, "div, span, li, label, [class*='btn'], [class*='card'], [class*='item'], [class*='service']");
    for (const el of spaNodes) {
      tryAddElement(el, { allowSpaCursor: true });
      if (elements.length >= 120) break;
    }
  }

  const iframes = [];
  if (!isIframe) {
    for (const fr of document.querySelectorAll("iframe")) {
      const frc = fr.getBoundingClientRect();
      if (frc.width >= 240 && frc.height >= 160) {
        iframes.push({
          src: (fr.src || "").slice(0, 120),
          top: Math.round(frc.top + window.scrollY),
          size: `${Math.round(frc.width)}x${Math.round(frc.height)}`,
        });
      }
    }
  }

  return { elements, videos, iframes };
}

function injectedClickDom(domId, physicalClick) {
  function findDeep(root, sel) {
    const direct = root.querySelector ? root.querySelector(sel) : null;
    if (direct) return direct;
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const node of all) {
      if (node.shadowRoot) {
        const hit = findDeep(node.shadowRoot, sel);
        if (hit) return hit;
      }
    }
    return null;
  }

  function buildStableSelector(node) {
    if (!node || !node.tagName) return "";
    const tag = node.tagName.toLowerCase();
    const esc = (v) => String(v || "").replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    try {
      if (node.id && /^[a-zA-Z_-][a-zA-Z0-9_-]{1,40}$/.test(node.id)) {
        const s = `#${node.id}`;
        if (document.querySelectorAll(s).length === 1) return s;
      }
      const name = node.getAttribute("name");
      if (name) {
        const s = `${tag}[name="${esc(name)}"]`;
        if (document.querySelectorAll(s).length === 1) return s;
      }
      for (const attr of ["placeholder", "aria-label", "data-select"]) {
        const val = node.getAttribute(attr);
        if (val && val.length <= 45) {
          const s = `${tag}[${attr}="${esc(val)}"]`;
          if (document.querySelectorAll(s).length === 1) return s;
        }
      }
      const clsList = Array.from(node.classList || []).filter((c) => c.length >= 2 && !/\d{4}|--/.test(c)).slice(0, 2);
      if (clsList.length > 0) {
        const s = `${tag}.${clsList.join(".")}`.slice(0, 120);
        if (document.querySelectorAll(s).length === 1) return s;
      }
    } catch {}
    return "";
  }

  const el = findDeep(document, `[data-tars-id="${domId}"]`);
  if (!el) return { ok: false, error: `DOM-элемент ${domId} не найден (сделай browser_scan_page заново).` };
  const cssSelector = buildStableSelector(el);

  try {
    el.scrollIntoView({ behavior: "instant", block: "center", inline: "center" });
  } catch {}

  const rc = el.getBoundingClientRect();
  const rect = { left: rc.left, top: rc.top, width: rc.width, height: rc.height };
  const label = (el.innerText || el.getAttribute("aria-label") || el.value || el.tagName).toString().trim().slice(0, 60);

  if (!physicalClick) {
    if (el.tagName.toLowerCase() === "option" && el.parentElement && el.parentElement.tagName.toLowerCase() === "select") {
      const sel = el.parentElement;
      sel.value = el.value;
      sel.dispatchEvent(new Event("input", { bubbles: true }));
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      const link = el.closest ? el.closest("a[target]") : null;
      if (link && (link.getAttribute("target") || "").toLowerCase() === "_blank") {
        link.setAttribute("target", "_self");
      }
      el.focus?.();
      try {
        el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerType: "mouse" }));
      } catch {}
      el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
      try {
        el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerType: "mouse" }));
      } catch {}
      el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
      el.click();
    }
  }

  return { ok: true, label, rect, css_selector: cssSelector, frame_href: window.location.href };
}

function injectedTypeDom(domId, text, pressEnter) {
  function findDeep(root, sel) {
    const direct = root.querySelector ? root.querySelector(sel) : null;
    if (direct) return direct;
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const node of all) {
      if (node.shadowRoot) {
        const hit = findDeep(node.shadowRoot, sel);
        if (hit) return hit;
      }
    }
    return null;
  }

  function buildStableSelector(node) {
    if (!node || !node.tagName) return "";
    const tag = node.tagName.toLowerCase();
    const esc = (v) => String(v || "").replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    try {
      if (node.id && /^[a-zA-Z_-][a-zA-Z0-9_-]{1,40}$/.test(node.id)) {
        const s = `#${node.id}`;
        if (document.querySelectorAll(s).length === 1) return s;
      }
      const name = node.getAttribute("name");
      if (name) {
        const s = `${tag}[name="${esc(name)}"]`;
        if (document.querySelectorAll(s).length === 1) return s;
      }
      for (const attr of ["placeholder", "aria-label"]) {
        const val = node.getAttribute(attr);
        if (val && val.length <= 45) {
          const s = `${tag}[${attr}="${esc(val)}"]`;
          if (document.querySelectorAll(s).length === 1) return s;
        }
      }
      const clsList = Array.from(node.classList || []).filter((c) => c.length >= 2 && !/\d{4}|--/.test(c)).slice(0, 2);
      if (clsList.length > 0) {
        const s = `${tag}.${clsList.join(".")}`.slice(0, 120);
        if (document.querySelectorAll(s).length === 1) return s;
      }
    } catch {}
    return "";
  }

  const el = findDeep(document, `[data-tars-id="${domId}"]`);
  if (!el) return { ok: false, error: `Поле ввода ${domId} не найдено.` };
  const cssSelector = buildStableSelector(el);

  try {
    el.scrollIntoView({ behavior: "instant", block: "center" });
  } catch {}
  el.focus();

  const tag = el.tagName.toLowerCase();
  const isContentEditable =
    el.isContentEditable ||
    el.getAttribute("contenteditable") === "true" ||
    el.getAttribute("contenteditable") === "" ||
    el.getAttribute("role") === "textbox";

  if (isContentEditable && tag !== "input" && tag !== "textarea") {
    try {
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(el);
      sel.removeAllRanges();
      sel.addRange(range);
      if (!document.execCommand("insertText", false, text)) {
        el.textContent = text;
        el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text, inputType: "insertText" }));
      }
    } catch {
      el.textContent = text;
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }
  } else {
    const proto = tag === "textarea"
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) {
      setter.call(el, text);
    } else {
      el.value = text;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  if (pressEnter) {
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
    el.dispatchEvent(new KeyboardEvent("keypress", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
    if (el.form) {
      try {
        el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
      } catch {}
    }
  }

  return { ok: true, typed: text, submitted: pressEnter, css_selector: cssSelector, mode: isContentEditable ? "contenteditable" : tag };
}

function injectedRunSelector(selector, action, text, pressEnter) {
  function findDeep(root, sel) {
    const direct = root.querySelector ? root.querySelector(sel) : null;
    if (direct) return direct;
    const all = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const node of all) {
      if (node.shadowRoot) {
        const hit = findDeep(node.shadowRoot, sel);
        if (hit) return hit;
      }
    }
    return null;
  }

  let el = null;
  try {
    el = findDeep(document, selector);
  } catch {
    return { ok: false, reason: "invalid_selector" };
  }
  if (!el) return { ok: false, reason: "selector_not_found" };

  try {
    el.scrollIntoView({ behavior: "instant", block: "center", inline: "center" });
  } catch {}
  el.focus?.();

  if (action === "type") {
    const tag = el.tagName.toLowerCase();
    const isContentEditable =
      el.isContentEditable ||
      el.getAttribute("contenteditable") === "true" ||
      el.getAttribute("contenteditable") === "" ||
      el.getAttribute("role") === "textbox";
    if (isContentEditable && tag !== "input" && tag !== "textarea") {
      try {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
        if (!document.execCommand("insertText", false, text)) {
          el.textContent = text;
          el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text, inputType: "insertText" }));
        }
      } catch {
        el.textContent = text;
        el.dispatchEvent(new Event("input", { bubbles: true }));
      }
    } else {
      const proto = tag === "textarea" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(el, text);
      else el.value = text;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (pressEnter) {
      el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
      el.dispatchEvent(new KeyboardEvent("keypress", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
      el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
      if (el.form) {
        try {
          el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
        } catch {}
      }
    }
    return { ok: true, typed: text, submitted: pressEnter, css_selector: selector, frame_href: window.location.href };
  }

  const link = el.closest ? el.closest("a[target]") : null;
  if (link && (link.getAttribute("target") || "").toLowerCase() === "_blank") {
    link.setAttribute("target", "_self");
  }
  try { el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
  el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
  try { el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, pointerType: "mouse" })); } catch {}
  el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
  el.click();
  return { ok: true, css_selector: selector, frame_href: window.location.href };
}
