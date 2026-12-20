import {asBase64, MAX_CLIP, microphone, pcm, RATE, readFile, resample, suggest, wav} from './voice-source.js';

const $ = id => document.getElementById(id);
const examples = [
  $('text').value,
  'Встречу перенесли на пятницу, на половину третьего. Удобно?',
  'Ой, подожди секунду… Кажется, я нашла ошибку!',
  'Сейчас на связи восьмая линия. Хочешь, я тебя соединю?'
];
const cards = [];
let busy = false, own = false, recording = null, source = null, selection = null;
let abort = null, epoch = 0;
const seconds = n => n.toFixed(2).replace('.', ',') + ' с';
function node(tag, label, style) {
  const item = document.createElement(tag);
  if (label) item.textContent = label;
  if (style) item.className = style;
  return item;
}

function message(text = '') {
  $('problem').hidden = !text;
  $('problem').textContent = text;
  if (text) $('problem').scrollIntoView({block:'nearest'});
}

function pause(except) {
  for (const audio of document.querySelectorAll('audio')) if (audio !== except) audio.pause();
}
document.addEventListener('play', event => pause(event.target), true);

function included(card) {
  return card.model.available && card.model.cached && card.check.checked;
}

function refresh() {
  const locked = busy || !!recording;
  for (const id of ['voice','choose','file','transcript','start','duration','clear','text','preset','personal','clip-name','clip-model','clip-style']) {
    $(id).disabled = locked;
  }
  for (const button of $('phrases').children) button.disabled = locked;
  $('mic').disabled = busy;
  $('recognize').disabled = locked || !selection;
  $('save-clip').disabled = locked || !selection || !$('clip-model').value || !$('clip-name').value.trim() || !$('clip-saved').hidden;
  const valid = !locked && !!$('text').value.trim() && (!own || !!selection);
  for (const card of cards) {
    const m = card.model;
    const needsWords = own && m.needs_transcript && !$('transcript').value.trim();
    card.button.disabled = !valid || !m.available || needsWords;
    card.check.disabled = locked || !m.available || !m.cached;
    if (card.style) card.style.disabled = locked || !m.available;
  }
  const selected = cards.filter(included);
  $('all').disabled = !selected.length || selected.some(card => card.button.disabled);
  $('all').textContent = selected.length === 1 ? 'Озвучить выбранной' : 'Сравнить · ' + selected.length;
  $('count').textContent = $('text').value.length + ' / 180';
}

function release(audio) {
  if (!audio || !audio.hasAttribute('src')) return;
  audio.pause();
  URL.revokeObjectURL(audio.src);
  audio.removeAttribute('src');
  audio.load();
}

function removeResult(card) {
  release(card.output.querySelector('audio'));
  card.output.replaceChildren();
  card.output.hidden = true;
}

function reset() {
  message();
  for (const card of cards) removeResult(card);
  refresh();
}

async function run(fn) {
  if (busy) return;
  const version = epoch;
  busy = true;
  message();
  pause();
  refresh();
  abort = new AbortController();
  try { await fn(version); }
  catch (error) { if (version === epoch) message(error.message); }
  finally { abort = null; busy = false; refresh(); }
}

