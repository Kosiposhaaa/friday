/**
 * Modular Form, Set-of-Mark & Vision Agent for Friday Browser Bridge (MV3 Service Worker module).
 * Handles inspect_forms, fill_form, select_option, capture_tab (with SoM marks), click_text, click_point, and click_mark.
 */

async function handleCaptureTab(params) {
  const tab = await getActiveTab(params.tab_id);
  if (!tab.active) {
    await chrome.tabs.update(tab.id, { active: true });
    await new Promise((rv) => setTimeout(rv, 120));
  }

  const annotateSom = params.annotate_som !== false;
  const marks = [];
  let somApplied = false;

  if (annotateSom) {
    try {
      const probeRes = await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: () => (window === window.top ? 0 : 1),
      });
      const frameIds = Array.from(
        new Set((probeRes || []).map((r) => Number(r.frameId)).filter((id) => Number.isFinite(id)))
      ).sort((a, b) => (a === 0 ? -1 : b === 0 ? 1 : a - b));

      let nextId = 1;
      const maxMarks = 65;
      for (const fid of frameIds) {
        if (nextId > maxMarks) break;
        try {
          const mRes = await chrome.scripting.executeScript({
            target: { tabId: tab.id, frameIds: [fid] },
            func: injectedMarkSomFrame,
            args: [nextId, maxMarks - nextId + 1],
          });
          const out = mRes && mRes[0] ? mRes[0].result : null;
          if (out && Array.isArray(out.marks)) {
            marks.push(...out.marks);
            nextId = Number(out.next_id || nextId);
            somApplied = true;
          }
        } catch {}
      }
      if (somApplied) {
        await new Promise((rv) => setTimeout(rv, 55));
      }
    } catch {}
  }

  let dataUrl = "";
  try {
    dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, {
      format: "jpeg",
      quality: 74,
    });
  } finally {
    if (somApplied) {
      try {
        await chrome.scripting.executeScript({
          target: { tabId: tab.id, allFrames: true },
          func: injectedClearSomOverlay,
        });
      } catch {}
    }
  }

  const imageB64 = String(dataUrl || "").replace(/^data:image\/\w+;base64,/i, "");
  const marksText = marks.map((m) => `[${m.id}] ${m.tag} "${m.text}"`).join("\n");
  return {
    status: "ok",
    tab_id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    image_b64: imageB64,
    marks_count: marks.length,
    marks_text: marksText,
  };
}

function injectedMarkSomFrame(startId, maxCount) {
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

  try {
    const oldLayer = document.getElementById("__friday_som_layer__");
    if (oldLayer) oldLayer.remove();
  } catch {}
  for (const oldEl of queryAllDeep(document, "[data-friday-som]")) {
    try { oldEl.removeAttribute("data-friday-som"); } catch {}
  }

  const limit = Math.max(0, Number(maxCount || 0));
  if (limit <= 0 || !document.body) {
    return { next_id: Number(startId || 1), marks: [] };
  }

  const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement.clientHeight || 720;
  const isVisibleInVp = (el) => {
    const rc = el.getBoundingClientRect();
    if (rc.width < 10 || rc.height < 10 || rc.width > 960 || rc.height > 320) return null;
    if (rc.right <= 2 || rc.bottom <= 2 || rc.left >= vw - 2 || rc.top >= vh - 2) return null;
    const cs = window.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0" || cs.pointerEvents === "none") {
      return null;
    }
    return rc;
  };

  const baseSel = [
    "a[href]",
    "button",
    "input:not([type='hidden'])",
    "textarea",
    "select",
    "[role='button']",
    "[role='link']",
    "[role='tab']",
    "[role='option']",
    "[role='menuitem']",
    "[onclick]",
  ].join(",");

  const candSet = new Set();
  const candidates = [];
  for (const el of queryAllDeep(document, baseSel)) {
    if (!candSet.has(el)) {
      candSet.add(el);
      candidates.push(el);
    }
  }
  for (const el of queryAllDeep(document, "div, span, li, label")) {
    if (candSet.has(el) || (el.children && el.children.length > 8)) continue;
    const cs = window.getComputedStyle(el);
    if (cs.cursor === "pointer") {
      candSet.add(el);
      candidates.push(el);
    }
  }

  const layer = document.createElement("div");
  layer.id = "__friday_som_layer__";
  layer.style.cssText =
    "position:fixed;inset:0;pointer-events:none;z-index:2147483647;margin:0;padding:0;";

  let nextId = Number(startId || 1);
  const placedCenters = [];
  const marks = [];

  for (const el of candidates) {
    if (marks.length >= limit) break;
    const rc = isVisibleInVp(el);
    if (!rc) continue;

    const cx = rc.left + rc.width / 2;
    const cy = rc.top + rc.height / 2;
    if (placedCenters.some(([px, py]) => Math.abs(px - cx) < 10 && Math.abs(py - cy) < 10)) {
      continue;
    }

    const rawTag = el.tagName.toLowerCase();
    const text = (
      el.getAttribute("aria-label") ||
      el.getAttribute("placeholder") ||
      el.innerText ||
      el.textContent ||
      el.getAttribute("title") ||
      el.value ||
      ""
    )
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 60);
    if (!text && rawTag !== "input" && rawTag !== "textarea" && rawTag !== "select") {
      continue;
    }

    const id = nextId++;
    el.setAttribute("data-friday-som", String(id));
    placedCenters.push([cx, cy]);
    marks.push({ id, tag: rawTag, text: text || `(${rawTag})` });

    const badge = document.createElement("span");
    badge.textContent = String(id);
    const leftPx = Math.max(2, Math.min(vw - 24, Math.round(rc.left)));
    const topPx = Math.max(2, Math.min(vh - 18, Math.round(rc.top)));
    badge.style.cssText =
      `position:fixed;left:${leftPx}px;top:${topPx}px;` +
      "background:#111114;color:#ffffff;border:1.5px solid #facc15;border-radius:4px;" +
      "font:700 11px/1 monospace;padding:2px 4px;box-shadow:0 1px 4px rgba(0,0,0,.65);";
    layer.appendChild(badge);
  }

  if (marks.length > 0) {
    (document.documentElement || document.body).appendChild(layer);
  }
  return { next_id: nextId, marks };
}

