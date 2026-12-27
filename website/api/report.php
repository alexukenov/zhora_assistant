<?php
declare(strict_types=1);

require_once __DIR__ . '/lib.php';

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    zhora_send_json(405, ['ok' => false, 'error' => 'Method not allowed']);
}

$cfg = zhora_load_config();
$maxBytes = (int)($cfg['max_body_bytes'] ?? 524288);
$raw = file_get_contents('php://input', false, null, 0, $maxBytes + 1);
if ($raw === false || strlen($raw) === 0) {
    zhora_send_json(400, ['ok' => false, 'error' => 'Empty payload']);
}
if (strlen($raw) > $maxBytes) {
    zhora_send_json(413, ['ok' => false, 'error' => 'Payload too large']);
}

$decoded = json_decode($raw, true);
if (!is_array($decoded) || (int)($decoded['schema_version'] ?? 0) !== 1) {
    zhora_send_json(400, ['ok' => false, 'error' => 'Invalid report schema']);
}

try {
    $pdo = zhora_open_db();
    if (!zhora_check_rate_limit($pdo, (int)($cfg['rate_limit_per_hour'] ?? 15))) {
        zhora_send_json(429, ['ok' => false, 'error' => 'Rate limit exceeded']);
    }

    $cleaned = zhora_redact_recursive($decoded);
    $reportId = zhora_generate_report_id();
    $now = time();

    $trigger = substr((string)($cleaned['trigger'] ?? 'manual'), 0, 32);
    $rawAppVer = trim((string)($cleaned['app']['version'] ?? ''));
    $appCode = (int)($cleaned['app']['version_code'] ?? 0);
    if ($appCode > 0 && $rawAppVer !== '' && !str_contains($rawAppVer, '+')) {
        $appVersion = substr($rawAppVer . '+' . $appCode, 0, 32);
    } elseif ($appCode > 0 && $rawAppVer === '') {
        $appVersion = substr('#' . $appCode, 0, 32);
    } else {
        $appVersion = substr($rawAppVer, 0, 32);
    }
    $os = substr((string)($cleaned['app']['os'] ?? ''), 0, 32);
    $speakerPlatform = substr((string)($cleaned['speaker']['platform'] ?? ''), 0, 48);
    $postResetFw = substr((string)($cleaned['speaker']['post_reset_firmware'] ?? ($cleaned['speaker']['firmware_timeline']['post_reset_firmware'] ?? '')), 0, 64);
    $otaTarget = substr((string)($cleaned['speaker']['target_ota_version'] ?? ''), 0, 64);
    $firmware = substr((string)(
        ($cleaned['speaker']['firmware_before'] ?? '')
        ?: $postResetFw
        ?: ($cleaned['speaker']['firmware_after'] ?? '')
        ?: ($cleaned['provisioning']['firmware_before'] ?? '')
    ), 0, 64);
    $hasNote = !empty($cleaned['user_note']);
    $hasConversations = !empty($cleaned['includes_conversations']) || !empty($cleaned['conversations']);
    $routerBrand = substr((string)($cleaned['network']['router_brand'] ?? 'unknown'), 0, 32);
    $provisionState = substr((string)($cleaned['provisioning']['state'] ?? 'idle'), 0, 24);
    $failedStep = substr((string)($cleaned['provisioning']['failed_step'] ?? ''), 0, 48);
    $tlsRejected = !empty($cleaned['stand']['tls_cert_rejected']) ? 1 : 0;

    $cleaned['report_id'] = $reportId;
    $payloadJson = json_encode($cleaned, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    if ($payloadJson === false) {
        zhora_send_json(400, ['ok' => false, 'error' => 'Encoding failed']);
    }

    $stmt = $pdo->prepare(
        'INSERT INTO reports (
            report_id, created_at, trigger, app_version, os, speaker_platform,
            firmware, router_brand, provision_state, failed_step, tls_rejected, payload_json
        ) VALUES (
            :report_id, :created_at, :trigger, :app_version, :os, :speaker_platform,
            :firmware, :router_brand, :provision_state, :failed_step, :tls_rejected, :payload_json
        )'
    );
    $stmt->execute([
        ':report_id' => $reportId,
        ':created_at' => $now,
        ':trigger' => $trigger,
        ':app_version' => $appVersion,
        ':os' => $os,
        ':speaker_platform' => $speakerPlatform,
        ':firmware' => $firmware,
        ':router_brand' => $routerBrand,
        ':provision_state' => $provisionState,
        ':failed_step' => $failedStep,
        ':tls_rejected' => $tlsRejected,
        ':payload_json' => $payloadJson,
    ]);

    zhora_prune_old($pdo, (int)($cfg['retention_days'] ?? 30), (int)($cfg['max_stored_reports'] ?? 5000));
    zhora_notify_telegram($cfg, [
        'report_id' => $reportId,
        'trigger' => $trigger,
        'app_version' => $appVersion,
        'os' => $os,
        'speaker_platform' => $speakerPlatform,
        'firmware' => $firmware,
        'post_reset_fw' => $postResetFw,
        'ota_target' => $otaTarget,
        'has_note' => $hasNote,
        'has_conversations' => $hasConversations,
        'router_brand' => $routerBrand,
        'failed_step' => $failedStep,
        'tls_rejected' => $tlsRejected,
    ]);

    zhora_send_json(200, ['ok' => true, 'report_id' => $reportId]);
} catch (Throwable $e) {
    zhora_send_json(500, ['ok' => false, 'error' => 'Storage error']);
}
