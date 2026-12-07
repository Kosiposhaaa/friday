import { $, apiGet, apiPost, esc, showToast } from './api.js';
import { tr } from './i18n.js';
import { getActiveTab } from './nav.js';

let _liveUnread = 0;
let _feedLastId = 0;
let _feedTimer = null;
let _feedInFlight = false;
let _feedPending = false;
const _renderedEventIds = new Set();
let _chatSpeak = false;
let _chatSending = false;
let _attachedImages = [];
let _activeConfirmId = '';
let _cancelEpoch = 0;

const MAX_IMAGES = 4;

export function syncLiveBadge() {
  const b = $('liveUnreadBadge');
  if (!b) return;
  if (_liveUnread > 0 && getActiveTab() !== 'live') {
    b.textContent = _liveUnread > 99 ? '99+' : String(_liveUnread);
    b.style.display = 'inline-block';
  } else {
    b.style.display = 'none';
  }
}

export function resetLiveUnread() {
  _liveUnread = 0;
  syncLiveBadge();
}

export function scrollFeedBottom(force) {
  const el = $('liveFeed');
  if (!el) return;
  if (force || el.scrollHeight - el.scrollTop - el.clientHeight < 90) {
    el.scrollTop = el.scrollHeight;
  }
}

export function toggleChatSpeak() {
  _chatSpeak = !_chatSpeak;
  const b = $('chatSpeakBtn');
  if (b) {
    b.className = 'speak-toggle' + (_chatSpeak ? ' on' : '');
    b.innerHTML = _chatSpeak
      ? `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg><span>${esc(tr('speak_on') || 'Голос')}</span>`
      : `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="22" x2="16" y1="9" y2="15"/><line x1="16" x2="22" y1="9" y2="15"/></svg><span>${esc(tr('speak_off') || 'Тихо')}</span>`;
  }
}

function renderInlineMarkdown(escapedLine) {
  let out = escapedLine;
  out = out.replace(/`([^`\n]+)`/g, '<code class="md-inline">$1</code>');
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?]|$)/g, '$1<em>$2</em>');
  out = out.replace(/(https?:\/\/[^\s<>"']+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
  return out;
}

function renderMarkdown(rawText) {
  const text = String(rawText || '');
  const codeBlocks = [];
  const tokenized = text.replace(/```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g, (_m, lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push({ lang: (lang || '').trim(), code: String(code || '').replace(/\n$/, '') });
    return `@@CODEBLOCK_${idx}@@`;
  });

  const lines = esc(tokenized).split('\n');
  const htmlParts = [];
  let inUl = false;

  const closeUl = () => {
    if (inUl) {
      htmlParts.push('</ul>');
      inUl = false;
    }
  };

  for (const line of lines) {
    const cbMatch = line.trim().match(/^@@CODEBLOCK_(\d+)@@$/);
    if (cbMatch) {
      closeUl();
      const blk = codeBlocks[Number(cbMatch[1])];
      const bId = 'cb_' + Math.random().toString(36).slice(2, 9);
      const langLbl = esc(blk.lang || 'code');
      htmlParts.push(
        `<div class="md-pre-wrap"><div class="md-pre-head"><span>${langLbl}</span><button type="button" class="md-copy" onclick="copyCodeBlock('${bId}', this)">Копировать</button></div><pre class="md-pre"><code id="${bId}">${esc(blk.code)}</code></pre></div>`
      );
      continue;
    }

    const hMatch = line.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      closeUl();
      const lvl = hMatch[1].length;
      htmlParts.push(`<div class="md-h md-h${lvl}">${renderInlineMarkdown(hMatch[2])}</div>`);
      continue;
    }

    const liMatch = line.match(/^\s*[-*•]\s+(.+)$/);
    if (liMatch) {
      if (!inUl) {
        htmlParts.push('<ul class="md-ul">');
        inUl = true;
      }
      htmlParts.push(`<li>${renderInlineMarkdown(liMatch[1])}</li>`);
      continue;
    }

    closeUl();
    if (!line.trim()) {
      htmlParts.push('<div class="md-gap"></div>');
    } else {
      htmlParts.push(`<p class="md-p">${renderInlineMarkdown(line)}</p>`);
    }
  }
  closeUl();
  return htmlParts.join('');
}

