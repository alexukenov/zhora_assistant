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
    // Release & closed beta distribution (https://zhora.pro/api/release)
    'release_public' => false,          // false = public site shows "Скоро"; true = downloads open for everyone
    'beta_invite_key' => '',            // secret query value for https://zhora.pro/?beta=<key>
    'beta_app_updates_enabled' => true, // allow installed beta apps (?client=app&channel=beta) to check updates
    'beta_update_token' => '',          // optional extra token for app update checks
    'release_version' => '1.0.0-beta.1',
    'release_version_code' => 10001,
    'release_channel' => 'beta',
    'release_date' => '2026-12-28',
    'release_notes' => [
        'Первая сборка для закрытого тестирования.',
    ],
    'release_downloads' => [
        'mac_arm64' => ['url' => '', 'filename' => '', 'size_mb' => 0, 'sha256' => ''],
        'mac_x64' => ['url' => '', 'filename' => '', 'size_mb' => 0, 'sha256' => ''],
        'win_x64' => ['url' => '', 'filename' => '', 'size_mb' => 0, 'sha256' => ''],
        'linux_appimage' => ['url' => '', 'filename' => '', 'size_mb' => 0, 'sha256' => ''],
        'linux_deb' => ['url' => '', 'filename' => '', 'size_mb' => 0, 'sha256' => ''],
    ],
];
