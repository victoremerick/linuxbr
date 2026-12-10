<?php
declare(strict_types=1);

use LinuxBR\Catalog;
use LinuxBR\Corrections;

require_once __DIR__.'/../server/webapps/src/Catalog.php';
require_once __DIR__.'/../server/webapps/src/Corrections.php';

function check(bool $condition, string $message): void {
    if (!$condition) throw new RuntimeException($message);
    echo $message, PHP_EOL;
}

function conflict(callable $callback): bool {
    try {
        $callback();
    } catch (RuntimeException $error) {
        return $error->getCode() === 409;
    }
    return false;
}

function application(string $id, string $name, string $license = ''): array {
    $url = 'https://apps.example.org/' . $id;
    return ['id'=>$id,'name'=>$name,'description'=>'Aplicativo de teste','category'=>'Produtividade',
            'url'=>$url,'source'=>$url,'favicon'=>$url.'/favicon.ico','license'=>$license];
}

function publicData(Catalog $catalog): array {
    $envelope = $catalog->envelope();
    $key = sodium_crypto_sign_publickey_from_secretkey(
        base64_decode(trim(file_get_contents($catalog->config['secret_key_file'])), true));
    $json = base64_decode($envelope['payload'], true);
    $signature = base64_decode($envelope['signature'], true);
    if (!sodium_crypto_sign_verify_detached($signature, $json, $key)) {
        throw new RuntimeException('A assinatura da publicação não foi validada.');
    }
    return json_decode($json, true, 32, JSON_THROW_ON_ERROR);
}

$configFile = getenv('LINUXBR_CATALOG_CONFIG');
if (!$configFile || !is_file($configFile)) throw new RuntimeException('Informe a configuração do laboratório local.');
$test = require $configFile;
if (($test['source_id'] ?? null) !== 'linuxbr-loja-lab' || !str_starts_with($test['dsn'] ?? '', 'mysql:host=127.0.0.1;')) {
    throw new RuntimeException('Execute somente com a fonte e o banco local de teste.');
}
require __DIR__.'/../server/webapps/src/bootstrap.php';
check((int)$db->query('SELECT COUNT(*) FROM publications')->fetchColumn() === 0, 'Banco isolado sem publicações');

$catalog->save(application('alpha','Alpha','MPL-2.0'), 0, 'published', 'teste');
$old = $catalog->preview();
check($old['active'] === 0 && count($old['changes']['added']) === 1, 'Prévia inicial identifica inclusão');
$catalog->save(application('beta','Beta'), 0, 'published', 'teste');
check(conflict(fn() => $catalog->publish('teste', $old['token'])), 'Publicação recusa prévia concorrente');
$first = $catalog->publish('teste', $catalog->preview()['token']);
check(count(publicData($catalog)['apps']) === 2, 'Primeiro lote enviado com assinatura Ed25519 válida');

$catalog->save(application('alpha','Alpha revisado'), 1, 'published', 'teste');
$catalog->save(application('beta','Beta'), 1, 'disabled', 'teste');
$catalog->save(application('gama','Gama'), 0, 'published', 'teste');
$editorial = $catalog->preview();
check(array_column($editorial['changes']['added'], 'id') === ['gama'], 'Prévia lista ficha adicionada');
check(array_column($editorial['changes']['removed'], 'id') === ['beta'], 'Prévia lista ficha removida');
$changed = $editorial['changes']['changed'][0];
check($changed['id'] === 'alpha' && $changed['fields']['license']['before'] === 'MPL-2.0'
    && $changed['fields']['license']['after'] === null, 'Prévia distingue nome alterado e licença removida');

$renewed = $catalog->renew();
check($renewed['revision'] > $first['revision'] && publicData($catalog)['apps'][0]['name'] === 'Alpha',
      'Renovação assina o conteúdo ativo sem promover o lote pendente');
check(conflict(fn() => $catalog->publish('teste', $editorial['token'])), 'Revisão ativa concorrente invalida a prévia');
$second = $catalog->publish('teste', $catalog->preview()['token']);
$current = $catalog->preview();
check($current['rollback']['revision'] === $renewed['revision'], 'Prévia localiza a última revisão assinada anterior');
$restored = $catalog->restore('teste', $second['revision'], $current['rollback']['revision']);
$recovered = array_column(publicData($catalog)['apps'], null, 'id');
check($restored['revision'] > $second['revision'] && $recovered['alpha']['name'] === 'Alpha'
    && $recovered['alpha']['revision'] > 2 && $recovered['beta']['status'] === 'published'
    && $recovered['gama']['status'] === 'disabled', 'Restauração mantém revisões crescentes e publica remoções');
check(conflict(fn() => $catalog->restore('teste', $second['revision'], $renewed['revision'])),
      'Restauração recusa prévia anterior a outra publicação');

$corrections = new Corrections($catalog);
$evidence = ['kind'=>'linux','app'=>'ctx-example','name'=>'Ficha de teste','field'=>'license',
             'reference'=>'https://apps.example.org/ctx-example','proposed'=>'Apache-2.0',
             'evidence'=>'https://apps.example.org/ctx-example/license','reason'=>'Licença publicada pelo responsável.'];
$submitted = $corrections->submit($evidence);
check($submitted['id'] > 0 && $submitted['state'] === 'pending', 'Correção recebe protocolo e entra em análise');
$decision = $corrections->review($submitted['id'], 'accepted', 'Evidência conferida.', 'admin-teste');
check($decision['state'] === 'accepted' && $decision['history'][0]['actor'] === 'admin-teste'
    && $decision['history'][0]['reason'] === 'Evidência conferida.', 'Decisão registra estado e histórico editorial');
check(conflict(fn() => $corrections->review($submitted['id'], 'rejected', 'Tentativa concorrente.', 'admin-teste')),
      'Correção já julgada recusa segunda decisão');
$invalid = false;
try {
    $corrections->submit(array_replace($evidence, ['evidence'=>'https://localhost/private']));
} catch (InvalidArgumentException) {
    $invalid = true;
}
check($invalid, 'Correção exige referência HTTPS pública');
