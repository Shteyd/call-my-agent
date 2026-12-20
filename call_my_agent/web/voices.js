import {idle, unlock} from './audio.js';

const $ = selector => document.querySelector(selector);
const dialog = $('#voice-picker');
const status = $('#voice-status');
const save = $('#voice-save');
const speed = $('#speed');
const pause = $('#pause');
const adaptive = $('#adaptive');
const format = value => Number(value).toLocaleString('ru-RU');
const seconds = value => format(value) + '\u00a0с';
let preferences, voices, cached, playing;
let models = new Map();
const usesSupertonic = voice => /^[MF]\d$/.test(voice);

export function updateVoices(state) {
  $('#voices').hidden = !state.speech || !state.voices;
  if (!state.voices) return;
  ({preferences, voices, extra_voices_cached:cached} = state);
  const name = (!state.call?.ended && voices[state.active_voice]) || voices[preferences.voice];
  $('#voice-name').textContent = name;
  $('#voices').setAttribute('aria-label', 'Голос · ' + name + '. Выбрать голос');
  const delay = (preferences.adaptive ? 'до ' : '') + seconds(preferences.pause);
  document.querySelectorAll('[data-delay]').forEach(el => el.textContent = delay);
}

function note(text = '') {
  const selected = $('#samples input:checked')?.value;
  const info = models.get(selected);
  const missing = info && !info.cached ? 'При первом использовании загрузится ' + info.size + '.' : '';
  status.textContent = text || missing || (cached || models.size ? '' : 'При первом выборе голоса Supertonic загрузится 383 МиБ. Дмитрий уже доступен.');
}

function preparing(voice, message) {
  const info = models.get(voice);
  return info && !info.cached ? 'Загружаю модель · ' + info.size + '…' : message;
}

function controls() {
  $('#speed-value').textContent = format(speed.value) + '×';
  $('#pause-value').textContent = seconds(pause.value);
}

function stop() {
  if (!playing) return;
  const previous = playing;
  playing = null;
  previous.request.abort();
  previous.source?.stop();
  previous.button.setAttribute('aria-label', 'Послушать · ' + previous.name);
  previous.button.setAttribute('aria-pressed', 'false');
  previous.button.removeAttribute('aria-busy');
  idle();
  note();
}

async function request(action, voice, signal) {
  const result = await fetch('/api/' + action, {
    method:'POST', signal, headers:{'Content-Type':'application/json'},
    body:JSON.stringify({voice, speed:Number(speed.value), pause:Number(pause.value), adaptive:adaptive.checked})
  });
  if (!result.ok) throw Error((await result.json()).error);
  if (usesSupertonic(voice)) cached = true;
  const info = models.get(voice);
  if (info) for (const item of models.values()) if (info.engine === item.engine) item.cached = true;
  return result;
}

async function preview(button, voice, name) {
  const repeat = playing?.button === button;
  stop();
  if (repeat) return;
  const context = unlock();
  const sample = playing = {button, name, request:new AbortController()};
  button.setAttribute('aria-pressed', 'true');
  button.setAttribute('aria-label', 'Остановить · ' + name);
  button.setAttribute('aria-busy', 'true');
  note(preparing(voice, 'Готовлю пример…'));
  try {
    const response = await request('preview', voice, sample.request.signal);
    const buffer = await context.decodeAudioData(await response.arrayBuffer());
    if (playing !== sample) return;
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    source.onended = () => { if (playing === sample) stop(); };
    button.removeAttribute('aria-busy');
    note();
    source.start();
    sample.source = source;
  } catch (error) {
    if (playing !== sample) return;
    stop();
    note(error.message || 'Не удалось воспроизвести пример.');
  }
}

function row(voice, name) {
  const item = document.createElement('div');
  item.className = 'sample';
  item.innerHTML = '<button type="button" aria-pressed="false"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/><rect x="6" y="6" width="12" height="12" rx="1"/></svg></button>' +
    '<label><b></b><span></span><input type="radio" name="voice"></label>';
  const button = item.querySelector('button');
  button.setAttribute('aria-label', 'Послушать · ' + name);
  button.onclick = () => preview(button, voice, name);
  const choice = item.querySelector('input');
  choice.value = voice;
  choice.checked = voice === preferences.voice;
  choice.onchange = () => { if (playing?.button !== button) stop(); if (!playing) note(); };
  item.querySelector('b').textContent = name;
  item.querySelector('span').textContent = voice === 'personal' || voice.startsWith('trained_')
    ? 'S2 Pro · LoRA' : voice.startsWith('v_') ? 'Свой образец'
    : usesSupertonic(voice) ? 'Supertonic · ' + voice : voice === 'piper' ? 'Piper' : 'Qwen3';
  return item;
}

$('#voices').onclick = async () => {
  speed.value = preferences.speed;
  pause.value = preferences.pause;
  adaptive.checked = preferences.adaptive;
  controls();
  $('#samples').replaceChildren(...Object.entries(voices).map(([id, name]) => row(id, name)));
  note();
  dialog.showModal();
  $('#samples input:checked')?.closest('.sample').scrollIntoView({block:'nearest'});
  try {
    const response = await fetch('/api/voices');
    if (!response.ok) return;
    const data = await response.json();
    if (!dialog.open) return;
    models = new Map(data.voices.map(v => [v.id, v]));
    for (const input of $('#samples').querySelectorAll('input')) {
      const info = models.get(input.value);
      if (info && !info.cached) {
        const label = input.closest('label').querySelector('span');
        label.textContent += ' · ↓ ' + info.size;
      }
    }
    if (!playing && !save.disabled) note();
  } catch { /* The basic picker still works if the detailed list is unavailable. */ }
};
speed.oninput = () => { stop(); controls(); };
pause.oninput = controls;
dialog.onclose = () => { stop(); idle(); };
$('#voice-close').onclick = () => dialog.close();
save.onclick = async () => {
  stop();
  save.disabled = true;
  const voice = $('#samples input:checked').value;
  note(preparing(voice, 'Сохраняю…'));
  try {
    await request('preferences', voice);
    dialog.close();
  } catch (error) {
    note(error.message || 'Не удалось сохранить настройки.');
  } finally {
    save.disabled = false;
  }
};
