"""API HTTP du pipeline : reçoit des fichiers, les dépose dans S3 et publie un job dans SQS.

Contrat : voir docs/CONTRAT.md (source de vérité partagée avec le worker).
"""

import json
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import boto3
from botocore.config import Config
from flask import Flask, Response, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from werkzeug.utils import secure_filename

APP_VERSION = os.environ.get("APP_VERSION", "dev")
BUCKET_NAME = os.environ.get("BUCKET_NAME", "uploads")
QUEUE_NAME = os.environ.get("QUEUE_NAME", "jobs")
TABLE_NAME = os.environ.get("TABLE_NAME", "results")
SECRETS_DIR = os.environ.get("SECRETS_DIR", "/run/secrets")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 Mo max par fichier

# --- Métriques Prometheus -----------------------------------------------------
UPLOADS = Counter("uploads_total", "Nombre de fichiers déposés avec succès")
HTTP_REQUESTS = Counter("http_requests_total", "Requêtes HTTP traitées", ["route", "code"])
UPLOAD_BYTES = Histogram(
    "upload_bytes",
    "Taille des fichiers déposés (octets)",
    buckets=(100, 1_000, 10_000, 100_000, 1_000_000, 10_000_000),
)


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
        config=Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 2}),
    )


def to_json(item):
    """DynamoDB renvoie les nombres en Decimal : on les convertit en int."""
    return {k: int(v) if isinstance(v, Decimal) else v for k, v in item.items()}


@app.after_request
def count_request(response):
    route = request.url_rule.rule if request.url_rule else "unknown"
    HTTP_REQUESTS.labels(route=route, code=str(response.status_code)).inc()
    return response


@app.get("/healthz")
def healthz():
    try:
        aws("s3").head_bucket(Bucket=BUCKET_NAME)
    except Exception as exc:  # Floci injoignable, bucket absent, identifiants refusés...
        app.logger.warning("healthz : bucket %s injoignable : %s", BUCKET_NAME, exc)
        return jsonify(status="error"), 503
    return jsonify(status="ok", version=APP_VERSION), 200


def mark_failed(item, error):
    """Passe un job en FAILED (au mieux : si DynamoDB est aussi en panne, on se contente du log)."""
    failed = {**item, "status": "FAILED", "error": error, "processed_at": datetime.now(UTC).isoformat()}
    try:
        aws("dynamodb", "resource").Table(TABLE_NAME).put_item(Item=failed)
    except Exception as exc:
        app.logger.error("job %s : impossible de le passer en FAILED : %s", item["job_id"], exc)


@app.post("/upload")
def upload():
    file = request.files.get("file")
    if file is None or not file.filename:
        return jsonify(error="champ multipart 'file' manquant"), 400
    data = file.read()
    job_id = str(uuid.uuid4())
    filename = secure_filename(file.filename) or "fichier"
    key = f"{job_id}/{filename}"
    now = datetime.now(UTC).isoformat()

    pending = None  # renseigné une fois l'item PENDING écrit
    try:
        # Ordre imposé par docs/CONTRAT.md : S3 -> DynamoDB PENDING -> SQS.
        aws("s3").put_object(Bucket=BUCKET_NAME, Key=key, Body=data)
        item = {"job_id": job_id, "status": "PENDING", "filename": filename, "submitted_at": now}
        aws("dynamodb", "resource").Table(TABLE_NAME).put_item(Item=item)
        pending = item
        sqs = aws("sqs")
        queue_url = sqs.get_queue_url(QueueName=QUEUE_NAME)["QueueUrl"]
        message = {"job_id": job_id, "bucket": BUCKET_NAME, "key": key, "submitted_at": now}
        sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(message))
    except Exception as exc:
        app.logger.error("upload %s échoué : %s", job_id, exc)
        if pending is not None:
            # L'item PENDING existe mais aucun message ne le fera avancer : on le clôt en FAILED.
            mark_failed(pending, f"publication SQS impossible : {exc}")
        return jsonify(error="échec de l'enregistrement du fichier"), 500

    UPLOADS.inc()
    UPLOAD_BYTES.observe(len(data))
    return jsonify(job_id=job_id), 202


@app.get("/status/<job_id>")
def status(job_id):
    try:
        item = aws("dynamodb", "resource").Table(TABLE_NAME).get_item(Key={"job_id": job_id}).get("Item")
    except Exception as exc:
        app.logger.error("status %s : DynamoDB injoignable : %s", job_id, exc)
        return jsonify(error="stockage indisponible"), 503
    if item is None:
        return jsonify(error="job inconnu"), 404
    return jsonify(to_json(item)), 200


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)
