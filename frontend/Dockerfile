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
FROM --platform=linux/arm64 nginx:1.30.6-alpine

COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
