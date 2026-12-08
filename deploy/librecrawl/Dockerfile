# LibreCrawl for the Site Audit, from its upstream repo at the commit it was tested with.
# Its own Dockerfile installs every Playwright browser (~1 GB) for JavaScript rendering,
# which the Site Audit leaves off (enableJavaScript = false), so this image skips them.
FROM python:3.11-slim-bookworm

ARG LIBRECRAWL_REPO=https://github.com/PhialsBasement/LibreCrawl.git
ARG LIBRECRAWL_COMMIT=f9d3305

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Hash-locked resolution of LibreCrawl's requirements at this commit, wheels only.
COPY requirements.txt /tmp/requirements.lock
WORKDIR /app
RUN git clone "${LIBRECRAWL_REPO}" . \
 && git checkout "${LIBRECRAWL_COMMIT}" \
 && rm -rf .git \
 && pip install --no-cache-dir --require-hashes --only-binary :all: -r /tmp/requirements.lock \
 && useradd --create-home --uid 10002 librecrawl \
 && mkdir -p /app/data && chown -R librecrawl /app/data

USER librecrawl
ENV PYTHONUNBUFFERED=1
EXPOSE 5000
# Local mode: no login. Safe only because the container has no host port (see compose).
CMD ["python", "main.py", "--local"]
