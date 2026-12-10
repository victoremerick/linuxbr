<?php
declare(strict_types=1);
$asset = basename((string)parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH));
if (!in_array($asset, ['InRelease', 'Release', 'Release.gpg'], true)) {
    http_response_code(404); exit;
}
$file = __DIR__ . '/dists/trixie/' . $asset;
if (!is_file($file)) { http_response_code(503); exit; }
header('Content-Type: application/octet-stream');
header('Cache-Control: no-store');
readfile($file);
