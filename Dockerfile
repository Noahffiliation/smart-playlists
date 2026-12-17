FROM cgr.dev/chainguard/wolfi-base@sha256:349d1adbd25aa286f696c7b98fecf82e61949dffb6bc10f408958125ef678464 AS builder

RUN apk add --no-cache python-3.15-base uv && \
    mkdir -p /rootfs/tmp /rootfs/home/appuser /rootfs/app/logs && \
    apk add --no-cache --initdb --no-scripts \
      --root=/rootfs \
      --keys-dir=/etc/apk/keys \
      --repositories-file=/etc/apk/repositories \
      wolfi-baselayout \
      ca-certificates-bundle \
      python-3.15-base && \
    printf 'root:x:0:0:root:/root:/sbin/nologin\nappuser:x:1000:1000:appuser:/home/appuser:/sbin/nologin\n' > /rootfs/etc/passwd && \
    printf 'root:x:0:\nappuser:x:1000:\n' > /rootfs/etc/group && \
    chown -R 1000:1000 /rootfs/home/appuser /rootfs/app/logs && \
    chmod 1777 /rootfs/tmp && \
    rm -rf /rootfs/etc/shadow /rootfs/etc/apk /rootfs/var/cache/apk

WORKDIR /app
COPY pyproject.toml uv.lock ./
ENV UV_PYTHON=/usr/bin/python3.15 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy
RUN uv sync --locked --no-build --no-dev --no-install-project

FROM scratch

COPY --from=builder /rootfs /
COPY --from=builder /app/.venv /app/.venv

WORKDIR /app
COPY smart_playlists.py new_releases.py artist_aliases.json track_aliases.json ./
COPY utils ./utils

ENV HOME=/home/appuser \
    PATH="/app/.venv/bin:/usr/bin" \
    PYTHONUNBUFFERED=1

USER appuser

CMD ["python", "smart_playlists.py"]
