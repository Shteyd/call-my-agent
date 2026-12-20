import {DispatcherVoice} from './dispatcher-voice.js';

const $ = id => document.getElementById(id);
const buttons = [...document.querySelectorAll('nav button')];
const fields = ['enabled', 'name', 'address', 'form', 'voice', 'role', 'search', 'memory'];
const node = (tag, text) => {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
};
let saved, player;
let generation = 0;
const samples = [$('result')];
const picks = [];
const voices = new Map();
const models = new Map();
const sound = new DispatcherVoice(() => { stop(); highlightVoice(); changed(); });
const examples = {
  ru:'Сейчас на связи восьмая линия. Хочешь, я тебя соединю?',
  en:'Line eight is available. Would you like me to put you through?'
};

function pauseSamples(except) {
  for (const sample of samples) if (sample !== except) sample.pause();
}

function hint(voice) {
  if (!voice?.available) return 'Голос недоступен. Для MLX запустите на Mac с Apple Silicon команду uv sync --locked --inexact --extra mlx.';
  if (!voice.cached) return 'При первом использовании загрузится ' + (voice.model || voice.title) + ' (' + voice.size + ').';
  return '';
}

function highlightVoice() {
  const selected = voices.get($('voice').value);
  sound.show(selected);
  const model = selected?.reference ? models.get($('voice-model').value) : selected;
  $('model-row').hidden = !selected?.reference;
  $('budget').hidden = !['voxcpm2', 'omnivoice'].includes(model?.id);
  for (const b of picks) {
    const active = b.dataset.pick === selected?.id;
    b.setAttribute('aria-pressed', String(active));
    b.textContent = b.disabled ? 'Недоступно' : active ? 'Выбрано' : 'Выбрать';
  }
  $('download').textContent = hint(model);
  $('download').hidden = !$('download').textContent;
  $('listen').disabled = !model?.available;
}

function renderVoices(data) {
  const groups = new Map();
  for (const model of data.voice_models) {
    models.set(model.id, model);
    const option = node('option', model.title);
    option.value = model.id;
    option.disabled = !model.available;
    $('voice-model').append(option);
  }
  for (const voice of data.voices) {
    voices.set(voice.id, voice);
    const option = node('option', voice.name);
    option.value = voice.id;
    option.disabled = !voice.available;
    if (voice.trained) option.textContent += ' · ' + voice.model;
    if (voice.dispatcher) $('voice').append(option.cloneNode(true));
    if (!groups.has(voice.language)) {
      const group = document.createElement('optgroup');
      group.label = {ru:'Русский', en:'Английский'}[voice.language] || voice.language;
      groups.set(voice.language, group);
      $('speaker').append(group);
    }
    if (!voice.trained) option.textContent += ' · ' + voice.model;
    groups.get(voice.language).append(option);
    if (!voice.dispatcher || !voice.sample) continue;
    const card = document.createElement('div');
    const title = node('h3', voice.name);
    title.append(node('small', voice.model));
    const description = node('p', voice.description);
    description.className = 'hint';
    const audio = document.createElement('audio');
    audio.controls = true;
    audio.preload = 'none';
    audio.src = '/' + voice.sample;
    audio.setAttribute('aria-label', 'Пример голоса · ' + voice.name);
    const b = node('button', 'Выбрать');
    b.className = 'secondary';
    b.type = 'button';
    b.disabled = !voice.available;
    b.dataset.pick = voice.id;
    b.setAttribute('aria-label', 'Выбрать голос · ' + voice.name);
    b.onclick = () => {
      pauseSamples();
      if ($('voice').value === voice.id) return;
      $('voice').value = voice.id;
      $('voice').dispatchEvent(new Event('input'));
    };
    picks.push(b);
    samples.push(audio);
    card.append(title, description, audio, b);
    $('samples').append(card);
  }
  for (const sample of samples) {
    sample.onplay = () => { stop(); pauseSamples(sample); };
  }
  $('voices').hidden = !picks.length;
  const selected = voices.get(data.profile.voice);
  if (!selected) {
    const missing = new Option('Голос недоступен · выберите другой', data.profile.voice);
    missing.disabled = true;
    $('voice').add(missing);
  }
  if (selected?.available) $('speaker').value = selected.id;
  else $('speaker').value = data.voices.find(v => v.available)?.id || '';
  updateGenerator();
}

