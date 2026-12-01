# Anti-link Telegram bot

Модератор для Telegram-групп на Python 3.11+ и aiogram 3 (long polling).
Бот молча удаляет сообщения со ссылками и пересланные сообщения и ничего не
пишет в группу. Банов и мутов нет — только удаление. Об удалениях бот
уведомляет админов в личку.

## Что удаляется

- любая пересылка (`forward_origin`);
- ссылки в тексте и подписи: entities `url`, `text_link` (скрытая ссылка);
- inline-кнопки с `url`, `login_url`, `web_app`;
- ссылки, которые Telegram не распознал: `http(s)://`, `ftp://`, `www.`,
  `t.me/...`, `tg://`, а также домены `site.com`, `site.ru`, `site[.]com`,
  `site (.) com` и т.п.;
- предпросмотр ссылки (`link_preview_options.url`).

`@username` по умолчанию не удаляется. Включить можно `DELETE_MENTIONS=true`
в `.env`.

Не трогаются: сообщения админов и владельца группы, анонимные админы
(от имени группы), автопересылки из связанного канала, сервисные сообщения,
сообщения самого бота и сообщения админов бота (`ADMIN_IDS`). Те же правила
действуют для отредактированных сообщений.

## Режимы

- **DRY RUN** (`DRY_RUN=true` в `.env` при первом запуске): бот ничего не
  удаляет, а присылает админам уведомления «удалил бы». Переключается
  командой `/dryrun on|off`; состояние хранится в `data/state.json` и
  переживает перезапуск.
- **Пауза** (`/pause`, `/resume`): удаление и уведомления об удалениях
  отключаются, бот продолжает работать и обслуживать команды.
- **Сводки**: если за 60 секунд больше 5 удалений, вместо потока отдельных
  сообщений приходит одна сводка с топом нарушителей и примерами. Лимит —
  не больше 20 уведомлений в минуту на админа.

## Установка

```bash
cd /home/ubuntu
git clone https://github.com/jxayrulayevc-stack/Telegram-Anti-flood.git antilink-bot
cd antilink-bot
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
nano .env
```

Заполните `.env`:

```dotenv
BOT_TOKEN=токен_из_@BotFather
ADMIN_IDS=ваш_telegram_id,второй_id
DELETE_MENTIONS=false
DRY_RUN=true
LOG_LEVEL=INFO
```

`.env` нельзя коммитить: он уже в `.gitignore`. Токен нигде не логируется.

Первый запуск вручную:

```bash
cd /home/ubuntu/antilink-bot
source venv/bin/activate
python -m bot.main
```

## Порядок добавления бота в группу

1. Сначала запустите бота (вручную или через systemd).
2. Добавьте бота в группу **с аккаунта из `ADMIN_IDS`**.
3. Выдайте боту администратора и право **«Удаление сообщений»**.
4. Бот пришлёт в личку подтверждение «готов к работе».

Если бота добавил не админ (или анонимный админ, или это канал), бот сразу
выходит и присылает админам только числовой `chat_id` и причину. Если бота
добавили, пока он был выключен, при первом апдейте из незарегистрированной
группы он также выйдет — просто добавьте его заново при работающем боте.

Рекомендуется в @BotFather выполнить `/setprivacy` → **Disable** для этого
бота. В статусе администратора группы бот и так получает все сообщения, но
privacy mode полезно отключить, чтобы не зависеть от выдачи прав.

Бот поддерживает несколько групп. В `data/chats.json` хранятся только
числовые `chat_id`, названия групп не сохраняются. При превращении группы в
супергруппу `chat_id` обновляется автоматически.

## Команды (только в личке, только `ADMIN_IDS`)

- `/start` — краткая справка и текущий режим;
- `/status` — группы, права бота, пауза, dry-run, счётчики;
- `/pause` — пауза удалений и уведомлений об удалениях;
- `/resume` — снять паузу;
- `/dryrun on|off` — включить/выключить режим проверки.

Остальным пользователям бот в личке не отвечает.

## systemd

Готовые unit-файлы лежат в `deploy/` и рассчитаны на
`/home/ubuntu/antilink-bot` и пользователя `ubuntu`. Если путь другой,
поправьте `WorkingDirectory`, `EnvironmentFile`, `ExecStart`.

```bash
sudo cp deploy/antilink-bot.service /etc/systemd/system/
sudo cp deploy/antilink-bot-failure.service /etc/systemd/system/
sudo chmod +x /home/ubuntu/antilink-bot/scripts/notify_failure.sh
sudo systemctl daemon-reload
sudo systemctl enable --now antilink-bot
```

Проверка:

```bash
systemctl status antilink-bot --no-pager
journalctl -u antilink-bot -f
```

Сервис запускается от обычного пользователя `ubuntu`, `Restart=always`,
автозапуск при старте сервера. Если бот падает и не может перезапуститься
(исчерпан `StartLimitBurst`), срабатывает `OnFailure=antilink-bot-failure.service`;
отдельная oneshot-служба отправляет админам сообщение через Bot API (`curl`,
токен берётся из `EnvironmentFile`).

## Обновление

```bash
cd /home/ubuntu/antilink-bot
git pull
source venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart antilink-bot
systemctl status antilink-bot --no-pager
```

## Логи и данные

- `logs/bot.log` — ротация 5 МБ × 5, плюс stdout для `journalctl`;
- текст сообщений в логах обрезается до 200 символов;
- `data/chats.json` — массив числовых `chat_id`;
- `data/state.json` — пауза, dry-run и счётчики.

Файлы `data/`, `logs/` и `.env` не попадают в git. SQL не используется.

## Тесты

```bash
source venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

Покрыты: ссылки и скрытые ссылки, кнопки, пересылки, домены без протокола,
ложные срабатывания («т.е.», «1.5»), исключения (админ, анонимный админ,
автопересылка), регистрация групп, добавление чужим/анонимным админом,
незарегистрированный чат, миграция `chat_id`, 100 сообщений подряд с
агрегацией уведомлений.

## Структура

```
bot/
  main.py          — запуск, polling, error handler
  config.py        — .env
  detector.py      — чистые правила проверки сообщений
  admin_cache.py   — кэш get_chat_member на 60 секунд
  notifier.py      — очередь, сводки, лимиты, экранирование
  handlers.py      — модерация, жизненный цикл групп, команды
  middleware.py    — отсечение незарегистрированных чатов
  storage.py       — JSON-хранилище
  context.py       — общие зависимости и leave-guard
  logging_setup.py — ротация логов
  utils.py         — обрезка текста и время
data/              — chats.json, state.json (в gitignore)
logs/              — bot.log (в gitignore)
tests/             — pytest
deploy/            — systemd units
scripts/           — notify_failure.sh
```

## Ограничения

- Telegram не отдаёт историю: бот видит только новые сообщения после выдачи
  прав администратора.
- Нужно право «Удаление сообщений». Если его нет, бот пришлёт уведомление
  (не чаще раза в 10 минут).
- Если админ заблокировал бота или не нажал `/start`, уведомление не
  доставится; бот помечает это в логе и не ретраит бесконечно.
