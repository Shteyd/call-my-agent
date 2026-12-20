import assert from 'node:assert/strict';
import {RATE, asBase64, pcm, suggest, wav} from '../call_my_agent/web/voice-source.js';

const recording = new Float32Array(30 * RATE);
assert.throws(() => suggest(recording), /слышно/);
assert.throws(() => suggest(recording.subarray(0, RATE * 3 - 1)), /трёх/);
for (let i = 10 * RATE; i < 18 * RATE; i++) recording[i] = Math.sin(i / 25) * 0.45;
const {start, duration} = suggest(recording);
assert(start <= 10 && start >= 9);
assert(duration >= 8 && duration <= 10);
const bytes = pcm(recording.subarray(Math.round(start * RATE), Math.round((start + duration) * RATE)));
assert.deepEqual(Buffer.from(asBase64(bytes), 'base64'),Buffer.from(bytes));
const wave = Buffer.from(await wav(bytes).arrayBuffer());
assert.equal(wave.subarray(0,4).toString(), 'RIFF');
assert.equal(wave.readUInt32LE(24), 24000);
assert.equal(wave.readUInt32LE(40), bytes.length);
assert.deepEqual(wave.subarray(44),Buffer.from(bytes));
console.log('Local clip selection, PCM, WAV and transport OK');