function injectedClearSomOverlay() {
  try {
    const layer = document.getElementById("__friday_som_layer__");
    if (layer) layer.remove();
  } catch {}
}

async function handleInspectForms(params) {
  const tab = await getActiveTab(params.tab_id);
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedInspectForms,
  });

  const fields = [];
  for (const r of results || []) {
    if (!r || !Array.isArray(r.result)) continue;
    const fid = r.frameId;
    for (const f of r.result) {
      fields.push({
        ref: `${fid}:${f.id}`,
        frame_id: fid,
        tag: f.tag,
        type: f.type,
        kind: f.kind,
        label: f.label,
        required: Boolean(f.required),
        value: f.value,
        checked: f.checked,
        options: f.options || [],
      });
    }
  }

  return {
    tab_id: tab.id,
    title: tab.title || "",
    url: tab.url || "",
    frames_scanned: (results || []).length,
    total_fields: fields.length,
    fields,
  };
}

async function handleFillForm(params) {
  const tab = await getActiveTab(params.tab_id);
  const values = params.values && typeof params.values === "object" ? params.values : {};
  const checkConsents = Boolean(params.check_consents);

  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedFillForm,
    args: [values, checkConsents],
  });

  const filled = [];
  const missingRequired = [];
  let skippedCount = 0;

  for (const r of results || []) {
    if (!r || !r.result) continue;
    const fid = r.frameId;
    for (const item of r.result.filled || []) {
      filled.push({
        ref: `${fid}:${item.id}`,
        kind: item.kind,
        label: item.label,
        value: item.value,
      });
    }
    for (const miss of r.result.missing_required || []) {
      missingRequired.push({
        ref: `${fid}:${miss.id}`,
        kind: miss.kind,
        label: miss.label,
      });
    }
    skippedCount += Number(r.result.skipped_count || 0);
  }

  return {
    status: "ok",
    tab_id: tab.id,
    filled,
    missing_required: missingRequired,
    skipped_count: skippedCount,
  };
}

async function handleSelectOption(params) {
  const tab = await getActiveTab(params.tab_id);
  const frameId = Number(params.frame_id || 0);
  const fieldId = Number(params.field_id || 0);
  const value = String(params.value || "").trim();
  if (!fieldId || !value) {
    return { status: "error", error: "Укажи element_ref и value для выбора опции." };
  }

  const execRes = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [frameId] },
    func: injectedSelectOption,
    args: [fieldId, value],
  });
  const out = execRes && execRes[0] ? execRes[0].result : null;
  if (!out || !out.ok) {
    return { status: "error", tab_id: tab.id, error: (out && out.error) || "Опция не найдена." };
  }
  return { status: "ok", tab_id: tab.id, ref: `${frameId}:${fieldId}`, ...out };
}

