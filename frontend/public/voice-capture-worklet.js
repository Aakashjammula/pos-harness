/**
 * AudioWorkletProcessor that downsamples microphone input to 16 kHz mono PCM16,
 * posts 20 ms (320-sample) frames, and reports sustained clipping (> -1 dBFS for > 2 s).
 */
class VoiceCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._targetRate = 16000;
    this._frameSize = 320; // 20 ms @ 16 kHz
    this._ratio = sampleRate / this._targetRate;
    this._phase = 0;
    this._prev = 0;
    this._out = new Int16Array(this._frameSize);
    this._outIdx = 0;
    this._clipThreshold = 0.89125; // -1 dBFS
    this._clipFrames = 0;
    this._clipNotified = false;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input.length) return true;
    const ch = input[0];
    if (!ch || !ch.length) return true;

    let pos = this._phase;
    const ratio = this._ratio;
    const len = ch.length;

    while (pos < len) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = idx === 0 && pos < 1 ? this._prev : ch[idx];
      const s1 = idx + 1 < len ? ch[idx + 1] : ch[len - 1];
      let sample = s0 + (s1 - s0) * frac;
      if (sample > 1) sample = 1;
      else if (sample < -1) sample = -1;

      this._out[this._outIdx++] = sample < 0 ? sample * 32768 : sample * 32767;

      if (this._outIdx >= this._frameSize) {
        let peak = 0;
        for (let i = 0; i < this._frameSize; i++) {
          const a = Math.abs(this._out[i]) / 32768;
          if (a > peak) peak = a;
        }
        if (peak >= this._clipThreshold) {
          this._clipFrames += 1;
          if (this._clipFrames >= 100 && !this._clipNotified) {
            this._clipNotified = true;
            this.port.postMessage({ type: "clipping" });
          }
        } else {
          this._clipFrames = 0;
          this._clipNotified = false;
        }

        const buf = this._out.buffer;
        this.port.postMessage({ type: "frame", pcm: buf }, [buf]);
        this._out = new Int16Array(this._frameSize);
        this._outIdx = 0;
      }

      pos += ratio;
    }

    this._prev = ch[len - 1];
    this._phase = pos - len;
    return true;
  }
}

registerProcessor("voice-capture-processor", VoiceCaptureProcessor);
