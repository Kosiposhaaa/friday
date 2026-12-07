import { $, apiGet, apiPost, esc, showToast } from './api.js';
import { getUiLang } from './i18n.js';
import { showTab } from './nav.js';

let _plgList = [];
let _plgProfiles = [];
let _plgActiveProfile = 'full';
let _plgCategory = 'all';
let _plgQuery = '';
let _plgBusy = false;

const _PLG_CATEGORY_LABELS = {
  all: { ru: 'Все', en: 'All' },
  comms: { ru: 'Связь', en: 'Communications' },
  web_media: { ru: 'Браузер и сервисы', en: 'Web & Services' },
  automation: { ru: 'Экран и автоматизация', en: 'Screen & Automation' },
  background: { ru: 'Фон и защита', en: 'Background & Guard' },
  external: { ru: 'Внешние плагины', en: 'External Plugins' },
};

let _extCfgPluginId = '';
let _extCfgSchema = [];

function _plgIsEn() {
  return (getUiLang() || 'ru') !== 'ru';
}

function _plgNameById(pid) {
  const found = _plgList.find((x) => x.id === pid);
  if (!found) return pid;
  return _plgIsEn() ? (found.name_en || found.name_ru || pid) : (found.name_ru || found.name_en || pid);
}

function _plgSyncDisabledBanners() {
  const byId = new Map(_plgList.map((p) => [p.id, p]));
  const isEn = _plgIsEn();

  const tgBanner = $('tgModuleDisabledBanner');
  if (tgBanner) {
    const ayu = byId.get('ayugram');
    const calls = byId.get('tg_calls');
    const bot = byId.get('phone_bot');
    const anyTgLoaded = ayu || calls || bot;
    const ayuOff = ayu ? !ayu.enabled : false;
    const allOff = anyTgLoaded && !ayu?.enabled && !calls?.enabled && !bot?.enabled;
    if (allOff || ayuOff) {
      tgBanner.style.display = 'flex';
      const titleEl = tgBanner.querySelector('.mdb-title');
      const descEl = tgBanner.querySelector('.mdb-desc');
      const btnEl = tgBanner.querySelector('.mdb-btn');
      if (titleEl) {
        titleEl.textContent = allOff
          ? (isEn ? 'Telegram modules are disabled' : 'Модули Telegram выключены')
          : (isEn ? 'AyuGram module is disabled' : 'Модуль AyuGram выключен');
      }
      if (descEl) {
        descEl.textContent = isEn
          ? 'Background Telegram sync and voice calls are paused until you enable the module.'
          : 'Фоновая синхронизация чатов и звонки в Telegram не активны, пока модуль выключен.';
      }
      if (btnEl) btnEl.textContent = isEn ? 'Enable Module' : 'Включить модуль';
    } else {
      tgBanner.style.display = 'none';
    }
  }

  const mcpBanner = $('mcpModuleDisabledBanner');
  if (mcpBanner) {
    const mcp = byId.get('mcp_hub');
    if (mcp && !mcp.enabled) {
      mcpBanner.style.display = 'flex';
      const titleEl = mcpBanner.querySelector('.mdb-title');
      const descEl = mcpBanner.querySelector('.mdb-desc');
      const btnEl = mcpBanner.querySelector('.mdb-btn');
      if (titleEl) titleEl.textContent = isEn ? 'MCP Hub module is disabled' : 'Модуль MCP выключен';
      if (descEl) {
        descEl.textContent = isEn
          ? 'External MCP servers will not start until the MCP Hub module is enabled.'
          : 'Внешние MCP-серверы не запускаются, пока модуль «Внешние MCP-серверы» выключен.';
      }
      if (btnEl) btnEl.textContent = isEn ? 'Enable Module' : 'Включить модуль';
    } else {
      mcpBanner.style.display = 'none';
    }
  }
}

function _plgRenderProfiles() {
  const wrap = $('pluginsProfilesRow');
  if (!wrap) return;
  const isEn = _plgIsEn();
  const list = _plgProfiles.length
    ? _plgProfiles
    : [
        { id: 'full', name_ru: 'Всё включено', name_en: 'All Enabled', desc_ru: '', desc_en: '' },
        { id: 'light', name_ru: 'Лёгкий режим', name_en: 'Lightweight', desc_ru: '', desc_en: '' },
        { id: 'international_en', name_ru: 'Международный (EN)', name_en: 'International (EN)', desc_ru: '', desc_en: '' },
      ];
  wrap.innerHTML = list.map((p) => {
    const title = isEn ? (p.name_en || p.name_ru) : (p.name_ru || p.name_en);
    const desc = isEn ? (p.desc_en || p.desc_ru || '') : (p.desc_ru || p.desc_en || '');
    const activeCls = p.id === _plgActiveProfile ? ' is-active' : '';
    const cnt = Number.isFinite(p.count) ? `<span class="plg-prof-cnt">${p.count}</span>` : '';
    return `
      <button type="button" class="plg-profile-btn${activeCls}" title="${esc(desc)}" onclick="applyPluginProfile('${esc(p.id)}')">
        <span>${esc(title)}</span>${cnt}
      </button>
    `;
  }).join('');
}

