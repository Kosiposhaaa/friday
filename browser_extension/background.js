importScripts("dom_scanner.js", "player_agent.js", "form_agent.js", "music_agent.js");

const WS_URL = "ws://127.0.0.1:18765";
let ws = null;
let reconnectTimer = null;

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, 2000);
}

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  try {
    ws = new WebSocket(WS_URL);
  } catch (err) {
    scheduleReconnect();
    return;
  }

  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "hello", client: "friday-browser-bridge", version: "1.6.0" }));
  };

  ws.onmessage = async (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (!msg || !msg.id || !msg.cmd) return;

    try {
      const data = await handleCommand(msg.cmd, msg.params || {});
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ id: msg.id, ok: true, data }));
      }
    } catch (err) {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ id: msg.id, ok: false, error: String(err && err.message ? err.message : err) }));
      }
    }
  };

  ws.onclose = () => {
    ws = null;
    scheduleReconnect();
  };

  ws.onerror = () => {
    try {
      ws.close();
    } catch {}
  };
}

// Keep MV3 service worker alive while browser is open
chrome.alarms.create("tars-keepalive", { periodInMinutes: 0.4 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "tars-keepalive") {
    connect();
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: "ping", ts: Date.now() }));
      } catch {}
    }
  }
});

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();

async function getActiveTab(tabId) {
  if (typeof tabId === "number" && tabId > 0) {
    return await chrome.tabs.get(tabId);
  }
  const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (tabs && tabs.length > 0) return tabs[0];
  const anyActive = await chrome.tabs.query({ active: true });
  if (anyActive && anyActive.length > 0) return anyActive[0];
  throw new Error("Нет активной вкладки в браузере.");
}

async function waitForTabComplete(tabId, timeoutMs = 2500) {
  if (!tabId) return;
  try {
    const cur = await chrome.tabs.get(tabId);
    if (cur && cur.status === "complete") return;
  } catch {
    return;
  }
  await new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(onUpdated);
      setTimeout(resolve, 150);
    };
    const onUpdated = (updatedId, changeInfo) => {
      if (updatedId === tabId && changeInfo && changeInfo.status === "complete") {
        finish();
      }
    };
    const timer = setTimeout(finish, Math.max(400, Math.min(8000, timeoutMs)));
    chrome.tabs.onUpdated.addListener(onUpdated);
    chrome.tabs.get(tabId).then((t) => {
      if (t && t.status === "complete") finish();
    }).catch(finish);
  });
}

async function withDebugger(tabId, fn) {
  if (!chrome.debugger || !tabId) return null;
  const target = { tabId };
  let attached = false;
  try {
    await chrome.debugger.attach(target, "1.3");
    attached = true;
  } catch {
    return null;
  }
  const sendCmd = (method, params = {}) => chrome.debugger.sendCommand(target, method, params);
  try {
    return await fn(sendCmd);
  } finally {
    if (attached) {
      try {
        await chrome.debugger.detach(target);
      } catch {}
    }
  }
}

async function cdpTrustedClick(sendCmd, x, y, clickCount = 1) {
  const vx = Math.max(1, Math.round(x));
  const vy = Math.max(1, Math.round(y));
  const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));
  await sendCmd("Input.dispatchMouseEvent", { type: "mouseMoved", x: vx, y: vy });
  const totalClicks = Math.max(1, Number(clickCount) || 1);
  if (totalClicks >= 2) {
    await sendCmd("Input.dispatchMouseEvent", { type: "mousePressed", x: vx, y: vy, button: "left", clickCount: 1 });
    await sendCmd("Input.dispatchMouseEvent", { type: "mouseReleased", x: vx, y: vy, button: "left", clickCount: 1 });
    await sleep(40);
    await sendCmd("Input.dispatchMouseEvent", { type: "mousePressed", x: vx, y: vy, button: "left", clickCount: 2 });
    await sendCmd("Input.dispatchMouseEvent", { type: "mouseReleased", x: vx, y: vy, button: "left", clickCount: 2 });
    return;
  }
  await sendCmd("Input.dispatchMouseEvent", { type: "mousePressed", x: vx, y: vy, button: "left", clickCount: 1 });
  await sendCmd("Input.dispatchMouseEvent", { type: "mouseReleased", x: vx, y: vy, button: "left", clickCount: 1 });
}

async function cdpTrustedKey(sendCmd, key = "f") {
  const upper = String(key || "f").toUpperCase();
  const vk = upper.charCodeAt(0);
  const code = "Key" + upper;
  await sendCmd("Input.dispatchKeyEvent", {
    type: "keyDown",
    key,
    code,
    windowsVirtualKeyCode: vk,
    nativeVirtualKeyCode: vk,
  });
  await sendCmd("Input.dispatchKeyEvent", {
    type: "keyUp",
    key,
    code,
    windowsVirtualKeyCode: vk,
    nativeVirtualKeyCode: vk,
  });
}

