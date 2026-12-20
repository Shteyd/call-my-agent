import {localHost, localAt} from './runtime.js';
import * as lines from './lines.js';
import * as audio from './audio.js';
import {updateVoices} from './voices.js';
import {lift, press} from './phone.js';
import {agents, setupScenarios} from './scenarios.js';

const $ = selector => document.querySelector(selector);
const show = (selector, visible) => { $(selector).hidden = !visible; };
const setText = (selector, text) => {
  const element = $(selector);
  if (element.textContent !== text) element.textContent = text;
};
const icon = (selector, name) => $(selector).setAttribute('href', '/icons.svg#' + name);
const label = (selector, title) => {
  $(selector).title = title;
  $(selector).setAttribute('aria-label', title);
};
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const clock = ts => new Date(ts).toLocaleTimeString('ru-RU', {hour:'2-digit', minute:'2-digit'});
function duration(sec) {
  const parts = [Math.floor(sec / 60) % 60, Math.floor(sec % 60)];
  if (sec >= 3600) parts.unshift(Math.floor(sec / 3600));
  return parts.map(n => String(n).padStart(2, '0')).join(':');
}
const endTitles = {
  queued: 'Сообщение в очереди', received: 'Агент получил сообщение',
  answered: 'Ответ отправлен', declined: 'Вызов отклонён', hung_up: 'Звонок завершён',
  timeout: 'Время истекло', cancelled: 'Агент отменил звонок',
};
const methods = {voice: 'Голос', text: 'Текст', keypad: 'Клавиши'};
const prompt = $('#prompt');
const reply = $('#reply');
const entries = [];
const scenario = setupScenarios();
let pageLines = false;
let autoTalk = false;
let routeSnapshot = null;
let updated = false;
let pause = 1;
let adaptive = true;
let call = null;
// Keep the tab on reload, but do not inherit playback when a tab is duplicated.
const tabId = (() => {
  const random = Array.from(crypto.getRandomValues(new Uint8Array(16)), v => v.toString(16).padStart(2, '0')).join('');
  try {
    const previous = sessionStorage.getItem('cma-tab');
    if (previous && performance.getEntriesByType('navigation')[0]?.type === 'reload') return previous;
    sessionStorage.setItem('cma-tab', random);
  } catch { /* An ephemeral tab still works if storage is disabled. */ }
  return random;
})();
const anotherTab = () => Boolean(call?.browser && call.browser !== tabId);
setText('#mcp-url', location.origin + '/mcp');
function chooseLine(num) {
  if (active()) {
    pageLines = false;
    render();
    note('Сначала завершите разговор.');
    return;
  }
  if (dialing && lines.lookup(num)) return dial(num);
  reset();
  number = num;
  render();
}

async function moveLine(number, target, line_id) {
  try {
    await api('/api/lines/move', {number, target, line_id});
    setText('#line-note', 'Кнопки обновлены. Переписка осталась у каждой сессии.');
  } catch (err) {
    setText('#line-note', err.message);
  }
  show('#line-note', true);
}

let online = false;
let speech = false;
let desk = false;
let macRing = false;
let unlocked = false;
let muted = false;
let dialing = false;
let number = '';
let sending = false;
let speaking = false;
let recorder = null;
let pendingMic = null;
let processing = false;
let method = 'text';
let historyOpen = false;
let launching = false;
let acceptWhenReady = null;
const connected = () => ['connected','transcribing'].includes(call?.status);
const active = () => call && !endTitles[call.status];
const base = () => '/api/calls/' + call.id + '/';

function note(message = '') {
  setText('#note', message);
  show('#note', Boolean(message));
}

async function api(url, data) {
  const raw = data instanceof ArrayBuffer;
  const options = data === undefined ? {} : {
    method: 'POST',
    headers: {'Content-Type': raw ? 'application/octet-stream' : 'application/json'},
    body: raw ? data : JSON.stringify(data),
  };
  options.headers = {...options.headers, 'X-CMA-Tab':tabId};
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Ошибка локальной линии.');
  return result;
}

async function command(op, data = {}) {
  if (!call) return;
  try {
    return await api(base() + op, data);
  } catch (error) {
    note(error.message);
  }
}

// Only this ordered stream of snapshots changes the displayed call. Several tabs
// may be open and an older POST response must never overwrite a later hangup.
async function watch() {
  let revision = '';
  let build;
  while (true) {
    try {
      const state = await api('/api/state?player=ring&since=' + revision);
      build ??= state.web_build;
      updated = Boolean(build && state.web_build && build !== state.web_build);
      if (revision === state.revision && online) continue;
      revision = state.revision;
      if (!online) note();
      online = true;
      speech = state.speech;
      pause = state.preferences?.pause || 1;
      adaptive = state.preferences?.adaptive ?? true;
      updateVoices(state);
      desk = state.desk;
      macRing = state.mac_ring;
      show('#direct-hint', state.direct_supported);
      show('#direct-guide', state.direct_supported);
      const routes = JSON.stringify([state.lines || [], state.dispatcher_name]);
      if (routes !== routeSnapshot) {
        lines.populate(state.lines || [], chooseLine, moveLine, dial, state.dispatcher_name);
        $('#check-line kbd').hidden = !!state.dispatcher_name;
        const firstLoad = routeSnapshot === null;
        routeSnapshot = routes;
        if (firstLoad && (!state.call || endTitles[state.call.status]) && location.hash === '#dispatcher' && state.dispatcher_name) {
          chooseLine('0');
          history.replaceState(null,'',location.pathname);
        }
        if (firstLoad && location.hash === '#lines') {
          $('#lines-tab').click();
          lines.openLine(new URLSearchParams(location.search).get('line'));
          history.replaceState(null,'',location.pathname);
        }
      }
      apply(state.call);
    } catch (error) {
      if (online) {
        stopMedia();
        note('Нет связи с сервером. Пробуем подключиться снова.');
      }
      online = false;
      render();
      await wait(1500);
    }
  }
}

