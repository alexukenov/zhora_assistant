<?php
// Copy to config.local.php on the server and fill in EXPORT_TOKEN.
// config.local.php is gitignored and blocked by .htaccess.
return [
    'export_token' => '',
    // Password hash for https://zhora.pro/admin/ (pbkdf2_sha256$... or PHP password_hash())
    'admin_password_hash' => '',
    'rate_limit_per_hour' => 15,
    'max_body_bytes' => 524288,
    'retention_days' => 30,
    'max_stored_reports' => 5000,
    // Optional Telegram notification on new report (leave empty to disable)
    'tg_bot_token' => '',
    'tg_chat_id' => '',
    // Donation links (override in config.local.php without rebuilding desktop apps)
    'donate_ru_url' => '',    // e.g. https://pay.cloudtips.ru/p/...
    'donate_world_url' => '', // e.g. https://t.me/tribute/app?startapp=...
];
