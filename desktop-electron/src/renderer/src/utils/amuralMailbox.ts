/** Ящик одного сотрудника. В коде только шифр, расшифровку передают в чтение почты. */

export type MailSecretDecoder = (blob: string) => string

export type MailActor = {
  fio: string
  nameMail: string
  password: string
}

const MAIL_KEY = 'orch-amural-mail-v1'
const AMUR_LOGIN_BLOB = 'CBYjHFgTDxpfBQNDQxMc'
const AMUR_PASSWORD_BLOB = 'Ph0TB10OHUQ='

export function decodeAmuralMail(blob: string): string {
  const binary = atob(blob)
  const key = new TextEncoder().encode(MAIL_KEY)
  const plain = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    plain[i] = binary.charCodeAt(i) ^ key[i % key.length]
  }
  return new TextDecoder().decode(plain)
}

export function isAmuralFio(fio: string): boolean {
  const fold = fio
    .trim()
    .toLocaleLowerCase('ru')
    .replace(/ё/g, 'е')
    .replace(/\s+/g, ' ')
    .replace(/\s*\.\s*/g, '.')
  return fold === 'амураль и.б.' || fold === 'амураль игорь борисович'
}

/** Логин и пароль ящика. Для Амураля их даёт переданный дешифратор, для остальных — сеанс. */
export function personalMailbox(
  actor: MailActor,
  decode: MailSecretDecoder
): { login: string; password: string } | null {
  if (isAmuralFio(actor.fio)) {
    const login = decode(AMUR_LOGIN_BLOB).trim().toLowerCase()
    const password = decode(AMUR_PASSWORD_BLOB)
    if (!login || !password) return null
    return { login, password }
  }
  const login = actor.nameMail.trim().toLowerCase()
  if (!login || !actor.password) return null
  return { login, password: actor.password }
}
