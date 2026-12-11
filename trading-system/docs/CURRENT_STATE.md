# Текущее состояние

> **Важно.** Сессия передачи Claude Code выполнялась в облачном Linux-контейнере. Windows-хост пользователя с
> работающим стеком Docker, базами и Watchdog **не был доступен** (Remote Control не предоставил папки облачной
> сессии). Поэтому живые балансы, контейнеры и панель в этой сессии **не проверялись**. Ниже — последний
> подтверждённый в репозитории снимок и команды, которыми актуальные данные получаются на хосте.

## Код и проверки (проверено в сессии передачи)
- Ветка `claude/autonomous-trading-system-dwftys`, последний коммит этапа 37: `e2414d8`; локальная и удалённая
  ветки совпадали, незакоммиченных изменений не было.
- Тесты (Python 3.13, изолированный venv, отдельный `DATA_DIR`): офлайн **198 passed, 9 skipped**; сетевые
  `tests/test_network.py` с публичным OKX **5 passed**. Итого **203 passed, 4 skipped** (OKX Demo без ключей) —
  совпадает с эталоном этапа 37.
- `npm ci && npm run build` (strict TS + Vite) — успешно; предупреждение о размере чанка >500 kB.
- Механика резервного копирования PostgreSQL (`pg_dump` → `gzip -9` → `gzip -t` → импорт в отдельную БД одной
  транзакцией, как в `backup.sh`/`restore.sh`) проверена на временном кластере со схемой Alembic `0004`: ревизия,
  таблицы и контрольная запись совпали. SQLite-копия покрыта тестом
  `tests/test_fixed_lab.py::test_sqlite_backup_integrity_and_demo_endpoint_guard`.

## Последний подтверждённый снимок системы
Источник: `FIXED_TIME_EXECUTION_REPORT.md`, 12.12.2026 00:24:23 по Баку (UTC+4). Это история, не текущие данные.

| Группа | Значение |
|---|---|
| 23 лабораторных счёта (`fixed-lab-v1`) | 222,8775 из 230 USDT, резерв 1,10, P&L −7,1225, решающие 483/477 |
| A / B / C (`adaptive_paper_*`) | 9,90 / 9,90 / 9,90 USDT, по 0/1; у C открыт второй контракт |
| Все 26 лабораторных | 252,5775 из 260 USDT, P&L −7,4225 |
| 6 защищённых Fixed Time (выплаты 70–95 %) | по 10 USDT, ставок не было |
| 5 спотовых Experimental (PostgreSQL) | 10 / 10 / 10 / 10 / 9,96196081 USDT, running |
| VOID в 23 счетах | 217: 140 `legacy_unclassified`, 76 `no_tick_in_window`, 1 `process_gap` |
| Тени | 434 записи `fixed-shadow-v1`, 327 `fixed-adaptive-v2` |
| Калиброванных ключей | 0 |
| Контейнеры | 10 healthy, Watchdog код 0, время OKX синхронизировано |
| Live Trading | выключен |

Точность среди решающих исходов 23 счетов на снимке: 483/960 = 50,3 % при безубыточности 54,05 % (85 %).
Доходность: −7,4225 / 260 = −2,85 % капитала 26 лабораторных счетов.

## Модели
- `logistic`, `gradient` (LogisticRegression, GradientBoosting + температурная калибровка): ждут данных, допуск закрыт.
- v2-калибровка (9/3/3 дня, 120/40/40): 0 ключей; по оценке ёмкости — не ранее ~9–15 дней наблюдений.
- Исторические офлайн-сравнения (LR, GB, RF, LightGBM, XGBoost, CatBoost, ансамбль) не показали устойчивого
  преимущества над контролями (этапы 6, 18, 28, 33, 34).

## Как получить актуальное состояние на Windows-хосте
Проект Compose и env-файл — те, что указаны в задаче `ATS-Paper-Watchdog` (`-Project`, `-EnvFile`); список
проектов: `docker --context desktop-linux compose ls`. Только чтение:

```powershell
$dc = "docker --context desktop-linux compose -p <project> -f deployment/docker-compose.yml --env-file <env> --profile fixed-time"
iex "$dc ps"
Get-Content deployment/backups/watchdog/<project>.json
iex "$dc exec -T fixed-time python -c `"import sqlite3;d=sqlite3.connect('file:/app/data/fixed_time.sqlite3?mode=ro',uri=True);[print(r) for r in d.execute('select id,balance/1e6,stopped from lab_accounts order by id')];print(d.execute('select state,count(*) from lab_bets group by state').fetchall());print(d.execute('select payout,balance/1e6 from accounts').fetchall())`""
iex "$dc exec -T postgres psql -U ats -d ats -c `"select id,name,status,cash from virtual_accounts where kind='experimental' order by id`""
```
Сверка бухгалтерии: `balance = 10 USDT + Σpnl(closed) − Σstake(open)` (ставка списывается при входе, `queued` ещё не списан); капитал = `balance + Σstake(open)`.
