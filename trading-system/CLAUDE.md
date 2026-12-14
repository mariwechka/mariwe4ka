# Autonomous Trading System — постоянный контекст Claude Code

Актуальные процедуры этапа 46 приведены в конце файла и в OPERATIONS_RUNBOOK. Состояние развёртывания по
сервисам — в CURRENT_STATE и отчёте этапа 46. Покрытие E3/E4 по протоколу считается по секундам с фактическим
стаканом. Старые процессы могут показывать прежний показатель в файле ec43, поэтому монитор считает независимое
накопительное покрытие, а автозапуск повторно проверяет допуск до загрузки данных. Сборщик и Predictive обновляются
точечно по compose.stage46.yml. Перед заменой Predictive проверяются queued/open, старый fixed-time отдельно.

Принят от OpenAI Codex после этапа 37 (коммит `e2414d8`, 12.12.2026). Не начинать проект заново.

## Назначение и цель
Автономная система краткосрочного прогнозирования и **виртуальной** торговли Fixed Time UP/DOWN на публичных данных OKX
(BTC/ETH/SOL-USDT спот), экспирации 1–10 и 15 минут. Исследовательская цель — найти устойчивое положительное
матожидание и проверить рост виртуального капитала 10 → 100 USDT. **Прибыльность не доказана**: ни одна стратегия
и модель не прошла независимую проверку; калиброванных ключей 0.

## Архитектура (кратко)
Docker Compose (`deployment/docker-compose.yml`), 11 контейнеров: postgres, redis, api (FastAPI), worker, research,
experimental, web (Caddy HTTPS + React/Vite), backup, autoheal, fixed-time, predictive и microstructure (все в профиле `fixed-time`).
Хост пользователя — Windows + Docker Desktop (`--context desktop-linux`), Watchdog `deployment/watch-paper-windows.ps1`
в задаче Планировщика `ATS-Paper-Watchdog` (каждые 3 мин). Панель: https://localhost:18443/fixed-time.
Подробно: `docs/TRADING_ARCHITECTURE.md`, `docs/ARCHITECTURE.md`.

## Данные
- PostgreSQL (том `pg_data`): основной worker, 5 спотовых Experimental-счетов (`virtual_accounts`), Alembic `0004`.
- SQLite `/app/data/fixed_time.sqlite3` (том `ats_data`): 6 защищённых Fixed Time (`accounts`/`wagers`),
  23 лабораторных + 3 A/B/C (`lab_accounts`/`lab_bets`), тени (`lab_scans`, `lab_forecasts`). Суммы — целые 10⁻⁶ USDT.
- SQLite `/app/data/predictive.sqlite3` (этап 38): теневые решения сервиса `predictive`, без денег.
- Бэкапы: `deployment/backups/ats-*.sql.gz` (pg_dump ежесуточно), `deployment/backups/fixed-time-latest.sqlite3`.

## Правила виртуального исполнения (заморожены, `research/fixed_lab.py`)
Ставка 0,10 USDT, выплата 85% (безубыточность 54,05% решающих исходов), один queued/open контракт на счёт;
вход — первый тик через 100–1800 мс, сдвиг цены ≤15 bp; срок от фактического входа; расчёт — первый тик в
[экспирация, +2000 мс]; FLAT/VOID возвращают ставку; стоп при балансе ≤8 USDT или просадке ≥20% (и при 100 USDT).

## Запреты (без отдельного явного задания пользователя)
- Не менять замороженные стратегии, формулы, пороги, ставки, выплаты, лимиты риска без независимой проверки.
- Не пересоздавать счета/базы, не сбрасывать балансы, не удалять и не править финансовую историю, не скрывать убытки.
- Никогда: `docker compose down -v`, удаление томов, `git reset --hard`/`git clean` на чужих изменениях, force push, PR.
- Live Trading выключен (`LIVE_TRADING_ALLOWED=false`) и не включается; реальные деньги и мартингейл запрещены.
- Секреты (.env, ключи, токены, пароли) не выводить в отчёты и не коммитить.
- Перед изменяющими действиями — резервные копии штатными средствами (`docs/OPERATIONS_RUNBOOK.md`).
- Остановка стека: сначала `Disable-ScheduledTask -TaskName ATS-Paper-Watchdog`, затем включить обратно.

