import { $, apiGet, apiPost, esc, showToast } from './api.js';
import { loadState } from './state.js';

export async function saveProfile() {
  const content = $('profile_md')?.value || '';
  await apiPost('/api/profile', { content });
  showToast('Профиль сохранён!');
}

export function toggleProfileInterview() {
  const dr = $('profileInterviewDrawer');
  if (!dr) return;
  const isOpen = dr.style.display !== 'none' && dr.style.display !== '';
  dr.style.display = isOpen ? 'none' : 'block';
  if (!isOpen && $('pi_name') && !$('pi_name').value && $('up_full_name')?.value) {
    $('pi_name').value = $('up_full_name').value;
  }
  if (!isOpen && $('pi_city') && !$('pi_city').value && $('up_city')?.value) {
    $('pi_city').value = $('up_city').value;
  }
}

export async function buildProfileFromInterview(saveNow = false) {
  const answers = {
    name: ($('pi_name')?.value || '').trim(),
    tone: ($('pi_tone')?.value || 'concise').trim(),
    occupation: ($('pi_occupation')?.value || '').trim(),
    media_sites: ($('pi_media_sites')?.value || '').trim(),
    city: ($('pi_city')?.value || '').trim(),
    avoid: ($('pi_avoid')?.value || '').trim(),
  };
  try {
    const res = await apiPost('/api/profile/interview_build', { answers, save: !!saveNow });
    if (res && res.ok) {
      if (res.preview_md && $('profile_md')) {
        $('profile_md').value = res.preview_md;
      }
      if (saveNow && res.saved) {
        showToast('Профиль собран и сохранён!');
        loadState();
      } else if (res.preview_md) {
        showToast('Вот что я запомнила — проверь и нажми «Сохранить»');
      } else {
        showToast('Заполни хотя бы одно поле выше');
      }
    }
  } catch (_e) {
    showToast('Не удалось собрать профиль');
  }
}

export async function addMem() {
  const key = ($('mem_key')?.value || '').trim();
  const fact = ($('mem_fact')?.value || '').trim();
  if (!key || !fact) return;
  await apiPost('/api/memory/add', { key, fact });
  if ($('mem_key')) $('mem_key').value = '';
  if ($('mem_fact')) $('mem_fact').value = '';
  showToast('Факт запомнен!');
  loadState();
}

export async function delMem(key) {
  await apiPost('/api/memory/delete', { key });
  loadState();
}

let _presetsCache = {};
let _draftSteps = [{ action: 'open_app', target: '' }];

const _ACTION_OPTIONS = [
  { value: 'open_app', label: 'Открыть программу', placeholder: 'Steam, Discord, Brave...' },
  { value: 'open_url', label: 'Открыть сайт', placeholder: 'https://youtube.com' },
  { value: 'minimize_app', label: 'Свернуть программу', placeholder: 'Brave, AyuGram...' },
  { value: 'maximize_app', label: 'Развернуть программу', placeholder: 'Brave, Discord...' },
  { value: 'close_app', label: 'Закрыть программу', placeholder: 'Discord, Steam...' },
  { value: 'close_all_apps', label: 'Закрыть все окна', placeholder: '' },
  { value: 'media', label: 'Музыка и звук', placeholder: '' },
  { value: 'power', label: 'Питание ПК', placeholder: '' },
  { value: 'hotkey', label: 'Нажать клавиши', placeholder: 'win+d или ctrl+shift+m' },
  { value: 'wait', label: 'Подождать', placeholder: '' },
  { value: 'say', label: 'Сказать фразу', placeholder: 'Фраза для ответа' },
];

const _MEDIA_OPTIONS = [
  { value: 'play_pause', label: 'Пауза / продолжить' },
  { value: 'next', label: 'Следующий трек' },
  { value: 'prev', label: 'Предыдущий трек' },
  { value: 'volume_up', label: 'Громче' },
  { value: 'volume_down', label: 'Тише' },
  { value: 'mute', label: 'Без звука' },
];

const _POWER_OPTIONS = [
  { value: 'shutdown', label: 'Выключить ПК' },
  { value: 'restart', label: 'Перезагрузить ПК' },
  { value: 'sleep', label: 'Спящий режим' },
  { value: 'hibernate', label: 'Гибернация' },
  { value: 'lock', label: 'Заблокировать экран' },
  { value: 'display_off', label: 'Погасить экран' },
];

const _TEMPLATES = {
  work: {
    name: 'работа',
    triggers: 'давай работать, рабочий режим, за работу',
    reply: 'Рабочее место готово!',
    steps: [
      { action: 'open_app', target: 'brave' },
      { action: 'open_app', target: 'ayugram' },
    ],
  },
  movie: {
    name: 'кино',
    triggers: 'вечерний режим, режим кино, смотреть сериал',
    reply: 'Приятного просмотра!',
    steps: [
      { action: 'open_url', target: 'https://www.youtube.com' },
      { action: 'minimize_app', target: 'ayugram' },
    ],
  },
  gaming: {
    name: 'игры',
    triggers: 'игровой режим, погнали играть, в игру',
    reply: 'Удачной игры!',
    steps: [
      { action: 'open_app', target: 'steam' },
      { action: 'open_app', target: 'discord' },
      { action: 'minimize_app', target: 'brave' },
    ],
  },
  sleep: {
    name: 'спать',
    triggers: 'я спать, спокойной ночи, режим сна',
    reply: 'Добрых снов!',
    steps: [
      { action: 'close_all_apps', target: '' },
      { action: 'power', target: 'shutdown', delay_seconds: 8 },
    ],
  },
};

