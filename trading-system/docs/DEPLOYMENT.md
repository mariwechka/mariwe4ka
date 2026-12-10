# Развёртывание на VPS с нуля

Проверено в Docker на Linux (весь стек поднимался, healthcheck-и зелёные, HTTPS через Caddy, бэкап, автоперезапуск).
На реальном VPS с публичным доменом не проверялось — шаги ниже стандартные для Ubuntu 22.04/24.04.

## 0. Что понадобится

* VPS: Ubuntu 22.04/24.04, 2 vCPU, 4 ГБ RAM, 30 ГБ диска (минимум 2 ГБ RAM).
* Домен с A-записью на IP сервера (для сертификата Let's Encrypt). Без домена — `DOMAIN=localhost` и самоподписанный сертификат Caddy.
* Для testnet/live — API-ключи биржи **только с правом торговли**, без вывода (см. [ADAPTERS.md](ADAPTERS.md)).
* Для Telegram — токен бота от @BotFather и ваш числовой user id (например, от @userinfobot).

## 1. Подготовка сервера (root)

```bash
ssh root@SERVER_IP
adduser trader && usermod -aG sudo trader
mkdir -p /home/trader/.ssh && cp ~/.ssh/authorized_keys /home/trader/.ssh/ && chown -R trader: /home/trader/.ssh
```

Отключите вход по паролю и под root в `/etc/ssh/sshd_config`:
```
PermitRootLogin no
PasswordAuthentication no
```
`systemctl restart ssh` — **сначала** проверьте в другом окне, что `ssh trader@SERVER_IP` по ключу работает.

Скопируйте и запустите скрипт подготовки (Docker, ufw 22/80/443, fail2ban, автообновления безопасности, NTP):
```bash
sudo bash install_ubuntu.sh
sudo usermod -aG docker trader   # перелогиньтесь после этого
```

## 2. Код

```bash
git clone https://github.com/<you>/<repo>.git ~/ats
cd ~/ats/trading-system
```

## 3. Секреты (`.env`)

```bash
cp .env.example .env && chmod 600 .env
```
Заполните:

| Переменная | Как получить |
|---|---|
| `POSTGRES_PASSWORD` и тот же пароль в `DATABASE_URL` | `openssl rand -hex 24` |
| `JWT_SECRET` | `openssl rand -hex 32` (обязательно ≥32 символов, иначе API не стартует) |
| `ADMIN_PASSWORD_HASH` | после сборки образа: `docker compose -f deployment/docker-compose.yml --env-file .env run --rm --no-deps api python -m backend.auth 'ваш-длинный-пароль'` |
| `DOMAIN` | ваш домен |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_IDS` | по желанию |
| `TESTNET_*` | ключи OKX Demo Trading, по желанию |
| `EXCHANGE_API_*` | **не заполняйте**, пока не пройдёте [LIVE_READINESS.md](LIVE_READINESS.md) |

`LIVE_TRADING_ALLOWED=false` и `HARD_MAX_LEVERAGE=1` оставьте как есть. `.env` в Git не попадает (`.gitignore`).

## 4. Запуск

```bash
alias dc='docker compose -f deployment/docker-compose.yml --env-file .env'
dc build
dc up -d                     # postgres, redis, api, worker, research, web (Caddy), autoheal, backup
dc --profile telegram up -d  # если нужен Telegram-бот
dc ps                        # все сервисы должны стать healthy за ~1 мин
curl -s https://$DOMAIN/api/health
```

Откройте `https://DOMAIN`, войдите (`ADMIN_USERNAME` / ваш пароль). Вверху панели — баннер PAPER.

Что делает Compose:
* `restart: unless-stopped` + `systemctl enable docker` — автозапуск после перезагрузки и после падения процесса;
* `autoheal` перезапускает контейнеры с healthcheck `unhealthy` (worker считается нездоровым, если его heartbeat в БД старше 90 с);
* логи — json-file, 5 × 10 МБ на контейнер;
* Postgres/Redis/API наружу не публикуются, только Caddy на 80/443;
* `backup` — ежесуточный `pg_dump` в `deployment/backups/`, хранение 14 дней (`BACKUP_KEEP_DAYS`).
* `research` — круглосуточный исследовательский процесс (Strategy Research Lab): докачивает историю OKX, раз в `RESEARCH_REFRESH_DAYS` перепроверяет все стратегии, пишет отчёт `data/reports/research_latest.md` в том `ats_data`. С этапа 19 это автономный агент: раз в час исследовательский цикл (не больше `RESEARCH_MAX_JOBS_PER_CYCLE` гипотез, по умолчанию 24), каждые 15 с — форвард-тесты и профили Small Capital Challenge на виртуальных счетах по публичному стакану OKX, каждые 30 с — снимок стакана (хранение 60 дней). Healthcheck считает сервис нездоровым, если heartbeat исследовательского цикла старше 3 ч или живого — старше 300 с. Ограничен `RESEARCH_CPUS` (по умолчанию 1 ядро) и 3 ГБ памяти, чтобы не мешать торговому процессу. Первый полный прогон на 2 vCPU занимает несколько часов (скачивание ~1–2 ч + эксперименты). Сам ничего не торгует.
* Схема БД обновляется миграциями Alembic автоматически при старте (`database/migrations`).

После рестарта worker **никогда** не включает live самостоятельно, если разрешение отозвано, сработал breaker/kill switch или не проходит любая проверка — он падает в paper.

## 5. Повседневная эксплуатация

| Задача | Команда |
|---|---|
| Логи | `dc logs -f --tail 200 worker` |
| Статус | `dc ps`, панель → Dashboard / Settings (ресурсы, алерты), `/status` в Telegram |
| Ручной бэкап | `dc exec backup /bin/sh /backup.sh` |
| Восстановление | `deployment/restore.sh deployment/backups/ats-….sql.gz` |
| Обновление | `deployment/update.sh` — бэкап → `git pull` → сборка → тесты внутри нового образа → перезапуск; при падении тестов старые контейнеры продолжают работать |
| Экстренная остановка | панель → Risk → Kill switch, или `/stop` в Telegram (двойное подтверждение), или `dc stop worker` |
| Проверка хранения секретов | `deployment/check_secrets.sh` (права `.env` 600, не в Git и не в истории, JWT/хэш пароля, плечо) |
| Отчёт исследований | `dc exec research cat /app/data/reports/research_latest.md` или панель → Research Lab |
| Копия бэкапов вне сервера | `rsync`/`rclone` каталога `deployment/backups/` — настройте сами, на сервере хранится только локальная копия |

## 6. Проверка после развёртывания

1. `dc ps` — всё `healthy`.
2. Панель открывается по HTTPS, без входа `/api/dashboard` отдаёт 401.
3. Market → свечи и стакан обновляются; Dashboard → решения появляются на закрытии каждой 15m-свечи (чаще всего HOLD — это нормально).
4. Risk → Kill switch → статус «stopped»; Reset (нужен пароль) → paused; Resume → running.
5. `dc restart worker` — режим остаётся PAPER, позиции восстанавливаются.

## 7. Testnet (OKX Demo Trading)

1. okx.com → Trade → Demo Trading → Personal center → Demo Trading API → создайте ключ с правом **Trade** (без Withdraw), привяжите IP сервера.
2. Впишите в `.env` `TESTNET_API_KEY/SECRET/PASSWORD`, `dc up -d`.
3. Панель → Settings → «Check testnet key» (показывает права ключа; ключ с правом вывода не проходит проверку готовности).
4. Сквозная проверка OKX Demo Trading (баланс, уровень комиссий, лимитный ордер с поиском по client id и отменой, защита от дубля client id, рыночная покупка минимального объёма с биржевым OCO стоп-лосс/тейк-профит, закрытие с отменой OCO, сверка):
   ```bash
   dc run --rm --no-deps -e RUN_DEMO_TESTS=1 api python -m pytest -v tests/test_okx_demo.py
   ```
   Все 4 теста должны пройти. Если OKX отклонит OCO на споте с ошибкой `tdMode`, проверьте режим счёта (Settings → Account mode: «Spot mode» использует `tdMode=cash`).
5. Settings → «Check testnet readiness», затем переключите режим на Testnet.

Testnet-режим из среды разработки **не проверялся** (нет demo-ключей): тесты подготовлены, но не запускались — см. [WORKLOG.md](WORKLOG.md).