function apply(next) {
  const old = call;
  if (!next) {
    if (active()) {
      stopMedia();
      call = null;
    }
    render();
    return;
  }
  const fresh = next.id !== old?.id;
  if (fresh && endTitles[next.status]) {
    render(); // Do not surface a previous visitor's completed call on page load.
    return;
  }
  call = next;
  if (fresh || endTitles[next.status] || next.picked) acceptWhenReady = null;
  if (next.status === 'ringing' && acceptWhenReady === next.id) {
    command('pickup').then(result => {
      if (!result && call?.id === next.id) {
        acceptWhenReady = null;
        render();
      }
    });
  }
  if (fresh) {
    stopMedia();
    note();
    dialing = historyOpen = pageLines = sending = false;
    number = reply.value = '';
    method = 'text';
    if ($('#guide').open) $('#guide').close();
    if ($('#voice-picker').open) $('#voice-picker').close();
    if ($('#line-editor').open) $('#line-editor').close();
  }
  const nextTurn = !fresh && next.turn !== old.turn;
  const transferred = !fresh && next.browser !== old.browser;
  if (anotherTab()) autoTalk = false;
  if (next.status === 'waiting' && next.delivered && next.device === 'web' && !anotherTab() &&
      (old?.message_id !== next.message_id || !old?.delivered)) {
    // Skip the cue if voice is already on its way. Never simulate an agent reply.
    setTimeout(() => {
      if (online && call?.status === 'waiting' && call.message_id === next.message_id &&
          !call.progress && !anotherTab())
        audio.delivered();
    }, 650);
  }
  if (nextTurn || transferred || (next.status === 'waiting' && old?.status !== 'waiting')) {
    if (transferred || !old?.progress_audio || next.status !== 'preparing') stopMedia();
    sending = false;
    reply.value = '';
    method = 'text';
    note();
  }
  if (endTitles[call.status] && !endTitles[old?.status]) {
    autoTalk = false;
    stopMedia();
    note();
    sending = false;
    entries.unshift(call);
    if (entries.length > 30) entries.pop();
    renderHistory();
    if (call.status === 'answered' && !call.end_call && !anotherTab()) audio.chime();
  }
  render();
  if (next.status === 'waiting' && next.progress_audio && next.device === 'web' &&
      !muted && !anotherTab() && (!old?.progress_audio || old.message_id !== next.message_id)) {
    // No new turn. The mic stays closed and the callback control stays available.
    playProgress(next);
  }
  if (call.device === 'web' && !anotherTab() && call.status === 'connected' && (fresh || nextTurn || transferred || ['ringing', 'preparing'].includes(old.status))) {
    if (call.end_call) autoTalk = false;
    else if (call.response_id) command('shown', {response_id:call.response_id});
    if (call.audio && !muted) play(autoTalk);
    else if (call.end_call) finishGoodbye(call);
    else if (!call.audio) note('Озвучка недоступна. Вопрос можно прочитать выше.');
  }
}

async function playProgress(turn) {
  const url = base();
  const report = state => api(url + 'playback', {state, message_id:turn.message_id}).catch(() => {});
  const played = await audio.speak(url + 'audio?progress=' + turn.message_id,
    () => report('finished')).catch(() => false);
  if (call?.id !== turn.id || call.status !== 'waiting' || call.message_id !== turn.message_id) return;
  report(played ? 'playing' : 'failed');
  if (!played) note('Не удалось озвучить промежуточную фразу. Она на экране.');
}

function display(text) {
  if ($('#screen').textContent !== text) setText('#screen', text);
  $('#screen').classList.toggle('long', text.length > 16);
}

let clockTimer;
function tick() {
  clearTimeout(clockTimer);
  const now = Date.now();
  if (call?.callback_until && call.callback_until * 1000 <= now) {
    call.callback_until = null;
    return render();
  }
  let time = clock(now);
  if (connected() || call?.status === 'waiting') {
    const elapsed = duration(Math.max(0, now / 1000 - call.picked));
    setText('#elapsed', elapsed);
    time = elapsed;
  }
  if ($('#time').textContent !== time) setText('#time', time);
  if (call?.status === 'waiting' && call.queued_at)
    setText('#wait-time', duration(Math.max(0, now / 1000 - call.queued_at)));
  const delay = active() ? 1000 : 60020 - (now % 60000);
  clockTimer = setTimeout(tick, call?.callback_until ?
    Math.min(delay, Math.ceil(call.callback_until * 1000 - now)) : delay);
}

