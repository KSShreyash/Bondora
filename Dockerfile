# Reproducible image: base pinned by multi-arch digest, every Python dependency pinned
# exactly (transitively) in requirements.lock and installed with --no-deps so nothing
# unpinned can be resolved at build time.
FROM python:3.11.9-slim-bookworm@sha256:8fb099199b9f2d70342674bd9dbccd3ed03a258f26bbd1d556822c6dfc60c317

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    HYPOTHESIS_PROFILE=ci

WORKDIR /app
COPY requirements.lock .
RUN pip install --no-deps -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
COPY tests ./tests
COPY data ./data
COPY scripts/entrypoint.sh /usr/local/bin/entrypoint.sh

RUN useradd --create-home bondora && mkdir -p /app/out && chown -R bondora /app
USER bondora

EXPOSE 8000
ENTRYPOINT ["sh", "/usr/local/bin/entrypoint.sh"]
CMD ["demo"]
