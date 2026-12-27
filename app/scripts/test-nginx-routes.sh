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
# A body of 2 kB, above the compression threshold, for the stub's JSON and event-stream answers.
big=$(printf 'abcdefghij%.0s' $(seq 200))
cat >"$tmp/stub.conf" <<EOF
server {
    listen 8000;
    location / {
        default_type text/plain;
        return 200 "api \$request_uri\n";
    }
    # Issue #446: what compression may and may not touch.
    location ~ ^/api/v1/(projects/p/outline|files/f/content|admin/users|projects/p/invites)\$ {
        default_type application/json;
        return 200 '{"padding":"$big"}';
    }
    location ~ /events/stream\$ {
        default_type text/event-stream;
        return 200 "data: $big\n\n";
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

# get_header <path> <header> [curl args...]: one response header's value.
get_header() {
    local path=$1 header=$2
    shift 2
    docker run --rm --network "$name" --entrypoint curl "$image" -s -o /dev/null --max-time 10 \
        -w "%header{$header}" "$@" "http://web:8080$path"
}

check "the app's pages are revalidated" "200  no-cache" "$(get /app/)"
check "an app route gets the app's page" "200  no-cache" "$(get /app/p/123/runs/456)"

# The app's pages carry the same security headers as the landing page: a policy scoped to the
# SPA's own script, runtime-injected `<style>` (CodeMirror/Radix/sonner/next-themes) and KaTeX
# markup, its bundled and data: fonts, same-origin figures/images and the API; no framing, no
# third party. The SPA fallback (`/app/p/...`) must carry them too.
app_csp="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
check "the app has a content-security-policy" "$app_csp" "$(get_header /app/ content-security-policy)"
check "an app route gets the policy too" "$app_csp" "$(get_header /app/p/123/runs/456 content-security-policy)"
check "the app cannot be framed" "DENY" "$(get_header /app/ x-frame-options)"
check "the app does not sniff content types" "nosniff" "$(get_header /app/ x-content-type-options)"
check "the app sends no referrer" "no-referrer" "$(get_header /app/ referrer-policy)"
check "the app isolates its browsing context" "same-origin" "$(get_header /app/ cross-origin-opener-policy)"
check "the app restricts powerful features" "camera=(), microphone=(), geolocation=()" "$(get_header /app/ permissions-policy)"
check "/app gets its slash, query kept" "301 /app/?a=1 no-store" "$(get '/app?a=1')"
check "/ is the landing page, revalidated, never kept by a shared cache" "200  no-cache, private" "$(get /)"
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

page_lang() { docker run --rm --network "$name" --entrypoint curl "$image" -s --max-time 10 "$@" | grep -o '<html lang="[a-z]*"'; }
check "the browser's first language picks the page" '<html lang="cs"' "$(page_lang -H 'Accept-Language: cs-CZ,cs;q=0.9,en;q=0.8' http://web:8080/)"
check "a Slovak browser gets the Czech page" '<html lang="cs"' "$(page_lang -H 'Accept-Language: sk-SK,sk;q=0.9,en;q=0.8' http://web:8080/)"
check "English otherwise" '<html lang="en"' "$(page_lang -H 'Accept-Language: de-DE,de;q=0.9,cs;q=0.5' http://web:8080/)"
check "the switch wins over the browser" '<html lang="en"' "$(page_lang -H 'Accept-Language: cs' 'http://web:8080/?lang=en')"
check "and is remembered" "landing_lang=en; Path=/; Max-Age=31536000; SameSite=Lax" "$(get_header '/?lang=en' set-cookie)"
check "the remembered choice wins too" '<html lang="cs"' "$(page_lang -H 'Accept-Language: en' -H 'Cookie: landing_lang=cs' http://web:8080/)"
check "no cookie without a switch" "" "$(get_header / set-cookie)"
check "it varies by language and cookie" "Accept-Language, Cookie" "$(get_header / vary)"
check "its policy allows no inline script, style or third party" \
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'" \
    "$(get_header / content-security-policy)"
check "it cannot be framed" "DENY" "$(get_header / x-frame-options)"
check "its pages are not served under their file names" "404  " "$(get /en.html)"
landing_css=$(docker run --rm --entrypoint sh "$image" -c 'ls /usr/share/nginx/html/landing | grep -m1 "\.css$"')
check "its hashed files are cached for good" "200  public, max-age=31536000, immutable" "$(get "/landing/$landing_css")"
check "a missing one is a 404" "404  " "$(get /landing/gone.css)"

asset=$(docker run --rm --entrypoint sh "$image" -c 'ls /usr/share/nginx/html/app/assets | grep -m1 "\.js$"')
check "a hashed asset is cached for good" "200  public, max-age=31536000, immutable" "$(get "/app/assets/$asset")"
check "a hashed asset does not sniff its content type" "nosniff" "$(get_header "/app/assets/$asset" x-content-type-options)"
check "a missing asset is a 404, not the app's page" "404  " "$(get /app/assets/gone-0000.js)"
check "the API is still proxied at /api" "200  " "$(get /api/v1/health)"

# Issue #446: JSON compressed on request, event streams, files and token-bearing answers never.
gz=(-H 'Accept-Encoding: gzip')
check "a JSON answer is compressed when the client asks" "gzip" "$(get_header /api/v1/projects/p/outline content-encoding "${gz[@]}")"
check "and varies by Accept-Encoding" "Accept-Encoding" "$(get_header /api/v1/projects/p/outline vary "${gz[@]}")"
check "not when the client does not ask" "" "$(get_header /api/v1/projects/p/outline content-encoding)"
check "an event stream is never compressed" "" "$(get_header /api/v1/runs/r/events/stream content-encoding "${gz[@]}")"
check "a suggestion's event stream neither" "" "$(get_header /api/v1/suggestions/s/events/stream content-encoding "${gz[@]}")"
check "a file's content is served as stored" "" "$(get_header /api/v1/files/f/content content-encoding "${gz[@]}")"
check "the administrators' answers are not compressed" "" "$(get_header /api/v1/admin/users content-encoding "${gz[@]}")"
check "invite links are not compressed" "" "$(get_header /api/v1/projects/p/invites content-encoding "${gz[@]}")"
check "an upload to /api/v1/files reaches the API, no redirect" "200  " "$(get /api/v1/files -X POST -d x)"
check "nor for the administrators' list root" "200  " "$(get /api/v1/admin -X POST -d x)"
check "an asset is compressed when the client asks" "gzip" "$(get_header "/app/assets/$asset" content-encoding "${gz[@]}")"

# Issue #355: the public request form's route.
post() { # post <extra curl args...>: status and X-Rate-Limited of one POST to the form's route
    docker run --rm --network "$name" --entrypoint curl "$image" -s -o /dev/null --max-time 10 \
        -w '%{http_code} %header{x-rate-limited}' -X POST -H 'Content-Type: application/json' "$@"
}
check "the form's route reaches the API" "200 " \
    "$(post -H 'Referer: http://web/?who=secret.referrer@muni.cz' -d '{}' 'http://web:8080/api/v1/access-requests?email=secret.query@muni.cz')"
check "a body bigger than the form makes is refused" "413 " \
    "$(post --data-binary "$(printf 'x%.0s' $(seq 5000))" 'http://web:8080/api/v1/access-requests?email=secret.large@muni.cz')"
limited=$(for _ in $(seq 8); do post -d '{}' 'http://web:8080/api/v1/access-requests?email=secret.limited@muni.cz'; echo; done | grep -c '^429 1$' || true)
check "the form has its own per-visitor limit, answered with the marked 429" "yes" "$([ "$limited" -ge 1 ] && echo yes || echo "no ($limited)")"
check "a lookalike of the form's path is a 404 of its own" "404 " \
    "$(post -d '{}' 'http://web:8080/api/v1/access-requests/?email=secret.slash@muni.cz')"
check "even percent-encoded" "404 " "$(post -d '{}' 'http://web:8080/api/v1/access-requests%2F')"
log=$(docker logs "$name-web" 2>&1)
check "no log line (access or error, limited or too large) has its query string or referrer" "0" "$(grep -c 'secret\.' <<<"$log" || true)"
check "and still names the route" "yes" "$(grep -q '"POST /api/v1/access-requests HTTP/1.1" 200' <<<"$log" && echo yes || echo no)"

if [ "$failures" -ne 0 ]; then
    echo "$failures check(s) failed; web container log:"
    docker logs "$name-web" 2>&1 | tail -40
    exit 1
fi
echo "all checks passed"
