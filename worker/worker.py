"""Worker du pipeline : consomme la queue SQS, analyse le fichier S3, écrit le résultat dans DynamoDB.

Contrat : voir docs/CONTRAT.md (source de vérité partagée avec l'API).
"""

import hashlib
import json
import logging
import os
import signal
import time
from datetime import UTC, datetime

import boto3
from botocore.config import Config
from prometheus_client import Counter, Histogram, start_http_server

BUCKET_NAME = os.environ.get("BUCKET_NAME", "uploads")
QUEUE_NAME = os.environ.get("QUEUE_NAME", "jobs")
TABLE_NAME = os.environ.get("TABLE_NAME", "results")
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9100"))
SECRETS_DIR = os.environ.get("SECRETS_DIR", "/run/secrets")

logging.basicConfig(level=logging.INFO, format="%(asctime)s worker %(levelname)s %(message)s")
log = logging.getLogger("worker")

JOBS_PROCESSED = Counter("jobs_processed", "Jobs traités avec succès (item DONE)")
JOBS_FAILED = Counter("jobs_failed", "Jobs en échec (FAILED définitif ou message renvoyé pour retry/DLQ)")
PROCESSING_SECONDS = Histogram(
    "job_processing_seconds",
    "Durée de traitement d'un message (téléchargement S3 + calcul + écriture DynamoDB)",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


class PermanentError(Exception):
    """Erreur définitive (fichier absent...) : inutile de réessayer le message."""


running = True


def stop(signum, _frame):
    """SIGTERM (docker stop, rolling update) : on finit le message en cours puis on sort."""
    global running
    log.info("signal %s reçu, arrêt après le message en cours", signum)
    running = False


def read_secret(name, env_var):
    """Lit un Docker secret (/run/secrets/<name>), sinon la variable d'environnement."""
    try:
        with open(os.path.join(SECRETS_DIR, name), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return os.environ.get(env_var)


def aws(service, kind="client"):
    """Crée un client (ou une ressource) boto3 pointant vers Floci."""
    factory = boto3.client if kind == "client" else boto3.resource
    return factory(
        service,
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL"),
        region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        aws_access_key_id=read_secret("aws_access_key_id", "AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=read_secret("aws_secret_access_key", "AWS_SECRET_ACCESS_KEY"),
        config=Config(connect_timeout=2, read_timeout=15, retries={"max_attempts": 2}),
    )


def compute_stats(data):
    """Calcule les statistiques du contrat pour le contenu `data` (bytes)."""
    text = data.decode("utf-8", errors="replace")
    return {
        "lines": len(text.splitlines()),
        "words": len(text.split()),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def now_iso():
    return datetime.now(UTC).isoformat()


def save_item(table, job_id, **fields):
    """Met à jour l'item du job sans écraser les attributs écrits par l'API (submitted_at...)."""
    names = {f"#a{i}": k for i, k in enumerate(fields)}
    values = {f":v{i}": v for i, v in enumerate(fields.values())}
    table.update_item(
        Key={"job_id": job_id},
        UpdateExpression="SET " + ", ".join(f"#a{i} = :v{i}" for i in range(len(fields))),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def process(body, s3, table):
    """Traite un message SQS. Lève PermanentError si le job ne pourra jamais réussir."""
    job = json.loads(body)  # JSON invalide => exception => retry puis DLQ
    job_id, bucket, key = job["job_id"], job.get("bucket", BUCKET_NAME), job["key"]
    try:
        data = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except s3.exceptions.NoSuchKey as exc:
        raise PermanentError(f"fichier introuvable : s3://{bucket}/{key}") from exc
    item = {
        "status": "DONE",
        "filename": key.split("/", 1)[-1],
        "processed_at": now_iso(),
        **compute_stats(data),
    }
    save_item(table, job_id, **item)
    return {"job_id": job_id, **item}


def handle(message, sqs, queue_url, s3, table):
    """Traite un message et décide de son sort : supprimé, FAILED, ou retenté (→ DLQ)."""
    receipt = message["ReceiptHandle"]
    body = message.get("Body", "")
    try:
        with PROCESSING_SECONDS.time():
            item = process(body, s3, table)
        sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt)
        JOBS_PROCESSED.inc()
        log.info("job %s DONE (%d octets)", item["job_id"], item["bytes"])
    except PermanentError as exc:
        JOBS_FAILED.inc()
        log.warning("job en échec définitif : %s", exc)
        try:
            job = json.loads(body)
            save_item(
                table,
                job["job_id"],
                status="FAILED",
                filename=job["key"].split("/", 1)[-1],
                error=str(exc),
                processed_at=now_iso(),
            )
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt)
        except Exception:  # noqa: BLE001
            log.exception("impossible d'écrire FAILED, le message sera retenté")
            release(sqs, queue_url, receipt)
    except Exception as exc:  # noqa: BLE001 — le worker ne doit jamais planter
        JOBS_FAILED.inc()
        log.warning("message non traité (%s: %s), retry puis DLQ", type(exc).__name__, exc)
        release(sqs, queue_url, receipt)


def release(sqs, queue_url, receipt):
    """Rend le message visible tout de suite : SQS le relivre, puis la redrive policy l'envoie en DLQ."""
    try:
        sqs.change_message_visibility(QueueUrl=queue_url, ReceiptHandle=receipt, VisibilityTimeout=0)
    except Exception:  # noqa: BLE001
        log.exception("change_message_visibility impossible, le message reviendra après son timeout")


def get_queue_url(sqs):
    """Attend que la queue existe (l'init infra peut être en retard au démarrage)."""
    while running:
        try:
            return sqs.get_queue_url(QueueName=QUEUE_NAME)["QueueUrl"]
        except Exception as exc:  # noqa: BLE001
            log.warning("queue %s indisponible (%s), nouvel essai dans 2 s", QUEUE_NAME, exc)
            time.sleep(2)
    return None


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    start_http_server(METRICS_PORT)
    sqs, s3 = aws("sqs"), aws("s3")
    table = aws("dynamodb", "resource").Table(TABLE_NAME)
    queue_url = get_queue_url(sqs)
    log.info("en écoute sur %s, métriques sur :%d", queue_url, METRICS_PORT)
    while running:
        try:
            resp = sqs.receive_message(QueueUrl=queue_url, WaitTimeSeconds=10, MaxNumberOfMessages=5)
        except Exception as exc:  # noqa: BLE001 — Floci indisponible : on attend et on réessaie
            log.warning("receive_message impossible (%s), nouvel essai dans 2 s", exc)
            time.sleep(2)
            continue
        for message in resp.get("Messages", []):
            handle(message, sqs, queue_url, s3, table)
    log.info("arrêt propre")


if __name__ == "__main__":
    main()
