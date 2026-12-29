from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from cv_stream_base.core.pipeline import OverlayLayer
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.demos.drivers import DEMO_INFERENCE_SPECS
from cv_stream_base.demos.layers import DemoWatermarkLayer
from cv_stream_base.demos.rules import DEMO_MULTI_RULE_SPECS, DEMO_SINGLE_RULE_SPECS
from cv_stream_base.demos.seed_data import seed_demo_data_if_needed
from cv_stream_base.inference.base import InferenceSpec
from cv_stream_base.rules.models import RuleSpec


@dataclass(frozen=True, slots=True)
class DemoBundle:
    """独立可拔插 Demo 插件包，仅通过 create_app() 公开扩展点注入框架内核。"""

    inference_specs: dict[str, InferenceSpec] = field(default_factory=dict)
    single_rule_specs: dict[str, RuleSpec] = field(default_factory=dict)
    multi_rule_specs: dict[str, RuleSpec] = field(default_factory=dict)
    overlay_layers: tuple[OverlayLayer, ...] = ()
    seed_on_startup: Callable[[AppDatabase], dict[str, int]] | None = None


def load_demo_bundle() -> DemoBundle:
    """组装全部全场景 Demo（1 场景 1 示例 + 默认班次与 14 天历史统计数据播种）。"""
    return DemoBundle(
        inference_specs=dict(DEMO_INFERENCE_SPECS),
        single_rule_specs=dict(DEMO_SINGLE_RULE_SPECS),
        multi_rule_specs=dict(DEMO_MULTI_RULE_SPECS),
        overlay_layers=(DemoWatermarkLayer(),),
        seed_on_startup=seed_demo_data_if_needed,
    )
