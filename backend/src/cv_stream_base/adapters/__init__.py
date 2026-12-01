from __future__ import annotations

from cv_stream_base.adapters.http_algo import HttpAlgorithmAdapter
from cv_stream_base.adapters.mock_image_algo import MockImageAlgorithmAdapter
from cv_stream_base.adapters.mock_json_algo import MockJsonAlgorithmAdapter
from cv_stream_base.core.pipeline import AdapterFactory

BUILTIN_ADAPTERS: dict[str, AdapterFactory] = {
    "mock_json": lambda params: MockJsonAlgorithmAdapter(params),
    "mock_image": lambda params: MockImageAlgorithmAdapter(params),
    "http_json": lambda params: HttpAlgorithmAdapter(params, response_mode="json"),
    "http_image": lambda params: HttpAlgorithmAdapter(params, response_mode="image"),
}

__all__ = [
    "BUILTIN_ADAPTERS",
    "HttpAlgorithmAdapter",
    "MockImageAlgorithmAdapter",
    "MockJsonAlgorithmAdapter",
]
