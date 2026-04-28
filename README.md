# CopyTrade

B2B copy-trading system for Hyperliquid.

## Quick start

```bash
# Зайти в окружение (каждый раз при открытии терминала)
cd ~/Projects/python/CopyTrade
source venv/bin/activate

# Проверить что всё ок
python --version          # 3.13.5
pip list | head -5        # пакеты установлены

# Выйти из окружения
deactivate
```

## Сервисы (DBngin)

```bash
# Redis → localhost:6379
# PostgreSQL → localhost:5432

# Проверить что работают:
python -c "import socket; s=socket.socket(); s.connect(('localhost',6379)); print('Redis OK'); s.close()"
python -c "import socket; s=socket.socket(); s.connect(('localhost',5432)); print('PG OK'); s.close()"
```

## Команды разработки

```bash
# Запустить тесты
pytest

# Запустить тесты с покрытием
pytest --cov=src

# Линтер (проверка кода)
ruff check src/

# Форматирование кода
ruff format src/

# Type checking
mypy src/

# Установить новый пакет
pip install package-name
pip freeze > requirements.txt    # сохранить версии
```

## Инициализация БД

```bash
# Первый запуск — создать таблицы + superadmin (безопасно повторять)
python scripts/init_db.py
python scripts/init_db.py --admin-email admin@test.com --admin-password admin123

# Сброс БД — УДАЛЯЕТ ВСЁ, пересоздаёт с нуля (только для разработки!)
python scripts/reset_db.py --yes
```

## Запуск компонентов

```bash
# API сервер (таблицы создаются автоматически при старте)
uvicorn src.api.main:app --reload --port 8000

# Vue3 panel (dev mode)
cd panel && npm run dev

# Координатор
python -m src.coordinator.main

# Воркер
python -m src.worker.main
```

## Структура

```
src/common/       ← общий код (config, models, crypto, signer)
src/coordinator/  ← мозг (WS listener, task generator, result consumer)
src/worker/       ← исполнитель (берёт задачу, подписывает, отправляет)
src/api/          ← FastAPI + Vue3 static
panel/            ← Vue3 админка/трейдерский терминал
tests/            ← тесты
migrations/       ← миграции БД
```

## Переменные окружения

```bash
cp .env.example .env
# Отредактировать .env под свои настройки
```

## Инфраструктура (продакшен, Vultr Tokyo)

```
Координатор:   HP AMD 2vCPU/4GB     $24/мес
PostgreSQL:    Managed HP AMD        $18/мес
Valkey:        Managed HP AMD        $18/мес
Workers ×2:    HP AMD 1vCPU/1GB      $12/мес
                                     ────────
Total:                               $72/мес
```