function _defaultTargetForAction(act) {
  if (act === 'media') return 'play_pause';
  if (act === 'power') return 'sleep';
  return '';
}

function _formatStepSummary(step) {
  if (!step || typeof step !== 'object') return '';
  const act = String(step.action || '').toLowerCase();
  const tgt = String(step.target || '').trim();
  const mediaLabels = Object.fromEntries(_MEDIA_OPTIONS.map((o) => [o.value, o.label]));
  const powerLabels = Object.fromEntries(_POWER_OPTIONS.map((o) => [o.value, o.label]));
  if (act === 'open_app') return `Открыть ${tgt || 'программу'}`;
  if (act === 'open_url') return `Сайт ${tgt.replace(/^https?:\/\//i, '').replace(/\/$/, '') || '...'}`;
  if (act === 'close_app') return `Закрыть ${tgt || 'программу'}`;
  if (act === 'minimize_app') return `Свернуть ${tgt || 'окно'}`;
  if (act === 'maximize_app') return `Развернуть ${tgt || 'окно'}`;
  if (act === 'close_all_apps') return 'Закрыть все окна';
  if (act === 'media') return mediaLabels[tgt] || 'Музыка';
  if (act === 'power') {
    const lbl = powerLabels[tgt] || 'Питание ПК';
    return step.delay_seconds ? `${lbl} (${step.delay_seconds}с)` : lbl;
  }
  if (act === 'hotkey') return `Клавиши ${tgt || '...'}`;
  if (act === 'wait') return `Пауза ${step.seconds || 1}с`;
  if (act === 'say') return `Сказать «${tgt || '...'}»`;
  return act;
}

function renderRoutineSteps() {
  const box = $('routineStepsBuilder');
  if (!box) return;
  box.innerHTML = '';
  if (!_draftSteps.length) {
    _draftSteps = [{ action: 'open_app', target: '' }];
  }
  _draftSteps.forEach((step, idx) => {
    const act = step.action || 'open_app';
    const meta = _ACTION_OPTIONS.find((o) => o.value === act) || _ACTION_OPTIONS[0];
    const row = document.createElement('div');
    row.className = 'routine-step-row';

    const actSel = document.createElement('select');
    actSel.innerHTML = _ACTION_OPTIONS.map((o) => `<option value="${esc(o.value)}"${o.value === act ? ' selected' : ''}>${esc(o.label)}</option>`).join('');
    actSel.addEventListener('change', () => {
      const nextAct = actSel.value;
      const nextStep = { action: nextAct, target: _defaultTargetForAction(nextAct) };
      if (nextAct === 'wait') nextStep.seconds = 1;
      if (nextAct === 'power' && ['shutdown', 'restart', 'sleep'].includes(nextStep.target)) {
        nextStep.delay_seconds = 8;
      }
      _draftSteps[idx] = nextStep;
      renderRoutineSteps();
    });
    row.appendChild(actSel);

    const tgtWrap = document.createElement('div');
    tgtWrap.className = 'routine-step-target';
    if (act === 'close_all_apps') {
      tgtWrap.innerHTML = '<span class="routine-static-note">Все открытые окна</span>';
    } else if (act === 'media') {
      const sel = document.createElement('select');
      sel.innerHTML = _MEDIA_OPTIONS.map((o) => `<option value="${esc(o.value)}"${o.value === (step.target || 'play_pause') ? ' selected' : ''}>${esc(o.label)}</option>`).join('');
      sel.addEventListener('change', () => { _draftSteps[idx].target = sel.value; });
      tgtWrap.appendChild(sel);
    } else if (act === 'power') {
      const pWrap = document.createElement('div');
      pWrap.style.cssText = 'display:flex;gap:6px;align-items:center;';
      const sel = document.createElement('select');
      const curP = step.target || 'sleep';
      sel.innerHTML = _POWER_OPTIONS.map((o) => `<option value="${esc(o.value)}"${o.value === curP ? ' selected' : ''}>${esc(o.label)}</option>`).join('');
      sel.addEventListener('change', () => {
        _draftSteps[idx].target = sel.value;
        renderRoutineSteps();
      });
      pWrap.appendChild(sel);
      if (['shutdown', 'restart', 'sleep'].includes(curP)) {
        const secInp = document.createElement('input');
        secInp.type = 'number';
        secInp.min = '1';
        secInp.max = '300';
        secInp.value = String(step.delay_seconds ?? 8);
        secInp.title = 'Задержка (сек)';
        secInp.style.width = '72px';
        secInp.addEventListener('input', () => {
          _draftSteps[idx].delay_seconds = Number(secInp.value || 8);
        });
        pWrap.appendChild(secInp);
      }
      tgtWrap.appendChild(pWrap);
    } else if (act === 'wait') {
      const wInp = document.createElement('input');
      wInp.type = 'number';
      wInp.min = '0.2';
      wInp.max = '30';
      wInp.step = '0.5';
      wInp.value = String(step.seconds ?? 1);
      wInp.placeholder = 'Секунд';
      wInp.addEventListener('input', () => {
        _draftSteps[idx].seconds = Number(wInp.value || 1);
      });
      tgtWrap.appendChild(wInp);
    } else {
      const tInp = document.createElement('input');
      tInp.type = 'text';
      tInp.value = step.target || '';
      tInp.placeholder = meta.placeholder;
      tInp.addEventListener('input', () => {
        _draftSteps[idx].target = tInp.value;
      });
      tgtWrap.appendChild(tInp);
    }
    row.appendChild(tgtWrap);

    const ctrls = document.createElement('div');
    ctrls.className = 'routine-step-controls';
    const btnUp = document.createElement('button');
    btnUp.type = 'button';
    btnUp.className = 'btn sec btn-icon-sq';
    btnUp.title = 'Выше';
    btnUp.disabled = idx === 0;
    btnUp.innerHTML = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m18 15-6-6-6 6"/></svg>';
    btnUp.addEventListener('click', () => moveRoutineStep(idx, -1));

    const btnDown = document.createElement('button');
    btnDown.type = 'button';
    btnDown.className = 'btn sec btn-icon-sq';
    btnDown.title = 'Ниже';
    btnDown.disabled = idx === _draftSteps.length - 1;
    btnDown.innerHTML = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>';
    btnDown.addEventListener('click', () => moveRoutineStep(idx, 1));

    const btnDel = document.createElement('button');
    btnDel.type = 'button';
    btnDel.className = 'btn danger';
    btnDel.title = 'Удалить шаг';
    btnDel.textContent = '✕';
    btnDel.addEventListener('click', () => removeRoutineStep(idx));

    ctrls.appendChild(btnUp);
    ctrls.appendChild(btnDown);
    ctrls.appendChild(btnDel);
    row.appendChild(ctrls);
    box.appendChild(row);
  });
}

