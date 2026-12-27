<?php
declare(strict_types=1);

require_once dirname(__DIR__) . '/api/lib.php';

header('X-Robots-Tag: noindex, nofollow');
header('Cache-Control: no-store');
header('X-Frame-Options: DENY');
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: no-referrer');
header("Content-Security-Policy: default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:;");

function h(mixed $v): string {
    return htmlspecialchars((string)$v, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function is_https_req(): bool {
    if (!empty($_SERVER['HTTPS']) && strtolower((string)$_SERVER['HTTPS']) !== 'off') {
        return true;
    }
    return strtolower((string)($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '')) === 'https';
}

$cfg = zhora_load_config();
$adminHash = trim((string)($cfg['admin_password_hash'] ?? ''));
if ($adminHash === '') {
    http_response_code(503);
    header('Content-Type: text/html; charset=utf-8');
    echo '<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>Жора Админ</title></head>'
        . '<body style="background:#0e0c0a;color:#f3ece3;font-family:system-ui,sans-serif;padding:40px">'
        . '<h1>Панель не настроена</h1><p>Задай <code>admin_password_hash</code> в <code>api/config.local.php</code>.</p>'
        . '</body></html>';
    exit;
}

$cookieSecret = hash('sha256', (string)($cfg['export_token'] ?? '') . '|' . $adminHash . '|zhora-admin-v1');
$cookieName = 'zhora_admin';
$cookieTtl = 7 * 86400;

function make_auth_cookie(string $secret, int $ttl): string {
    $exp = time() + $ttl;
    $nonce = bin2hex(random_bytes(12));
    $body = $exp . '|' . $nonce;
    $sig = hash_hmac('sha256', $body, $secret);
    return $body . '|' . $sig;
}

function valid_auth_cookie(string $raw, string $secret): bool {
    $parts = explode('|', $raw);
    if (count($parts) !== 3) {
        return false;
    }
    $exp = (int)$parts[0];
    $nonce = $parts[1];
    $sig = $parts[2];
    if ($exp < time() || !preg_match('/^[a-f0-9]{24}$/', $nonce) || !preg_match('/^[a-f0-9]{64}$/', $sig)) {
        return false;
    }
    $expected = hash_hmac('sha256', $parts[0] . '|' . $nonce, $secret);
    return hash_equals($expected, $sig);
}

function set_admin_cookie(string $name, string $val, int $exp): void {
    setcookie($name, $val, [
        'expires' => $exp,
        'path' => '/admin/',
        'secure' => is_https_req(),
        'httponly' => true,
        'samesite' => 'Lax',
    ]);
}

function current_csrf(string $cookieVal, string $secret): string {
    return hash_hmac('sha256', 'csrf|' . $cookieVal, $secret);
}

$pdo = zhora_open_db();
$cookieVal = (string)($_COOKIE[$cookieName] ?? '');
$authed = $cookieVal !== '' && valid_auth_cookie($cookieVal, $cookieSecret);
$loginError = '';

if (($_SERVER['REQUEST_METHOD'] ?? '') === 'POST') {
    $action = (string)($_POST['action'] ?? '');
    if ($action === 'login') {
        if (!zhora_check_named_rate_limit($pdo, 'admin_login', 12)) {
            $loginError = 'Слишком много попыток входа. Попробуй через час.';
        } else {
            $pwd = (string)($_POST['password'] ?? '');
            if (zhora_verify_admin_password($pwd, $adminHash)) {
                $cookieVal = make_auth_cookie($cookieSecret, $cookieTtl);
                set_admin_cookie($cookieName, $cookieVal, time() + $cookieTtl);
                $authed = true;
                $redirectId = trim((string)($_POST['redirect_id'] ?? ''));
                $target = '/admin/' . ($redirectId !== '' && preg_match('/^ZH-[A-Z0-9]{4,12}$/', $redirectId) ? '?id=' . rawurlencode($redirectId) : '');
                header('Location: ' . $target, true, 303);
                exit;
            }
            usleep(250000);
            $loginError = 'Неверный пароль.';
        }
    } elseif ($action === 'logout' && $authed) {
        $csrf = (string)($_POST['csrf'] ?? '');
        if (hash_equals(current_csrf($cookieVal, $cookieSecret), $csrf)) {
            set_admin_cookie($cookieName, '', time() - 3600);
            header('Location: /admin/', true, 303);
            exit;
        }
    } elseif ($action === 'delete' && $authed) {
        $csrf = (string)($_POST['csrf'] ?? '');
        $delId = trim((string)($_POST['report_id'] ?? ''));
        if (hash_equals(current_csrf($cookieVal, $cookieSecret), $csrf) && preg_match('/^ZH-[A-Z0-9]{4,12}$/', $delId)) {
            $st = $pdo->prepare('DELETE FROM reports WHERE report_id = :rid');
            $st->execute([':rid' => $delId]);
            header('Location: /admin/?msg=deleted', true, 303);
            exit;
        }
    }
}

$baseCss = <<<'CSS'
:root {
  --bg: #0e0c0a;
  --surface: #171411;
  --surface2: #1f1b17;
  --border: rgba(255, 240, 222, 0.09);
  --border2: rgba(255, 240, 222, 0.16);
  --text: #f3ece3;
  --muted: #a79a8c;
  --accent: #eb953e;
  --accent-bg: rgba(235, 149, 62, 0.14);
  --ok: #4dc484;
  --ok-bg: rgba(77, 196, 132, 0.14);
  --err: #ef6262;
  --err-bg: rgba(239, 98, 98, 0.14);
  --cyan: #58c0e8;
  --cyan-bg: rgba(88, 192, 232, 0.13);
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); font-family: "Golos Text", system-ui, -apple-system, "Segoe UI", sans-serif; line-height: 1.45; }
h1, h2, h3, .brand, .kpi-val { font-family: "Wix Madefor Display", "Golos Text", system-ui, sans-serif; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
code, pre, .mono { font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.wrap { max-width: 1240px; margin: 0 auto; padding: 20px 20px 48px; }
.topbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 20px; flex-wrap: wrap; }
.brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 18px; color: var(--text); }
.brand-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 12px rgba(235,149,62,.7); }
.brand-sub { color: var(--muted); font-weight: 500; font-size: 13px; }
.top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; padding: 8px 14px; border-radius: 10px; border: 1px solid var(--border2); background: var(--surface2); color: var(--text); font: inherit; font-size: 13px; font-weight: 500; cursor: pointer; text-decoration: none; }
.btn:hover { background: #29231e; text-decoration: none; }
.btn.primary { background: var(--accent); border-color: var(--accent); color: #16100a; font-weight: 600; }
.btn.primary:hover { filter: brightness(1.07); }
.btn.danger { color: #fca5a5; border-color: rgba(239,98,98,.35); background: var(--err-bg); }
.btn.sm { padding: 5px 10px; font-size: 12.5px; border-radius: 8px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 16px; padding: 16px 18px; }
.card h2, .card h3 { margin: 0 0 12px; font-size: 15px; font-weight: 650; }
.muted { color: var(--muted); }
.small { font-size: 12.5px; }
.kpis { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; margin-bottom: 16px; }
.kpi { background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 14px 16px; }
.kpi-label { font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.kpi-val { font-size: 26px; font-weight: 700; letter-spacing: -0.02em; }
.kpi-sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
.charts-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 16px; }
.chart-wide { grid-column: span 3; }
.daily-bars { display: grid; grid-template-columns: repeat(14, minmax(0, 1fr)); gap: 6px; align-items: end; height: 96px; padding-top: 8px; }
.day-col { display: flex; flex-direction: column; align-items: center; gap: 4px; height: 100%; justify-content: flex-end; }
.day-bar { width: 100%; max-width: 34px; border-radius: 6px 6px 2px 2px; background: linear-gradient(180deg, #f3ab5e, #c97324); min-height: 2px; }
.day-bar.empty { background: rgba(255,240,222,.07); }
.day-lbl { font-size: 10.5px; color: var(--muted); }
.day-cnt { font-size: 10.5px; color: var(--text); font-weight: 600; min-height: 14px; }
.dist-list { display: flex; flex-direction: column; gap: 8px; }
.dist-row { display: grid; grid-template-columns: minmax(90px, 1fr) 1.3fr auto; gap: 8px; align-items: center; font-size: 12.5px; color: var(--text); }
.dist-row:hover { text-decoration: none; }
.dist-row:hover .dist-name { color: var(--accent); }
.dist-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dist-track { height: 7px; border-radius: 99px; background: rgba(255,240,222,.07); overflow: hidden; }
.dist-fill { height: 100%; border-radius: 99px; background: var(--accent); }
.dist-fill.err { background: var(--err); }
.dist-fill.ok { background: var(--ok); }
.dist-fill.cyan { background: var(--cyan); }
.dist-num { color: var(--muted); font-variant-numeric: tabular-nums; min-width: 24px; text-align: right; }
.filters { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 14px; }
.input, select { background: var(--surface2); color: var(--text); border: 1px solid var(--border2); border-radius: 10px; padding: 8px 11px; font: inherit; font-size: 13px; }
.input:focus, select:focus { outline: none; border-color: var(--accent); }
.input.search { flex: 1 1 220px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-size: 11.5px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); padding: 10px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; }
td { padding: 11px 10px; border-bottom: 1px solid rgba(255,240,222,.05); vertical-align: top; }
tr.row-link { cursor: pointer; }
tr.row-link:hover td { background: rgba(255,240,222,.03); }
.pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 99px; font-size: 11.5px; font-weight: 550; border: 1px solid var(--border2); background: var(--surface2); color: var(--text); white-space: nowrap; }
.pill.ok { color: #8ee5b6; border-color: rgba(77,196,132,.35); background: var(--ok-bg); }
.pill.err { color: #fca5a5; border-color: rgba(239,98,98,.35); background: var(--err-bg); }
.pill.warn { color: #f6c278; border-color: rgba(235,149,62,.35); background: var(--accent-bg); }
.pill.cyan { color: #90dcf8; border-color: rgba(88,192,232,.35); background: var(--cyan-bg); }
.pill.off { color: var(--muted); opacity: .72; }
.pills { display: flex; flex-wrap: wrap; gap: 6px; }
.fw-chain { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 14px; }
.fw-node { background: var(--surface2); border: 1px solid var(--border); border-radius: 12px; padding: 10px 12px; }
.fw-node .lbl { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }
.fw-node .val { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12.5px; margin-top: 4px; word-break: break-all; }
.detail-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin-bottom: 14px; }
.note-card { background: rgba(235,149,62,.09); border: 1px solid rgba(235,149,62,.32); border-radius: 14px; padding: 14px 16px; margin-bottom: 14px; }
.note-card .title { font-size: 12px; font-weight: 650; color: var(--accent); margin-bottom: 4px; text-transform: uppercase; letter-spacing: .04em; }
.note-card .body { white-space: pre-wrap; font-size: 14px; }
.chat-list { display: flex; flex-direction: column; gap: 10px; }
.chat-turn { display: flex; flex-direction: column; gap: 6px; padding: 10px 12px; border-radius: 12px; background: var(--surface2); border: 1px solid var(--border); }
.chat-meta { display: flex; align-items: center; gap: 8px; font-size: 11.5px; color: var(--muted); }
.chat-u { font-size: 13.5px; }
.chat-a { font-size: 13.5px; color: #f6c278; padding-left: 10px; border-left: 2px solid rgba(235,149,62,.45); }
.log-tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
.log-tab { padding: 6px 11px; border-radius: 9px; border: 1px solid var(--border); background: var(--surface2); color: var(--muted); font: inherit; font-size: 12.5px; cursor: pointer; }
.log-tab.active { color: #16100a; background: var(--accent); border-color: var(--accent); font-weight: 600; }
.log-box { background: #0a0907; border: 1px solid var(--border); border-radius: 12px; padding: 12px; max-height: 460px; overflow: auto; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; line-height: 1.5; }
.log-line { white-space: pre-wrap; word-break: break-word; padding: 1px 4px; border-radius: 4px; }
.log-line.hl-err { color: #fca5a5; background: rgba(239,98,98,.08); }
.log-line.hl-ota { color: #f6c278; background: rgba(235,149,62,.08); }
.log-line.hl-net { color: #90dcf8; }
.kv { display: grid; grid-template-columns: repeat(auto-fill, minmax(175px, 1fr)); gap: 8px; }
.kv-item { background: var(--surface2); border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px; }
.kv-k { font-size: 11px; color: var(--muted); }
.kv-v { font-size: 13px; font-weight: 600; word-break: break-word; }
.login-shell { min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 20px; }
.login-card { width: min(390px, 100%); background: var(--surface); border: 1px solid var(--border2); border-radius: 20px; padding: 28px 24px; box-shadow: 0 24px 60px rgba(0,0,0,.5); }
.login-card h1 { margin: 8px 0 6px; font-size: 22px; }
.login-form { display: flex; flex-direction: column; gap: 12px; margin-top: 18px; }
.alert-err { background: var(--err-bg); border: 1px solid rgba(239,98,98,.35); color: #fca5a5; border-radius: 10px; padding: 9px 12px; font-size: 13px; }
.alert-ok { background: var(--ok-bg); border: 1px solid rgba(77,196,132,.35); color: #8ee5b6; border-radius: 10px; padding: 9px 12px; font-size: 13px; margin-bottom: 14px; }
@media (max-width: 980px) {
  .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .charts-grid { grid-template-columns: 1fr; }
  .chart-wide { grid-column: auto; }
  .detail-grid, .fw-chain { grid-template-columns: 1fr; }
}
CSS;

if (!$authed) {
    $reqId = trim((string)($_GET['id'] ?? ''));
    header('Content-Type: text/html; charset=utf-8');
    echo '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        . '<meta name="viewport" content="width=device-width,initial-scale=1">'
        . '<meta name="robots" content="noindex,nofollow">'
        . '<title>Вход · Жора Диагностика</title><link rel="stylesheet" href="/fonts.css?v=2"><style>' . $baseCss . '</style></head><body>'
        . '<div class="login-shell"><div class="login-card">'
        . '<div class="brand"><span class="brand-dot"></span><span>Станция Жора</span></div>'
        . '<h1>Панель отчётов</h1>'
        . '<p class="muted small" style="margin:0">Закрытая панель диагностики для разработчика.</p>'
        . '<form method="post" class="login-form">'
        . '<input type="hidden" name="action" value="login">'
        . '<input type="hidden" name="redirect_id" value="' . h($reqId) . '">'
        . ($loginError !== '' ? '<div class="alert-err">' . h($loginError) . '</div>' : '')
        . '<input class="input" type="password" name="password" placeholder="Пароль администратора" autofocus required autocomplete="current-password">'
        . '<button class="btn primary" type="submit">Войти</button>'
        . '</form></div></div></body></html>';
    exit;
}

$csrf = current_csrf($cookieVal, $cookieSecret);

// JSON download
$dlId = trim((string)($_GET['download'] ?? ''));
if ($dlId !== '' && preg_match('/^ZH-[A-Z0-9]{4,12}$/', $dlId)) {
    $st = $pdo->prepare('SELECT report_id, payload_json FROM reports WHERE report_id = :rid LIMIT 1');
    $st->execute([':rid' => $dlId]);
    $row = $st->fetch(PDO::FETCH_ASSOC);
    if (!$row) {
        http_response_code(404);
        exit('Not found');
    }
    $decoded = json_decode((string)$row['payload_json'], true);
    $pretty = is_array($decoded)
        ? json_encode($decoded, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES)
        : (string)$row['payload_json'];
    header('Content-Type: application/json; charset=utf-8');
    header('Content-Disposition: attachment; filename="' . $dlId . '.json"');
    echo $pretty;
    exit;
}

function render_log_lines(array $lines): string {
    if (!$lines) {
        return '<div class="muted small" style="padding:6px">Пусто.</div>';
    }
    $out = '';
    foreach ($lines as $ln) {
        $s = is_string($ln) ? $ln : (json_encode($ln, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: '');
        $cls = 'log-line';
        $low = strtolower($s);
        if (str_contains($low, '[!]') || str_contains($low, 'error') || str_contains($low, 'fail') || str_contains($low, '[tls!]') || str_contains($low, 'ошибка')) {
            $cls .= ' hl-err';
        } elseif (str_contains($low, '[ota-') || str_contains($low, '[speaker-ua]')) {
            $cls .= ' hl-ota';
        } elseif (str_contains($low, '[l2-dns]') || str_contains($low, '[windivert-dns]') || str_contains($low, '[rdnss]') || str_contains($low, '[dhcp]')) {
            $cls .= ' hl-net';
        }
        $out .= '<div class="' . $cls . '">' . h($s) . '</div>';
    }
    return $out;
}

function status_pill(string $label, ?bool $state, string $extra = ''): string {
    $cls = $state === true ? 'ok' : ($state === false ? 'off' : 'warn');
    $txt = $label . ($extra !== '' ? ': ' . $extra : '');
    return '<span class="pill ' . $cls . '">' . h($txt) . '</span>';
}

function render_dist_bars(array $counts, string $filterKey, string $barClass = ''): string {
    if (!$counts) {
        return '<div class="muted small">Пока нет данных</div>';
    }
    arsort($counts);
    $top = array_slice($counts, 0, 7, true);
    $max = max(1, max($top));
    $html = '<div class="dist-list">';
    foreach ($top as $name => $cnt) {
        $pct = max(4, (int)round(($cnt / $max) * 100));
        $url = '/admin/' . ($filterKey !== '' ? '?' . http_build_query([$filterKey => (string)$name]) : '');
        $tag = $filterKey !== '' ? 'a' : 'div';
        $href = $filterKey !== '' ? ' href="' . h($url) . '"' : '';
        $html .= '<' . $tag . ' class="dist-row"' . $href . '>'
            . '<span class="dist-name" title="' . h($name) . '">' . h($name) . '</span>'
            . '<span class="dist-track"><span class="dist-fill ' . h($barClass) . '" style="width:' . $pct . '%"></span></span>'
            . '<span class="dist-num">' . (int)$cnt . '</span>'
            . '</' . $tag . '>';
    }
    return $html . '</div>';
}

$detailId = trim((string)($_GET['id'] ?? ''));
header('Content-Type: text/html; charset=utf-8');

if ($detailId !== '') {
    $st = $pdo->prepare('SELECT * FROM reports WHERE report_id = :rid LIMIT 1');
    $st->execute([':rid' => $detailId]);
    $row = $st->fetch(PDO::FETCH_ASSOC);
    if (!$row) {
        http_response_code(404);
        echo '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            . '<title>Не найден · Жора Админ</title><link rel="stylesheet" href="/fonts.css?v=2"><style>' . $baseCss . '</style></head><body><div class="wrap">'
            . '<div class="topbar"><div class="brand"><span class="brand-dot"></span><span>Отчёт не найден</span></div>'
            . '<a class="btn" href="/admin/">← Все отчёты</a></div>'
            . '<div class="card">Отчёт <code>' . h($detailId) . '</code> не найден или был удалён.</div></div></body></html>';
        exit;
    }

    $p = json_decode((string)$row['payload_json'], true);
    if (!is_array($p)) {
        $p = [];
    }
    $app = is_array($p['app'] ?? null) ? $p['app'] : [];
    $net = is_array($p['network'] ?? null) ? $p['network'] : [];
    $sp = is_array($p['speaker'] ?? null) ? $p['speaker'] : [];
    $tl = is_array($sp['firmware_timeline'] ?? null) ? $sp['firmware_timeline'] : [];
    $stand = is_array($p['stand'] ?? null) ? $p['stand'] : [];
    $prov = is_array($p['provisioning'] ?? null) ? $p['provisioning'] : [];
    $rt = is_array($p['runtime'] ?? null) ? $p['runtime'] : [];
    $stDiag = is_array($p['station_diag'] ?? null) ? $p['station_diag'] : [];
    $convs = is_array($p['conversations'] ?? null) ? $p['conversations'] : [];
    $note = trim((string)($p['user_note'] ?? ''));

    $fwBefore = (string)($sp['firmware_before'] ?? ($prov['firmware_before'] ?? ($row['firmware'] ?? '')));
    $fwPostReset = (string)($sp['post_reset_firmware'] ?? ($tl['post_reset_firmware'] ?? ''));
    $fwOtaTarget = (string)($sp['target_ota_version'] ?? ($tl['served_ota_version'] ?? ($tl['upstream_ota_version'] ?? ($stand['factory_ota_version'] ?? ''))));
    $fwAfter = (string)($sp['firmware_after'] ?? ($prov['firmware_after'] ?? ''));

    $standLogs = is_array($stand['log_tail'] ?? null) ? $stand['log_tail'] : [];
    $dnsLogs = is_array($stand['dns_log_tail'] ?? null) ? $stand['dns_log_tail'] : [];
    $localLogs = is_array($stand['local_log_tail'] ?? null) ? $stand['local_log_tail'] : [];
    $provLogs = is_array($prov['log_tail'] ?? null) ? $prov['log_tail'] : [];
    $stationLogs = is_array($p['station_log_tail'] ?? null) ? $p['station_log_tail'] : [];
    $rtErrors = is_array($rt['errors'] ?? null) ? $rt['errors'] : [];
    $rtEvents = is_array($rt['events_tail'] ?? null) ? $rt['events_tail'] : [];
    $pcLogLines = array_merge($rtErrors, $rtEvents);
    $stErrs = is_array($stDiag['recent_errors'] ?? null) ? $stDiag['recent_errors'] : [];
    $stCombinedLines = array_merge(
        $stErrs ? array_map(static fn($e) => '[ERR] ' . json_encode($e, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES), $stErrs) : [],
        $stationLogs
    );
    $prettyJson = json_encode($p, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) ?: '{}';

    $obsUas = is_array($tl['observed_uas'] ?? null) ? $tl['observed_uas'] : [];
    $otaReqs = is_array($tl['ota_requests'] ?? null) ? $tl['ota_requests'] : [];
    $otaDoms = is_array($tl['ota_domains_queried'] ?? null) ? $tl['ota_domains_queried'] : [];
    $steps = is_array($prov['steps'] ?? null) ? $prov['steps'] : [];

    $ts = (int)$row['created_at'];
    echo '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        . '<meta name="robots" content="noindex,nofollow">'
        . '<title>' . h($row['report_id']) . ' · Жора Админ</title><link rel="stylesheet" href="/fonts.css?v=2"><style>' . $baseCss . '</style></head><body><div class="wrap">';

    echo '<div class="topbar">'
        . '<div class="top-actions">'
        . '<a class="btn sm" href="/admin/">← Все отчёты</a>'
        . '<span class="brand"><span class="brand-dot"></span><span class="mono">' . h($row['report_id']) . '</span></span>'
        . '<span class="pill cyan">' . h($row['os'] ?: 'unknown') . '</span>'
        . '<span class="pill">' . h(($app['arch'] ?? '') !== '' ? $app['arch'] : '—') . '</span>'
        . '<span class="pill">v' . h($row['app_version'] ?: '?') . '</span>'
        . (!empty($app['channel']) ? '<span class="pill">' . h($app['channel']) . '</span>' : '')
        . '<span class="pill warn">' . h($row['trigger'] ?: 'manual') . '</span>'
        . '<span class="muted small js-ts" data-ts="' . $ts . '">' . date('Y-m-d H:i', $ts) . ' UTC</span>'
        . '</div>'
        . '<div class="top-actions">'
        . '<a class="btn sm" href="/admin/?download=' . rawurlencode((string)$row['report_id']) . '">Скачать JSON</a>'
        . '<form method="post" onsubmit="return confirm(\'Удалить отчёт ' . h($row['report_id']) . '?\');" style="display:inline">'
        . '<input type="hidden" name="action" value="delete"><input type="hidden" name="csrf" value="' . h($csrf) . '">'
        . '<input type="hidden" name="report_id" value="' . h($row['report_id']) . '">'
        . '<button class="btn danger sm" type="submit">Удалить</button></form>'
        . '</div></div>';

    if ($note !== '') {
        echo '<div class="note-card"><div class="title">Комментарий пользователя</div><div class="body">' . h($note) . '</div></div>';
    }

    echo '<div class="card" style="margin-bottom:14px"><h2>Колонка и цепочка прошивок</h2>'
        . '<div class="fw-chain">'
        . '<div class="fw-node"><div class="lbl">До сброса</div><div class="val">' . h($fwBefore !== '' ? $fwBefore : '—') . '</div></div>'
        . '<div class="fw-node"><div class="lbl">После сброса (factory)</div><div class="val">' . h($fwPostReset !== '' ? $fwPostReset : '—') . '</div></div>'
        . '<div class="fw-node"><div class="lbl">Цель OTA</div><div class="val">' . h($fwOtaTarget !== '' ? $fwOtaTarget : '—') . '</div></div>'
        . '<div class="fw-node"><div class="lbl">После прошивки</div><div class="val">' . h($fwAfter !== '' ? $fwAfter : '—') . '</div></div>'
        . '</div>'
        . '<div class="kv">'
        . '<div class="kv-item"><div class="kv-k">Модель</div><div class="kv-v mono">' . h($row['speaker_platform'] ?: ($sp['platform'] ?? '—')) . '</div></div>'
        . '<div class="kv-item"><div class="kv-k">MAC (OUI)</div><div class="kv-v mono">' . h($sp['mac_oui'] ?? '—') . '</div></div>'
        . '<div class="kv-item"><div class="kv-k">Режим</div><div class="kv-v">' . h($app['mode'] ?? '—') . '</div></div>'
        . '<div class="kv-item"><div class="kv-k">Сборка / канал</div><div class="kv-v mono">' . h(
            ($app['version_code'] ?? 0) ? ('#' . (int)$app['version_code']) : '—'
        ) . (!empty($app['channel']) ? ' · ' . h($app['channel']) : '') . '</div></div>'
        . '<div class="kv-item"><div class="kv-k">Роутер</div><div class="kv-v">' . h($net['router_brand'] ?? 'unknown') . '</div></div>'
        . '<div class="kv-item"><div class="kv-k">Доступ</div><div class="kv-v">' . (empty($sp['reachable']) ? 'offline' : 'online') . ' · SSH:' . (empty($sp['ssh_ok']) ? '0' : '1') . ' · ADB:' . (empty($sp['adb_ok']) ? '0' : '1') . '</div></div>'
        . '<div class="kv-item"><div class="kv-k">Standalone / Soloist</div><div class="kv-v">' . (empty($sp['standalone_running']) ? 'off' : 'on') . ' / ' . (empty($sp['soloist_running']) ? 'off' : 'on') . '</div></div>'
        . '</div>';

    if ($obsUas) {
        echo '<h3 style="margin-top:14px">Замеченные User-Agent</h3><div class="table-wrap"><table><thead><tr><th>Платформа</th><th>Версия</th><th>Factory</th><th>Путь</th></tr></thead><tbody>';
        foreach ($obsUas as $u) {
            if (!is_array($u)) continue;
            echo '<tr><td class="mono">' . h($u['platform'] ?? '—') . '</td><td class="mono">' . h($u['version'] ?? '—') . '</td>'
                . '<td>' . (!empty($u['is_factory']) ? '<span class="pill warn">factory</span>' : '<span class="pill off">нет</span>') . '</td>'
                . '<td class="mono small muted">' . h($u['path'] ?? '') . '</td></tr>';
        }
        echo '</tbody></table></div>';
    }
    if ($otaReqs) {
        echo '<h3 style="margin-top:14px">Запросы и решения OTA</h3><div class="table-wrap"><table><thead><tr><th>Событие</th><th>Платформа</th><th>Текущая</th><th>Цель</th><th>Причина</th></tr></thead><tbody>';
        foreach ($otaReqs as $o) {
            if (!is_array($o)) continue;
            echo '<tr><td><span class="pill warn">' . h($o['action'] ?? '') . '</span></td>'
                . '<td class="mono">' . h($o['platform'] ?? '—') . '</td>'
                . '<td class="mono">' . h($o['current_version'] ?? '—') . '</td>'
                . '<td class="mono">' . h($o['target_version'] ?? '—') . '</td>'
                . '<td class="small muted">' . h($o['reason'] ?? '') . '</td></tr>';
        }
        echo '</tbody></table></div>';
    }
    if ($otaDoms) {
        echo '<h3 style="margin-top:14px">DNS-домены, которые спрашивала колонка</h3><div class="pills">';
        foreach ($otaDoms as $d) {
            echo '<span class="pill mono">' . h($d) . '</span>';
        }
        echo '</div>';
    }
    echo '</div>';

    echo '<div class="detail-grid">'
        . '<div class="card"><h2>Сеть и перехват</h2><div class="pills">'
        . status_pill('L2 DNS', !empty($stand['l2_dns_active']), (string)($stand['l2_dns_backend'] ?? ''))
        . status_pill('WinDivert', !empty($stand['windivert_active']))
        . status_pill('Hotspot', !empty($stand['hotspot_active']))
        . status_pill('Npcap', !empty($stand['npcap_installed']) || !empty($net['npcap_installed']))
        . status_pill('Wi-Fi ПК', !empty($stand['wifi_available']) || !empty($net['wifi_available']))
        . status_pill('DHCP активен', !empty($stand['dhcp_active']))
        . status_pill('DHCP DISCOVER', !empty($stand['dhcp_discover_seen']))
        . status_pill('DHCP ACK', !empty($stand['dhcp_ack_seen']))
        . (!empty($stand['dhcp_router_faster']) ? '<span class="pill err">Роутер быстрее DHCP</span>' : '')
        . status_pill('RDNSS активен', !empty($stand['rdnss_active']))
        . status_pill('RDNSS RS', !empty($stand['rdnss_rs_seen']))
        . status_pill('RDNSS RA', ((int)($stand['rdnss_ra_sent'] ?? 0)) > 0, (string)((int)($stand['rdnss_ra_sent'] ?? 0)))
        . status_pill('IPv6 DNS', !empty($stand['rdnss_ipv6_dns_seen']))
        . status_pill('DNS запросов', ((int)($stand['dns_queries'] ?? 0)) > 0, (string)((int)($stand['dns_queries'] ?? 0)))
        . status_pill('quasar DNS', !empty($stand['dns_quasar_seen']))
        . status_pill('quasar HTTP', !empty($stand['http_quasar_seen']))
        . (!empty($stand['tls_cert_rejected']) ? '<span class="pill err">TLS rejected: ' . h($stand['tls_cert_reason'] ?? '') . '</span>' : '<span class="pill ok">TLS ok</span>')
        . status_pill('ADB пойман', !empty($stand['adb_detected']))
        . (!empty($net['local_vpn_detected']) ? '<span class="pill warn">VPN на ПК</span>' : '')
        . (!empty($net['station_vpn_enabled']) ? '<span class="pill cyan">VPN колонки: ' . h($net['station_vpn_protocol'] ?? 'on') . '</span>' : '')
        . '</div>';
    if (!empty($stand['port_warnings']) && is_array($stand['port_warnings'])) {
        echo '<h3 style="margin-top:12px">Предупреждения портов</h3><div class="alert-err">' . h(implode("\n", $stand['port_warnings'])) . '</div>';
    }
    if (!empty($stand['last_error'])) {
        echo '<h3 style="margin-top:12px">Последняя ошибка стенда</h3><div class="alert-err">' . h($stand['last_error']) . '</div>';
    }
    echo '</div>';

    echo '<div class="card"><h2>Шаги перепрошивки</h2>';
    if (!empty($prov['error'])) {
        echo '<div class="alert-err" style="margin-bottom:10px">' . h($prov['error']) . '</div>';
    }
    echo '<div class="small muted" style="margin-bottom:8px">Статус: <strong>' . h($prov['state'] ?? 'idle') . '</strong> · Прогресс: ' . (int)($prov['percent'] ?? 0) . '%'
        . (!empty($prov['failed_step']) ? ' · Сбой: <span style="color:var(--err)">' . h($prov['failed_step']) . '</span>' : '')
        . (isset($prov['duration_sec']) && $prov['duration_sec'] !== null ? ' · ' . (int)$prov['duration_sec'] . ' с' : '')
        . '</div>';
    if ($steps) {
        echo '<div class="table-wrap"><table><thead><tr><th>Шаг</th><th>Статус</th><th>Время</th><th>Детали</th></tr></thead><tbody>';
        foreach ($steps as $stItem) {
            if (!is_array($stItem)) continue;
            $ss = strtolower((string)($stItem['status'] ?? ''));
            $pc = ($ss === 'done' || $ss === 'ok') ? 'ok' : (($ss === 'error' || $ss === 'failed') ? 'err' : ($ss === 'running' ? 'warn' : 'off'));
            $dur = isset($stItem['duration_ms']) && is_numeric($stItem['duration_ms']) ? number_format(((float)$stItem['duration_ms']) / 1000, 1) . ' с' : '—';
            echo '<tr><td class="mono">' . h($stItem['id'] ?? '') . '</td><td><span class="pill ' . $pc . '">' . h($ss ?: '—') . '</span></td>'
                . '<td class="small muted">' . h($dur) . '</td><td class="small">' . h($stItem['detail'] ?? '') . '</td></tr>';
        }
        echo '</tbody></table></div>';
    } else {
        echo '<div class="muted small">Шаги ещё не запускались.</div>';
    }
    echo '</div></div>';

    if ($convs) {
        echo '<div class="card" style="margin-bottom:14px"><h2>Разговоры с Жорой (приложены с согласия)</h2><div class="chat-list">';
        foreach ($convs as $c) {
            if (!is_array($c)) continue;
            echo '<div class="chat-turn">'
                . '<div class="chat-meta"><span class="pill cyan">' . h($c['source'] ?? 'voice') . '</span><span>' . h($c['ts'] ?? '') . '</span></div>'
                . '<div class="chat-u"><strong>Пользователь:</strong> ' . h($c['user'] ?? '') . '</div>'
                . '<div class="chat-a"><strong>Жора:</strong> ' . h($c['assistant'] ?? '') . '</div>'
                . '</div>';
        }
        echo '</div></div>';
    }

    $tabs = [
        ['id' => 'stand', 'label' => 'stand.log', 'cnt' => count($standLogs), 'html' => render_log_lines($standLogs)],
        ['id' => 'dns', 'label' => 'dns.log', 'cnt' => count($dnsLogs), 'html' => render_log_lines($dnsLogs)],
        ['id' => 'local', 'label' => 'local.log', 'cnt' => count($localLogs), 'html' => render_log_lines($localLogs)],
        ['id' => 'prov', 'label' => 'provisioning', 'cnt' => count($provLogs), 'html' => render_log_lines($provLogs)],
        ['id' => 'station', 'label' => 'Колонка (standalone)', 'cnt' => count($stCombinedLines), 'html' => render_log_lines($stCombinedLines)],
        ['id' => 'pc', 'label' => 'События ПК', 'cnt' => count($pcLogLines), 'html' => render_log_lines($pcLogLines)],
    ];
    echo '<div class="card"><div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px">'
        . '<h2 style="margin:0">Логи</h2>'
        . '<input class="input" id="logSearch" type="text" placeholder="Фильтр по строкам лога…" style="min-width:220px">'
        . '</div><div class="log-tabs">';
    foreach ($tabs as $i => $t) {
        echo '<button type="button" class="log-tab' . ($i === 0 ? ' active' : '') . '" data-tab="' . h($t['id']) . '">' . h($t['label']) . ' (' . (int)$t['cnt'] . ')</button>';
    }
    echo '<button type="button" class="log-tab" data-tab="json">Сырой JSON</button></div>';
    foreach ($tabs as $i => $t) {
        echo '<div class="log-box log-pane" data-pane="' . h($t['id']) . '"' . ($i === 0 ? '' : ' hidden') . '>' . $t['html'] . '</div>';
    }
    echo '<div class="log-pane" data-pane="json" hidden>'
        . '<div style="margin-bottom:8px"><button type="button" class="btn sm" id="copyRawBtn">Скопировать JSON</button></div>'
        . '<pre class="log-box" id="rawJsonBox" style="margin:0">' . h($prettyJson) . '</pre></div></div>';

    echo '<script>'
        . 'document.querySelectorAll(".js-ts").forEach(el=>{const t=Number(el.dataset.ts||0)*1000;if(t>0)el.textContent=new Date(t).toLocaleString("ru-RU");});'
        . 'document.querySelectorAll(".log-tab").forEach(btn=>btn.addEventListener("click",()=>{'
        . 'document.querySelectorAll(".log-tab").forEach(b=>b.classList.toggle("active",b===btn));'
        . 'const id=btn.dataset.tab;document.querySelectorAll(".log-pane").forEach(p=>p.hidden=p.dataset.pane!==id);'
        . '}));'
        . 'const ls=document.getElementById("logSearch");'
        . 'if(ls)ls.addEventListener("input",()=>{const q=ls.value.toLowerCase();document.querySelectorAll(".log-line").forEach(ln=>{ln.hidden=q&&!ln.textContent.toLowerCase().includes(q);});});'
        . 'const cb=document.getElementById("copyRawBtn");'
        . 'if(cb)cb.addEventListener("click",async()=>{await navigator.clipboard.writeText(document.getElementById("rawJsonBox").textContent);cb.textContent="Скопировано!";setTimeout(()=>cb.textContent="Скопировать JSON",1500);});'
        . '</script></div></body></html>';
    exit;
}

// Dashboard list & stats
$allRows = $pdo->query(
    'SELECT id, report_id, created_at, trigger, app_version, os, speaker_platform,
            firmware, router_brand, provision_state, failed_step, tls_rejected, payload_json
     FROM reports ORDER BY id DESC LIMIT 500'
)->fetchAll(PDO::FETCH_ASSOC);

$now = time();
$cnt24h = 0;
$cnt7d = 0;
$cntErrors = 0;
$cntTls = 0;
$cntNotes = 0;
$cntDialogs = 0;
$osCounts = [];
$platCounts = [];
$stepCounts = [];
$routerCounts = [];
$fwCounts = [];
$verCounts = [];
$daily = [];
for ($d = 13; $d >= 0; $d--) {
    $daily[date('Y-m-d', $now - $d * 86400)] = 0;
}

$records = [];
foreach ($allRows as $r) {
    $p = json_decode((string)$r['payload_json'], true);
    if (!is_array($p)) {
        $p = [];
    }
    $ts = (int)$r['created_at'];
    if ($now - $ts <= 86400) $cnt24h++;
    if ($now - $ts <= 7 * 86400) $cnt7d++;
    $dayKey = date('Y-m-d', $ts);
    if (array_key_exists($dayKey, $daily)) $daily[$dayKey]++;

    $osName = (string)($r['os'] ?: 'unknown');
    $plat = (string)($r['speaker_platform'] ?: 'unknown');
    $rtr = (string)($r['router_brand'] ?: 'unknown');
    $fStep = (string)($r['failed_step'] ?: '');
    $pState = (string)($r['provision_state'] ?: 'idle');
    $tls = !empty($r['tls_rejected']);
    $note = trim((string)($p['user_note'] ?? ''));
    $hasConv = !empty($p['includes_conversations']) || !empty($p['conversations']);
    $postFw = (string)($p['speaker']['post_reset_firmware'] ?? ($p['speaker']['firmware_timeline']['post_reset_firmware'] ?? ''));
    $otaTgt = (string)($p['speaker']['target_ota_version'] ?? '');
    $fwMain = (string)($r['firmware'] ?: $postFw ?: 'unknown');

    if ($pState === 'error' || $fStep !== '') $cntErrors++;
    if ($tls) $cntTls++;
    if ($note !== '') $cntNotes++;
    if ($hasConv) $cntDialogs++;

    $osCounts[$osName] = ($osCounts[$osName] ?? 0) + 1;
    $platCounts[$plat] = ($platCounts[$plat] ?? 0) + 1;
    $routerCounts[$rtr] = ($routerCounts[$rtr] ?? 0) + 1;
    $appVer = trim((string)($r['app_version'] ?? ''));
    if ($appVer !== '') $verCounts[$appVer] = ($verCounts[$appVer] ?? 0) + 1;
    if ($fStep !== '') $stepCounts[$fStep] = ($stepCounts[$fStep] ?? 0) + 1;
    if ($fwMain !== 'unknown') $fwCounts[$fwMain] = ($fwCounts[$fwMain] ?? 0) + 1;

    $records[] = [
        'report_id' => (string)$r['report_id'],
        'created_at' => $ts,
        'trigger' => (string)$r['trigger'],
        'app_version' => (string)$r['app_version'],
        'os' => $osName,
        'platform' => $plat,
        'router' => $rtr,
        'fw_before' => (string)($r['firmware'] ?? ''),
        'fw_post' => $postFw,
        'fw_ota' => $otaTgt,
        'state' => $pState,
        'failed_step' => $fStep,
        'tls' => $tls,
        'note' => $note,
        'has_conv' => $hasConv,
        'raw_low' => mb_strtolower((string)$r['report_id'] . ' ' . $appVer . ' ' . $plat . ' ' . $fwMain . ' ' . $postFw . ' ' . $note . ' ' . $rtr . ' ' . $osName . ' ' . $fStep),
    ];
}

$q = trim((string)($_GET['q'] ?? ''));
$fOs = trim((string)($_GET['os'] ?? ''));
$fPlat = trim((string)($_GET['platform'] ?? ''));
$fVer = trim((string)($_GET['version'] ?? ''));
$fRouter = trim((string)($_GET['router'] ?? ''));
$fStepFilter = trim((string)($_GET['failed_step'] ?? ''));
$fOnly = trim((string)($_GET['only'] ?? 'all'));
$qLow = mb_strtolower($q);

$filtered = array_values(array_filter($records, static function (array $rec) use ($qLow, $fOs, $fPlat, $fVer, $fRouter, $fStepFilter, $fOnly): bool {
    if ($fOs !== '' && $rec['os'] !== $fOs) return false;
    if ($fPlat !== '' && $rec['platform'] !== $fPlat) return false;
    if ($fVer !== '' && $rec['app_version'] !== $fVer) return false;
    if ($fRouter !== '' && $rec['router'] !== $fRouter) return false;
    if ($fStepFilter !== '' && $rec['failed_step'] !== $fStepFilter) return false;
    if ($fOnly === 'errors' && $rec['state'] !== 'error' && $rec['failed_step'] === '') return false;
    if ($fOnly === 'notes' && $rec['note'] === '') return false;
    if ($fOnly === 'dialogs' && !$rec['has_conv']) return false;
    if ($fOnly === 'tls' && !$rec['tls']) return false;
    if ($qLow !== '' && !str_contains($rec['raw_low'], $qLow)) return false;
    return true;
}));

$maxDay = max(1, max($daily));
$flashMsg = ($_GET['msg'] ?? '') === 'deleted' ? 'Отчёт удалён.' : '';

echo '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    . '<meta name="robots" content="noindex,nofollow">'
    . '<title>Отчёты · Станция Жора</title><link rel="stylesheet" href="/fonts.css?v=2"><style>' . $baseCss . '</style></head><body><div class="wrap">';

echo '<div class="topbar">'
    . '<div class="brand"><span class="brand-dot"></span><span>Станция Жора</span><span class="brand-sub">· Панель отчётов</span></div>'
    . '<div class="top-actions">'
    . '<a class="btn sm" href="/admin/">Обновить</a>'
    . '<form method="post" style="display:inline"><input type="hidden" name="action" value="logout"><input type="hidden" name="csrf" value="' . h($csrf) . '"><button class="btn sm" type="submit">Выйти</button></form>'
    . '</div></div>';

if ($flashMsg !== '') {
    echo '<div class="alert-ok">' . h($flashMsg) . '</div>';
}

echo '<div class="kpis">'
    . '<div class="kpi"><div class="kpi-label">Всего отчётов</div><div class="kpi-val">' . count($records) . '</div><div class="kpi-sub">24ч: ' . $cnt24h . ' · 7д: ' . $cnt7d . '</div></div>'
    . '<div class="kpi"><div class="kpi-label">Сбои настройки</div><div class="kpi-val" style="color:' . ($cntErrors > 0 ? 'var(--err)' : 'var(--ok)') . '">' . $cntErrors . '</div><div class="kpi-sub">ошибка на этапе прошивки</div></div>'
    . '<div class="kpi"><div class="kpi-label">Моделей колонок</div><div class="kpi-val">' . count($platCounts) . '</div><div class="kpi-sub">уникальных платформ</div></div>'
    . '<div class="kpi"><div class="kpi-label">TLS отклонён</div><div class="kpi-val" style="color:' . ($cntTls > 0 ? 'var(--accent)' : 'var(--text)') . '">' . $cntTls . '</div><div class="kpi-sub">свежая прошивка / сброс</div></div>'
    . '<div class="kpi"><div class="kpi-label">С комментариями</div><div class="kpi-val">' . $cntNotes . '</div><div class="kpi-sub">с диалогами: ' . $cntDialogs . '</div></div>'
    . '</div>';

echo '<div class="charts-grid">'
    . '<div class="card chart-wide"><h3>Отчёты за последние 14 дней</h3><div class="daily-bars">';
foreach ($daily as $dk => $dv) {
    $pct = $dv > 0 ? max(8, (int)round(($dv / $maxDay) * 100)) : 0;
    echo '<div class="day-col"><div class="day-cnt">' . ($dv > 0 ? $dv : '') . '</div>'
        . '<div class="day-bar' . ($dv === 0 ? ' empty' : '') . '" style="height:' . ($dv > 0 ? $pct : 4) . '%"></div>'
        . '<div class="day-lbl">' . h(substr($dk, 5)) . '</div></div>';
}
echo '</div></div>'
    . '<div class="card"><h3>Модели колонок</h3>' . render_dist_bars($platCounts, 'platform', 'cyan') . '</div>'
    . '<div class="card"><h3>Операционные системы</h3>' . render_dist_bars($osCounts, 'os', 'ok') . '</div>'
    . '<div class="card"><h3>Шаги сбоя</h3>' . render_dist_bars($stepCounts, 'failed_step', 'err') . '</div>'
    . '<div class="card"><h3>Роутеры</h3>' . render_dist_bars($routerCounts, 'router', '') . '</div>'
    . '<div class="card" style="grid-column: span 2"><h3>Версии прошивок</h3>' . render_dist_bars($fwCounts, 'q', '') . '</div>'
    . '</div>';

echo '<div class="card">'
    . '<form method="get" class="filters">'
    . '<input class="input search" type="text" name="q" value="' . h($q) . '" placeholder="Поиск: код ZH-..., модель, прошивка, комментарий…">'
    . '<select name="os"><option value="">Все ОС</option>';
foreach (array_keys($osCounts) as $o) {
    echo '<option value="' . h($o) . '"' . ($fOs === $o ? ' selected' : '') . '>' . h($o) . '</option>';
}
echo '</select><select name="platform"><option value="">Все модели</option>';
foreach (array_keys($platCounts) as $pl) {
    echo '<option value="' . h($pl) . '"' . ($fPlat === $pl ? ' selected' : '') . '>' . h($pl) . '</option>';
}
echo '</select><select name="version"><option value="">Все версии</option>';
foreach (array_keys($verCounts) as $vr) {
    echo '<option value="' . h($vr) . '"' . ($fVer === $vr ? ' selected' : '') . '>v' . h($vr) . '</option>';
}
echo '</select><select name="only">'
    . '<option value="all"' . ($fOnly === 'all' ? ' selected' : '') . '>Все</option>'
    . '<option value="errors"' . ($fOnly === 'errors' ? ' selected' : '') . '>Только сбои</option>'
    . '<option value="tls"' . ($fOnly === 'tls' ? ' selected' : '') . '>Только TLS</option>'
    . '<option value="notes"' . ($fOnly === 'notes' ? ' selected' : '') . '>С комментарием</option>'
    . '<option value="dialogs"' . ($fOnly === 'dialogs' ? ' selected' : '') . '>С диалогами</option>'
    . '</select>'
    . '<button class="btn primary sm" type="submit">Фильтр</button>'
    . '<a class="btn sm" href="/admin/">Сбросить</a>'
    . '<span class="muted small" style="margin-left:auto">Показано: ' . count($filtered) . '</span>'
    . '</form>';

echo '<div class="table-wrap"><table><thead><tr>'
    . '<th>Код</th><th>Версия</th><th>Время</th><th>ОС</th><th>Колонка</th><th>Прошивки</th><th>Статус</th><th>Детали</th>'
    . '</tr></thead><tbody>';

if (!$filtered) {
    echo '<tr><td colspan="8" class="muted" style="text-align:center;padding:28px">По этим фильтрам отчётов пока нет.</td></tr>';
} else {
    foreach ($filtered as $rec) {
        $fwChain = [];
        if ($rec['fw_before'] !== '') $fwChain[] = $rec['fw_before'];
        if ($rec['fw_post'] !== '' && $rec['fw_post'] !== $rec['fw_before']) $fwChain[] = 'сброс:' . $rec['fw_post'];
        if ($rec['fw_ota'] !== '') $fwChain[] = '→' . $rec['fw_ota'];
        $statePill = $rec['failed_step'] !== ''
            ? '<span class="pill err">' . h($rec['failed_step']) . '</span>'
            : ($rec['state'] === 'done'
                ? '<span class="pill ok">готово</span>'
                : ($rec['state'] === 'error'
                    ? '<span class="pill err">ошибка</span>'
                    : '<span class="pill off">' . h($rec['state']) . '</span>'));
        $extras = [];
        if ($rec['tls']) $extras[] = '<span class="pill warn">TLS</span>';
        if ($rec['note'] !== '') $extras[] = '<span class="pill cyan">комментарий</span>';
        if ($rec['has_conv']) $extras[] = '<span class="pill ok">диалоги</span>';
        $snippet = $rec['note'] !== '' ? mb_substr($rec['note'], 0, 90) . (mb_strlen($rec['note']) > 90 ? '…' : '') : '';
        $href = '/admin/?id=' . rawurlencode($rec['report_id']);
        echo '<tr class="row-link" onclick="location.href=\'' . h($href) . '\'">'
            . '<td><a class="mono" style="font-weight:700" href="' . h($href) . '">' . h($rec['report_id']) . '</a></td>'
            . '<td><span class="pill mono">' . h($rec['app_version'] !== '' ? 'v' . $rec['app_version'] : '—') . '</span></td>'
            . '<td class="small muted js-ts" data-ts="' . $rec['created_at'] . '">' . date('Y-m-d H:i', $rec['created_at']) . '</td>'
            . '<td><span class="pill">' . h($rec['os']) . '</span></td>'
            . '<td class="mono small">' . h($rec['platform']) . '</td>'
            . '<td class="mono small muted">' . h($fwChain ? implode(' ', $fwChain) : '—') . '</td>'
            . '<td>' . $statePill . '</td>'
            . '<td><div class="pills">' . implode('', $extras) . '</div>' . ($snippet !== '' ? '<div class="small muted" style="margin-top:4px">' . h($snippet) . '</div>' : '') . '</td>'
            . '</tr>';
    }
}

echo '</tbody></table></div></div>'
    . '<script>document.querySelectorAll(".js-ts").forEach(el=>{const t=Number(el.dataset.ts||0)*1000;if(t>0)el.textContent=new Date(t).toLocaleString("ru-RU",{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"});});</script>'
    . '</div></body></html>';
