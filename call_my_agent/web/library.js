import {localHost, localAt} from './runtime.js';
import {idle, unlock} from './audio.js';

const $ = id => document.getElementById(id);
const args = new URLSearchParams(location.search);
const samples = new Map();
let data, filter = 'all', recent = args.get('voice'), editing, playing, busy, timeout;

function notice(text='', error=false, temporary=true) {
  clearTimeout(timeout);
  $('notice').hidden = !text;
  $('notice').classList.toggle('error',error);
  $('notice').textContent = text;
  if (text && temporary) timeout = setTimeout(() => notice(), error ? 6500 : 3600);
}

async function request(path, body) {
  const result = await fetch('/api/' + path, body ? {
    method:'POST', headers:{'X-Call-My-Agent':'voices','Content-Type':'application/json'},
    body:JSON.stringify(body)
  } : {});
  if (!result.ok) {
    const details = await result.json().catch(() => ({}));
    throw Error(details.error || 'Не удалось связаться с телефоном.');
  }
  return result;
}

function node(tag, text, style) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  if (style) el.className = style;
  return el;
}

function stop() {
  if (!playing) return;
  const previous = playing;
  playing = null;
  previous.source?.stop();
  previous.button.setAttribute('aria-pressed','false');
  previous.button.setAttribute('aria-label','Послушать · ' + previous.voice.name);
  previous.button.removeAttribute('aria-busy');
  idle(false);
  notice();
}

async function preview(button, voice) {
  const repeat = playing?.button === button;
  stop();
  if (repeat || busy) return;
  const text = $('text').value.trim();
  if (!text) { $('text').focus(); return notice('Введите фразу для сравнения.',true); }
  const context = unlock();
  if (!context) return notice('Браузер не поддерживает воспроизведение.',true);
  idle(true);
  const item = playing = {button,voice};
  button.setAttribute('aria-pressed','true');
  button.setAttribute('aria-busy','true');
  button.setAttribute('aria-label','Остановить · ' + voice.name);
  try {
    const key = JSON.stringify([voice.id,text,data.speed]);
    let audio = samples.get(key);
    if (!audio) {
      notice(voice.cached ? 'Готовлю пример · ' + voice.name : 'Загружаю модель · ' + voice.size, false, false);
      const response = await request('preview',{text,voice:voice.id,speed:data.speed});
      if (playing !== item) return;
      audio = await context.decodeAudioData(await response.arrayBuffer());
      if (playing !== item) return;
      if (samples.size >= 8) samples.delete(samples.keys().next().value);
      samples.set(key,audio);
      for (const v of data.voices) if (v.engine === voice.engine) v.cached = true;
    }
    const source = item.source = context.createBufferSource();
    source.buffer = audio;
    source.connect(context.destination);
    source.onended = () => { if (playing === item) stop(); };
    button.removeAttribute('aria-busy');
    notice();
    source.start();
  } catch (err) {
    if (playing !== item) return;
    stop();
    notice(err.message,true);
  }
}

function target() { return $('target').value; }
function current() {
  return target() === 'dispatcher' ? data.dispatcher : data.overrides[target()] || data.default;
}

function usage(voice) {
  const labels = [];
  if (data.default === voice.id) labels.push('По умолчанию');
  if (data.dispatcher === voice.id) labels.push('Диспетчер');
  for (const line of data.lines) {
    if (data.overrides[line.id] === voice.id) labels.push('Линия ' + line.number);
  }
  return labels;
}

function edit(voice) {
  stop();
  editing = voice;
  $('edit-error').hidden = true;
  $('name').value = voice.name;
  const places = usage(voice);
  $('delete').disabled = !!places.length;
  $('usage').textContent = places.length
    ? 'Используется · ' + places.join(', ') + '. Для удаления сначала смените голос.'
    : 'Этот голос пока не назначен. При удалении из библиотеки исчезнут образец и его текст.';
  $('manage').showModal();
  $('name').select();
}

function button(label,style,action) {
  const control = node('button','',style);
  control.setAttribute('aria-label',label);
  control.onclick = action;
  return control;
}

function row(voice) {
  const isCurrent = current() === voice.id;
  const own = voice.saved || voice.trained;
  const article = node('article','','voice');
  article.dataset.voice = voice.id;
  article.classList.toggle('current',isCurrent);
  article.classList.toggle('mine',own);
  article.classList.toggle('recent',voice.id === recent);
  const play = button('Послушать · ' + voice.name,'play',() => preview(play, voice));
  play.setAttribute('aria-pressed','false');
  play.disabled = busy || !voice.available;
  const info = node('div','','info');
  const title = node('h3',voice.name);
  if (own) title.append(node('small',voice.trained ? 'Дообучен' : 'Образец · ' + voice.seconds.toLocaleString('ru') + ' с'));
  const detail = [voice.model,voice.style];
  if (!voice.available) detail.push('Недоступен на этом устройстве');
  else if (!voice.cached) detail.push('Загрузка ' + voice.size);
  if (voice.available && own) {
    const processing = voice.uses_pc && data.speed === 1
      ? 'Озвучка на ПК для подключённых линий'
      : voice.uses_pc ? 'Для озвучки на ПК нужен темп 1×' : 'Озвучка ' + localAt;
    detail.push(processing);
  }
  info.append(title,node('p',detail.filter(Boolean).join(' · ')));
  const places = usage(voice);
  if (places.length) info.append(node('p',places.join(' · '),'where'));
  article.append(play,info);
  if (voice.saved) {
    const manage = button('Изменить · ' + voice.name,'edit',() => edit(voice));
    manage.disabled = busy;
    manage.innerHTML = '<svg aria-hidden="true"><use href="/icons.svg#pen"/></svg>';
    article.append(manage);
  }
  const dispatch = target() === 'dispatcher';
  const fixed = !target() || !!data.overrides[target()];
  const assigned = isCurrent && fixed;
  const label = dispatch ? 'В профиль' : assigned ? 'Выбран' : isCurrent ? 'Закрепить' : 'Выбрать';
  const choose = button(label + ' · ' + voice.name,'pick',() => {
    if (dispatch) {
      location.assign('/dispatcher?' + new URLSearchParams({voice:voice.id,model:voice.engine}));
      return;
    }
    change('assign',{voice:voice.id,line_id:target()},'Голос выбран · ' + voice.name);
  });
  choose.textContent = label;
  choose.disabled = busy || !voice.available || assigned;
  article.append(choose);
  return article;
}

