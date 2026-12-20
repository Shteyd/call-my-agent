import {localHost, localAt} from './runtime.js';
import {lift, press} from './phone.js';
import {keypad, unlock} from './audio.js';
import {invitation} from './invite.js';
import {request, Samples} from './admin-api.js';
import {DispatcherVoice} from './dispatcher-voice.js';

const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const node = (tag, text, cls) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
const labelButton = (el, name) => {
  el.title = name;
  el.setAttribute('aria-label', name);
};
const numberFormat = n => Number(n).toLocaleString('ru-RU');
const timeFormat = n => new Date(n).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});
const updateTime = () => { $('time').textContent = timeFormat(Date.now()); };
const requested = new URLSearchParams(location.search).get('line');
const keys = [...'123456789'];
const digits = all('#digits button');
const samples = new Samples(showAudio, showError);
const sound = new DispatcherVoice(() => { samples.stop(); updateChoice(); });
let state, online = false, reading, retry, stale = false, saving = false, tones = false;
let selected, previous, page = 'voice', choice, followDefault, engine;
let flashTimer, invitationData, invitationTimer;
const route = key => state?.lines.find(r => r.number === key);
const voice = id => state?.voices.find(v => v.id === id);
const line = () => route(selected);
const sources = () => state.lines.filter(r => r.direct && r.pc_voice);
const isZero = () => selected === '0';
const canEdit = () => online && !stale && !saving && !state?.busy;
const effective = row => state.overrides[row?.id] || state.preferences.voice;
const savedVoice = () => isZero() ? state.dispatcher.voice : effective(line());
const visibleVoice = () => page === 'general' ? $('default-voice').value : choice;
const originalEngine = () => isZero() ? state.dispatcher.engine : voice(savedVoice())?.engine;
const supportsModels = id => state.dispatcher.references.includes(id);
const model = (id, type) => supportsModels(id) && type
  ? state.dispatcher.models.find(item => item.id === type) : voice(id);
const pickedEngine = id => {
  if (!isZero() || !supportsModels(id)) return voice(id)?.engine;
  if (id === choice) return engine;
  if (id === state.dispatcher.voice) return state.dispatcher.engine;
  return supportsModels(choice) ? engine : voice(id)?.engine;
};
const lineTitle = number => number === '0' ? 'Диспетчер' : route(number)?.label || 'Свободная кнопка';

function statusFor(row) {
  if (!row) return 'Нажмите «Создать линию», чтобы занять кнопку';
  if (row.has_response) return 'Есть ответ';
  if (row.unpaired) return 'Ожидает подключения чата';
  if (row.direct) return 'Прямой чат';
  if (row.waiting) return 'Агент на связи';
  return 'Голосовая почта';
}

function flash(text, delay = 3100) {
  clearTimeout(flashTimer);
  $('toast').hidden = !text;
  $('toast').textContent = text;
  if (text && delay) flashTimer = setTimeout(() => flash(''), delay);
}

function showError(error) {
  flash('');
  $('error').textContent = error?.name === 'TypeError' ? 'Не удалось связаться с телефоном.' : error.message;
  $('error').hidden = false;
  if (error.status === 409) observe(true);
}

function confirmAction(title, text, yes, destructive = false) {
  const dialog = $('confirm');
  if (dialog.open) return Promise.resolve(false);
  $('confirm-title').textContent = title;
  $('confirm-text').textContent = text;
  $('yes').textContent = yes;
  $('yes').classList.toggle('destructive', destructive);
  dialog.returnValue = '';
  return new Promise(resolve => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'apply'), {once:true});
    $('yes').onclick = () => dialog.close('apply');
    dialog.showModal();
    $('cancel').focus();
  });
}

function generalChanges() {
  const prefs = state.preferences;
  return $('default-voice').value !== prefs.voice || Number($('speed').value) !== prefs.speed ||
    Number($('pause').value) !== prefs.pause || $('adaptive').checked !== prefs.adaptive;
}

function voiceChanges() {
  if (isZero()) {
    const settings = sound.values(voice(choice));
    return choice !== savedVoice() || engine !== originalEngine() ||
      settings.gender !== state.dispatcher.gender || settings.tts_line !== state.dispatcher.tts_line;
  }
  if (!line()) return false;
  return (followDefault ? '' : choice) !== (state.overrides[line().id] || '');
}

