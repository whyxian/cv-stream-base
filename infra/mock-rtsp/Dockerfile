FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/src /app/backend/src

RUN pip install --no-cache-dir /app/backend

CMD ["sh", "-c", "cv-mock-rtsp --dir ${MOCK_VIDEO_DIR:-/mock_videos} --rtsp-base ${MEDIAMTX_RTSP_BASE:-rtsp://mediamtx:8554} --fps ${MOCK_FPS:-25} ${MOCK_SYNTHETIC_IF_EMPTY:+--synthetic-if-empty} --synthetic-count ${MOCK_SYNTHETIC_COUNT:-2}"]
