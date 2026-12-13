FROM python:3.15.3-slim

WORKDIR /app

# Keep optional desktop/system packages out of this server image.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# Userspace WireGuard client for per-user BYO WireGuard configs and local
# WireGuard exits (needs no CAP_NET_ADMIN, /dev/net/tun, or root).
ARG TARGETARCH
ARG WIREPROXY_VERSION=v1.1.3
RUN case "${TARGETARCH}" in \
        amd64) SHA256="e88c1d090740373fc606c1bafd81d9a5eadc642cce5667616e20e9d7a444f51c" ;; \
        arm64) SHA256="370e00bd2167960d1ecd1c3c1439715bbaa94a0a110a2040468670c9af6021b6" ;; \
        *) echo "Unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
       esac \
    && curl -fsSL -o /tmp/wireproxy.tar.gz \
        "https://github.com/windtf/wireproxy/releases/download/${WIREPROXY_VERSION}/wireproxy_linux_${TARGETARCH}.tar.gz" \
    && echo "${SHA256}  /tmp/wireproxy.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/wireproxy.tar.gz -C /usr/local/bin wireproxy \
    && chmod 0755 /usr/local/bin/wireproxy \
    && rm -f /tmp/wireproxy.tar.gz

# Create non-root user FIRST (before installing Deno)
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 --ingroup appgroup appuser

# Install Deno to a shared location accessible by all users
ENV DENO_INSTALL="/opt/deno"
ENV PATH="${DENO_INSTALL}/bin:${PATH}"
RUN curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/opt/deno sh && \
    chmod -R 755 /opt/deno

# Python packages live in a virtualenv owned by the app user, so yt-dlp can
# be upgraded at container start without running as root. YouTube breaks
# extraction regularly and the fix usually ships within days, so the version
# baked into the image goes stale faster than the image is rebuilt.
ENV VIRTUAL_ENV=/opt/venv
RUN python -m venv "$VIRTUAL_ENV"
ENV PATH="${VIRTUAL_ENV}/bin:${PATH}"

# Install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Install the stable yt-dlp release with its recommended dependencies.
# Brotli has no Python 3.15 wheel yet. Compile it and remove the temporary
# compiler toolchain in the same layer so it does not inflate the runtime image.
RUN apt-get update && apt-get install -y --no-install-recommends build-essential && \
    pip install --no-cache-dir -U "yt-dlp[default]" && \
    apt-get purge -y --auto-remove build-essential && \
    rm -rf /var/lib/apt/lists/*

# Install yt-dlp PO token plugins:
# - yt-dlp-get-pot: Framework for PO token generation
# - bgutil-ytdlp-pot-provider: Provider that uses deno to solve BotGuard challenges
RUN pip install --no-cache-dir yt-dlp-get-pot bgutil-ytdlp-pot-provider

# Copy application code
COPY . .

# Copy startup script
COPY start.sh .
RUN chmod +x start.sh

# Create the data directory (and a writable XDG cache dir under it so neither
# yt-dlp nor Deno ever falls back to appuser's /nonexistent home directory).
# `data/` is in .dockerignore, so without an explicit mkdir the directory does
# not exist at build time — and a named volume mounted onto a path the image
# lacks is created root-owned, which the non-root process below cannot write to.
ENV XDG_CACHE_HOME="/app/data/.cache"
RUN mkdir -p /app/data /app/data/.cache

# Fix ownership. The virtualenv is included so the boot-time yt-dlp upgrade
# can write to it as the non-root user.
RUN chown -R appuser:appgroup /app "$VIRTUAL_ENV"

# Switch to non-root user
USER appuser

# Expose port
EXPOSE 8000

# Run the application using the startup script
CMD ["/bin/bash", "./start.sh"]
