export const $ = (id) => document.getElementById(id);

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

export function showToast(msg) {
  const t = $('toast');
  if (!t) return;
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(showToast._tid);
  showToast._tid = setTimeout(() => t.classList.remove('show'), 2500);
}

export function updateRangeFill(el) {
  if (!el || !el.style || typeof el.style.setProperty !== 'function') return;
  const mn = Number(el.min || 0);
  const mx = Number(el.max || 100);
  const val = Number(el.value || mn);
  const pct = mx > mn ? Math.max(0, Math.min(100, ((val - mn) / (mx - mn)) * 100)) : 0;
  el.style.setProperty('--pct', pct.toFixed(1) + '%');
}

export function markSavedInput(el, isSaved, savedText, emptyText) {
  if (!el) return;
  el.value = '';
  el.classList.toggle('is-saved', !!isSaved);
  el.placeholder = isSaved ? savedText : emptyText;
}

function _fridayCsrfHeaders(extra = {}) {
  const headers = { ...extra };
  try {
    if (typeof window !== 'undefined' && window.__FRIDAY_TOKEN__) {
      headers['X-Friday-Token'] = window.__FRIDAY_TOKEN__;
    }
  } catch {}
  return headers;
}

async function _parseJsonResponse(r) {
  let data = null;
  try {
    data = await r.json();
  } catch (_e) {
    return { ok: false, error: `HTTP ${r.status}` };
  }
  if (!r.ok && data && typeof data === 'object' && !('ok' in data)) {
    data.ok = false;
    if (!data.error) data.error = `HTTP ${r.status}`;
  }
  return data;
}

export async function apiGet(url) {
  const r = await fetch(url, { headers: _fridayCsrfHeaders() });
  return await _parseJsonResponse(r);
}

export async function apiPost(url, body = {}) {
  const r = await fetch(url, {
    method: 'POST',
    headers: _fridayCsrfHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  });
  return await _parseJsonResponse(r);
}
