import {Segments, combine} from './segments.js';
import {PauseDetector} from './pause.js';
let context;
let idleTimer;
let inUse = false;
let muted = false;
let ringTimer;
let ringFallback;
let playback;
let playId = 0;
const ringTones = new Set();

export function unlock() {
  if (!window.AudioContext) return;
  if (!context) context = new AudioContext();
  if (context.state === 'suspended') context.resume().catch(() => {});
  idle();
  return context;
}

// Keep the user's unlocked context, but stop processing audio between calls.
export function idle(busy = inUse) {
  inUse = busy;
  clearTimeout(idleTimer);
  if (busy || !context) return;
  idleTimer = setTimeout(() => {
    if (context.state === 'running' && !ringTimer && !playback &&
        !document.querySelector('#voice-picker [aria-pressed="true"]')) {
      context.suspend().catch(() => {});
    }
  }, 2000);
}

function tone(notes, duration, amplitude, delay = 0, group) {
  if (muted || context?.state !== 'running') return;
  const start = context.currentTime + delay;
  for (const hz of notes) {
    const wave = context.createOscillator();
    const gain = context.createGain();
    wave.frequency.value = hz;
    gain.gain.setValueAtTime(0, start);
    gain.gain.linearRampToValueAtTime(amplitude, start + 0.008);
    gain.gain.setValueAtTime(amplitude, start + duration - 0.025);
    gain.gain.linearRampToValueAtTime(0, start + duration);
    wave.connect(gain).connect(context.destination);
    if (group) {
      group.add(wave);
      wave.onended = () => group.delete(wave);
    }
    wave.start(start);
    wave.stop(start + duration);
  }
}

export function keypad(key) {
  const i = '123456789*0#'.indexOf(key);
  tone([[697, 770, 852, 941][Math.floor(i / 3)], [1209, 1336, 1477][i % 3]], .13, .052);
}

export function chime() {
  tone([660], .09, .05);
  tone([880], .15, .045, .105);
}

export function micReady() {
  tone([880], .075, .037);
}

export async function delivered() {
  if (muted || !context) return;
  if (context.state === 'suspended') await context.resume().catch(() => {});
  if (playback || ringTimer) return;
  idle();
  tone([620], .08, .025);
  tone([800], .10, .022, .07);
}

function ring() {
  for (const delay of [0, .48]) {
    tone([440, 480], .38, .074, delay, ringTones);
    tone([880, 960], .38, .016, delay, ringTones);
  }
}

export function ringing(on, report) {
  if (!on || muted) {
    clearTimeout(ringFallback);
    clearInterval(ringTimer);
    ringTimer = null;
    for (const wave of ringTones) wave.stop();
    ringTones.clear();
  } else if (!ringTimer) {
    // Incoming calls can be the first event after a page reload. Try the
    // browser first; resume() may stay pending until the next user gesture.
    let browser = false;
    const pulse = () => {
      if (ringTimer !== timer || muted || context?.state !== 'running') return;
      if (!browser) {
        browser = true;
        clearTimeout(ringFallback);
        report('browser');
      }
      ring();
    };
    const timer = ringTimer = setInterval(pulse, 2700);
    ringFallback = setTimeout(() => {
      if (ringTimer === timer && !browser && !muted) report('mac');
    }, 350);
    try {
      if (!context && window.AudioContext) context = new AudioContext();
      if (context?.state === 'running') pulse();
      else context?.resume().then(pulse).catch(() => {});
    } catch { /* A blocked audio device leaves the Mac fallback armed. */ }
  }
}

export function stopSpeech() {
  playId++;
  if (playback) playback.stop();
  playback = null;
}

export function mute(value) {
  muted = value;
  if (muted) {
    ringing(false);
    stopSpeech();
  }
}

export async function speak(url, ended, turn, parts = 1, failed) {
  stopSpeech();
  const id = playId;
  if (context?.state === 'suspended') await context.resume();
  if (muted || id !== playId || !context || context.state !== 'running') return false;
  async function load(index) {
    const suffix = parts > 1 ? '?turn=' + turn + '&part=' + index : '';
    const response = await fetch(url + suffix);
    if (!response.ok) throw new Error('Не удалось загрузить звук.');
    return context.decodeAudioData(await response.arrayBuffer());
  }
  function play(buffer, index) {
    if (id !== playId) return;
    if (context.state === 'suspended') context.resume().catch(() => {});
    playback = context.createBufferSource();
    playback.buffer = buffer;
    playback.connect(context.destination);
    playback.start();
    // Prefetch one clause. Stop/replay/transfer invalidates this whole chain.
    const more = index + 1 < parts ? load(index + 1).catch(() => null) : null;
    playback.onended = async () => {
      if (id !== playId) return;
      playback = null;
      if (!more) { idle(); return ended(); }
      const next = await more;
      if (id !== playId) return;
      if (!next) return failed();
      play(next, index + 1);
    };
  }
  const buffer = await load(0);
  if (id !== playId) return false;
  play(buffer, 0);
  return true;
}