function changeSound() {
  stop();
  $('from-studio').hidden = true;
  highlightVoice();
}
$('voice').addEventListener('input', changeSound);
$('voice-model').oninput = () => { changeSound(); changed(); };
$('voices').ontoggle = () => { if (!$('voices').open) pauseSamples(); };

function showSamples() {
  if ($('controls').hidden) return;
  if (location.hash === '#audio') {
    $('audio').closest('section').scrollIntoView({block:'center'});
  } else if (location.hash === '#voices') {
    page('profile');
    if ($('voices').hidden) $('voice').scrollIntoView({block:'center'});
    else {
      $('voices').open = true;
      $('voices').scrollIntoView({block:'start'});
    }
  }
}
window.addEventListener('hashchange', showSamples);

async function request(action = '', data) {
  const url = '/api/dispatcher' + (action ? '/' + action : '');
  const result = await fetch(url, data === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json', 'X-Call-My-Agent':'dispatcher'},
    body:JSON.stringify(data)
  });
  if (!result.ok) {
    const info = await result.json().catch(() => ({}));
    throw Error(info.error || 'Не удалось выполнить запрос. Проверьте подключение.');
  }
  return action === 'preview' || action === 'audio' ? result.blob() : result.json();
}

async function run(button, action) {
  $('problem').hidden = true;
  if (button) button.disabled = true;
  try {
    await action();
  } catch (error) {
    $('problem').textContent = error.message;
    $('problem').hidden = false;
    $('problem').scrollIntoView({block:'nearest'});
  } finally {
    if (button) button.disabled = false;
  }
}

function page(id) {
  pauseSamples();
  stop();
  for (const b of buttons) {
    const active = b.dataset.page === id;
    b.setAttribute('aria-pressed', String(active));
    $(b.dataset.page).hidden = !active;
  }
}
for (const button of buttons) button.onclick = () => page(button.dataset.page);

function changed() {
  generation++;
  $('state').textContent = 'Есть изменения';
  $('state').className = 'dirty';
}
for (const key of fields) $(key).oninput = changed;
$('words').oninput = changed;

function addTerm(entry = {}) {
  const box = node('div', '');
  const head = node('div', '');
  head.className = 'section-title';
  const remove = node('button', 'Убрать');
  remove.className = 'link';
  remove.type = 'button';
  remove.onclick = () => {
    box.remove();
    $('add').disabled = false;
    changed();
  };
  head.append(node('h3', 'Термин'), remove);
  const pair = node('div', '');
  pair.className = 'columns';
  box.append(head, pair);
  for (const [name, title, example, max] of [
    ['term', 'Слово', 'Орка', 50],
    ['say', 'Произношение', 'Если отличается', 60],
    ['meaning', 'Что это значит', 'Редактор, в котором я работаю', 180]
  ]) {
    const label = node('label', title);
    const input = document.createElement('input');
    input.type = 'text';
    input.maxLength = max;
    input.dataset.field = name;
    input.value = entry[name] || '';
    input.placeholder = example;
    input.required = name !== 'say';
    label.append(input);
    (name === 'meaning' ? box : pair).append(label);
  }
  $('words').append(box);
  $('add').disabled = $('words').children.length >= 32;
  return box.querySelector('input');
}
$('add').onclick = () => { addTerm().focus(); changed(); };

function read() {
  const profile = {};
  for (const name of fields) {
    const input = $(name);
    profile[name] = input.type === 'checkbox' ? input.checked : input.value.trim();
  }
  profile.voice_model = voices.get(profile.voice)?.reference ? $('voice-model').value : '';
  profile.glossary = [...$('words').children].map(row => Object.fromEntries(
    [...row.querySelectorAll('input')].map(el => [el.dataset.field, el.value.trim()])
  ));
  return {...profile, ...sound.values(voices.get(profile.voice))};
}

function directory(lines) {
  const vacant = [...'123456789'].filter(n => !lines.some(r => r.number === n));
  $('available').textContent = vacant.length ? 'Свободны · ' + vacant.join(', ') : 'Все кнопки заняты';
  $('no-lines').hidden = lines.length > 0;
  $('directory').replaceChildren();
  for (const row of lines) {
    const item = node('li');
    const title = node('span', row.label);
    const status = row.unpaired ? 'Ждёт подключения' : row.has_response ? 'Есть ответ'
      : row.direct ? 'Прямая линия' : row.waiting ? 'Агент слушает' : 'Голосовая почта';
    title.append(node('small',status));
    const link = node('a', row.unpaired ? 'Подключить' : 'Изменить');
    link.className = 'link';
    link.href = '/?' + new URLSearchParams({line:row.id}) + '#lines';
    item.append(node('b',row.number), title, link);
    $('directory').append(item);
  }
}

