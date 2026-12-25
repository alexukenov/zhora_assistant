<?php
declare(strict_types=1);

require_once __DIR__ . '/lib.php';

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'GET') {
    zhora_send_json(405, ['ok' => false, 'error' => 'Method not allowed']);
}

$cfg = zhora_load_config();
$expected = trim((string)($cfg['export_token'] ?? ''));
if ($expected === '') {
    zhora_send_json(503, ['ok' => false, 'error' => 'Export token not configured']);
}

$auth = (string)($_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? '');
if ($auth === '' && function_exists('getallheaders')) {
    foreach (getallheaders() as $k => $v) {
        if (strtolower((string)$k) === 'authorization') {
            $auth = (string)$v;
            break;
        }
    }
}
$token = '';
if (preg_match('/^Bearer\s+(.+)$/i', trim($auth), $m)) {
    $token = trim($m[1]);
}
if ($token === '' || !hash_equals($expected, $token)) {
    zhora_send_json(401, ['ok' => false, 'error' => 'Unauthorized']);
}

$sinceId = max(0, (int)($_GET['since_id'] ?? 0));
$limit = max(1, min(200, (int)($_GET['limit'] ?? 100)));

try {
    $pdo = zhora_open_db();
    $stmt = $pdo->prepare(
        'SELECT id, report_id, created_at, trigger, app_version, os, speaker_platform,
                firmware, router_brand, provision_state, failed_step, tls_rejected, payload_json
         FROM reports
         WHERE id > :since_id
         ORDER BY id ASC
         LIMIT :lim'
    );
    $stmt->bindValue(':since_id', $sinceId, PDO::PARAM_INT);
    $stmt->bindValue(':lim', $limit, PDO::PARAM_INT);
    $stmt->execute();

    $rows = [];
    $lastId = $sinceId;
    while ($r = $stmt->fetch(PDO::FETCH_ASSOC)) {
        $id = (int)$r['id'];
        if ($id > $lastId) {
            $lastId = $id;
        }
        $payload = json_decode((string)$r['payload_json'], true);
        $rows[] = [
            'id' => $id,
            'report_id' => (string)$r['report_id'],
            'created_at' => (int)$r['created_at'],
            'trigger' => (string)$r['trigger'],
            'app_version' => (string)$r['app_version'],
            'os' => (string)$r['os'],
            'speaker_platform' => (string)$r['speaker_platform'],
            'firmware' => (string)$r['firmware'],
            'router_brand' => (string)$r['router_brand'],
            'provision_state' => (string)$r['provision_state'],
            'failed_step' => (string)$r['failed_step'],
            'tls_rejected' => (bool)$r['tls_rejected'],
            'payload' => is_array($payload) ? $payload : null,
        ];
    }

    zhora_send_json(200, [
        'ok' => true,
        'reports' => $rows,
        'last_id' => $lastId,
    ]);
} catch (Throwable $e) {
    zhora_send_json(500, ['ok' => false, 'error' => 'Storage error']);
}
