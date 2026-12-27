<?php
declare(strict_types=1);

require_once __DIR__ . '/lib.php';

function zhora_valid_release_url(mixed $raw): string {
    if (!is_string($raw)) {
        return '';
    }
    $url = trim($raw);
    if ($url === '' || !preg_match('/^https:\/\/[^\s"\'<>]+$/i', $url)) {
        return '';
    }
    return $url;
}

function zhora_clean_filename(mixed $raw): string {
    if (!is_string($raw)) {
        return '';
    }
    $name = basename(trim($raw));
    $name = preg_replace('/[^A-Za-z0-9._\-\s()а-яА-ЯёЁ]/u', '', $name) ?? '';
    return substr($name, 0, 128);
}

$cfg = zhora_load_config();
$isPublic = !empty($cfg['release_public']);
$inviteKey = trim((string)($cfg['beta_invite_key'] ?? ''));
$betaUpdatesEnabled = array_key_exists('beta_app_updates_enabled', $cfg) ? !empty($cfg['beta_app_updates_enabled']) : true;
$betaUpdateToken = trim((string)($cfg['beta_update_token'] ?? ''));

$providedKey = trim((string)($_GET['beta'] ?? $_GET['key'] ?? $_GET['invite'] ?? ''));
$client = strtolower(trim((string)($_GET['client'] ?? '')));
$reqChannel = strtolower(trim((string)($_GET['channel'] ?? '')));
$reqCode = (int)($_GET['code'] ?? 0);
$reqToken = trim((string)($_GET['token'] ?? ''));

$hasBetaInvite = ($inviteKey !== '' && $providedKey !== '' && hash_equals($inviteKey, $providedKey));
$hasAppUpdateAccess = (
    $betaUpdatesEnabled
    && $client === 'app'
    && $reqChannel === 'beta'
    && $reqCode >= 10000
    && ($betaUpdateToken === '' || ($reqToken !== '' && hash_equals($betaUpdateToken, $reqToken)))
);

$allowed = $isPublic || $hasBetaInvite || $hasAppUpdateAccess;

header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex');
header('Access-Control-Allow-Origin: https://zhora.pro');

if (!$allowed) {
    http_response_code(200);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    echo json_encode([
        'ok' => true,
        'available' => false,
        'public' => false,
    ], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
}

$releaseManifest = [];
$manifestPath = __DIR__ . '/release.local.json';
if (is_file($manifestPath) && is_readable($manifestPath)) {
    $rawManifest = @file_get_contents($manifestPath);
    if (is_string($rawManifest) && $rawManifest !== '') {
        $decodedManifest = json_decode($rawManifest, true);
        if (is_array($decodedManifest)) {
            $releaseManifest = $decodedManifest;
        }
    }
}

$platformKeys = ['mac_arm64', 'mac_x64', 'win_x64', 'linux_appimage', 'linux_deb'];
$rawDownloads = is_array($releaseManifest['downloads'] ?? null)
    ? $releaseManifest['downloads']
    : (is_array($cfg['release_downloads'] ?? null) ? $cfg['release_downloads'] : []);
$downloads = [];
foreach ($platformKeys as $key) {
    $item = is_array($rawDownloads[$key] ?? null) ? $rawDownloads[$key] : [];
    $url = zhora_valid_release_url($item['url'] ?? '');
    $filename = zhora_clean_filename($item['filename'] ?? '');
    $sizeMb = round(max(0.0, (float)($item['size_mb'] ?? 0)), 1);
    $sha = strtolower(trim((string)($item['sha256'] ?? '')));
    if ($sha !== '' && !preg_match('/^[a-f0-9]{64}$/', $sha)) {
        $sha = '';
    }
    $downloads[$key] = [
        'url' => $url,
        'filename' => $filename,
        'size_mb' => $sizeMb,
        'sha256' => $sha,
        'configured' => $url !== '',
    ];
}

$go = strtolower(trim((string)($_GET['go'] ?? '')));
if ($go !== '') {
    if (!in_array($go, $platformKeys, true) || empty($downloads[$go]['configured'])) {
        zhora_send_json(404, ['ok' => false, 'error' => 'Artifact not available']);
    }
    header('Location: ' . $downloads[$go]['url'], true, 302);
    header('Cache-Control: no-store');
    exit;
}

$version = substr(trim((string)($releaseManifest['version'] ?? $cfg['release_version'] ?? '1.0.0-beta.1')), 0, 32);
$versionCode = max(0, (int)($releaseManifest['version_code'] ?? $cfg['release_version_code'] ?? 10001));
$channel = strtolower(trim((string)($releaseManifest['channel'] ?? $cfg['release_channel'] ?? 'beta')));
if ($channel === '') {
    $channel = 'beta';
}
$releasedAt = substr(trim((string)($releaseManifest['released_at'] ?? $cfg['release_date'] ?? '')), 0, 32);
$rawNotes = is_array($releaseManifest['notes'] ?? null)
    ? $releaseManifest['notes']
    : (is_array($cfg['release_notes'] ?? null) ? $cfg['release_notes'] : []);
$notes = [];
foreach (array_slice($rawNotes, 0, 12) as $line) {
    if (!is_string($line)) {
        continue;
    }
    $t = trim($line);
    if ($t !== '') {
        $notes[] = mb_substr($t, 0, 240);
    }
}

http_response_code(200);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: ' . ($isPublic ? 'public, max-age=120' : 'no-store'));

echo json_encode([
    'ok' => true,
    'available' => true,
    'public' => $isPublic,
    'beta_access' => !$isPublic,
    'version' => $version,
    'version_code' => $versionCode,
    'channel' => $channel,
    'released_at' => $releasedAt,
    'notes' => $notes,
    'downloads' => $downloads,
], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
