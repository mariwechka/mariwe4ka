# STAGE 46.2. Минимальный капитал

**Только виртуальные средства.** Семь изолированных виртуальных счетов. Старт 17 декабря 2026 в 14:10:41 по Баку. Новые входы прекращаются 20 декабря в 14:10:41. Срезы через 1, 3, 6, 12, 24, 48 и 72 часа. После отсечки открытые позиции рассчитываются по правилам Event Contracts.

| Капитал AZN | Капитал USDT по 1,70 | Верхний лимит R1, USDT |
|---:|---:|---:|
| 10 | 5.88235 | 0.58824 |
| 17 | 10.00000 | 1.00000 |
| 20 | 11.76471 | 1.17647 |
| 30 | 17.64706 | 1.76471 |
| 50 | 29.41176 | 2.94118 |
| 100 | 58.82353 | 5.88235 |
| 200 | 117.64706 | 11.76471 |

В каждом трёхминутном слоте берётся один общий актуальный сигнал ec43 Intelligent Entry. Приоритет у максимального консервативного EV по худшему сценарию комиссий при ставке 1 USDT. При равенстве выбирается первый идентификатор контракта. F1 использует траекторию цены и её волатильность. Котировки и объём ликвидности берутся из WebSocket-стакана. Виртуальное исполнение проходит по уровням предложения в пределах допустимой доли глубины. Сигнал по объёму уже совершённых сделок не добавлялся. Счета используют механизм Event Contracts, без Fixed Time.

Действуют Dynamic Stake 3.0, минимум 1 USDT, R1 до 10%, предел просадки 20% с учётом максимального убытка открытых позиций. Ставки округляются вниз. Вход требует исполнения во всех трёх сценариях комиссий. Основной баланс учитывает первичный сценарий, альтернативные комиссии рассчитываются для тех же решений. Открытые позиции оцениваются по зарезервированной стоимости. Пополнения и сброс баланса запрещены.

Теоретический порог по R1 составляет 10 USDT (17 AZN). Диагностические пороги оцениваются по наблюдениям на лучшей котировке с половинным Kelly, затем с поправкой на неопределённость, затем с худшими издержками и исполнимой глубиной. Они предполагают отсутствие прежних позиций и просадки. Практический порог определяется по наименьшему балансу при разрешённом входе. Разрешение входа не устанавливает прибыльность.

Регистрация правил и журнал находятся на D в существующем хранилище Dashboard Docker (experiment46_2.sqlite3). Watchdog сохраняет срезы в deployment/backups/watchdog/autonomous/experiment-46.2 и предупреждает о двух подряд пропущенных слотах. Пропуски не заполняются задним числом. Запуски в одном слоте идемпотентны. Пустые значения означают отсутствие измерения.

Протоколы и подтверждающие выборки ec42, ec43, ec44 и E3/E4 не участвуют в настройке. Один и тот же контракт на семи балансах считается одним уникальным контрактом. Между различными контрактами возможна зависимость.

Для живого наблюдателя F1 вычисляется из каталогов и WebSocket-индекса по существующей формуле ec43. Это устраняет зависимость от усечённой панели ec43, где после входа собственного счёта вероятность по контракту может отсутствовать. Уже записанные наблюдения сохранены. Подтверждающие выборки для расчёта не читаются.

## Независимые проверки на 17 декабря

- ec42-v2 продолжает сбор. В подтверждающей выборке по отчёту монитора 0 из 1500 контрактов 5MIN и 0 из 600 контрактов 15MIN. Сбор WebSocket снова активен.
- ec43 ожидает допустимой загрузки. Файл замороженных моделей по состоянию на проверку отсутствовал, поэтому запланированная на 16 декабря заморозка не подтверждена. Зарегистрированный ограничитель нагрузки сохранён.
- ec44 находится в исследовательском окне. Подтверждающее окно начинается 19 декабря в 04:00 по Баку.
- E3/E4 не готовы к обучению. На момент проверки монитор показывал 4,97 дня из 14, покрытие 35,11–35,88% при цели 95% и пять дней с длительными пропусками. Критерии и данные прежних этапов сохранены.

