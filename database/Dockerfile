# Postgres 16 with pgvector (embeddings) and PostGIS (geo).
# pgvector's image is the official postgres image (Debian bookworm, PGDG apt
# repo configured), so PostGIS comes from the same repo as the server.
FROM pgvector/pgvector:pg16
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16-postgis-3 \
 && rm -rf /var/lib/apt/lists/*
