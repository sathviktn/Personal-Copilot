# Keep the major in sync with frontend/.nvmrc (enforced by backend/tests/test_node_version.py).
# Minor in the tag (#258) so a rebuild cannot pick up a new Node minor unannounced.
FROM --platform=linux/arm64 node:26.14-alpine AS build

WORKDIR /app

ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=${VITE_API_URL}

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# Exact nginx release; Dependabot (docker ecosystem) bumps it. The unprivileged
# build of the official image (#258): the master process runs as the `nginx`
# user instead of root, so it listens on 8080 (no root to bind below 1024).
# Same envsubst template entrypoint, so the template below carries over.
FROM --platform=linux/arm64 nginxinc/nginx-unprivileged:1.31.7-alpine

# Same build arg as the bundle, so the CSP's connect-src allows exactly the
# API origin the app calls. Rendered into /etc/nginx/conf.d/ by the image's
# envsubst entrypoint at start-up (#28).
ARG VITE_API_URL=http://localhost:8000
ENV API_ORIGIN=${VITE_API_URL}
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template

COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080
