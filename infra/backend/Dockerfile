# 后端生产容器镜像（自带 FFmpeg、OpenCV 运行库与中文字体，开箱即用）
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        libgl1 \
        libglib2.0-0 \
        fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先拷贝依赖清单并安装三方依赖，利用 Docker 层缓存避免源码改动触发全量重装
COPY backend/pyproject.toml backend/uv.lock /app/backend/
RUN mkdir -p /app/backend/src/cv_stream_base \
    && touch /app/backend/src/cv_stream_base/__init__.py \
    && pip install --no-cache-dir /app/backend

COPY backend/src /app/backend/src
COPY backend/config /app/config
RUN pip install --no-cache-dir --no-deps /app/backend

# 创建非特权运行用户并授权可写数据/日志目录
RUN groupadd --system appuser \
    && useradd --system --gid appuser --home-dir /app --shell /sbin/nologin appuser \
    && mkdir -p /app/data /app/logs \
    && chown -R appuser:appuser /app/data /app/logs

USER appuser

EXPOSE 8000

CMD ["cv-stream-server", "--config", "/app/config/settings.yaml"]
