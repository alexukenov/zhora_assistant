<div align="center">
  <img src="website/assets/logo-beaver.png" width="96" alt="Станция Жора" />
  <h1>Станция Жора</h1>
  <p><strong>Твоя колонка. Твоя нейросеть.</strong></p>
  <p>Открытый проект, который позволяет подключить свою модель ИИ к умной колонке. Без подписок, консоли и привязки к компьютеру.</p>
  <p>
    <a href="https://zhora.pro/">Сайт zhora.pro</a> ·
    <a href="https://t.me/zhora_assistant">Telegram-канал</a> ·
    <a href="LICENSE">Лицензия MIT</a>
  </p>
</div>

---

## Что умеет Жора

- **Своя нейросеть и живой диалог** — Gemini и любые OpenAI-совместимые API со своим ключом. Помнит контекст, отвечает по делу, поддерживает выбор голоса, стиля общения и слово активации «Жора».
- **Автономная работа 24/7 (`standalone`)** — единый Go-движок `zhora-standalone` работает прямо на колонке, включённый компьютер не нужен. Режим `copilot` остаётся доступен для сценариев с управлением ПК.
- **Яндекс Музыка и Spotify** — поиск по строчке из припева, подбор потока под погоду, время суток и вкус, живой разговор без остановки музыки.
- **Детский режим `0+`** — один переключатель меняет тон ответов и фильтрует взрослый контент в музыке.
- **Двусторонний Telegram-бот** — принимает текстовые и голосовые сообщения прямо на колонке, присылает заметки, ссылки, напоминания и план дня.
- **Повседневные инструменты** — погода, напоминания, заметки, календарь (`.ics`, только чтение), поиск в интернете, курсы валют; опционально модули Яндекс Трекера и GitLab (выключены по умолчанию, только чтение).
- **Установка без консоли** — десктопное приложение для macOS, Windows и Linux само находит колонку, делает резервную копию, настраивает компоненты и умеет откатить изменения.

---

## Поддерживаемые устройства

- Основная поддержка и тестирование — **Яндекс Станция Мини 2**.
- Колонку в любой момент можно вернуть в заводское состояние откатом в приложении или стандартным сбросом.

---

## Установка и релиз

Готовые установщики для **Windows 10/11 (`.exe`)**, **macOS (`.dmg`)** и **Linux (`AppImage`, `.deb`)** выйдут в GitHub Releases, на [zhora.pro](https://zhora.pro/) и в [Telegram-канале](https://t.me/zhora_assistant).

---

## Структура проекта

| Каталог | Назначение |
| --- | --- |
| `desktop/` | Десктопное приложение на Electron (UI мастера настройки, диагностика, управление колонкой) |
| `standalone/` | Автономный Go-движок `zhora-standalone`, работающий прямо на колонке 24/7 |
| `provisioner/` | Поиск колонки, резервное копирование, настройка, откат и синхронизация конфигов |
| `packaging/` | Сборка Python-движка (PyInstaller) и кросс-компиляция Go-бинарников |
| `website/` | Промо-сайт проекта для `zhora.pro` |
| `tests/` | Автотесты Python-движка, провижионирования и эмуляции сценариев |

---

## Запуск и сборка из исходников

Требуются **Python 3.12+**, **Node.js 20+** и **Go** (версия указана в [standalone/go.mod](standalone/go.mod)).

### Запуск в dev-режиме

```bash
python3 -m venv tg_venv
./tg_venv/bin/pip install -r requirements.txt

./scripts/dev.sh      # macOS / Linux
# .\scripts\dev.ps1   # Windows PowerShell
```

### Тесты

```bash
./tg_venv/bin/python -m unittest discover -s tests -v
cd standalone && go test ./...
```

### Сборка установщиков

```bash
./tg_venv/bin/pip install pyinstaller
./tg_venv/bin/python packaging/build_engine.py

cd desktop
npm install

CSC_IDENTITY_AUTO_DISCOVERY=false npm run dist:mac   # macOS (.dmg)
npm run dist:win                                     # Windows (.exe)
npm run dist:linux                                   # Linux (AppImage, .deb)
```

Автоматическая сборка под macOS, Windows и Linux настроена в [.github/workflows/build-release.yml](.github/workflows/build-release.yml) (запускается по тегам `v*` и вручную).

---

## Приватность и безопасность

- Ключи, токены и история хранятся **только локально** (права `0600` на POSIX), без телеметрии и сторонних серверов.
- Секреты автоматически маскируются в логах.
- Рабочие интеграции (календарь, Яндекс Трекер, GitLab) работают строго в режиме чтения (`read-only`).
- Внешние бинарники и TLS-компоненты стенда не хранятся в репозитории и при необходимости загружаются с проверкой SHA-256 (см. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

---

## Code Signing Policy

Free code signing provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org).

- **Team roles:** Committers and reviewers (`@alexukenov`) review all changes from external contributors (including build and CI scripts). Releases are built exclusively via GitHub Actions from this repository and manually approved by the Approver (`@alexukenov`) prior to signing.
- **Privacy policy:** This program will not transfer any information to other networked systems unless specifically requested by the user (e.g. connecting their own AI provider, Spotify, Telegram bot, calendar, or opt-in diagnostic report submission). All credentials and settings are stored locally.

---

## Лицензия и отказ от ответственности

Код проекта распространяется под [лицензией MIT](LICENSE). Информация о сторонних компонентах собрана в [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

ПО предоставляется на условиях «как есть» (AS IS). Ответственность за настройку собственного устройства и соблюдение правил сторонних сервисов несёт пользователь.

Это независимый некоммерческий проект, он не аффилирован с ООО «Яндекс», Spotify AB или иными правообладателями. Все товарные знаки принадлежат их владельцам.
