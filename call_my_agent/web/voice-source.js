// The browser keeps the original. Only the selected mono PCM leaves this page.
export const RATE = 24000;
export const MAX_CLIP = 10;

export function pcm(samples) {
  const view = new DataView(new ArrayBuffer(samples.length * 2));
  for (let i = 0; i < samples.length; i++) {
    view.setInt16(2 * i, Math.round(Math.max(-1, Math.min(1, samples[i])) * 32767), true);
  }
  return new Uint8Array(view.buffer);
}

export function asBase64(bytes) {
  const blocks = [];
  for (let i = 0; i < bytes.length; i += 16384) {
    blocks.push(String.fromCharCode(...bytes.subarray(i, i + 16384)));
  }
  return btoa(blocks.join(''));
}

export function wav(bytes) {
  const header = new DataView(new ArrayBuffer(44));
  function tag(offset, word) {
    for (let i = 0; i < word.length; i++) header.setUint8(offset + i, word.charCodeAt(i));
  }
  tag(0,'RIFF');
  header.setUint32(4,36 + bytes.length,true);
  tag(8,'WAVEfmt ');
  header.setUint32(16,16,true);
  header.setUint16(20,1,true);
  header.setUint16(22,1,true);
  header.setUint32(24,RATE,true);
  header.setUint32(28,2 * RATE,true);
  header.setUint16(32,2,true);
  header.setUint16(34,16,true);
  tag(36,'data');
  header.setUint32(40,bytes.length,true);
  return new Blob([header.buffer, bytes], {type:'audio/wav'});
}

export async function resample(samples, from, to) {
  if (from === to) return samples;
  const ctx = new OfflineAudioContext(1, Math.round(samples.length * to / from), to);
  const buffer = ctx.createBuffer(1, samples.length, from);
  buffer.copyToChannel(samples, 0);
  const source = ctx.createBufferSource();
  source.buffer = buffer;
  source.connect(ctx.destination);
  source.start();
  return (await ctx.startRendering()).getChannelData(0);
}

export async function readFile(file) {
  // Decode and mix down locally. Never send a video, file path or metadata to the API.
  const ctx = new OfflineAudioContext(1, 1, RATE);
  const buffer = await ctx.decodeAudioData(await file.arrayBuffer());
  if (buffer.numberOfChannels === 1) return buffer.getChannelData(0);
  const mono = new Float32Array(buffer.length);
  for (let channel = 0; channel < buffer.numberOfChannels; channel++) {
    const data = buffer.getChannelData(channel);
    for (let i = 0; i < mono.length; i++) mono[i] += data[i] / buffer.numberOfChannels;
  }
  return mono;
}

// Prefer continuous speech with quiet edges. Leave the final choice to the speaker.
export function suggest(samples) {
  const step = RATE / 20;
  const n = Math.floor(samples.length / step);
  if (n < 60) throw Error('Нужна запись от трёх секунд.');
  const rms = new Float32Array(n);
  let peak = 0;
  for (let i = 0; i < n; i++) {
    let sum = 0;
    for (let j = i * step; j < (i + 1) * step; j++) sum += samples[j] ** 2;
    rms[i] = Math.sqrt(sum / step);
    peak = Math.max(peak, rms[i]);
  }
  if (peak < 0.003) throw Error('Не слышно речи. Выберите другую запись.');
  const score = new Float32Array(n + 1);
  const threshold = peak * 0.08;
  for (let i = 0; i < n; i++) {
    score[i + 1] = score[i] + (rms[i] > threshold ? 1 : -0.6);
  }
  let best = -Infinity, from = 0, duration = Math.min(n,160);
  const min = Math.min(n,120);
  for (let first = 0; first <= n - min; first++) {
    for (let last = first + min; last <= Math.min(n, first + 200); last++) {
      const length = last - first;
      const edges = (rms[first] + rms[last - 1]) / peak;
      const quality = (score[last] - score[first]) / length - edges * .55 - Math.abs(length - 160) / 800;
      if (quality > best) {
        best = quality;
        from = first;
        duration = length;
      }
    }
  }
  return {start:from / 20, duration:duration / 20};
}

export function microphone(limit, onTick) {
  let context, stream, node, timer, stopped = false;
  const frames = [];
  const close = () => {
    clearInterval(timer);
    stream?.getTracks().forEach(track => track.stop());
    node?.port.close();
    node?.disconnect();
    if (context && context.state !== 'closed') context.close().catch(() => {});
  };
  return {
    async start(onEnd) {
      try {
        context = new AudioContext();
        await context.resume();
        await context.audioWorklet.addModule('/recorder.js');
        if (stopped) return;
        stream = await navigator.mediaDevices.getUserMedia({
          audio:{channelCount:1, echoCancellation:false, noiseSuppression:false, autoGainControl:false}
        });
        if (stopped) { close(); return; }
        node = new AudioWorkletNode(context,'phone-recorder',{numberOfOutputs:0});
        node.port.onmessage = ({data}) => { if (!stopped) frames.push(data); };
        context.createMediaStreamSource(stream).connect(node);
        stream.getAudioTracks()[0].onended = onEnd;
        const began = performance.now();
        timer = setInterval(() => {
          const elapsed = (performance.now() - began) / 1000;
          if (elapsed >= limit) onEnd();
          else onTick(elapsed);
        }, 100);
      } catch (error) {
        close();
        if (!stopped) throw error;
      }
    },
    async stop(discard = false) {
      if (stopped) return;
      stopped = true;
      close();
      if (discard || !frames.length) return;
      const count = frames.reduce((total, frame) => total + frame.length, 0);
      const samples = new Float32Array(count);
      let from = 0;
      for (const frame of frames) { samples.set(frame, from); from += frame.length; }
      return resample(samples, context.sampleRate, RATE);
    }
  };
}
