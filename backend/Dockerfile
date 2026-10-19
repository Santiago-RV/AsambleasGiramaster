# Imagen unificada para GIRAMASTER (Backend + Celery)
FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Sin toolchain de compilacion: PyMySQL/aiomysql son Python puro y el resto de
# dependencias resuelve con wheels manylinux. --only-binary falla ruidosamente
# si alguna vez entra un paquete que pretenda compilar.
COPY requirements.txt .

RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt

COPY . .

RUN mkdir -p /app/logs && chmod 755 /app/logs

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]
