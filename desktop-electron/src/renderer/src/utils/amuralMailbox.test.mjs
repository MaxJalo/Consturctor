import assert from 'node:assert/strict'
import test from 'node:test'
import { decodeAmuralMail, isAmuralFio, personalMailbox } from './amuralMailbox.ts'

const KEY = 'orch-amural-mail-v1'

function encode(text) {
  const data = new TextEncoder().encode(text)
  const key = new TextEncoder().encode(KEY)
  let binary = ''
  for (let i = 0; i < data.length; i += 1) {
    binary += String.fromCharCode(data[i] ^ key[i % key.length])
  }
  return btoa(binary)
}

test('шифр почты раскрывается тем же ключом', () => {
  assert.equal(decodeAmuralMail(encode('ping')), 'ping')
  assert.equal(decodeAmuralMail(encode('ящик')), 'ящик')
})

test('ящик Амураля берётся только из дешифратора', () => {
  const decode = (blob) => (blob.startsWith('CBY') ? 'box@example.com' : 'mail-secret')
  const box = personalMailbox(
    { fio: 'Амураль И. Б.', nameMail: 'other', password: 'session-password' },
    decode
  )
  assert.deepEqual(box, { login: 'box@example.com', password: 'mail-secret' })
  assert.equal(isAmuralFio('Амураль Игорь Борисович'), true)
})

test('другой сотрудник остаётся на пароле сеанса', () => {
  const decode = () => {
    throw new Error('дешифратор не нужен')
  }
  const box = personalMailbox(
    { fio: 'Ильченко Е.А.', nameMail: 'Other.User', password: 'session-password' },
    decode
  )
  assert.deepEqual(box, { login: 'other.user', password: 'session-password' })
  assert.equal(
    personalMailbox({ fio: 'Ильченко Е.А.', nameMail: '', password: 'session-password' }, decode),
    null
  )
})
