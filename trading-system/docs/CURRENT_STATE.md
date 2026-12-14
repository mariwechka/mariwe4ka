# Текущее состояние

## Автономный режим после приёмки этапа 46

- 14.12.2026 около 18:30 по Баку все 17 рабочих контейнеров запущены. За час покрытие стаканов E3/E4
  было 99,06–99,83%, Predictive записал по 60 из 60 минут на трёх треках. Накопительная выборка продолжает расти.
- Watchdog и Research-Autorun проверены отдельными запусками из Планировщика Windows. Автозапуск ждёт
  зарегистрированного допуска E3/E4. Отчёты и итоговые артефакты архивируются на D: в папке
  `deployment/backups/watchdog/autonomous`. Подробности и условия работы до входа в Windows приведены
  в OPERATIONS_RUNBOOK.


## Этап 46 (14.12.2026)

- microstructure, Predictive и web переведены на образы этапа 46. fixed-time сохраняет действующий образ.
  API обслуживает маршрут health. Монитор показывает разницу ID и тегов, Git-метку и время сборки.
- На 13:08 по Баку первое полное окно новых стаканов дало 100% BTC, 99,78% ETH и 99,33% SOL за 15 мин.
  Накопительное покрытие 68,71–70,52%, допуск E3/E4 закрыт. Этапы ec42/ec43/ec44 ждут зарегистрированных окон.
- Predictive после прогрева записал по 12 одинаковых минут в каждый трек. Ошибка пустого max() не повторилась.
  Работают 17 контейнеров, 12 healthy по Docker и 5 ok по функциональной диагностике.
- Watchdog сохраняет расширенные снимки Windows. Диагностика пяти исследовательских контейнеров выдаёт
  функциональный статус в панели. Причина аварийных выключений Windows не установлена.
- Восстановление PostgreSQL и проверка копий SQLite прошли. Полный тестовый прогон 272 пройдено,
  9 пропущено, 0 ошибок. На финальном коде 22 проверки прошли.
  [Отчёт этапа 46](research/stage46/STAGE46_REPORT.md)

## Этап 45 (13.12.2026, ≈16:40 UTC)

- Отчёт: `docs/research/stage45/STAGE45_REPORT.md`. Инфраструктура, исследования ждут данных.
- Главный источник нагрузки на HDD — `fixed-time` — исправлен: индекс, ежечасная копия через временную папку
  контейнера, WAL ≤ 64 МБ, память 1,5 ГБ. Чтение процесса ≈ 0,7 ГБ/мин → ≈ 0, запись ≈ 0,6 → 0,09 ГБ/мин.
- Перезагрузка 13.12 14:24 — штатная (1074 из меню «Пуск», обновление KB5143579), не авария.
- Новое: монитор `health45` в `ats-diag42`, раздел панели System Health, задача `ATS-Research-Autorun` (E3/E4 по
  готовности), диспетчер ≤ 4 CPU и порог места D: 50 ГБ. Тест `test_experimental_paper` стабилизирован.
- api/web/fixed-time — `ats-stage45-*`. Live выключен, счета, лимиты и протоколы не менялись, ничего не удалялось.
- 13.12 ≈ 20:37 местного — аварийное выключение Windows (6-е за 10 дней, без BugCheck). 14.12 всё восстановилось,
  целостность и сверка счетов проверены; пробел данных ≈ 12,7 ч, покрытие E3/E4 ≈ 69 %.

## Этап 44 (13.12.2026, ≈14:10 UTC)

- Отчёт: `docs/research/stage44/STAGE44_REPORT.md`; правила OKX для досрочного выхода:
  `docs/research/stage44/OKX_EXIT_RULES_44.md`. Протокол `ec44-v1` (digest `b2b3183bdfcb5c66`), проверка с 19.12.
- OKX разрешает продать долю до экспирации. Но по реальному bid ни одна политика выхода не лучше удержания: спред с
  медианой 0,55 съедает всё. Maker: неблагоприятный отбор. Прогноз цены доли — 0 выгодных сделок. Ставка 4.0 — HOLD.
- Теневой менеджер позиций работает внутри агента ec43. Живые базы исследований перенесены в том `ats-research-data`
  (D: — HDD). api/web — `ats-stage44-*`. Live выключен, счета не менялись.
- Рекомендация владельцу: вернуть диск Docker на NVMe C:.

## Этап 43 (13.12.2026, ≈11:50 местного / 07:50 UTC)

- Отчёт: `docs/research/stage43/STAGE43_REPORT.md`; протокол `ec43-v1` (digest `8aebee3f761b09cf`), своя проверочная
  выборка с 19.12.2026; окно 16–19.12 (проверка ec42-v2) этапом 43 не читается.
- Подтверждённой доходности нет. Отбор по точности (P ≥ 85 %) значимо убыточен (−11,9 % на USDT при 82 % точности);
  Intelligent Entry ≈ 0 (−2,7 %, ДИ включает ноль), 130 сделок за ≈ 13 ч котировок.