export function copyCodeBlock(elemId, btn) {
  const el = document.getElementById(elemId);
  if (!el) return;
  const raw = el.textContent || '';
  navigator.clipboard?.writeText(raw).then(() => {
    if (btn) {
      const prev = btn.textContent;
      btn.textContent = 'Скопировано';
      setTimeout(() => { btn.textContent = prev; }, 1400);
    }
  }).catch(() => {});
}

export function openImageLightbox(src) {
  const box = $('imgLightbox');
  const pic = $('imgLightboxPic');
  if (!box || !pic || !src) return;
  pic.src = src;
  box.style.display = 'flex';
}

export function closeImageLightbox() {
  const box = $('imgLightbox');
  if (box) box.style.display = 'none';
}

function renderAttachPreview() {
  const strip = $('chatAttachPreview');
  if (!strip) return;
  if (!_attachedImages.length) {
    strip.style.display = 'none';
    strip.innerHTML = '';
    return;
  }
  strip.style.display = 'flex';
  strip.innerHTML = _attachedImages.map((item, idx) => (
    `<div class="attach-chip"><img src="${item.data_url}" alt="${esc(item.name || 'Фото')}" onclick="openImageLightbox('${item.data_url}')"><button type="button" class="attach-del" onclick="removeAttachment(${idx})" title="Убрать">&#10005;</button></div>`
  )).join('');
}

export function removeAttachment(idx) {
  _attachedImages.splice(idx, 1);
  renderAttachPreview();
}

export function triggerImagePick() {
  $('chatImageInput')?.click();
}

export async function triggerRegionCapture() {
  if (_attachedImages.length >= MAX_IMAGES) {
    showToast(`Максимум ${MAX_IMAGES} фото за сообщение`);
    return;
  }
  try {
    const res = await apiPost('/api/screen/capture_region', {});
    if (!res || res.cancelled || !res.ok || !res.data_url) {
      return;
    }
    _attachedImages.push({
      data_url: res.data_url,
      name: `Область ${res.width || 0}×${res.height || 0}`,
    });
    renderAttachPreview();
    showToast('Область захвачена — задай вопрос');
    const inp = $('chatInput');
    if (inp) inp.focus();
  } catch (_e) {
    showToast('Не удалось захватить область экрана');
  }
}

function _downscaleAndAttach(file) {
  if (!file || !file.type?.startsWith('image/')) return;
  if (_attachedImages.length >= MAX_IMAGES) {
    showToast(`Максимум ${MAX_IMAGES} фото за сообщение`);
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const srcUrl = String(reader.result || '');
    if (!srcUrl.startsWith('data:image/')) return;
    const img = new Image();
    img.onload = () => {
      const maxDim = 1600;
      let w = img.naturalWidth || img.width;
      let h = img.naturalHeight || img.height;
      let finalUrl = srcUrl;
      if (w > maxDim || h > maxDim || file.size > 1500000) {
        const scale = Math.min(1, maxDim / Math.max(w, h));
        const cw = Math.max(1, Math.round(w * scale));
        const ch = Math.max(1, Math.round(h * scale));
        const canvas = document.createElement('canvas');
        canvas.width = cw;
        canvas.height = ch;
        const ctx = canvas.getContext('2d');
        if (ctx) {
          ctx.drawImage(img, 0, 0, cw, ch);
          const outMime = file.type === 'image/png' && file.size < 2500000 ? 'image/png' : 'image/jpeg';
          finalUrl = canvas.toDataURL(outMime, 0.88);
        }
      }
      if (_attachedImages.length < MAX_IMAGES) {
        _attachedImages.push({ data_url: finalUrl, name: file.name || 'Скриншот' });
        renderAttachPreview();
      }
    };
    img.src = srcUrl;
  };
  reader.readAsDataURL(file);
}

