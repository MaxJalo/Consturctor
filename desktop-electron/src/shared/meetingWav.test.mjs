import assert from 'node:assert/strict'
import test from 'node:test'
import { floatToInt16, meetingWavFileName, safeMeetingSubject, wavHeader } from './meetingWav.ts'

test('meeting file name keeps a readable subject and a local stamp', () => {
  const when = new Date(2026, 10, 5, 18, 9, 0)
  assert.equal(meetingWavFileName('Планёрка: KPI/факт', when), '2026-11-05_18-09 Планёрка KPI факт.wav')
  assert.equal(safeMeetingSubject('   '), 'Совещание')
})

test('wav header describes mono 16-bit PCM', () => {
  const header = wavHeader(32000, 48000)
  assert.equal(header.length, 44)
  assert.equal(ascii(header, 0, 4), 'RIFF')
  assert.equal(ascii(header, 8, 4), 'WAVE')
  assert.equal(ascii(header, 12, 4), 'fmt ')
  assert.equal(ascii(header, 36, 4), 'data')
  const view = new DataView(header.buffer, header.byteOffset, header.byteLength)
  assert.equal(view.getUint32(4, true), 36 + 32000)
  assert.equal(view.getUint16(20, true), 1)
  assert.equal(view.getUint16(22, true), 1)
  assert.equal(view.getUint32(24, true), 48000)
  assert.equal(view.getUint16(34, true), 16)
  assert.equal(view.getUint32(40, true), 32000)
})

test('float samples become little-endian int16', () => {
  const pcm = floatToInt16(Float32Array.of(-1, 0, 1))
  const view = new DataView(pcm.buffer, pcm.byteOffset, pcm.byteLength)
  assert.equal(view.getInt16(0, true), -32768)
  assert.equal(view.getInt16(2, true), 0)
  assert.equal(view.getInt16(4, true), 32767)
})

function ascii(bytes, offset, length) {
  return String.fromCharCode(...bytes.slice(offset, offset + length))
}
