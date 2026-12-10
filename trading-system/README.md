# Autonomous Trading System

Автономная торговая система для работы 24/7 на VPS: сбор рыночных данных, индикаторы, 8 стратегий,
ML-прогноз (только как фильтр), движок решений, независимый риск-менеджмент с приоритетом,
исполнение ордеров, бэктестинг, веб-панель и Telegram-бот.

**По умолчанию система работает только в Paper Trading** (виртуальный счёт, реальные котировки OKX).
Реальная торговля выключена на нескольких независимых уровнях — см. [docs/LIVE_READINESS.md](docs/LIVE_READINESS.md).

> Торговля сопряжена с риском потери капитала. Исследование стратегий на реальных данных OKX
> (этап 18, [docs/STRATEGY_RESEARCH_REPORT.md](docs/STRATEGY_RESEARCH_REPORT.md)) **не нашло ни одной стратегии
> с устойчивым преимуществом после издержек**. Поэтому система по умолчанию **не торгует вовсе**: она открывает
> сделки только по стратегиям, прошедшим независимую проверку и одобренным пользователем.

## Быстрый старт (локально, Paper)

```bash
cd trading-system
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env
python -m backend.auth 'длинный-пароль'          # -> ADMIN_PASSWORD_HASH в .env
python3 -c "import secrets; print(secrets.token_hex(32))"   # -> JWT_SECRET в .env
# для локального запуска без Postgres/Redis уберите DATABASE_URL и REDIS_URL из .env (будет SQLite + in-memory шина)
(cd frontend && npm ci && npm run build)
python -m backend.main all                       # worker + api + bot в одном процессе
# панель: http://localhost:8000
```

Продакшн на VPS (Docker Compose, HTTPS, бэкапы, автоперезапуск): [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Strategy Research Lab

```bash
python -m research.data BTC/USDT,ETH/USDT 1h,4h ./data          # история OKX (публичный API, без ключей)
python -m research.runner BTC/USDT,ETH/USDT 1h,4h "" 80 3        # эксперименты: стратегии x рынки, 80 trials, 3 процесса
python -m backend.main research                                  # круглосуточный режим (в Docker это сервис research)
```
Результаты — в БД, в панели (раздел Research Lab) и в `data/reports/research_latest.md`.

Этап 19: круглосуточный режим — автономный агент (`research/agent.py`): реестр гипотез, форвард-тесты замороженных кандидатов
и **Small Capital Challenge** ($10 → $100, 4 профиля) на виртуальных счетах с исполнением по живому стакану OKX (раздел панели
Small Capital). Только исследование: ордера на биржу не отправляются. Отчёт: [docs/FORWARD_RESEARCH_REPORT.md](docs/FORWARD_RESEARCH_REPORT.md).
Протокол проверки и критерии описаны в `research/engine.py` и в отчёте.

## Тесты

```bash
python -m pytest -q                       # офлайн: реальные исторические данные OKX в tests/data + синтетика
RUN_NETWORK_TESTS=1 python -m pytest -q   # + живые публичные API OKX (REST, WebSocket, бумажный ордер по реальному стакану)
RUN_DEMO_TESTS=1 python -m pytest -v tests/test_okx_demo.py   # OKX Demo Trading, нужны TESTNET_* ключи
(cd frontend && npm run build)            # строгая проверка типов TypeScript + сборка
```

## Структура

| Каталог | Назначение |
|---|---|
| `core/` | типы, настройки (.env), логирование с маскировкой секретов, шина событий |
| `exchange_adapters/` | `CCXTAdapter` (OKX — проверен; Binance/Bybit — тот же код, не проверены), `MT5Adapter` (не проверен) |
| `market_data/` | асинхронный сборщик: свечи всех ТФ, WebSocket-стакан с REST-фолбэком, проверка качества, синхронизация времени |
| `indicators/` | RSI, MACD, EMA, SMA, Bollinger, ATR, ADX, VWAP, Stoch RSI, OBV, Volume Profile, S/R; детекторы режимов и паттернов |
| `strategies/` | 8 стратегий с единым форматом сигнала |
| `machine_learning/` | LightGBM + калибровка, хронологический сплит с эмбарго, допуск только после проверки и одобрения |
| `decision_engine/` | LONG/SHORT/HOLD/CLOSE с объяснением; издержки, ликвидность, качество данных |
| `risk_management/` | лимиты, размер позиции, стопы, трейлинг, circuit breaker, kill switch |
| `execution_engine/` | write-ahead ордера, идемпотентные client id, подтверждение исполнения, восстановление, сверка с биржей |
| `paper_trading/` | симулятор исполнения по реальному стакану |
| `research/` | Strategy Research Engine: история OKX, быстрый симулятор, 11 стратегий, Optuna, независимая проверка, ML-исследование, анализ капитала $10, 24/7 процесс |
| `backtesting/` | бэктестер с издержками/частичными исполнениями/фандингом, метрики, baseline, walk-forward, стресс-тесты |
| `backend/` | FastAPI, торговый сервис (worker), ворота live-режима, аутентификация |
| `frontend/` | тёмная адаптивная панель (React + TypeScript) |
| `telegram_bot/` | бот с командами и уведомлениями |
| `database/` | модели SQLAlchemy (PostgreSQL в продакшне, SQLite в тестах) |
| `monitoring/` | ресурсы, алерты, healthcheck контейнеров |
| `deployment/` | Docker, Compose, Caddy (HTTPS), бэкапы, обновление, подготовка Ubuntu |
| `docs/` | архитектура, развёртывание, журнал работ, аудит безопасности, готовность к live |

## Отступления от заданного стека

* Python 3.12 в Docker-образе (локальная разработка проверялась и на 3.13).
* Основной адаптер — OKX, а не Binance: из среды разработки Binance отвечал 451, Bybit — 403; у OKX есть официальный demo-режим (testnet).
* Telegram — прямой HTTP Bot API через `httpx` вместо отдельного фреймворка (меньше зависимостей).
* Optuna + numba для исследования стратегий (тысячи конфигураций за минуты).

## Документация

* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — процессы, поток данных, компоненты
* [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — развёртывание на VPS с нуля
* [docs/ADAPTERS.md](docs/ADAPTERS.md) — биржевые адаптеры, ключи, testnet
* [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) — аудит безопасности
* [docs/LIVE_READINESS.md](docs/LIVE_READINESS.md) — проверка готовности к реальной торговле (не активирована)
* [docs/STRATEGY_RESEARCH_REPORT.md](docs/STRATEGY_RESEARCH_REPORT.md) — исследование стратегий (этап 18)
* [docs/FORWARD_RESEARCH_REPORT.md](docs/FORWARD_RESEARCH_REPORT.md) — форвард-тесты, Small Capital Challenge, новые источники (этап 19)
* [docs/WORKLOG.md](docs/WORKLOG.md) — журнал работ и результаты всех проверок
