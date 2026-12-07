import { $, apiGet, apiPost, esc, showToast } from './api.js';
import { loadState } from './state.js';

let _mcpStoreLoaded = false;
let _mcpCatalogItems = [];

export function isMcpStoreLoaded() {
  return _mcpStoreLoaded;
}

export async function loadInstalledMcp() {
  const wrap = $('mcpInstalledList');
  const badge = $('badgeMcpCount');
  if (!wrap) return;
  try {
    const d = await apiGet('/api/mcp/installed');
    const list = d.servers || [];
    if (badge) {
      badge.textContent = `${d.connected_count || 0} онлайн / ${list.length}`;
      badge.className = 'status-tag' + ((d.connected_count || 0) > 0 ? ' on' : '');
    }
    if (!list.length) {
      wrap.innerHTML = '<div style="color:var(--muted);font-size:13px;">Серверы пока не установлены — выбери любой в каталоге ниже.</div>';
      return;
    }
    wrap.innerHTML = '';
    for (const s of list) {
      const dotCls = s.connected ? 'dot ok' : 'dot';
      const errHtml = s.error ? `<div style="color:#fca5a5;font-size:11px;margin-top:4px;">${esc(s.error)}</div>` : '';
      const h = s.health || {};
      const recCnt = Number(h.reconnect_count || 0);
      const failCnt = Number(h.consecutive_failures || 0);
      const nextRetry = Number(h.next_retry_ts || 0);
      const nowSec = Date.now() / 1000;
      const healthPills = [];
      if (s.connected) {
        healthPills.push('<span class="mcp-health-pill">watchdog активен</span>');
        if (recCnt > 0) healthPills.push(`<span class="mcp-health-pill">переподключений: ${recCnt}</span>`);
      } else if (s.enabled) {
        if (failCnt > 0) healthPills.push(`<span class="mcp-health-pill warn">сбоев: ${failCnt}</span>`);
        if (nextRetry > nowSec) {
          const waitSec = Math.max(1, Math.round(nextRetry - nowSec));
          healthPills.push(`<span class="mcp-health-pill">повтор через ~${waitSec}с</span>`);
        }
      }
      const healthHtml = healthPills.length ? `<div class="mcp-health-row">${healthPills.join('')}</div>` : '';
      const pills = (s.tools || []).slice(0, 12).map((t) => `<span class="mcp-tool-pill" title="${esc(t.description)}">${esc(t.name)}</span>`).join('');
      const box = document.createElement('div');
      box.className = 'list-item';
      box.style.flexDirection = 'column';
      box.style.alignItems = 'stretch';
      box.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:9px;min-width:0;">
            <span class="${dotCls}"></span>
            <div>
              <div style="font-weight:700;color:#fff;">${esc(s.title)} <span class="mcp-badge">${esc(s.transport)}</span></div>
              <div style="font-size:11px;color:var(--muted);word-break:break-all;">${esc(s.command_preview)}</div>
            </div>
          </div>
          <div class="mcp-row-acts" style="display:flex;align-items:center;gap:8px;">
            <input type="checkbox" ${s.enabled ? 'checked' : ''} title="Вкл / Выкл">
            <button class="btn sec btn-icon-sq" type="button" title="Переподключить"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg></button>
            <button class="btn danger" type="button">✕</button>
          </div>
        </div>
        ${healthHtml}
        ${pills ? `<div class="mcp-tools-wrap">${pills}</div>` : ''}
        ${errHtml}
      `;
      const actsWrap = box.querySelector('.mcp-row-acts');
      if (actsWrap) {
        const chk = actsWrap.querySelector('input[type="checkbox"]');
        const recBtn = actsWrap.querySelector('button.sec');
        const delBtn = actsWrap.querySelector('button.danger');
        if (chk) chk.addEventListener('change', () => toggleMcp(s.id, chk.checked));
        if (recBtn) recBtn.addEventListener('click', () => reconnectMcp(s.id));
        if (delBtn) delBtn.addEventListener('click', () => uninstallMcp(s.id));
      }
      wrap.appendChild(box);
    }
  } catch (_e) {
    wrap.textContent = 'Ошибка загрузки списка MCP.';
  }
}

export function quickMcpSearch(q) {
  const inp = $('mcp_search_q');
  if (inp) inp.value = q;
  searchMcpStore();
}

export async function searchMcpStore() {
  const grid = $('mcpStoreGrid');
  const q = ($('mcp_search_q')?.value || '').trim();
  const btn = $('btnMcpSearch');
  if (!grid) return;
  if (btn) btn.disabled = true;
  grid.innerHTML = '<div style="color:var(--muted);font-size:13px;">Ищу в официальном MCP Registry...</div>';
  try {
    const d = await apiGet('/api/mcp/search?q=' + encodeURIComponent(q));
    _mcpStoreLoaded = true;
    _mcpCatalogItems = d.servers || [];
    if (!_mcpCatalogItems.length) {
      grid.innerHTML = '<div style="color:var(--muted);font-size:13px;">Ничего не найдено — попробуй другое ключевое слово или добавь вручную выше.</div>';
      return;
    }
    grid.innerHTML = '';
    _mcpCatalogItems.forEach((s, idx) => {
      const needs = [...(s.env_vars || []), ...(s.headers || [])];
      const badgeCls = s.featured ? 'mcp-badge feat' : 'mcp-badge';
      const badgeTxt = s.featured ? 'Top Pick' : s.install_kind;
      const card = document.createElement('div');
      card.className = 'mcp-card';
      const envInputs = needs.map((v) => `
        <div style="margin-top:6px;">
          <div style="font-size:11px;color:var(--muted);margin-bottom:3px;">${esc(v.name)}${v.required ? ' *' : ''}</div>
          <input type="${v.secret ? 'password' : 'text'}" data-mcp-env="${esc(v.name)}" data-mcp-hdr="${(s.headers || []).some((h) => h.name === v.name) ? '1' : '0'}" placeholder="${esc(v.description || v.name)}">
        </div>
      `).join('');
      const repoHtml = s.repo_url ? `<a href="${esc(s.repo_url)}" target="_blank" style="color:#c4b5fd;font-size:11px;text-decoration:none;">GitHub ↗</a>` : '';
      const btnLbl = s.installed ? 'Переустановить' : 'Установить';
      const btnCls = s.installed ? 'btn sec' : 'btn';
      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
          <div style="font-weight:700;font-size:14px;color:#fff;line-height:1.25;">${esc(s.title)}</div>
          <span class="${badgeCls}">${esc(badgeTxt)}</span>
        </div>
        <div style="font-size:12px;color:var(--muted);line-height:1.4;min-height:32px;">${esc((s.description || 'Без описания').slice(0, 150))}</div>
        <div style="font-size:11px;color:#71717a;font-family:'JetBrains Mono',Consolas,monospace;word-break:break-all;">${esc(s.command_preview)}</div>
        <div id="mcpCfg_${idx}" style="display:none;padding-top:6px;border-top:1px solid var(--border);">${envInputs}</div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-top:auto;padding-top:6px;">
          ${repoHtml || '<span></span>'}
          <button class="${btnCls} btn-sm" type="button" id="mcpInstBtn_${idx}" onclick="clickInstallMcp(${idx})">${btnLbl}</button>
        </div>
      `;
      grid.appendChild(card);
    });
  } catch (_e) {
    grid.innerHTML = '<div style="color:var(--err);font-size:13px;">Ошибка запроса к MCP Registry.</div>';
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function clickInstallMcp(idx) {
  const item = _mcpCatalogItems[idx];
  if (!item) return;
  const cfgBox = $('mcpCfg_' + idx);
  const needs = [...(item.env_vars || []), ...(item.headers || [])];
  if (needs.length && cfgBox && cfgBox.style.display === 'none') {
    cfgBox.style.display = 'block';
    showToast('Заполни нужный токен/параметр и нажми ещё раз');
    return;
  }
  const env = {};
  const headers = {};
  if (cfgBox) {
    cfgBox.querySelectorAll('input[data-mcp-env]').forEach((inp) => {
      const val = inp.value.trim();
      const k = inp.getAttribute('data-mcp-env');
      if (!val || !k) return;
      if (inp.getAttribute('data-mcp-hdr') === '1') headers[k] = val;
      else env[k] = val;
    });
  }
  const btn = $('mcpInstBtn_' + idx);
  if (btn) { btn.disabled = true; btn.textContent = 'Ставлю...'; }
  showToast('Устанавливаю и подключаю ' + item.title + '...');
  try {
    const d = await apiPost('/api/mcp/install', { ...item, env, headers });
    if (d.ok) {
      showToast(`Установлено! Найдено ${d.tools_count || 0} инструментов`);
      loadInstalledMcp();
      loadState();
    } else {
      showToast(d.error || 'Не удалось запустить MCP');
      loadInstalledMcp();
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Установить'; }
  }
}

export async function installCustomMcp() {
  const title = ($('mcpCustomTitle')?.value || '').trim();
  const command = ($('mcpCustomCmd')?.value || '').trim();
  const url = ($('mcpCustomUrl')?.value || '').trim();
  const rawEnv = ($('mcpCustomEnv')?.value || '').trim();
  const env = {};
  if (rawEnv) {
    rawEnv.split(',').forEach((p) => {
      const i = p.indexOf('=');
      if (i > 0) env[p.slice(0, i).trim()] = p.slice(i + 1).trim();
    });
  }
  if (!command && !url) { showToast('Укажи команду или URL'); return; }
  showToast('Подключаю пользовательский MCP...');
  const d = await apiPost('/api/mcp/install', {
    install_kind: 'custom',
    title: title || command || url,
    command,
    url,
    env,
  });
  if (d.ok) {
    if ($('mcpCustomTitle')) $('mcpCustomTitle').value = '';
    if ($('mcpCustomCmd')) $('mcpCustomCmd').value = '';
    if ($('mcpCustomUrl')) $('mcpCustomUrl').value = '';
    if ($('mcpCustomEnv')) $('mcpCustomEnv').value = '';
    showToast(`MCP подключён (${d.tools_count || 0} инструментов)`);
    loadInstalledMcp();
    loadState();
  } else {
    showToast(d.error || 'Ошибка подключения');
    loadInstalledMcp();
  }
}

export async function toggleMcp(id, enabled) {
  const d = await apiPost('/api/mcp/toggle', { id, enabled });
  if (d.ok === false) showToast(d.error || 'Ошибка');
  loadInstalledMcp();
  loadState();
}

export async function reconnectMcp(id) {
  showToast('Переподключаю ' + id + '...');
  const d = await apiPost('/api/mcp/reconnect', { id });
  if (d.ok) showToast(`Подключено (${(d.tools || []).length} тулов)`);
  else showToast(d.error || 'Ошибка');
  loadInstalledMcp();
  loadState();
}

export async function uninstallMcp(id) {
  await apiPost('/api/mcp/uninstall', { id });
  showToast('MCP удалён: ' + id);
  loadInstalledMcp();
  loadState();
}