В проверке после перезапуска сборщик индекса получал новые котировки, но располагал примерно 30 минутами индексной истории. F1 требует полного часового ряда. Такие слоты остаются в журнале без входа. Первая загрузка библиотек F1 выполняется до отметки времени наблюдения, чтобы время импорта не делало рыночный снимок просроченным.


## Замер 1 ч

Отсечка 2026-12-17T15:10:41+04:00. Слоты 20 из 20. Контрактов со входом: 0. Контрактов с подтверждённым исходом: 0.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.0000 | 17.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 20 | 11.7647 | 11.7647 | 20.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 30 | 17.6471 | 17.6471 | 30.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 50 | 29.4118 | 29.4118 | 50.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 100 | 58.8235 | 58.8235 | 100.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 200 | 117.6471 | 117.6471 | 200.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (20) |
| 17 | — | — | — | — | — | — | data_or_executable_quote_unavailable (19), conservative EV below the required edge in the worst fee scenario (1) |
| 20 | — | — | — | — | — | — | data_or_executable_quote_unavailable (19), conservative EV below the required edge in the worst fee scenario (1) |
| 30 | — | — | — | — | — | — | data_or_executable_quote_unavailable (19), conservative EV below the required edge in the worst fee scenario (1) |
| 50 | — | — | — | — | — | — | data_or_executable_quote_unavailable (19), conservative EV below the required edge in the worst fee scenario (1) |
| 100 | — | — | — | — | — | — | data_or_executable_quote_unavailable (19), conservative EV below the required edge in the worst fee scenario (1) |
| 200 | — | — | — | — | — | — | data_or_executable_quote_unavailable (19), conservative EV below the required edge in the worst fee scenario (1) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — —; с неопределённостью — —; с комиссиями и глубиной — —; фактический баланс при входе — —.
Входов нет. Практический минимум за этот период не установлен.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Замер 3 ч

Отсечка 2026-12-17T17:10:41+04:00. Слоты 60 из 60. Контрактов со входом: 2. Контрактов с подтверждённым исходом: 2.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.4293 | 17.7299 | 1 | 1 / 0 | 0.4293 | 4.29 | 0.00 | ∞ | 0.0138 | 1.0000 | 0 / 0 |
| 20 | 11.7647 | 12.2670 | 20.8539 | 1 | 1 / 0 | 0.5023 | 4.27 | 0.00 | ∞ | 0.0161 | 1.1700 | 0 / 0 |
| 30 | 17.6471 | 18.4027 | 31.2846 | 1 | 1 / 0 | 0.7556 | 4.28 | 0.00 | ∞ | 0.0242 | 1.7600 | 0 / 0 |
| 50 | 29.4118 | 31.1617 | 52.9749 | 2 | 2 / 0 | 1.7500 | 5.95 | 0.00 | ∞ | 0.0570 | 2.1600 | 0 / 0 |
| 100 | 58.8235 | 62.3270 | 105.9559 | 2 | 2 / 0 | 3.5035 | 5.96 | 0.00 | ∞ | 0.1141 | 4.3250 | 0 / 0 |
| 200 | 117.6471 | 124.6575 | 211.9178 | 2 | 2 / 0 | 7.0105 | 5.96 | 0.00 | ∞ | 0.2284 | 8.6550 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (60) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (22), conservative EV below the required edge in the worst fee scenario (35), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (22), conservative EV below the required edge in the worst fee scenario (35), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (22), conservative EV below the required edge in the worst fee scenario (35), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (22), conservative EV below the required edge in the worst fee scenario (35), already_entered_contract (1) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (22), conservative EV below the required edge in the worst fee scenario (35), already_entered_contract (1) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (22), conservative EV below the required edge in the worst fee scenario (35), already_entered_contract (1) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Замер 6 ч