export function addRoutineStep(presetStep = null) {
  _draftSteps.push(presetStep ? { ...presetStep } : { action: 'open_app', target: '' });
  renderRoutineSteps();
}

export function moveRoutineStep(idx, dir) {
  const next = idx + dir;
  if (idx < 0 || next < 0 || idx >= _draftSteps.length || next >= _draftSteps.length) return;
  const tmp = _draftSteps[idx];
  _draftSteps[idx] = _draftSteps[next];
  _draftSteps[next] = tmp;
  renderRoutineSteps();
}

export function removeRoutineStep(idx) {
  if (_draftSteps.length <= 1) {
    _draftSteps = [{ action: 'open_app', target: '' }];
  } else {
    _draftSteps.splice(idx, 1);
  }
  renderRoutineSteps();
}

export function resetRoutineEditor() {
  if ($('routine_nl_prompt')) $('routine_nl_prompt').value = '';
  if ($('routine_name')) $('routine_name').value = '';
  if ($('routine_triggers')) $('routine_triggers').value = '';
  if ($('routine_reply')) $('routine_reply').value = '';
  _draftSteps = [{ action: 'open_app', target: '' }];
  renderRoutineSteps();
}

export function applyRoutineTemplate(key) {
  const tpl = _TEMPLATES[key];
  if (!tpl) return;
  if ($('routine_name')) $('routine_name').value = tpl.name;
  if ($('routine_triggers')) $('routine_triggers').value = tpl.triggers;
  if ($('routine_reply')) $('routine_reply').value = tpl.reply || '';
  _draftSteps = tpl.steps.map((s) => ({ ...s }));
  const box = $('routineEditorBox');
  if (box) box.open = true;
  renderRoutineSteps();
}

export async function generateRoutineDraft() {
  const prompt = ($('routine_nl_prompt')?.value || '').trim();
  if (!prompt) {
    showToast('Опиши словами, что должен делать сценарий');
    return;
  }
  const btn = $('btnGenRoutine');
  if (btn) { btn.disabled = true; btn.textContent = 'Собираю...'; }
  try {
    const res = await apiPost('/api/routine/generate', { prompt });
    if (!res?.ok) {
      showToast(res?.error || 'Не удалось собрать сценарий');
      return;
    }
    if ($('routine_name')) $('routine_name').value = res.name || '';
    if ($('routine_triggers')) $('routine_triggers').value = (res.triggers || []).join(', ');
    if ($('routine_reply')) $('routine_reply').value = res.reply || '';
    _draftSteps = (Array.isArray(res.steps) && res.steps.length) ? res.steps.map((s) => ({ ...s })) : [{ action: 'open_app', target: '' }];
    renderRoutineSteps();
    showToast('Сценарий собран — проверь шаги и нажми «Сохранить»');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Собрать'; }
  }
}

export async function runRoutine(name) {
  await apiPost('/api/routine/run', { name });
  showToast('Сценарий запущен: ' + name);
}

export function editRoutine(name) {
  const p = _presetsCache[name];
  if (!p) return;
  if ($('routine_name')) $('routine_name').value = name;
  if ($('routine_triggers')) $('routine_triggers').value = (p.triggers || []).join(', ');
  if ($('routine_reply')) $('routine_reply').value = p.reply || '';
  _draftSteps = (Array.isArray(p.steps) && p.steps.length) ? p.steps.map((s) => ({ ...s })) : [{ action: 'open_app', target: '' }];
  renderRoutineSteps();
  const box = $('routineEditorBox');
  if (box) box.open = true;
}