function injectedInspectForms() {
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

  function isVisible(el) {
    const rc = el.getBoundingClientRect();
    if (rc.width < 4 || rc.height < 4) return false;
    const cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  }

  function readLabel(el) {
    const parts = [];
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.textContent) parts.push(lbl.textContent);
      } catch {}
    }
    const wrapLabel = el.closest("label");
    if (wrapLabel && wrapLabel.textContent) parts.push(wrapLabel.textContent);
    for (const attr of ["aria-label", "placeholder", "title", "data-label"]) {
      const v = el.getAttribute(attr);
      if (v) parts.push(v);
    }
    if (parts.length === 0 && el.parentElement) {
      const sib = el.parentElement.querySelector("label, [class*='label' i], [class*='title' i]");
      if (sib && sib !== el && sib.textContent) parts.push(sib.textContent);
    }
    return parts.join(" ").replace(/\s+/g, " ").trim().slice(0, 90);
  }

  function classifyKind(el, tag, type, label) {
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    const hay = `${type} ${ac} ${el.name || ""} ${el.id || ""} ${label}`.toLowerCase();
    if (tag === "select" || el.getAttribute("role") === "combobox") {
      if (/город|city/.test(hay)) return "city";
      return "select";
    }
    if (type === "checkbox") return "checkbox";
    if (type === "radio") return "radio";
    if (type === "tel" || ac.includes("tel") || /телефон|phone|mobile|мобил/.test(hay)) return "phone";
    if (type === "email" || ac.includes("email") || /e-?mail|почт|ем[еэ]йл/.test(hay)) return "email";
    if (type === "date" || ac.includes("bday") || /рожд|birth|dob|дата рождения/.test(hay)) return "birth_date";
    if (ac === "given-name" || /(?:^|\s|_)имя(?:\s|_|$)|first.?name/.test(hay)) return "first_name";
    if (ac === "family-name" || /фамили|last.?name|surname/.test(hay)) return "last_name";
    if (ac === "name" || /фио|full.?name|ваше имя|контактное лицо|клиент/.test(hay)) return "full_name";
    if (/город|city/.test(hay)) return "city";
    if (/адрес|улиц|address|street|доставк/.test(hay)) return "address";
    if (tag === "textarea" || /коммент|пожелан|note|comment|сообщен|примеч/.test(hay)) return "comment";
    if (/имя/.test(hay)) return "first_name";
    return "text";
  }

  for (const old of queryAllDeep(document, "[data-tars-form-id]")) {
    try { old.removeAttribute("data-tars-form-id"); } catch {}
  }

  const nodes = queryAllDeep(
    document,
    'input, textarea, select, [role="combobox"], [contenteditable="true"], [contenteditable=""]'
  );
  const fields = [];
  let nextId = 1;

  for (const el of nodes) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || tag).toLowerCase();
    if (["hidden", "submit", "button", "image", "reset", "file"].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    if (!isVisible(el)) continue;

    const fid = nextId++;
    el.setAttribute("data-tars-form-id", String(fid));
    if (!el.hasAttribute("data-tars-id")) {
      el.setAttribute("data-tars-id", String(fid));
    }

    const label = readLabel(el);
    const kind = classifyKind(el, tag, type, label);
    const required = Boolean(el.required || el.getAttribute("aria-required") === "true" || /\*/.test(label));
    let val = "";
    if (tag === "select") {
      val = el.options[el.selectedIndex]?.textContent?.trim() || "";
    } else if (tag === "input" || tag === "textarea") {
      val = String(el.value || "").trim();
    } else {
      val = String(el.textContent || "").trim();
    }

    const options =
      tag === "select"
        ? Array.from(el.options)
            .slice(0, 25)
            .map((o) => String(o.textContent || o.value || "").trim())
            .filter(Boolean)
        : [];

    fields.push({
      id: fid,
      tag,
      type,
      kind,
      label: label || el.name || el.id || kind,
      required,
      value: val.slice(0, 120),
      checked: type === "checkbox" || type === "radio" ? Boolean(el.checked) : undefined,
      options,
    });
  }
  return fields;
}