## Команды
```bash
python -m pytest -q                               # офлайн; эталон: 198 passed, 9 skipped
RUN_NETWORK_TESTS=1 python -m pytest -q           # + 5 тестов публичного OKX; эталон: 203 passed, 4 skipped (OKX Demo без ключей)
(cd frontend && npm ci && npm run build)          # strict TS + Vite
```
Пропущенные тесты не считать пройденными; тесты не менять ради зелёного результата.

## Git
Рабочая ветка `claude/autonomous-trading-system-dwftys`, код в `trading-system/`. Обычный push, без force и без PR.
Коммит — отдельный и осмысленный; торговую логику ради коммита не трогать.

## Порядок работы над задачей
1 изучить актуальное состояние → 2 проверить существующие решения → 3 реализовать → 4 тесты →
5 сверить бухгалтерию (балансы = старт + Σpnl − резерв) → 6 безопасность → 7 живая инфраструктура →
8 документация (`docs/WORKLOG.md` + отчёт этапа) → 9 commit → 10 push → 11 фактический отчёт (без приукрашивания).

## Документы
`docs/CLAUDE_HANDOVER.md` · `docs/PROJECT_HISTORY.md` · `docs/CURRENT_STATE.md` · `docs/TRADING_ARCHITECTURE.md` ·
`docs/KNOWN_ISSUES.md` · `docs/DEVELOPMENT_ROADMAP.md` · `docs/OPERATIONS_RUNBOOK.md` · `docs/WORKLOG.md` ·
`docs/CODEX_STAGE38_AUDIT.md`.

## Окружение на ПК пользователя (проверено 12.12.2026)
- Рабочая копия: `D:\ChatGPT\мариша\mariwe4ka` — единственная; второй клон не делать.
- Compose-проект `ats-stage20`, env `.env.stage25-local`, overrides этапов 26/27/31/32/33/34/38/39/40; контейнеры
  `ats-stage20-<сервис>-1`; функция `dc` — в `docs/OPERATIONS_RUNBOOK.md`. Читать базы через `docker exec`, SQLite — `mode=ro`.
- Тесты — в одноразовом контейнере на экспорте `git archive HEAD` (рецепт в RUNBOOK), не в сервисах с томом `ats_data`.
- Незавершённый код этапа 38 от Codex убран в `git stash` («codex-stage38-unfinished») и скопирован в
  `deployment/backups/stage38-codex-unfinished/`; не интегрирован (аудит: `docs/CODEX_STAGE38_AUDIT.md`).
- Тесты удобно гонять в образе `ats38-testbase` (= `ats-stage34-prod` + pytest), без `-e HOME=…`.
- Watchdog запускается через `conhost.exe --headless` (без окон); `backup` ждёт postgres и повторяет дамп.
- Не работать одновременно с Codex в этой же папке.
- Актуальные балансы, проблемы и бэкапы — `docs/CURRENT_STATE.md`, `docs/KNOWN_ISSUES.md`.

## Текущая точка
Этап 38 выполнен (`docs/research/stage38/STAGE38_REPORT.md`): ни одна модель не прошла зарегистрированный holdout,
Paper-счёт не открыт. Кандидат RF 6 мин работает в теневом режиме (`research/predictive/shadow.py`); критерии
перехода к Paper — `protocol.FORWARD` (≥300 решающих теневых контрактов). Переобучение и смена модели — только по заданию.

Этап 39 выполнен (`docs/research/stage39/STAGE39_REPORT.md`): цель 10 → 100 USDT за 48 ч недостижима при
допустимом риске (Monte Carlo); `predictive` ведёт треки control/adaptive/meta и 117 виртуальных журналов
капитала, `microstructure` пишет стакан OKX. Протокол `research/predictive/protocol39.py` (`growth-v1`) менять только новой
версией. Тяжёлые расчёты — суммарно ≤ 6 CPU, не параллельно с тестами (autoheal перезапускает сервисы).

Этап 40 выполнен (`docs/research/stage40/STAGE40_REPORT.md`, протокол `protocol40.py` `intel-v1`). Тяжёлые
расчёты и полный pytest — только через `deployment/research-job.ps1`. Счета лаборатории со `stopped=2` — в тени по решению
владельца (не возвращать в Paper без него). Python на хосте — заглушка Store: правки и скрипты гонять в контейнере.

