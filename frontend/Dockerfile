# Frontend image for EKS. Build with: docker build --platform linux/amd64 -t jarvis-frontend ./frontend
FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json ./
RUN npm install --no-audit --no-fund

FROM node:20-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run typecheck && npm run build

FROM node:20-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0 \
    BACKEND_URL=http://jarvis-backend:4000
RUN addgroup -S jarvis && adduser -S jarvis -G jarvis
# The standalone bundle carries its own minimal node_modules and server.js.
COPY --from=build --chown=jarvis:jarvis /app/.next/standalone ./
COPY --from=build --chown=jarvis:jarvis /app/.next/static ./.next/static
USER jarvis
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD wget -qO- http://127.0.0.1:3000/login >/dev/null || exit 1
CMD ["node", "server.js"]
