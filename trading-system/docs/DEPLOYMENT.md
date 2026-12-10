# Развёртывание на VPS с нуля

Инструкция для Ubuntu 22.04/24.04. Результаты последней проверки приведены в [отчёте этапа 20](PAPER_READINESS_REPORT.md).

## 0. Что понадобится

* VPS: Ubuntu 22.04/24.04, 2 vCPU, 4 ГБ RAM, 30 ГБ диска (минимум 2 ГБ RAM).
* Домен с A-записью на IP сервера (для сертификата Let's Encrypt). Без домена — `DOMAIN=localhost` и самоподписанный сертификат Caddy.
* Paper Trading использует публичные данные OKX. Ключи требуются только для отдельной проверки OKX Demo.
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
git clone --single-branch --branch claude/autonomous-trading-system-dwftys https://github.com/mariwechka/mariwe4ka.git ~/ats
cd ~/ats/trading-system
```

## 3. Секреты (`.env`)

```bash
python3 deployment/init_paper_env.py
chmod 600 .env
install -d -m 0700 deployment/backups
deployment/check_secrets.sh
```
Скрипт создаёт файл с правами 0600, генерирует пароль PostgreSQL и JWT-секрет и сохраняет scrypt-хэш введённого пароля панели. Укажите `DOMAIN` и `ACME_EMAIL`. Оставьте `LIVE_TRADING_ALLOWED=false`, `HARD_MAX_LEVERAGE=1` и пустые `EXCHANGE_API_*`. Для Paper оставьте `TESTNET_*` пустыми. Токен и разрешённые ID Telegram задаются только при подключении бота.

Docker передаёт значения из `.env` как переменные окружения. Доступ к Docker и учётной записи владельца файла даёт доступ к этим значениям. Храните резервную копию `.env` отдельно в зашифрованном хранилище. Для проверки синтаксиса используйте `docker compose … config --quiet`, чтобы не выводить подставленные значения.

## 4. Запуск

```bash
alias dc='docker compose -f deployment/docker-compose.yml --env-file .env'
dc build
dc up -d                     # postgres, redis, api, worker, research, web (Caddy), autoheal, backup
dc --profile telegram up -d  # если нужен Telegram-бот
dc ps
curl --fail --silent https://trade.example.com/api/health
```

Откройте `https://DOMAIN`, войдите (`ADMIN_USERNAME` / ваш пароль). Вверху панели — баннер PAPER.

Что делает Compose:
* `restart: unless-stopped` + `systemctl enable docker` — автозапуск после перезагрузки и после падения процесса;
* `autoheal` перезапускает помеченные контейнеры API, worker и research при `unhealthy`. Worker считается нездоровым, если его heartbeat в БД старше 90 с. Доступ autoheal к сокету Docker даёт полномочия администратора Docker.
* логи — json-file, 5 × 10 МБ на контейнер;
* Postgres/Redis/API наружу не публикуются, только Caddy на 80/443;
* `backup` — ежесуточный `pg_dump` в `deployment/backups/`, хранение 14 дней (`BACKUP_KEEP_DAYS`).
* `research` — круглосуточный исследовательский процесс (Strategy Research Lab): докачивает историю OKX, раз в `RESEARCH_REFRESH_DAYS` перепроверяет все стратегии, пишет отчёт `data/reports/research_latest.md` в том `ats_data`. С этапа 19 это автономный агент: раз в час исследовательский цикл (не больше `RESEARCH_MAX_JOBS_PER_CYCLE` гипотез, по умолчанию 24), каждые 15 с — форвард-тесты и профили Small Capital Challenge на виртуальных счетах по публичному стакану OKX, каждые 30 с — снимок стакана (хранение 60 дней). Healthcheck считает сервис нездоровым, если heartbeat исследовательского цикла старше 3 ч или живого — старше 300 с. Ограничен `RESEARCH_CPUS` (по умолчанию 1 ядро) и 3 ГБ памяти, чтобы не мешать торговому процессу. Первый полный прогон на 2 vCPU занимает несколько часов (скачивание ~1–2 ч + эксперименты). Сам ничего не торгует.
* Схема БД обновляется миграциями Alembic автоматически при старте (`database/migrations`).

Если при запуске сохранён режим Live, worker отзывает старое разрешение и стартует в Paper на паузе. При восстановлении из архива скрипт принудительно задаёт Paper и паузу. Решение о возобновлении Paper принимается после сверки состояния.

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
| Копия бэкапов вне сервера | Зашифрованная копия `deployment/backups/` и нужных файлов из тома `ats_data` |

Для восстановления используйте доверенный архив. Скрипт сначала проверяет архив и импортирует его во временную БД, затем останавливает сервисы, меняет базы местами и возвращает ранее запущенные сервисы. Предыдущая БД сохраняется под именем `ats_previous_…`. После восстановления проверьте ревизию Alembic, heartbeat, открытые позиции и режим Paper на паузе. В архив PostgreSQL не входят Parquet, модели и отчёты из `ats_data`.

## 6. Проверка после развёртывания

1. `dc ps` — сервисы с healthcheck переходят в `healthy`. Внешнему монитору следует проверять HTTP, поля `worker` и `paper_protection` в `/api/health`. В авторизованном `/api/status` поле `protective_quotes` показывает источник, возраст и проблемы по каждому инструменту.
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
   Для этой команды соберите тестовый образ через `dc build --build-arg DEV=1 api`. На аккаунте должны быть только виртуальные средства. Убедитесь, что режим и ключ созданы в OKX Demo, а после запуска проверьте открытые демо-ордера и позиции.
5. Оставьте основной worker в Paper. Сквозные тесты сами создают адаптер Testnet и не требуют переключения worker.

[Документация OKX Demo Trading](https://www.okx.com/docs-v5/en/#overview-demo-trading-services) · [Установка Docker на Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