Отсечка 2026-12-17T20:10:41+04:00. Слоты 116 из 120. Контрактов со входом: 2. Контрактов с подтверждённым исходом: 2.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.4293 | 17.7299 | 1 | 1 / 0 | 0.4293 | 4.29 | 0.00 | ∞ | 0.0138 | 1.0000 | 0 / 0 |
| 20 | 11.7647 | 12.2670 | 20.8539 | 1 | 1 / 0 | 0.5023 | 4.27 | 0.00 | ∞ | 0.0161 | 1.1700 | 0 / 0 |
| 30 | 17.6471 | 18.4027 | 31.2846 | 1 | 1 / 0 | 0.7556 | 4.28 | 0.00 | ∞ | 0.0242 | 1.7600 | 0 / 0 |
| 50 | 29.4118 | 31.1617 | 52.9749 | 2 | 2 / 0 | 1.7500 | 5.95 | 0.00 | ∞ | 0.0570 | 2.1600 | 0 / 0 |
| 100 | 58.8235 | 62.3270 | 105.9559 | 2 | 2 / 0 | 3.5035 | 5.96 | 0.00 | ∞ | 0.1141 | 4.3250 | 0 / 0 |
| 200 | 117.6471 | 124.6575 | 211.9178 | 2 | 2 / 0 | 7.0105 | 5.96 | 0.00 | ∞ | 0.2284 | 8.6550 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (116) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Замер 12 ч

Отсечка 2026-12-18T02:10:41+04:00. Слоты 116 из 240. Контрактов со входом: 2. Контрактов с подтверждённым исходом: 2.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.4293 | 17.7299 | 1 | 1 / 0 | 0.4293 | 4.29 | 0.00 | ∞ | 0.0138 | 1.0000 | 0 / 0 |
| 20 | 11.7647 | 12.2670 | 20.8539 | 1 | 1 / 0 | 0.5023 | 4.27 | 0.00 | ∞ | 0.0161 | 1.1700 | 0 / 0 |
| 30 | 17.6471 | 18.4027 | 31.2846 | 1 | 1 / 0 | 0.7556 | 4.28 | 0.00 | ∞ | 0.0242 | 1.7600 | 0 / 0 |
| 50 | 29.4118 | 31.1617 | 52.9749 | 2 | 2 / 0 | 1.7500 | 5.95 | 0.00 | ∞ | 0.0570 | 2.1600 | 0 / 0 |
| 100 | 58.8235 | 62.3270 | 105.9559 | 2 | 2 / 0 | 3.5035 | 5.96 | 0.00 | ∞ | 0.1141 | 4.3250 | 0 / 0 |
| 200 | 117.6471 | 124.6575 | 211.9178 | 2 | 2 / 0 | 7.0105 | 5.96 | 0.00 | ∞ | 0.2284 | 8.6550 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (116) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1), justified stake below the 1 USDT minimum (1) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (35), conservative EV below the required edge in the worst fee scenario (78), already_entered_contract (1) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Замер 24 ч

