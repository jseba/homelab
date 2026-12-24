# syntax=docker/dockerfile:1
# Digest-pinned official Nautobot 3.3.0 (Python 3.12) base image:
# - Multi-arch index: sha256:8cc011caa55ed1cfdd679671564cd7b091fc21460d605f93b0ce49c92731124b
# - linux/amd64 manifest: sha256:43136c965d68fd7cdd8a29a80a9b7d13423423bc0d948f6f0ec8d061b8ac6a59
FROM ghcr.io/nautobot/nautobot:3.3.0-py3.12@sha256:8cc011caa55ed1cfdd679671564cd7b091fc21460d605f93b0ce49c92731124b

LABEL org.opencontainers.image.title="sebalabs-nautobot" \
      org.opencontainers.image.description="Pinned Nautobot 3.3.0 image with SSoT, Golden Config, Authentik OIDC, and discovery clients for sebalabs" \
      org.opencontainers.image.source="https://github.com/jseba/homelab"

USER root

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-compile --no-deps -r /tmp/requirements.txt \
    && pip check \
    && rm -f /tmp/requirements.txt

USER 999:999
