<?php
declare(strict_types=1);

function zhora_load_config(): array {
    $defaults = [
        'export_token' => '',
        'admin_password_hash' => '',
        'rate_limit_per_hour' => 15,
        'max_body_bytes' => 524288,
        'retention_days' => 30,
        'max_stored_reports' => 5000,
        'tg_bot_token' => '',
        'tg_chat_id' => '',
    ];
    $localFile = __DIR__ . '/config.local.php';
    if (is_file($localFile)) {
        $loaded = require $localFile;
        if (is_array($loaded)) {
            return array_merge($defaults, $loaded);
        }
    }
    return $defaults;
}

function zhora_send_json(int $status, array $data): never {
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    header('X-Content-Type-Options: nosniff');
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
}

function zhora_open_db(): PDO {
    $dir = __DIR__ . '/storage';
    if (!is_dir($dir)) {
        @mkdir($dir, 0700, true);
    }
    $dbPath = $dir . '/reports.sqlite';
    $pdo = new PDO('sqlite:' . $dbPath);
    $pdo->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    $pdo->exec('PRAGMA journal_mode = WAL;');
    $pdo->exec('PRAGMA busy_timeout = 3000;');
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id TEXT NOT NULL UNIQUE,
            created_at INTEGER NOT NULL,
            trigger TEXT NOT NULL DEFAULT "",
            app_version TEXT NOT NULL DEFAULT "",
            os TEXT NOT NULL DEFAULT "",
            speaker_platform TEXT NOT NULL DEFAULT "",
            firmware TEXT NOT NULL DEFAULT "",
            router_brand TEXT NOT NULL DEFAULT "",
            provision_state TEXT NOT NULL DEFAULT "",
            failed_step TEXT NOT NULL DEFAULT "",
            tls_rejected INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL
        )'
    );
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS rate_limits (
            ip_hash TEXT NOT NULL,
            hour_bucket INTEGER NOT NULL,
            hits INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (ip_hash, hour_bucket)
        )'
    );
    return $pdo;
}

function zhora_redact_text(string $text): string {
    $out = $text;
    $out = preg_replace('/\b(?:vless|vmess|trojan|ss|ssr|socks5?|wg|awg|amneziawg|hysteria2?|tuic):\/\/[^\s"\'<>\)\]]+/i', '***://***', $out) ?? $out;
    $out = preg_replace('/\bAIza[0-9A-Za-z_\-]{20,}\b/', '***', $out) ?? $out;
    $out = preg_replace('/\bsk-(?:proj-|live-|test-)?[0-9A-Za-z_\-]{16,}\b/', '***', $out) ?? $out;
    $out = preg_replace('/\b(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}\b/', '***', $out) ?? $out;
    $out = preg_replace('/\bglpat-[0-9A-Za-z_\-]{16,}\b/', '***', $out) ?? $out;
    $out = preg_replace('/\b\d{8,11}:[A-Za-z0-9_\-]{30,}\b/', '***', $out) ?? $out;
    $out = preg_replace('/(?i)\bbearer\s+[A-Za-z0-9._\-+\/=]{12,}/', 'Bearer ***', $out) ?? $out;
    $out = preg_replace('/\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b/', '<email>', $out) ?? $out;
    $out = preg_replace('/(\/Users\/|\/home\/)[^\/\s"\'`<>:;,]+/', '$1***', $out) ?? $out;
    $out = preg_replace('/(?i)([A-Z]:\\\\Users\\\\)[^\\\\\s"\'`<>:;,]+/', '$1***', $out) ?? $out;
    return $out;
}

function zhora_redact_recursive(mixed $value, int $depth = 0): mixed {
    if ($depth > 12) {
        return '<truncated>';
    }
    if (is_string($value)) {
        return zhora_redact_text(mb_substr($value, 0, 1200));
    }
    if (is_array($value)) {
        $out = [];
        foreach ($value as $k => $v) {
            $ks = (string)$k;
            $low = strtolower($ks);
            if (preg_match('/api_key|apikey|password|secret|bot_token|access_token|refresh_token|vpn_config|soloist_key/', $low)) {
                $out[$k] = $v ? '***' : '';
            } else {
                $out[$k] = zhora_redact_recursive($v, $depth + 1);
            }
        }
        return $out;
    }
    return $value;
}

function zhora_generate_report_id(): string {
    $alphabet = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';
    $bytes = random_bytes(5);
    $code = '';
    for ($i = 0; $i < 5; $i++) {
        $code .= $alphabet[ord($bytes[$i]) % strlen($alphabet)];
    }
    return 'ZH-' . $code;
}

