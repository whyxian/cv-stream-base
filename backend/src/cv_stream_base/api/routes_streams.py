from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/api/streams", tags=["streams"])


@router.get("")
def list_streams(request: Request) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    return {"items": manager.list_streams()}


@router.get("/{stream_id}")
def get_stream_detail(stream_id: str, request: Request) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    pipeline = manager.get_pipeline(stream_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail=f"Stream not found: {stream_id}")
    return {
        "metrics": pipeline.get_metrics(),
        "play_urls": pipeline.get_play_urls(),
    }


@router.post("/{stream_id}/restart")
def restart_stream(stream_id: str, request: Request) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    if not manager.restart_stream(stream_id):
        raise HTTPException(status_code=404, detail=f"Stream not found: {stream_id}")
    return {"status": "restarted", "stream_id": stream_id}


@router.post("/{stream_id}/stop")
def stop_stream(stream_id: str, request: Request) -> dict[str, Any]:
    manager = request.app.state.pipeline_manager
    if not manager.stop_stream(stream_id):
        raise HTTPException(status_code=404, detail=f"Stream not found: {stream_id}")
    return {"status": "stopped", "stream_id": stream_id}
