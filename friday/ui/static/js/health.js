import { $, apiGet, apiPost, esc, showToast } from './api.js';
import { loadState, syncHealthServicesToIndicators } from './state.js';

const _STAGE_ORDER = ['vad', 'stt', 'router', 'llm', 'tool', 'tts'];
const _STAGE_LABELS = {
  vad: 'VAD',
  stt: 'STT',
  router: 'Router',
  llm: 'LLM',
  tool: 'Tool',
  tts: 'TTS',
};

function _renderLatencySnapshot(d) {
  const sumBox = $('xraySummary');
  const listBox = $('xrayTracesList');
  const badge = $('badgeLatencyAvg');
  if (!d || !d.ok) return;
  const s = d.summary || {};
  const traces = Array.isArray(d.traces) ? d.traces : [];
  if (badge) {
    badge.textContent = s.count > 0 ? `P50: ${s.p50_total_ms} мс · ${s.count} зам.` : 'Нет замеров';
    badge.className = 'status-tag' + (s.count > 0 ? ' on' : '');
  }
  if (sumBox) {
    sumBox.innerHTML = `
      <div class="xray-kpi"><div class="xray-kpi-lbl">Среднее время</div><div class="xray-kpi-val">${esc(String(s.avg_total_ms || 0))} мс</div></div>
      <div class="xray-kpi"><div class="xray-kpi-lbl">Медиана P50</div><div class="xray-kpi-val">${esc(String(s.p50_total_ms || 0))} мс</div></div>
      <div class="xray-kpi"><div class="xray-kpi-lbl">Fast-Path (0 LLM)</div><div class="xray-kpi-val">${esc(String(s.fast_path_pct || 0))}%</div></div>
      <div class="xray-kpi"><div class="xray-kpi-lbl">Последняя модель</div><div class="xray-kpi-val" title="${esc(s.last_model || '—')}">${esc(s.last_model || s.last_route || '—')}</div></div>
    `;
  }
  if (!listBox) return;
  if (!traces.length) {
    listBox.innerHTML = '<div style="color:var(--muted);font-size:13px;">Отправь любую команду — здесь появится таймлайн в миллисекундах и причина выбора маршрута/модели.</div>';
    return;
  }
  listBox.innerHTML = '';
  for (const tr of traces) {
    const totals = tr.stage_totals_ms || {};
    const stageSum = _STAGE_ORDER.reduce((acc, k) => acc + Math.max(0, Number(totals[k] || 0)), 0);
    const denom = Math.max(1, stageSum, Number(tr.total_ms || 0));
    const segs = _STAGE_ORDER
      .filter((k) => Number(totals[k] || 0) > 0)
      .map((k) => {
        const ms = Number(totals[k] || 0);
        const pct = Math.max(3, Math.round((ms / denom) * 100));
        return `<span class="xray-seg xray-seg-${k}" style="width:${pct}%;" title="${_STAGE_LABELS[k]}: ${ms} мс"></span>`;
      })
      .join('');
    const chips = _STAGE_ORDER
      .filter((k) => Number(totals[k] || 0) > 0 || (k === 'router' && tr.route === 'fast_path'))
      .map((k) => `<span class="xray-stage-chip">${_STAGE_LABELS[k]}: ${Number(totals[k] || 0)} мс</span>`)
      .join('');
    const toolChips = (tr.tools || [])
      .map((tl) => `<span class="xray-stage-chip${tl.ok ? '' : ' err'}">${esc(tl.name)}${tl.detail ? ':' + esc(tl.detail) : ''} · ${tl.elapsed_ms} мс</span>`)
      .join('');

    const card = document.createElement('div');
    card.className = 'xray-trace';
    const timeStr = tr.ts ? new Date(Number(tr.ts) * 1000).toLocaleTimeString() : '';
    card.innerHTML = `
      <div class="xray-trace-head">
        <div class="xray-query" title="${esc(tr.query || '')}">${esc(tr.query || '(голосовая команда)')}</div>
        <div class="xray-total">${esc(String(tr.total_ms || 0))} мс${timeStr ? ' · ' + esc(timeStr) : ''}</div>
      </div>
      <div class="xray-route-row">
        <span class="xray-badge">${esc(tr.route || 'direct')}</span>
        ${tr.model ? `<span class="xray-badge model">${esc(tr.model)}</span>` : ''}
        <span>Причина: ${esc(tr.reason || '—')}</span>
      </div>
      ${segs ? `<div class="xray-bar">${segs}</div>` : ''}
      <div class="xray-stages">${chips}</div>
      ${toolChips ? `<div class="xray-tools">${toolChips}</div>` : ''}
    `;
    listBox.appendChild(card);
  }
}

