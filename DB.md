users — пользователи панели
├── id                      — автоинкремент
├── email                   — логин для входа, уникальный
├── password_hash           — bcrypt хеш пароля
├── role                    — admin / trader
├── name                    — имя пользователя
├── status                  — active / disabled
├── created_at              — дата создания

masters — стратегии трейдеров
├── id                      — автоинкремент
├── user_id                 — FK → users, кто управляет
├── name                    — название стратегии
├── wallet_address          — 0x... основной кошелёк
├── agent_address           — 0x... agent wallet
├── agent_key_encrypted     — AES-256 зашифрованный приватный ключ
├── agent_key_expires_at    — когда ключ истекает (180 дней)
├── status                  — active / disabled
├── deposit                 — минимальный депозит для фолловера USD
├── leverage                — на каком плече торгует
├── profit                  — % от прибыли фолловера

boxes — коробки (B2B клиенты)
├── id                      — автоинкремент
├── name                    — название проекта
├── url                     — webhook URL для отправки данных
├── token                   — API токен для доступа, уникальный
├── status                  — active / disabled
├── slots                   — доступные слоты, минус за активацию

box_masters — доступ коробки к мастерам
├── id                      — автоинкремент
├── box_id                  — FK → boxes
├── master_id               — FK → masters
├── status                  — active / disabled
├── UNIQUE(box_id, master_id)

terminals — подключения фолловеров к мастерам
├── id                      — автоинкремент
├── box_id                  — FK → boxes, чья коробка
├── master_id               — FK → masters, кого копирует
├── wallet_address          — 0x... кошелёк фолловера
├── agent_address           — 0x... agent wallet фолловера
├── agent_key_encrypted     — AES-256 зашифрованный приватный ключ
├── agent_key_expires_at    — когда ключ истекает
├── subscription_expires_at — когда подписка истекает
├── status                  — active / disabled / error
├── amount                  — сколько выделил на копирование USD
├── ratio                   — множитель позиции
├── balance                 — текущий баланс на Hyperliquid
├── margin_used             — сколько в марже
├── error_count             — счётчик ошибок подряд
├── last_error              — текст последней ошибки
├── last_error_at           — когда была ошибка
├── last_balance_update     — когда обновляли баланс
├── created_at              — дата создания
├── updated_at              — дата обновления

master_orders — сделки мастера (из WebSocket userFills)
├── id                      — автоинкремент
├── master_id               — FK → masters
├── tid                     — bigint, Hyperliquid trade ID
├── oid                     — bigint, Hyperliquid order ID
├── coin                    — "BTC"
├── side                    — "B" / "A"
├── direction               — "Open Long" / "Close Long" / "Open Short" / "Close Short"
├── size                    — размер позиции
├── price                   — цена исполнения
├── leverage                — плечо (из кеша позиций мастера)
├── start_position          — позиция до сделки
├── closed_pnl              — PnL при закрытии
├── fee                     — комиссия
├── fee_token               — "USDC"
├── hash                    — tx hash
├── hl_time                 — timestamp от Hyperliquid
├── crossed                 — true/false (taker/maker)
├── created_at              — наше время получения
├── UNIQUE(master_id, tid)

terminal_orders — копии сделок для терминалов
├── id                      — автоинкремент
├── master_order_id         — FK → master_orders
├── terminal_id             — FK → terminals
├── status                  — filled / failed / skipped
├── coin                    — "BTC"
├── side                    — "B" / "A"
├── direction               — "Open Long" / "Close Long"
├── size                    — запрошенный размер (с ratio)
├── filled_size             — реально заполнился
├── price                   — цена заполнения
├── master_price            — цена мастера (для slippage)
├── leverage                — плечо (копия мастера)
├── slippage_bps            — разница в basis points
├── fee                     — комиссия
├── closed_pnl              — PnL при закрытии
├── hl_order_id             — oid от Hyperliquid
├── hash                    — tx hash
├── error_code              — код ошибки если failed/skipped
├── error_message           — текст ошибки
├── latency_ms              — ms от fill мастера до отправки
├── created_at              — дата создания