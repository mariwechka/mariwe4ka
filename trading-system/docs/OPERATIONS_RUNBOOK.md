# Эксплуатация: запуск, остановка, диагностика, резервное копирование, восстановление

Дополняет [DEPLOYMENT.md](DEPLOYMENT.md) (VPS, OKX Demo, перенос) и не заменяет его. Хост — Windows + Docker
Desktop с Linux-контейнерами; все команды из каталога `trading-system`. Имя проекта и env-файл — параметры
`-Project` / `-EnvFile` задачи `ATS-Paper-Watchdog` (в Планировщике) или `docker --context desktop-linux compose ls`.

Фактические значения (проверено 12.12.2026): проект `ats-stage20`, env `.env.stage25-local`, overrides этапов
26, 27, 31, 32, 33, 34 (полный список — `compose ls`). Без всех overrides `up` пересоздаст сервисы на других образах.

```powershell
Set-Location -LiteralPath 'D:\ChatGPT\мариша\mariwe4ka\trading-system'
$P = 'ats-stage20'; $E = '.env.stage25-local'
$O = 26,27,31,32,33,34 | % { '-f'; "deployment/.env.stage$_-override.yml" }
function dc { docker --context desktop-linux compose -p $P -f deployment/docker-compose.yml @O --env-file $E --profile fixed-time @args }
```
Контейнеры называются `ats-stage20-<сервис>-1`; для чтения достаточно `docker --context desktop-linux exec`.

## Watchdog без окон
Действие задачи `ATS-Paper-Watchdog` (с этапа 37.1): `C:\Windows\System32\conhost.exe --headless "C:\Users\ASUS\AppData\Local\Microsoft\WindowsApps\pwsh.exe" -NoProfile -NonInteractive -WindowStyle Hidden -File "<repo>\trading-system\deployment\watch-paper-windows.ps1" -Project ats-stage20 ...`.
Откат: `Register-ScheduledTask -TaskName ATS-Paper-Watchdog -Xml (Get-Content deployment/backups/watchdog/ATS-Paper-Watchdog.before-37.1.xml -Raw) -Force`.
Проверка: `Start-ScheduledTask ATS-Paper-Watchdog`, через ~10 с `Get-ScheduledTaskInfo ATS-Paper-Watchdog` (код 0) и свежий `deployment/backups/watchdog/ats-stage20.json`.

## Автобэкап PostgreSQL
Сервис `backup` (с этапа 37.1) ждёт `pg_isready`, делает дамп, затем спит 24 ч; при ошибке пишет `backup FAILED` и
повторяет через 5 мин. После правки `docker-compose.yml` пересоздавать только его: `dc up -d --no-deps backup`.

## Время Windows (нужны права администратора, выполняет пользователь)
Если `w32tm /query /status` показывает `Local CMOS Clock`: в PowerShell **от имени администратора**
`w32tm /config /manualpeerlist:"time.windows.com,0x9" /syncfromflags:manual /update`, затем
`Restart-Service w32time` и `w32tm /resync`. Торговлю останавливать не нужно.

## Абсолютные запреты
`dc down -v`, `docker volume rm`, удаление `deployment/backups/`, пересоздание БД, правка `lab_bets`/`wagers`/
`virtual_accounts`, перезагрузка ПК без разрешения пользователя, запуск второго экземпляра стека или
`fixed-time` (SQLite — один писатель; Watchdog держит lock-файл).

