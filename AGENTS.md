# Инструкции для агентов — Станция Жора

## Главный принцип продукта (zero-CLI)
«Станция Жора» — коробочное десктопное приложение под **macOS**, **Windows** и **Linux** для обычных пользователей, которые **никогда не открывают консоль/терминал**.

- **Чиним продукт, а не локальное окружение.** Запрещено закрывать баги или проблемы советами вроде «выполни команду в терминале», `ssh-keygen -R`, ручного редактирования `~/.ssh/known_hosts`, ручного перезапуска скриптов на колонке и т. п.
- **Колонка разработчика — это только тестовый стенд, а не цель правок.** Всегда исходить из сценария: на входе у обычного пользователя стоковая неперепрошитая Яндекс Станция, он просто открывает приложение «Станция Жора» и жмёт кнопки в UI («Превратить в Жору», «Загрузить в колонку», «Войти в Spotify» и т. д.), и всё должно заработать само.
- **Запрещено пропихивать конфиги, бинарники или фиксы на колонку скриптами в обход UI приложения** (кроме read-only чтения логов/диагностики или прямой просьбы пользователя задеплоить). Любое исправление должно доходить до колонки штатным путём через само приложение — иначе маскируются баги продукта.
- Каждая проблема окружения должна решаться в коде и/или UI приложения так, чтобы работать **из коробки у всех пользователей**.

## Самовосстановление и UX
- **Инфраструктурные сбои чиним автоматически в коде:** смена SSH host key колонки (после сброса, перепрошивки, смены устройства или DHCP), протухший SSH ControlMaster-сокет, занятые локальные порты, смена IP станции.
- **Действия, которые реально должен выполнить пользователь** (например, один раз выбрать колонку в Spotify Connect), должны ясно и дружелюбно сообщаться **в интерфейсе приложения и/или голосом на колонке** — без технических терминов и кодов (`exit code 255`, `CalledProcessError`, `known_hosts`, стектрейсов).

## Кроссплатформенность и безопасность
- Код должен работать на macOS, Windows и Linux:
  - null-файл для SSH: `NUL` на Windows (`os.name == "nt"`), `/dev/null` на macOS/Linux;
  - без SSH `ControlMaster` на Windows;
  - короткие пути Unix-сокетов (`ControlPath`) под 104-байтный лимит macOS, уникальные для пары `user@host:port`.
- Никаких секретов, токенов, личных IP-адресов, путей или корпоративных названий в коде, тестах и документации.
- В логах и UI все секреты маскируются через `zhora_config.redact_secrets`.

## Архитектура и режимы работы
- Два режима работы колонки:
  - `copilot` — ПК выступает мостом (LLM, интеграции, управление компьютером, VPN ПК).
  - `standalone` — приоритетный автономный режим (протестирован на Яндекс Станции Мини 2): единый Go-бинарник `zhora-standalone` работает прямо на колонке 24/7.
    - HTTP-эндпоинт: `http://127.0.0.1:8787` (OpenAI-compatible `/v1/chat/completions`, `quasar-bridge` ходит на loopback).
    - Автозапуск: `/etc/init.d/S98zhora-standalone`; лог: `/tmp/zhora-standalone.log`.
    - Конфиг: `/data/opt/zhora-standalone/config.json` (права `0600`).
    - Бинарник: `/bkupgrade/data/local/opt/zhora-standalone/zhora-standalone` (при наличии `/bkupgrade/data`), иначе `/data/opt/zhora-standalone/zhora-standalone`.
- В `standalone`-режиме десктопный `tg_voice_bot` отключается в `zhora_daemon.py`; двусторонний Telegram-бот (текст + голосовые через нативный `audio/ogg` в Gemini, без эха расшифровки) крутится прямо на колонке (`standalone/internal/telegram/bot.go`).
- Локальный Whisper (`pywhispercpp`, `av`, `ggml-*`) полностью выпилен — голосовые обрабатываются через Gemini.

## Автономный движок (`standalone/`)
- **Встроенный VPN (`standalone/internal/vpn/`):** поддержка VLESS/VMess/Trojan/Shadowsocks (Outline)/SOCKS5, а также WireGuard и AmneziaWG (`awgnet/`). Локальный прокси на `127.0.0.1:10808`. На стороне провижионера работает авторазвёртывание `https://` и `ssconf://` подписок и проверка прямо на колонке (`_test_vpn_on_station`). На холодном старте `waitForNetworkAndClock` в `standalone/cmd/zhora-standalone/main.go` ждёт сеть и NTP (на колонке часы могут стартовать с 1970 года).
- **LLM-прокси (`standalone/internal/llm/proxy.go`):**
  - Gemini 3.x OpenAI-compatible API — обязательно сохранять `extra_content` (`thought_signature`) в сообщениях между раундами tool calls, иначе Gemini отвечает `HTTP 400`.
  - `sanitizeModelReply` вырезает фейковые JSON-блоки (`{"action": ..., "parameters": {}}`), если модель вдруг выдала их текстом.
  - `buildSystemPrompt` перечисляет подключённые интеграции (`EnabledIntegrations()`) и жёстко запрещает выдумывать задачи/ключи, встречи и ссылки; для отправки плана/списка задач в Telegram требует вызывать `send_workday_plan`.
