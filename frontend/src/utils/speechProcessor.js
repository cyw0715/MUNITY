// No audio is sent to the output. Transfer mono frames to the decoder in batches.
class SpeechInput extends AudioWorkletProcessor {
  constructor() {
    super()
    this.buffer = new Float32Array(3200)
    this.used = 0
    this.port.onmessage = () => {
      this.done = true
      if (this.used) this.port.postMessage(this.buffer.slice(0, this.used))
      this.port.postMessage(null)
    }
  }
  process(inputs) {
    if (this.done) return false
    const samples = inputs[0]?.[0]
    if (samples) {
      for (const value of samples) {
        this.buffer[this.used++] = value
        if (this.used === this.buffer.length) {
          this.port.postMessage(this.buffer, [this.buffer.buffer])
          this.buffer = new Float32Array(3200)
          this.used = 0
        }
      }
    }
    return true
  }
}
registerProcessor('speech-input', SpeechInput)
