// Detect a sustained start and use a lower threshold for the end of a phrase.
// Durations use recorded sample counts, independent of rendering and timer jitter.
export const PAUSE_SECONDS = 1;
export class PauseDetector {
  constructor(pause = PAUSE_SECONDS) { this.pause = pause; }
  active = false;
  attack = 0;
  silent = 0;
  floor = 0.002;

  push(rms, duration) {
    const threshold = Math.max(0.008, Math.min(.033, this.floor * 3.4));
    if (!this.active) {
      if (rms > threshold) {
        this.attack += duration;
      } else {
        this.attack = Math.max(0, this.attack - duration * 1.5);
        this.floor += (rms - this.floor) * .08;
      }
      if (this.attack >= .14) this.active = true;
      return false;
    }
    this.silent = rms >= threshold * .58 ? 0 : this.silent + duration;
    return this.silent >= this.pause;
  }
}
