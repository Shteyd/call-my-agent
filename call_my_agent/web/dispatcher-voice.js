import {localHost, localAt} from './runtime.js';
// Shared between the keypad and the full dispatcher profile. Selecting a
// voice never grants access to another line's agent or its microphone.
export class DispatcherVoice {
  constructor(changed) {
    const root = this.root = document.getElementById('voice-options');
    root.innerHTML = '<div class="voice-controls">' +
      '<label>Как говорить о себе<select id="gender">' +
      '<option value="auto">Автоматически</option><option value="male">В мужском роде</option>' +
      '<option value="female">В женском роде</option></select></label>' +
      '<label>Озвучка<select id="tts-line"></select></label></div><p class="hint" hidden></p>';
    this.gender = root.querySelector('#gender');
    this.line = root.querySelector('#tts-line');
    this.note = root.querySelector('p');
    root.onchange = changed;
  }

  reset(profile, lines, speed) {
    this.gender.value = profile.gender || 'auto';
    this.routes(lines, speed, profile.tts_line || '');
  }

  routes(lines, speed, selected = this.line.value) {
    this.speed = speed;
    this.lines = lines;
    const options = [new Option(localHost === 'Docker' ? 'В Docker' : 'На ' + localHost, '')];
    for (const row of lines) options.push(new Option('ПК линии ' + row.number, row.id));
    if (selected && !lines.some(row => row.id === selected)) {
      options.push(new Option('ПК недоступен',selected));
    }
    if (this.line.options.length !== options.length || options.some((opt,i) =>
      this.line.options[i].value !== opt.value || this.line.options[i].text !== opt.text)) {
      this.line.replaceChildren(...options);
    }
    this.line.value = selected;
  }

  values(voice) {
    return {gender:this.gender.value, tts_line:voice?.uses_pc ? this.line.value : ''};
  }

  onPC(voice) {
    return !!(voice?.uses_pc && this.speed === 1 && this.lines.some(r => r.id === this.line.value));
  }

  show(voice, active = true) {
    this.root.hidden = !active;
    if (!active) return;
    const userVoice = voice?.trained || voice?.saved;
    this.gender.options[0].text = userVoice ? 'Без указания рода' : 'По умолчанию';
    this.line.parentElement.hidden = !voice?.uses_pc || this.line.options.length === 1;
    const remote = this.values(voice).tts_line;
    const hint = remote ? this.onPC(voice)
      ? 'На ПК отправляется текст примера и ответов. Микрофон остаётся ' + localAt + '.'
      : this.speed === 1 ? 'ПК недоступен. Пока озвучка идёт ' + localAt + '.'
        : 'Для обработки на ПК нужен темп 1×. Сейчас озвучка идёт ' + localAt + '.'
      : voice?.trained ? 'Модель Fish S2 Pro загрузится ' + localAt + ' при прослушивании или включении голоса.' : '';
    this.note.hidden = !hint;
    this.note.textContent = hint;
  }
}
