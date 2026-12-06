# 前端 Web 容器多阶段构建：Node + pnpm 编译静态资源，Nginx 托管并反代 /api 与 SSE 流
FROM node:22-slim AS builder

RUN corepack enable && corepack prepare pnpm@latest --activate

WORKDIR /app
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile --ignore-scripts

COPY frontend/ ./
# Docker Web 模式下采用同源相对路径，由 Nginx 自动代理 /api 到 backend 容器
ENV VITE_API_BASE_URL=""
RUN ./node_modules/.bin/tsc --noEmit && ./node_modules/.bin/vite build

FROM nginx:1.27-alpine

COPY infra/frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80