function autoGrowChatInput() {
  const inp = $('chatInput');
  if (!inp || inp.tagName !== 'TEXTAREA') return;
  inp.style.height = 'auto';
  inp.style.height = Math.min(160, Math.max(24, inp.scrollHeight)) + 'px';
}

export function initChatComposer() {
  const inp = $('chatInput');
  const fileInp = $('chatImageInput');
  const dropZone = $('tab-live');
  const dropOverlay = $('chatDropOverlay');

  if (fileInp) {
    fileInp.addEventListener('change', () => {
      for (const f of (fileInp.files || [])) _downscaleAndAttach(f);
      fileInp.value = '';
    });
  }

  if (inp) {
    inp.addEventListener('input', autoGrowChatInput);
    inp.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && !ev.repeat) {
        ev.preventDefault();
        ev.stopPropagation();
        sendChat();
      }
    });
    inp.addEventListener('paste', (ev) => {
      const items = ev.clipboardData?.items || [];
      let picked = false;
      for (const it of items) {
        if (it.kind === 'file' && it.type.startsWith('image/')) {
          const f = it.getAsFile();
          if (f) {
            _downscaleAndAttach(f);
            picked = true;
          }
        }
      }
      if (picked) ev.preventDefault();
    });
  }

  if (dropZone && dropOverlay) {
    let dragDepth = 0;
    dropZone.addEventListener('dragenter', (ev) => {
      if (ev.dataTransfer?.types?.includes('Files')) {
        ev.preventDefault();
        dragDepth++;
        dropOverlay.classList.add('show');
      }
    });
    dropZone.addEventListener('dragover', (ev) => {
      if (ev.dataTransfer?.types?.includes('Files')) ev.preventDefault();
    });
    dropZone.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) dropOverlay.classList.remove('show');
    });
    dropZone.addEventListener('drop', (ev) => {
      ev.preventDefault();
      dragDepth = 0;
      dropOverlay.classList.remove('show');
      for (const f of (ev.dataTransfer?.files || [])) _downscaleAndAttach(f);
    });
  }
}

function _formatEngElapsed(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
}

function _engBackendLabel(code) {
  const map = { claude_code: 'Claude Code', codex: 'Codex CLI', gemini_cli: 'Gemini CLI', builtin: 'Встроенный' };
  return map[String(code || '')] || String(code || 'Инженер');
}

function _upsertEngineerCard(box, ev) {
  const m = ev.meta || {};
  const runId = String(m.run_id || ev.id || 'eng');
  const status = String(m.status || 'running');
  const title = String(m.title || 'Инженер');
  const backend = _engBackendLabel(m.backend);
  const step = String(m.step || ev.text || '').trim();
  const elapsedTxt = _formatEngElapsed(m.elapsed_s);
  const t = String(ev.time || '');

  let card = null;
  for (const el of box.querySelectorAll('.eng-live-card')) {
    if (el.dataset.runId === runId) {
      card = el;
      break;
    }
  }
  let created = false;
  if (!card) {
    created = true;
    card = document.createElement('div');
    card.className = 'eng-live-card';
    card.dataset.runId = runId;
    card.innerHTML = `
      <div class="eng-live-head">
        <span class="eng-dot"></span>
        <span class="eng-title"></span>
        <span class="eng-badge"></span>
        <span class="eng-timer"></span>
      </div>
      <div class="eng-step"></div>
      <div class="eng-log"></div>`;
    box.appendChild(card);
  }
  card.classList.remove('running', 'done', 'error', 'cancelled');
  card.classList.add(['done', 'error', 'cancelled'].includes(status) ? status : 'running');

  const titleEl = card.querySelector('.eng-title');
  const badgeEl = card.querySelector('.eng-badge');
  const timerEl = card.querySelector('.eng-timer');
  const stepEl = card.querySelector('.eng-step');
  const logEl = card.querySelector('.eng-log');
  if (titleEl) titleEl.textContent = title;
  if (badgeEl) badgeEl.textContent = backend;
  if (timerEl) timerEl.textContent = elapsedTxt;
  if (stepEl) stepEl.textContent = step;

  if (logEl && step && !m.heartbeat && status === 'running') {
    const phaseKey = step.replace(/\s*\([^)]*КБ\)\s*$/, '').trim();
    const lastRow = logEl.lastElementChild;
    const rowTxt = (t ? `${t} · ` : '') + step;
    if (lastRow && lastRow.dataset.phase === phaseKey) {
      lastRow.textContent = rowTxt;
    } else {
      const row = document.createElement('div');
      row.className = 'eng-log-item';
      row.dataset.phase = phaseKey;
      row.textContent = rowTxt;
      logEl.appendChild(row);
      while (logEl.children.length > 6) {
        logEl.removeChild(logEl.firstElementChild);
      }
    }
  }
  return created;
}

