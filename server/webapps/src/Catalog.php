<?php
declare(strict_types=1);
namespace LinuxBR;

final class Catalog {
    public function __construct(public readonly \PDO $db, public readonly array $config) {}

    public static function encode(mixed $data): string {
        return json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    }

    public static function identifier(mixed $id): string {
        if (!is_string($id) || !preg_match('/\A[a-z0-9][a-z0-9._-]{0,79}\z/', $id)) {
            throw new \InvalidArgumentException('Identificador inválido.');
        }
        return $id;
    }

    public static function url(mixed $url): string {
        if (!is_string($url) || strlen($url) > 2048 || preg_match('/[\x00-\x20\x7f\\\\]/', $url)) {
            throw new \InvalidArgumentException('Endereço inválido.');
        }
        $p = parse_url($url);
        if (!$p || ($p['scheme'] ?? '') !== 'https' || isset($p['user']) || isset($p['pass']) ||
            isset($p['fragment']) || (($p['port'] ?? 443) !== 443) ||
            !preg_match('/\A(?=.{1,253}\z)[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\z/i', $p['host'] ?? '') ||
            !str_contains($p['host'], '.') || filter_var($p['host'], FILTER_VALIDATE_IP)) {
            throw new \InvalidArgumentException('Use um domínio público HTTPS, sem credenciais ou fragmentos.');
        }
        foreach (explode('.', $p['host']) as $label) {
            if (!$label || strlen($label) > 63 || str_starts_with($label, '-') || str_ends_with($label, '-')) {
                throw new \InvalidArgumentException('Domínio inválido.');
            }
        }
        if (preg_match('/\.(local|localhost|internal|test|invalid)\z/i', $p['host'])) {
            throw new \InvalidArgumentException('Use um domínio público.');
        }
        return $url;
    }

    public static function document(array $input): array {
        $out = ['id' => self::identifier($input['id'] ?? null)];
        foreach (['name'=>120,'description'=>2000,'category'=>80,'changelog'=>4000] as $field=>$limit) {
            $value = $input[$field] ?? '';
            if (!is_string($value) || strlen($value) > $limit || preg_match('/[\x00-\x08\x0b\x0c\x0e-\x1f]/', $value) ||
                ($field !== 'changelog' && trim($value) === '')) throw new \InvalidArgumentException('Campo inválido: '.$field);
            $out[$field] = trim($value);
        }
        foreach (['url','source','favicon'] as $field) $out[$field] = self::url($input[$field] ?? '');
        $out['host'] = strtolower(parse_url($out['url'], PHP_URL_HOST));
        if (parse_url($out['url'], PHP_URL_QUERY) !== null) throw new \InvalidArgumentException('A página inicial não pode conter parâmetros de sessão.');
        $out['linux_available'] = $input['linux_available'] ?? 'unknown';
        if (!in_array($out['linux_available'], ['yes','no','unknown'], true)) throw new \InvalidArgumentException('Disponibilidade inválida.');
        $out['screenshots'] = $input['screenshots'] ?? [];
        if (!is_array($out['screenshots']) || !array_is_list($out['screenshots']) || count($out['screenshots']) > 8) throw new \InvalidArgumentException('Capturas inválidas.');
        foreach ($out['screenshots'] as $url) self::url($url);
        $out['upstream_version'] = $input['upstream_version'] ?? null;
        $out['upstream_release_url'] = $input['upstream_release_url'] ?? null;
        if ($out['upstream_version'] !== null) {
            if (!is_string($out['upstream_version']) || strlen($out['upstream_version']) > 80 || trim($out['upstream_version']) === '') throw new \InvalidArgumentException('Versão inválida.');
            self::url($out['upstream_release_url']);
        } else $out['upstream_release_url'] = null;
        if (($input['license'] ?? '') !== '') {
            $license = $input['license'];
            if (!is_string($license) || strlen($license) > 240 || preg_match('/[\x00-\x1f\x7f]/', $license)) {
                throw new \InvalidArgumentException('Licença inválida.');
            }
            $out['license'] = trim($license);
        }
        $out['kind'] = 'web';
        return $out;
    }