function render() {
  show('#update', updated && !active());
  show('#enable-ring', online && !muted && !unlocked && !macRing && !desk);
  const status = call?.status;
  const waiting = status === 'waiting' || (status === 'preparing' && Boolean(call.picked));
  const onCall = connected() || waiting;
  const ringing = status === 'ringing';
  const preparing = status === 'preparing' && !waiting;
  const accepting = Boolean(call && call.id === acceptWhenReady);
  const connecting = accepting || (preparing && call.outgoing);
  const recording = Boolean(recorder);
  const busy = processing || status === 'transcribing';
  const done = Boolean(endTitles[status]);
  const physical = onCall && call.device === 'desk';
  const pairing = call?.source === 'pairing';
  const canReply = !pairing && !physical && !anotherTab() && !waiting && !call?.end_call;
  $('#connection').className = online ? 'online' : 'error';
  setText('#connection span', online ? (desk ? localHost + ' + SIP' : speech ? localHost + ' на связи' : 'Только текст') : 'Нет связи');
  $('#voices').disabled = !online || Boolean(active());
  // Keep the live browser handset in its tab when the user opens settings.
  $('.admin-entry').target = active() ? '_blank' : '_self';
  $('#connection').title = online ? (speech ? 'Синтез и распознавание речи ' + localAt : 'Только текст и кнопки') : 'Сервер недоступен';
  setText('#engines', speech ? 'В браузере речь обрабатывается локально. Для стационарного телефона к отдельной линии можно подключить домашний ПК. Голос каждой линии выбирается в библиотеке.' : 'Сейчас доступны текст и кнопки. Запустите ./cma с моделями для работы с голосом.');
  $('#device').classList.toggle('offline', !online);
  $('#device').classList.toggle('ringing', ringing && online);
  lift(dialing || onCall || connecting);
  const selected = number || (active() && (call.number !== '0' || ['check','dispatcher'].includes(call.source)) ? call.number : '');
  const contact = lines.lookup(number);
  lines.illuminate(selected);
  const bellUrl = ringing && base() + 'ringer';
  audio.ringing(online && ringing && !accepting, mode => {
    if (mode === 'browser') {
      unlocked = true;
      show('#enable-ring', false);
    }
    api(bellUrl, {mode}).catch(() => {}); // the handset may already be picked up
  });
  audio.idle(online && (recording || speaking || ringing));
  const offHook = dialing || onCall;
  const hookAction = offHook || connecting ? 'Положить трубку' : 'Снять трубку';
  label('#handset', hookAction);
  setText('#space-label', hookAction);
  label('#answer', ringing ? 'Принять звонок' : onCall ? (recording || reply.value ? 'Отправить ответ' : 'Говорить') : 'Позвонить');
  setText('#line-label', !online ? 'НЕТ СВЯЗИ' : selected ? 'ЛИНИЯ ' + selected : onCall ? 'РАЗГОВОР' : 'ТЕЛЕФОН');
  if (!online) display('Нет связи');
  else if (number) display(contact?.label || 'Свободна');
  else if (dialing) display('Выбор линии');
  else if (preparing) display('Синтез речи…');
  else if (ringing) display(call.agent);
  else if (onCall) {
    if (waiting) display(status === 'preparing' ? 'Агент отвечает' : call.delivered ? 'Доставлено' : 'В очереди');
    else if (call.end_call) display('До связи!');
    else if (recording) display('Запись…');
    else if (busy) display('Распознаю…');
    else if (method === 'keypad' && reply.value) display(reply.value.slice(-16));
    else display(call.agent);
  } else if (lines.pending()) display('Ответ · линия ' + lines.pending().number);
  else display(done ? 'Завершено' : 'Готов к звонку');

  const view = dialing || number ? 'dial' : onCall ? 'talk' : done ? 'done' : call ? 'incoming' : 'setup';
  for (const page of ['setup','dial','incoming','talk','done']) show('#' + page, page === view);
  show('#steps', view !== 'setup' || $('#quick').hidden);
  $('#main-tab').setAttribute('aria-pressed', !historyOpen && !pageLines);
  $('#lines-tab').setAttribute('aria-pressed', pageLines);
  $('#history-tab').setAttribute('aria-pressed', historyOpen);
  setText('#main-tab span', active() || dialing || number ? 'Звонок' : 'Сценарий');
  show('#history', historyOpen);
  show('#lines', pageLines);
  show('#main-view', !historyOpen && !pageLines);
  $('#trigger').disabled = !online || launching;
  if (view === 'dial') {
    show('#contacts', !number);
    show('#selected-line', Boolean(number));
    setText('#dial-title', number ? 'Линия ' + number : 'Выберите линию');
    setText('#dial-hint', !number ? 'Нажмите цифру на телефоне или выберите сессию.' :
      !contact ? 'Подключите сюда сессию или выберите другую цифру.' :
      contact.id && !contact.direct && !contact.waiting && !contact.has_response ? 'Сообщение сохранится до следующей проверки линии агентом.' :
      contact.demo ? 'Запустится тестовый сценарий. Этот ответ не уйдёт в чат.' :
      'Снимите трубку или нажмите зелёную кнопку.');
    setText('#selected-name', contact?.label || 'Свободна');
    setText('#selected-status', lines.status(contact));
    show('#auto-option', contact && !contact.demo && speech && !muted);
    show('#lift-selected', Boolean(contact));
    show('#bind-selected', Boolean(number && !contact));
    $('#lift-selected').disabled = !contact || !online || launching;
    setText('#dial-cancel', number ? 'Сбросить выбор' : 'Положить трубку');
  }
  if (preparing || ringing) {
    setText('#in-title', connecting ? 'Соединение…' : preparing ? 'Готовим звонок' : pairing ? 'Выбор линии' : 'Входящий звонок');
    setText('#in-name', call.agent);
    setText('#in-source', (call.source === 'demo' ? 'Тестовый звонок' : 'Локальный агент') + (call.number === '0' ? '' : ' · Линия ' + call.number));
    setText('#in-hint', connecting ? 'Трубка снята. Сейчас прозвучит реплика.' :
      preparing ? 'Готовлю звук. Уже можно снять трубку.' :
      muted ? 'Звук выключен. Нажмите на динамик, чтобы включить.' :
      call.ringer === 'mac' ? 'Звонок звучит на Mac. Снимите трубку или нажмите «Принять».' :
      desk ? 'Примите звонок здесь или на SIP-телефоне.' :
      call.ringer === 'blocked' ? 'Браузер ждёт клика для звука. Нажмите «Принять».' :
      'Снимите трубку или нажмите «Принять».');
    show('#in-option', !pairing && !connecting && speech && !muted && call.source !== 'demo');
    show('#pickup', !connecting);
    setText('#incoming .cancel span', connecting ? 'Положить трубку' : 'Отклонить');
    $('#pickup').disabled = !online;
  }
  if (onCall) {
    setText('#talk-name', call.agent);
    show('#back-to-dispatcher', Boolean(call.transferred && canReply && !busy && !sending));
    setText('#question', waiting ? call.reply || call.question : call.question);
    show('#awaiting', waiting);
    if (waiting) {
      const canCallBack = status === 'waiting' && !physical && !anotherTab() && call.message_id;
      show('#callback', Boolean(canCallBack));
      show('#wait-time', status === 'waiting' && call.queued_at);
      setText('#wait-title', status === 'preparing' ? (call.end_call ? 'Завершаем разговор' : 'Агент отвечает') :
        call.progress ? 'Агент на связи' : call.delivered ? 'Агент получил сообщение' : 'Сообщение в очереди');
      setText('#wait-note', status === 'preparing' ? 'Сейчас прозвучит ответ.' :
        call.progress || (physical ? 'На аппарате нажмите ＊ для обратного звонка.' :
        canCallBack ? 'Нажмите ＊, чтобы завершить звонок и получить вызов с ответом в ближайшие 10 минут.' :
        'Ответ появится на этой линии.'));
    }
    setText('#listen span', speaking ? 'Остановить' : 'Повторить');
    icon('#listen use', speaking ? 'stop' : 'replay');
    show('#listen', call.audio && !physical && !anotherTab());
    show('#take-over', anotherTab() && !call.end_call && ['connected','waiting'].includes(status));
    show('#desk-talk', anotherTab() || (!waiting && (pairing || physical || call.end_call)));
    show('#talk .label-row', canReply);
    if (anotherTab()) setText('#desk-talk', 'Разговор идёт в другой вкладке. При переносе запись в ней остановится.');
    else if (call.end_call) setText('#desk-talk', 'Агент прощается. Звонок завершится автоматически.');
    else if (pairing) setText('#desk-talk', physical ? 'Выберите цифру на аппарате. Ноль отменяет подключение.' : 'Нажмите одну цифру на клавиатуре телефона. Ноль отменяет подключение.');
    else if (physical) setText('#desk-talk', busy ? 'Распознаём ответ…' : call.source === 'dispatcher'
      ? 'На аппарате нажмите 0 для списка, цифру для перевода или # для отбоя.'
      : call.transferred ? 'Чтобы вернуться к диспетчеру, после сигнала нажмите ＊.'
      : 'Звонок на SIP-телефоне. После сигнала ответьте и сделайте паузу. Можно набрать цифры и нажать #.');
    $('#listen').disabled = busy || recording;
    show('#record', speech);
    $('#record').disabled = !online || busy || sending;
    setText('#record span', recording ? (autoTalk ? 'Вручную' : 'Стоп') : speaking ? 'Перебить' : 'Говорить');
    $('#record').classList.toggle('live', recording);
    icon('#record use', recording ? 'stop' : 'mic');
    show('#meter', recording);
    if (!recording) show('#partial', false);
    show('#talk-option', canReply && speech && !muted);
    $('#handsfree').checked = autoTalk;
    show('#reply', !recording && canReply);
    reply.disabled = !canReply || busy || sending;
    reply.placeholder = speech ? 'Скажите, напишите или нажмите цифру' : 'Напишите ответ или нажмите цифру';
    show('#send', canReply && !(autoTalk && recording));
    $('#send').disabled = !online || recording || busy || !reply.value.trim() || sending;
    setText('#reply-label', busy ? 'Распознаю ответ…' : recording && !recorder.ready ? 'Включаю микрофон…' :
      recording ? (autoTalk ? 'Слушаю…' : 'Идёт запись') :
      method === 'voice' ? 'Проверьте ответ' : method === 'keypad' ? 'Нажмите # для отправки' : 'Ваш ответ');
  }
  if (done) {
    const route = lines.forCall(call);
    const test = call.source === 'demo' || call.source === 'check';
    show('#repeat', !pairing);
    show('#pending-reply', Boolean(lines.pending()));
    if (lines.pending()) setText('#pending-reply', 'Послушать ответ · линия ' + lines.pending().number);
    label('#repeat', route ? 'Перезвонить на линию ' + route.number : 'Повторить как тестовый звонок');
    const queued = status === 'queued' && route;
    const callback = queued && call.callback_until > Date.now()/1000 && route.pending;
    setText('#done-title', call.delivery_failed ? 'Сообщение сохранено' : callback ? 'Ждём обратного звонка' : test && status === 'answered' ? 'Тест завершён' : call.end_call ? 'Звонок завершён' :
      queued && route.has_response ? 'Агент ответил' : queued && (route.delivered || !route.pending) ? 'Агент получил сообщение' : endTitles[status]);
    setText('#done-agent', call.agent + (test ? ' · Тест без отправки агенту' : ' · Локальный агент'));
    setText('#done-question', callback ? 'До ' + clock(call.callback_until*1000) + ' телефон перезвонит, если свободен. Оставьте вкладку открытой.' : call.question);
    setText('#done-label', call.reply ? 'Ваш ответ · ' + methods[call.method] : '');
    setText('#done-reply', call.reply || (call.end_call ? '' : 'Разговор завершён без нового ответа.'));
  }
  let step = preparing ? 0 : ringing ? 1 : onCall ? (busy || waiting ? 3 : 2) : ['answered','received','queued'].includes(status) ? 4 : -1;
  $('#steps').querySelectorAll('div').forEach((elem, i) => {
    elem.className = i === step ? 'active' : i < step ? 'passed' : '';
    if (i === step) elem.setAttribute('aria-current', 'step');
    else elem.removeAttribute('aria-current');
  });
  tick();
}