Отсечка 2026-12-18T14:10:41+04:00. Слоты 156 из 480. Контрактов со входом: 2. Контрактов с подтверждённым исходом: 2.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.4293 | 17.7299 | 1 | 1 / 0 | 0.4293 | 4.29 | 0.00 | ∞ | 0.0138 | 1.0000 | 0 / 0 |
| 20 | 11.7647 | 12.2670 | 20.8539 | 1 | 1 / 0 | 0.5023 | 4.27 | 0.00 | ∞ | 0.0161 | 1.1700 | 0 / 0 |
| 30 | 17.6471 | 18.4027 | 31.2846 | 1 | 1 / 0 | 0.7556 | 4.28 | 0.00 | ∞ | 0.0242 | 1.7600 | 0 / 0 |
| 50 | 29.4118 | 31.1617 | 52.9749 | 2 | 2 / 0 | 1.7500 | 5.95 | 0.00 | ∞ | 0.0570 | 2.1600 | 0 / 0 |
| 100 | 58.8235 | 62.3270 | 105.9559 | 2 | 2 / 0 | 3.5035 | 5.96 | 0.00 | ∞ | 0.1141 | 4.3250 | 0 / 0 |
| 200 | 117.6471 | 124.6575 | 211.9178 | 2 | 2 / 0 | 7.0105 | 5.96 | 0.00 | ∞ | 0.2284 | 8.6550 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (156) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (71), conservative EV below the required edge in the worst fee scenario (81), already_entered_contract (1), justified stake below the 1 USDT minimum (1), market_snapshot_deadline_exceeded (1) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (71), conservative EV below the required edge in the worst fee scenario (81), already_entered_contract (1), justified stake below the 1 USDT minimum (1), market_snapshot_deadline_exceeded (1) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (71), conservative EV below the required edge in the worst fee scenario (81), already_entered_contract (1), justified stake below the 1 USDT minimum (1), market_snapshot_deadline_exceeded (1) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (71), conservative EV below the required edge in the worst fee scenario (81), already_entered_contract (1), market_snapshot_deadline_exceeded (1) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (71), conservative EV below the required edge in the worst fee scenario (81), already_entered_contract (1), market_snapshot_deadline_exceeded (1) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (71), conservative EV below the required edge in the worst fee scenario (81), already_entered_contract (1), market_snapshot_deadline_exceeded (1) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Замер 48 ч

Отсечка 2026-12-19T14:10:41+04:00. Слоты 276 из 960. Контрактов со входом: 5. Контрактов с подтверждённым исходом: 5.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.9301 | 18.5812 | 3 | 3 / 0 | 0.9301 | 9.30 | 0.00 | ∞ | 0.0324 | 1.0333 | 0 / 0 |
| 20 | 11.7647 | 12.8542 | 21.8522 | 3 | 3 / 0 | 1.0895 | 9.26 | 0.00 | ∞ | 0.0380 | 1.2133 | 0 / 0 |
| 30 | 17.6471 | 19.5129 | 33.1719 | 4 | 4 / 0 | 1.8658 | 10.57 | 0.00 | ∞ | 0.0655 | 1.5850 | 0 / 0 |
| 50 | 29.4118 | 32.8453 | 55.8369 | 5 | 5 / 0 | 3.4335 | 11.67 | 0.00 | ∞ | 0.1193 | 2.2280 | 0 / 0 |
| 100 | 58.8235 | 64.5885 | 109.8005 | 5 | 5 / 0 | 5.7650 | 9.80 | 0.00 | ∞ | 0.1981 | 3.5780 | 0 / 0 |
| 200 | 117.6471 | 128.0727 | 217.7236 | 5 | 5 / 0 | 10.4257 | 8.86 | 0.00 | ∞ | 0.3554 | 6.2760 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (276) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (2), market_snapshot_deadline_exceeded (3) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (2), market_snapshot_deadline_exceeded (3) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | 12-18 20:31:15 (+1.06:20:34) | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (1), market_snapshot_deadline_exceeded (3) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | 12-18 20:31:15 (+1.06:20:34) | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Замер 72 ч

Отсечка 2026-12-20T14:10:41+04:00. Слоты 276 из 1440. Контрактов со входом: 5. Контрактов с подтверждённым исходом: 5.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.9301 | 18.5812 | 3 | 3 / 0 | 0.9301 | 9.30 | 0.00 | ∞ | 0.0324 | 1.0333 | 0 / 0 |
| 20 | 11.7647 | 12.8542 | 21.8522 | 3 | 3 / 0 | 1.0895 | 9.26 | 0.00 | ∞ | 0.0380 | 1.2133 | 0 / 0 |
| 30 | 17.6471 | 19.5129 | 33.1719 | 4 | 4 / 0 | 1.8658 | 10.57 | 0.00 | ∞ | 0.0655 | 1.5850 | 0 / 0 |
| 50 | 29.4118 | 32.8453 | 55.8369 | 5 | 5 / 0 | 3.4335 | 11.67 | 0.00 | ∞ | 0.1193 | 2.2280 | 0 / 0 |
| 100 | 58.8235 | 64.5885 | 109.8005 | 5 | 5 / 0 | 5.7650 | 9.80 | 0.00 | ∞ | 0.1981 | 3.5780 | 0 / 0 |
| 200 | 117.6471 | 128.0727 | 217.7236 | 5 | 5 / 0 | 10.4257 | 8.86 | 0.00 | ∞ | 0.3554 | 6.2760 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (276) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (2), market_snapshot_deadline_exceeded (3) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (2), market_snapshot_deadline_exceeded (3) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | 12-18 20:31:15 (+1.06:20:34) | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (1), market_snapshot_deadline_exceeded (3) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | 12-18 20:31:15 (+1.06:20:34) | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.


