FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS dependencies

WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" \
    PLAYWRIGHT_BROWSERS_PATH=/opt/chromium \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv sync --frozen --no-dev --no-install-project --no-cache --python /usr/local/bin/python
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 libgomp1 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 rescue \
    && useradd --uid 10001 --gid rescue --create-home rescue \
    && install -d -o rescue -g rescue /data

FROM dependencies AS hosted
COPY LICENSE ./
COPY rescue/*.py ./rescue/
COPY rescue/static/campus-model.webp rescue/static/console.css rescue/static/console.js ./rescue/static/
COPY site/index.html site/launch.html site/near-miss.html site/site.css ./site/
COPY traces/near-miss-route-replay.json traces/route-language-regressions.json ./traces/
COPY demo/console.png demo/room-rescue.mp4 ./demo/
COPY tools/build_site.py ./tools/
RUN python -m tools.build_site

ENV PORT=8080 \
    ROOM_RESCUE_BIND=127.0.0.1 \
    ROOM_RESCUE_DATABASE=/data/room-rescue.sqlite \
    ROOM_RESCUE_MODEL=local \
    ROOM_RESCUE_MODEL_DIR=/opt/room-rescue-model \
    ROOM_RESCUE_SITE_DIR=/app/dist/site
USER 10001:10001
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD ["python", "-c", "import os, urllib.request as u; from rescue.hosted import public_origin; port=os.environ['PORT']; origin=public_origin(os.environ['ROOM_RESCUE_PUBLIC_ORIGIN'],os.environ['ROOM_RESCUE_BIND'],int(port)); req=u.Request('http://127.0.0.1:'+port+'/healthz',headers={'Host':origin.split('://',1)[1]}); u.build_opener(u.ProxyHandler({})).open(req,timeout=3).close()"]
CMD ["python", "-m", "rescue.hosted"]