function renderHistory() {
  $('#entries').replaceChildren();
  setText('#count', entries.length);
  show('#count', entries.length > 0);
  show('#clear', entries.length > 0);
  show('#empty', !entries.length);
  for (const item of entries) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    const time = document.createElement('time');
    time.textContent = clock(item.started * 1000);
    summary.append(time, item.agent + ' · ' + endTitles[item.status]);
    const question = document.createElement('p');
    question.textContent = item.question;
    const answer = document.createElement('p');
    answer.textContent = item.reply || 'Без ответа';
    details.append(summary, question, answer);
    $('#entries').append(details);
  }
}

function sound(value, save = true) {
  muted = value;
  if (save) {
    try { localStorage.setItem('cma-muted', value ? '1' : '0'); } catch {}
  }
  if (value && call?.status === 'ringing') {
    api(base() + 'ringer', {mode:'muted'}).catch(() => {});
  }
  audio.mute(value);
  if (value) {
    speaking = false;
    if (autoTalk) {
      autoTalk = false;
      recorder?.stop();
      recorder = null;
    }
  }
  for (const name of ['#sound', '#speaker']) {
    label(name, muted ? 'Включить звук' : 'Выключить звук');
    icon(name + ' use', muted ? 'silent' : 'sound');
  }
  icon('#lcd-speaker', muted ? 'silent' : 'sound');
  render();
}