- Новый постоянный контейнер `ats-research-ec43agent`; api/web на `ats-stage43-prod` / `ats-stage43-web`
  (override `deployment/.env.stage43-override.yml`). Live выключен, счета и лимиты не менялись.
- E3/E4: 0,86 суток из 14, обучение запрещено до готовности (≈ 26.12).

## Этап 42 (13.12.2026, ≈03:35 местного / 23:35 UTC 12.12)

- Отчёт: `docs/research/stage42/STAGE42_REPORT.md`; факты продукта: `docs/research/stage42/EVENT_CONTRACTS_FACTS_42.md`.
- Протокол `ec42-v2`; подтверждающая проверка на котировках — автоматически после 16.12 (≥ 1 500 / 600 контрактов, покрытие ≥ 95 %).
- Live выключен, счета и лимиты не менялись, Paper не открывался. api/web на образах `ats-stage42-prod` / `ats-stage42-web`
  (override `deployment/.env.stage42-override.yml`), predictive — `ats-stage41-prod` без изменений.
- Новые постоянные контейнеры: `ats-research-ec42ws`, `ats-research-ec42agent`, `ats-diag42`; `ats-research-ec41` продолжает работать.

## Этап 41 (13.12.2026, ≈01:55 местного / 21:55 UTC 12.12)
- Образы: `api`, `predictive` — `ats-stage41-prod`; `web` — `ats-stage41-web` (override `deployment/.env.stage41-override.yml`);
  `fixed-time`, `microstructure` — `ats-stage40-prod`. Исследовательский образ `ats-stage41-research` (не для сервисов).
- Новые модели (GRU, TCN, Chronos, HMM, MoE) отбор не прошли; теневые треки без изменений (RF, adaptive, meta/E2), в тень
  добавлен текущий режим рынка. Live выключен, Paper-счета не открывались.
- Сборщик OKX Event Contracts `ats-research-ec41` (публичные данные, 0,25 CPU) — постоянно.
- Лаборатория: 26 счетов, в тени 6; ставок 6 238, теневых 1 734. Бэкап PostgreSQL `ats-20261212T215135Z`.
- Тесты 235 passed, 9 skipped; с сетью 240 passed, 4 skipped. Отчёт: `docs/research/stage41/STAGE41_REPORT.md`.

## Этап 40 (12.12.2026, ≈14:35 UTC)
- Образы: `api`, `predictive`, `microstructure`, `fixed-time` — `ats-stage40-prod`; `web` — `ats-stage40-web`
  (override `deployment/.env.stage40-override.yml`). `experimental`, `worker` не менялись.
- Лаборатория: 26 счетов, 238,91 USDT; риск-стоп 5; **в тени 6** (`stopped=2`: adaptive_95pct, adaptive, adaptive_1m,
  adaptive_75pct, book, flow) — без денег, наблюдение в `lab_shadow_bets`.
- `predictive`: треки control / adaptive / meta (E2), с каждым решением пишутся P(исполнения) и флаги фильтров H5/H6.
- Тяжёлые расчёты — только через `deployment/research-job.ps1`; торговые контейнеры `cpu_shares 4096`.
- Часы Windows синхронизированы (опрос NTP раз в 15 мин, исправлено 12.12.2026 скриптом `deployment/fix-time-sync.ps1`).
- Отчёт: `docs/research/stage40/STAGE40_REPORT.md`.
## Этап 39 (12.12.2026, ≈12:50 UTC)
- Новый контейнер `microstructure` (стакан OKX books5 + сделки BTC/ETH/SOL → `/app/data/micro.sqlite3`).
- `predictive` ведёт три теневых трека: `control` (RF 6 мин, критерии FORWARD этапа 38), `adaptive` (RF всех
  экспираций), `meta` (E2: RF 10/15 мин + meta-фильтр, на проверке новыми данными) и 117 виртуальных журналов
  капитала 10 → 100 USDT. Paper-счёт **не открыт**; цель 10 → 100 за 48 ч признана недостижимой при допустимом риске.
- `api`, `predictive`, `microstructure` — образ `ats-stage39-prod`; `web` — `ats-stage39-web` (override этапа 39).
- Ежедневные снимки SQLite → `deployment/backups/sqlite/`.
- Лаборатория: 241,09 из 260 USDT, остановлено 4 из 26. Live выключен.
- Отчёт: `docs/research/stage39/STAGE39_REPORT.md`.
## Этап 38 (12.12.2026, 09:58 UTC)
- Новый контейнер `predictive` (образ `ats-stage38-prod`) — теневые решения раз в минуту, модель RF 6 мин в статусе
  `shadow`; Paper-счёт **не открыт** (holdout не пройден). `api`/`web` переведены на `ats-stage38-prod`/`ats-stage38-web`;
  `fixed-time`, `worker`, `experimental`, `research` не перезапускались. Отчёт: `research/stage38/STAGE38_REPORT.md`.