export async function saveRoutine() {
  const name = ($('routine_name')?.value || '').trim();
  const triggers_csv = ($('routine_triggers')?.value || '').trim();
  const reply = ($('routine_reply')?.value || '').trim();
  const cleanedSteps = _draftSteps
    .map((s) => ({ ...s, target: String(s.target || '').trim() }))
    .filter((s) => s.action === 'close_all_apps' || s.action === 'wait' || s.target !== '');
  if (!name || !cleanedSteps.length) {
    showToast('Укажи название и хотя бы один заполненный шаг');
    return;
  }
  const res = await apiPost('/api/routine/save', { name, triggers_csv, reply, steps: cleanedSteps });
  if (res?.error) {
    showToast(res.error);
    return;
  }
  showToast('Сценарий сохранён: ' + (res.name || name));
  resetRoutineEditor();
  const box = $('routineEditorBox');
  if (box) box.open = false;
  loadState();
}

export async function delRoutine(name) {
  await apiPost('/api/routine/delete', { name });
  loadState();
}

export async function toggleAutoSkillLearning(enabled) {
  const d = await apiPost('/api/skills/auto', { enabled: !!enabled });
  showToast(enabled ? 'Авто-обучение навыков включено' : 'Авто-обучение навыков выключено');
  if (!d || d.error) loadState();
}

export async function saveSkill() {
  const name = ($('skill_name')?.value || '').trim();
  const description = ($('skill_desc')?.value || '').trim();
  const triggers = ($('skill_triggers')?.value || '').trim();
  const instructions = ($('skill_body')?.value || '').trim();
  if (!name || !instructions) {
    showToast('Укажи название и инструкцию навыка');
    return;
  }
  const d = await apiPost('/api/skills/save', { name, description, triggers, instructions });
  if (d.ok) {
    if ($('skill_name')) $('skill_name').value = '';
    if ($('skill_desc')) $('skill_desc').value = '';
    if ($('skill_triggers')) $('skill_triggers').value = '';
    if ($('skill_body')) $('skill_body').value = '';
    const box = $('skillEditorBox');
    if (box) box.open = false;
    showToast('Навык сохранён: ' + (d.slug || name));
    loadState();
  } else {
    showToast(d.error || 'Не удалось сохранить навык');
  }
}

export async function delSkill(slug) {
  const d = await apiPost('/api/skills/delete', { slug });
  if (d.ok) showToast('Навык удалён');
  loadState();
}

export async function addCronJob() {
  const name = ($('cron_name')?.value || '').trim();
  const schedule = ($('cron_schedule')?.value || '').trim();
  const mode = ($('cron_mode')?.value || 'agent').trim();
  const deliver = ($('cron_deliver')?.value || 'island,telegram').trim();
  const prompt = ($('cron_prompt')?.value || '').trim();
  if (!schedule || !prompt) {
    showToast('Укажи расписание и текст задачи');
    return;
  }
  const d = await apiPost('/api/cron/add', { name, schedule, mode, deliver, prompt });
  if (d.ok) {
    if ($('cron_name')) $('cron_name').value = '';
    if ($('cron_schedule')) $('cron_schedule').value = '';
    if ($('cron_prompt')) $('cron_prompt').value = '';
    const box = $('cronEditorBox');
    if (box) box.open = false;
    showToast('Автозадача создана');
    loadState();
  } else {
    showToast(d.error || 'Не удалось создать задачу');
  }
}

export async function toggleCronJob(id) {
  await apiPost('/api/cron/toggle', { id });
  loadState();
}

export async function runCronJob(id) {
  showToast('Запускаю задачу...');
  const d = await apiPost('/api/cron/run', { id });
  showToast(d.ok ? 'Задача выполнена' : (d.error || 'Ошибка запуска'));
  loadState();
}

export async function delCronJob(id) {
  await apiPost('/api/cron/delete', { id });
  loadState();
}

export async function cancelSubagent(id) {
  const d = await apiPost('/api/subagents/cancel', { id });
  if (d.ok) showToast('Фоновая задача остановлена');
  loadState();
}

