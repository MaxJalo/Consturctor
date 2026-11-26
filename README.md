# Orchestrator

Один закрытый репозиторий и одна постоянная ветка `main`. На каждую задачу создаётся временная ветка `task/короткое-имя`. В `main` попадает только pull request, после слияния GitHub удаляет ветку задачи.

Клиент Оркестратора лежит в этом репозитории. Бэкенд Конструктора сюда не входит: он уже запущен отдельно. Программа ходит к нему по `BACKEND_URL` (локально `http://127.0.0.1:7812`, шлюз `http://192.168.1.157:7812`). Секреты остаются в `desktop/.env` на компьютере пользователя, в git их нет.

## Что будет лежать в репозитории

| Каталог | Что это |
|---|---|
| `desktop-electron/` | Программа Оркестратор (Electron). Нужны `package.json` со скриптом `build` и, по желанию, `typecheck` и `test`. Версия в `package.json` совпадает с `VERSION` |
| `desktop/` | Python-часть на компьютере пользователя: агенты, sidecar, инструменты. Тесты в `desktop/tests`, зависимости в `desktop/requirements.txt` |
| `desktop/app/agent_list.py` | Клиент списка агентов `open_agent_list(base_url, token)`. Его вызывает обязательный сценарий |
| `scenario/` | Сценарий «открыть список агентов» и поддельная копия API Конструктора для него |
| `scripts/ci/` | Проверки CI, выкладка TEST и выпуск PROD |

Проверки сами подхватывают каталоги, когда они появляются. Секреты (`.env`) в git не хранятся.

## TEST и PROD

Слияние в `main` проходит три проверки и автоматически обновляет только стенд **TEST**. **PROD** при слиянии не меняется.

Если после слияния программа на TEST перестала работать, сотрудники остаются на предыдущем выпуске PROD. Новый PROD появляется только отдельным действием, когда нужный коммит уже успешно выложен на TEST:

1. Откройте Actions → **Deploy PROD** → Run workflow.
2. Ветка — `main`.
3. В поле подтверждения введите `PROD`.
4. Пустой SHA означает текущий `main`. Чужой или непроверенный коммит отклоняется, и PROD остаётся прежним.

Выпуск собирает десктоп заново из проверенного коммита и кладёт `OrchestratorDesktop.zip` в Release с меткой `prod-<VERSION>-<sha>`. `VERSION` обязан совпадать с версией в `desktop-electron/package.json`: меняйте оба файла вместе. Предыдущие выпуски PROD не удаляются, они лежат в Releases.

## Проверки перед слиянием

- `сборка десктопа` (Windows): компиляция Python-части, типы TypeScript в `desktop-electron` и `desktop/sdk-agent`, `npm run build`, архив `OrchestratorDesktop.zip`.
- `тесты десктопа` (Windows): тесты правил выпуска, `pytest` в `desktop/tests` (в том числе импорт каждого модуля `desktop/app`), `npm test` в `desktop-electron` (все `*.test.mjs`, включая ресурсы установщика).
- `сценарий: открыть список агентов` (Linux): десктоп получает список агентов у поддельной копии API Конструктора. Пока нет `desktop/`, проверяется только сам стенд.

Имена трёх заданий в `.github/workflows/ci.yml` менять нельзя: защита `main` ссылается на них дословно.

Старые ошибки TypeScript записаны по файлам в `scripts/ci/typecheck_baseline.json`. Сборка падает, если в файле ошибок стало больше. Стало меньше — уменьшите число в файле.

Локально те же проверки:

```
python scripts/ci/run_checks.py
```

## Защита main

В Settings → Branches → Add classic branch protection rule укажите `main` и сохраните четыре правила:

1. Require a pull request before merging, минимум одно одобрение, Dismiss stale pull request approvals when new commits are pushed.
2. Require status checks to pass before merging: `сборка десктопа`, `тесты десктопа`, `сценарий: открыть список агентов`.
3. Require branches to be up to date before merging.
4. Do not allow bypassing the above settings. Allow force pushes и Allow deletions не включайте.

Для закрытого репозитория пользователя на бесплатном тарифе GitHub не сохраняет это правило: нужен GitHub Pro, у организации — Team или Enterprise. Пока правило не сохранено, GitHub не запрещает прямой push в `main` и слияние без одобрения, поэтому порядок держится на договорённости из инструкций.