$('refresh-lines').onclick = () => run($('refresh-lines'), async () => directory((await request()).lines));

function status(data) {
  directory(data.lines);
  sound.routes(data.tts_lines, data.speed);
  $('call-zero').hidden = !data.profile.enabled;
  $('web-status').hidden = !data.supports_search;
  $('web-status').textContent = !data.profile.search ? 'Веб-поиск выключен' :
    data.ready ? 'Веб-поиск включён. Для проверки задайте вопрос о погоде.'
      : 'Для веб-поиска подключите ключ модели.';
  $('desk').textContent = !data.desk ? 'SIP-телефон не подключён' : data.profile.enabled
    ? 'На аппарате доступен номер 0' : 'На номере 0 работает проверка связи';
  for (const v of data.voices) voices.set(v.id, v);
  for (const m of data.voice_models) models.set(m.id, m);
  highlightVoice();
  updateGeneratorHint();
  $('provider-name').textContent = data.provider;
  $('key-variable').textContent = data.key_variable || '';
  for (const id of ['key-form', 'key-info', 'key-hint', 'billing']) {
    $(id).hidden = !data.key_variable;
  }
  $('search').closest('label').hidden = !data.supports_search;
  const keyLabels = {file:'Из .env', environment:'Из окружения', session:'До перезапуска'};
  $('provider').textContent = data.key_variable ? keyLabels[data.key_source] || 'Без ключа'
    : data.ready ? 'Подключена' : 'Недоступна';
  $('provider').className = data.ready ? 'ready' : '';
  $('clear-key').hidden = !data.ready;
  $('connect').textContent = data.ready ? 'Заменить ключ' : 'Подключить';
  $('number-notes').textContent = 'Заметки · ' + data.notes.length + ' из 50';
  $('memories').replaceChildren();
  for (const note of data.notes) {
    const item = node('li', '');
    const remove = node('button', 'Удалить');
    remove.className = 'link';
    remove.onclick = () => {
      if (!window.confirm('Удалить эту заметку из памяти диспетчера?')) return;
      run(remove, async () => status(await request('forget', {id:note.id})));
    };
    item.append(node('span', note.text), remove);
    $('memories').append(item);
  }
}

$('save').onclick = () => {
  for (const input of document.querySelectorAll('.page input, .page textarea')) {
    if (input.id !== 'note' && !input.checkValidity()) {
      page(input.closest('.page').id);
      input.reportValidity();
      return;
    }
  }
  run($('save'), async () => {
    const n = generation;
    $('state').textContent = 'Сохраняю…';
    try {
      const data = await request('profile', read());
      saved = data.profile;
      status(data);
      if (generation === n) {
        $('from-studio').hidden = true;
        $('state').textContent = 'Сохранено';
        $('state').className = '';
      }
    } catch (error) {
      changed();
      throw error;
    }
  });
};

function stop() {
  if (!player) return;
  player.pause();
  URL.revokeObjectURL(player.src);
  player = null;
  $('listen').querySelector('span').textContent = 'Послушать приветствие';
}
$('listen').onclick = () => {
  if (player) { stop(); return; }
  pauseSamples();
  run($('listen'), async () => {
    const title = $('listen').querySelector('span');
    title.textContent = 'Готовлю приветствие…';
    const n = generation;
    try {
      const blob = await request('preview', {...read(), glossary:saved.glossary});
      if (generation !== n || $('profile').hidden || samples.some(el => !el.paused)) {
        title.textContent = 'Послушать приветствие';
        return;
      }
      markCached($('voice').value, read().voice_model);
      player = new Audio(URL.createObjectURL(blob));
      player.onended = stop;
      player.onerror = stop;
      await player.play();
      title.textContent = 'Остановить';
    } catch (error) {
      stop();
      title.textContent = 'Послушать приветствие';
      throw error;
    }
  });
};
function clearRecording() {
  const result = $('result');
  result.pause();
  if (result.hasAttribute('src')) URL.revokeObjectURL(result.src);
  result.removeAttribute('src');
  // Use a fresh link for each object URL, even in clients that cache a blob href.
  $('download-wav')?.remove();
  $('recording').hidden = true;
}