export function applyMemoryState(d) {
  if ($('profile_md')) $('profile_md').value = d.profile_md || '';
  renderRoutineSteps();

  const rl = $('routinesList');
  if (rl) {
    rl.innerHTML = '';
    const presets = d.presets || {};
    _presetsCache = presets;
    const rKeys = Object.keys(presets);
    if (!rKeys.length) {
      const brand = ((d && d.assistant_name) || '').trim() || 'Пятница';
      rl.textContent = `Пока нет сценариев. Создай ниже или скажи: «${brand}, давай создадим сценарий»`;
    }
    for (const k of rKeys) {
      const p = presets[k] || {};
      const steps = p.steps || [];
      const summaryTxt = steps.map(_formatStepSummary).filter(Boolean).join(' → ');
      const trigs = (p.triggers || []).slice(0, 3).map((t) => `<span class="mcp-badge feat">${esc(t)}</span>`).join(' ');
      const replyHint = p.reply ? `<div style="font-size:11px;color:var(--muted);margin-top:3px;">Ответ: «${esc(p.reply)}»</div>` : '';
      const div = document.createElement('div');
      div.className = 'list-item';
      const info = document.createElement('div');
      info.innerHTML = `<div><b>${esc(k)}</b></div>${summaryTxt ? `<div class="routine-summary-line">${esc(summaryTxt)}</div>` : ''}${trigs ? `<div style="margin-top:4px;display:flex;flex-wrap:wrap;gap:4px;">${trigs}</div>` : ''}${replyHint}`;
      const acts = document.createElement('span');
      acts.style.cssText = 'display:flex;gap:6px;';
      const runBtn = document.createElement('button');
      runBtn.className = 'btn sec btn-icon-sq';
      runBtn.type = 'button';
      runBtn.title = 'Запустить';
      runBtn.innerHTML = '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>';
      runBtn.addEventListener('click', () => runRoutine(k));
      const editBtn = document.createElement('button');
      editBtn.className = 'btn sec btn-icon-sq';
      editBtn.type = 'button';
      editBtn.title = 'Редактировать';
      editBtn.innerHTML = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
      editBtn.addEventListener('click', () => editRoutine(k));
      const delBtn = document.createElement('button');
      delBtn.className = 'btn danger';
      delBtn.type = 'button';
      delBtn.title = 'Удалить';
      delBtn.textContent = '✕';
      delBtn.addEventListener('click', () => delRoutine(k));
      acts.append(runBtn, editBtn, delBtn);
      div.append(info, acts);
      rl.appendChild(div);
    }
  }

  const ml = $('memoryList');
  if (ml) {
    ml.innerHTML = '';
    const mKeys = Object.keys(d.memories || {});
    if (!mKeys.length) ml.textContent = 'Память пуста.';
    for (const k of mKeys) {
      const div = document.createElement('div');
      div.className = 'list-item';
      const lbl = document.createElement('span');
      lbl.innerHTML = `<b>${esc(k)}</b>: ${esc(d.memories[k])}`;
      const btn = document.createElement('button');
      btn.className = 'btn danger';
      btn.type = 'button';
      btn.textContent = '✕';
      btn.addEventListener('click', () => delMem(k));
      div.append(lbl, btn);
      ml.appendChild(div);
    }
  }

  const sl = $('skillsList');
  if ($('auto_skill_learning')) $('auto_skill_learning').checked = d.auto_skill_learning !== false;
  const sBadge = $('badgeSkillsCount');
  const skills = Array.isArray(d.skills) ? d.skills : [];
  if (sBadge) sBadge.textContent = `${skills.length} шт.`;
  if (sl) {
    sl.innerHTML = '';
    if (!skills.length) {
      sl.textContent = 'Навыков пока нет — ассистент будет сам сохранять сюда удачные рецепты действий.';
    }
    for (const sk of skills) {
      const div = document.createElement('div');
      div.className = 'list-item';
      const trig = sk.triggers ? `<div style="font-size:11px;color:var(--muted);margin-top:2px;">Триггеры: ${esc(sk.triggers)}</div>` : '';
      const info = document.createElement('div');
      info.innerHTML = `<div><b>${esc(sk.name)}</b> <span class="mcp-badge feat">${esc(sk.slug)}</span></div><div style="font-size:12px;color:var(--muted);margin-top:2px;">${esc(sk.description || '')}</div>${trig}`;
      const btn = document.createElement('button');
      btn.className = 'btn danger';
      btn.type = 'button';
      btn.title = 'Удалить';
      btn.textContent = '✕';
      btn.addEventListener('click', () => delSkill(sk.slug));
      div.append(info, btn);
      sl.appendChild(div);
    }
  }

  const cl = $('cronJobsList');
  const cBadge = $('badgeCronCount');
  const jobs = Array.isArray(d.cron_jobs) ? d.cron_jobs : [];
  if (cBadge) cBadge.textContent = `${jobs.length} шт.`;
  if (cl) {
    cl.innerHTML = '';
    if (!jobs.length) {
      cl.textContent = 'Автозадач нет. Добавь ниже или скажи голосом: «Каждое утро в 8:30 проверяй погоду и телегу».';
    }
    for (const jb of jobs) {
      const div = document.createElement('div');
      div.className = 'list-item';
      const stCls = jb.enabled ? 'on' : '';
      const stTxt = jb.enabled ? 'Вкл' : 'Пауза';
      const lastTxt = jb.last_run_at ? ` · запуск: ${esc(jb.last_run_at.slice(0, 16).replace('T', ' '))}` : '';
      const info = document.createElement('div');
      info.innerHTML = `<div><b>${esc(jb.name)}</b> <span class="status-tag ${stCls}" style="margin-left:4px;">${stTxt}</span></div><div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(jb.schedule_label || jb.schedule_raw || '')}${lastTxt}</div>`;
      const acts = document.createElement('span');
      acts.style.cssText = 'display:flex;gap:5px;';
      const runBtn = document.createElement('button');
      runBtn.className = 'btn sec btn-icon-sq';
      runBtn.type = 'button';
      runBtn.title = 'Выполнить сейчас';
      runBtn.innerHTML = '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>';
      runBtn.addEventListener('click', () => runCronJob(jb.id));
      const togBtn = document.createElement('button');
      togBtn.className = 'btn sec btn-sm';
      togBtn.type = 'button';
      togBtn.textContent = jb.enabled ? 'Пауза' : 'Вкл';
      togBtn.addEventListener('click', () => toggleCronJob(jb.id));
      const delBtn = document.createElement('button');
      delBtn.className = 'btn danger';
      delBtn.type = 'button';
      delBtn.title = 'Удалить';
      delBtn.textContent = '✕';
      delBtn.addEventListener('click', () => delCronJob(jb.id));
      acts.append(runBtn, togBtn, delBtn);
      div.append(info, acts);
      cl.appendChild(div);
    }
  }

  const subEl = $('subagentsList');
  const subBadge = $('badgeSubagentsCount');
  const tasks = Array.isArray(d.subagents) ? d.subagents : [];
  if (subBadge) subBadge.textContent = `${tasks.length} шт.`;
  if (subEl) {
    subEl.innerHTML = '';
    if (!tasks.length) {
      subEl.textContent = 'Фоновых задач нет — скажи например «Найди в фоне 3 автосервиса рядом и сравни цены».';
    }
    const statusMap = {
      running: ['В работе', 'on'],
      queued: ['В очереди', ''],
      done: ['Готово', 'on'],
      error: ['Ошибка', ''],
      cancelled: ['Отменено', ''],
    };
    for (const tk of tasks) {
      const [stLabel, stCls] = statusMap[tk.status] || [tk.status || '—', ''];
      const isLive = tk.status === 'running' || tk.status === 'queued';
      const detail = tk.result ? tk.result.slice(0, 140) : (tk.error || tk.goal || '');
      const div = document.createElement('div');
      div.className = 'list-item';
      const info = document.createElement('div');
      info.innerHTML = `<div><b>${esc(tk.title || tk.id)}</b> <span class="status-tag ${stCls}" style="margin-left:4px;">${esc(stLabel)}</span></div><div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(detail)}</div>`;
      div.appendChild(info);
      if (isLive) {
        const cBtn = document.createElement('button');
        cBtn.className = 'btn danger';
        cBtn.type = 'button';
        cBtn.textContent = 'Отменить';
        cBtn.addEventListener('click', () => cancelSubagent(tk.id));
        div.appendChild(cBtn);
      } else {
        const sp = document.createElement('span');
        sp.style.cssText = 'font-size:11px;color:var(--muted);white-space:nowrap;';
        sp.textContent = `${Math.round(Number(tk.elapsed_ms || 0) / 1000)} с`;
        div.appendChild(sp);
      }
      subEl.appendChild(div);
    }
  }

  _renderEngineerStatus(d.engineer_status || {});

  if ($('recall_enabled') && 'recall_enabled' in d) $('recall_enabled').checked = !!d.recall_enabled;
  if ($('recall_pause_games') && 'recall_pause_games' in d) $('recall_pause_games').checked = !!d.recall_pause_games;
  if ($('recall_days') && d.recall_days) $('recall_days').value = String(d.recall_days);
  const rStats = d.recall_stats || {};
  const rBadge = $('badgeRecallStats');
  if (rBadge) {
    const cnt = Number(rStats.count || 0);
    const kb = Number(rStats.size_kb || 0);
    rBadge.textContent = kb > 0 ? `${cnt} · ${kb} КБ` : `${cnt} событий`;
  }
  const activeSearch = ($('recallQuery')?.value || '').trim();
  if (!activeSearch) {
    _renderRecallItems(Array.isArray(rStats.recent) ? rStats.recent : []);
  }

  _renderDesktopScenes(Array.isArray(d.desktop_scenes) ? d.desktop_scenes : [], d);
}