function stopMedia() {
  pendingMic = null;
  audio.stopSpeech();
  recorder?.stop();
  recorder = null;
  speaking = processing = false;
}

function finishGoodbye(turn, delay = 220) {
  setTimeout(() => {
    if (connected() && !anotherTab() && call.id === turn.id && call.response_id === turn.response_id && !speaking) {
      command('shown', {response_id:turn.response_id});
    }
  }, delay);
}

function resumeMic() {
  if (!pendingMic || document.hidden || historyOpen || pageLines || $('#guide').open) return;
  const turn = pendingMic;
  pendingMic = null;
  if (connected() && autoTalk && !muted && !anotherTab() && call.id === turn.id &&
      call.turn === turn.turn && !recorder && !speaking && !reply.value) record();
}

document.addEventListener('visibilitychange', resumeMic);
$('#guide').addEventListener('close', resumeMic);

async function play(startMic = false) {
  if (!connected() || anotherTab() || call.device === 'desk' || recorder || processing || !call.audio) return;
  const turn = call;
  const id = turn.id;
  pendingMic = null;
  note();
  if (muted) sound(false);
  try {
    const started = await audio.speak(base() + 'audio', () => {
      speaking = false;
      render();
      if (turn.end_call) return finishGoodbye(turn);
      if (startMic && autoTalk && connected() && call.id === id) {
        pendingMic = turn;
        resumeMic();
      }
    }, turn.turn, turn.audio_parts, () => {
      speaking = false;
      render();
      note('Озвучка прервалась. Полный ответ на экране.');
      if (turn.end_call) finishGoodbye(turn, 2400);
    });
    if (connected() && call.id === id && started) speaking = true;
    else if (turn.end_call) finishGoodbye(turn, 2400);
    else if (connected() && call.id === id && !recorder) note('Нажмите «Повторить», чтобы включить звук.');
    render();
  } catch {
    if (turn.end_call) finishGoodbye(turn, 2400);
    if (connected() && call.id === id) note('Не удалось воспроизвести звук. Нажмите «Повторить».');
  }
}

