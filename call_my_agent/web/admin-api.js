import {idle, unlock} from './audio.js';

export async function request(path, {body, config, signal} = {}) {
  const headers = body ? {
    'Content-Type':'application/json',
    'X-Call-My-Agent':path.startsWith('voices/') ? 'voices' : 'admin',
    'X-CMA-Config': config,
  } : {};
  const response = await fetch('/api/' + path, {
    signal, headers, method:body ? 'POST' : 'GET', body:body && JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data.error || 'Сервер не смог выполнить запрос.');
    error.status = response.status;
    throw error;
  }
  if (response.headers.get('content-type')?.startsWith('audio/')) return response.arrayBuffer();
  return response.json();
}

// One browser-only preview at a time. A slow synthesis must never play
// after switching a key or stopping the handset.
export class Samples {
  current = null;
  cache = new Map();

  constructor(update, failed) {
    this.update = update;
    this.failed = failed;
  }

  stop() {
    const old = this.current;
    if (!old) return;
    this.current = null;
    old.controller.abort();
    old.source?.stop();
    idle(false);
    this.update(null);
  }

  clear() {
    this.stop();
    this.cache.clear();
  }

  async play(path, body, config, name) {
    const key = JSON.stringify([path, body, config]);
    const repeat = this.current?.key === key;
    this.stop();
    if (repeat) return;
    const ctx = unlock();
    if (!ctx) return this.failed(new Error('Браузер не поддерживает звук.'));
    idle(true);
    const item = this.current = {key, name, voice:body.voice, controller:new AbortController()};
    this.update(item);
    try {
      let audio = this.cache.get(key);
      if (!audio) {
        const bytes = await request(path, {body, config, signal:item.controller.signal});
        if (item !== this.current) return;
        audio = await ctx.decodeAudioData(bytes);
        if (item !== this.current) return;
        if (this.cache.size >= 6) this.cache.delete(this.cache.keys().next().value);
        this.cache.set(key, audio);
      }
      const sound = item.source = ctx.createBufferSource();
      sound.buffer = audio;
      sound.connect(ctx.destination);
      sound.onended = () => { if (item === this.current) this.stop(); };
      sound.start();
      this.update(item);
    } catch (error) {
      if (item !== this.current) return;
      this.stop();
      this.failed(error);
    }
  }
}