Этап 41 выполнен (`docs/research/stage41/STAGE41_REPORT.md`, протокол `protocol41.py` `ai41-v1`). Нейросети и модели
этапа 41 — только в образе `ats-stage41-research` (torch CPU + Chronos), через `research-job.ps1` с `-Cpus 4` (не больше:
на 6 CPU autoheal перезапускал `fixed-time`); списки моделей в `-Command` — через `+` (диспетчер режет по пробелам и запятым);
задачи диспетчера идут без сети — сетевые шаги выполнять отдельно лёгким контейнером. Сборщик OKX Event Contracts
`ats-research-ec41` (0,25 CPU, `data/stage41-events.sqlite3`) не останавливать: OKX хранит цены контрактов ≈ 2 суток.
Override образов этапа 41: `deployment/.env.stage41-override.yml` (api, predictive, web).

Этап 42 выполнен (`docs/research/stage42/STAGE42_REPORT.md`, протокол `protocol42.py` `ec42-v2`). Подтверждённого
преимущества над рынком Event Contracts нет; подтверждающая проверка на котировках запустится сама, когда наберётся
выборка с 16.12.2026 (агент `ats-research-ec42agent`). Постоянно работают и не останавливаются без причины:
`ats-research-ec41`, `ats-research-ec42ws`, `ats-research-ec42agent`, `ats-diag42` (диагностика в `data/diagnostics`).
Цена расчёта = среднее посекундных закрытий индекса за [экспирация − W, экспирация − 1]; страйк брать официальный.

Этап 43 выполнен (`docs/research/stage43/STAGE43_REPORT.md`, протокол `protocol43.py` `ec43-v1`, отдельный от ec42-v2:
исследование до 16.12, окно 16–19.12 не читается, своя проверочная выборка с 19.12). Механизм входа `ec43entry.py`
(ENTER только при консервативной EV ≥ 0,02 во всех трёх сценариях комиссий, ставка 3.0), агент `ats-research-ec43agent`
(не останавливать), исследование `ec43.py`, конвейер E3/E4 `e34.py` (обучение запрещено до 14 суток данных).
Замороженный ec42 (код `ec42*.py`, `ecsim42.py`, `protocol42.py`) не менять: его агент читает код из репозитория.

Этап 44 выполнен (`docs/research/stage44/STAGE44_REPORT.md`, протокол `protocol44.py` `ec44-v1`, проверка с 19.12).
Управление позицией: `ec44pm.py`, исследование `ec44.py`, теневой менеджер `ec44agent.py`. Менеджер работает внутри
агента ec43 через `pm_tick`; правка `ec43agent.py` применяется только после перезапуска контейнера. **Живые SQLite
исследовательских агентов лежат в томе Docker `ats-research-data`, а не в `data/` на D:** (D: — HDD, блокировки через 9p
зависают). Исследования запускать только на снимке в отдельном томе (OPERATIONS_RUNBOOK, этап 44). Старые
контейнеры `*-oldD` хранятся для отката. api/web: `ats-stage44-prod` / `ats-stage44-web`, override
`deployment/.env.stage44-override.yml`.

Этап 45 выполнен (`docs/research/stage45/STAGE45_REPORT.md`): инфраструктура, без новых исследований. `fixed-time` —
образ `ats-stage45-prod`, 1,5 ГБ памяти, индекс `lab_scans_time_symbol`, копия лаборатории раз в час через временную
папку контейнера, WAL ≤ 64 МБ. Монитор `health45` работает потоком внутри `ats-diag42` (env `HEALTH45_PANEL=/app/data`,
том `ats-stage20_ats_data` в `/app/data`), пишет `health45_status.json` / `health45_reports.json` /
`health45-history.jsonl` в том панели (не в `/out`: diag42 сжимает там всё, кроме своего файла). Панель — раздел
System Health, эндпоинт `/api/fixed-time/health`. Задача Планировщика `ATS-Research-Autorun` (раз в час,
`deployment/research-autorun.ps1`) запускает обучение E3/E4 один раз и только при `train_allowed`. Диспетчер: ≤ 4 CPU,
отказ при D: < 50 ГБ (по `host-metrics.json` от Watchdog). Тестам с живым стаканом нужны замороженные `time.time` и
`time.time_ns` (стакан свеж 3 с). api/web/fixed-time: override `deployment/.env.stage45-override.yml`.
