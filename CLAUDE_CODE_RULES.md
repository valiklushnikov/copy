# CopyTrade — Правила работы с Claude Code

## Роли

```
Архитектор (Claude Chat):  проектирует, даёт команды
Исполнитель (Claude Code): пишет код, создаёт файлы
Заказчик (Олег):           тестирует, одобряет, направляет
```

## Правила для Claude Code

### 1. Не трогай чужие файлы
- Создавай только те файлы, которые указаны в команде
- Если нужно изменить существующий файл — спроси, не меняй сам
- Никогда не удаляй файлы без явного указания

### 2. Каждая команда = тест
- Любой новый файл с кодом → тест к нему
- Тест запускается: `pytest tests/path/test_file.py -v`
- Тест должен проходить БЕЗ запущенных сервисов (mock всё)

### 3. Не тащи лишнего
- Не добавляй пакеты без согласования
- Не меняй requirements.txt / pyproject.toml
- Используй только то что уже установлено

### 4. Стиль кода
- Python 3.13, async/await везде
- Type hints на всех функциях
- Docstrings на публичных функциях
- structlog для логирования, не print
- orjson для JSON, не stdlib json

### 5. Импорты
- Относительные внутри пакета: `from .config import settings`
- Абсолютные между пакетами: `from src.common.config import settings`

### 6. Формат команды для Claude Code

```
ЗАДАЧА: [что сделать — одно предложение]

СОЗДАТЬ ФАЙЛЫ:
  - path/to/file.py — [описание]
  - tests/path/test_file.py — [тест к нему]

КОНТЕКСТ:
  [какие файлы уже существуют и что в них]

ТРЕБОВАНИЯ:
  - [конкретное требование 1]
  - [конкретное требование 2]

ПОСЛЕ ВЫПОЛНЕНИЯ:
  pytest tests/path/test_file.py -v
  [должно быть N passed]
```

## Порядок задач

```
Фаза 1: Scaffold
  1.1  pyproject.toml + структура папок + __init__.py
  1.2  .env.example + src/common/config.py + тест
  1.3  src/common/database.py + тест подключения
  1.4  src/common/redis.py + тест подключения
  1.5  src/common/crypto.py (AES) + тест
  1.6  src/common/signer.py (EIP-712) + тест
  1.7  src/common/models.py (таблицы БД) + тест
  1.8  src/common/hl_client.py (HTTP Hyperliquid) + тест
  1.9  src/common/schemas.py (Pydantic схемы) + тест
  
Фаза 2: Worker
  2.1  src/worker/executor.py + тест
  2.2  src/worker/main.py + тест

Фаза 3: Coordinator
  3.1  src/coordinator/nonce_manager.py + тест
  3.2  src/coordinator/task_generator.py + тест
  3.3  src/coordinator/master_listener.py + тест
  3.4  src/coordinator/result_consumer.py + тест
  3.5  src/coordinator/cache_sync.py + тест
  3.6  src/coordinator/balance_poller.py + тест
  3.7  src/coordinator/webhook_sender.py + тест
  3.8  src/coordinator/main.py + тест

Фаза 4: API
  4.1  src/api/auth.py (JWT) + тест
  4.2  src/api/deps.py + тест
  4.3  src/api/routes/health.py + тест
  4.4  src/api/routes/followers.py + тест
  4.5  src/api/routes/masters.py + тест
  4.6  src/api/routes/trades.py + тест
  4.7  src/api/routes/trading.py + тест
  4.8  src/api/main.py + тест

Фаза 5: Panel (Vue3)
  5.1  panel scaffold (vite, router, stores)
  5.2  Login page
  5.3  Admin dashboard
  5.4  Trader terminal
  ...

Фаза 6: Docker + Deploy
  6.1  Dockerfile
  6.2  docker-compose.yml
  6.3  deploy scripts
```

## Чеклист перед каждой задачей

```
□ Предыдущая задача — тесты зелёные
□ Команда содержит ВСЕ файлы которые нужно создать
□ Контекст описывает существующие файлы
□ Тест не требует внешних сервисов (Redis, PG — мокаем)
□ После выполнения — одна команда pytest для проверки
```

## Как откатить если сломалось

```bash
# Посмотреть что изменилось
git status
git diff

# Откатить всё
git checkout .

# Откатить один файл
git checkout -- path/to/file.py
```

Поэтому ПЕРВОЕ что делаем — git init и коммит после каждой задачи:

```bash
# После каждой успешной задачи:
git add .
git commit -m "1.2: config module + tests"
```