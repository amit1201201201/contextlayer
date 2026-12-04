# Helix Copilot — the reference Mode-2 consumer.
#
# ITS OWN IMAGE, deliberately, and a tiny one. The gateway, workers and sandbox
# all import core's `app` package, so they share core's image; this one does
# not import a single line of it. It speaks to the platform over HTTP with a
# grant, exactly as a customer's agent would — that is the entire point of it
# existing, per the module docstring.
#
# So it must NOT be built on core's image. Doing that would hand a consumer
# core's database driver, its migrations and its credentials-bearing settings,
# which is the precise coupling the unit was written to disprove. Four
# dependencies is the honest size of a Mode-2 client, and keeping it that size
# is the demonstration.
#
# NOT DEPLOYED BY DEFAULT. It is a reference and a demo, not a platform
# component — see deploy/ports.yaml. Build and run it when you want to show the
# consumer path end to end, or in dev.

FROM python:3.12-slim

# No compiler, no database client, no system packages: if this list ever needs
# to grow, the Mode-2 developer experience has regressed and that is worth
# noticing rather than papering over.
RUN pip install --no-cache-dir \
        "fastapi>=0.115" \
        "uvicorn[standard]>=0.30" \
        "httpx>=0.27" \
        "pydantic>=2.9"

WORKDIR /app

# Non-root. Nothing here writes to disk, so there is no volume and no chown
# beyond the source itself.
RUN useradd --create-home --uid 10001 copilot
COPY --chown=copilot:copilot service.py ./
USER copilot

# Every one of these is required at runtime and none has a safe default:
# HELIX_GATEWAY_URL now points at core (which serves `/gw/v1/*` itself), and a
# copilot with no grant can do nothing at all, which is correct.
ENV PORT=8104 \
    HELIX_GATEWAY_URL="" \
    HELIX_GRANT="" \
    HELIX_ORG=""

EXPOSE 8104

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,os,sys; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health').status==200 else 1)" || exit 1

CMD ["sh", "-c", "exec uvicorn service:api --host 0.0.0.0 --port ${PORT:-8104}"]
