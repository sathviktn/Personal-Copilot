# Keep the major in sync with frontend/.nvmrc (enforced by backend/tests/test_node_version.py).
FROM --platform=linux/arm64 node:26-alpine AS build

WORKDIR /app

ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=${VITE_API_URL}

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# Exact nginx stable release; Dependabot (docker ecosystem) bumps it.
FROM --platform=linux/arm64 nginx:1.31.0-alpine

# Same build arg as the bundle, so the CSP's connect-src allows exactly the
# API origin the app calls. Rendered into /etc/nginx/conf.d/ by the image's
# envsubst entrypoint at start-up (#28).
ARG VITE_API_URL=http://localhost:8000
ENV API_ORIGIN=${VITE_API_URL}
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template

COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
