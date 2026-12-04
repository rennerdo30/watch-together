# Userspace WireGuard -> SOCKS5 exit sidecar (no CAP_NET_ADMIN or /dev/net/tun required).
FROM alpine:3.25.0

ARG TARGETARCH
ARG WIREPROXY_VERSION=v1.1.3

RUN apk add --no-cache curl ca-certificates tzdata \
    && case "${TARGETARCH}" in \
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

RUN addgroup -S -g 1001 appgroup \
    && adduser -S -u 1001 -G appgroup appuser

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh \
    && mkdir -p /etc/wireguard /tmp/wireproxy \
    && chown -R appuser:appgroup /tmp/wireproxy

USER appuser

EXPOSE 1080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:9080/readyz >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