function zeroChanges() {
  const d = state.dispatcher;
  return d.name !== $('dispatcher-name').value.trim() ||
    d.enabled !== $('enabled').checked || d.search !== $('web-search').checked;
}

function dirty() {
  if (!state) return false;
  if (page === 'general') return state.speech && generalChanges();
  if (!line() && !isZero()) return Boolean($('new-label').value.trim());
  if (page === 'voice') return state.speech && voiceChanges();
  return isZero() ? zeroChanges() : $('label').value.trim() !== line().label;
}

async function navigate(number, section = 'voice', {force=false, fromKey=false} = {}) {
  if (!state || saving) return;
  if (section === 'voice' && number !== '0' && !route(number)) section = 'line';
  if (!force && number === selected && section === page) {
    if (fromKey && window.matchMedia('(max-width:820px)').matches) {
      $('editor').scrollIntoView({block:'nearest',behavior:'instant'});
    }
    return;
  }
  samples.stop();
  if (!force && dirty() && !await confirmAction(
    'Отменить изменения?', 'Вы ещё не сохранили настройки. Перейти без сохранения?', 'Перейти'
  )) return;
  if (number !== selected) previous = selected;
  selected = number;
  page = section;
  $('error').hidden = true;
  flash('');
  render();
  if (fromKey && window.matchMedia('(max-width:820px)').matches) {
    $('editor').scrollIntoView({block:'nearest', behavior:'instant'});
  }
}

function drawScreen() {
  if (!state) return;
  const general = page === 'general';
  const pending = samples.current;
  const key = general ? '*' : selected;
  const v = voice(visibleVoice());
  const profile = state.dispatcher;
  const title = !online ? 'Нет связи' : pending
    ? pending.source ? 'Воспроизведение' : 'Готовлю голос…'
    : general ? 'Общий голос' : isZero() ? profile.name : line()?.label || 'Свободно';
  $('line-label').textContent = general ? 'ОБЩИЕ' : 'ЛИНИЯ 0' + selected;
  const sub = pending?.name || (!state.speech ? 'Без озвучки' :
    !general && !isZero() && !line() ? 'Новая линия' : v?.name || 'Недоступен');
  if (!$('screen').querySelector('.route-label')) {
    const detail = node('span', null, 'voice-line');
    detail.innerHTML = '<svg><use href="/icons.svg#wave"/></svg><span></span>';
    $('screen').replaceChildren(node('span', null, 'route-label'), detail);
  }
  const first = $('screen').querySelector('.route-label');
  const second = $('screen').querySelector('.voice-line span');
  if (first.textContent !== title) first.textContent = title;
  if (second.textContent !== sub) second.textContent = sub;
  for (const button of digits) {
    const k = button.dataset.key;
    const r = route(k);
    const used = k === '0' ? profile.enabled : Boolean(r);
    button.classList.toggle('selected', k === key);
    button.setAttribute('aria-pressed', String(k === key));
    button.classList.toggle('available', used);
    button.classList.toggle('listening', Boolean(k === '0' ? profile.enabled : r?.waiting || r?.direct));
    button.classList.toggle('unread', !!r?.has_response);
    const label = k === '#' ? 'Показать все линии' : k === '*' ? 'Общие настройки' :
      'Линия ' + k + ' · ' + lineTitle(k) + (r ? ' · ' + (voice(effective(r))?.name || '') : '');
    labelButton(button, label);
  }
}

function drawHeading() {
  const item = line();
  const zero = isZero();
  const general = page === 'general';
  $('number').textContent = general ? '✱' : selected;
  $('title').textContent = general ? 'Настройки речи' : lineTitle(selected);
  const enabled = state.dispatcher.enabled;
  const status = general ? 'Для всех линий' : zero ?
    state.dispatcher.name + ' · ' + (enabled ? 'На кнопке 0' : 'На кнопке 0 работает эхо') :
    item ? 'Линия ' + selected + ' · ' + statusFor(item) : 'Линия ' + selected;
  $('status').textContent = status;
  $('led').className = (general || (zero ? enabled : item?.direct || item?.waiting)) ?
    'online' : item ? 'wait' : '';
  $('line-tab').textContent = zero ? 'Диспетчер' : 'Линия';
}

