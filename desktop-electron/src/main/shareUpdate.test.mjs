import assert from 'node:assert/strict'
import test from 'node:test'
import { parseShareCatalog, resolveShareFile, updateShareRoot } from './shareUpdate.ts'

test('catalog keeps version, installer and sha256', () => {
  const catalog = parseShareCatalog(
    JSON.stringify({
      version: '1.2.0',
      installer: '1.2.0/Orchestrator-Setup.exe',
      sha256: 'ab'.repeat(32),
      commit: 'abc'
    })
  )
  assert.deepEqual(catalog, {
    version: '1.2.0',
    installer: '1.2.0/Orchestrator-Setup.exe',
    sha256: 'ab'.repeat(32)
  })
})

test('catalog without a sha256 is ignored', () => {
  assert.equal(parseShareCatalog('{"version":"1.2.0","installer":"1.2.0/Orchestrator-Setup.exe"}'), null)
  assert.equal(parseShareCatalog('{'), null)
})

test('installer path cannot leave the share', () => {
  const root = '\\\\server\\share\\Update'
  assert.equal(resolveShareFile(root, '1.2.0/Orchestrator-Setup.exe'), `${root}\\1.2.0\\Orchestrator-Setup.exe`)
  assert.equal(resolveShareFile(root, '../other/Orchestrator-Setup.exe'), null)
  assert.equal(resolveShareFile(root, ''), null)
})

test('empty override keeps the Update share', () => {
  assert.match(updateShareRoot(''), /\\Update$/)
  assert.equal(updateShareRoot('D:\\updates'), 'D:\\updates')
})
