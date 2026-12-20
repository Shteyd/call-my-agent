// The microphone may stay open for hours. Keep only one short audio window,
// prefer quiet cuts and overlap a forced cut to avoid losing a word in flight.
export class Segments {
  chunks = [];
  count = 0;
  elapsed = 0;
  quiet = 0;
  overlap = false;

  constructor(rate) {
    this.rate = rate;
  }

  push(frame, level, idle) {
    this.chunks.push(frame);
    this.count += frame.length;
    if (idle) {
      if (this.count > this.rate * .52) this.count -= this.chunks.shift().length;
      return;
    }
    this.elapsed += frame.length;
    this.quiet = level < .007 ? this.quiet + frame.length : 0;
    const gap = this.quiet >= this.rate * .19;
    if (this.count >= this.rate * 21 || (gap && this.count >= this.rate * 13)) {
      return this.cut(!gap);
    }
  }

  cut(keepTail = false) {
    const piece = {frames:this.chunks, count:this.count, overlap:this.overlap};
    this.chunks = [];
    this.count = 0;
    if (keepTail) {
      for (let i = piece.frames.length - 1; i >= 0 && this.count < this.rate * 1.2; --i) {
        this.chunks.unshift(piece.frames[i]);
        this.count += piece.frames[i].length;
      }
    }
    this.overlap = keepTail;
    this.quiet = 0;
    return piece;
  }
}

function normalize(word) {
  return word.toLowerCase().replaceAll('ё','е').replace(/[^\p{L}\p{N}]/gu,'');
}

export function combine(before, text, overlap) {
  if (!text.trim()) return before;
  if (!before || !overlap) return (before + ' ' + text).trim();
  const left = before.split(/\s+/).slice(-12).map(normalize);
  const right = text.trim().split(/\s+/);
  for (let n = Math.min(left.length, right.length); n > 0; --n) {
    if (left.slice(-n).every((word,i) => word && word === normalize(right[i]))) {
      return (before + ' ' + right.slice(n).join(' ')).trim();
    }
  }
  return before + ' ' + text.trim();
}
