# syntax=docker/dockerfile:1

# --- Stage 1 : dépendances dans un venv isolé ---------------------------------
FROM python:3.12.16-slim-trixie AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
# pip n'est plus utile une fois les dépendances installées : on le retire du venv
RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
 && /opt/venv/bin/pip uninstall --yes pip

# --- Stage 2 : image finale minimale, sans pip ni outils de build -------------
FROM python:3.12.16-slim-trixie
# Version affichée par /healthz (fixée au build : compose passe ${TAG})
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app.py .
# Utilisateur non-root d'UID fixe (le même que dans compose.yml / stack.yml)
USER 10001:10001
EXPOSE 8000
# Pas de curl dans l'image slim : on interroge /healthz avec Python (503 => unhealthy)
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
# --worker-tmp-dir /tmp : le système de fichiers sera en lecture seule (read_only + tmpfs /tmp)
# --no-control-socket : gunicorn 27 crée sinon $HOME/.gunicorn, or HOME=/ n'est pas
#   inscriptible pour l'UID 10001 (« Control server error: Permission denied ») ; inutile en conteneur
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "--worker-tmp-dir", "/tmp", "--no-control-socket", "--access-logfile", "-", "app:app"]
