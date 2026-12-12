# Передача проекта из OpenAI Codex в Claude Code

Сессия Claude Code в облачном Linux-контейнере (claude.ai/code), репозиторий `mariwechka/mariwe4ka`.
Торговая логика, параметры, тесты и данные **не изменялись**; добавлена только документация.

## Окружение и доступ
| Проверка | Результат |
|---|---|
| GitHub / Git | ✅ доступ есть; ветка `claude/autonomous-trading-system-dwftys` получена, HEAD `e2414d8` = origin |
| Локальная копия | Клон облачной сессии `/home/user/mariwe4ka` (рабочая копия Windows-хоста недоступна) |
| Незакоммиченные изменения / расхождения | нет / нет |
| Windows-хост (Docker Desktop, БД, Watchdog, панель) | ❌ **недоступен**: Remote Control на `DESKTOP-4TAE1VT` не предоставляет папки облачным сессиям |
| Журналы Codex | ❌ недоступны (на Windows-хосте) |

Вывод: передача знаний и проверка кода выполнены; проверка живой инфраструктуры и актуальных балансов —
**не выполнена** и должна быть сделана в сессии Claude Code, запущенной на самом Windows-ПК (или после
открытия доступа к папке проекта через Remote Control).

## Что изучено
- История Git: 27 коммитов проекта `ace1961…e2414d8` (10–12.12.2026); соответствие этапам — PROJECT_HISTORY.md.
- Все отчёты `docs/*.md`, `docs/research/*`, README, WORKLOG, compose, Dockerfile, Caddyfile, backup/restore,
  `watch-paper-windows.ps1`, Alembic `0001–0004`.
- Код Fixed Time: `research/fixed_time.py`, `fixed_lab*.py`, `fixed_adaptive*.py`, `fixed_execution_report.py`,
  `fixed_time_models.py`, `fixed_time_history.py`, `deriv_demo.py`; API `backend/app.py`; панели `FixedTime.tsx`,
  `FixedLab.tsx`.

## Сверка правил исполнения A/B/C с кодом
| Правило | Код | Совпадает |
|---|---|---|
| Старт 10 USDT, ставка 0,10, выплата 85 % | `START=10_000_000`, `initialize_lab(... 100_000, 85)` | ✅ |
| Один queued/open на счёт | уникальный индекс `lab_account_one_active` + проверка `busy` | ✅ |
| Стоп ≤8 USDT или просадка ≥20 % (и цель 100) | `_close`: `equity <= MIN_CASH or drawdown >= .20 or equity >= 100_000_000` | ✅ |
| Вход 100–1800 мс | `DELAY=100`, `DEADLINE=1800` в `match_tick` | ✅ |
| Сдвиг цены ≤15 bp | `abs(price/reference-1) > .0015` → `entry_price_moved` | ✅ |
| Срок от фактического входа | `expires_ms = ts + minutes*60_000` при открытии | ✅ |
| Расчёт: первый тик в [экспирация, +2000 мс] | `SETTLE_WINDOW_MS=2_000` | ✅ |
| FLAT/VOID возвращают ставку | `pnl=0`, `equity = balance + stake + pnl` | ✅ |
| Безубыточность 54,05 % | `1/(1+0,85)` | ✅ |

## Алгоритмы: реализовано / используется / гипотеза
- **Используются в решениях (виртуальные счета):** тренд (EMA21/50), импульс (ROC), возврат к среднему (SMA20/ATR),
  стакан, поток, разворот (ложный пробой, RSI-дивергенция), пробой (+объём), объём, межрыночный, ансамбль,
  адаптивный по режиму (+контроли 1/5/15 мин, выплаты 70–95 %, ставка 0,25), политики v2 A/B/C, случайный контроль.
- **Реализованы, но не допущены (ждут калибровки):** Logistic Regression, Gradient Boosting (`fixed_lab_models`).
- **Только офлайн-исследования:** Random Forest, LightGBM, XGBoost, CatBoost, HMM, ансамбли (этапы 6/18/28/33/34).
- **Только тени (без ставок):** `fixed-shadow-v1`, `fixed-adaptive-v2` (метки), `okx-before-expiry-v1`.
- **Диагностика:** VWAP, OBV, Stochastic RSI, свечные фигуры, ретест, микроцена, CVD.
Подробно: TRADING_ARCHITECTURE.md.

## Тесты (изолированный venv Python 3.13, `DATA_DIR` во временном каталоге)
- Офлайн: **198 passed, 9 skipped** (5 сетевых без флага, 4 OKX Demo).
- `RUN_NETWORK_TESTS=1 tests/test_network.py` с публичным OKX: **5 passed**.
- Итого **203 passed, 4 skipped (OKX Demo, нет ключей)** — совпадает с этапом 37. Пропущенные не засчитаны.
- `npm ci && npm run build`: ✅ (предупреждение о чанке >500 kB).

