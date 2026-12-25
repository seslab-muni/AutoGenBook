#!/usr/bin/env bash
# Checks the web image's client-address handling (issue #327) against a running container:
# a request from a trusted proxy counts as the visitor the proxy names, a forged
# `X-Forwarded-For` never picks the bucket, and with no trusted proxy nothing changes.
#
#   docker build -t autogenbook-web:test app && app/scripts/test-nginx-real-ip.sh autogenbook-web:test
#
# Runs everything in a throwaway Docker network: a stub `api` (the same image, answering with the
# headers it received), the web container under test, and short-lived curl clients on fixed
# addresses - one playing the ingress controller, one an untrusted pod.
set -euo pipefail

image=${1:?usage: $0 <web image>}
name=agb-realip-$$
tmp=$(mktemp -d)
failures=0

cleanup() {
    docker rm -f "$name-api" "$name-web" "$name-web-default" "$name-bad" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$tmp"
}
trap cleanup EXIT

# A user-defined subnet, so the clients can have fixed addresses; the first free candidate.
for third in $(seq 240 254); do
    if docker network create --subnet "172.31.$third.0/24" "$name" >/dev/null 2>&1; then
        prefix=172.31.$third
        break
    fi
done
[ -n "${prefix:-}" ] || { echo "no free 172.31.240-254.0/24 subnet for the test network" >&2; exit 1; }
proxy_ip=$prefix.10    # the "ingress controller"
outsider_ip=$prefix.20 # any other pod, connecting to web directly
web_ip=$prefix.30
default_ip=$prefix.31

cat >"$tmp/stub.conf" <<'EOF'
server {
    listen 8000;
    location / {
        default_type text/plain;
        return 200 "real=$http_x_real_ip xff=$http_x_forwarded_for\n";
    }
}
EOF
chmod 0644 "$tmp/stub.conf"
docker run -d --name "$name-api" --network "$name" --network-alias api \
    -v "$tmp/stub.conf:/etc/nginx/conf.d/default.conf:ro" --entrypoint nginx "$image" -g 'daemon off;' >/dev/null

# The list mixes separators and families on purpose: only the /32 matches a client here.
docker run -d --name "$name-web" --network "$name" --ip "$web_ip" -e MAX_UPLOAD_MB=200 \
    -e WEB_TRUSTED_PROXIES="192.0.2.1, $proxy_ip/32 fd00::/64" "$image" >/dev/null
docker run -d --name "$name-web-default" --network "$name" --ip "$default_ip" -e MAX_UPLOAD_MB=200 "$image" >/dev/null

# client <source address> <curl args...>: one request from that address.
client() {
    local ip=$1
    shift
    docker run --rm --network "$name" --ip "$ip" --entrypoint curl "$image" -s --max-time 10 "$@"
}

for target in web web-default; do
    for _ in $(seq 30); do
        [ "$(docker inspect -f '{{.State.Running}}' "$name-$target")" = true ] \
            || { echo "the $target container stopped:"; docker logs "$name-$target" 2>&1 | tail -20; exit 1; }
        client "$proxy_ip" -o /dev/null --max-time 2 "http://$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$name-$target"):8080/" && break
        sleep 1
    done
done

check() { # check <description> <expected> <actual>
    if [ "$2" = "$3" ]; then
        echo "ok   $1"
    else
        echo "FAIL $1: expected '$2', got '$3'"
        failures=$((failures + 1))
    fi
}

web=http://$web_ip:8080/api/v1/echo
check "trusted proxy: the visitor it names is the client" \
    "real=203.0.113.7 xff=203.0.113.7" "$(client "$proxy_ip" -H 'X-Forwarded-For: 203.0.113.7' "$web")"
check "trusted proxy, visitor-forged entry on the left: ignored" \
    "real=203.0.113.7 xff=203.0.113.7" "$(client "$proxy_ip" -H 'X-Forwarded-For: 198.51.100.66, 203.0.113.7' "$web")"
check "trusted proxy, visitor inside the trusted range: the forged entry left of it is still ignored" \
    "real=$proxy_ip xff=$proxy_ip" "$(client "$proxy_ip" -H "X-Forwarded-For: 198.51.100.66, $proxy_ip" "$web")"
check "trusted proxy, no header: the proxy itself" \
    "real=$proxy_ip xff=$proxy_ip" "$(client "$proxy_ip" "$web")"
check "untrusted peer, forged header: the peer itself" \
    "real=$outsider_ip xff=$outsider_ip" "$(client "$outsider_ip" -H 'X-Forwarded-For: 203.0.113.7' "$web")"
check "login route: the same client address" \
    "real=203.0.113.7 xff=203.0.113.7" \
    "$(client "$proxy_ip" -X POST -H 'X-Forwarded-For: 203.0.113.7' "http://$web_ip:8080/api/v1/auth/login")"
check "no WEB_TRUSTED_PROXIES: the header is never believed" \
    "real=$proxy_ip xff=$proxy_ip" \
    "$(client "$proxy_ip" -H 'X-Forwarded-For: 203.0.113.7' "http://$default_ip:8080/api/v1/echo")"