    public function audit(string $actor, string $action, string $subject): void {
        $s = $this->db->prepare('INSERT INTO audit_log(actor,action,subject) VALUES(?,?,?)');
        $s->execute([$actor,$action,$subject]);
    }

    public function save(array $input, int $expected, string $status, string $actor): array {
        $document = self::document($input);
        if (!in_array($status, ['draft','published','disabled'], true)) throw new \InvalidArgumentException('Estado inválido.');
        $this->db->beginTransaction();
        try {
            $s = $this->db->prepare('SELECT revision FROM applications WHERE id=? FOR UPDATE');$s->execute([$document['id']]);
            $old = $s->fetchColumn();
            if (($old === false ? 0 : (int)$old) !== $expected) throw new \RuntimeException('O registro mudou. Atualize antes de salvar.', 409);
            $revision = $expected + 1;
            if ($old === false) {
                $s = $this->db->prepare('INSERT INTO applications(id,revision,status,document) VALUES(?,?,?,?)');
                $s->execute([$document['id'],$revision,$status,self::encode($document)]);
            } else {
                $s = $this->db->prepare('UPDATE applications SET revision=?,status=?,document=? WHERE id=?');
                $s->execute([$revision,$status,self::encode($document),$document['id']]);
            }
            $this->audit($actor,'save-'.$status,$document['id']);$this->db->commit();
            return ['id'=>$document['id'],'revision'=>$revision];
        } catch (\Throwable $e) {$this->db->rollBack();throw $e;}
    }

    public function rows(): array {
        return array_map(function($row) {
            return array_merge(json_decode($row['document'],true,512,JSON_THROW_ON_ERROR),
                ['revision'=>(int)$row['revision'],'status'=>$row['status'],'updated_at'=>$row['updated_at']]);
        }, $this->db->query('SELECT * FROM applications ORDER BY id')->fetchAll());
    }

    private function signingKey(): string {
        $key = base64_decode(trim(file_get_contents($this->config['secret_key_file'])), true);
        if ($key === false || strlen($key) !== SODIUM_CRYPTO_SIGN_SECRETKEYBYTES) throw new \RuntimeException('Chave de assinatura inválida.');
        return $key;
    }

    public static function editorialContent(array $row): array {
        $result = self::document($row);
        $result['status'] = $row['status'];
        return $result;
    }

    public static function changes(array $before, array $after): array {
        $previous = array_column(array_filter($before, fn($row) => $row['status'] === 'published'), null, 'id');
        $next = array_column(array_filter($after, fn($row) => $row['status'] === 'published'), null, 'id');
        $result = ['added' => [], 'changed' => [], 'removed' => []];
        foreach ($next as $id => $row) {
            $label = ['id' => $id, 'name' => $row['name']];
            if (!isset($previous[$id])) {
                $result['added'][] = $label;
            } else {
                $old = self::editorialContent($previous[$id]);
                $new = self::editorialContent($row);
                $fields = [];
                foreach (array_unique([...array_keys($old), ...array_keys($new)]) as $field) {
                    $oldValue = $old[$field] ?? null;
                    $newValue = $new[$field] ?? null;
                    if ($oldValue !== $newValue) $fields[$field] = ['before' => $oldValue, 'after' => $newValue];
                }
                if ($fields) $result['changed'][] = $label + ['fields' => $fields];
            }
        }
        foreach (array_diff_key($previous, $next) as $id => $row) {
            $result['removed'][] = ['id' => $id, 'name' => $row['name']];
        }
        return $result;
    }

