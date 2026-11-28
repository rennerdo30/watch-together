#!/bin/sh
# Render a safe wireproxy runtime config from a standard WireGuard .conf file.
#
# Standard provider configs (e.g. NordVPN) often specify a wider Address subnet
# such as /16 or /24, whereas wireproxy's userspace netstack expects /32 (IPv4)
# or /128 (IPv6). This script normalizes Address lines, strips wg-quick-only
# hooks, injects health checking, and binds a SOCKS5 listener on port 1080.
set -eu

WG_CONFIG_PATH="${WG_CONFIG_PATH:-/etc/wireguard/wg.conf}"
RUNTIME_CONF="/tmp/wireproxy/wireproxy.conf"
SOCKS_BIND="${WG_SOCKS_BIND:-0.0.0.0:1080}"
INFO_BIND="${WG_INFO_BIND:-127.0.0.1:9080}"
CHECK_ALIVE_HOST="${WG_CHECK_ALIVE:-1.1.1.1}"
CHECK_ALIVE_INTERVAL="${WG_CHECK_ALIVE_INTERVAL:-10}"

if [ ! -r "${WG_CONFIG_PATH}" ]; then
    echo "[wireguard-exit] WireGuard config not readable at ${WG_CONFIG_PATH}" >&2
    exit 1
fi

umask 077

# Normalize [Interface] and [Peer] from standard wg-quick .conf into wireproxy syntax.
awk -v check_alive="${CHECK_ALIVE_HOST}" -v check_interval="${CHECK_ALIVE_INTERVAL}" '
function trim(s) {
    sub(/^[ \t\r\n]+/, "", s)
    sub(/[ \t\r\n]+$/, "", s)
    return s
}
function normalize_addresses(val,    n, i, part, out, ip) {
    n = split(val, parts, ",")
    out = ""
    for (i = 1; i <= n; i++) {
        part = trim(parts[i])
        if (part == "") continue
        sub(/\/[0-9]+$/, "", part)
        ip = part
        if (index(ip, ":") > 0) {
            ip = ip "/128"
        } else {
            ip = ip "/32"
        }
        out = (out == "" ? ip : out ", " ip)
    }
    return out
}
BEGIN {
    section = ""
    emitted_check_alive = 0
}
{
    line = $0
    sub(/\r$/, "", line)
    sub(/[ \t]*#.*$/, "", line)
    line = trim(line)
    if (line == "") next

    if (line ~ /^\[.*\]$/) {
        if (section == "Interface" && !emitted_check_alive && check_alive != "") {
            print "CheckAlive = " check_alive
            print "CheckAliveInterval = " check_interval
            emitted_check_alive = 1
        }
        sec = substr(line, 2, length(line) - 2)
        sec = trim(sec)
        if (sec == "Interface" || sec == "Peer") {
            section = sec
            print "[" section "]"
        } else {
            section = ""
        }
        next
    }

    if (section == "") next

    eq = index(line, "=")
    if (eq == 0) next
    key = trim(substr(line, 1, eq - 1))
    val = trim(substr(line, eq + 1))
    lkey = tolower(key)

    if (section == "Interface") {
        if (lkey == "privatekey" || lkey == "dns" || lkey == "mtu") {
            print key " = " val
        } else if (lkey == "address") {
            print "Address = " normalize_addresses(val)
        }
        # Strip wg-quick-only keys (PreUp, PostUp, Table, SaveConfig, FwMark, etc.)
    } else if (section == "Peer") {
        if (lkey == "publickey" || lkey == "presharedkey" || lkey == "endpoint" || lkey == "allowedips" || lkey == "persistentkeepalive") {
            print key " = " val
        }
    }
}
END {
    if (section == "Interface" && !emitted_check_alive && check_alive != "") {
        print "CheckAlive = " check_alive
        print "CheckAliveInterval = " check_interval
    }
}
' "${WG_CONFIG_PATH}" > "${RUNTIME_CONF}"

{
    echo ""
    echo "[Socks5]"
    echo "BindAddress = ${SOCKS_BIND}"
    if [ -n "${WG_PROXY_USER:-}" ] && [ -n "${WG_PROXY_PASS:-}" ]; then
        echo "Username = ${WG_PROXY_USER}"
        echo "Password = ${WG_PROXY_PASS}"
    fi
} >> "${RUNTIME_CONF}"

echo "[wireguard-exit] Starting wireproxy on ${SOCKS_BIND} (health on ${INFO_BIND})"
exec /usr/local/bin/wireproxy -c "${RUNTIME_CONF}" -i "${INFO_BIND}"