## Диагностика (только чтение)
| Что | Команда |
|---|---|
| Контейнеры (ожидается 10 healthy) | `dc ps` |
| Статус Watchdog | `Get-Content deployment/backups/watchdog/$P.json`; `Get-ScheduledTask ATS-Paper-Watchdog` |
| Время Windows | `w32tm /query /status` (источник не `Local CMOS Clock`) |
| API | `curl.exe -sk https://localhost:18443/api/health` |
| Логи | `dc logs --since 30m --tail 200 fixed-time` (аналогично `experimental`, `worker`, `backup`) |
| Диск | `Get-PSDrive C` (Watchdog предупреждает при < 2 GB) |
| Балансы | запросы из [CURRENT_STATE.md](CURRENT_STATE.md#как-получить-актуальное-состояние-на-windows-хосте) |
| Дубли процессов | `dc ps` + `docker --context desktop-linux ps --filter name=fixed-time` — ровно один |

Панель: https://localhost:18443/fixed-time (и `/experimental`), сертификат локального Caddy.

## Резервное копирование (перед любым изменением)
1. PostgreSQL: `dc exec -T backup /bin/sh /backup.sh` → `deployment/backups/ats-<UTC>.sql.gz` (проверяется `gzip -t`;
   ротация 14 дней). Ежесуточно делается автоматически сервисом `backup`.
2. SQLite Fixed Time: процесс `fixed-time` сам периодически пишет онлайн-копию с `integrity_check` в
   `deployment/backups/fixed-time-latest.sqlite3` (одна версия). Перед изменениями сохраните отдельную копию:
   `Copy-Item deployment/backups/fixed-time-latest.sqlite3 deployment/backups/fixed-time-<дата>.sqlite3`
   (время последней копии — поле `backup` в `GET /api/fixed-time/lab`).
3. Скопируйте `deployment/backups/` за пределы ПК (зашифрованно) — сейчас это не автоматизировано.

## Проверка восстановления в изоляции (не трогает рабочие данные)
- PostgreSQL: временный контейнер `docker run --rm --network none -e POSTGRES_PASSWORD=x postgres:16`, импорт
  `gunzip -c ats-….sql.gz | psql --single-transaction`, сверить `alembic_version` (=`0004`), `virtual_accounts`.
- SQLite: `python -c "import sqlite3;d=sqlite3.connect('copy.sqlite3');print(d.execute('pragma integrity_check').fetchone(), d.execute('select count(*) from lab_accounts').fetchone())"` на **копии** файла (ожидается `ok`, 26).

## Восстановление рабочей PostgreSQL
Только по решению пользователя: `bash deployment/restore.sh deployment/backups/ats-….sql.gz` (из WSL/Git Bash с
тем же Docker-контекстом). Скрипт импортирует в отдельную БД, затем переименовывает; предыдущая БД сохраняется как
`ats_previous_*`; Experimental возвращается в паузе Paper, разрешение Live очищается.

## Плановая остановка и запуск
```powershell
Disable-ScheduledTask -TaskName ATS-Paper-Watchdog   # иначе Watchdog поднимет контейнеры обратно
dc stop                                             # тома сохраняются; НЕ down -v
# ... обслуживание ...
dc start                                            # или: dc up -d --wait (пересоздаст изменённые сервисы)
Enable-ScheduledTask -TaskName ATS-Paper-Watchdog
```
Открытые Fixed Time контракты переживают рестарт, если тики возобновились до экспирации; иначе VOID с причиной.

## Обновление кода
`git pull` (ветка `claude/autonomous-trading-system-dwftys`) → тесты → бэкап (выше) →
`dc up -d --build --wait` → проверка `dc ps`, `/api/health`, балансов до/после (не должны измениться, кроме
обычных расчётов).

## Тесты в изоляции
```bash
DATA_DIR=$(mktemp -d) python -m pytest -q                    # 198 passed, 9 skipped
DATA_DIR=$(mktemp -d) RUN_NETWORK_TESTS=1 python -m pytest -q  # 203 passed, 4 skipped
```
Проверенный на этом ПК способ (12.12.2026, 203 passed / 4 skipped): экспорт закоммиченного кода
`git archive HEAD trading-system` во временную папку и запуск во временном контейнере без томов стека:
`docker --context desktop-linux run --rm -v "<папка>/trading-system:/src" -w /src -e HOME=/tmp -e DATA_DIR=/tmp/data -e RUN_NETWORK_TESTS=1 --entrypoint sh ats-stage34-prod -c "pip install -q --user pytest==9.1.1 pytest-asyncio==1.5.0 && mkdir -p /tmp/data && python -m pytest -q -p no:cacheprovider"`.
Прямой запуск на Windows не проверялся (`research.fixed_time` использует Linux-модуль `fcntl`); тестировать в контейнере.
В Docker — без томов рабочего стека: `dc build --build-arg DEV=1 api`, затем
`docker --context desktop-linux run --rm -e DATA_DIR=/tmp/t ats-backend:latest python -m pytest -q`.
Не запускайте тесты через `dc run`/`dc exec` в сервисах с томом `ats_data`.

## Этап 38: сервис `predictive`

- **Образы:** `ats-stage38-prod` для `api` и `predictive`, `ats-stage38-web` для `web`. `fixed-time` остаётся на `ats-stage34-prod`. Override: `deployment/.env.stage38-override.yml` (в gitignore), добавлять последним в `dc`.
- **Обновление только этих сервисов** (не трогает `fixed-time` и `worker`):
  `docker --context desktop-linux compose -p ats-stage20 -f deployment/docker-compose.yml <overrides 26..38> --env-file .env.stage25-local --profile fixed-time up -d --no-deps --no-build predictive api web`
- **Данные:** `/app/data/predictive.sqlite3` в томе `ats_data`. Читать только с `mode=ro`.
- **Healthcheck:** heartbeat не старше 180 с. Watchdog с `-FixedTime` ожидает сервисы `fixed-time` и `predictive`.
- **Повтор исследования:**
  1. Данные: `python -m research.predictive.data /data/stage38 180`.
  2. Исследование: `python -m research.predictive.research /data/stage38 /data/stage38-out`.
  3. Сводка: `python -m research.predictive.summarize /data/stage38-out`.
  
  Запускать в одноразовом контейнере с `--cpus 8`; исследование идёт около 30 мин. Папка `data/` в gitignore.
- **Модель** — `research/predictive/model.json`, только JSON. Её смена — новый коммит и пересборка образа. Сервис сам модель не заменяет.

## Этап 39: предиктивные треки, стакан, снимки SQLite
- Состояние: `docker exec ats-stage20-api-1 python -c "from research.predictive.report import summary; s=summary('/app/data'); print(s['shadow'], s['adaptive'], s['meta'])"`.
- Стакан: `micro.sqlite3`, лимит 4 ГБ (`MICRO_MAX_MB`), при превышении запись паузится, heartbeat продолжается.
- Снимки SQLite: раз в сутки сервисом `predictive` в `deployment/backups/sqlite/` (predictive ×14, fixed_time ×7,
  micro ×2). Восстановление: остановить нужный сервис, скопировать снимок поверх файла в томе `ats_data`
  (`docker cp`), удалить `-wal`/`-shm`, запустить сервис.
- Тяжёлые расчёты (Monte Carlo, E2): одноразовые контейнеры, суммарно `--cpus` ≤ 6 и `--memory` с запасом (VM 8 ГБ),
  не параллельно с тестами — иначе autoheal перезапускает торговые сервисы.
- Пересчёт: `python -m research.predictive.growth_study OUT.json` (≈35–55 мин), `python -m research.predictive.meta DATA OUT.json [BUNDLE]` (≈27 мин), `python -m research.predictive.latency micro.sqlite3`.

## Этап 40: диспетчер исследований, тень лаборатории, время
- Любая тяжёлая задача (Monte Carlo, обучение, полный pytest): `pwsh deployment/research-job.ps1 -Name X -Cpus 4 -Memory 3g -Mounts "<data>:/data" -Command "python -m research.predictive.growth40 /data/stage40-growth.jsonl"`.
  Одна задача одновременно, ≤ 6 CPU, пауза при нездоровом торговом контейнере. Журнал: `%LOCALAPPDATA%\ATS\research-jobs.log`.
  Повторный запуск той же команды продолжает задачу с контрольной точки.
- Перевод счёта лаборатории в тень: `research.fixed_lab.move_to_shadow(db, ids, reason, now_ms)`; счёт получает `stopped=2`
  только без открытых и ожидающих ставок. Вернуть в Paper: `UPDATE lab_accounts SET stopped=0 WHERE id=?` — только по
  решению владельца.
- Время: `w32tm /query /status`; исправление опроса — `deployment/fix-time-sync.ps1` (запрос администратора).
## Этап 41: исследовательский образ и модули
- Образ только для исследований: `docker build -f deployment/Dockerfile.research41 -t ats-stage41-research .`
  (production-образ + PyTorch CPU + Chronos). Торговые сервисы его не используют. Веса Chronos-Bolt-small (Apache-2.0,
  191 МБ) лежат в `data/hf/chronos-bolt-small` (вне Git).
- Модели этапа 41 (с контрольными точками на каждую модель в каждом фолде; повторный запуск продолжает):
  `pwsh deployment/research-job.ps1 -Name ai41-dev -Image ats-stage41-research -Cpus 4 -Memory 5g -Mounts "<data>:/data" -Command "env THREADS=4 OMP_NUM_THREADS=4 python -m research.predictive.ai41 /data/stage38 /data/stage41-dev 0-10 m1+m2 /data/hf/chronos-bolt-small"`.
  Список моделей — через `+`: диспетчер режет команду по пробелам и запятым.
- Сводка: `python -m research.predictive.summ41 FOLD_DIR OUT.json dev|replication [DEV.json]`;
  итог для панели: `research.predictive.report41` → `research/predictive/stage41_summary.json`.
- VOID против истории сделок OKX: `python -m research.predictive.void41 FIXED_COPY OUT.json HOURS` (сеть, ≈ 0,1 с на окно).
- Качество исполнения: `research.predictive.x41`; устаревшие строки стакана: `research.predictive.stale41`;
  матрица 10→100: `research.predictive.sens41` (через диспетчер).
- Диспетчер с 12.12.2026: пауза при нагрузке > 8 (было 10), продолжение при < 5. Исследования — не больше 4 CPU:
  на 6 CPU autoheal перезапустил `fixed-time` (12.12 17:08 UTC).
- Event Contracts: сборщик `ats-research-ec41` (`python -m research.predictive.ec41 collect /data/stage41-events.sqlite3`,
  `--restart unless-stopped`, 0,25 CPU). Повтор сравнения: снимок базы (sqlite backup) → `ecsim41 prefetch SNAPSHOT TICKS.json`
  (сеть, лёгкий контейнер) → `pipeline41 /data` через диспетчер (без сети; готовые шаги пропускаются, для пересчёта
  удалить `data/stage41-ec.json`).

## Этап 42: Event Contracts Intelligence

- Постоянные контейнеры (все `--restart unless-stopped`, образы `ats-stage41-prod` / `ats-stage41-research`, код из репозитория `:ro`):
  - `ats-research-ec42ws`: `python -m research.predictive.ec42ws /data/stage42-ws.sqlite3` (0,25 CPU);
  - `ats-research-ec42agent`: `python -m research.predictive.ec42agent /data/stage42-ws.sqlite3 /data/stage41-events.sqlite3
    /data/stage42-index.sqlite3 /data/stage42-shadow.sqlite3 /app/data/stage42_ec_status.json /data` (0,5 CPU, том
    `ats-stage20_ats_data` смонтирован в `/app/data` для панели);
  - `ats-diag42`: `python -m research.predictive.diag42 /out /data/stage42-ws.sqlite3` (0,1 CPU, `--group-add 0`,
    сокет Docker `:ro`, вывод `data/diagnostics`).
- Загрузка посекундного индекса: `python -m research.predictive.ec42idx /data/stage42-index.sqlite3 START_MS now SYMBOL` (сеть).
- Исследование: `pwsh deployment/research-job.ps1 -Name ec42-explore -Image ats-stage41-research -Cpus 2 -Memory 3g
  -Mounts "<data>:/data" -Command "env PYTHONWARNINGS=ignore python -m research.predictive.ec42 /data/stage41-events.sqlite3
  /data/stage42-index.sqlite3 /data/stage42-ws.sqlite3 /data/stage42-explore.json"` (без сети, ~2 мин).
- Тесты через диспетчер: `-Kind test -Image ats38-testbase` без `HOME=/tmp` (pytest установлен в домашнюю папку пользователя образа).

## Этап 43: Intelligent Entry

- Постоянный контейнер `ats-research-ec43agent` (образ `ats-stage41-research`, 0,5 CPU, 768 МБ, `--restart unless-stopped`,
  код из репозитория `:ro`): `python -m research.predictive.ec43agent /data/stage42-ws.sqlite3 /data/stage41-events.sqlite3
  /data/stage42-index.sqlite3 /data/stage43-shadow.sqlite3 /app/data /data`; том `ats-stage20_ats_data` в `/app/data`
  (читает `micro.sqlite3`, `predictive.sqlite3`, пишет `stage43_status.json` для панели). Только чтение рабочих баз.
- Агент сам: 16.12 после 01:00 UTC замораживает RV1/MS1/MS2 (`data/stage43-models.json`, хеш внутри), с 19.12 ждёт
  ≥ 1 500 контрактов и ≥ 200 сделок механизма входа и один раз пишет `data/stage43-confirm.json` и `stage43_summary.json`
  в том панели. Если к 19.01.2027 сделок меньше 200 — статус INSUFFICIENT (это тоже результат).
- Исследование вручную: `pwsh deployment/research-job.ps1 -Name ec43expl -Image ats-stage41-research -Cpus 2 -Memory 3g
  -Mounts @("<data>:/data","ats-stage20_ats_data:/vol") -Command @("python","-m","research.predictive.ec43",
  "/data/stage41-events.sqlite3","/data/stage42-index.sqlite3","/data/stage42-ws.sqlite3","/vol/micro.sqlite3",
  "/data/stage43-explore.json")` (без сети, ≈1–3 мин). `-Mounts` передавать массивом из PowerShell, не строкой через `-File`.
- Образы панели этапа 43: `ats-stage43-prod` (api), `ats-stage43-web` (web), override `deployment/.env.stage43-override.yml`.

## Этап 44: живые базы исследований в томе, Position Management

- **С 13.12.2026 живые SQLite исследовательских агентов лежат в томе Docker `ats-research-data`**, а не в `data/` на D:.
  Сюда входят `stage41-events`, `stage42-ws`, `stage42-index`, `stage42-shadow`, `stage43-shadow`, `stage44-shadow`,
  JSON агентов и `diagnostics/`. Причина: D: — жёсткий диск, и блокировки SQLite через файловый обмен Docker с Windows
  (9p) на нём зависали (KNOWN_ISSUES 55). Перенос выполнен скриптом `deployment/move-research-data-to-volume.sh`.
  Файлы этих баз в `data/` на D: — замороженные копии на 13.12 09:41 UTC, см. `data/LIVE_DATA_IN_VOLUME.txt`.
  Старые контейнеры сохранены как `*-oldD` (остановлены), чтобы можно было откатить перенос.
- Контейнеры `ats-research-ec41`, `-ec42ws`, `-ec42agent`, `-ec43agent` и `ats-diag42` монтируют том в `/data`.
  `ats-diag42` пишет в `diagnostics` через `volume-subpath`. Код по-прежнему берётся из репозитория (`/src:ro`).
- **Исследования не читают живые базы.** Сначала нужен снимок через SQLite backup внутри Docker, например в том
  `ats-snap44` (`docker run --user 0 -v ats-research-data:/live:ro -v ats-snap44:/snap ... src.backup(dst)`). Затем
  исследование запускается на снимке: `research-job.ps1 -Mounts @("ats-snap44:/data","ats-stage20_ats_data:/vol")`.
  Иначе диспетчер может приостановить задачу с удерживаемой блокировкой чтения, и сборщики не смогут записывать данные.
- Нагрузка (load average) теперь заметно выше, потому что весь диск Docker на HDD и процессы ждут ввода-вывода. Если
  нагрузка выше 6, диспетчер не стартует, а выше 8 — ставит задачу на паузу. Задачу запускать повторно, обходить
  диспетчер нельзя.
- Менеджер позиций ec44 (`research/predictive/ec44agent.py`) работает внутри цикла агента ec43, отдельного контейнера
  нет. Он пишет `stage44-shadow.sqlite3` в том `ats-research-data` и `stage44_status.json` в том панели. С 19.12 он один
  раз выполняет подтверждающую проверку `ec44-v1` (`stage44-confirm.json`, `stage44_summary.json`).
- Исследование: `python -m research.predictive.ec44 EVENTS INDEX WS MICRO OUT_JSON [MODELS_JSON]` (только на снимке).

## Этап 45: мониторинг, ресурсы, копии

- **health45** — поток в `ats-diag42`. Пересоздание (только если контейнер потерян):
  `docker run -d --name ats-diag42 --restart unless-stopped --cpus 0.25 --memory 256m --group-add 0
  -v /var/run/docker.sock:/var/run/docker.sock:ro -v "<repo>:/src:ro" -w /src --entrypoint python
  -v ats-research-data:/data:ro --mount "type=volume,src=ats-research-data,dst=/out,volume-subpath=diagnostics"
  -v ats-stage20_ats_data:/app/data -e HEALTH45_PANEL=/app/data -e PYTHONDONTWRITEBYTECODE=1
  ats-stage41-prod -m research.predictive.diag42 /out /data/stage42-ws.sqlite3`.
- Пороги (`health45.TH`): D: < 100 ГБ — предупреждение; < 50 ГБ — критично, диспетчер не запускает исследования;
  молчание данных > 120 с; `io full avg300` > 40 %; копия лаборатории > 2,5 ч; дамп Postgres > 30 ч; D: busy > 90 % —
  информация. Автоматически действует только диспетчер (откладывает или приостанавливает исследования). Торговля и
  сборщики монитором не останавливаются, автоудаления нет.
- **Диспетчер** `research-job.ps1`: `-Cpus` от 0,25 до 4; коды выхода 3 (замок занят), 4 (отложено: нагрузка > 6,
  нездоровые торговые контейнеры или D: < 50 ГБ); состояние в `deployment/backups/watchdog/research-job.json`.
- **Watchdog** пишет `deployment/backups/watchdog/host-metrics.json` (диски, RAM, место) каждые 3 мин.
- **ATS-Research-Autorun** (Планировщик, раз в час): `pwsh deployment/research-autorun.ps1 [-DryRun]`; состояние в
  `research-autorun.json`. E3/E4: загрузка 16 суток свечей OKX (0,5 CPU, сеть), затем
  `research.predictive.e34run` через диспетчер (2 CPU, без сети); результат `ats-research-data:/e34-result.json`.
  Повтор поверх `trained` запрещён. Отключить: `Disable-ScheduledTask ATS-Research-Autorun`.
- **Копии.** Лаборатория — раз в час (`FIXED_LAB_BACKUP`, проверка целостности до копирования). Postgres — `pg_dump`
  раз в сутки, ротация 14 дней (`backup.sh`). Прогнозный сервис — `snapshot_loop`. Проверка восстановления лаборатории
  (через диспетчер, 0,5 CPU): скопировать `fixed-time-latest.sqlite3` во временную папку, `PRAGMA integrity_check`,
  сверить число счетов и ставок.
- **Политика ротации (предложение, не применена):** хранить снимки прогнозного сервиса за 14 суток + по одному на
  неделю 8 недель; `data/` до переноса и `*-oldD` — до 19.01.2027 (конец проверок ec43/44), затем удалить с
  разрешения владельца. Удаление — только вручную, по разрешению.
- **fixed-time:** перезапускать только при 0 ставок в очереди (`lab_bets.state='queued'`): перезапуск отменяет
  очередь с `process_restart`.
- **Тесты через диспетчер:** `-Kind test -Image ats38-testbase -Cpus 2 -Memory 3g -Command
  python,-m,pytest,-q,-p,no:cacheprovider,-W,ignore,tests`.


## Этап 46 — диагностика качества данных и точечное развёртывание

- E3/E4. Монитор показывает зарегистрированные секунды и секунды с фактическим стаканом за 15 мин, 1 ч, 6 ч и 24 ч.
  Для последних секунд оставляется 15-секундный запас на запись. Накопительный показатель берётся из исходного
  readiness E3/E4. Допуск к обучению определяется прежним протоколом. Пропуски в истории остаются видимыми.
- Predictive. Часовой счётчик ожидает оценки по трекам с начала текущего процесса. Отсутствие решения и HOLD
  считаются отдельно. Свежая ошибка получения свечей может временно остановить запись всех треков.
- Функциональные проверки исследовательских сервисов читают SQLite с mode=ro, отметки сессии WS и файлы
  состояния агентов. Текущее состояние публикует ats-diag42. Краткая задержка записей выдаёт предупреждение,
  торговые процессы по нему не перезапускаются. Пример ручной проверки:
  `docker --context desktop-linux exec -w /src ats-diag42 python -B -m research.predictive.health46 ats-research-ec42ws`.
- При штатном пересоздании конкретного исследовательского контейнера к его существующей команде можно добавить
  `--health-cmd "python -B -m research.predictive.health46 <имя-контейнера>" --health-interval 60s --health-timeout 15s --health-retries 4 --health-start-period 5m`.
  Исходные монтирования, образ и рабочая папка /src сохраняются. У контейнеров исследовательских агентов нет метки
  Autoheal. Для ec43 результат содержит также проверку свежести ec44. Для ec42 WS проверяется heartbeat сессии.
- Windows. Действующая задача Watchdog сохраняет свежий windows-diagnostics.json и дневной windows-samples-YYYY-MM-DD.jsonl
  в deployment/backups/watchdog на D:. Сохраняются события питания, WHEA, BugCheck, Windows Update, ошибки дисков и драйверов,
  загрузка, RAM и статусы Docker. Значения ACPI показываются при доступных датчиках. Это периодические снимки с шагом Watchdog.
- Сборочные варианты этих изменений для Predictive и microstructure используют их текущие базовые образы:
  `docker --context desktop-linux build --network none -f deployment/Dockerfile.stage46-data --build-arg BASE_IMAGE=ats-stage41-prod --build-arg VCS_REF=<commit> -t ats-stage46-predictive .`
  и аналогично `BASE_IMAGE=ats-stage40-prod` с тегом `ats-stage46-micro`.
  Web собирается с `deployment/Dockerfile.web` и меткой `VCS_REF` в тег `ats-stage46-web`.
- Добавлять `-f deployment/compose.stage46.yml` последним после действующих override. Запускать `up -d --no-deps --no-build`
  отдельно для нужного сервиса. Перед заменой Predictive проверить отсутствие записей queued/open в predictive.sqlite3
  через SQLite mode=ro. Откат сервиса выполняется той же командой с исходным списком override без stage46.
  Версию сопоставлять по полному ID образа, Git-метке и времени сборки в панели.
- Проверка копий через диспетчер использует read-only монтирование папки проекта и отдельный временный контейнер.
  PostgreSQL восстанавливается в собственный каталог контейнера без сети и без рабочих томов.
  SQLite проверяется командой `python -B /src/deployment/verify-stage46-sqlite.py` внутри диспетчера.
  Диск D: остаётся общей точкой отказа для копий и живых данных.


## Автономный режим после этапа 46

- Docker Desktop запускается при входе в Windows. Все 17 рабочих контейнеров имеют политику `unless-stopped`.
  `ATS-Paper-Watchdog` работает каждые 3 минуты, `ATS-Research-Autorun` — каждый час. Обе задачи запускают
  PowerShell с диска D: независимо от Claude Code. Им нужен вход пользователя в Windows. Во сне и до входа
  после перезагрузки сбор может стоять. На питании от сети автоматический сон по таймеру сейчас выключен.
- Watchdog проверяет 12 сервисов Compose и пять постоянных исследовательских контейнеров по точным именам.
  При состоянии `exited` он может запустить существующий исследовательский контейнер после сверки тома
  `ats-research-data`. Работающие, остановленные резервные `*-oldD` и контейнеры с неподходящим томом в
  этот автоматический запуск не входят. Проверки зависаний и давности результатов публикуются монитором.
- Результаты работы записываются в `deployment/backups/watchdog/autonomous`. Файл `status.json` содержит
  свежий статус, `critical-incidents.jsonl` сохраняет новые критические предупреждения. Папка `daily` получает
  один снимок в день по Баку с виртуальным P&L лаборатории, теневыми решениями и инфраструктурой. Интервал
  и полнота фактического 24-часового окна указаны в отчёте. Базовые дневные отчёты Experimental Spot
  по-прежнему формирует его собственный сервис, их можно открыть в панели Experimental.
- В `results` копируются готовый файл заморозки ec43, завершённые подтверждения ec42/ec43/ec44 и результат
  E3/E4 со статусом `trained`. Копируются исходные документы после записи агентом, без повторной проверки
  рынка или повторного обучения. Архив не требует запущенного Claude Code.
- Заморозка ec43 возможна с 16.12.2026 05:00 по Баку после прохождения прежней проверки нагрузки.
  Подтверждения ec42/ec43/ec44 и обучение E3/E4 используют зарегистрированные окна и условия.
  Отчёт для подготовки этапа 47 формируется после публикации трёх подтверждающих артефактов.

Ежедневная оценка готовности записывается после 18:00 по Баку в автономный архив `readiness`. Обзоры
18 и 21 декабря, порядок досрочного запроса решения владельца и условия использования выборок приведены
в [плане автономного исследования](research/AUTONOMOUS_RESEARCH_PLAN.md).

## Этап 46.1 — виртуальный эксперимент 10 AZN

- Watchdog запускает наблюдение каждые 3 минуты в существующем ats-diag42. Исходные данные читаются в режиме
  mode=ro или из опубликованных JSON. Журнал SQLite и снимок состояния лежат в существующем томе Docker на D:.
- Старт принимает только одну запись, повторный запуск сохраняет исходное окно и баланс. Допуск к виртуальной
  ставке закрыт фиксированным лимитом R1 при 10 AZN. После 72 часов новых наблюдений нет.
- Архив на D: deployment/backups/watchdog/autonomous/experiment-46.1. Отчёты 1/3/6/12/24/48/72 ч сохраняются
  один раз. Разделы 24/48/72 ч дописываются в [отчёт эксперимента](research/stage46_1/STAGE46_1_10AZN_EXPERIMENT.md).
- Панель читает статус через существующий авторизованный маршрут health. Для образа web после compose.stage46.yml
  используется compose.stage46_1.yml. Точечный откат web выполняется через исходный список override этапа 46.