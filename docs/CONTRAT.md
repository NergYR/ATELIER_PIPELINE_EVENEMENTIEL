
# 📜 Contrat d'interface — v1

> Source de vérité partagée par l'API, le worker, la plateforme et la CI.
> À remplir **ensemble** en séquence 0, puis à valider dans l'issue « Contrat d'interface v1 »
> (template `📜 Contrat d'interface`). Toute modification ultérieure passe par une PR relue
> par les rôles concernés.
>

> Validé par : API ☑ · Worker ☑ · Plateforme ☑ · CI & Ops ☑

## Ressources AWS (Floci)

| Élément | Valeur |
|---|---|
| Endpoint (dans le réseau Docker) | `http://floci:4566` (réseau `back` uniquement) |
| Région | `us-east-1` |
| Bucket S3 | `uploads` |
| Queue SQS | `jobs` (queue standard) |
| Dead-letter queue | `jobs-dlq`, `maxReceiveCount=3` (`RedrivePolicy` posée sur `jobs`) |
| Table DynamoDB | `results`, clé de partition `job_id` (type `S`), `PAY_PER_REQUEST`, pas de clé de tri |
| Clé S3 d'un fichier | `<job_id>/<filename>` (`filename` passé par `secure_filename`, `fichier` si vide) |

Les ressources sont créées par `infra/init/init-aws.sh` (service `init`), de façon **idempotente**.
L'API et le worker ne créent **aucune** ressource : ils attendent qu'elles existent.

## Message SQS (JSON, publié par l'API)

Publié **après** l'écriture S3 et l'item `PENDING`. Corps du message = JSON UTF-8 :

```json
{
  "job_id": "3f2c9a1e-8b7d-4c1a-9e5f-2a6b7c8d9e0f",
  "bucket": "uploads",
  "key": "3f2c9a1e-8b7d-4c1a-9e5f-2a6b7c8d9e0f/rapport.txt"
}
```

| Champ | Type | Obligatoire | Remarque |
|---|---|---|---|
| `job_id` | string (UUID v4) | oui | identique à la clé DynamoDB |
| `bucket` | string | oui | toujours `uploads` en v1 |
| `key` | string | oui | clé S3 de l'objet (`<job_id>/<filename>`) |

Le worker déduit `filename` de la partie de `key` après le premier `/`. Champs inconnus : ignorés.
(Bonus traces : le contexte OpenTelemetry passe en *message attribute* `traceparent`, pas dans le corps.)

## Item DynamoDB (`results`)

| Attribut | Type | Écrit par | Remarque |
|---|---|---|---|
| `job_id` | S | API | clé de partition (UUID v4) |
| `status` | S | API puis worker | valeurs possibles : `PENDING` (API), `DONE` ou `FAILED` (worker) |
| `filename` | S | API (réécrit par le worker) | nom du fichier après `secure_filename` |
| `submitted_at` | S | API | date ISO 8601 UTC (`datetime.now(UTC).isoformat()`) |
| `lines` | N | worker | nombre de lignes (`str.splitlines`) — `DONE` seulement |
| `words` | N | worker | nombre de mots (`str.split`) — `DONE` seulement |
| `bytes` | N | worker | taille en octets — `DONE` seulement |
| `sha256` | S | worker | empreinte SHA-256 hexadécimale (64 caractères minuscules) — `DONE` seulement |
| `processed_at` | S | worker | date ISO 8601 UTC de fin de traitement (`DONE` et `FAILED`) |
| `error` | S | worker | cause lisible de l'échec — `FAILED` seulement (ex. « fichier introuvable : … ») |

Le texte est décodé en UTF-8 avec `errors="replace"` : un fichier binaire ne fait jamais planter le worker.
Le worker écrit l'item **complet** (`put_item`), en conservant `submitted_at` s'il est connu.

## API HTTP (port 8000)

| Route | Requête | Réponses |
|---|---|---|
| `POST /upload` | `multipart/form-data`, champ `file` (10 Mo max) | `202 {"job_id": "<uuid>"}` · `400 {"error": "..."}` si `file` absent · `413` si trop gros · `500 {"error": "..."}` si S3/DynamoDB/SQS échoue |
| `GET /status/<job_id>` | — | `200` avec l'item DynamoDB complet en JSON (nombres en entiers) · `404 {"error": "job inconnu"}` |
| `GET /healthz` | — | `200 {"status": "ok", "version": "<APP_VERSION>"}` si le bucket est joignable (`head_bucket`) · `503 {"status": "error"}` sinon |
| `GET /metrics` | — | `200`, format texte Prometheus |

Ordre imposé dans `POST /upload` : ① `put_object` S3 → ② `put_item` `PENDING` → ③ `send_message` SQS → `202`.

## Gestion des erreurs du worker

| Cas | Décision |
|---|---|
| Succès | item `DONE` (stats + `processed_at`), `delete_message`, `jobs_processed_total` +1 |
| Fichier S3 absent (`NoSuchKey`) | erreur **définitive** : item `FAILED` avec `error`, `delete_message`, `jobs_failed_total` +1 (pas de retry) |
| Message illisible (JSON invalide, champ manquant) | erreur **temporaire** : `change_message_visibility(VisibilityTimeout=0)`, `jobs_failed_total` +1 ; après 3 réceptions SQS l'envoie dans `jobs-dlq` |
| Floci indisponible / autre exception | même traitement que « message illisible » (retry puis DLQ) |

Règles : le worker ne **plante jamais** à cause d'un message ; long polling `WaitTimeSeconds=10`,
`MaxNumberOfMessages=5` ; sur `SIGTERM` il finit le message en cours puis sort (< 15 s).

## Métriques Prometheus

| Service | Port | Métriques |
|---|---|---|
| API | `8000` (`/metrics`) | `uploads_total` (Counter) · `http_requests_total{route, code}` (Counter) · `upload_bytes` (Histogram, buckets de 100 o à 10 Mo) |
| Worker | `9100` (`/metrics`) | `jobs_processed_total` (Counter) · `jobs_failed_total` (Counter) · `job_processing_seconds` (Histogram) |

Jobs Prometheus : `api` (`api:8000`) et `worker` (`worker:9100`) ; en Swarm, `tasks.api` / `tasks.worker`.

## Configuration commune

| Variable | Défaut |
|---|---|
| `AWS_ENDPOINT_URL` | `http://floci:4566` |
| `AWS_DEFAULT_REGION` | `us-east-1` |
| `BUCKET_NAME` | `uploads` |
| `QUEUE_NAME` | `jobs` (la DLQ est `${QUEUE_NAME}-dlq`) |
| `TABLE_NAME` | `results` |
| `SECRETS_DIR` | `/run/secrets` |
| `APP_VERSION` (API) | `dev` (fixé au build par `ARG APP_VERSION`) |
| `METRICS_PORT` (worker) | `9100` |

**Secrets** : Docker secrets `aws_access_key_id` et `aws_secret_access_key`, lus dans
`/run/secrets/<nom>` par l'API, le worker et l'init. S'ils sont absents (mode `docker compose`),
repli sur les variables `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` (valeur `test` pour Floci).
Aucun identifiant n'est écrit dans le code, une image ou un log.