function render() {
  $('loading').hidden = true;
  $('content').hidden = false;
  for (const el of all('[data-page]')) el.setAttribute('aria-pressed',String(el.dataset.page === page));
  const directoryEntry = line();
  sound.reset(state.dispatcher,sources(),state.preferences.speed);
  choice = savedVoice();
  engine = originalEngine();
  followDefault = !isZero() && !state.overrides[directoryEntry?.id];
  $('search').value = '';
  $('search').hidden = true;
  $('find').setAttribute('aria-pressed','false');
  const empty = page !== 'general' && !isZero() && !directoryEntry;
  const speechOff = !state.speech && (page === 'general' || page === 'voice');
  const view = empty ? 'empty' : speechOff ? '' : page === 'line' && isZero() ? 'zero' : page;
  for (const name of ['voice','line','empty','general','zero']) $(name+'-page').hidden = name !== view;
  $('speech-off').hidden = Boolean(view);
  $('new-label').value = '';
  drawHeading();
  if (view === 'voice') drawVoices();
  if (view === 'line') drawLine();
  if (view === 'zero') drawZero();
  if (view === 'general') drawGeneral();
  drawScreen();
  updateControls();
}

function voiceHost(item, id, speed = state.preferences.speed) {
  return item?.pc_voice && voice(id)?.uses_pc && speed === 1 ? 'ПК' : localHost;
}

function cost(info) {
  return !info?.available ? 'Эта модель недоступна в текущем режиме.' :
    !info.cached ? 'При первом использовании загрузится ' + info.size + '.' : '';
}

function drawVoices() {
  $('picker-label').textContent = isZero() ? 'Голос диспетчера' : 'Голос линии';
  $('inherit-row').hidden = isZero();
  $('inherit').checked = followDefault;
  $('inherit-row').title = 'Использовать общий голос · ' + (voice(state.preferences.voice)?.name || '');
  $('all-voices').href = '/voices?line=' + (isZero() ? 'dispatcher' : line().id);
  $('model').replaceChildren(...state.dispatcher.models.map(v => {
    const option = new Option(v.title,v.id);
    option.disabled = !v.available;
    return option;
  }));
  drawChoices();
}

function drawChoices() {
  const query = $('search').value.trim().toLowerCase();
  function rank(v) {
    if (v.id === savedVoice()) return 5;
    if (v.saved || v.trained) return 4;
    if (supportsModels(v.id)) return 3;
    return v.cached ? 2 : 1;
  }
  const entries = state.voices.filter(v => (!isZero() || v.dispatcher)
    && [v.name,v.model,v.style].join(' ').toLowerCase().includes(query))
    .sort((a,b) => rank(b) - rank(a));
  const buttons = entries.map(v => {
    const row = node('div', null, 'voice-option');
    row.dataset.voice = v.id;
    const play = node('button', null, 'listen-sample');
    play.type = 'button';
    play.dataset.preview = v.id;
    play.onclick = () => playVoice(v.id);
    const label = node('label'), name = node('span');
    const radio = node('input');
    radio.type = 'radio';
    radio.name = 'voice';
    radio.value = v.id;
    radio.onchange = () => selectVoice(v.id);
    name.append(node('b', v.name),node('small'));
    name.title = v.name;
    label.append(name,radio);
    row.append(play,label);
    return row;
  });
  $('choices').replaceChildren(...(buttons.length ? buttons : [node('p','Подходящих голосов нет')]));
  $('choices').scrollTop = 0;
  updateChoice();
}

function selectVoice(id, inherit = false) {
  samples.stop();
  engine = pickedEngine(id);
  choice = id;
  followDefault = inherit;
  $('error').hidden = true;
  updateChoice();
  drawScreen();
}

function updateChoice() {
  if (!$('voice-page').hidden) {
    sound.show(voice(choice),isZero());
    $('inherit').checked = followDefault;
    $('model-field').hidden = !(isZero() && supportsModels(choice));
    $('model').value = engine;
    const info = model(choice,engine);
    $('download').textContent = !info && isZero() ?
      'Голос не установлен. Пока диспетчер будет говорить голосом Дмитрия.' : cost(info);
    $('download').hidden = !$('download').textContent;
    for (const row of all('.voice-option')) {
      const v = voice(row.dataset.voice);
      const m = model(v.id,pickedEngine(v.id));
      const current = v.id === choice;
      const radio = row.querySelector('input');
      row.classList.toggle('checked',current);
      radio.checked = current;
      radio.disabled = !m?.available || saving;
      const suffix = !m?.available ? 'Недоступен' : !m.cached ? '↓ '+m.size : v.style;
      const detail = [m?.title || v.model,suffix].filter(Boolean).join(' · ');
      row.querySelector('small').textContent = detail;
      row.querySelector('small').title = detail;
    }
    const via = isZero() ? (sound.onPC(voice(choice)) ? 'ПК' : localHost) : voiceHost(line(), choice);
    $('host').textContent = 'В трубке · ' + via;
    $('host').classList.toggle('pc',via === 'ПК');
  }
  updateControls();
}