function _renderCapabilitiesCard(card) {
  const wrap = document.createElement('div');
  wrap.className = 'cap-card';

  const head = document.createElement('div');
  head.className = 'cap-head';
  const titleEl = document.createElement('div');
  titleEl.className = 'cap-title';
  titleEl.textContent = String(card.title || '');
  const subEl = document.createElement('span');
  subEl.className = 'cap-sub';
  subEl.textContent = String(card.subtitle || '');
  head.appendChild(titleEl);
  head.appendChild(subEl);
  wrap.appendChild(head);

  const grid = document.createElement('div');
  grid.className = 'cap-grid';
  for (const cat of (Array.isArray(card.categories) ? card.categories : [])) {
    const grp = document.createElement('div');
    const st = String(cat.status || 'ready');
    grp.className = 'cap-group' + (st === 'disabled' ? ' is-off' : '');

    const gHead = document.createElement('div');
    gHead.className = 'cap-group-head';
    const gTitle = document.createElement('div');
    gTitle.className = 'cap-group-title';
    gTitle.textContent = `${cat.icon || '◆'} ${cat.title || ''}`;
    const badge = document.createElement('span');
    if (st === 'ready') {
      badge.className = 'cap-badge ready';
      badge.textContent = '✓';
    } else if (st === 'setup_needed') {
      badge.className = 'cap-badge setup';
      badge.textContent = '⚙';
    } else {
      badge.className = 'cap-badge off';
      badge.textContent = '—';
    }
    gHead.appendChild(gTitle);
    gHead.appendChild(badge);
    grp.appendChild(gHead);

    const sum = document.createElement('div');
    sum.className = 'cap-summary';
    sum.textContent = String(cat.summary || '');
    grp.appendChild(sum);

    const examples = Array.isArray(cat.examples) ? cat.examples : [];
    if (examples.length) {
      const chips = document.createElement('div');
      chips.className = 'cap-chips';
      for (const phrase of examples) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cap-chip';
        btn.textContent = String(phrase || '');
        btn.addEventListener('click', () => {
          const inp = $('chatInput');
          if (inp) {
            inp.value = String(phrase || '');
            inp.focus();
            inp.dispatchEvent(new Event('input', { bubbles: true }));
          }
        });
        chips.appendChild(btn);
      }
      grp.appendChild(chips);
    }

    if (cat.setup_hint && st === 'setup_needed') {
      const hint = document.createElement('div');
      hint.className = 'cap-hint';
      hint.textContent = String(cat.setup_hint);
      grp.appendChild(hint);
    }
    grid.appendChild(grp);
  }
  wrap.appendChild(grid);

  if (card.footer) {
    const foot = document.createElement('div');
    foot.className = 'cap-footer';
    foot.textContent = String(card.footer);
    wrap.appendChild(foot);
  }
  return wrap;
}