export async function loadLatencyInspector() {
  try {
    const d = await apiGet('/api/diagnostics/latency?limit=25');
    _renderLatencySnapshot(d);
  } catch (_e) {}
}

export async function clearLatencyInspector() {
  try {
    const d = await apiPost('/api/diagnostics/latency/clear', {});
    if (d && d.ok) {
      showToast('Замеры очищены');
      loadLatencyInspector();
    }
  } catch (_e) {
    showToast('Не удалось очистить замеры');
  }
}

export async function loadHealth() {
  const grid = $('healthServicesGrid');
  const box = $('healthLogBox');
  const badge = $('badgeHealthErrors');
  const onlyErr = !!$('healthErrorsOnly')?.checked;
  try {
    const d = await apiGet('/api/health?limit=90&only_errors=' + (onlyErr ? '1' : '0'));
    if (!d || !d.ok) return;
    const errCnt = Number(d.error_count || 0);
    if (badge) {
      badge.textContent = errCnt > 0 ? `Ошибок в логе: ${errCnt}` : '✓ Всё спокойно';
      badge.className = 'status-tag' + (errCnt === 0 ? ' on' : '');
    }
    if (grid) {
      grid.innerHTML = '';
      for (const s of (d.services || [])) {
        const row = document.createElement('div');
        row.className = 'health-item';
        const dotCls = s.ok ? 'dot ok' : 'dot';
        const btnHtml = s.can_reconnect
          ? `<button class="btn sec btn-icon-sq" type="button" style="flex-shrink:0;" title="Переподключить" onclick="reconnectService('${esc(s.id)}')"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg></button>`
          : '';
        row.innerHTML = `
          <div class="health-left">
            <span class="${dotCls}"></span>
            <div style="min-width:0;">
              <div class="health-name">${esc(s.name)}</div>
              <div class="health-detail" title="${esc(s.detail)}">${esc(s.detail)}</div>
            </div>
          </div>
          ${btnHtml}
        `;
        grid.appendChild(row);
      }
    }
    syncHealthServicesToIndicators(d.services || []);
    if (box) {
      const lines = d.logs || [];
      box.textContent = lines.length
        ? lines.join('\n')
        : (onlyErr ? 'Ошибок и предупреждений пока нет.' : 'Журнал пока пуст.');
      box.scrollTop = box.scrollHeight;
    }
  } catch (_e) {
    if (box) box.textContent = 'Не удалось загрузить диагностику.';
  }
  loadLatencyInspector();
}

export async function reconnectService(svc) {
  showToast('Переподключаю сервис...');
  try {
    const d = await apiPost('/api/health/reconnect', { service: svc });
    showToast(d.ok ? (d.message || 'Переподключено') : (d.error || 'Ошибка переподключения'));
    loadHealth();
    loadState();
  } catch (_e) {
    showToast('Ошибка запроса переподключения');
  }
}

export function copyHealthLogs() {
  const txt = $('healthLogBox')?.textContent || '';
  if (!txt) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt)
      .then(() => showToast('Журнал скопирован'))
      .catch(() => showToast('Не удалось скопировать'));
  }
}

export async function copyDiagnosticsReport() {
  try {
    const d = await apiGet('/api/diagnostics/report');
    const txt = String(d?.report || '');
    if (!txt) {
      showToast('Отчёт пуст');
      return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(txt);
      showToast('Отчёт скопирован (все ключи скрыты)');
    } else {
      showToast('Буфер обмена недоступен');
    }
  } catch (_e) {
    showToast('Не удалось собрать отчёт');
  }
}
