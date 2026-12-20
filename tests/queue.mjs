import assert from 'node:assert/strict'
import { capacity, resolveNames } from '../frontend/src/utils/queue.js'

assert.equal(capacity(300, 0, 0, false, 2), null)
assert.deepEqual(capacity(150, 60, 30, true, 1), { slots: 2, extra: 1, overflow: 0, short: 0 })
assert.deepEqual(capacity(149, 60, 30, true, 2), { slots: 1, extra: 0, overflow: 1, short: 1 })
assert.deepEqual(capacity(0, 60, 0, true, 2), { slots: 0, extra: 0, overflow: 2, short: 120 })
assert.deepEqual(capacity(60, 60, 60, false, 1), { slots: 1, extra: 0, overflow: 0, short: 0 })
assert.equal(capacity(12, 60, 15, true, 0).short, 3)
const options = [{terms:['zg','中国','chn']}, {terms:['a1','席位']}, {terms:['a12']}]
assert.deepEqual(resolveNames('CHN、A1，zg',options).result, [options[0],options[1],options[0]])
assert.ok(resolveNames('zg,a',options).error)
assert.ok(resolveNames('zg,unknown',options).error)
console.log('PASS queue capacity, partial time, ambiguous names and ordered batches')