function showAudio(item) {
  lift(!!item);
  $('device').classList.toggle('preview', !!item);
  drawScreen();
  updateControls();
}

function updatePlayer() {
  const item = samples.current;
  for (const play of all('[data-preview]')) {
    const id = play.dataset.preview;
    const playing = item?.voice === id;
    play.disabled = !canEdit() || !model(id,pickedEngine(id))?.available;
    labelButton(play, (playing ? 'Остановить' : 'Послушать') + ' · ' + voice(id).name);
    play.setAttribute('aria-pressed',String(playing));
    play.setAttribute('aria-busy',String(playing && !item.source));
    play.innerHTML = playing ?
      '<svg viewBox="0 0 20 20"><rect x="4" y="4" width="12" height="12" rx="2"/></svg>' :
      '<svg viewBox="0 0 20 20"><path d="M5 3.8q0-1.1 1-.6l10 6q1.3.8 0 1.6L6 16.9q-1 .5-1-.6Z"/></svg>';
  }
  const loading = !item?.source;
  const main = $('listen');
  const active = item?.voice === choice;
  const text = active ? loading ? 'Готовлю пример…' : 'Остановить' : 'Послушать голос';
  main.querySelector('span').textContent = text;
  labelButton(main,active ? 'Остановить' : text);
  main.setAttribute('aria-pressed',String(active));
  $('default-listen').setAttribute('aria-pressed',String(!!item));
  labelButton($('default-listen'),item ? 'Остановить' : 'Послушать общий голос');
  labelButton($('handset'),item ? 'Остановить пример' : 'Послушать голос в браузере');
  labelButton($('answer'),item ? 'Остановить пример' : 'Послушать голос');
}

async function playVoice(id = visibleVoice()) {
  if (!state || !canEdit()) return;
  const v = voice(id);
  if (!state.speech || !v) return flash('Голос недоступен.');
  const zero = page !== 'general' && isZero();
  const type = zero ? pickedEngine(id) : v.engine;
  const info = model(id,type);
  if (!info?.available) return flash('Голос недоступен в текущем режиме.');
  const text = $('phrase').value.trim() || ($('voice-page').hidden ? $('phrase').defaultValue : '');
  if (!text) {
    if (!$('voice-page').hidden) $('phrase').focus();
    return flash('Введите фразу для пробы.');
  }
  const speed = page === 'general' ? Number($('speed').value) : state.preferences.speed;
  const body = zero ? {voice:id,voice_model:supportsModels(id) ? type : '',text,
    ...sound.values(v)} : {voice:id,speed,text};
  $('error').hidden = true;
  if (!info.cached) {
    samples.stop();
    if (!await confirmAction('Загрузить модель?', (info.title || info.model) + ' займёт ' + info.size +
      ' на диске. После загрузки прозвучит пример.', 'Загрузить')) return;
  }
  if (!canEdit()) return;
  await samples.play(zero ? 'admin/preview' : 'preview', body, state.config, v.name);
  if (samples.current?.voice === id && samples.current.source) {
    for (const item of state.voices) if (item.engine === type) item.cached = true;
    for (const item of state.dispatcher.models) if (item.id === type) item.cached = true;
    updateChoice();
  }
}

function drawTelemetry() {
  const r = line();
  const rows = [
    ['Голос',voice(effective(r))?.name || 'Недоступен'],
    ['Озвучка в трубке',state.speech ? voiceHost(r,effective(r)) : 'Выключена'],
    ['Распознавание',state.speech ? r.pc_recognition ? 'ПК' : localHost : 'Выключено'],
    ['В очереди',String(r.pending)],
  ];
  $('telemetry').replaceChildren(...rows.map(([name, value]) => {
    const el = node('div');
    el.append(node('span',name),node('b',value));
    return el;
  }));
}