## Резервное копирование
- Механика `backup.sh`/`restore.sh` проверена на временном локальном PostgreSQL с миграциями до `0004`:
  `pg_dump` → `gzip -9` → `gzip -t` ✅ → импорт в отдельную БД `--single-transaction` ✅, ревизия и контрольная
  запись совпали. Кластер удалён после проверки.
- Онлайн-копия SQLite с `integrity_check` — тест прошёл.
- Реальные архивы и рабочие тома на Windows-хосте **не проверялись** (нет доступа). Новые резервные копии не
  создавались, потому что рабочая система не изменялась.

## Созданные / обновлённые документы
`CLAUDE.md` (корень репозитория, импортирует `trading-system/CLAUDE.md`), `trading-system/CLAUDE.md`,
`docs/CLAUDE_HANDOVER.md`, `PROJECT_HISTORY.md`, `CURRENT_STATE.md`, `TRADING_ARCHITECTURE.md`, `KNOWN_ISSUES.md`,
`DEVELOPMENT_ROADMAP.md`, `OPERATIONS_RUNBOOK.md`; ссылки в README и запись в WORKLOG. Существующие отчёты
не переписывались — новые документы ссылаются на них.

## Подтверждения
- Данные, финансовая история и счета: не затрагивались (сессия не имела доступа к рабочим базам и ничего в них
  не писала); торговые процессы не дублировались (в облаке ничего не запускалось, кроме тестов на временных БД).
- Live Trading: выключен по коду и конфигурации (`LIVE_TRADING_ALLOWED=false` в `.env.example`, многоуровневые
  ворота — LIVE_READINESS.md); фактическое значение в рабочем `.env` не проверено.
- Этап 38 не начат.

## Не выполнено в облачной сессии (выполнено позже — см. следующий раздел)
Состояние 10 контейнеров, PostgreSQL/SQLite/Redis, API и WebSocket, свежесть котировок, время Windows и Docker,
Watchdog и Планировщик, ежедневные бэкапы, открытые контракты, отсутствие дублей, панель
https://localhost:18443/fixed-time, свободное место, актуальные балансы, число открытых/закрытых контрактов,
текущая точность и доходность. Команды для этих проверок — OPERATIONS_RUNBOOK.md и CURRENT_STATE.md.

## Вторая часть: проверка на Windows-хосте (12.12.2026, сессия Claude Code на ПК пользователя)
Подробные цифры — [CURRENT_STATE.md](CURRENT_STATE.md); новые проблемы — [KNOWN_ISSUES.md](KNOWN_ISSUES.md) п. 18–24.

| Проверка | Результат |
|---|---|
| Локальная копия | `C:\Users\ASUS\Documents\ChatGPT\мариша\mariwe4ka`, ветка `claude/autonomous-trading-system-dwftys`; коммит `773b020` облачной сессии подтянут fast-forward без конфликтов |
| Незакоммиченные изменения | код этапа 38 от Codex (ход Codex завершился ошибкой) — сохранён как есть, не закоммичен, не запущен |
| Журналы Codex | найдены локально; восстановлены задания этапов 18–38 (только заголовки) → PROJECT_HISTORY.md |
| Docker | проект `ats-stage20`, 10/10 healthy, дублей процессов нет, тома на месте |
| API / панель / Redis / PostgreSQL | 200 и все `ok` / 200 / PONG / Alembic 0004 |
| Поток OKX и время | поток `connected`, часы процесса синхронизированы с OKX; ⚠️ Windows на `Local CMOS Clock` |
| Watchdog | задача активна, код 0; флаги `backup_last_attempt_failed`, `windows_time_source` |
| Бэкап | автобэкап после холодного старта упал; сделан штатный `backup.sh` → `ats-20261212T073225Z.sql.gz` |
| Восстановление | PostgreSQL — во временном контейнере без сети, данные совпали; SQLite-копия `integrity_check ok`, бухгалтерия сходится |
| Бухгалтерия | 26 лабораторных счетов: 0 расхождений `balance = 10 + Σpnl − Σstake(open)` |
| Тесты | 203 passed, 4 skipped (OKX Demo) на чистом `HEAD` в одноразовом контейнере; сборка панели ✅ |
| Live Trading | выключен (`LIVE_TRADING_ALLOWED=false` в рабочем контейнере) |

Рабочие базы только читались. Счета, история, тома, торговые процессы и параметры не менялись. Этап 38 не начат
в Claude Code; решение по незавершённой попытке Codex — в задании этапа 38.
