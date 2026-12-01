# syntax=docker/dockerfile:1
# One image for every Safe Cell service; each compose service picks its own command.
# Build context is the repository root:  docker build -f software/Dockerfile .

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /w
COPY software/backend/requirements.lock .
RUN python -m venv /opt/venv && /opt/venv/bin/pip install -r requirements.lock

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /audit /data /spool && chown 10001:10001 /audit /data /spool
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY hardware/tools/gen_rulebook.py   hardware/tools/gen_rulebook.py
COPY contracts/*.csv                  contracts/
COPY software/mdp_client              software/mdp_client
COPY software/guard                   software/guard
COPY software/collector               software/collector
COPY software/audit_viewer            software/audit_viewer
COPY software/backend/*.py            software/backend/
COPY software/rules                   software/rules
COPY software/docker-entrypoint.sh    /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && chmod 0755 /usr/local/bin/docker-entrypoint.sh
LABEL org.opencontainers.image.source="https://github.com/joyce0101/safe_cell"
LABEL org.opencontainers.image.description="Safe Cell software stack (guard, collector, audit viewer, backends)"
LABEL org.opencontainers.image.licenses="MIT"

USER 10001:10001
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "/app/software/guard/server.py"]