function renderFeedEvents(events, asstName) {
  const box = $('liveFeed');
  if (!box || !events || !events.length) return;
  const empty = $('liveEmptyHint');
  if (empty) empty.style.display = 'none';
  const wasNear = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  let newVisible = 0;

  for (const ev of events) {
    const evId = Number(ev?.id || 0);
    if (evId > 0 && _renderedEventIds.has(evId)) continue;
    const k = ev.kind || 'system';
    const src = ev.source || '';
    const t = esc(ev.time || '');
    if (k === 'engineer_progress') {
      if (_upsertEngineerCard(box, ev)) newVisible++;
    } else if (k === 'step') {
      const m = ev.meta || {};
      const dotCls = m.ok === false ? 'dot' : 'dot ok';
      const el = document.createElement('div');
      el.className = 'step-pill' + (m.ok === false ? ' err' : '');
      const argHtml = m.arg ? `<span class="s-arg">${esc(m.arg)}</span>` : '';
      const msHtml = m.elapsed_ms != null ? `<span class="s-ms">${Math.round(m.elapsed_ms)} мс</span>` : '';
      el.innerHTML = `<span class="${dotCls}"></span><span>${esc(ev.text || '')}</span>${argHtml}${msHtml}`;
      box.appendChild(el);
    } else {
      if (k === 'user' || k === 'assistant' || k === 'incoming') newVisible++;
      const row = document.createElement('div');
      row.className = 'msg-row ' + k;
      const imgs = Array.isArray(ev.meta?.images) ? ev.meta.images : [];
      const imgsHtml = imgs.length
        ? `<div class="msg-imgs">${imgs.map((u) => `<img src="${u}" alt="Фото" onclick="openImageLightbox('${u}')">`).join('')}</div>`
        : '';

      if (k === 'assistant') {
        const ms = ev.meta?.elapsed_ms ? `${(ev.meta.elapsed_ms / 1000).toFixed(1)} с` : '';
        const metaTxt = [esc(asstName || 'Пятница'), ms, t].filter(Boolean).join(' · ');
        row.innerHTML = `
          <div class="msg-asst-head">
            <span class="asst-avatar" aria-hidden="true">◆</span>
            <span class="msg-meta">${metaTxt}</span>
          </div>
          <div class="msg-card md-body">${renderMarkdown(ev.text || '')}</div>`;
        if (ev.meta?.card?.type === 'capabilities') {
          row.appendChild(_renderCapabilitiesCard(ev.meta.card));
        }
      } else {
        const srcTag = src === 'voice' ? 'голос' : src === 'web' ? 'чат' : src === 'tg_bot' ? 'бот' : src;
        let title = '';
        if (k === 'user') title = [srcTag, t].filter(Boolean).join(' · ');
        else if (k === 'incoming') title = `Входящее · ${t}`;
        else title = t;
        const metaHtml = (k === 'system' || !title) ? '' : `<div class="msg-meta">${esc(title)}</div>`;
        row.innerHTML = `${metaHtml}${imgsHtml}<div class="msg-card">${esc(ev.text || '')}</div>`;
      }
      box.appendChild(row);
    }
    if (evId > 0) _renderedEventIds.add(evId);
  }
  if (getActiveTab() !== 'live' && newVisible > 0) {
    _liveUnread += newVisible;
    syncLiveBadge();
  }
  if (wasNear) box.scrollTop = box.scrollHeight;
}

