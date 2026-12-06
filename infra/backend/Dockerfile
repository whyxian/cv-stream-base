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

COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/src /app/backend/src
COPY backend/config /app/config

RUN pip install --no-cache-dir /app/backend

EXPOSE 8000

CMD ["cv-stream-server", "--config", "/app/config/settings.yaml"]