function _plgRenderCategories() {
  const wrap = $('pluginsCategoryBar');
  if (!wrap) return;
  const isEn = _plgIsEn();
  const cats = ['all', 'comms', 'web_media', 'automation', 'background', 'external'];
  wrap.innerHTML = cats.map((cid) => {
    const meta = _PLG_CATEGORY_LABELS[cid] || { ru: cid, en: cid };
    const label = isEn ? meta.en : meta.ru;
    const activeCls = cid === _plgCategory ? ' active' : '';
    return `<button type="button" class="chip${activeCls}" onclick="filterPluginsCategory('${cid}')">${esc(label)}</button>`;
  }).join('');
}

function _plgRenderGrid() {
  const grid = $('pluginsGrid');
  const summary = $('badgePluginsSummary');
  if (summary && _plgList.length) {
    const activeCount = _plgList.filter((p) => p.enabled && p.status !== 'error').length;
    const isEn = _plgIsEn();
    summary.textContent = isEn
      ? `${activeCount} / ${_plgList.length} active`
      : `${activeCount} / ${_plgList.length} активно`;
    summary.className = 'status-tag' + (activeCount > 0 ? ' on' : '');
  }
  if (!grid) return;

  const isEn = _plgIsEn();
  const q = (_plgQuery || '').trim().toLowerCase();
  const filtered = _plgList.filter((p) => {
    if (_plgCategory !== 'all' && p.category !== _plgCategory) return false;
    if (!q) return true;
    const hay = `${p.id} ${p.name_ru} ${p.name_en} ${p.desc_ru} ${p.desc_en}`.toLowerCase();
    return hay.includes(q);
  });

  if (!filtered.length) {
    grid.innerHTML = `<div class="card card-full" style="color:var(--muted);font-size:13px;">${
      isEn ? 'No modules match the current filter.' : 'Нет модулей по выбранному фильтру.'
    }</div>`;
    return;
  }

  grid.innerHTML = filtered.map((p) => {
    const name = isEn ? (p.name_en || p.name_ru) : (p.name_ru || p.name_en);
    const desc = isEn ? (p.desc_en || p.desc_ru) : (p.desc_ru || p.desc_en);
    const catMeta = _PLG_CATEGORY_LABELS[p.category] || { ru: p.category, en: p.category };
    const catLbl = isEn ? catMeta.en : catMeta.ru;

    let stLabel = isEn ? 'Active' : 'Активен';
    let stCls = 'on';
    let cardCls = 'plugin-card';
    if (!p.enabled) {
      stLabel = isEn ? 'Disabled' : 'Выключен';
      stCls = 'off';
      cardCls += ' is-disabled';
    } else if (p.status === 'error') {
      stLabel = isEn ? 'Error' : 'Ошибка';
      stCls = 'err';
      cardCls += ' is-error';
    }

    const bgTag = p.has_background_service
      ? `<span class="plugin-meta-chip">${isEn ? 'Background' : 'Фоновый сервис'}</span>`
      : `<span class="plugin-meta-chip">${isEn ? 'On-demand' : 'По запросу'}</span>`;

    const deps = Array.isArray(p.depends_on) && p.depends_on.length
      ? `<span class="plugin-dep-chip">${isEn ? 'Requires:' : 'Зависит от:'} ${esc(p.depends_on.map(_plgNameById).join(', '))}</span>`
      : '';

    const revDeps = Array.isArray(p.dependents) && p.dependents.length
      ? `<span class="plugin-dep-chip muted">${isEn ? 'Used by:' : 'Нужен для:'} ${esc(p.dependents.map(_plgNameById).join(', '))}</span>`
      : '';

    const errHtml = p.error
      ? `<div class="plugin-error-box">${esc(p.error)}</div>`
      : '';

    const verTag = p.is_external && p.version
      ? `<span class="plugin-meta-chip">v${esc(p.version)}</span>`
      : '';
    const authorTag = p.is_external && p.author
      ? `<span class="plugin-meta-chip">${esc(p.author)}</span>`
      : '';

    let settingsBtn = '';
    if (p.is_external && p.has_settings) {
      settingsBtn = `<button type="button" class="btn sec btn-sm" onclick="openExternalPluginConfig('${esc(p.id)}')">${isEn ? 'Config' : 'Настройки'}</button>`;
    } else if (p.settings_tab) {
      settingsBtn = `<button type="button" class="btn sec btn-sm" onclick="openPluginSettings('${esc(p.settings_tab)}')">${isEn ? 'Settings' : 'Настройки'}</button>`;
    }

    return `
      <div class="${cardCls}" data-plugin-id="${esc(p.id)}">
        <div class="plugin-card-head">
          <div class="plugin-card-title-wrap">
            <div class="plugin-card-title">${esc(name)}</div>
            <div class="plugin-card-cat">${esc(catLbl)}</div>
          </div>
          <div class="plugin-card-controls">
            <span class="plugin-status-pill ${stCls}">${esc(stLabel)}</span>
            <input type="checkbox" ${p.enabled ? 'checked' : ''} ${_plgBusy ? 'disabled' : ''} onchange="togglePluginUI('${esc(p.id)}', this.checked)" aria-label="${esc(name)}">
          </div>
        </div>
        <div class="plugin-card-desc">${esc(desc)}</div>
        ${errHtml}
        <div class="plugin-card-foot">
          <div class="plugin-card-tags">${bgTag}${verTag}${authorTag}${deps}${revDeps}</div>
          <div class="plugin-card-actions">${settingsBtn}</div>
        </div>
      </div>
    `;
  }).join('');
}

