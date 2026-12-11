FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /bin/uv

WORKDIR /app

ENV UV_PROJECT_ENVIRONMENT=/app/backend/.venv \
    PATH="/app/backend/.venv/bin:$PATH"

# 先拷贝依赖清单并按 uv.lock 锁定版本安装三方依赖，利用 Docker 层缓存避免源码改动触发全量重装
COPY backend/pyproject.toml backend/uv.lock /app/backend/
RUN cd /app/backend && uv sync --frozen --no-dev --no-install-project

COPY backend/src /app/backend/src
RUN cd /app/backend && uv sync --frozen --no-dev --no-editable

# 创建非特权运行用户（支持通过构建参数对齐宿主机 UID/GID）并授权可写数据/日志目录
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd --system --gid "${APP_GID}" appuser \
    && useradd --system --uid "${APP_UID}" --gid appuser --home-dir /app --shell /sbin/nologin appuser \
    && mkdir -p /app/data /app/logs \
    && chown -R appuser:appuser /app/data /app/logs

USER appuser

CMD ["sh", "-c", "SYNTHETIC_FLAG=''; if [ \"${MOCK_SYNTHETIC_IF_EMPTY:-}\" = \"true\" ] || [ \"${MOCK_SYNTHETIC_IF_EMPTY:-}\" = \"1\" ]; then SYNTHETIC_FLAG='--synthetic-if-empty'; fi; exec cv-mock-rtsp --dir \"${MOCK_VIDEO_DIR:-/mock_videos}\" --rtsp-base \"${MEDIAMTX_RTSP_BASE:-rtsp://mediamtx:8554}\" --fps \"${MOCK_FPS:-25}\" ${SYNTHETIC_FLAG} --synthetic-count \"${MOCK_SYNTHETIC_COUNT:-2}\""]