async function send(action, body, api='studio') {
  const binary = body instanceof Uint8Array;
  const response = await fetch('/api/' + api + '/' + action, {
    method:'POST', headers:{
      'X-Call-My-Agent':api,
      'Content-Type':binary ? 'application/octet-stream' : 'application/json'
    },
    signal:abort.signal,
    body:binary ? body : JSON.stringify(body)
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Error(error.error || 'Не удалось обработать запись. Проверьте соединение с телефоном.');
  }
  return response;
}

function clear() {
  release($('reference'));
  source = selection = null;
  $('file').value = '';
  $('clip').hidden = true;
  $('clip-name').value = '';
  $('clip-saved').hidden = true;
  $('transcript').value = '';
  $('asr-status').textContent = '';
  $('source-status').textContent = 'Выберите фрагмент от 3 до 10 секунд.';
  const canvas = $('wave');
  canvas.getContext('2d')?.clearRect(0,0,canvas.width,canvas.height);
  reset();
}

function mode(personal) {
  own = personal;
  pause();
  $('library').hidden = own;
  $('own').hidden = !own;
  $('preset').setAttribute('aria-pressed', String(!own));
  $('personal').setAttribute('aria-pressed', String(own));
  reset();
}
$('preset').onclick = () => mode(false);
$('personal').onclick = () => mode(true);
$('clear').onclick = clear;
$('voice').onchange = reset;
$('transcript').oninput = () => { $('clip-saved').hidden = true; reset(); };
$('text').oninput = reset;
[...$('phrases').children].forEach((button,i) => {
  button.onclick = () => { $('text').value = examples[i]; reset(); };
});

function selectClip() {
  if (!source) return;
  $('clip-saved').hidden = true;
  const total = source.length / RATE;
  const duration = Number($('duration').value);
  $('start').max = String(Math.floor(20 * (total - duration) + 1e-6) / 20);
  const start = Number($('start').value);
  const first = Math.round(start * RATE);
  selection = source.subarray(first,first + Math.round(RATE * duration));
  $('start-value').textContent = seconds(start);
  $('duration-value').textContent = seconds(duration);
  $('selection').style.left = 100 * start / total + '%';
  $('selection').style.width = 100 * duration / total + '%';
  $('transcript').value = '';
  $('asr-status').textContent = '';
  release($('reference'));
  $('reference').src = URL.createObjectURL(wav(pcm(selection)));
  reset();
}
$('start').oninput = selectClip;
$('duration').oninput = selectClip;

function load(samples) {
  const picked = suggest(samples);
  clear();
  source = samples;
  const total = samples.length / RATE;
  $('source-status').textContent = 'Запись ' + seconds(total) + '. Сдвиньте границы, если слово обрезалось.';
  $('duration').max = String(Math.min(MAX_CLIP, Math.floor(total * 20) / 20));
  $('duration').value = picked.duration;
  $('start').max = String(total);
  $('start').value = picked.start;
  const canvas = $('wave'), ctx = canvas.getContext('2d');
  if (ctx) {
    const width = canvas.width, h = canvas.height;
    const stride = Math.ceil(samples.length / width);
    ctx.fillStyle = '#526858';
    for (let i = 0; i < width; i+=3) {
      let level = 0;
      for (let j = i * stride; j < Math.min(samples.length,(i + 3) * stride); j++) {
        level = Math.max(level, Math.abs(samples[j]));
      }
      const bar = Math.min(1, Math.sqrt(level) * 1.2) * (h - 8);
      ctx.fillRect(i, (h - bar) / 2, 2, Math.max(2,bar));
    }
  }
  $('clip').hidden = false;
  selectClip();
}

$('choose').onclick = () => $('file').click();
$('file').onchange = () => {
  const file = $('file').files[0];
  if (!file) return;
  clear();
  run(async version => {
    if (file.size > 128 * 1024 * 1024) throw Error('Для браузера возьмите фрагмент до 128 МиБ.');
    $('source-status').textContent = 'Читаю дорожку в браузере…';
    let samples;
    try { samples = await readFile(file); }
    catch {
      clear();
      throw Error('Браузер не прочитал дорожку. Подойдёт WAV, MP3 или M4A со звуком.');
    }
    if (epoch === version) {
      $('source-status').textContent = '';
      load(samples);
      $('clip-name').value = file.name.replace(/\.[^.]+$/,'').replace(/[-_]+/g,' ').trim().slice(0,32);
    }
  });
};

async function finishRecording() {
  if (!recording) return;
  const mic = recording;
  recording = null;
  $('mic').classList.remove('recording');
  $('mic').textContent = 'Записать';
  $('source-status').textContent = '';
  await run(async version => {
    const samples = await mic.stop();
    if (version === epoch && samples) load(samples);
  });
}
$('mic').onclick = async () => {
  if (recording) return finishRecording();
  clear();
  pause();
  $('mic').classList.add('recording');
  $('mic').textContent = 'Остановить';
  $('source-status').textContent = 'Запрашиваю доступ к микрофону…';
  recording = microphone(30, t => { $('source-status').textContent = 'Идёт запись · ' + seconds(t) + ' из 30'; });
  refresh();
  const mic = recording;
  try { await mic.start(finishRecording); }
  catch {
    if (recording !== mic) return;
    await finishRecording();
    message('Не удалось включить микрофон. Разрешите доступ или выберите файл.');
  }
};
async function recognize(version) {
  $('asr-status').textContent = 'Распознаю…';
  try {
    const bytes = pcm(await resample(selection, RATE, 16000));
    if (version !== epoch) return;
    const response = await send('recognize',bytes);
    const {text} = await response.json();
    if (version !== epoch) return;
    if (!text) throw Error('Не удалось разобрать слова. Впишите их вручную.');
    $('transcript').value = text;
    $('clip-saved').hidden = true;
    reset();
  } finally { $('asr-status').textContent = ''; }
}
$('recognize').onclick = () => run(recognize);

function editClip() {
  $('clip-saved').hidden = true;
  refresh();
}

function setStyle(value='') {
  const model = cards.find(c => c.model.id === $('clip-model').value)?.model;
  const select = $('clip-style');
  select.replaceChildren(new Option('Обычная',''));
  for (const [key, name] of Object.entries(model?.styles || {})) select.add(new Option(name,key));
  select.value = value;
  $('clip-style-row').hidden = select.length < 2;
  editClip();
}
$('clip-model').onchange = () => setStyle();
$('clip-name').oninput = $('clip-style').onchange = editClip;
$('save-clip').onclick = () => run(async version => {
  const model = cards.find(c => c.model.id === $('clip-model').value).model;
  if (model.needs_transcript && !$('transcript').value.trim()) await recognize(version);
  if (version !== epoch) return;
  const response = await send('save',{
    name:$('clip-name').value.trim(), engine:model.id, style:$('clip-style').value,
    pcm:asBase64(pcm(selection)), transcript:$('transcript').value.trim()
  },'voices');
  const {new_voice:voice} = await response.json();
  if (version !== epoch) return;
  $('open-clip').href = '/voices?' + new URLSearchParams({voice});
  $('clip-saved').hidden = false;
  $('clip-saved').scrollIntoView({block:'nearest'});
});

function label(card) {
  const m = card.model;
  card.button.textContent = m.cached ? 'Озвучить' : 'Загрузить';
  card.info.textContent = !m.available ? 'Требуется MLX' :
    (m.cached ? 'На диске · ' : 'При первом использовании · ') + m.size;
  card.pick.hidden = !m.available || !m.cached;
}

async function generate(card, version) {
  const {model,output} = card;
  removeResult(card);
  card.box.classList.add('busy');
  card.button.textContent = 'Готовлю…';
  const data = {engine:model.id, text:$('text').value.trim(), voice:own ? 'custom' : $('voice').value};
  if (card.style?.value) data.style = card.style.value;
  if (own) {
    data.pcm = asBase64(pcm(selection));
    if (model.needs_transcript) data.transcript = $('transcript').value.trim();
  }
  try {
    const start = performance.now();
    const response = await send('render', data);
    const blob = await response.blob();
    if (version !== epoch) return;
    model.cached = true;
    const audio = node('audio');
    audio.controls = true;
    audio.setAttribute('aria-label', 'Результат · ' + model.title);
    audio.src = URL.createObjectURL(blob);
    const footer = node('div', '', 'actions');
    const link = node('a','Скачать WAV','link');
    link.href = audio.src;
    link.download = [model.id, data.voice, data.style].filter(Boolean).join('-') + '.wav';
    footer.append(node('span', 'Готово за ' + seconds((performance.now() - start) / 1000), 'elapsed'),link);
    if (data.voice === 'custom') {
      const pick = node('button', 'В библиотеку', 'link');
      pick.onclick = () => {
        if (busy) return;
        $('clip-model').value = model.id;
        setStyle(data.style);
        $('clip-name').focus();
        $('save-panel').scrollIntoView({block:'center'});
      };
      footer.append(pick);
    }
    if (data.voice !== 'custom' && !model.studio_only) {
      const profile = node('a', 'В профиль диспетчера', 'link');
      profile.href = '/dispatcher?' + new URLSearchParams({voice:data.voice, model:model.id});
      profile.target = '_blank';
      profile.rel = 'noopener noreferrer';
      footer.append(profile);
    }
    output.append(audio,footer);
    output.hidden = false;
  } catch (error) {
    if (version !== epoch) return;
    output.append(node('p',error.message,'fail'));
    output.hidden = false;
    if (own) $('transcript').focus();
  } finally {
    card.box.classList.remove('busy');
    label(card);
  }
}

function addCard(model) {
  const box = node('article','','model panel');
  box.id = 'model-' + model.id;
  const head = node('div','','section-title');
  const content = node('div');
  const info = node('p');
  const button = node('button','Озвучить','secondary');
  button.setAttribute('aria-label','Озвучить · ' + model.title);
  content.append(node('h3',model.title),info);
  head.append(content,button);
  const output = node('div','','output');
  output.setAttribute('aria-live','polite');
  output.hidden = true;
  const pick = node('label','','check');
  const check = node('input');
  check.type = 'checkbox';
  check.checked = !model.studio_only;
  check.setAttribute('aria-label', 'Сравнить · ' + model.title);
  check.onchange = refresh;
  pick.append(check, 'Включить в сравнение');
  box.append(head);
  if (model.studio_only) {
    box.append(node('p', 'Тяжёлая модель. Для звонков доступна с сохранённым образцом.', 'trial'));
  }
  const card = {model, box, button, info, output, pick, check};
  if (model.available && Object.keys(model.styles || {}).length) {
    const caption = node('label', 'Интонация', 'style');
    const select = node('select');
    for (const [value, title] of Object.entries({'':'Обычная', ...model.styles})) {
      const option = node('option', title);
      option.value = value;
      select.append(option);
    }
    select.onchange = () => removeResult(card);
    card.style = select;
    caption.append(select);
    box.append(caption);
  }
  box.append(pick,output);
  $('cards').append(box);
  cards.push(card);
  label(card);
  button.onclick = () => run(version => generate(card,version));
}

$('all').onclick = () => run(async version => {
  for (const card of cards) {
    if (version !== epoch) break;
    if (included(card)) await generate(card,version);
  }
});
window.addEventListener('pagehide', () => {
  epoch++;
  abort?.abort();
  recording?.stop(true);
  recording = null;
  $('mic').classList.remove('recording');
  $('mic').textContent = 'Записать';
  $('text').value = examples[0];
  clear();
});

run(async () => {
  const response = await fetch('/api/studio');
  if (!response.ok) throw Error('Не удалось открыть студию. Обновите страницу.');
  const data = await response.json();
  for (const voice of data.voices) {
    const option = node('option',voice.name);
    option.value = voice.id;
    $('voice').append(option);
  }
  for (const model of data.models) {
    addCard(model);
    if (model.available) $('clip-model').add(new Option(model.title, model.id));
  }
  const cached = data.models.filter(m => m.available && m.cached);
  const initial = cached.find(m => m.id === 'fish-s2-pro') || cached[0];
  if (initial) $('clip-model').value = initial.id;
  setStyle();
  $('preset').closest('.tabs').hidden = !data.voices.length;
  if (!data.voices.length || location.hash === '#personal') mode(true);
  $('status').textContent = data.models.some(m => m.available)
    ? 'Отметьте модели для сравнения. Кнопка «Озвучить» запускает одну модель.'
    : 'На Mac с Apple Silicon установите модели командой uv sync --locked --inexact --extra mlx и перезапустите телефон вне Docker.';
  $('loading').hidden = true;
  $('desk').hidden = false;
  cards.find(card => '#' + card.box.id === location.hash)?.box.scrollIntoView({block:'center'});
});