- **Инструменты (`standalone/internal/tools/`):**
  - Погода (`tools.go`, Open-Meteo `forecast_days=2` с кэшем на сегодня и завтра), курсы ЦБ РФ, новости (Google News RSS), поиск (DDG Lite + фолбэки), локальные заметки/напоминания (`notes.json`, `reminders.json`), Spotify (`soloist ctl` + Web API), `telegram_send` / `telegramSendHTML` (с `disable_web_page_preview: true`), память недавних ссылок `RememberLinks`.
  - Интеграции (`integrations.go`): чистый Go ICS-парсер (в `main.go` подключён `_ "time/tzdata"`, т. к. на Buildroot нет `/usr/share/zoneinfo`; лимит загрузки 4 МБ через `doGETWithLimit`; поддержка `UID` + `RECURRENCE-ID` и fast-forward старых `RRULE`), Яндекс Трекер (read-only) и GitLab (read-only).
  - Дайджест (`digest.go`): Go-порт `morning_digest.py` — инструмент `send_workday_plan` (`today` / `tomorrow`, спринт пн–вс, `daily_hours`, упаковка с учётом встреч, погода, заметки, HTML-ссылки на задачи и созвоны, чанкинг по `3850` символов).
  - **Умный подбор музыки (`music.go`, `music_taste.go`):** сбор истории из `soloist.log` в `spotify_history.json` (супер-лайки по ≥90% или росту громкости ≥+10%, быстрые скипы, `time_slot`), авто-разворот волны при 2 скипах подряд, фоновый `taste_dna.json` (пересобирается при появлении свежей OAuth-библиотеки), контекст дня (время суток, погода, календарь), плавная BPM-дуга из Deezer, бесконечная подкачка волны и локальный fast-path для голоса (Spotify работает в фоне и не упирается в 15-сек окно прошивки).
  - **Spotify OAuth PKCE в 1 клик (`zhora_daemon.py`, `desktop/renderer/app.js`):** для частичных обновлений конфига использовать **только** `ZC.update_config(patch)` (не `ZC.save_config`, который сливает только с `DEFAULT_CONFIG` и затирает остальные секции).
  - `SelectForQuery`: `calendar_schedule` подключается всегда при включённом календаре; `tracker_my_tasks` и `send_workday_plan` подключаются всегда при включённом Трекере (чтобы не промахиваться мимо латиницы/разных формулировок вроде `daily`).

## Провижионинг и синхронизация (`provisioner/`)
- Автонастройка колонки без ручного вмешательства в роутер; инструкции сброса с иллюстрациями под конкретные модели колонок.
- У ADB на колонках лимит `A_OPEN` ~4096 байт — длинные команды автоматически стейджатся в `provisioner/zhora_adb.py`.
- Для установки Soloist (`install.sh`) используется `NET_HOST="ya.ru"` и увеличенный таймаут.
- Быстрая синхронизация без полной перепрошивки — `sync_standalone_config_to_station` (кнопка «Загрузить в колонку», `POST /api/station/sync-standalone-config`): пушит `config.json` для `zhora-standalone` (включая `tracker.daily_hours`) и `quasar-bridge`, сверяет `sha256` удалённого `zhora-standalone` с локальным `zhora-standalone-linux-<arch>` и при расхождении автоматически останавливает `S98zhora-standalone`, обновляет бинарник и перезапускает сервис.

## Проверки и сборка после правок
- Полный прогон тестов: `./packaging/.build_venv/bin/python -m unittest discover -s tests -v` (или `./tg_venv/bin/python`, если `.build_venv` отсутствует).
- Быстрый прогон без эмуляционного теста (`tests/test_provisioner_emulation.py`): `./packaging/.build_venv/bin/python -m unittest tests.test_provisioner tests.test_zhora_product -v`.
- При правках в `standalone/` прогонять `cd standalone && go test ./...`.
- При правках JS в `desktop/` проверять синтаксис через `node --check <file>`.
- Быстрая пересборка **только Go-бинарников** (без PyInstaller/DMG): вызвать `ensure_standalone_binaries()` из `packaging/build_engine.py` через `importlib.util.spec_from_file_location` (пакет `packaging` в venv перекрывает локальную папку `packaging/`).
- На обычных итерациях **не собирать полноценный билд** (`build_engine.py` / `npm run dist:*`) — после проверок сразу запускать или перезапускать приложение в debug-режиме (`cd desktop && npm start`).
- У `desktop/main.js` включён single-instance lock: если запущено установленное `/Applications/Станция Жора.app`, `cd desktop && npm start` сразу завершится — перед debug-запуском нужно закрыть `.app`.
- Полную пересборку движка (`./packaging/.build_venv/bin/python packaging/build_engine.py`) и десктопной сборки (`cd desktop && CSC_IDENTITY_AUTO_DISCOVERY=false npm run dist:mac`, `npm run dist:win`, `npm run dist:linux`) выполнять **только по прямой просьбе пользователя или перед релизом**. На macOS флаг `CSC_IDENTITY_AUTO_DISCOVERY=false` нужен, чтобы `electron-builder` не зависал на запросе Keychain (подпись выполняется ad-hoc в `afterPack`).