function updateGeneratorHint() {
  const voice = voices.get($('speaker').value);
  const language = voice?.language === 'en' ? 'Только английский текст.' : 'Русский текст.';
  $('audio-hint').textContent = voice ? language + ' До 180 знаков. ' + hint(voice)
    : 'Для озвучки включите локальную речь.';
}

function updateGenerator() {
  const voice = voices.get($('speaker').value);
  const phrase = $('phrase');
  if (!phrase.value || Object.values(examples).includes(phrase.value)) {
    phrase.value = examples[voice?.language] || '';
  }
  $('generate').disabled = !voice?.available;
  clearRecording();
  updateGeneratorHint();
}

function markCached(id, engine) {
  const model = engine || voices.get(id).engine;
  if (models.has(model)) models.get(model).cached = true;
  for (const v of voices.values()) if (v.engine === model) v.cached = true;
  highlightVoice();
  updateGeneratorHint();
}

$('speaker').onchange = updateGenerator;
$('phrase').oninput = clearRecording;
$('audio').onsubmit = event => {
  event.preventDefault();
  const button = $('generate');
  run(button, async () => {
    stop();
    pauseSamples();
    clearRecording();
    const voice = $('speaker').value;
    const text = $('phrase').value.trim().replace(/\s+/g, ' ');
    button.textContent = 'Озвучиваю…';
    $('speaker').disabled = $('phrase').disabled = true;
    try {
      const blob = await request('audio', {voice, text});
      markCached(voice);
      const url = URL.createObjectURL(blob);
      $('result').src = url;
      const download = node('a', 'Скачать WAV');
      download.id = 'download-wav';
      download.className = 'link';
      download.href = url;
      download.download = voice + '.wav';
      $('recording').append(download);
      $('recording').hidden = false;
      await $('result').play().catch(() => {});
    } finally {
      $('speaker').disabled = $('phrase').disabled = false;
      button.textContent = 'Озвучить';
    }
  });
};
window.addEventListener('pagehide', () => { stop(); pauseSamples(); clearRecording(); });

$('refresh').onclick = () => run($('refresh'), async () => status(await request()));
$('note-form').onsubmit = event => {
  event.preventDefault();
  run(event.currentTarget.querySelector('button'), async () => {
    status(await request('note', {text:$('note').value.trim()}));
    $('note').value = '';
  });
};
$('key-form').onsubmit = event => {
  event.preventDefault();
  run($('connect'), async () => {
    const key = $('key').value.trim();
    $('key').value = '';
    if (!key) throw Error('Введите ключ API.');
    status(await request('key', {key}));
  });
};
$('clear-key').onclick = () => run($('clear-key'), async () => {
  $('key').value = '';
  status(await request('key', {key:''}));
});

$('test').onsubmit = event => {
  event.preventDefault();
  run(event.currentTarget.querySelector('button'), async () => {
    const output = $('answer');
    output.hidden = false;
    output.textContent = 'Проверяю…';
    try {
      const result = await request('test', {text:$('question').value.trim()});
      output.replaceChildren(node('span', result.text));
      if (result.sources.length) {
        output.append(node('strong',result.sources.some(s => s.kind === 'search')
          ? 'Результаты поиска' : 'Источники ответа'));
      }
      for (const item of result.sources) {
        const link = node('a', item.title);
        link.href = item.url;
        link.rel = 'noreferrer noopener';
        link.target = '_blank';
        output.append(link);
      }
    } catch (error) {
      output.hidden = true;
      throw error;
    }
  });
};

run(null, async () => {
  const data = await request();
  saved = data.profile;
  renderVoices(data);
  sound.reset(saved, data.tts_lines, data.speed);
  for (const name of fields) {
    const input = $(name);
    if (input.type === 'checkbox') input.checked = saved[name];
    else input.value = saved[name];
  }
  saved.glossary.forEach(addTerm);
  $('voice-model').value = saved.voice_model || voices.get(saved.voice)?.engine;
  if (!$('voice-model').value) $('voice-model').selectedIndex = 0;
  const query = new URLSearchParams(location.search);
  const voice = voices.get(query.get('voice'));
  const model = models.get(query.get('model'));
  if (voice?.dispatcher && (voice.reference ? model?.available : voice.available)) {
    $('voice').value = voice.id;
    if (voice.reference) $('voice-model').value = model.id;
    $('from-studio').hidden = false;
    changed();
    history.replaceState(null, '', location.pathname + location.hash);
  }
  status(data);
  $('enabled').disabled = false;
  $('controls').hidden = false;
  showSamples();
});