function _renderDesktopScenes(scenes, d) {
  const listEl = $('desktopScenesList');
  const badge = $('badgeScenesCount');
  const hint = $('scenesHotkeyHint');
  if (badge) badge.textContent = `${scenes.length} шт.`;
  if (hint && d) {
    const sk = String(d.scene_save_hotkey || 'alt+f5').toUpperCase();
    const lk = String(d.scene_load_hotkey || 'alt+f9').toUpperCase();
    hint.textContent = `Хоткеи: ${sk} — быстрое сохранение (вкладки, окна, папки, музыка и контекст), ${lk} — восстановить 1-в-1.`;
  }
  if (!listEl) return;
  listEl.innerHTML = '';
  if (!scenes.length) {
    listEl.textContent = 'Сохранённых сцен пока нет — нажми «Сохранить (F5)» или Alt+F5.';
    return;
  }
  for (const sc of scenes) {
    const sid = String(sc.scene_id || '');
    const safeId = sid.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    const cnt = sc.counts || {};
    const stats = `${Number(cnt.windows || 0)} окон · ${Number(cnt.tabs || 0)} вкладок · ${Number(cnt.folders || 0)} папок`;
    const musicTag = sc.music_label ? ` · ${esc(sc.music_label)}` : '';
    const updTag = sc.updated_label ? ` · ${esc(sc.updated_label)}` : '';
    const ctxHtml = sc.context_summary
      ? `<div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(sc.context_summary)}</div>`
      : '';
    const div = document.createElement('div');
    div.className = 'list-item';
    div.innerHTML = `<div style="min-width:0;flex:1;"><div><b>${esc(sc.name || sid)}</b>${sc.is_quicksave ? ' <span class="mcp-badge feat">F5/F9</span>' : ''} <span style="font-size:11.5px;color:var(--muted);">${esc(stats + musicTag + updTag)}</span></div>${ctxHtml}</div><span style="display:flex;gap:6px;"><button class="btn sec btn-sm" type="button" onclick="restoreDesktopSceneUI('${safeId}')">Восстановить</button><button class="btn danger" type="button" title="Удалить" onclick="deleteDesktopSceneUI('${safeId}')">✕</button></span>`;
    listEl.appendChild(div);
  }
}

export async function saveDesktopSceneUI() {
  const name = ($('scene_name')?.value || '').trim();
  const note = ($('scene_note')?.value || '').trim();
  const res = await apiPost('/api/scenes/save', { name, note });
  if (res && res.ok) {
    if ($('scene_name')) $('scene_name').value = '';
    if ($('scene_note')) $('scene_note').value = '';
    showToast(res.message || 'Сцена сохранена');
    _renderDesktopScenes(Array.isArray(res.scenes) ? res.scenes : []);
  } else {
    showToast((res && res.error) || 'Не удалось сохранить сцену');
  }
}