function drawLine() {
  const r = line();
  $('label').value = r.label;
  drawTelemetry();
  $('invite').hidden = !r.unpaired;
  $('swap').replaceChildren(new Option('Выберите кнопку',''), ...keys.filter(k => k !== selected)
    .map(k => new Option(k + ' · ' + (route(k)?.label || 'Свободна'), k)));
  showMove();
}

function showMove() {
  const dest = route($('swap').value);
  $('move').textContent = dest ? 'Обменять' : 'Перенести';
  $('move-note').textContent = dest ?
    'Линии поменяются кнопками. У каждого чата останутся его голос и сообщения.' :
    'Голос и сообщения останутся с чатом при переносе.';
  updateControls();
}

function drawZero() {
  const d = state.dispatcher;
  $('dispatcher-name').value = d.name;
  $('enabled').checked = d.enabled;
  $('web-search').checked = d.search;
  showProvider();
}

function showProvider() {
  const d = state.dispatcher;
  $('provider').textContent = !d.supports_search ? 'Поиск недоступен для этой модели.' :
    d.ready ? d.provider + ' подключён. Вопросы к модели расходуют токены.' :
    'Для поиска подключите модель в настройках диспетчера.';
}

function drawGeneral() {
  const prefs = state.preferences;
  $('default-voice').replaceChildren(...state.voices.map(v => {
    const opt = new Option(v.name + ' · ' + v.model, v.id);
    opt.disabled = !v.available;
    return opt;
  }));
  $('default-voice').value = prefs.voice;
  $('speed').value = prefs.speed;
  $('pause').value = prefs.pause;
  $('adaptive').checked = prefs.adaptive;
  showSettings();
}

function showSettings() {
  $('speed-value').textContent = numberFormat($('speed').value) + '×';
  $('pause-value').textContent = ($('adaptive').checked ? 'до ' : '') + numberFormat($('pause').value) + ' с';
  const v = voice($('default-voice').value);
  const note = cost(v) || (v?.uses_pc && Number($('speed').value) !== 1 ?
    'При темпе, отличном от 1×, озвучка перейдёт ' + localAt + '.' : '');
  $('general-download').hidden = !note;
  $('general-download').textContent = note;
  drawScreen();
  updateControls();
}

function updateControls() {
  const link = $('connection');
  link.className = online ? 'online' : 'error';
  link.querySelector('span').textContent = !online ? 'Нет связи' :
    state.busy ? 'Идёт разговор' : state.desk ? 'Телефон на связи' : 'Сервер на связи';
  const note = !online ? 'Нет связи с сервером. Пробую снова…' :
    stale ? 'Настройки изменились в другом окне. Обновите панель перед сохранением.' :
    saving ? 'Сохраняю настройки…' : state.busy ? 'Идёт звонок. После отбоя можно будет сохранить изменения.' : '';
  $('state-note').hidden = !note;
  $('state-note').querySelector('span').textContent = note;
  $('refresh').hidden = online && !stale;
  if (!state) return;
  const blocked = !canEdit();
  for (const el of all('[data-page], [data-shortcut], #digits button, #directory-open, #again')) el.disabled = saving;
  for (const el of all('#content input, #content textarea, #content select')) {
    if (el.type !== 'radio') el.disabled = saving;
  }
  for (const row of all('.voice-option')) {
    const id = row.dataset.voice;
    row.querySelector('input').disabled = saving || !model(id,pickedEngine(id))?.available;
  }
  const changed = !$('voice-page').hidden && voiceChanges();
  $('apply').hidden = $('reset-voice').hidden = !changed;
  $('host').hidden = changed;
  $('apply').disabled = blocked || (!followDefault && !model(choice,engine)?.available);
  $('listen').className = changed ? 'secondary' : 'primary';
  $('listen').disabled = blocked || !model(choice,engine)?.available;
  $('default-listen').disabled = blocked || !voice($('default-voice').value)?.available;
  $('answer').disabled = $('handset').disabled = blocked || !state.speech;
  $('reset-voice').disabled = $('different').disabled = saving;
  const renaming = !$('line-page').hidden && $('label').value.trim() !== line().label;
  $('rename').hidden = !renaming;
  $('rename').disabled = blocked || !renaming || !$('label').value.trim();
  $('invite').disabled = blocked || renaming;
  $('release').disabled = blocked || renaming || !!(line()?.pending || line()?.has_response);
  $('release').title = line()?.pending || line()?.has_response ? 'Сначала разберите сообщения линии' : '';
  $('move').disabled = blocked || renaming || !$('swap').value;
  $('create-form').querySelector('button').disabled = blocked || !$('new-label').value.trim();
  $('save-default').disabled = blocked || !generalChanges() || !voice($('default-voice').value)?.available;
  $('save-zero').disabled = blocked || !zeroChanges() || !$('dispatcher-name').value.trim();
  $('web-search').disabled = saving || !state.dispatcher.supports_search;
  updatePlayer();
}

