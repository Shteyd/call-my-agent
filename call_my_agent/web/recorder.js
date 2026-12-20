// Capture at the browser's native sample rate. Do not route the mic to the speakers.
class PhoneRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(2048);
    this.length = 0;
    this.stopped = false;
    this.port.onmessage = () => {
      this.stopped = true;
      this.port.close();
    };
  }
  process(inputs) {
    if (this.stopped) return false;
    const channel = inputs[0][0];
    if (!channel) return true;
    this.frame.set(channel, this.length);
    this.length += channel.length;
    if (this.length === this.frame.length) {
      this.port.postMessage(this.frame);
      this.length = 0;
    }
    return true;
  }
}
registerProcessor('phone-recorder', PhoneRecorder);