export async function restoreDesktopSceneUI(sceneId) {
  const res = await apiPost('/api/scenes/restore', { name: sceneId || 'quicksave' });
  if (res && res.ok) showToast(res.message || 'Сцена восстановлена');
  else showToast((res && res.error) || 'Сцена не найдена');
}

export async function deleteDesktopSceneUI(sceneId) {
  const res = await apiPost('/api/scenes/delete', { name: sceneId });
  if (res && res.ok) {
    showToast(`Удалена сцена «${res.name || sceneId}»`);
    _renderDesktopScenes(Array.isArray(res.scenes) ? res.scenes : []);
  }
}

function _renderRecallItems(items) {
  const box = $('recallResults');
  if (!box) return;
  box.innerHTML = '';
  if (!items || !items.length) {
    box.textContent = 'История пока пуста — открой любой сайт или папку, и всё появится здесь локально.';
    return;
  }
  for (const it of items) {
    const div = document.createElement('div');
    div.className = 'list-item';
    const domOrApp = it.domain || it.app || it.kind || '';
    const meta = [domOrApp, it.when].filter(Boolean).join(' · ');
    const snip = it.snippet ? `<div style="font-size:11px;color:var(--muted);margin-top:2px;">${esc(it.snippet)}</div>` : '';
    const targetUrl = String(it.url || '').trim();
    const info = document.createElement('div');
    info.style.cssText = 'min-width:0;flex:1;';
    info.innerHTML = `<div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"><b>${esc(it.title || it.url || 'Без названия')}</b></div><div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(meta)}</div>${snip}`;
    div.appendChild(info);
    if (targetUrl) {
      const openBtn = document.createElement('button');
      openBtn.className = 'btn sec btn-sm';
      openBtn.type = 'button';
      openBtn.textContent = 'Открыть';
      openBtn.addEventListener('click', () => openRecallUrl(targetUrl));
      div.appendChild(openBtn);
    }
    box.appendChild(div);
  }
}

export async function saveRecallSettings() {
  const res = await apiPost('/api/recall/settings', {
    enabled: !!$('recall_enabled')?.checked,
    pause_in_games: !!$('recall_pause_games')?.checked,
    retention_days: Number($('recall_days')?.value || 14),
  });
  if (res && res.ok) showToast('Настройки Recall сохранены');
}

export async function searchRecallUI() {
  const q = ($('recallQuery')?.value || '').trim();
  const res = await apiGet(`/api/recall/search?q=${encodeURIComponent(q)}&limit=12`);
  if (res && res.ok) _renderRecallItems(res.matches || []);
}

export async function clearRecallUI() {
  const res = await apiPost('/api/recall/clear', {});
  if (res && res.ok) {
    if ($('recallQuery')) $('recallQuery').value = '';
    showToast(`Очищено записей: ${res.deleted || 0}`);
    loadState();
  }
}

let _engineerPresets = {};
let _engineerEffective = 'claude_code';
let _engineerFridayProxy = '';

function _resolveEngineerBackendKey() {
  const cfg = $('engineer_backend')?.value || 'auto';
  return cfg === 'auto' ? (_engineerEffective || 'claude_code') : cfg;
}

function _resolveEngineerModelValue() {
  const presetEl = $('engineer_model_preset');
  const customEl = $('engineer_model_custom');
  if (!presetEl) return (customEl?.value || '').trim();
  return presetEl.value === '__custom__' ? (customEl?.value || '').trim() : String(presetEl.value || '').trim();
}

function _populateEngineerModelSelect(selectedModel) {
  const presetEl = $('engineer_model_preset');
  const customEl = $('engineer_model_custom');
  if (!presetEl) return;
  if (document.activeElement === presetEl || (customEl && document.activeElement === customEl)) return;

  const key = _resolveEngineerBackendKey();
  const list = Array.isArray(_engineerPresets[key]) && _engineerPresets[key].length
    ? _engineerPresets[key]
    : [{ value: '', label: 'По умолчанию CLI' }];

  presetEl.innerHTML = '';
  for (const item of list) {
    const opt = document.createElement('option');
    opt.value = String(item.value ?? '');
    opt.textContent = String(item.label || item.value || 'По умолчанию');
    presetEl.appendChild(opt);
  }
  const customOpt = document.createElement('option');
  customOpt.value = '__custom__';
  customOpt.textContent = 'Свой ID модели...';
  presetEl.appendChild(customOpt);

  const cur = String(selectedModel || '').trim();
  const hasMatch = list.some((it) => String(it.value ?? '') === cur);
  if (hasMatch) {
    presetEl.value = cur;
    if (customEl) customEl.style.display = 'none';
  } else if (cur) {
    presetEl.value = '__custom__';
    if (customEl) {
      customEl.style.display = '';
      customEl.value = cur;
    }
  } else {
    presetEl.value = '';
    if (customEl) customEl.style.display = 'none';
  }
}

export function onEngineerBackendChange() {
  _populateEngineerModelSelect(_resolveEngineerModelValue());
}

