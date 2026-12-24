FROM python:3.13-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

LABEL org.opencontainers.image.title="RattleStack Tools" \
      org.opencontainers.image.description="Offline Rattle project, packaging, contract and diagnostic tools" \
      org.opencontainers.image.source="https://github.com/rattle-stack/tools" \
      org.opencontainers.image.documentation="https://github.com/rattle-stack/tools/tree/main/container" \
      org.opencontainers.image.url="https://github.com/rattle-stack/tools" \
      org.opencontainers.image.version="0.5.0" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.base.name="docker.io/library/python:3.13-slim-trixie" \
      org.opencontainers.image.base.digest="sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNOUSERSITE=1 \
    PYTHONSAFEPATH=1 \
    PYTHONUNBUFFERED=1

# Mount build inputs only for this step. No wheels or pip cache enter the final image.
RUN --network=none \
    --mount=type=bind,source=wheels,target=/wheels \
    --mount=type=bind,source=requirements.txt,target=/requirements.txt \
    python -m pip --isolated --disable-pip-version-check install \
        --no-index --find-links=/wheels --require-hashes --only-binary=:all: \
        --no-deps --no-compile --no-cache-dir --root-user-action=ignore -r /requirements.txt \
    && python -m pip --isolated --disable-pip-version-check check \
    && install -d -m 0755 -o 65532 -g 65532 /work

WORKDIR /work
ENV HOME=/tmp
USER 65532:65532

# Verify the target architecture's command launchers using disposable in-memory fixtures.
RUN --network=none --mount=type=tmpfs,target=/tmp \
    --mount=type=bind,source=smoke.py,target=/smoke.py \
    python -I -B /smoke.py

CMD ["rattle-init", "--list"]
