FROM python:3.13-slim-bookworm

# unrar is in Debian's non-free component. The extraction ladder tries
# unrar -> 7z -> unar, so all three are installed.
RUN sed -i 's/^Components: main$/Components: main non-free/' /etc/apt/sources.list.d/debian.sources \
 && grep -q 'non-free' /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends unrar p7zip-full unar \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY comicforge ./comicforge
RUN pip install --no-cache-dir .

# Scratch space for extraction/zip assembly. Mount a local disk here; it can be
# many GB for large issues. HOME is writable so the extractors can drop state.
ARG GIT_SHA=dev
ENV COMICFORGE_BUILD=$GIT_SHA
ENV COMICFORGE_LIBRARY=/data TMPDIR=/scratch HOME=/tmp PYTHONUNBUFFERED=1 COMICFORGE_STATE_DIR=/state
RUN mkdir -p /scratch && chmod 1777 /scratch

LABEL org.opencontainers.image.source="https://github.com/shredness/comicforge" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

ENTRYPOINT ["comicforge"]
CMD ["--help"]
