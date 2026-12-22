# Site Audit service: CodoSEO, SiteOne, Unlighthouse (Lighthouse), GEO Optimizer and Prompt Rank
# in one Linux image. LibreCrawl runs as its own container (see deploy/docker-compose.local.yml).
#
# Internal only: the signalor.ai backend calls it on :8040 with SITE_AUDIT_TOKEN.

FROM node:22-bookworm-slim AS node

# Debian 13 (trixie): the CodoSEO and SiteOne Linux builds need glibc 2.39+ (bookworm has 2.36).
FROM python:3.12-slim-trixie

ARG CODOSEO_VERSION=0.0.1
# Published by the CodoSEO release (codoseo-...-linux-gnu.tar.gz.sha256).
ARG CODOSEO_SHA256=dc5448df3d8e37e27841dbd1686531ba75eba35da2329466494fbcdd99cef0d1
ARG SITEONE_VERSION=2.5.1
# SiteOne publishes no checksum file; pinned from the v2.5.1 release archive.
ARG SITEONE_SHA256=09278d958d4a087fa46093805cd33b085b96618001dd31d45c448ad724c9024e
ARG UNLIGHTHOUSE_VERSION=0.20.0

ENV PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PUPPETEER_SKIP_DOWNLOAD=true \
    CHROME_PATH=/usr/bin/chromium \
    CODOSEO_BIN=/usr/local/bin/codoseo \
    SITEONE_BIN=/usr/local/bin/siteone-crawler \
    UNLIGHTHOUSE_BIN=/usr/local/bin/unlighthouse-ci \
    GEO_BIN=/usr/local/bin/geo \
    SITE_AUDIT_HOST=0.0.0.0 \
    SITE_AUDIT_PORT=8040 \
    SITE_AUDIT_RUNS_DIR=/data/runs \
    PROMPT_RANK_URL=http://127.0.0.1:8020

# Chromium for Lighthouse, fonts so pages render like a real browser, curl for downloads.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates chromium curl fonts-liberation fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/*

# Node (for Unlighthouse), copied from the official image.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && npm install -g --omit=dev --ignore-scripts "unlighthouse@${UNLIGHTHOUSE_VERSION}" \
 && npm cache clean --force

# CodoSEO and SiteOne: official Linux release binaries, checksum-verified.
RUN set -eux; cd /tmp; \
    curl --proto "=https" --tlsv1.2 -fsSLo codoseo.tgz "https://github.com/SafrowLabs/CodoSEO/releases/download/v${CODOSEO_VERSION}/codoseo-v${CODOSEO_VERSION}-x86_64-unknown-linux-gnu.tar.gz"; \
    echo "${CODOSEO_SHA256}  codoseo.tgz" | sha256sum -c -; \
    tar xzf codoseo.tgz -C /usr/local/bin codoseo; \
    curl --proto "=https" --tlsv1.2 -fsSLo siteone.tgz "https://github.com/janreges/siteone-crawler/releases/download/v${SITEONE_VERSION}/siteone-crawler-v${SITEONE_VERSION}-linux-x64.tar.gz"; \
    echo "${SITEONE_SHA256}  siteone.tgz" | sha256sum -c -; \
    tar xzf siteone.tgz; mv siteone-crawler/siteone-crawler /usr/local/bin/; \
    rm -rf /tmp/*; chmod +x /usr/local/bin/codoseo /usr/local/bin/siteone-crawler

WORKDIR /app
# Hash-locked (requirements.in -> requirements.txt) and wheels only: no setup scripts run.
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements.txt

# Only the files the service runs; nothing else from the build context.
COPY app.py engines.py overview.py prompt_rank.py renderer.py codoseo_checks.json unlighthouse.config.js entrypoint.sh ./
RUN chmod +x entrypoint.sh \
 && useradd --create-home --uid 10001 audit \
 && mkdir -p /data/runs && chown -R audit /data
USER audit

EXPOSE 8040
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD curl -fsS http://127.0.0.1:8040/health || exit 1
CMD ["/app/entrypoint.sh"]
