FROM python:3.12-slim

WORKDIR /app

# Dependencies first for layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code and the baked-in sample dataset (used when no source is overridden).
COPY server.py .
COPY data/ /data/

# streamable-http transport listens here; override with PORT if needed.
EXPOSE 8000

# Defaults: HTTP transport, read-only, baked-in sample data at /data.
# Override TTL_S3_URI / TTL_DIR / ALLOW_UPDATE / MCP_TRANSPORT at run time.
ENV TTL_DIR=/data \
    MCP_TRANSPORT=http \
    ALLOW_UPDATE=false \
    HOST=0.0.0.0 \
    PORT=8000

CMD ["python", "server.py"]
