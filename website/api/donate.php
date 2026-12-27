<?php
declare(strict_types=1);

require_once __DIR__ . '/lib.php';

function zhora_valid_https_url(mixed $raw): string {
    if (!is_string($raw)) {
        return '';
    }
    $url = trim($raw);
    if ($url === '' || !preg_match('/^https:\/\/[^\s"\'<>]+$/i', $url)) {
        return '';
    }
    return $url;
}

$cfg = zhora_load_config();
$pageUrl = 'https://zhora.pro/donate';
$ruUrl = zhora_valid_https_url($cfg['donate_ru_url'] ?? '');
$worldUrl = zhora_valid_https_url($cfg['donate_world_url'] ?? '');

$go = strtolower(trim((string)($_GET['go'] ?? '')));
if ($go === 'ru') {
    $target = $ruUrl !== '' ? $ruUrl : $pageUrl;
    header('Location: ' . $target, true, 302);
    header('Cache-Control: no-store');
    exit;
}
if ($go === 'world') {
    $target = $worldUrl !== '' ? $worldUrl : $pageUrl;
    header('Location: ' . $target, true, 302);
    header('Cache-Control: no-store');
    exit;
}

http_response_code(200);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: public, max-age=300');
header('Access-Control-Allow-Origin: https://zhora.pro');
header('X-Content-Type-Options: nosniff');

echo json_encode([
    'ok' => true,
    'page_url' => $pageUrl,
    'ru' => [
        'provider' => 'cloudtips',
        'url' => $ruUrl,
        'configured' => $ruUrl !== '',
    ],
    'world' => [
        'provider' => 'tribute',
        'url' => $worldUrl,
        'configured' => $worldUrl !== '',
    ],
], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
