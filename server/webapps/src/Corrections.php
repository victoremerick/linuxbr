<?php
declare(strict_types=1);
namespace LinuxBR;

final class Corrections {
    public function __construct(private readonly Catalog $catalog) {}

    private static function text(mixed $value, int $maximum): string {
        if (!is_string($value) || strlen($value) > $maximum || trim($value) === ''
            || preg_match('/[\x00-\x1f\x7f]/', $value)) {
            throw new \InvalidArgumentException('Preencha os campos de correção com texto válido.');
        }
        return trim($value);
    }

    public static function document(array $input): array {
        $kind = $input['kind'] ?? '';
        $field = $input['field'] ?? '';
        if (!in_array($kind, ['linux','windows','web'], true) || !in_array($field, ['name','license','link'], true)) {
            throw new \InvalidArgumentException('Tipo de ficha ou campo inválido.');
        }
        $app = self::text($input['app'] ?? null, 240);
        if (!preg_match('/\A[A-Za-z0-9][A-Za-z0-9._:+@{}\/~-]{0,239}\z/', $app)) {
            throw new \InvalidArgumentException('Identificador de ficha inválido.');
        }
        return ['type' => 'correction', 'kind' => $kind, 'app' => $app,
                'name' => self::text($input['name'] ?? null, 240),
                'reference' => Catalog::url($input['reference'] ?? null), 'field' => $field,
                'proposed' => $field === 'link' ? Catalog::url($input['proposed'] ?? null)
                                                : self::text($input['proposed'] ?? null, 240),
                'evidence' => Catalog::url($input['evidence'] ?? null),
                'reason' => self::text($input['reason'] ?? null, 1000), 'history' => []];
    }

    public function submit(array $input): array {
        $record = self::document($input);
        $insert = $this->catalog->db->prepare('INSERT INTO submissions(document) VALUES(?)');
        $insert->execute([Catalog::encode($record)]);
        return ['message' => 'Correção enviada para análise.', 'id' => (int)$this->catalog->db->lastInsertId(),
                'state' => 'pending'];
    }

    public function review(int $id, string $state, mixed $reason, string $actor): array {
        if ($id < 1 || !in_array($state, ['accepted','rejected'], true)) {
            throw new \InvalidArgumentException('Decisão inválida.');
        }
        $note = self::text($reason, 1000);
        $db = $this->catalog->db;
        $db->beginTransaction();
        try {
            $read = $db->prepare('SELECT state,document FROM submissions WHERE id=? FOR UPDATE');
            $read->execute([$id]);
            $record = $read->fetch();
            $document = $record ? json_decode($record['document'], true, 512, JSON_THROW_ON_ERROR) : [];
            if (!$record || ($document['type'] ?? '') !== 'correction' || $record['state'] !== 'pending') {
                throw new \RuntimeException('A correção já foi revisada ou não está disponível.', 409);
            }
            $document['history'][] = ['state' => $state, 'reason' => $note, 'actor' => $actor,
                                     'at' => gmdate(DATE_ATOM)];
            $save = $db->prepare('UPDATE submissions SET state=?,document=? WHERE id=?');
            $save->execute([$state, Catalog::encode($document), $id]);
            $this->catalog->audit($actor, 'correction-' . $state, (string)$id);
            $db->commit();
            return ['id' => $id, 'state' => $state, 'history' => $document['history']];
        } catch (\Throwable $error) {
            $db->rollBack();
            throw $error;
        }
    }
}