function meter() {
  const canvas = $('#meter canvas');
  const ctx = canvas.getContext('2d');
  const levels = Array(54).fill(0);
  return (level, sec, active) => {
    if (autoTalk) setText('#reply-label', active ? 'Слышу вас…' : 'Слушаю…');
    levels.push(Math.min(76, 480 * level));
    levels.shift();
    setText('#rec-time', duration(sec));
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#e74b16';
    levels.forEach((level, i) => {
      const height = Math.max(5, level);
      ctx.fillRect(i * 10, 40 - height / 2, 5, height);
    });
  };
}

async function record() {
  if (!speech || !connected() || anotherTab() || call.device === 'desk' || call.end_call || processing || sending) return;
  pendingMic = null;
  if (recorder) {
    autoTalk = false;
    return finishRecording();
  }
  audio.stopSpeech();
  speaking = false;
  const capture = recorder = new audio.Capture();
  const target = base() + 'chunk';
  const probe = base() + 'probe';
  const warm = base() + 'warm';
  let started = false;
  setText('#partial', '');
  show('#partial', false);
  note();
  render();
  const draw = meter();
  try {
    await capture.start({
      onLevel(level, elapsed, activeVoice) {
        if (!capture.ready) {
          capture.ready = true;
          if (autoTalk) audio.micReady();
          else setText('#reply-label', 'Идёт запись');
        }
        draw(level, elapsed, activeVoice);
        if (!started && (activeVoice || (!autoTalk && level > .01))) {
          started = true;
          api(warm, {}).catch(() => {}); // optional warm-up, no audio or transcript
        }
      },
      automatic: autoTalk, pause, adaptive,
      probe: pcm => api(probe, pcm),
      onLimit: automatic => {
        if (recorder === capture) finishRecording(automatic && autoTalk);
      },
      recognize: async pcm => (await api(target, pcm)).text,
      onPartial: text => {
        if (recorder !== capture || !text) return;
        setText('#partial', text.length > 175 ? '…' + text.slice(-175) : text);
        show('#partial', true);
      }
    });
  } catch {
    capture.stop();
    if (recorder !== capture) return;
    recorder = null;
    autoTalk = false;
    note('Нет доступа к микрофону. Разрешите запись в браузере или введите ответ вручную.');
    render();
  }
}

async function finishRecording(automatic = false) {
  let ready = false;
  const id = call.id;
  const capture = recorder;
  recorder = null;
  processing = true;
  render();
  try {
    const text = await capture.stop(true);
    if (call?.id !== id || !connected() || anotherTab()) return;
    if (text) {
      method = 'voice';
      reply.value = text;
      ready = !capture.failed;
    }
    if (capture.failed) note('Связь прервалась. Проверьте распознанную часть перед отправкой.');
    else if (!text) note('Не расслышал. Попробуйте ещё раз или напишите ответ.');
  } finally {
    if (call?.id === id) {
      processing = false;
      if (automatic && !ready) autoTalk = false;
      render();
      if (ready && automatic) await send(true);
    }
  }
}
async function start(data = scenario(), outgoing = false) {
  if (active() || launching || !online) return;
  historyOpen = false;
  if (!data.question || !/[\p{L}\d]/u.test(data.question)) {
    prompt.setCustomValidity('Введите вопрос для звонка.');
    prompt.reportValidity();
    return;
  }
  launching = true;
  note();
  render();
  try {
    await api('/api/calls', {...data, outgoing});
  } catch (error) {
    note(error.message);
  } finally {
    launching = false;
    render();
  }
}

function reset() {
  if (active()) return;
  call = null;
  pageLines = autoTalk = historyOpen = dialing = false;
  number = reply.value = '';
  note();
  render();
}

function hangup() {
  if (active() && anotherTab()) return note('Откройте вкладку разговора или перенесите звонок сюда.');
  autoTalk = false;
  stopMedia();
  if (active()) {
    audio.ringing(false);
    command('hangup');
  } else reset();
}

function pickup() {
  autoTalk = speech && !muted && !['demo', 'pairing'].includes(call.source) && $('#in-auto').checked;
  if (call.status === 'preparing') {
    acceptWhenReady = call.id;
    render();
    return;
  }
  return command('pickup');
}
function canPickUp() {
  return call && call.id !== acceptWhenReady && !call.picked && !call.outgoing &&
    (call.status === 'ringing' || call.status === 'preparing');
}
function hook() {
  if (canPickUp()) return pickup();
  if (active() || dialing) return hangup();
  if (number) return dial(number);
  reset();
  dialing = true;
  render();
}