- Лаборатория (26 счетов, столбец `balance`, без резерва открытых ставок): 238,33 из 260 USDT, W/L 881/937 (48,5 %),
  остановлено 4. Защищённые Fixed Time: 6 × 10 = 60,00. Live выключен.
- Код Codex этапа 38 убран в `git stash` и скопирован в `deployment/backups/stage38-codex-unfinished/`.

Ниже — снимок этапа 37.1.

Проверено на Windows-хосте в сессии Claude Code 12.12.2026; обновлено на этапе 37.1, снимок счетов **12:12:08 по Баку** (08:12:08 UTC).
Рабочие базы только читались; единственное изменяющее действие — штатный бэкап `backup.sh`. Это снимок, а не
гарантия: актуальные значения — командами внизу.

## Код и Git
- Локальная копия: `D:\ChatGPT\мариша\mariwe4ka` (код в `trading-system/`).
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
| Время Windows | ✅ с 12:07 синхронизировано с `time.windows.com` (служба W32Time — автозапуск; настроил пользователь) |
| Расхождения | Windows↔OKX ≈50 мс при задержке сети ~340 мс; Windows↔Docker в пределах задержки `docker exec` (~0,15 с); часы процесса Fixed Time vs OKX — offset 48 мс (было ≈1000 мс до синхронизации) |
| Watchdog | задача `ATS-Paper-Watchdog` каждые 3 мин, запуск через `conhost.exe --headless` (без окон, этап 37.1), код 0; с 08:11 UTC проблем нет (`problems: ""`) |
| Перерыв | ПК был выключен ≈01:48–11:22 по Баку; стек поднят Watchdog автоматически в 11:22 |
| Live Trading | `LIVE_TRADING_ALLOWED=false` в контейнере `api`; основной worker — `paper`, на паузе |
| Диск C: | свободно ≈62,7 ГБ |

## Резервные копии
- Автобэкап PostgreSQL при старте 11:22 **упал** (postgres ещё не принимал соединения). Исправлено на этапе 37.1:
  сервис `backup` ждёт `pg_isready` и повторяет неудачный дамп через 5 мин. После пересоздания контейнера —
  `ats-20261212T081010Z.sql.gz` (844 КБ). Ручной бэкап до исправления — `ats-20261212T073225Z.sql.gz`.
- Восстановление проверено в изолированном контейнере `postgres:16-alpine --network none`: импорт одной транзакцией
  ✅, Alembic `0004`, 9 виртуальных счетов, сумма Experimental 50,0728 USDT — совпадает с рабочей БД.
- SQLite `deployment/backups/fixed-time-latest.sqlite3` (11:23): `integrity_check = ok`, 26 счетов, сверка
  бухгалтерии без расхождений (проверено на копии в контейнере без сети).

## Счета (снимок 12:12:08)
Сверка `balance = 10 + Σpnl(closed) − Σstake(open)` — **0 расхождений по всем 26 лабораторным счетам**.
Капитал = баланс + открытые ставки.

| Группа | Капитал | P&L | Выигр./проигр. | Точность | FLAT/VOID | Открыто | Остановлено |
|---|---|---|---|---|---|---|---|
| 23 исходных (`fixed-lab-v1`) | 218,3200 из 230 | −11,6800 | 710 / 706 | 50,14 % | 426 | 8 | 4 (`adaptive_25c`, `adaptive_70pct`, `momentum`, `random_control`) |
| A / B / C | 8,88 / 9,48 / 8,89 (27,25 из 30) | −2,75 | 30 / 53 | 36,1 % | 31 | 1 | 0 |
| Все 26 | **245,5700 из 260** | **−14,4300 (−5,55 %)** | 740 / 759 | 49,4 % | 457 | 9 | 4 |
| 6 защищённых Fixed Time (70–95 %) | по 10,00 | 0 | ставок нет | — | — | 0 | — |
| 5 спотовых Experimental (PostgreSQL) | 10 / 10 / 10 / 10 / 10,07279214 | — | — | — | — | — | все `running` |

Безубыточность при 85 % — 54,05 % решающих исходов. Завершённых контрактов 1956, пропущенных (не вошли) 662.
С перезапуска 07:22 UTC: VOID только `no_tick_in_window` (37), пропуски только `entry_timeout` (93).
За последний час 322 решения, 220 закрытых контрактов — система торгует автономно. Предыдущие снимки: этап 37
(00:24) 252,5775; передача (11:32) 245,1250.
## Модели и калибровка
- `logistic`, `gradient`: 0 ставок, `lab_model_status`: active 0, ready 0 — допуск закрыт.
- Калибровка v2 (`lab_adaptive_calibration`): `eligible = 0` — **калиброванных ключей 0**.
- Прогнозы `forecasts` 135 910, `lab_forecasts` 51 986, сканы `lab_scans` 4726.

## Тесты (этап 37.1 — тот же результат на HEAD и на рабочей папке с кодом Codex)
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