function zhora_prune_old(PDO $pdo, int $retentionDays, int $maxStored): void {
    $cutoff = time() - max(1, $retentionDays) * 86400;
    $stmt = $pdo->prepare('DELETE FROM reports WHERE created_at < :cutoff');
    $stmt->execute([':cutoff' => $cutoff]);

    $hourCutoff = (int)floor(time() / 3600) - 4;
    $stmt2 = $pdo->prepare('DELETE FROM rate_limits WHERE hour_bucket < :hc');
    $stmt2->execute([':hc' => $hourCutoff]);

    $count = (int)$pdo->query('SELECT COUNT(*) FROM reports')->fetchColumn();
    if ($count > $maxStored) {
        $excess = $count - $maxStored;
        $del = $pdo->prepare('DELETE FROM reports WHERE id IN (SELECT id FROM reports ORDER BY id ASC LIMIT :lim)');
        $del->bindValue(':lim', $excess, PDO::PARAM_INT);
        $del->execute();
    }
}

function zhora_verify_admin_password(string $password, string $storedHash): bool {
    $hash = trim($storedHash);
    if ($password === '' || $hash === '') {
        return false;
    }
    if (str_starts_with($hash, 'pbkdf2_sha256$')) {
        $parts = explode('$', $hash);
        if (count($parts) !== 4) {
            return false;
        }
        $iters = (int)$parts[1];
        $salt = @hex2bin($parts[2]);
        $expected = @hex2bin($parts[3]);
        if ($iters < 10000 || $iters > 2000000 || $salt === false || $expected === false || strlen($expected) === 0) {
            return false;
        }
        $calc = hash_pbkdf2('sha256', $password, $salt, $iters, strlen($expected), true);
        return hash_equals($expected, $calc);
    }
    return password_verify($password, $hash);
}

function zhora_check_named_rate_limit(PDO $pdo, string $scope, int $limitPerHour): bool {
    $ip = (string)($_SERVER['REMOTE_ADDR'] ?? '0.0.0.0');
    $dailySalt = date('Y-m-d') . '-zhora-' . $scope;
    $ipHash = hash('sha256', $scope . '|' . $ip . '|' . $dailySalt);
    $bucket = (int)floor(time() / 3600);

    $stmt = $pdo->prepare(
        'INSERT INTO rate_limits (ip_hash, hour_bucket, hits) VALUES (:h, :b, 1)
         ON CONFLICT(ip_hash, hour_bucket) DO UPDATE SET hits = hits + 1'
    );
    $stmt->execute([':h' => $ipHash, ':b' => $bucket]);

    $sel = $pdo->prepare('SELECT hits FROM rate_limits WHERE ip_hash = :h AND hour_bucket = :b');
    $sel->execute([':h' => $ipHash, ':b' => $bucket]);
    $hits = (int)$sel->fetchColumn();
    return $hits <= max(1, $limitPerHour);
}

function zhora_check_rate_limit(PDO $pdo, int $limitPerHour): bool {
    return zhora_check_named_rate_limit($pdo, 'diag', $limitPerHour);
}

function zhora_notify_telegram(array $cfg, array $meta): void {
    $token = trim((string)($cfg['tg_bot_token'] ?? ''));
    $chatId = trim((string)($cfg['tg_chat_id'] ?? ''));
    if ($token === '' || $chatId === '') {
        return;
    }
    $lines = [
        'Новый отчёт: ' . $meta['report_id'],
        'Триггер: ' . $meta['trigger'],
        'ОС: ' . $meta['os'] . ' | v' . $meta['app_version'],
        'Колонка: ' . ($meta['speaker_platform'] ?: '?') . ' | fw=' . ($meta['firmware'] ?: '?'),
        'Роутер: ' . ($meta['router_brand'] ?: 'unknown'),
    ];
    if ($meta['failed_step'] !== '') {
        $lines[] = 'Сбой на шаге: ' . $meta['failed_step'];
    }
    if (!empty($meta['post_reset_fw'])) {
        $lines[] = 'После сброса: ' . $meta['post_reset_fw'];
    }
    if (!empty($meta['ota_target'])) {
        $lines[] = 'Цель OTA: ' . $meta['ota_target'];
    }
    if (!empty($meta['has_conversations'])) {
        $lines[] = 'Диалоги: приложены (с согласия)';
    }
    if (!empty($meta['has_note'])) {
        $lines[] = 'Есть комментарий пользователя';
    }
    if (!empty($meta['tls_rejected'])) {
        $lines[] = 'TLS rejected: YES';
    }
    $lines[] = 'Открыть: https://zhora.pro/admin/?id=' . rawurlencode((string)$meta['report_id']);
    $body = json_encode([
        'chat_id' => $chatId,
        'text' => implode("\n", $lines),
        'disable_web_page_preview' => true,
    ], JSON_UNESCAPED_UNICODE);
    if ($body === false) {
        return;
    }
    $ctx = stream_context_create([
        'http' => [
            'method' => 'POST',
            'header' => "Content-Type: application/json\r\n",
            'content' => $body,
            'timeout' => 3.0,
            'ignore_errors' => true,
        ],
    ]);
    @file_get_contents("https://api.telegram.org/bot{$token}/sendMessage", false, $ctx);
}
