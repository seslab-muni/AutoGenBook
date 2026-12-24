#!/bin/sh
# Run by the nginx image's entrypoint at container start (copied into /docker-entrypoint.d/ by
# app/Dockerfile), before nginx reads its configuration. Issue #327.
#
# Behind a reverse proxy - the Kubernetes ingress controller - nginx's `$remote_addr` is the
# proxy's address, so the per-client rate limits of nginx.conf.template would put every visitor
# coming through one proxy into one bucket. `WEB_TRUSTED_PROXIES` names the proxies (addresses
# or CIDR ranges, separated by commas or spaces) whose `X-Forwarded-For` is believed: a request
# from one of them counts as coming from the address the proxy put LAST in that header, which is
# the address the proxy itself saw. `real_ip_recursive off` keeps it at that one entry: whatever
# the visitor sent in their own `X-Forwarded-For` sits to the left of it and is never used, even
# when it names an address in a trusted range.
#
# Empty (the default, and Docker Compose's, where nothing stands in front of this container):
# nothing is trusted and `$remote_addr` stays the connecting peer, as before.
set -eu
set -f # the list is split on spaces below; a stray `*` must stay a word, not a file glob

conf=/etc/nginx/conf.d/real-ip.conf
proxies=$(printf '%s' "${WEB_TRUSTED_PROXIES:-}" | tr ',' ' ')

fail() {
    echo "$0: WEB_TRUSTED_PROXIES: $1" >&2
    exit 1
}

{
    echo "# Generated at container start by $0 from WEB_TRUSTED_PROXIES."
    trusted=""
    for proxy in $proxies; do
        case "$proxy" in
            */0) fail "'$proxy' trusts every address: any visitor could pick their own rate-limit bucket" ;;
        esac
        printf '%s\n' "$proxy" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}(/[0-9]{1,2})?$|^[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*(/[0-9]{1,3})?$' \
            || fail "'$proxy' is not an IP address or CIDR range"
        echo "set_real_ip_from $proxy;"
        trusted="$trusted $proxy"
    done
    if [ -n "$trusted" ]; then
        echo "real_ip_header X-Forwarded-For;"
        echo "real_ip_recursive off;"
    fi
} >"$conf"

if [ -n "$trusted" ]; then
    echo "$0: client address taken from X-Forwarded-For when the peer is one of:$trusted"
else
    echo "$0: no trusted proxies; the client address is the connecting peer"
fi
