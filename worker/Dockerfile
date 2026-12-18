# syntax=docker/dockerfile:1

# --- Stage 1 : dépendances dans un venv isolé ---------------------------------
FROM python:3.12.16-slim-trixie AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
# pip n'est plus utile une fois les dépendances installées : on le retire du venv (-13 Mo)
RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
 && /opt/venv/bin/pip uninstall --yes pip

# --- Stage 2 : image finale minimale, sans pip ni outils de build -------------
FROM python:3.12.16-slim-trixie
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY worker.py .
# Utilisateur non-root d'UID fixe (le même que dans compose.yml / stack.yml)
USER 10001:10001
EXPOSE 9100
# Pas de curl dans l'image slim : on interroge le serveur de métriques avec Python
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9100/metrics', timeout=2)"]
CMD ["python", "worker.py"]
