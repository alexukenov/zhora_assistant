# Grafana + Loki для диагностики «Станции Жора»

Локальный стек для приёма и разбора **opt-in отчётов о сбоях**, которые пользователи отправляют с кнопки «Отправить отчёт» через `https://zhora.pro/api/report`.

Коллектор работает по схеме **pull**: он сам ходит на `https://zhora.pro/api/export` с Bearer-токеном, поэтому смена VPN-сервера или домашнего IP не мешает.

## 1. Настройка приёмника на `zhora.pro`

1. Скопируй содержимое `website/api/` в `/www/zhora.pro/api/`.
2. На сервере создай `config.local.php` из `config.example.php` и впиши случайный `export_token` (например, `openssl rand -hex 32`).
3. При желании впиши `tg_bot_token` и `tg_chat_id`, чтобы получать короткие уведомления о новых отчётах.

## 2. Запуск Grafana и Loki

```bash
cd ops/grafana
cp .env.example .env
# впиши тот же ZHORA_EXPORT_TOKEN и пароль GRAFANA_PASSWORD

# на macOS с colima:
colima start

docker compose up -d
```

Открой `http://127.0.0.1:3000` → папка **Station Zhora** → дашборд **«Станция Жора — Диагностика и сбои»**.

## 3. Ручной импорт JSON-отчёта (без сервера)

```bash
python3 ops/grafana/collector.py --import-file /path/to/report.json
```