function injectedFillForm(valuesMap, checkConsents) {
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

  function isVisible(el) {
    const rc = el.getBoundingClientRect();
    if (rc.width < 4 || rc.height < 4) return false;
    const cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
  }

  function readLabel(el) {
    const parts = [];
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.textContent) parts.push(lbl.textContent);
      } catch {}
    }
    const wrapLabel = el.closest("label");
    if (wrapLabel && wrapLabel.textContent) parts.push(wrapLabel.textContent);
    for (const attr of ["aria-label", "placeholder", "title", "data-label"]) {
      const v = el.getAttribute(attr);
      if (v) parts.push(v);
    }
    return parts.join(" ").replace(/\s+/g, " ").trim().slice(0, 90);
  }

  function classifyKind(el, tag, type, label) {
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    const hay = `${type} ${ac} ${el.name || ""} ${el.id || ""} ${label}`.toLowerCase();
    if (tag === "select" || el.getAttribute("role") === "combobox") return /город|city/.test(hay) ? "city" : "select";
    if (type === "checkbox") return "checkbox";
    if (type === "radio") return "radio";
    if (type === "tel" || ac.includes("tel") || /телефон|phone|mobile|мобил/.test(hay)) return "phone";
    if (type === "email" || ac.includes("email") || /e-?mail|почт|ем[еэ]йл/.test(hay)) return "email";
    if (type === "date" || ac.includes("bday") || /рожд|birth|dob|дата рождения/.test(hay)) return "birth_date";
    if (ac === "given-name" || /(?:^|\s|_)имя(?:\s|_|$)|first.?name/.test(hay)) return "first_name";
    if (ac === "family-name" || /фамили|last.?name|surname/.test(hay)) return "last_name";
    if (ac === "name" || /фио|full.?name|ваше имя|контактное лицо|клиент/.test(hay)) return "full_name";
    if (/город|city/.test(hay)) return "city";
    if (/адрес|улиц|address|street|доставк/.test(hay)) return "address";
    if (tag === "textarea" || /коммент|пожелан|note|comment|сообщен|примеч/.test(hay)) return "comment";
    if (/имя/.test(hay)) return "first_name";
    return "text";
  }

  function setNativeValue(el, val) {
    const tag = el.tagName.toLowerCase();
    const proto = tag === "textarea" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && typeof desc.set === "function") {
      desc.set.call(el, val);
    } else {
      el.value = val;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
  }

  const normalizedValues = {};
  for (const [k, v] of Object.entries(valuesMap || {})) {
    normalizedValues[String(k).trim()] = String(v ?? "");
  }

  const nodes = queryAllDeep(document, "[data-tars-form-id], input, textarea, select");
  const seenEls = new Set();
  const filled = [];
  const missingRequired = [];
  let skippedCount = 0;

  for (const el of nodes) {
    if (seenEls.has(el)) continue;
    seenEls.add(el);
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || tag).toLowerCase();
    if (["hidden", "submit", "button", "image", "reset", "file"].includes(type)) continue;
    if (el.disabled || el.readOnly || !isVisible(el)) continue;

    const fid = Number(el.getAttribute("data-tars-form-id") || el.getAttribute("data-tars-id") || 0);
    const label = readLabel(el);
    const kind = classifyKind(el, tag, type, label);
    const required = Boolean(el.required || el.getAttribute("aria-required") === "true" || /\*/.test(label));

    let chosenVal = null;
    for (const [refKey, refVal] of Object.entries(normalizedValues)) {
      if (fid > 0 && refKey.endsWith(`:${fid}`)) {
        chosenVal = refVal;
        break;
      }
    }
    if (chosenVal === null && normalizedValues[kind]) {
      chosenVal = normalizedValues[kind];
    }
    if (chosenVal === null && kind === "first_name" && normalizedValues.full_name) {
      chosenVal = normalizedValues.full_name;
    }
    if (chosenVal === null && kind === "full_name" && normalizedValues.first_name) {
      chosenVal = normalizedValues.first_name;
    }

    if (type === "checkbox") {
      const isConsent = /соглас|оферт|конфиденц|политик|персональн|privacy|terms|consent/i.test(label);
      if (checkConsents && isConsent && !el.checked) {
        el.click();
        filled.push({ id: fid, kind, label: label || "checkbox", value: "checked" });
      } else {
        skippedCount++;
      }
      continue;
    }

    if (!chosenVal) {
      const curVal = tag === "select" ? el.value : String(el.value || el.textContent || "").trim();
      if (required && !curVal) {
        missingRequired.push({ id: fid, kind, label: label || kind });
      } else {
        skippedCount++;
      }
      continue;
    }

    try {
      el.focus();
    } catch {}

    if (tag === "select") {
      const needle = chosenVal.toLowerCase();
      const opt =
        Array.from(el.options).find((o) => String(o.textContent || "").trim().toLowerCase() === needle) ||
        Array.from(el.options).find((o) => String(o.textContent || "").toLowerCase().includes(needle)) ||
        Array.from(el.options).find((o) => String(o.value || "").trim().toLowerCase() === needle);
      if (opt) {
        el.value = opt.value;
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        filled.push({ id: fid, kind, label: label || kind, value: opt.textContent?.trim() || opt.value });
      } else {
        skippedCount++;
      }
      continue;
    }

    if (tag === "input" || tag === "textarea") {
      setNativeValue(el, chosenVal);
      filled.push({
        id: fid,
        kind,
        label: label || kind,
        value: type === "password" ? "[скрыто]" : chosenVal,
      });
    } else if (el.isContentEditable) {
      el.textContent = chosenVal;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      filled.push({ id: fid, kind, label: label || kind, value: chosenVal });
    }
  }

  return { filled, missing_required: missingRequired, skipped_count: skippedCount };
}

