# Frontend image for Railway (or any container host): build the Vite app, serve it with Caddy.
# Build context is frontend/. VITE_API_BASE_URL is read at BUILD time (it is baked into the
# bundle), so set it as a build variable to the backend's public address, no trailing slash.
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG VITE_API_BASE_URL
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build

FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/dist /srv
