# CopyTrade — Project Structure

## Root

```
CopyTrade/
├── STRUCTURE.md              ← этот файл
├── pyproject.toml            ← зависимости, настройки проекта
├── Dockerfile                ← один образ для всех компонентов
├── docker-compose.yml        ← локальная разработка (PG, Redis, app)
├── .env.example              ← пример переменных окружения
├── .gitignore
├── Makefile                  ← команды: make test, make run, make build
├── README.md
│
├── src/                      ← Python backend
├── panel/                    ← Vue3 frontend
├── tests/                    ← тесты
└── migrations/               ← миграции БД
```

---

## src/ — Python backend

```
src/
├── __init__.py
│
├── common/                       ← общий код (используют все компоненты)
│   ├── __init__.py
│   ├── config.py                 ← Pydantic Settings, загрузка .env
│   ├── models.py                 ← SQLAlchemy модели (все таблицы)
│   ├── database.py               ← async engine, session factory
│   ├── redis.py                  ← async Redis client, connection pool
│   ├── crypto.py                 ← AES-256-GCM encrypt/decrypt ключей
│   ├── signer.py                 ← EIP-712 подпись ордеров Hyperliquid
│   ├── hl_client.py              ← httpx клиент к Hyperliquid REST API
│   └── schemas.py                ← Pydantic схемы (task, result, API response)
│
├── coordinator/                  ← мозг системы (1 сервер)
│   ├── __init__.py
│   ├── main.py                   ← точка входа, запуск всех задач
│   ├── master_listener.py        ← WebSocket: слушает fills мастера
│   ├── task_generator.py         ← создаёт задачи для воркеров
│   ├── result_consumer.py        ← читает результаты, пишет в БД
│   ├── balance_poller.py         ← обновляет балансы фолловеров
│   ├── position_sync.py          ← проверяет drift позиций
│   ├── nonce_manager.py          ← выдаёт nonces через Redis atomic
│   ├── cache_sync.py             ← синхронизация Redis кеша из БД (60 сек)
│   └── webhook_sender.py         ← шлёт webhook коробке (пачкой)
│
├── worker/                       ← тупой исполнитель (N серверов)
│   ├── __init__.py
│   ├── main.py                   ← точка входа, BRPOP loop
│   └── executor.py               ← calc size → decrypt → sign → POST → result
│
└── api/                          ← FastAPI сервер + Vue3 static
    ├── __init__.py
    ├── main.py                   ← FastAPI app, mount static, CORS
    ├── deps.py                   ← зависимости (auth, db session, redis)
    ├── auth.py                   ← JWT токены, роли (admin/trader)
    └── routes/
        ├── __init__.py
        ├── followers.py          ← CRUD фолловеров
        ├── masters.py            ← управление мастерами
        ├── trades.py             ← история сделок, sync endpoint
        ├── stats.py              ← статистика по боксу
        ├── boxes.py              ← управление коробками
        ├── health.py             ← статус системы, воркеры, очередь
        └── trading.py            ← ордера трейдера (терминал)
```

---

## panel/ — Vue3 frontend

```
panel/
├── package.json
├── vite.config.ts
├── tsconfig.json
├── index.html
│
└── src/
    ├── main.ts                   ← точка входа Vue
    ├── App.vue                   ← корневой компонент
    │
    ├── router/
    │   └── index.ts              ← роуты с guard по роли
    │
    ├── stores/                   ← Pinia stores
    │   ├── auth.ts               ← авторизация, JWT
    │   ├── followers.ts          ← данные фолловеров
    │   └── trading.ts            ← данные трейдинга
    │
    ├── api/
    │   └── client.ts             ← axios/fetch обёртка для API
    │
    ├── layouts/
    │   ├── AdminLayout.vue       ← layout для администратора
    │   └── TraderLayout.vue      ← layout для трейдера
    │
    ├── views/
    │   ├── Login.vue             ← общий вход
    │   │
    │   ├── admin/                ← страницы администратора
    │   │   ├── Dashboard.vue     ← общая статистика, воркеры
    │   │   ├── Followers.vue     ← список, добавление, управление
    │   │   ├── Boxes.vue         ← управление коробками
    │   │   ├── Masters.vue       ← управление мастерами
    │   │   ├── Trades.vue        ← история всех сделок
    │   │   └── Settings.vue      ← настройки системы
    │   │
    │   └── trader/               ← страницы трейдера
    │       ├── Terminal.vue      ← торговый терминал (open/close)
    │       ├── Positions.vue     ← открытые позиции
    │       └── History.vue       ← история сделок трейдера
    │
    └── components/               ← переиспользуемые компоненты
        ├── PriceDisplay.vue      ← отображение цены
        ├── OrderForm.vue         ← форма ордера
        ├── PositionRow.vue       ← строка позиции
        ├── FollowerCard.vue      ← карточка фолловера
        ├── StatusBadge.vue       ← бейдж статуса
        └── Pagination.vue        ← пагинация
```