export async function pollFeed() {
  if (_feedInFlight) {
    _feedPending = true;
    return;
  }
  if (_feedTimer) {
    clearTimeout(_feedTimer);
    _feedTimer = null;
  }
  _feedInFlight = true;
  const myEpoch = _cancelEpoch;
  let delay = getActiveTab() === 'live' ? 450 : 3000;
  try {
    const d = await apiGet('/api/feed?after=' + _feedLastId);
    if (myEpoch !== _cancelEpoch) return;
    if (d && d.ok) {
      const busy = !!d.busy;
      const vs = d.voice_state || {};
      const vState = String(vs.state || 'idle');
      const activeBusy = busy || vState === 'thinking' || vState === 'acting' || vState === 'speaking';
      const dot = $('liveBusyDot');
      const txt = $('liveBusyTxt');
      const stBtn = $('btnLiveStop');
      const dock = document.querySelector('.chat-dock');

      if (dock) {
        dock.classList.toggle('voice-listening', vState === 'listening' || vState === 'dialog');
        dock.classList.toggle('voice-speaking', vState === 'speaking');
        dock.classList.toggle('voice-thinking', vState === 'thinking' || vState === 'acting' || busy);
      }

      if (dot && txt) {
        if (vState === 'listening') {
          dot.className = 'dot listen';
          txt.textContent = tr('listening') || 'Слушаю...';
          txt.style.color = 'var(--a1)';
        } else if (vState === 'dialog') {
          dot.className = 'dot listen';
          txt.textContent = tr('listening_more') || 'Слушаю продолжение...';
          txt.style.color = 'var(--a1)';
        } else if (vState === 'speaking') {
          dot.className = 'dot speak';
          txt.textContent = tr('speaking') || 'Отвечаю...';
          txt.style.color = '#34d399';
        } else if (vState === 'thinking' || vState === 'acting' || busy) {
          dot.className = 'dot think';
          txt.textContent = tr('thinking') || 'Думаю...';
          txt.style.color = '#fcd34d';
        } else {
          dot.className = 'dot ok';
          txt.textContent = tr('ready') || 'Готова';
          txt.style.color = 'var(--muted)';
        }
      }
      if (stBtn) {
        stBtn.disabled = !activeBusy;
        stBtn.style.display = activeBusy ? 'inline-flex' : 'none';
      }
      if (Array.isArray(d.events) && d.events.length) {
        renderFeedEvents(d.events, d.assistant_name);
        _feedLastId = Number(d.last_id || _feedLastId);
      }
      _syncConfirmBanner(d.pending_confirm || null);
      if (activeBusy || vState !== 'idle' || d.pending_confirm) delay = 350;
    }
  } catch (_e) {
  } finally {
    _feedInFlight = false;
    if (_feedPending) {
      _feedPending = false;
      _feedTimer = setTimeout(pollFeed, 30);
    } else {
      _feedTimer = setTimeout(pollFeed, delay);
    }
  }
}

export async function sendChat(presetText) {
  if (_chatSending) return;
  const hasPreset = typeof presetText === 'string';
  const inp = $('chatInput');
  const txt = (hasPreset ? presetText : (inp?.value || '')).trim();
  const imgs = !hasPreset ? _attachedImages.slice(0, MAX_IMAGES) : [];
  if (!txt && !imgs.length) return;
  _chatSending = true;
  if (!hasPreset) {
    if (inp) {
      inp.value = '';
      autoGrowChatInput();
      queueMicrotask(() => {
        if (inp && inp.value === '\n') {
          inp.value = '';
          autoGrowChatInput();
        }
      });
    }
    _attachedImages = [];
    renderAttachPreview();
  }
  const btn = $('btnChatSend');
  if (btn) btn.disabled = true;
  try {
    const d = await apiPost('/api/chat/send', { text: txt, speak: _chatSpeak, images: imgs });
    if (!d.ok) {
      if (!hasPreset && inp && !inp.value) {
        inp.value = txt;
        autoGrowChatInput();
      }
      showToast(d.error || tr('send_error') || 'Не удалось отправить');
    } else {
      pollFeed();
    }
  } catch (_e) {
    if (!hasPreset && inp && !inp.value) {
      inp.value = txt;
      autoGrowChatInput();
    }
    showToast(tr('no_connection') || 'Нет связи с панелью');
  } finally {
    _chatSending = false;
    if (btn) btn.disabled = false;
  }
}