## Итог после расчёта открытых позиций

Отсечка 2026-12-20T14:10:41+04:00. Слоты 276 из 1440. Контрактов со входом: 5. Контрактов с подтверждённым исходом: 5.

| Старт AZN | Старт USDT | Баланс USDT | Баланс AZN | Входы | Победы / потери | P&L USDT | Доходность % | Просадка % | PF | Комиссии USDT | Средняя ставка USDT | Открыто / отменено |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 5.8824 | 5.8824 | 10.0000 | 0 | 0 / 0 | 0.0000 | — | 0.00 | — | 0.0000 | — | 0 / 0 |
| 17 | 10.0000 | 10.9301 | 18.5812 | 3 | 3 / 0 | 0.9301 | 9.30 | 0.00 | ∞ | 0.0324 | 1.0333 | 0 / 0 |
| 20 | 11.7647 | 12.8542 | 21.8522 | 3 | 3 / 0 | 1.0895 | 9.26 | 0.00 | ∞ | 0.0380 | 1.2133 | 0 / 0 |
| 30 | 17.6471 | 19.5129 | 33.1719 | 4 | 4 / 0 | 1.8658 | 10.57 | 0.00 | ∞ | 0.0655 | 1.5850 | 0 / 0 |
| 50 | 29.4118 | 32.8453 | 55.8369 | 5 | 5 / 0 | 3.4335 | 11.67 | 0.00 | ∞ | 0.1193 | 2.2280 | 0 / 0 |
| 100 | 58.8235 | 64.5885 | 109.8005 | 5 | 5 / 0 | 5.7650 | 9.80 | 0.00 | ∞ | 0.1981 | 3.5780 | 0 / 0 |
| 200 | 117.6471 | 128.0727 | 217.7236 | 5 | 5 / 0 | 10.4257 | 8.86 | 0.00 | ∞ | 0.3554 | 6.2760 | 0 / 0 |

| Старт AZN | Первый вход | Первая чистая прибыль | +10% | +25% | +50% | +100% | HOLD |
|---:|---|---|---|---|---|---|---|
| 10 | — | — | — | — | — | — | R1_cap_below_minimum (276) |
| 17 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (2), market_snapshot_deadline_exceeded (3) |
| 20 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (2), market_snapshot_deadline_exceeded (3) |
| 30 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | 12-18 20:31:15 (+1.06:20:34) | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), justified stake below the 1 USDT minimum (1), market_snapshot_deadline_exceeded (3) |
| 50 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | 12-18 20:31:15 (+1.06:20:34) | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |
| 100 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |
| 200 | 12-17 16:25:01 (+0.02:14:20) | 12-17 16:31:01 (+0.02:20:20) | — | — | — | — | data_or_executable_quote_unavailable (116), conservative EV below the required edge in the worst fee scenario (151), already_entered_contract (1), market_snapshot_deadline_exceeded (3) |

Минимумы, USDT. R1 — 10.0000; Dynamic Stake у лучшей котировки — 10.0000; с неопределённостью — 10.0000; с комиссиями и глубиной — 10.0000; фактический баланс при входе — 10.0000.
Входы разрешены в сценариях с начальным капиталом 17, 20, 30, 50, 100, 200 AZN.
Общий контракт учитывается один раз. Разные контракты могут быть связаны. Окно в 72 часа само по себе не устанавливает устойчивую прибыльность.
