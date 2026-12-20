import {invitation} from './invite.js';
import {agents} from './scenarios.js';

const digits = [...'123456789'];
const routes = document.querySelector('#routes');
const contacts = document.querySelector('#contacts');
const quick = document.querySelector('#quick');
const echo = {number:'0', label:'Проверка связи', check:true};
let zero = echo;
let current = [];

export function lookup(number) {
  if (number === '0') return zero;
  return current.find(item => item.number === number);
}

export function forCall(call) {
  if (call?.source === 'check') return echo;
  if (call?.source === 'dispatcher') return zero;
  return call?.line_id && current.find(item => item.id === call.line_id);
}

export function pending() {
  return current.find(item => item.has_response);
}

export function status(item) {
  if (!item) return 'Свободна';
  if (item.check) return 'Телефон повторит ваш ответ вслух';
  if (item.dispatcher) return 'Диспетчер · вопросы и управление линиями';
  if (item.demo) return 'Тест · готовая реплика';
  if (item.has_response) return 'Есть ответ · снимите трубку';
  const state = item.unpaired ? 'Подключите чат' : item.waiting ? 'Агент слушает' :
    item.delivered ? 'Доставлено' : item.direct ? 'Прямая линия' : 'Голосовая почта';
  const count = item.pending - item.delivered;
  return count ? state + ' · в очереди ' + count : state;
}

function buttonFor(item, name, dial) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'line-button';
  const badge = document.createElement('span');
  badge.className = 'line-number';
  badge.textContent = name;
  const label = document.createElement('span');
  const title = document.createElement('b');
  const subtitle = document.createElement('small');
  title.textContent = item?.label || 'Свободна';
  subtitle.textContent = item ? status(item) : '';
  label.append(title, subtitle);
  button.append(badge, label);
  if (!item) button.classList.add('empty-line');
  if (item?.direct || item?.waiting || item?.has_response) button.classList.add('listening');
  button.onclick = () => dial(name);
  return button;
}

export function populate(lines, dial, move, connect, dispatcher) {
  zero = dispatcher ? {number:'0', label:dispatcher, dispatcher:true} : echo;
  current = [...lines];
  for (const demo of agents) {
    if (!lookup(demo.number)) current.push({number:demo.number, label:demo.name, demo:true});
  }
  routes.replaceChildren();
  contacts.replaceChildren();
  quick.replaceChildren();
  const first = pending() || current.find(row => row.waiting || row.direct) || lines[0];
  if (first) {
    const shortcut = buttonFor(first, first.number, connect);
    const arrow = document.createElement('span');
    arrow.className = 'quick-action';
    arrow.textContent = first.has_response ? 'Послушать' : 'Позвонить';
    shortcut.append(arrow);
    quick.append(shortcut);
  }
  quick.hidden = !first;
  contacts.append(buttonFor(zero, '0', dial));
  for (const number of digits) {
    const item = lookup(number);
    const row = document.createElement('div');
    row.className = 'route';
    row.append(buttonFor(item, number, item ? dial : edit));
    if (item && !item.demo) {
      const editButton = document.createElement('button');
      editButton.className = 'icon-btn edit-line';
      editButton.innerHTML = '<svg><use href="/icons.svg#pen"/></svg>';
      editButton.title = 'Настроить линию ' + number;
      editButton.setAttribute('aria-label', editButton.title);
      editButton.onclick = () => edit(number);
      row.append(editButton);
      const select = document.createElement('select');
      select.setAttribute('aria-label', 'Кнопка для ' + item.label);
      for (const target of digits) select.add(new Option(target, target));
      select.value = number;
      select.onchange = async () => {
        const target = select.value;
        select.value = number;
        if (target !== number) await move(number, target, item.id);
      };
      row.append(select);
    }
    if (item) contacts.append(buttonFor(item, number, dial));
    routes.append(row);
  }
  const check = document.createElement('div');
  check.className = 'route';
  check.append(buttonFor(zero, '0', dial));
  routes.append(check);
  document.querySelector('#new-line').disabled = !available().length;
  if (editor.open && !$('#invite').hidden && editing) {
    const row = current.find(row => row.id === editing.id);
    if (row && !row.unpaired) {
      editor.close();
      $('#line-note').hidden = false;
      $('#line-note').textContent = 'Агент подключён к линии ' + row.number + '.';
    }
  }
}

export function openLine(id) {
  const match = current.find(item => id && item.id === id);
  if (match) edit(match.number);
}

export function illuminate(num) {
  for (const key of document.querySelectorAll('#digits .key')) {
    const agent = lookup(key.dataset.key);
    key.classList.toggle('selected', key.dataset.key === num);
    key.classList.toggle('available', Boolean(agent?.id));
    key.classList.toggle('listening', Boolean(agent?.waiting || agent?.direct));
    key.classList.toggle('unread', Boolean(agent?.has_response));
    if (agent) key.title = 'Линия ' + key.dataset.key + ' · ' + agent.label;
    else if (digits.includes(key.dataset.key)) key.title = 'Линия ' + key.dataset.key + ' свободна';
  }
}