async function injectedSelectOption(fieldId, targetValue) {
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

  const sleep = (ms) => new Promise((rv) => setTimeout(rv, ms));
  const el =
    findDeep(document, `[data-tars-form-id="${fieldId}"]`) ||
    findDeep(document, `[data-tars-id="${fieldId}"]`);
  if (!el) return { ok: false, error: `Поле ${fieldId} не найдено.` };

  const needle = String(targetValue || "").trim().toLowerCase();
  const tag = el.tagName.toLowerCase();

  if (tag === "select") {
    const opt =
      Array.from(el.options).find((o) => String(o.textContent || "").trim().toLowerCase() === needle) ||
      Array.from(el.options).find((o) => String(o.textContent || "").toLowerCase().includes(needle)) ||
      Array.from(el.options).find((o) => String(o.value || "").trim().toLowerCase() === needle);
    if (!opt) return { ok: false, error: `Вариант '${targetValue}' в списке не найден.` };
    el.value = opt.value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { ok: true, selected: (opt.textContent || opt.value || "").trim() };
  }

  try { el.scrollIntoView({ block: "nearest" }); } catch {}
  el.click();
  await sleep(220);

  const candidates = Array.from(document.querySelectorAll('[role="option"], li, button, [data-value]'));
  const hit =
    candidates.find((c) => String(c.textContent || "").trim().toLowerCase() === needle) ||
    candidates.find((c) => String(c.textContent || "").toLowerCase().includes(needle));
  if (!hit) return { ok: false, error: `Опция '${targetValue}' не найдена.` };
  hit.click();
  return { ok: true, selected: String(hit.textContent || targetValue).trim() };
}

async function handleClickText(params) {
  const tab = await getActiveTab(params.tab_id);
  const query = String(params.query || "").trim();
  if (!query) {
    return { status: "error", error: "Укажи текст элемента (query) для клика." };
  }

  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedClickText,
    args: [query],
  });

  let bestHit = null;
  for (const r of results || []) {
    const res = r && r.result;
    if (res && res.ok) {
      if (!bestHit || Number(res.score || 0) > Number(bestHit.score || 0)) {
        bestHit = { frame_id: r.frameId, ...res };
      }
    }
  }
  if (bestHit) {
    return { status: "ok", tab_id: tab.id, ...bestHit };
  }
  return {
    status: "not_found",
    tab_id: tab.id,
    error: `Элемент с текстом '${query}' не найден на странице.`,
  };
}

function injectedClickText(query) {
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

  function norm(s) {
    return String(s || "").toLowerCase().replace(/ё/g, "е").replace(/\s+/g, " ").trim();
  }

  const needle = norm(query);
  if (!needle) return { ok: false };

  const nodes = queryAllDeep(
    document,
    'a, button, [role="button"], [role="link"], [role="tab"], [role="option"], [role="menuitem"], label, li, span, div, h1, h2, h3, h4, p'
  );

  let best = null;
  let bestScore = -1;
  const clickableSel = 'a, button, [role="button"], [role="link"], [role="tab"], [role="option"], [onclick], label';

  for (const el of nodes) {
    const rc = el.getBoundingClientRect();
    if (rc.width < 6 || rc.height < 6) continue;
    const cs = window.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") continue;

    const rawTxt =
      el.getAttribute("aria-label") ||
      el.getAttribute("title") ||
      el.innerText ||
      el.textContent ||
      "";
    const txt = norm(rawTxt);
    if (!txt || txt.length > 180) continue;

    let score = 0;
    if (txt === needle) score += 100;
    else if (txt.startsWith(needle)) score += 60;
    else if (txt.includes(needle)) score += 35;
    else continue;

    const clickTarget = el.matches(clickableSel) ? el : el.closest(clickableSel);
    const hasPointer = cs.cursor === "pointer";
    if (clickTarget || hasPointer) score += 25;
    if (rc.width > 700 && rc.height > 300) score -= 40;
    if (txt.length > 120) score -= 25;
    if (rc.top >= -40 && rc.bottom <= window.innerHeight + 600) score += 10;
    // Prefer tighter/smaller exact nodes over wrapping containers
    score -= Math.min(20, (el.children ? el.children.length : 0) * 2);

    if (score > bestScore) {
      bestScore = score;
      best = { el: clickTarget || el, txt, rawTxt: rawTxt.replace(/\s+/g, " ").trim().slice(0, 90), rc, score };
    }
  }

  if (!best) return { ok: false };

  const target = best.el;
  try { target.scrollIntoView({ behavior: "instant", block: "center", inline: "center" }); } catch {}
  const tr = target.getBoundingClientRect();
  const cx = tr.left + tr.width / 2;
  const cy = tr.top + tr.height / 2;
  const evOpts = { bubbles: true, cancelable: true, clientX: cx, clientY: cy };
  try { target.focus?.(); } catch {}
  try { target.dispatchEvent(new PointerEvent("pointerdown", { ...evOpts, pointerType: "mouse" })); } catch {}
  target.dispatchEvent(new MouseEvent("mousedown", evOpts));
  try { target.dispatchEvent(new PointerEvent("pointerup", { ...evOpts, pointerType: "mouse" })); } catch {}
  target.dispatchEvent(new MouseEvent("mouseup", evOpts));
  target.click();

  return {
    ok: true,
    score: best.score,
    clicked_text: best.rawTxt,
    tag: target.tagName.toLowerCase(),
    rect: { x: Math.round(tr.left), y: Math.round(tr.top), w: Math.round(tr.width), h: Math.round(tr.height) },
  };
}

