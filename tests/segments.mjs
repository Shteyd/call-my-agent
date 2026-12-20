import assert from 'node:assert/strict';
import {Segments, combine} from '../call_my_agent/web/segments.js';
import {PauseDetector} from '../call_my_agent/web/pause.js';

// Accelerated hour of frame timings. No microphone, audio or models required.
for (const rate of [44100, 48000]) {
  const chunks = new Segments(rate);
  const frame = new Float32Array(2048);
  const detector = new PauseDetector(1.5);
  const dt = frame.length / rate;
  let cuts = 0;
  let overlap = false;
  for (let i = 0; i * dt < 3600; ++i) {
    const level = (i % 1347 < 7) ? .001 : .03;
    assert.equal(detector.push(level, dt), false);
    const piece = chunks.push(frame, level, !detector.active);
    if (!piece) continue;
    assert.equal(piece.overlap, overlap);
    assert.ok(piece.count <= 21 * rate + frame.length);
    overlap = chunks.count > 0;
    ++cuts;
  }
  assert.ok(cuts > 160 && cuts < 280);
  assert.ok(chunks.elapsed > rate * 3599);
  let wait = 0;
  while (!detector.push(0, dt)) {
    wait += dt;
    assert.ok(wait < 1.5);
  }
  assert.ok(wait + dt >= 1.5 - 1e-6);
  console.log(rate, 'Hz, 1 h,', cuts, 'cuts, one final pause');
}
assert.equal(combine('Давай ещё раз.', 'Ещё раз проверим', true), 'Давай ещё раз. проверим');
assert.equal(combine('Да', 'да', false), 'Да да');
assert.equal(combine('мы решили', 'продолжить', true), 'мы решили продолжить');