function _plgRenderAll() {
  _plgRenderProfiles();
  _plgRenderCategories();
  _plgRenderGrid();
  _plgSyncDisabledBanners();
}

export function applyPluginsState(d) {
  if (!d) return;
  if (Array.isArray(d.plugins)) _plgList = d.plugins;
  if (Array.isArray(d.plugin_profiles)) _plgProfiles = d.plugin_profiles;
  else if (Array.isArray(d.profiles)) _plgProfiles = d.profiles;
  if (typeof d.active_plugin_profile === 'string') _plgActiveProfile = d.active_plugin_profile;
  else if (typeof d.active_profile === 'string') _plgActiveProfile = d.active_profile;
  _plgRenderAll();
}

export async function loadPlugins() {
  try {
    const d = await apiGet('/api/plugins');
    if (d && d.ok) applyPluginsState(d);
  } catch (_e) {}
}

export function filterPluginsCategory(cat) {
  _plgCategory = String(cat || 'all');
  _plgRenderAll();
}

export function filterPluginsQuery(val) {
  _plgQuery = String(val || '');
  _plgRenderGrid();
}

export async function togglePluginUI(pluginId, enabled) {
  if (_plgBusy) return;
  _plgBusy = true;
  const isEn = _plgIsEn();
  try {
    const res = await apiPost('/api/plugins/toggle', { plugin_id: pluginId, enabled: !!enabled });
    if (res && res.ok) {
      applyPluginsState(res);
      const name = _plgNameById(pluginId);
      const msg = enabled
        ? (isEn ? `Enabled: ${name}` : `Включён: ${name}`)
        : (isEn ? `Disabled: ${name}` : `Выключен: ${name}`);
      showToast(msg);
    } else {
      showToast(res?.error || (isEn ? 'Failed to toggle module' : 'Не удалось переключить модуль'));
      await loadPlugins();
    }
  } catch (_e) {
    showToast(isEn ? 'Module toggle error' : 'Ошибка переключения модуля');
    await loadPlugins();
  } finally {
    _plgBusy = false;
    _plgRenderGrid();
  }
}

export async function applyPluginProfile(profileId) {
  if (_plgBusy) return;
  _plgBusy = true;
  const isEn = _plgIsEn();
  try {
    const res = await apiPost('/api/plugins/profile', { profile: profileId });
    if (res && res.ok) {
      applyPluginsState(res);
      const prof = _plgProfiles.find((p) => p.id === profileId);
      const pName = prof ? (isEn ? prof.name_en : prof.name_ru) : profileId;
      showToast(isEn ? `Profile applied: ${pName}` : `Профиль применён: ${pName}`);
    } else {
      showToast(res?.error || (isEn ? 'Failed to apply profile' : 'Не удалось применить профиль'));
    }
  } catch (_e) {
    showToast(isEn ? 'Profile update error' : 'Ошибка применения профиля');
  } finally {
    _plgBusy = false;
    _plgRenderGrid();
  }
}

export function openPluginSettings(tab) {
  if (tab) showTab(tab);
}

export async function enablePluginFromBanner(pluginId) {
  await togglePluginUI(pluginId, true);
}