function _syncConfirmBanner(pending) {
  const box = $('confirmGateBanner');
  if (!box) return;
  if (!pending || !pending.id) {
    _activeConfirmId = '';
    box.style.display = 'none';
    return;
  }
  _activeConfirmId = String(pending.id || '');
  const tEl = $('confirmGateTitle');
  const dEl = $('confirmGateDetail');
  if (tEl) tEl.textContent = pending.title || tr('confirm_title') || 'Подтвердить действие?';
  if (dEl) {
    const rem = pending.remaining_sec != null ? (tr('confirm_rem', { sec: Math.round(pending.remaining_sec) }) || ` · осталось ${Math.round(pending.remaining_sec)} с`) : '';
    dEl.textContent = (pending.detail || '') + rem;
  }
  box.style.display = 'flex';
}

export async function decideConfirmGate(approved) {
  const res = await apiPost('/api/confirm/decide', { id: _activeConfirmId, approved: !!approved });
  _syncConfirmBanner(null);
  showToast(res.ok ? (approved ? (tr('confirm_ok') || 'Подтверждено') : (tr('confirm_cancel') || 'Отменено')) : (res.error || tr('confirm_done') || 'Уже завершено'));
  pollFeed();
}

export async function cancelChat() {
  _cancelEpoch += 1;
  _chatSending = false;
  const stBtn = $('btnLiveStop');
  const sendBtn = $('btnChatSend');
  const dot = $('liveBusyDot');
  const txt = $('liveBusyTxt');
  const dock = document.querySelector('.chat-dock');
  if (stBtn) {
    stBtn.disabled = true;
    stBtn.style.display = 'none';
  }
  if (sendBtn) sendBtn.disabled = false;
  if (dock) dock.classList.remove('voice-listening', 'voice-speaking', 'voice-thinking');
  if (dot) dot.className = 'dot ok';
  if (txt) {
    txt.textContent = tr('ready') || 'Готова';
    txt.style.color = 'var(--muted)';
  }
  try {
    await apiPost('/api/chat/cancel', {});
    showToast(tr('stopped') || 'Остановлено');
  } catch (_e) {
    showToast(tr('no_connection') || 'Нет связи с панелью');
  }
  pollFeed();
}

export async function clearFeed(resetAgent) {
  const d = await apiPost('/api/feed/clear', { reset_agent: !!resetAgent });
  if (d.ok) {
    _renderedEventIds.clear();
    const box = $('liveFeed');
    const hero = $('liveEmptyHint');
    if (box) {
      box.querySelectorAll('.msg-row, .step-pill, .eng-live-card').forEach((n) => n.remove());
      if (hero) hero.style.display = '';
    }
    refreshEmptyChatStarters();
    showToast(resetAgent ? (tr('new_chat_started') || 'Новый диалог начат') : (tr('cleared') || 'Экран очищен'));
  }
}

export async function refreshEmptyChatStarters() {
  const grid = $('liveStarterGrid');
  if (!grid) return;
  try {
    const d = await apiGet('/api/capabilities');
    if (!d || !d.ok || !Array.isArray(d.categories)) return;
    const ready = d.categories.filter(
      (c) => c && c.status === 'ready' && Array.isArray(c.examples) && c.examples.length > 0
    );
    if (!ready.length) return;

    const picks = [];
    for (const c of ready) {
      if (picks.length >= 5) break;
      const ex = String(c.examples[0] || '').trim();
      if (!ex) continue;
      picks.push({
        title: String(c.title || 'Команда'),
        sub: ex,
        cmd: ex,
      });
    }
    if (!picks.some((p) => p.cmd.toLowerCase().includes('что ты умеешь'))) {
      picks.push({
        title: 'Что ты умеешь?',
        sub: 'Покажет все готовые модули на этом ПК',
        cmd: 'Что ты умеешь?',
      });
    }
    if (!picks.length) return;

    grid.innerHTML = '';
    for (const item of picks.slice(0, 6)) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'starter-card';
      const b = document.createElement('b');
      b.textContent = item.title;
      const sp = document.createElement('span');
      sp.textContent = item.sub;
      btn.appendChild(b);
      btn.appendChild(sp);
      btn.addEventListener('click', () => sendChat(item.cmd));
      grid.appendChild(btn);
    }
  } catch (_e) {}
}