---

## tests/ — Тесты

```
tests/
├── conftest.py                   ← фикстуры: fake redis, test db, test client
│
├── common/
│   ├── test_config.py            ← загрузка конфига, валидация
│   ├── test_crypto.py            ← encrypt/decrypt ключей
│   ├── test_signer.py            ← EIP-712 подпись
│   ├── test_hl_client.py         ← mock HTTP к Hyperliquid
│   └── test_models.py            ← создание записей в БД
│
├── coordinator/
│   ├── test_master_listener.py   ← парсинг fills, dedup, reconnect
│   ├── test_task_generator.py    ← calc size, lot rounding, filtering
│   ├── test_result_consumer.py   ← batch write, retry
│   ├── test_nonce_manager.py     ← atomic nonce allocation
│   ├── test_cache_sync.py        ← фильтрация expired/inactive
│   └── test_balance_poller.py    ← mock REST, batch update
│
├── worker/
│   ├── test_executor.py          ← pre-check balance, sign, mock POST
│   └── test_worker.py            ← main loop, heartbeat, error handling
│
├── api/
│   ├── test_followers.py         ← CRUD, validation, auth
│   ├── test_trades.py            ← pagination, sync cursor
│   ├── test_health.py            ← system status
│   └── test_auth.py              ← JWT, roles (admin vs trader)
│
└── e2e/
    └── test_full_cycle.py        ← master fill → copy → close (mock/testnet)
```

---

## migrations/ — Alembic

```
migrations/
├── alembic.ini
├── env.py
└── versions/
    └── 001_initial.py            ← первая миграция (все таблицы)
```

---

## Docker

```
# Один образ, три команды запуска:

# Координатор:
docker run copytrade python -m coordinator.main

# Воркер:
docker run copytrade python -m worker.main

# API + Panel:
docker run -p 8000:8000 copytrade uvicorn api.main:app

# URL:
#   /api/v1/...     → FastAPI routes
#   /panel/...      → Vue3 SPA (static files)
```

---

## Роли

```
admin:
  /panel/dashboard      → статистика, воркеры, очередь
  /panel/followers      → управление фолловерами
  /panel/boxes          → управление коробками
  /panel/masters        → управление мастерами
  /panel/trades         → все сделки
  /panel/settings       → настройки

trader:
  /panel/terminal       → торговый терминал
  /panel/positions      → открытые позиции
  /panel/history        → своя история сделок
```

---

## Переменные окружения (.env.example)

```
# Hyperliquid
HYPERLIQUID_NETWORK=mainnet        # mainnet / testnet
MOCK_MODE=false                     # true для разработки без биржи

# PostgreSQL
DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/copytrade

# Redis / Valkey
REDIS_URL=redis://localhost:6379

# Шифрование
ENCRYPTION_KEY=64-hex-chars-here    # 32 bytes hex для AES-256

# API
API_HOST=0.0.0.0
API_PORT=8000
JWT_SECRET=your-jwt-secret-here

# Воркер
WORKER_CONCURRENCY=100              # concurrent запросов к бирже
WORKER_ID=worker-1                  # уникальный ID

# Координатор
RESULT_BATCH_SIZE=500               # batch write размер
BALANCE_POLL_INTERVAL=300           # секунды (5 мин)
CACHE_SYNC_INTERVAL=60             # секунды
SLIPPAGE_BPS=50                     # default slippage basis points

# Webhook
WEBHOOK_FLUSH_INTERVAL=5           # секунды

# Telegram (admin alerts)
TG_BOT_TOKEN=
TG_ADMIN_CHAT_ID=
```