# The access log reaches `docker logs` a moment after the response: give it a few seconds. Read
# into a file first: `docker logs | grep -q` fails under pipefail when grep stops reading early
# (docker logs gets SIGPIPE), which looks like a missing line.
logged=""
for _ in $(seq 10); do
    docker logs "$name-web" >"$tmp/web.log" 2>/dev/null || true
    if grep -q '^203\.0\.113\.7 - .*"GET /api/v1/echo ' "$tmp/web.log"; then
        logged=1
        break
    fi
    sleep 0.5
done
if [ -n "$logged" ]; then
    echo "ok   access log: the visitor is the first field"
else
    echo "FAIL access log: no line starting with 203.0.113.7"
    failures=$((failures + 1))
fi

# One visitor's burst (api_req: 10 r/s, burst 60) is refused with the marked 429 ...
statuses=$(docker run --rm --network "$name" --ip "$proxy_ip" --entrypoint sh "$image" -c '
    for i in $(seq 100); do
        curl -s -o /dev/null -w "%{http_code} %header{x-rate-limited}\n" -H "X-Forwarded-For: 203.0.113.50" "$1"
    done' sh "$web")
refused=$(grep -c '^429 ' <<<"$statuses" || true)
if [ "$refused" -gt 0 ]; then
    echo "ok   one visitor's burst: $refused of 100 requests refused with 429"
else
    echo "FAIL one visitor's burst: no request refused"
    failures=$((failures + 1))
fi
check "every refusal carries the rate-limit marker" "$refused" "$(grep -c '^429 1$' <<<"$statuses" || true)"
# ... while another visitor behind the same proxy, and a peer forging the first visitor's address,
# each still have a bucket of their own.
check "another visitor behind the same proxy: not limited" "200" \
    "$(client "$proxy_ip" -o /dev/null -w '%{http_code}' -H 'X-Forwarded-For: 203.0.113.51' "$web")"
check "untrusted peer forging the limited visitor's address: not limited" "200" \
    "$(client "$outsider_ip" -o /dev/null -w '%{http_code}' -H 'X-Forwarded-For: 203.0.113.50' "$web")"

# The login zone (5/min, burst 5) is per visitor too: one visitor's failed logins lock out only them.
login_statuses=$(docker run --rm --network "$name" --ip "$proxy_ip" --entrypoint sh "$image" -c '
    for i in $(seq 8); do
        curl -s -o /dev/null -w "%{http_code} %header{x-rate-limited} %header{retry-after}\n" -X POST -H "X-Forwarded-For: 203.0.113.60" "$1"
    done' sh "http://$web_ip:8080/api/v1/auth/login")
check "one visitor's first login: admitted" "200  " "$(head -1 <<<"$login_statuses")"
# Retry-After is the zone's pace, so the app reports the refusal instead of retrying in vain.
check "one visitor's 8th login: refused with the marked 429, retry after a minute" "429 1 60" "$(tail -1 <<<"$login_statuses")"
# The one-time links' public routes (issue #348) spend the same budget: that visitor is refused
# there too, by the same marked 429.
check "the same visitor's /join: refused like a login" "429 1" \
    "$(client "$proxy_ip" -o /dev/null -w '%{http_code} %header{x-rate-limited}' -X POST -H 'X-Forwarded-For: 203.0.113.60' "http://$web_ip:8080/api/v1/join")"
check "the same visitor's /join/lookup: refused like a login" "429 1" \
    "$(client "$proxy_ip" -o /dev/null -w '%{http_code} %header{x-rate-limited}' -X POST -H 'X-Forwarded-For: 203.0.113.60' "http://$web_ip:8080/api/v1/join/lookup")"
check "another visitor's login behind the same proxy: not refused" "200" \
    "$(client "$proxy_ip" -o /dev/null -w '%{http_code}' -X POST -H 'X-Forwarded-For: 203.0.113.61' "http://$web_ip:8080/api/v1/auth/login")"

# A value that would let anyone choose their bucket, or is not an address, stops the container.
for bad in "0.0.0.0/0" "10.0.0.0/00" "::/0" "::/000" "0.0.0.0/1 128.0.0.0/1" "2000::/3" "10.42.0.0/16 ingress"; do
    docker rm -f "$name-bad" >/dev/null 2>&1 || true
    if out=$(timeout 30 docker run --rm --name "$name-bad" --network "$name" -e MAX_UPLOAD_MB=200 \
        -e WEB_TRUSTED_PROXIES="$bad" "$image" 2>&1); then
        echo "FAIL WEB_TRUSTED_PROXIES='$bad': the container started"
        failures=$((failures + 1))
    elif grep -q 'WEB_TRUSTED_PROXIES:' <<<"$out"; then
        echo "ok   WEB_TRUSTED_PROXIES='$bad' refused: $(grep -m1 'WEB_TRUSTED_PROXIES:' <<<"$out" | sed 's/^.*WEB_TRUSTED_PROXIES: //')"
    else
        echo "FAIL WEB_TRUSTED_PROXIES='$bad': exited without naming the setting: $out"
        failures=$((failures + 1))
    fi
done

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed; web container log:"
    docker logs "$name-web" 2>&1 | tail -40
    exit 1
fi
echo "all checks passed"
