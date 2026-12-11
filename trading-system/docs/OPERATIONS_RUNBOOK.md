# Эксплуатация: запуск, остановка, диагностика, резервное копирование, восстановление

Дополняет [DEPLOYMENT.md](DEPLOYMENT.md) (VPS, OKX Demo, перенос) и не заменяет его. Хост — Windows + Docker
Desktop с Linux-контейнерами; все команды из каталога `trading-system`. Имя проекта и env-файл — параметры
`-Project` / `-EnvFile` задачи `ATS-Paper-Watchdog` (в Планировщике) или `docker --context desktop-linux compose ls`.

```powershell
$P = '<project>'; $E = '<путь к env>'
function dc { docker --context desktop-linux compose -p $P -f deployment/docker-compose.yml --env-file $E --profile fixed-time @args }
```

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
В Docker — без томов рабочего стека: `dc build --build-arg DEV=1 api`, затем
`docker --context desktop-linux run --rm -e DATA_DIR=/tmp/t ats-backend:latest python -m pytest -q`.
Не запускайте тесты через `dc run`/`dc exec` в сервисах с томом `ats_data`.