async function handleLocateText(params) {
  const tab = await getActiveTab(params.tab_id);
  const queryList = [];
  if (Array.isArray(params.queries)) {
    for (const q of params.queries) {
      const s = String(q || "").trim();
      if (s && !queryList.includes(s)) queryList.push(s);
    }
  }
  const mainQ = String(params.query || "").trim();
  if (mainQ && !queryList.includes(mainQ)) queryList.unshift(mainQ);
  if (queryList.length === 0) {
    return { status: "error", error: "Укажи query для поиска элемента на странице." };
  }

  const allFrames = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedLocateText,
    args: [queryList],
  });

  let topMeta = null;
  let bestHit = null;
  for (const r of allFrames || []) {
    if (!r || !r.result) continue;
    if (r.frameId === 0 && r.result.viewport) {
      topMeta = r.result;
    }
    if (r.result.ok && (!bestHit || r.result.score > bestHit.score)) {
      bestHit = { frame_id: r.frameId, frame_url: r.result.href || "", ...r.result };
    }
  }

  if (!bestHit) {
    return { status: "not_found", tab_id: tab.id, queries: queryList };
  }

  let finalRect = bestHit.rect;
  if (bestHit.frame_id !== 0 && topMeta && Array.isArray(topMeta.iframes)) {
    const matchFrame =
      topMeta.iframes.find((f) => f.src && bestHit.frame_url && (f.src === bestHit.frame_url || bestHit.frame_url.startsWith(f.src.split("?")[0]))) ||
      topMeta.iframes[0];
    if (matchFrame) {
      finalRect = {
        left: matchFrame.left + finalRect.left,
        top: matchFrame.top + finalRect.top,
        right: matchFrame.left + finalRect.right,
        bottom: matchFrame.top + finalRect.bottom,
        width: finalRect.width,
        height: finalRect.height,
      };
    }
  }

  return {
    status: "ok",
    tab_id: tab.id,
    frame_id: bestHit.frame_id,
    label: bestHit.label,
    tag: bestHit.tag,
    score: bestHit.score,
    rect: finalRect,
    viewport: (topMeta && topMeta.viewport) || bestHit.viewport || null,
  };
}

