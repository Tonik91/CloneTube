FROM node:26.13.1-bookworm-slim@sha256:0042e17d232a87a2cd485be1da7900fca4d10a4ad11b29e9285da1d2e54798c9 AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM nginx:1.30.8-alpine@sha256:8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3
COPY --from=frontend /frontend/dist/ /usr/share/nginx/html/
COPY infra/nginx/nginx.conf /etc/nginx/nginx.conf
COPY infra/nginx/healthcheck.sh /usr/local/bin/nginx-healthcheck
USER nginx
ENTRYPOINT ["nginx", "-g", "daemon off;"]
