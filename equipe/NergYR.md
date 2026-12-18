# Fiche individuelle — @NergYR

> Copiez ce fichier en `equipe/<votre-login>.md` (séquence 0) et complétez-le au fil de l'atelier.
> Cette fiche compte dans votre note individuelle : soyez précis et honnête.

## Rôle(s)

Worker (`worker/`)

## Ce que j'ai livré

| PR | Titre | Issue fermée |
|---|---|---|
| #4  | chore(team): add NergYR as Worker | Refs #1 |
| #15 | docs(docs): interface contract v1 (rédaction du contrat, remplace #14 fermée) | #6 |
| #18 | feat(worker): process jobs, FAILED and DLQ handling | #16 |
| #20 | feat(worker): multi-stage non-root Dockerfile with healthcheck | #17 |
| #23 | docs(docs): answer Worker questions in RENDU.md | #22 |

## Les reviews que j'ai faites

| PR relue | Ce que j'ai vérifié / proposé |
|---|---|
| #24 (API, @BluenessDev) | Test d'intégration local API + worker avec moto : upload de `tests/fixtures/sample.txt` → `202`, item `PENDING`, message SQS lu par `process()`, puis `DONE` avec les valeurs attendues par `tests/e2e.sh` (5 lignes, 57 mots, 328 octets, SHA-256) et `submitted_at` conservé ; labels `route` de `http_requests_total` sans explosion de cardinalité. Proposé : passer le job en `FAILED` si `send_message` échoue, `503` JSON sur `/status` si Floci tombe, réutiliser les clients boto3. |
| #15 (contrat) | Relecture de toutes les sections et validation de la partie Worker (format du message SQS, item `DONE`/`FAILED`, DLQ `maxReceiveCount=3`, métriques `:9100`) ; aide aux coéquipiers dont la case « Validé par » sautait à cause de merges mal résolus. |
| #10 (équipe, @BluenessDev) | Approbation de l'inscription API (ligne `EQUIPE.md`, placeholder `CODEOWNERS`, fiche) ; commentaire réduit à « Approved », à détailler davantage la prochaine fois. |

## Une difficulté rencontrée et comment je l'ai résolue

Dans #18, mon worker écrivait le résultat avec `put_item`, qui **remplace** tout l'item : le `submitted_at` écrit par l'API au moment du dépôt disparaissait, puisqu'il n'est pas dans le message SQS. Les tests unitaires ne le voyaient pas (ils partent d'une table vide). C'est la review de @BluenessDev qui l'a relevé. Plutôt que de relire l'item avant d'écrire (une requête de plus et un risque d'écraser une écriture concurrente), je suis passé à `update_item` avec `SET` sur les seuls champs du worker (`status`, `filename`, `processed_at`, stats ou `error`). Vérifié avec moto : un item `PENDING` garde son `submitted_at` une fois `DONE`.

## Ce que j'ai appris d'un autre rôle

Côté **Plateforme**, j'ai compris que la DLQ n'est pas gérée par le worker : c'est la `RedrivePolicy` de la queue (`maxReceiveCount=3`, posée par `init-aws.sh`) qui déplace un message après 3 réceptions sans `delete_message`. Le worker n'a qu'à remettre le message visible (`VisibilityTimeout=0`) ; mon code dépend donc de la bonne configuration de l'infra. Côté **API**, en relisant #24, j'ai vu pourquoi le label `route` utilise la règle Flask (`/status/<job_id>`) et pas l'URL : sinon chaque `job_id` créerait une nouvelle série Prometheus.

## Score `./scripts/check.sh <mon rôle>` en fin d'atelier

Mesuré le 18/12/2026 sur `main` (`4658d2d`, API #24 et #27 mergées), stack `docker compose` complète. `infra/init/init-aws.sh` n'étant pas encore livré, les ressources Floci ont été créées par un script d'init temporaire (non commité, mêmes ressources que le contrat) ; à remesurer avec l'init de la Plateforme.

```text
━━ Rôle Worker (worker/)
  ✅ Image localhost:5000/pipeline-worker:1.0.0 construite
  ✅ L'image tourne avec un utilisateur non-root (USER 10001)
  ✅ Dockerfile multi-stage (≥ 2 FROM)
  ✅ Image < 200 Mo (actuellement 173 Mo)
  ✅ HEALTHCHECK présent dans l'image
  ✅ Un message valide produit un item DONE avec les bonnes valeurs
  ✅ Un message invalide finit en FAILED ou en DLQ (sans planter le worker)
  ✅ Le worker est toujours en vie après le message invalide
  ✅ :9100/metrics expose jobs_processed_total
  ✅ Tests unitaires worker/ (pytest)

━━ Score
  worker  10 / 10
```

Vérifié en plus : `tests/e2e.sh` vert ; un message non-JSON part dans `jobs-dlq` après 3 réceptions (worker toujours `healthy`) ; `docker compose stop worker` en 4 s.