async function handleOpenTab(params) {
  const targetUrl = String(params.url || "").trim();
  const reuseSameDomain = params.reuse_same_domain !== false;
  const forceNewTab = Boolean(params.force_new_tab);
  const waitLoad = Boolean(params.wait_load);

  const normUrl = (u) => String(u || "").trim().replace(/\/+$/, "");
  const getHost = (u) => {
    try {
      return new URL(u).hostname.replace(/^www\./i, "").toLowerCase();
    } catch {
      return "";
    }
  };
  const isEmptyTabUrl = (u) => {
    const low = String(u || "").toLowerCase();
    return (
      !low ||
      low === "about:blank" ||
      low.startsWith("chrome://newtab") ||
      low.startsWith("brave://newtab") ||
      low.startsWith("edge://newtab") ||
      low.startsWith("browser://newtab") ||
      low.startsWith("opera://startpage") ||
      low.startsWith("vivaldi://startpage")
    );
  };

  const tabs = await chrome.tabs.query({});
  const targetNorm = normUrl(targetUrl);
  const targetHost = getHost(targetUrl);

  let activeTab = null;
  try {
    activeTab = await getActiveTab(0);
  } catch {}

  if (!forceNewTab && targetUrl) {
    // 1. Exact URL match -> switch without reloading or duplicating
    const exactMatch = tabs.find((t) => normUrl(t.url) === targetNorm);
    if (exactMatch) {
      await chrome.tabs.update(exactMatch.id, { active: true });
      if (exactMatch.windowId) {
        await chrome.windows.update(exactMatch.windowId, { focused: true });
      }
      if (waitLoad) await waitForTabComplete(exactMatch.id, 2500);
      return { status: "switched_existing", tab_id: exactMatch.id, url: exactMatch.url };
    }

    // 2. Same domain match -> reuse tab cleanly in place (active tab first)
    if (reuseSameDomain && targetHost) {
      const domainCandidates = tabs.filter((t) => getHost(t.url) === targetHost);
      const domainTab =
        (activeTab && domainCandidates.find((t) => t.id === activeTab.id)) ||
        domainCandidates[0];
      if (domainTab) {
        await chrome.tabs.update(domainTab.id, { url: targetUrl, active: true });
        if (domainTab.windowId) {
          await chrome.windows.update(domainTab.windowId, { focused: true });
        }
        if (waitLoad) await waitForTabComplete(domainTab.id, 2500);
        return { status: "reused_domain_tab", tab_id: domainTab.id, url: targetUrl };
      }
    }

    // 3. Empty New Tab -> reuse instead of leaving blank tabs around
    if (activeTab && isEmptyTabUrl(activeTab.url)) {
      await chrome.tabs.update(activeTab.id, { url: targetUrl, active: true });
      if (activeTab.windowId) {
        await chrome.windows.update(activeTab.windowId, { focused: true });
      }
      if (waitLoad) await waitForTabComplete(activeTab.id, 2500);
      return { status: "reused_newtab", tab_id: activeTab.id, url: targetUrl };
    }
  }

  const tab = await chrome.tabs.create({ url: targetUrl, active: true });
  if (tab && tab.windowId) {
    await chrome.windows.update(tab.windowId, { focused: true });
  }
  if (waitLoad && tab && tab.id) await waitForTabComplete(tab.id, 2500);
  return { status: "opened", tab_id: tab.id, url: targetUrl };
}

const COMMAND_HANDLERS = {
  open_tab: handleOpenTab,
  inspect_player: handleInspectPlayer,
  control_video: handleControlVideo,
  select_player_episode: handleSelectPlayerEpisode,
  open_video_index: handleOpenVideoIndex,
  scan_page: handleScanPage,
  scroll_page: handleScrollPage,
  click_dom: handleClickDom,
  type_dom: handleTypeDom,
  read_text: handleReadText,
  scan_axtree: handleScanAxTree,
  run_selector: handleRunSelector,
  inspect_forms: handleInspectForms,
  fill_form: handleFillForm,
  select_option: handleSelectOption,
  capture_tab: handleCaptureTab,
  click_text: handleClickText,
  locate_text: handleLocateText,
  click_point: handleClickPoint,
  click_mark: handleClickMark,
  music_status: handleMusicStatus,
  music_control: handleMusicControl,
  music_play: handleMusicPlay,
};

async function handleCommand(cmd, params) {
  if (cmd === "reload_extension") {
    setTimeout(() => {
      try {
        chrome.runtime.reload();
      } catch {}
    }, 150);
    return { status: "reloading" };
  }
  if (cmd === "list_tabs") {
    const tabs = await chrome.tabs.query({});
    return {
      count: tabs.length,
      tabs: tabs.map((t) => ({
        id: t.id,
        windowId: t.windowId,
        active: Boolean(t.active),
        pinned: Boolean(t.pinned),
        audible: Boolean(t.audible),
        title: (t.title || "").slice(0, 100),
        url: (t.url || "").slice(0, 180),
      })),
    };
  }
  if (cmd === "switch_tab") {
    const tab = await chrome.tabs.update(Number(params.tab_id), { active: true });
    if (tab && tab.windowId) {
      await chrome.windows.update(tab.windowId, { focused: true });
    }
    return { status: "switched", tab_id: tab.id, title: tab.title, url: tab.url };
  }
  if (cmd === "close_tab") {
    const targetId = Number(params.tab_id);
    const tab = await chrome.tabs.get(targetId);
    if (tab && tab.pinned) {
      return {
        status: "protected",
        tab_id: targetId,
        error: "Эта вкладка закреплена — закрывать закреплённые вкладки запрещено.",
      };
    }
    await chrome.tabs.remove(targetId);
    return { status: "closed", tab_id: targetId };
  }
  if (cmd === "reload_tab") {
    const tab = await getActiveTab(params.tab_id);
    await chrome.tabs.reload(tab.id);
    return { status: "ok", tab_id: tab.id, title: tab.title || "", url: tab.url || "" };
  }
  if (cmd === "mute_tab") {
    const tab = await getActiveTab(params.tab_id);
    const curMuted = Boolean(tab.mutedInfo && tab.mutedInfo.muted);
    const targetMuted = params.mute === null || params.mute === undefined ? !curMuted : Boolean(params.mute);
    await chrome.tabs.update(tab.id, { muted: targetMuted });
    return { status: "ok", tab_id: tab.id, muted: targetMuted, title: tab.title || "" };
  }

  const handler = COMMAND_HANDLERS[cmd];
  if (handler) {
    return handler(params);
  }
  throw new Error(`Неизвестная команда: ${cmd}`);
}