async function dial(num, echo = false) {
  if (launching || active() || !online) return;
  const contact = lines.lookup(num);
  if (!contact) {
    chooseLine(num);
    note('Кнопка свободна. Для проверки связи нажмите «Эхо».');
    return;
  }
  pageLines = historyOpen = false;
  if (!contact.demo) {
    autoTalk = $('#auto-talk').checked && speech && !muted;
    launching = true;
    render();
    try {
      await api('/api/dial', {number:num, line_id:contact.id,dispatcher:!echo && Boolean(contact.dispatcher)});
    } catch (error) {
      note(error.message);
      autoTalk = false;
    } finally {
      launching = false;
      render();
    }
    return;
  }
  const agent = agents.find(item => item.number === num);
  const data = scenario();
  start(data.number === num ? data : {number:num, agent:agent.name, question:agent.lines[0]}, true);
}

async function send(automatic = false) {
  if (!connected() || call.device === 'desk' || !reply.value.trim() || (!automatic && $('#send').disabled) || sending) return;
  sending = true;
  render();
  const response = await command('reply', {method, reply: reply.value.trim()});
  if (!response) {
    sending = false;
    render();
  }
}

function answer() {
  if (canPickUp()) return pickup();
  if (active() && anotherTab()) return note('Для продолжения перенесите разговор в эту вкладку.');
  if (connected()) {
    if (call.device === 'desk') return note('Вызов уже принят на аппарате.');
    if (call.end_call) return note('Агент завершает разговор.');
    if (call.source === 'pairing') return note('Нажмите цифру от 1 до 9 или 0 для отмены.');
    if (recorder) return finishRecording(true);
    if (reply.value.trim()) return send();
    if (speech) return record();
    reply.focus();
    return note('Введите текст или нажмите цифру на телефоне.');
  }
  if (active()) return note(call.status === 'waiting' ? 'Сообщение уже отправлено.' : 'Подождите, готовлю звук.');
  if (number) return dial(number);
  if (!dialing) return hook();
  note('Выберите одну из линий или нажмите 0 для проверки звука.');
}

function replay() {
  if (connected()) {
    if (call.device === 'desk' || !call.audio) return note('Повтор в браузере недоступен для этого звонка.');
    if (recorder) stopMedia();
    return play(autoTalk);
  }
  if (active()) return note('Повтор доступен после начала разговора.');
  if (number) return dial(number);
  const last = call || entries[0];
  if (!last) return start(scenario());
  const route = lines.forCall(last);
  if (route) return dial(route.number,last.source === 'check');
  if (last.line_id) return note('Эта сессия больше не закреплена на телефоне.');
  start({agent:last.agent, question:last.question, number:last.number});
}

function keypress(key) {
  press(key);
  audio.keypad(key);
  if (connected() && !anotherTab() && call.device === 'web' && !sending && !call.end_call && !recorder && !processing && !reply.value.trim()) {
    if (key === '*' && call.transferred) return $('#back-to-dispatcher').click();
    if (key === '#' && call.source === 'dispatcher') {
      stopMedia();
      return command('reply',{method:'keypad',reply:'#'});
    }
  }
  if (key === '#') return answer();
  if (active() && !connected()) {
    if (key === '*' && call.status === 'waiting' && !$('#callback').hidden) return requestCallback();
    if (key === '*' && call.status === 'ringing') return hangup();
    return note(call.status === 'waiting' ? 'Дождитесь ответа или положите трубку.' : 'Цифры можно отправить во время разговора.');
  }
  if (connected()) {
    if (call.source === 'pairing' || (call.source === 'dispatcher' && /^[0-9]$/.test(key))) {
      if (call.device === 'desk' || anotherTab() || call.end_call || sending) return;
      if (!/^[0-9]$/.test(key)) return note('Выберите цифру или нажмите 0 для отмены.');
      stopMedia();
      sending = true;
      return command('reply', {method:'keypad', reply:key}).finally(() => {
        sending = false;
        render();
      });
    }
    if (call.device === 'desk' || processing || sending || reply.disabled) return note('Сейчас ввод недоступен.');
    if (recorder) {
      stopMedia();
      if (key === '*') autoTalk = false;
    }
    if (speaking) {
      audio.stopSpeech();
      speaking = false;
    }
    if (key === '*') reply.value = reply.value.slice(0, -1);
    else if (reply.value.length < (method === 'keypad' ? 32 : reply.maxLength)) {
      if (!reply.value) method = 'keypad';
      reply.value += key;
    }
    if (!reply.value) method = 'text';
  } else {
    if (key === '*') return reset();
    return chooseLine(key);
  }
  note();
  render();
}

