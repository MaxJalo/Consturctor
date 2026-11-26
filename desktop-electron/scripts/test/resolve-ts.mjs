// Тесты запускают исходники .ts напрямую (node --experimental-strip-types).
// Vite находит './module' без расширения, Node — нет: подставляем .ts.
import { register } from 'node:module'

register(
  'data:text/javascript,' +
    encodeURIComponent(`
      export async function resolve(specifier, context, next) {
        try {
          return await next(specifier, context)
        } catch (error) {
          const relative = specifier.startsWith('./') || specifier.startsWith('../')
          if (error?.code !== 'ERR_MODULE_NOT_FOUND' || !relative || /\\.[cm]?[jt]sx?$/.test(specifier)) {
            throw error
          }
          for (const suffix of ['.ts', '/index.ts']) {
            try {
              return await next(specifier + suffix, context)
            } catch {}
          }
          throw error
        }
      }
    `),
  import.meta.url
)