    private function publication(?string $envelope, string $key): ?array {
        if ($envelope === null || $envelope === '') return null;
        try {
            $package = json_decode($envelope, true, 512, JSON_THROW_ON_ERROR);
            $public = sodium_crypto_sign_publickey_from_secretkey($key);
            $payload = base64_decode($package['payload'], true);
            $signature = base64_decode($package['signature'], true);
            if ($package['algorithm'] !== 'ed25519' || $package['key_id'] !== hash('sha256', $public)
                || $payload === false || $signature === false || strlen($signature) !== SODIUM_CRYPTO_SIGN_BYTES
                || !sodium_crypto_sign_verify_detached($signature, $payload, $public)) return null;
            $decoded = json_decode($payload, true, 512, JSON_THROW_ON_ERROR);
            if ($decoded['schema'] !== 1 || $decoded['source_id'] !== $this->config['source_id']
                || !is_int($decoded['revision']) || $decoded['revision'] < 1 || !is_array($decoded['apps'])) return null;
            foreach ($decoded['apps'] as $app) {
                self::document($app);
                if (!in_array($app['status'], ['published', 'disabled'], true)
                    || !is_int($app['revision']) || $app['revision'] < 1) return null;
            }
            return $decoded;
        } catch (\JsonException|\InvalidArgumentException|\TypeError) {
            return null;
        }
    }

    private function publications(string $key, bool $withPrevious = true): array {
        $stored = $this->db->query(
            'SELECT revision,envelope FROM publications WHERE envelope IS NOT NULL ORDER BY revision DESC LIMIT 1');
        $current = $stored->fetch();
        $active = $this->publication($current['envelope'] ?? null, $key);
        if (!$active || !$withPrevious) return [$active, null];
        $cursor = (int)$current['revision'];
        $history = $this->db->prepare(
            'SELECT revision,envelope FROM publications WHERE revision<? AND envelope IS NOT NULL ORDER BY revision DESC LIMIT 8');
        do {
            $history->execute([$cursor]);
            $page = $history->fetchAll();
            foreach ($page as $candidate) {
                $cursor = (int)$candidate['revision'];
                $previous = $this->publication($candidate['envelope'], $key);
                if ($previous && array_filter(self::changes($active['apps'], $previous['apps']))) {
                    return [$active, $previous];
                }
            }
        } while (count($page) === 8);
        return [$active, null];
    }

    private function candidateRows(): array {
        return array_values(array_filter($this->rows(), fn($row) => $row['status'] !== 'draft'));
    }

    private static function previewFor(?array $active, ?array $previous, array $rows): array {
        $activeRevision = $active['revision'] ?? 0;
        $activeApps = $active['apps'] ?? [];
        $undo = $previous ? self::changes($activeApps, $previous['apps']) : null;
        return ['active' => $activeRevision, 'changes' => self::changes($activeApps, $rows),
                'token' => hash('sha256', self::encode([$activeRevision, $rows])),
                'rollback' => $previous ? ['revision' => $previous['revision'], 'changes' => $undo] : null];
    }

    public function preview(): array {
        $key = $this->signingKey();
        try {
            [$active, $previous] = $this->publications($key);
            return self::previewFor($active, $previous, $this->candidateRows());
        } finally {
            sodium_memzero($key);
        }
    }

    public static function rebase(array $active, array $requested, array $pending = []): array {
        $old = array_column($active, null, 'id');
        $staging = array_column($pending, null, 'id');
        $next = array_column($requested, null, 'id');
        foreach ($old as $id => $row) {
            if (!isset($next[$id])) {
                $next[$id] = array_replace($row, ['status' => 'disabled']);
            }
        }
        foreach ($next as $id => $row) {
            if (isset($old[$id])) {
                $changed = self::editorialContent($old[$id]) !== self::editorialContent($row);
                $next[$id]['revision'] = max($row['revision'], $old[$id]['revision'] + (int)$changed,
                                             $changed ? ($staging[$id]['revision'] ?? 0) : 0);
            } elseif (isset($staging[$id])) {
                $next[$id]['revision'] = max($row['revision'], $staging[$id]['revision']);
            }
        }
        ksort($next);
        return array_values($next);
    }

