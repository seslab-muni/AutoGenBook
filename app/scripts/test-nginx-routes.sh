#!/usr/bin/env bash
# Checks where the web image serves what (issue #355): the app under /app, every address it had
# before redirected there with its path and query string, its assets cached for good and its
# pages revalidated, and redirects that name a path only (never the container's own port).
#
#   docker build -t autogenbook-web:test app && app/scripts/test-nginx-routes.sh autogenbook-web:test
#
# Runs in a throwaway Docker network with a stub `api` (nginx resolves it at start).
set -euo pipefail

image=${1:?usage: $0 <web image>}
name=agb-routes-$$
tmp=$(mktemp -d)
failures=0

cleanup() {
    docker rm -f "$name-api" "$name-web" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    rm -rf "$tmp"
}
trap cleanup EXIT

docker network create "$name" >/dev/null
cat >"$tmp/stub.conf" <<'EOF'
server {
    listen 8000;
    location / {
        default_type text/plain;
        return 200 "api $request_uri\n";
    }
}
EOF
chmod 0644 "$tmp/stub.conf"
docker run -d --name "$name-api" --network "$name" --network-alias api \
    -v "$tmp/stub.conf:/etc/nginx/conf.d/default.conf:ro" --entrypoint nginx "$image" -g 'daemon off;' >/dev/null
docker run -d --name "$name-web" --network "$name" --network-alias web -e MAX_UPLOAD_MB=200 "$image" >/dev/null

# get <path> [curl args...]: status, Location and Cache-Control of one request.
get() {
    local path=$1
    shift
    docker run --rm --network "$name" --entrypoint curl "$image" -s -o /dev/null --max-time 10 \
        -w '%{http_code} %header{location} %header{cache-control}' "$@" "http://web:8080$path"
}

for _ in $(seq 30); do
    [ "$(docker inspect -f '{{.State.Running}}' "$name-web")" = true ] \
        || { echo "the web container stopped:"; docker logs "$name-web" 2>&1 | tail -20; exit 1; }
    [ "$(get /app/ | cut -d' ' -f1)" = 200 ] && break
    sleep 1
done

check() { # check <description> <expected> <actual>
    if [ "$2" = "$3" ]; then
        echo "ok   $1"
    else
        echo "FAIL $1: expected '$2', got '$3'"
        failures=$((failures + 1))
    fi
}

check "the app's pages are revalidated" "200  no-cache" "$(get /app/)"
check "an app route gets the app's page" "200  no-cache" "$(get /app/p/123/runs/456)"
check "/app gets its slash, query kept" "301 /app/?a=1 no-store" "$(get '/app?a=1')"
check "/ goes to the app until the landing page exists" "302 /app/ no-store" "$(get /)"
check "/login keeps its query string" "301 /app/login?redirect=%2Fp%2F1 no-store" "$(get '/login?redirect=%2Fp%2F1')"
check "/join moves (its fragment never reaches the server)" "301 /app/join no-store" "$(get /join)"
check "/accounts moves" "301 /app/accounts no-store" "$(get /accounts)"
check "/p/... moves with its whole path and query" "301 /app/p/abc/runs/def?node=n1&review=r2 no-store" \
    "$(get '/p/abc/runs/def?node=n1&review=r2')"
check "a lookalike prefix is not an old route" "404  " "$(get /joinery)"
check "a path that was never the app's is not found" "404  " "$(get /something-else)"
check "the base image's own pages are not served" "404  " "$(get /index.html)"
check "nor its error page" "404  " "$(get /50x.html)"
check "a redirect names a path, not http://host:8080" "301 /app/login no-store" "$(get /login -H 'Host: example.org')"

asset=$(docker run --rm --entrypoint sh "$image" -c 'ls /usr/share/nginx/html/app/assets | grep -m1 "\.js$"')
check "a hashed asset is cached for good" "200  public, max-age=31536000, immutable" "$(get "/app/assets/$asset")"
check "a missing asset is a 404, not the app's page" "404  " "$(get /app/assets/gone-0000.js)"
check "the API is still proxied at /api" "200  " "$(get /api/v1/health)"

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed; web container log:"
    docker logs "$name-web" 2>&1 | tail -40
    exit 1
fi
echo "all checks passed"
