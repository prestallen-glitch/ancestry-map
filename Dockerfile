# Ancestry Map - hosted multi-user website
#   docker build -t ancestry-map .
#   docker run -p 8000:8000 -e PUBLIC_BASE_URL=http://localhost:8000 ancestry-map
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOSTED_MODE=true \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

# Pure standard library: nothing to pip install.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app
COPY --chown=app:app . /app
# /privacy and /terms are rendered from these Markdown drafts at request time: fail the build if they're missing.
RUN test -f /app/docs/ops/privacy-policy-draft.md && test -f /app/docs/ops/terms-of-service-draft.md
# data/ must be writable: shared public place-name geocode cache + the sample map.
RUN mkdir -p /app/data /app/web/data && chown -R app:app /app/data /app/web/data

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python3 -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8000'), timeout=4)" || exit 1

CMD ["python3", "scripts/serve_map.py"]