function injectedLocateText(queries) {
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

  function norm(s) {
    return String(s || "").toLowerCase().replace(/ё/g, "е").replace(/\s+/g, " ").trim();
  }

  const needles = (queries || []).map(norm).filter(Boolean);
  const vp = {
    inner_w: window.innerWidth || 0,
    inner_h: window.innerHeight || 0,
    outer_w: window.outerWidth || 0,
    outer_h: window.outerHeight || 0,
    dpr: window.devicePixelRatio || 1,
  };
  const iframes = [];
  if (window === window.top) {
    for (const fr of document.querySelectorAll("iframe")) {
      const frc = fr.getBoundingClientRect();
      if (frc.width >= 40 && frc.height >= 40) {
        iframes.push({ src: fr.src || "", left: frc.left, top: frc.top });
      }
    }
  }

  if (needles.length === 0) {
    return { ok: false, viewport: vp, iframes, href: location.href };
  }

  const interactiveSel =
    'a, button, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="treeitem"], [role="option"], input, label, summary, [tabindex], [onclick]';
  const nodes = queryAllDeep(
    document,
    interactiveSel + ", span, div, li"
  );

  let best = null;
  let bestScore = -1;

  for (const el of nodes) {
    const rc = el.getBoundingClientRect();
    if (rc.width < 6 || rc.height < 6) continue;
    if (rc.bottom <= 0 || rc.top >= vp.inner_h || rc.right <= 0 || rc.left >= vp.inner_w) continue;
    const cs = window.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") continue;

    const aria = el.getAttribute("aria-label") || el.getAttribute("data-tooltip") || el.getAttribute("title") || "";
    const rawTxt = aria || el.innerText || el.textContent || el.value || "";
    const txt = norm(rawTxt);
    if (!txt || txt.length > 140) continue;

    let matchScore = 0;
    for (let idx = 0; idx < needles.length; idx++) {
      const nd = needles[idx];
      const primaryBoost = idx === 0 ? 8 : 0;
      let sc = 0;
      if (txt === nd) sc = 100 + primaryBoost;
      else if (txt.startsWith(nd + " ") || txt.endsWith(" " + nd) || txt.includes(" " + nd + " ")) sc = 82 + primaryBoost;
      else if (txt.startsWith(nd) && nd.length >= 3) sc = 72 + primaryBoost;
      else if (txt.includes(nd) && nd.length >= 2) sc = 56 + primaryBoost - Math.min(20, Math.max(0, (txt.length - nd.length) * 0.4));
      if (sc > matchScore) matchScore = sc;
    }
    if (matchScore <= 0) continue;

    let boxEl = el;
    const anc = el.matches(interactiveSel) ? el : el.closest(interactiveSel);
    if (anc) {
      const arc = anc.getBoundingClientRect();
      if (arc.width >= 14 && arc.height >= 14 && arc.width <= 460 && arc.height <= 140) {
        boxEl = anc;
      }
    }
    const brc = boxEl.getBoundingClientRect();
    if (brc.width > 700 && brc.height > 250) continue;

    let score = matchScore;
    const isInteractive = Boolean(anc || cs.cursor === "pointer");
    if (isInteractive) score += 24;
    if (brc.width <= 460 && brc.height <= 140) score += 12;
    else if (brc.width > 500 || brc.height > 160) score -= 25;
    if (aria && norm(aria) === needles[0]) score += 8;
    score -= Math.min(18, (boxEl.children ? boxEl.children.length : 0) * 1.5);

    if (score > bestScore) {
      bestScore = score;
      best = {
        label: rawTxt.replace(/\s+/g, " ").trim().slice(0, 80),
        tag: boxEl.tagName.toLowerCase(),
        score,
        rect: {
          left: Math.round(brc.left),
          top: Math.round(brc.top),
          right: Math.round(brc.right),
          bottom: Math.round(brc.bottom),
          width: Math.round(brc.width),
          height: Math.round(brc.height),
        },
      };
    }
  }

  if (!best) {
    return { ok: false, viewport: vp, iframes, href: location.href };
  }
  return { ok: true, ...best, viewport: vp, iframes, href: location.href };
}

async function handleClickPoint(params) {
  const tab = await getActiveTab(params.tab_id);
  const x = Math.max(0, Math.min(1000, Number(params.x ?? -1)));
  const y = Math.max(0, Math.min(1000, Number(params.y ?? -1)));
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0) {
    return { status: "error", error: "Укажи координаты x,y от 0 до 1000." };
  }

  const topRes = await chrome.scripting.executeScript({
    target: { tabId: tab.id, frameIds: [0] },
    func: injectedClickPoint,
    args: [x, y],
  });
  const out = topRes && topRes[0] ? topRes[0].result : null;
  if (out && out.descend_iframe && out.sub_x >= 0 && out.sub_y >= 0) {
    const targetSrc = String(out.iframe_src || "");
    const allFrames = await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true },
      func: (subX, subY, expectedSrc) => {
        if (window === window.top) return null;
        if (expectedSrc && !window.location.href.startsWith(expectedSrc.split("#")[0].slice(0, 40))) {
          // still allow match if single visible iframe or href shares origin/path
          try {
            const u1 = new URL(expectedSrc);
            if (u1.hostname !== window.location.hostname) return null;
          } catch {}
        }
        const px = Math.round((Math.max(0, Math.min(1000, subX)) / 1000) * window.innerWidth);
        const py = Math.round((Math.max(0, Math.min(1000, subY)) / 1000) * window.innerHeight);
        let el = document.elementFromPoint(px, py);
        if (!el) return { ok: false };
        const anc = el.closest('a, button, input, textarea, select, label, [role="button"], [role="link"], [role="option"], [onclick]');
        if (anc) {
          const arc = anc.getBoundingClientRect();
          if (arc.width <= 700 && arc.height <= 300) el = anc;
        }
        const opts = { bubbles: true, cancelable: true, clientX: px, clientY: py };
        try { el.focus?.(); } catch {}
        try { el.dispatchEvent(new PointerEvent("pointerdown", { ...opts, pointerType: "mouse" })); } catch {}
        el.dispatchEvent(new MouseEvent("mousedown", opts));
        try { el.dispatchEvent(new PointerEvent("pointerup", { ...opts, pointerType: "mouse" })); } catch {}
        el.dispatchEvent(new MouseEvent("mouseup", opts));
        if (typeof el.click === "function") el.click();
        return {
          ok: true,
          tag: el.tagName.toLowerCase(),
          text: String(el.innerText || el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 80),
          px,
          py,
        };
      },
      args: [out.sub_x, out.sub_y, targetSrc],
    });
    for (const r of allFrames || []) {
      if (r && r.result && r.result.ok) {
        return { status: "ok", tab_id: tab.id, frame_id: r.frameId, ...r.result };
      }
    }
  }

  if (out && out.ok) {
    return { status: "ok", tab_id: tab.id, frame_id: 0, ...out };
  }
  return {
    status: "not_found",
    tab_id: tab.id,
    error: (out && out.error) || `В точке (${x}, ${y}) нет кликабельного элемента.`,
  };
}