function render() {
  stop();
  const where = target(), dispatch = where === 'dispatcher';
  const chosen = data.voices.find(v => v.id === current());
  const line = data.lines.find(item => item.id === where);
  const remoteVoice = line?.pc_voice && chosen?.uses_pc && data.speed === 1;
  const remoteMic = line?.pc_recognition;
  const paired = data.lines.some(item => item.pc_voice || item.pc_recognition);
  $('processing').hidden = !line || (!paired && !data.voices.some(v => v.uses_pc));
  $('voice-host').textContent = remoteVoice ? 'ПК' : localHost;
  $('mic-host').textContent = remoteMic ? 'ПК' : localHost;
  $('fallback').hidden = !remoteVoice && !remoteMic;
  $('current').textContent = chosen?.name || (dispatch ? data.dispatcher_name : 'Недоступен');
  $('mode').textContent = dispatch ? data.dispatcher_model : !where ? 'Для линий без своего голоса'
    : data.overrides[where] ? 'Закреплён за сессией' : 'По умолчанию';
  $('inherit').hidden = !data.overrides[where];
  $('profile').hidden = !dispatch;
  $('tempo').textContent = data.speed.toLocaleString('ru') + '×';
  const query = $('query').value.trim().toLowerCase();
  const visible = data.voices.filter(v => (!dispatch || v.dispatcher)
    && (filter !== 'ready' || v.cached)
    && (filter !== 'mine' || v.trained || v.saved)
    && (v.name + ' ' + v.model + ' ' + v.style).toLowerCase().includes(query));
  visible.sort((a,b) => priority(b) - priority(a));
  $('summary').textContent = dispatch ? 'Завершите выбор в профиле диспетчера.'
    : 'Голосов в списке · ' + visible.length;
  $('list').replaceChildren(...visible.map(row));
  $('empty').hidden = visible.length > 0;
  for (const input of document.querySelectorAll('#target,#inherit,#query,#edit button:not(#delete),[data-filter]')) {
    input.disabled = busy;
  }
}

function priority(voice) {
  return voice.id === recent ? 5 : voice.id === current() ? 4 : voice.trained ? 3 : voice.saved ? 2 : voice.cached ? 1 : 0;
}

function update(state, destination) {
  data = state;
  const options = [new Option('По умолчанию',''),new Option('0 · Диспетчер','dispatcher')];
  for (const line of data.lines) options.push(new Option(line.number + ' · ' + line.label,line.id));
  $('target').replaceChildren(...options);
  if (options.some(o => o.value === destination)) $('target').value = destination;
  render();
}

async function change(action, body, message) {
  if (busy) return;
  busy = true;
  const destination = target();
  render();
  $('delete').disabled = true;
  notice(action === 'assign' ? 'Подготавливаю голос…' : 'Сохраняю…',false,false);
  try {
    const next = await (await request('voices/' + action,body)).json();
    if (action === 'remove') samples.clear();
    $('manage').close();
    recent = null;
    update(next,destination);
    notice(message);
  } catch (err) {
    if ($('manage').open) {
      notice();
      $('edit-error').textContent = err.message;
      $('edit-error').hidden = false;
      $('delete').disabled = !!usage(editing).length;
    } else notice(err.message,true);
  } finally {
    busy = false;
    render();
  }
}

$('target').onchange = () => { recent = null; render(); };
$('query').oninput = render;
$('text').oninput = stop;
$('restore').onclick = () => { stop(); $('text').value = data.demo; };
$('inherit').onclick = () => change('assign',{voice:'',line_id:target()},'Линия использует голос по умолчанию');
$('cancel').onclick = () => $('manage').close();
$('edit').onsubmit = e => {
  e.preventDefault();
  change('rename',{voice:editing.id,name:$('name').value.trim()},'Имя сохранено');
};
$('delete').onclick = () => {
  if (confirm('Удалить голос «' + editing.name + '» вместе с образцом и расшифровкой?')) {
    change('remove',{voice:editing.id},'Голос удалён');
  }
};
for (const b of document.querySelectorAll('[data-filter]')) {
  b.onclick = () => {
    filter = b.dataset.filter;
    for (const other of document.querySelectorAll('[data-filter]')) other.setAttribute('aria-pressed', String(b === other));
    render();
  };
}
window.addEventListener('pagehide',() => { stop(); samples.clear(); });
window.addEventListener('pageshow',e => { if (e.persisted) location.reload(); });
try {
  const initial = await (await request('voices')).json();
  $('text').value = initial.demo;
  update(initial,args.get('line'));
  $('loading').hidden = true;
  $('library').hidden = false;
} catch (err) {
  $('loading').textContent = err.message;
}
