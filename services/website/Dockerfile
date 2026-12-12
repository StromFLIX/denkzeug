FROM node:24.24.0-bookworm-slim AS cli-installer
WORKDIR /build/services/cli
COPY services/cli/package.json services/cli/package-lock.json ./
COPY services/cli/installer/ installer/
COPY services/cli/bin/ bin/
COPY services/cli/src/ src/
RUN node installer/build.mjs /installers

FROM nginx:1.31.10-alpine
RUN apk upgrade --no-cache

WORKDIR /usr/share/nginx/html
COPY services/website/index.html services/website/styles.css services/website/brand.css services/website/brand.mjs \
     services/website/script.js services/website/releases.mjs services/website/definitions.mjs services/website/activity.mjs \
     services/website/activity-simulation.mjs services/website/urls.mjs services/website/product-tour.mjs \
     services/website/product-tour-data.mjs services/website/favicon.svg ./
COPY services/website/assets/ ./assets/
COPY services/website/nginx.conf /etc/nginx/conf.d/default.conf
COPY services/website/entrypoint.sh /docker-entrypoint.d/40-app-url.sh
COPY --from=cli-installer /installers/ ./
RUN chmod +x /docker-entrypoint.d/40-app-url.sh

EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
	CMD ["wget", "-q", "-T", "4", "-O", "/dev/null", "http://127.0.0.1/"]