function injectedClickPoint(xNorm, yNorm) {
  const px = Math.round((Math.max(0, Math.min(1000, xNorm)) / 1000) * window.innerWidth);
  const py = Math.round((Math.max(0, Math.min(1000, yNorm)) / 1000) * window.innerHeight);
  let el = document.elementFromPoint(px, py);
  if (!el) return { ok: false, error: `Точка (${px}, ${py}) вне документа.` };

  if (el.tagName && el.tagName.toLowerCase() === "iframe") {
    const rc = el.getBoundingClientRect();
    if (rc.width > 0 && rc.height > 0) {
      return {
        descend_iframe: true,
        iframe_src: el.src || "",
        sub_x: Math.round(((px - rc.left) / rc.width) * 1000),
        sub_y: Math.round(((py - rc.top) / rc.height) * 1000),
      };
    }
  }

  const clickable = el.closest(
    'a, button, input, textarea, select, label, [role="button"], [role="link"], [role="option"], [onclick]'
  );
  if (clickable) {
    const arc = clickable.getBoundingClientRect();
    if (arc.width <= 700 && arc.height <= 300) el = clickable;
  }

  const opts = { bubbles: true, cancelable: true, clientX: px, clientY: py };
  try { el.focus?.(); } catch {}
  try { el.dispatchEvent(new PointerEvent("pointerdown", { ...opts, pointerType: "mouse" })); } catch {}
  el.dispatchEvent(new MouseEvent("mousedown", opts));
  try { el.dispatchEvent(new PointerEvent("pointerup", { ...opts, pointerType: "mouse" })); } catch {}
  el.dispatchEvent(new MouseEvent("mouseup", opts));
  if (typeof el.click === "function") el.click();

  return {
    ok: true,
    tag: el.tagName ? el.tagName.toLowerCase() : "",
    text: String(el.getAttribute?.("aria-label") || el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80),
    px,
    py,
  };
}

async function handleClickMark(params) {
  const tab = await getActiveTab(params.tab_id);
  const markId = Number(params.mark_id || 0);
  if (!Number.isFinite(markId) || markId <= 0) {
    return { status: "error", error: "Укажи номер метки mark_id > 0 (например 14)." };
  }

  const execRes = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true },
    func: injectedClickSomMark,
    args: [markId],
  });
  for (const r of execRes || []) {
    if (r && r.result && r.result.ok) {
      return { status: "ok", tab_id: tab.id, frame_id: r.frameId, ...r.result };
    }
  }
  return {
    status: "not_found",
    tab_id: tab.id,
    error: `Метка [${markId}] не найдена (сделай screenshot заново).`,
  };
}

function injectedClickSomMark(markId) {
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

  const target = findDeep(document, `[data-friday-som="${markId}"]`);
  if (!target) return { ok: false };

  try { target.scrollIntoView({ behavior: "instant", block: "center", inline: "center" }); } catch {}
  const link = target.closest ? target.closest("a[target]") : null;
  if (link && (link.getAttribute("target") || "").toLowerCase() === "_blank") {
    link.setAttribute("target", "_self");
  }
  const tr = target.getBoundingClientRect();
  const cx = tr.left + tr.width / 2;
  const cy = tr.top + tr.height / 2;
  const opts = { bubbles: true, cancelable: true, clientX: cx, clientY: cy };
  try { target.focus?.(); } catch {}
  try { target.dispatchEvent(new PointerEvent("pointerdown", { ...opts, pointerType: "mouse" })); } catch {}
  target.dispatchEvent(new MouseEvent("mousedown", opts));
  try { target.dispatchEvent(new PointerEvent("pointerup", { ...opts, pointerType: "mouse" })); } catch {}
  target.dispatchEvent(new MouseEvent("mouseup", opts));
  if (typeof target.click === "function") target.click();

  return {
    ok: true,
    mark_id: markId,
    tag: target.tagName ? target.tagName.toLowerCase() : "",
    clicked_text: String(target.getAttribute?.("aria-label") || target.innerText || target.textContent || "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 90),
  };
}
