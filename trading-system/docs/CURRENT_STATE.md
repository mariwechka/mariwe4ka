# Текущее состояние

Проверено на Windows-хосте в сессии Claude Code 12.12.2026, снимок **11:32:36 по Баку** (07:32:36 UTC).
Рабочие базы только читались; единственное изменяющее действие — штатный бэкап `backup.sh`. Это снимок, а не
гарантия: актуальные значения — командами внизу.

## Код и Git
- Локальная копия: `C:\Users\ASUS\Documents\ChatGPT\мариша\mariwe4ka` (код в `trading-system/`).
- Ветка `claude/autonomous-trading-system-dwftys`. Последний коммит этапа 37 — `e2414d8`; поверх него документация
  передачи `773b020` (облачная сессия) и коммит живой проверки (эта сессия).
- **Незакоммиченная работа Codex по этапу 38** (ход Codex от 00:30 12.12 завершился ошибкой): изменены
  `research/fixed_lab.py`, `fixed_lab_ops.py`, `fixed_time.py`; новые `research/fixed_edge*.py`; артефакты в
  `deployment/backups/stage38/`. Не запущена (контейнер `fixed-time` работает на образе `ats-stage34-prod`,
  таблицы `edge_signals` в рабочей SQLite нет), не протестирована, не закоммичена. Не удалять и не коммитить без
  задания на этап 38.

## Инфраструктура
| Проверка | Результат |
|---|---|
| Compose-проект | `ats-stage20`, env `.env.stage25-local`, overrides `deployment/.env.stage{26,27,31,32,33,34}-override.yml` |
| Контейнеры | 10/10 healthy: postgres, redis, api, worker, research, experimental, fixed-time, web, backup, autoheal |
| Дубли | по одному процессу `research.fixed_time`, `paper_trading.experimental`, `backend.main worker/api/research`; один compose-проект |
| API | `https://localhost:18443/api/health` → 200, все компоненты `ok` |
| Панель | `https://localhost:18443/fixed-time` → 200 |
| PostgreSQL / Redis | Alembic `0004` / `PONG` |
| Поток OKX | `connected`, свежий heartbeat, свежая последняя свеча |
| Время | Docker и Windows расходятся на ~34 мс; часы процесса vs OKX — `synchronized`, offset ≈1,0 с (неопределённость 0,2 с) |
| Время Windows | ⚠️ источник `Local CMOS Clock` — нет синхронизации с NTP (Watchdog: `windows_time_source`) |
| Watchdog | задача `ATS-Paper-Watchdog` активна, каждые 3 мин, код 0; последние проблемы: `backup_last_attempt_failed`, `windows_time_source`, `windows_okx_time_unverified` |
| Перерыв | ПК был выключен ≈01:48–11:22 по Баку; стек поднят Watchdog автоматически в 11:22 |
| Live Trading | `LIVE_TRADING_ALLOWED=false` в контейнере `api`; основной worker — `paper`, на паузе |
| Диск C: | свободно ≈62,7 ГБ |

## Резервные копии
- Автобэкап PostgreSQL при старте 11:22 **упал** (postgres ещё не принимал соединения); следующая автопопытка —
  через 24 ч. В этой сессии сделан штатный бэкап: `deployment/backups/ats-20261212T073225Z.sql.gz` (820 КБ).
- Восстановление проверено в изолированном контейнере `postgres:16-alpine --network none`: импорт одной транзакцией
  ✅, Alembic `0004`, 9 виртуальных счетов, сумма Experimental 50,0728 USDT — совпадает с рабочей БД.
- SQLite `deployment/backups/fixed-time-latest.sqlite3` (11:23): `integrity_check = ok`, 26 счетов, сверка
  бухгалтерии без расхождений (проверено на копии в контейнере без сети).

## Счета (снимок 11:32:36)
Сверка `balance = 10 + Σpnl(closed) − Σstake(open)` — **0 расхождений по всем 26 лабораторным счетам**.
Капитал = баланс + открытые ставки.

| Группа | Капитал | P&L | Выигр./проигр. | Точность | FLAT/VOID | Открыто | Остановлено |
|---|---|---|---|---|---|---|---|
| 23 исходных (`fixed-lab-v1`) | 217,8950 из 230 | −12,1050 | 643 / 654 | 49,58 % | 393 | 12 | 3 (`adaptive_25c`, `momentum`, `random_control`) |
| A / B / C | 9,11 / 9,61 / 8,51 (27,23 из 30) | −0,89 / −0,39 / −1,49 (−2,77) | 18 / 43 | 29,5 % | 25 | 3 | 0 |
| Все 26 | **245,1250 из 260** | **−14,8750 (−5,72 %)** | 661 / 697 | 48,7 % | 418 | 15 | 3 |
| 6 защищённых Fixed Time (70–95 %) | по 10,00 | 0 | ставок нет | — | — | 0 | — |
| 5 спотовых Experimental (PostgreSQL) | 10 / 10 / 10 / 10 / 10,07279214 | — | — | — | — | — | все `running` |

Безубыточность при 85 % — 54,05 % решающих исходов. Завершённых контрактов 1776, пропущенных (не вошли) 579.
Причины VOID: `no_tick_in_window` 240, `process_gap` 16, `websocket_gap` 4, `trade_freshness_gap` 3 (+ старые без причины).
По сравнению со снимком этапа 37 (00:24): 26 счетов 252,5775 → 245,1250; A/B/C 9,90 → 9,11/9,61/8,51.

## Модели и калибровка
- `logistic`, `gradient`: 0 ставок, `lab_model_status`: active 0, ready 0 — допуск закрыт.
- Калибровка v2 (`lab_adaptive_calibration`): `eligible = 0` — **калиброванных ключей 0**.
- Прогнозы `forecasts` 135 910, `lab_forecasts` 51 986, сканы `lab_scans` 4726.

## Тесты (в этой сессии)
Чистый экспорт `git archive HEAD` во временный контейнер `ats-stage34-prod` (Python 3.12), `DATA_DIR=/tmp/data`,
`RUN_NETWORK_TESTS=1`: **203 passed, 4 skipped** (OKX Demo без ключей), 151 с. `npm ci && npm run build` (Node 26) ✅,
предупреждение о чанке 554 кБ.

## Как получить актуальное состояние (только чтение)
```powershell
$dc = 'desktop-linux'
docker --context $dc ps --format "table {{.Names}}\t{{.Status}}"
Get-Content deployment/backups/watchdog/ats-stage20.json
curl.exe -sk https://localhost:18443/api/health
docker --context $dc exec ats-stage20-postgres-1 psql -U ats -d ats -c "select id,name,status,cash from virtual_accounts where kind='experimental' order by id"
```
Лабораторные счета (SQLite только для чтения):
```powershell
@'
import sqlite3
d=sqlite3.connect('file:/app/data/fixed_time.sqlite3?mode=ro',uri=True)
for r in d.execute("""select a.id,a.balance/1e6,a.stopped,
  (select count(*) from lab_bets b where b.account=a.id and b.state='open') from lab_accounts a order by a.id"""): print(r)
print(d.execute("select state,count(*) from lab_bets group by state").fetchall())
'@ | docker --context desktop-linux exec -i ats-stage20-fixed-time-1 python -
```