let worklet;
const TARGET = 16000;

async function resample(chunks, count, rate) {
  if (!count) return new ArrayBuffer(0);
  const length = Math.max(1, Math.floor(count * TARGET / rate));
  const offline = new OfflineAudioContext(1, length, TARGET);
  const input = offline.createBuffer(1, count, rate);
  let offset = 0;
  for (const chunk of chunks) {
    input.copyToChannel(chunk, 0, offset);
    offset += chunk.length;
  }
  const source = offline.createBufferSource();
  source.buffer = input;
  source.connect(offline.destination);
  source.start();
  const buffer = await offline.startRendering();
  const samples = buffer.getChannelData(0);
  const pcm = new DataView(new ArrayBuffer(2 * length));
  for (let i = 0; i < length; i++) {
    pcm.setInt16(i * 2, Math.round(Math.max(-1, Math.min(1, samples[i])) * 32767), true);
  }
  return pcm.buffer;
}

// A capture can be cancelled even while the browser's permission dialog is open.
export class Capture {
  stopped = false;
  queue = Promise.resolve();
  text = '';
  failed = false;

  append(piece, draft = null) {
    if (!piece || piece.count < context.sampleRate * .23) return;
    this.queue = this.queue.then(async () => {
      if (this.discarded || this.failed) return;
      const result = await draft;
      if (this.discarded) return;
      const part = result?.text ?? await this.recognize(
        await resample(piece.frames, piece.count, context.sampleRate));
      this.text = combine(this.text, part, piece.overlap);
      if (!this.discarded) this.onPartial(this.text);
    }).catch(() => {
      this.failed = true;
      if (!this.stopped) this.onLimit(false);
    });
  }

  async start({onLevel, onLimit, automatic, recognize, probe, onPartial, pause, adaptive}) {
    this.recognize = recognize;
    this.onPartial = onPartial;
    this.onLimit = onLimit;
    unlock();
    if (!context?.audioWorklet || !navigator.mediaDevices?.getUserMedia) {
      throw new Error('Откройте страницу через localhost в современном браузере.');
    }
    worklet ??= context.audioWorklet.addModule('/recorder.js');
    await worklet;
    if (context.state === 'suspended') await context.resume();
    if (this.stopped) return;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}
    });
    if (this.stopped) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    this.stream = stream;
    this.source = context.createMediaStreamSource(stream);
    this.worklet = new AudioWorkletNode(context, 'phone-recorder', {numberOfOutputs: 0});
    const detector = new PauseDetector(pause);
    this.segments = new Segments(context.sampleRate);
    let nextProbe = 0;
    this.worklet.port.onmessage = ({data}) => {
      if (this.stopped) return;
      let sum = 0;
      for (const sample of data) sum += sample ** 2;
      const level = Math.sqrt(sum / data.length);
      const ended = automatic && detector.push(level, data.length / context.sampleRate);
      const piece = this.segments.push(data, level, automatic && !detector.active);
      if (piece || detector.silent === 0) {
        // Another syllable invalidates the draft. No partial text is sent to MCP.
        this.draft = null;
        detector.pause = pause;
      }
      if (piece) this.append(piece);
      const {chunks:frames, count, rate, elapsed} = this.segments;
      // A hesitation near the beginning must not prevent decoding the final
      // words in parallel with silence. Never probe twice for the same gap.
      if (automatic && !ended && !this.draft && detector.silent >= .3 &&
          (elapsed >= nextProbe || detector.silent >= .56) &&
          count >= rate * .4 && count > (detector.silent + .06) * rate) {
        nextProbe = elapsed + 2.5 * rate;
        const draft = this.draft = resample(frames.slice(), count, rate)
          .then(pcm => this.discarded || this.draft !== draft ? null : probe(pcm))
          .catch(() => null);
        draft.then(result => {
          if (this.stopped || this.draft !== draft || !result?.pause || !adaptive) return;
          const longer = elapsed > 8 * rate || this.text;
          detector.pause = Math.min(pause, Math.max(pause / 2, result.pause, longer ? .74 : 0));
        });
      }
      onLevel(level, this.segments.elapsed / context.sampleRate, detector.active);
      if (ended) onLimit(true);
    };
    this.source.connect(this.worklet);
    stream.getAudioTracks()[0].onended = () => onLimit(false);
  }

  stop(save = false) {
    if (this.stopped) return;
    this.stopped = true;
    this.discarded = !save;
    this.stream?.getTracks().forEach(track => track.stop());
    this.source?.disconnect();
    if (this.worklet) {
      this.worklet.port.onmessage = null;
      this.worklet.port.postMessage('stop');
    }
    this.worklet?.disconnect();
    if (save) {
      this.append(this.segments?.cut(), this.draft);
      return this.queue.then(() => this.text);
    }
  }
}
