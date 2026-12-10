# 前端 Web 容器多阶段构建：Node + pnpm 编译静态资源，Nginx 托管并反代 /api 与 SSE 流
FROM node:22-slim AS builder

RUN corepack enable && corepack prepare pnpm@12.16.1 --activate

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

# 配置非特权 nginx 用户运行环境与可写目录（PID 重定向至 /tmp/nginx.pid）
RUN mkdir -p /app/data /app/logs /var/cache/nginx /var/log/nginx /var/run \
    && chown -R nginx:nginx /app/data /app/logs /var/cache/nginx /var/log/nginx /var/run /usr/share/nginx/html /etc/nginx/conf.d \
    && sed -i 's|/run/nginx.pid|/tmp/nginx.pid|g' /etc/nginx/nginx.conf

USER nginx

EXPOSE 8080
