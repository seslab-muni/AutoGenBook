FROM node:26-alpine AS build

WORKDIR /app
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
# Node >= 25 no longer bundles corepack: install the pnpm that package.json's `packageManager` pins.
RUN npm install --global --no-fund --no-audit "$(node -p 'require("./package.json").packageManager')" \
    && pnpm install --frozen-lockfile
COPY . .
# The editable Write view (issue #182): `0` / `false` / `off` builds the app without it.
ARG VITE_WRITE_EDITING=1
ENV VITE_WRITE_EDITING=$VITE_WRITE_EDITING
RUN pnpm build

# Mainline, not the 1.30 stable line: its unprivileged image has not been rebuilt since nginx
# 1.30.6 (Oct 2026) and misses 1.30.7's fixes for HTTP/2, HTTP/3 and resolver use-after-frees.
FROM nginxinc/nginx-unprivileged:1.31-alpine
# `.template` files here are rendered with `envsubst` (only for names that
# are actual environment variables in the container, so nginx's own `$host`
# etc. are left untouched) by the base image's entrypoint at startup, into
# `/etc/nginx/conf.d/default.conf` - keeps `client_max_body_size` in sync
# with `MAX_UPLOAD_MB` (issue #47) without a custom entrypoint script.
# Security updates published after the base image was built (it runs as UID 101 otherwise).
USER root
RUN apk upgrade --no-cache
USER 101
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
# Turns WEB_TRUSTED_PROXIES into the real-IP settings before nginx starts (issue #327).
COPY --chmod=0755 nginx-trusted-proxies.sh /docker-entrypoint.d/25-trusted-proxies.sh
# Issue #355: the app is served under /app (src/lib/app-base.ts); / is the landing page.
COPY --from=build /app/dist /usr/share/nginx/html/app
# The landing page at / (scripts/build-landing.mjs, run by `pnpm build`).
COPY --from=build /app/dist-landing /usr/share/nginx/html
EXPOSE 8080
