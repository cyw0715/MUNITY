// Verify batching and final partial-frame delivery without opening an input device.
import assert from 'node:assert/strict'

let Processor
const frames = []
globalThis.AudioWorkletProcessor = class {
  port = { postMessage: (frame, transfer) => frames.push(structuredClone(frame, { transfer })) }
}
globalThis.registerProcessor = (name, ctor) => {
  assert.equal(name, 'speech-input')
  Processor = ctor
}
await import('../frontend/src/utils/speechProcessor.js')
const audio = Float32Array.from({ length: 128 * 53 }, (_, i) => Math.sin(i / 30))
const input = new Processor()
assert.equal(input.process([[]]), true)
for (let i = 0; i < audio.length; i += 128) {
  assert.equal(input.process([[audio.subarray(i, i + 128)]]), true)
}
assert.equal(frames.length, 2)
input.port.onmessage({ data: 'flush' })
assert.equal(frames.pop(), null)
assert.deepEqual(Float32Array.from(frames.flatMap(frame => [...frame])), audio)
assert.equal(input.process([[audio]]), false)
console.log('PASS speech input frames, flush and stop')
