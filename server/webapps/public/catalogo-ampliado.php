<?php
declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: no-referrer');
header("Content-Security-Policy: default-src 'none'");

function sendDiscovery(mixed $body, int $code = 200): never {
    http_response_code($code);
    if ($code === 200) header('Cache-Control: public, max-age=180');
    echo json_encode($body, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    exit;
}

function foldedDiscovery(string $value): string {
    $value = function_exists('mb_strtolower') ? mb_strtolower($value, 'UTF-8') : strtolower($value);
    return strtr($value, ['á'=>'a','à'=>'a','â'=>'a','ã'=>'a','ä'=>'a','ç'=>'c','é'=>'e','è'=>'e','ê'=>'e','ë'=>'e',
                         'í'=>'i','ì'=>'i','î'=>'i','ï'=>'i','ó'=>'o','ò'=>'o','ô'=>'o','õ'=>'o','ö'=>'o',
                         'ú'=>'u','ù'=>'u','û'=>'u','ü'=>'u','ñ'=>'n','ý'=>'y','ÿ'=>'y']);
}

function categoryDiscovery(string $raw): string {
    static $cache = [];
    if (isset($cache[$raw])) return $cache[$raw];
    $names = [
        'Imagem e criação' => ['graphics','photography','image','design','imagem','criação','gráficos'],
        'Internet e comunicação' => ['network','web','web-browser','internet','chat','email','comunicação','conectividade','mapas'],
        'Jogos' => ['games','game','jogos'],
        'Música e vídeo' => ['audiovideo','audio','video','sound','multimedia','áudio','música','vídeo'],
        'Produtividade' => ['office','texteditors','wordprocessors','officebusiness','produtividade','escritório'],
        'Utilitários' => ['utility','utils','archiving','terminal','x11','utilitários','ferramentas de terminal'],
        'Desenvolvimento' => ['development','devel','ide','database','vcs','desenvolvimento'],
        'Educação' => ['education','science','math','astronomy','edu','educação','ciência'],
        'Sistema' => ['system','admin','shells','settings','sistema'],
    ];
    $tags = array_map('trim', explode(',', str_replace(';', ',', foldedDiscovery($raw))));
    foreach ($names as $label => $aliases) {
        if (array_intersect($tags, array_map('foldedDiscovery', [$label, ...$aliases]))) return $cache[$raw] = $label;
    }
    return $cache[$raw] = 'Outras categorias';
}

try {
    if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'GET') {
        header('Allow: GET');
        sendDiscovery(['error'=>'Use uma consulta GET.'], 405);
    }
    $input = [];
    foreach (['q','platform','format','category','page'] as $parameter) {
        $value = $_GET[$parameter] ?? '';
        if (!is_string($value) || strlen($value) > 240 || preg_match('//u', $value) !== 1) {
            sendDiscovery(['error'=>'Filtro do catálogo inválido.'], 400);
        }
        $input[$parameter] = trim($value);
    }
    $file = __DIR__.'/catalogo-ampliado.json.gz';
    if (!is_file($file)) sendDiscovery(['error'=>'O catálogo ampliado ainda não está disponível.'], 503);
    $contents = file_get_contents($file, false, null, 0, 8 * 1024 * 1024);
    $plain = $contents === false ? false : gzdecode($contents, 24 * 1024 * 1024);
    if ($plain === false) throw new RuntimeException('Index unreadable.');
    $index = json_decode($plain, true, 8, JSON_THROW_ON_ERROR);
    unset($plain, $contents);
    $formats = ['Debian'=>'DEB','Flathub'=>'Flatpak','Snap'=>'Snap','Homebrew'=>'Homebrew',
                'Nixpkgs'=>'Nix','WinGet'=>'Windows','Scoop'=>'Windows','Site do serviço'=>'Web'];
    $size = 24;
    $page = max(1, min(10000, (int)$input['page']));
    $words = preg_split('/\s+/', foldedDiscovery($input['q']), 16, PREG_SPLIT_NO_EMPTY);
    $categories = [];
    $sourceCounts = [];
    $matches = [];
    foreach ($index as [$platform,$provider,$id,$name,$category,$link]) {
        $category = categoryDiscovery($category);
        $categories[$category] = true;
        $sourceCounts[$platform] = ($sourceCounts[$platform] ?? 0) + 1;
        $format = $formats[$provider] ?? '';
        if (($input['platform'] && $platform !== $input['platform']) || ($input['format'] && $format !== $input['format'])
            || ($input['category'] && $category !== $input['category'])) continue;
        $searchable = foldedDiscovery("$name $provider $id $category");
        foreach ($words as $word) {
            if (!str_contains($searchable, $word)) continue 2;
        }
        $matches[] = [$platform,$provider,$id,$name,$category,$link,$format];
    }
    $count = count($matches);
    $pages = max(1, (int)ceil($count / $size));
    $page = min($page, $pages);
    $items = [];
    foreach (array_slice($matches, ($page - 1) * $size, $size) as [$platform,$provider,$id,$name,$category,$link,$format]) {
        $items[] = ['kind'=>$platform,'provider'=>$provider,'id'=>$id,'name'=>$name,'category'=>$category,'reference'=>$link,
                    'format'=>$format,'key'=>hash('sha256', $platform."\0".$provider."\0".$id)];
    }
    $labels = array_keys($categories);
    sort($labels);
    sendDiscovery(['total'=>$count,'page'=>$page,'pages'=>$pages,'categories'=>$labels,
                   'formats'=>array_values(array_unique($formats)),'platform_counts'=>$sourceCounts,'apps'=>$items]);
} catch (Throwable $error) {
    sendDiscovery(['error'=>'Não foi possível consultar o catálogo ampliado.'], 503);
}
