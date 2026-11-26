# Web UI (Vite dev server with hot reload). Build context: apps/web.
FROM node:22-bookworm-slim

ENV COREPACK_HOME=/corepack PNPM_HOME=/pnpm CI=true
RUN corepack enable && corepack prepare pnpm@12.21.0 --activate

WORKDIR /app
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY . .

EXPOSE 5173
HEALTHCHECK --interval=15s --timeout=10s --start-period=60s --retries=5 \
  CMD node -e "fetch('http://127.0.0.1:5173/').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
CMD ["pnpm", "dev", "--host", "0.0.0.0"]
