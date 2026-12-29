# syntax=docker/dockerfile:1
# harness-web: the AI Harness UI as a Docker container (see README.md).
#
# Base is pinned by digest: python:3.12-slim-trixie (Debian 13), digest captured 2026-12-29 from
# Docker Hub. Re-pin with:  docker buildx imagetools inspect python:3.12-slim-trixie
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

ARG DEBIAN_FRONTEND=noninteractive
# Node powers codemode.py's execute_code sandbox (`node --permission` blocks files, child processes
# and — since Node 25 — network access; older distro Node packages do not block the network).
ARG NODE_VERSION=v26.15.1
ARG NODE_SHA256_arm64=47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420
ARG NODE_SHA256_amd64=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
ARG UV_VERSION=0.14.0

RUN apt-get update && apt-get install -y --no-install-recommends \
        chromium \
        openssh-client \
        rsync \
        tini \
        ca-certificates \
        curl \
        xz-utils \
        fonts-dejavu-core \
        fonts-liberation \
        fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*

# Node.js, verified against the pinned sha256 for the build architecture.
RUN set -eux; \
    case "$(dpkg --print-architecture)" in \
        arm64) arch=arm64; sha="${NODE_SHA256_arm64}" ;; \
        amd64) arch=x64;   sha="${NODE_SHA256_amd64}" ;; \
        *) echo "unsupported architecture: $(dpkg --print-architecture)" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/node.tar.xz "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-${arch}.tar.xz"; \
    echo "${sha}  /tmp/node.tar.xz" | sha256sum -c -; \
    tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1; \
    rm -f /tmp/node.tar.xz; \
    node --version; \
    node --permission -e "fetch('http://example.com/').then(() => process.exit(1), e => process.exit(e.cause && e.cause.code === 'ERR_ACCESS_DENIED' ? 0 : 1))" \
        && echo "node --permission blocks the network (ERR_ACCESS_DENIED)"

# uv runs skill scripts' declared dependencies (skills.py picks it when present).
RUN pip install --no-cache-dir "uv==${UV_VERSION}"

# Non-root runtime user. /data and /workspace exist in the image so a named volume inherits this
# ownership; bind mounts need a one-time chown (see README).
RUN groupadd --gid 10001 harness \
    && useradd --uid 10001 --gid harness --home-dir /data/home --no-create-home harness \
    && mkdir -p /data /workspace /skills \
    && chown harness:harness /data /workspace

ENV HOME=/data/home \
    HARNESS_PORT=8765 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY entrypoint.sh /entrypoint.sh
COPY app /app
RUN chmod 755 /entrypoint.sh

EXPOSE 8765
USER harness
WORKDIR /app

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=4 \
    CMD python3 -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4); sys.exit(0 if r.status==200 else 1)"

# tini reaps the Chromium helper processes the page reader spawns.
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["python3", "server.py"]