function showDirectory() {
  if (!state || saving) return;
  $('routes').replaceChildren(...[...keys,'0'].map(k => {
    const row = route(k);
    const name = k === '0' ? state.dispatcher.voice : row && effective(row);
    const b = node('button',null,!name ? 'free' : '');
    b.append(node('b',k),node('span',k === '0' ? 'Диспетчер' : row?.label || 'Свободна'),
      node('small',voice(name)?.name || (name ? '' : '+ Создать')));
    b.setAttribute('aria-current',String(k === selected && page !== 'general'));
    b.onclick = () => {
      $('directory').close();
      navigate(k, 'voice', {fromKey:true});
    };
    return b;
  }));
  if (!$('directory').open) $('directory').showModal();
}

function display(next, reset=false) {
  online = true;
  const changed = state?.config !== next.config;
  if (next.busy) samples.stop();
  if (invitationData && !next.lines.some(r => r.id === invitationData.id && r.unpaired)) {
    $('pairing').close();
  }
  if (!reset && (stale || (changed && dirty()))) {
    stale = true;
    samples.stop();
    state.revision = next.revision;
    state.busy = next.busy;
    updateControls();
    return;
  }
  stale = false;
  if (changed) samples.clear();
  state = next;
  if (!selected) {
    selected = /^[0-9]$/.test(requested) ? requested :
      state.lines.find(r => r.direct)?.number || state.lines[0]?.number || (state.dispatcher.enabled ? '0' : '1');
  }
  if (changed || reset) {
    if (page === 'voice' && !line() && !isZero()) page = 'line';
    render();
    if ($('directory').open) showDirectory();
  } else {
    drawScreen();
    drawHeading();
    sound.routes(sources(),state.preferences.speed);
    if (!$('line-page').hidden) drawTelemetry();
    if (!$('zero-page').hidden) showProvider();
    updateChoice();
  }
}

// Subscribe without a browser call ID. A second tab cannot answer incoming calls here.
function stopReading() {
  clearTimeout(retry);
  reading?.abort();
  reading = null;
}

async function observe(immediate = false, reset = false) {
  if (saving) return;
  stopReading();
  const ticket = reading = new AbortController();
  try {
    const query = !immediate && state ? '?since=' + encodeURIComponent(state.revision) : '';
    const next = await request('admin' + query, {signal:ticket.signal});
    if (reading !== ticket) return;
    display(next,reset);
  } catch (error) {
    if (reading !== ticket) return;
    if (!(error instanceof TypeError) && !error.status) throw error;
    online = false;
    samples.stop();
    drawScreen();
    updateControls();
  } finally {
    if (ticket === reading && !document.hidden) retry = setTimeout(() => observe(!online),online ? 100 : 2200);
  }
}

async function save(path, body, message, {number=selected, section=page, warning, config=state.config}={}) {
  if (!canEdit()) return;
  if (warning && !warning.cached && !await confirmAction('Загрузить модель?',cost(warning),'Загрузить и сохранить')) return;
  if (!canEdit()) return;
  stopReading();
  samples.stop();
  saving = true;
  $('error').hidden = true;
  updateControls();
  let result;
  try {
    result = await request(path,{body,config});
    const next = result.config ? result : await request('admin');
    if (selected !== number) previous = selected;
    selected = number;
    page = section;
    display(next,true);
    flash(message);
    if (result.code) showPair(result);
  } catch (error) {
    if (result) {
      stale = true;
      showError(new Error('Сохранено. Обновите панель, чтобы получить новые настройки.'));
    } else showError(error);
  } finally {
    saving = false;
    updateControls();
    observe(true);
  }
}