export function onEngineerModelPresetChange() {
  const presetEl = $('engineer_model_preset');
  const customEl = $('engineer_model_custom');
  if (!presetEl || !customEl) return;
  const isCustom = presetEl.value === '__custom__';
  customEl.style.display = isCustom ? '' : 'none';
  if (isCustom) customEl.focus();
}

export function onEngineerNetModeChange() {
  const mode = $('engineer_net_mode')?.value || 'direct';
  const wrap = $('engineer_proxy_wrap');
  const hint = $('engineerNetHint');
  if (wrap) wrap.style.display = mode === 'custom' ? '' : 'none';
  if (hint) {
    if (mode === 'friday_proxy') {
      hint.textContent = _engineerFridayProxy
        ? `Используется прокси Пятницы: ${_engineerFridayProxy}`
        : 'Прокси Пятницы не настроен (укажите его в разделе Xray или выше в поле Прокси).';
    } else if (mode === 'custom') {
      hint.textContent = 'CLI-агент пойдёт только через указанный ниже прокси.';
    } else {
      hint.textContent = 'Работает напрямую без прокси Пятницы (оптимально для реселлеров и системного VPN).';
    }
  }
}

function _renderEngineerStatus(st) {
  if (!st || typeof st !== 'object') return;
  if (st.model_presets && typeof st.model_presets === 'object') {
    _engineerPresets = st.model_presets;
  }
  _engineerEffective = st.effective && st.effective !== 'off' && st.effective !== 'unavailable' ? st.effective : 'claude_code';
  _engineerFridayProxy = String(st.friday_proxy || '').trim();

  const eb = $('engineer_backend');
  if (eb && st.configured && document.activeElement !== eb) eb.value = st.configured;
  const ew = $('engineer_workdir');
  if (ew) {
    if (document.activeElement !== ew) ew.value = st.configured_workdir || '';
    if (st.workdir) ew.placeholder = `По умолчанию: ${st.workdir}`;
  }
  const et = $('engineer_timeout_sec');
  if (et && st.timeout_sec && document.activeElement !== et) et.value = String(st.timeout_sec);
  const ec = $('engineer_confirm');
  if (ec && 'confirm_required' in st && document.activeElement !== ec) ec.checked = !!st.confirm_required;

  _populateEngineerModelSelect(st.model || '');

  const ef = $('engineer_effort');
  if (ef && st.effort && document.activeElement !== ef) ef.value = st.effort;

  const nm = $('engineer_net_mode');
  if (nm && st.net_mode && document.activeElement !== nm) nm.value = st.net_mode;
  const px = $('engineer_proxy');
  if (px && document.activeElement !== px) px.value = st.custom_proxy || '';
  onEngineerNetModeChange();

  const badge = $('badgeEngineerEffective');
  const backends = st.backends || {};
  const eff = st.effective || 'auto';
  const effLabel = (backends[eff] && backends[eff].label) || (eff === 'off' ? 'Выключен' : eff);
  if (badge) {
    badge.textContent = `Активен: ${effLabel}`;
    badge.className = eff === 'off' || eff === 'unavailable' ? 'status-tag' : 'status-tag on';
  }
  const box = $('engineerDetectedBadges');
  if (box) {
    box.innerHTML = '';
    for (const id of ['claude_code', 'codex', 'gemini_cli', 'builtin']) {
      const info = backends[id];
      if (!info) continue;
      const ok = !!info.available;
      const tag = document.createElement('span');
      tag.className = ok ? 'status-tag on' : 'status-tag';
      tag.textContent = `${info.label}: ${ok ? 'Найден' : 'Не найден'}`;
      box.appendChild(tag);
    }
  }
}

export async function saveEngineerSettings(silent = false) {
  const btn = $('btnSaveEngineer');
  if (btn && !silent) btn.disabled = true;
  const payload = {
    engineer_backend: $('engineer_backend')?.value || 'auto',
    engineer_workdir: ($('engineer_workdir')?.value || '').trim(),
    engineer_timeout_sec: Number($('engineer_timeout_sec')?.value || 300),
    engineer_confirm: $('engineer_confirm')?.checked !== false,
    engineer_model: _resolveEngineerModelValue(),
    engineer_effort: $('engineer_effort')?.value || 'default',
    engineer_net_mode: $('engineer_net_mode')?.value || 'direct',
    engineer_proxy: ($('engineer_proxy')?.value || '').trim(),
  };
  try {
    const res = await apiPost('/api/settings', payload);
    if (!silent) {
      if (res && !res.error) showToast('Настройки Инженера сохранены');
      else showToast((res && res.error) || 'Не удалось сохранить настройки Инженера');
    }
    await loadState();
    return res;
  } finally {
    if (btn && !silent) btn.disabled = false;
  }
}

export async function testEngineerBackend() {
  const btn = $('btnTestEngineer');
  const backend = $('engineer_backend')?.value || 'auto';
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Проверяю...';
  }
  try {
    await saveEngineerSettings(true);
    const res = await apiPost('/api/engineer/test', { backend });
    if (res && res.ok) {
      showToast(`Инженер (${res.backend}) работает: ${String(res.reply || 'OK').slice(0, 60)}`);
    } else {
      showToast((res && res.error) || 'Проверка не прошла');
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Проверить движок';
    }
  }
}

export async function openRecallUrl(url) {
  if (!url) return;
  const res = await apiPost('/api/recall/open', { url });
  if (res && res.ok) showToast('Открыто');
  else showToast((res && res.error) || 'Не удалось открыть');
}