const $ = q => document.querySelector(q);
const editor = $('#line-editor');
const name = $('#line-name');
let editing, slot, post;

function available() {
  return digits.filter(n => !lookup(n)?.id);
}

function panel(selector) {
  for (const page of ['#editor-form', '#invite', '#confirm-release']) $(page).hidden = page !== selector;
  $('#editor-error').hidden = true;
}

function edit(number) {
  const item = lookup(number);
  editing = item?.id ? item : null;
  const slots = available();
  const first = slots.find(n => !lookup(n)) || slots[0];
  slot = number || first;
  if (!slot) return;
  name.value = editing?.label || '';
  panel('#editor-form');
  $('#editor-title').textContent = editing ? 'Линия ' + slot : 'Создать линию';
  $('#editor-save').textContent = editing ? 'Сохранить название' : 'Создать линию';
  $('#editor-code').hidden = !editing?.unpaired;
  $('#editor-voice').hidden = !editing || $('#voices').hidden;
  if (editing) $('#editor-voice').href = '/voices?' + new URLSearchParams({line:editing.id});
  $('#editor-release').hidden = !editing;
  $('#slot-list').hidden = Boolean(editing);
  const hint = () => {
    $('#editor-hint').textContent = editing ? (editing.unpaired ?
      'Чат ещё не подключён. Новый код отменит предыдущий.' :
      'При переименовании чат и его сообщения сохранятся.') :
      (lookup(slot)?.demo ? 'Линия заменит тестовый сценарий на этой кнопке. ' : '') +
      'Вы получите одноразовый код для подключения чата. До этого можно оставить сообщение.';
  };
  $('#slot-list div').replaceChildren(...digits.map(n => {
    const label = document.createElement('label');
    const input = document.createElement('input');
    input.type = 'radio';
    input.name = 'slot';
    input.value = n;
    input.checked = n === slot;
    input.disabled = !slots.includes(n);
    input.onchange = () => { slot = n; hint(); };
    label.title = lookup(n)?.label || 'Свободна';
    label.append(input, n);
    return label;
  }));
  hint();
  editor.showModal();
  name.focus();
}

function showInvite(data) {
  editing = {...editing, ...data, unpaired:true};
  panel('#invite');
  $('#editor-title').textContent = 'Подключить чат';
  $('#invite-note').textContent = 'Линия ' + slot + ' · ' + editing.label;
  $('#invite-code').textContent = data.code;
  $('#invite-ttl').textContent = 'Код действует до ' + new Date(data.expires * 1000)
    .toLocaleTimeString('ru-RU',{hour:'2-digit', minute:'2-digit'}) + '. Передайте его только нужному агенту.';
  $('#invite-url').textContent = location.origin + '/mcp';
  $('#invite-text').textContent = invitation(data.code);
  $('#invite-copy').textContent = 'Скопировать запрос';
}

async function change(action) {
  if (editor.hasAttribute('aria-busy')) return;
  const value = name.value.trim();
  editor.setAttribute('aria-busy','true');
  $('#editor-error').hidden = true;
  try {
    const result = await post('/api/lines/' + action, {number:slot, line_id:editing?.id, label:value});
    if (!editor.open) return;
    if (result.code) showInvite(result);
    else editor.close();
  } catch (error) {
    $('#editor-error').textContent = error.message;
    $('#editor-error').hidden = false;
  } finally {
    editor.removeAttribute('aria-busy');
  }
}

export function setupEditor(api, selected) {
  post = api;
  $('#new-line').onclick = () => edit();
  $('#bind-selected').onclick = () => edit(selected());
  $('#editor-close').onclick = $('#invite-done').onclick = () => editor.close();
  $('#editor-form').onsubmit = e => {
    e.preventDefault();
    change(editing ? 'rename' : 'create');
  };
  $('#editor-code').onclick = () => change('invite');
  $('#editor-release').onclick = () => {
    panel('#confirm-release');
    $('#release-note').textContent = 'Отключить «' + editing.label + '» от кнопки ' + slot +
      '? Ключ чата перестанет работать. Если остались непрочитанные сообщения, линия сохранится.';
  };
  $('#release-now').onclick = () => change('release');
  $('#release-back').onclick = () => panel('#editor-form');
  $('#invite-copy').onclick = async () => {
    try {
      await navigator.clipboard.writeText($('#invite-text').textContent);
      $('#invite-copy').textContent = 'Скопировано';
    } catch {
      window.getSelection().selectAllChildren($('#invite-text'));
      $('#invite-copy').textContent = 'Текст выделен. Нажмите ⌘C';
    }
  };
  editor.onclose = () => {
    $('#invite-code').textContent = $('#invite-text').textContent = '';
    editing = null;
  };
}