function requestCallback() {
  if (call?.status !== 'waiting' || anotherTab() || call.device !== 'web') return;
  return command('callback', {message_id:call.message_id});
}
$('#callback').onclick = requestCallback;
$('#setup').onsubmit = event => { event.preventDefault(); start(); };
$('#take-over').onclick = () => {
  autoTalk = speech && !muted && !['demo', 'pairing'].includes(call.source) && $('#in-auto').checked;
  command('takeover');
};
$('#pending-reply').onclick = () => { if (lines.pending()) dial(lines.pending().number); };
$('#check-line').onclick = () => { if (active()) note('Сначала завершите звонок.'); else dial('0',true); };
$('#back-to-dispatcher').onclick = async () => {
  if (!connected() || anotherTab() || call.device !== 'web' || !call.transferred || sending) return;
  stopMedia();
  await command('dispatcher');
};
$('#pickup').onclick = $('#answer').onclick = $('#lift-selected').onclick = answer;
$('#lines-tab').onclick = () => {
  if (recorder) finishRecording();
  historyOpen = false;
  pageLines = true;
  show('#line-note', false);
  render();
};
function help(slot) {
  const button = slot ? ' на кнопку ' + slot + ' (button ' + slot + ')' : ' на свободную кнопку';
  setText('#bind-text', 'Вызови bind_line для этой сессии' + button + '. В label укажи задачу. Сохрани line_key приватно. Вызови receive_message с wait_seconds=45. Перед долгим поиском один раз скажи, что проверяешь, через speak_progress. Отвечай сразу одной фразой через acknowledge_message с response и listen_seconds=45. Следующая реплика в next.text, используй next.message_id. Для прощания передай end_call=true. При empty или hung_up остановись.');
  setText('#copy-bind', 'Скопировать запрос для агента');
  $('#guide').showModal();
  $('#guide').scrollTop = 0;
}
lines.setupEditor(api, () => number);
$('#mcp-info').onclick = () => {
  help(number && !lines.lookup(number) ? number : '');
  $('#mcp-url').scrollIntoView({block:'center'});
};
$('#copy-bind').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('#bind-text').textContent);
    setText('#copy-bind', 'Скопировано');
  } catch {
    window.getSelection().selectAllChildren($('#bind-text'));
    setText('#copy-bind', 'Текст выделен. Нажмите ⌘C');
  }
};
$('#send').onclick = () => send();
$('#handsfree').onchange = () => {
  autoTalk = $('#handsfree').checked;
  if (!autoTalk && recorder) {
    recorder.stop();
    recorder = null;
    note();
  } else if (autoTalk && !recorder && !processing && !reply.value) {
    if (speaking) play(true);
    else record();
  }
  render();
};
$('#handset').onclick = hook;
$('#again').onclick = $('#repeat').onclick = replay;
$('#reset').onclick = reset;
$('#reload').onclick = () => { if (!active()) location.reload(); };
$('#sound').onclick = $('#speaker').onclick = () => sound(!muted);
$('#record').onclick = record;
$('#listen').onclick = () => {
  if (!speaking) return play(autoTalk);
  audio.stopSpeech();
  speaking = false;
  if (call.end_call) finishGoodbye(call);
  render();
};
$('#digits').onclick = event => {
  const btn = event.target.closest('button');
  if (btn) keypress(btn.dataset.key);
};
document.querySelectorAll('.cancel,#end').forEach(btn => { btn.onclick = hangup; });
$('#main-tab').onclick = $('#back').onclick = () => { pageLines = historyOpen = false; render(); resumeMic(); };
$('#history-tab').onclick = () => {
  if (recorder) finishRecording();
  pageLines = false;
  historyOpen = true;
  render();
};
$('#clear').onclick = () => { entries.length = 0; renderHistory(); };
$('#help').onclick = () => help();
$('#close').onclick = () => $('#guide').close();
reply.oninput = () => {
  method = 'text';
  note();
  render();
};
function unlockSpeaker(check = false) {
  const context = audio.unlock();
  if (!context || unlocked) return;
  const ready = () => {
    if (context.state !== 'running') return;
    unlocked = true;
    show('#enable-ring', false);
    if (check && !active()) audio.chime();
  };
  if (context.state === 'running') ready();
  else context.addEventListener('statechange', ready, {once:true});
}
$('#enable-ring').onclick = () => unlockSpeaker(true);
window.addEventListener('pointerdown', event => {
  if (event.target !== $('#enable-ring') && !event.target.closest('a')) unlockSpeaker();
}, {passive: true});
window.addEventListener('keydown', event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.isComposing) return;
  if (event.target === $('#enable-ring') || event.target.closest('a')) return;
  unlockSpeaker();
  if (document.querySelector('dialog[open]')) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    hangup();
    return;
  }
  if (event.target.matches('input,textarea,select')) return;
  if (event.repeat) return;
  if (event.key === ' ' && (number || !event.target.closest('button'))) {
    event.preventDefault();
    hook();
  } else if (/^[0-9*#]$/.test(event.key)) {
    event.preventDefault();
    keypress(event.key);
  } else if (event.key === 'Backspace') {
    event.preventDefault();
    keypress('*');
  } else if (event.key === 'Enter' && !event.target.closest('button')) {
    event.preventDefault();
    answer();
  }
});
window.addEventListener('pagehide', () => { audio.ringing(false); stopMedia(); });
window.addEventListener('storage', event => {
  if (event.key === 'cma-muted') sound(event.newValue === '1', false);
});
try { if (localStorage.getItem('cma-muted') === '1') sound(true, false); } catch {}
renderHistory();
watch();