function showPair(result) {
  if (!line()?.unpaired) return;
  invitationData = {code:result.code, id:line().id};
  $('pair-hint').textContent = 'Линия ' + selected + ' · ' + line().label +
    '. Вставьте запрос в нужный чат с подключённым Call My Agent.';
  $('code').textContent = result.code;
  $('copy').textContent = 'Скопировать запрос для чата';
  $('copy').disabled = false;
  $('expires').textContent = 'Одноразовый код действует до ' + timeFormat(result.expires*1000) + '.';
  $('pairing').showModal();
  clearTimeout(invitationTimer);
  invitationTimer = setTimeout(() => {
    invitationData = null;
    $('copy').disabled = true;
    $('code').textContent = 'Время вышло';
    $('expires').textContent = 'Новый код можно получить во вкладке «Линия».';
  },Math.max(0,result.expires*1000-Date.now()));
}

$('pairing').onclose = () => {
  clearTimeout(invitationTimer);
  invitationData = null;
  $('code').textContent = '';
  $('pair-hint').textContent = '';
};
$('copy').onclick = async () => {
  if (!invitationData) return;
  const text = invitation(invitationData.code);
  try {
    await navigator.clipboard.writeText(text);
    $('copy').textContent = 'Скопировано';
  } catch {
    $('pair-hint').textContent = text;
    const range = document.createRange();
    range.selectNodeContents($('pair-hint'));
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    $('copy').textContent = 'Скопируйте выделенный текст вручную';
  }
};
for (const b of all('[data-close]')) b.onclick = () => b.closest('dialog').close();
$('guide').onclick = () => $('manual').showModal();
$('directory-open').onclick = showDirectory;
$('refresh').onclick = async () => {
  if (dirty() && !await confirmAction('Обновить настройки?', 'Несохранённые изменения будут отменены.', 'Обновить')) return;
  $('error').hidden = true;
  observe(true,true);
};
for (const b of all('[data-page]')) b.onclick = () => navigate(selected,b.dataset.page);
$('to-voices').onclick = $('zero-voice').onclick = () => navigate(selected);
$('line-only').onclick = () => navigate(selected,'line');
$('search').oninput = drawChoices;
$('find').onclick = () => {
  const input = $('search');
  input.hidden = !input.hidden;
  $('find').setAttribute('aria-pressed',String(!input.hidden));
  if (!input.hidden) input.focus();
  else {
    input.value = '';
    drawChoices();
  }
};
$('inherit').onchange = () => {
  const inherit = $('inherit').checked;
  selectVoice(inherit ? state.preferences.voice : state.overrides[line().id] || choice,inherit);
};
$('model').onchange = () => {
  samples.stop();
  engine = $('model').value;
  updateChoice();
};
$('phrase').oninput = () => samples.stop();
const phrases = [$('phrase').value,'Сейчас проверю расписание и сразу тебе отвечу.',
  'Утром шёл дождь, а к вечеру выглянуло солнце. Может, прогуляемся?',
  'Алло, хорошо меня слышишь? Давай проверим, как звучит мой голос.'];