export async function reloadExternalPluginsUI() {
  if (_plgBusy) return;
  _plgBusy = true;
  const isEn = _plgIsEn();
  try {
    const res = await apiPost('/api/plugins/reload', {});
    if (res && res.ok) {
      applyPluginsState(res);
      const cnt = Array.isArray(res.discovered) ? res.discovered.length : 0;
      showToast(isEn ? `Scanned plugins/ (${cnt} found)` : `Папка plugins/ пересканирована (${cnt})`);
    } else {
      showToast(res?.error || (isEn ? 'Rescan failed' : 'Не удалось пересканировать плагины'));
    }
  } catch (_e) {
    showToast(isEn ? 'Plugin rescan error' : 'Ошибка пересканирования плагинов');
  } finally {
    _plgBusy = false;
    _plgRenderGrid();
  }
}

export async function openExternalPluginConfig(pluginId) {
  const modal = $('extPluginConfigModal');
  const titleEl = $('extCfgTitle');
  const fieldsEl = $('extCfgFields');
  if (!modal || !fieldsEl) return;
  const isEn = _plgIsEn();
  _extCfgPluginId = String(pluginId || '');
  try {
    const d = await apiGet('/api/plugins/config?plugin_id=' + encodeURIComponent(_extCfgPluginId));
    if (!d || !d.ok) {
      showToast(d?.error || (isEn ? 'Failed to load config' : 'Не удалось загрузить настройки'));
      return;
    }
    _extCfgSchema = Array.isArray(d.schema) ? d.schema : [];
    const cfg = d.config || {};
    if (titleEl) {
      titleEl.textContent = `${_plgNameById(_extCfgPluginId)} — ${isEn ? 'Settings' : 'Настройки'}`;
    }
    if (!_extCfgSchema.length) {
      fieldsEl.innerHTML = `<div style="color:var(--muted);font-size:13px;">${isEn ? 'No configurable fields.' : 'Нет настраиваемых параметров.'}</div>`;
    } else {
      fieldsEl.innerHTML = _extCfgSchema.map((f) => {
        const key = String(f.key || '');
        const label = isEn ? (f.label_en || f.label_ru || key) : (f.label_ru || f.label_en || key);
        const ftype = String(f.type || 'text').toLowerCase();
        const val = cfg[key] !== undefined ? cfg[key] : (f.default ?? '');
        if (ftype === 'bool' || ftype === 'boolean' || ftype === 'checkbox') {
          return `
            <label class="ext-cfg-row" style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
              <span>${esc(label)}</span>
              <input type="checkbox" data-ext-key="${esc(key)}" ${val ? 'checked' : ''}>
            </label>
          `;
        }
        const inputType = (ftype === 'number' || ftype === 'int' || ftype === 'integer' || ftype === 'float') ? 'number' : 'text';
        const minAttr = f.min !== undefined ? ` min="${esc(f.min)}"` : '';
        const maxAttr = f.max !== undefined ? ` max="${esc(f.max)}"` : '';
        return `
          <div class="ext-cfg-row">
            <div style="font-size:12px;color:var(--muted);margin-bottom:4px;">${esc(label)}</div>
            <input type="${inputType}" data-ext-key="${esc(key)}" value="${esc(val)}"${minAttr}${maxAttr}>
          </div>
        `;
      }).join('');
    }
    modal.style.display = 'flex';
  } catch (_e) {
    showToast(isEn ? 'Config load error' : 'Ошибка загрузки настроек');
  }
}

export function closeExternalPluginConfig() {
  const modal = $('extPluginConfigModal');
  if (modal) modal.style.display = 'none';
  _extCfgPluginId = '';
  _extCfgSchema = [];
}

export async function saveExternalPluginConfig() {
  const fieldsEl = $('extCfgFields');
  if (!fieldsEl || !_extCfgPluginId) return;
  const isEn = _plgIsEn();
  const payload = {};
  for (const inp of fieldsEl.querySelectorAll('[data-ext-key]')) {
    const k = inp.getAttribute('data-ext-key');
    if (!k) continue;
    payload[k] = inp.type === 'checkbox' ? !!inp.checked : inp.value;
  }
  try {
    const res = await apiPost('/api/plugins/config', { plugin_id: _extCfgPluginId, config: payload });
    if (res && res.ok) {
      showToast(isEn ? 'Plugin settings saved' : 'Настройки плагина сохранены');
      closeExternalPluginConfig();
    } else {
      showToast(res?.error || (isEn ? 'Save failed' : 'Не удалось сохранить'));
    }
  } catch (_e) {
    showToast(isEn ? 'Save error' : 'Ошибка сохранения');
  }
}