    private function signRows(array $rows, string $key, string $actor, string $action): array {
        if (count($rows) > 1000) throw new \RuntimeException('Limite de 1.000 aplicativos por fonte excedido.');
        $this->db->exec('INSERT INTO publications(envelope) VALUES(NULL)');
        $revision = (int)$this->db->lastInsertId();
        $payload = self::encode(['schema'=>1,'source_id'=>$this->config['source_id'],'revision'=>$revision,
            'issued_at'=>gmdate('Y-m-d\TH:i:s\Z'),'expires_at'=>gmdate('Y-m-d\TH:i:s\Z',time()+7*86400), 'apps'=>$rows]);
        if (strlen($payload) > 2097152) throw new \RuntimeException('Catálogo maior que 2 MiB.');
        $public = sodium_crypto_sign_publickey_from_secretkey($key);
        $envelope = ['algorithm'=>'ed25519','key_id'=>hash('sha256',$public),'payload'=>base64_encode($payload),
            'signature'=>base64_encode(sodium_crypto_sign_detached($payload,$key))];
        $save = $this->db->prepare('UPDATE publications SET envelope=? WHERE revision=?');
        $save->execute([self::encode($envelope), $revision]);
        $this->audit($actor, $action, (string)$revision);
        return ['revision' => $revision, 'apps' => count($rows)];
    }

    private function publishTransaction(callable $operation, bool $withPrevious = true): array {
        $key = $this->signingKey();
        $locked = false;
        try {
            $locked = (int)$this->db->query("SELECT GET_LOCK('linuxbr_catalog_publish',5)")->fetchColumn() === 1;
            if (!$locked) throw new \RuntimeException('Há uma publicação em andamento. Tente novamente.', 409);
            $this->db->beginTransaction();
            [$active, $previous] = $this->publications($key, $withPrevious);
            $result = $operation($key, $active, $previous);
            $this->db->commit();
            return $result;
        } catch (\Throwable $error) {
            if ($this->db->inTransaction()) $this->db->rollBack();
            throw $error;
        } finally {
            sodium_memzero($key);
            if ($locked) $this->db->query("SELECT RELEASE_LOCK('linuxbr_catalog_publish')");
        }
    }

    public function publish(string $actor, string $token): array {
        return $this->publishTransaction(function ($key, $active, $previous) use ($actor, $token) {
            $rows = $this->candidateRows();
            $review = self::previewFor($active, $previous, $rows);
            if (!hash_equals($review['token'], $token)) {
                throw new \RuntimeException('O lote mudou. Atualize a prévia antes de publicar.', 409);
            }
            return $this->signRows(self::rebase($active['apps'] ?? [], $rows), $key, $actor, 'publish');
        }, false);
    }

    public function renew(): array {
        return $this->publishTransaction(function ($key, $active) {
            if (!$active) throw new \RuntimeException('Não há publicação assinada para renovar.', 409);
            return $this->signRows($active['apps'], $key, 'maintenance', 'renew');
        }, false);
    }

    public function restore(string $actor, int $activeRevision, int $target): array {
        return $this->publishTransaction(function ($key, $active, $previous) use ($actor, $activeRevision, $target) {
            if (!$active || !$previous || $active['revision'] !== $activeRevision || $previous['revision'] !== $target) {
                throw new \RuntimeException('A revisão disponível mudou. Atualize a prévia.', 409);
            }
            $rows = self::rebase($active['apps'], $previous['apps'], $this->rows());
            return $this->signRows($rows, $key, $actor, 'restore-' . $target);
        });
    }

    public function envelope(): array {
        $value=$this->db->query('SELECT envelope FROM publications WHERE envelope IS NOT NULL ORDER BY revision DESC LIMIT 1')->fetchColumn();
        if (!$value) throw new \RuntimeException('O catálogo ainda não foi publicado.',503);
        return json_decode($value,true,512,JSON_THROW_ON_ERROR);
    }
}