$('different').onclick = () => {
  samples.stop();
  $('phrase').value = phrases[(phrases.indexOf($('phrase').value)+1)%phrases.length];
};
$('listen').onclick = $('default-listen').onclick = () => playVoice();
$('reset-voice').onclick = () => { samples.stop(); render(); };
$('apply').onclick = () => {
  if (isZero()) {
    save('admin/dispatcher',{voice:choice,voice_model:supportsModels(choice) ? engine : '',
      ...sound.values(voice(choice))},
      'Голос диспетчера сохранён',{warning:state.dispatcher.enabled && model(choice,engine)});
  } else {
    save('voices/assign',{line_id:line().id, voice:followDefault ? '' : choice},
      'Линия ' + selected + ' · ' + voice(choice).name,{warning:!followDefault && voice(choice)});
  }
};
for (const el of all('#general-page input, #default-voice')) el.oninput = () => {
  samples.stop();
  showSettings();
};
$('general-page').onsubmit = e => {
  e.preventDefault();
  const id = $('default-voice').value;
  save('preferences',{voice:id,speed:Number($('speed').value),pause:Number($('pause').value),
    adaptive:$('adaptive').checked},'Общие настройки сохранены',{warning:voice(id)});
};
for (const el of all('#zero-page input, #label, #new-label')) el.oninput = updateControls;
$('zero-page').onsubmit = e => {
  e.preventDefault();
  const enabled = $('enabled').checked;
  save('admin/dispatcher',{name:$('dispatcher-name').value.trim(),enabled,search:$('web-search').checked},
    'Настройки диспетчера сохранены',{warning:enabled && !state.dispatcher.enabled && model(choice,engine)});
};
const target = () => ({line_id:line().id, number:selected});
$('create-form').onsubmit = e => {
  e.preventDefault();
  save('lines/create',{number:selected,label:$('new-label').value.trim()},'Линия создана',{section:'voice'});
};
$('rename-form').onsubmit = e => {
  e.preventDefault();
  save('lines/rename',{...target(),label:$('label').value.trim()},'Название сохранено');
};
$('invite').onclick = async () => {
  const body = target(), config = state.config;
  if (await confirmAction('Заменить код?', 'Прежний код подключения перестанет действовать.', 'Получить код'))
    save('lines/invite',body,'Новый код готов',{config});
};
$('swap').onchange = showMove;
$('move').onclick = async () => {
  const number = $('swap').value, other = route(number), config = state.config;
  const body = {...target(),target:number};
  const title = other ? 'Поменять линии местами?' : 'Перенести на кнопку ' + number + '?';
  const text = '«' + line().label + '» займёт кнопку ' + number + '.' +
    (other ? ' «' + other.label + '» перейдёт на кнопку ' + selected + '.' : '');
  if (await confirmAction(title,text,$('move').textContent))
    save('lines/move',body,'Назначение кнопок сохранено',{number,config});
};
$('release').onclick = async () => {
  const body = target(), config = state.config;
  if (await confirmAction('Освободить кнопку ' + selected + '?',
    'Чат «' + line().label + '» потеряет доступ к линии. Для нового подключения понадобится новый код.',
    'Освободить',true)) save('lines/release',body,'Кнопка свободна',{config});
};

function handleKey(key) {
  if (!state || saving) return;
  press(key);
  if (tones) { unlock(); keypad(key); }
  if (key === '#') return showDirectory();
  if (key === '*') return navigate(selected,'general',{fromKey:true});
  navigate(key,'voice',{fromKey:true});
}
for (const b of digits) b.onclick = () => handleKey(b.dataset.key);
for (const b of all('[data-shortcut]')) b.onclick = () => handleKey(b.dataset.shortcut);
function setTones(on) {
  tones = on;
  labelButton($('speaker'),(on ? 'Выключить' : 'Включить') + ' звук клавиш');
  $('speaker').setAttribute('aria-pressed', String(on));
  for (const icon of all('#lcd-speaker, #speaker use')) icon.setAttribute('href','/icons.svg#' + (on ? 'sound' : 'silent'));
}
$('speaker').onclick = () => {
  setTones(!tones);
  if (tones) { unlock(); keypad('8'); }
  flash(tones ? 'Звук клавиш включён' : 'Звук клавиш выключен');
};
$('again').onclick = () => previous ? handleKey(previous) : showDirectory();
$('answer').onclick = $('handset').onclick = () => samples.current ? samples.stop() : playVoice();
$('end').onclick = () => samples.current ? samples.stop() : flash('Воспроизведение остановлено');
labelButton($('end'),'Остановить пример');
labelButton($('again'),'Предыдущая линия или список');
document.addEventListener('keydown', e => {
  if (e.repeat || e.ctrlKey || e.altKey || e.metaKey || document.querySelector('dialog[open]')) return;
  if (e.key === 'Escape' && samples.current) return samples.stop();
  if (e.target.closest('input,select,textarea,[contenteditable]')) return;
  if (/^[0-9*#]$/.test(e.key)) {
    e.preventDefault();
    handleKey(e.key);
  } else if (e.key === ' ' && !e.target.closest('button,a')) {
    e.preventDefault();
    $('answer').click();
  }
});
document.addEventListener('visibilitychange', () => document.hidden ? stopReading() : observe(true));
window.addEventListener('pagehide', () => { stopReading(); samples.clear(); });
window.addEventListener('pageshow', e => { if (e.persisted) observe(true); });
window.addEventListener('online', () => observe(true));
window.addEventListener('beforeunload', e => {
  if (saving || dirty()) { e.preventDefault(); e.returnValue = true; }
});
setTones(false);
updateTime();
setInterval(updateTime,15000);
observe(true);
