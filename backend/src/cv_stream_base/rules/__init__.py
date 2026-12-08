from __future__ import annotations

from cv_stream_base.rules.base import MultiStreamRule, StreamRule
from cv_stream_base.rules.builtin_multi import MultiCamCoAlertParams, MultiCamCoAlertRule
from cv_stream_base.rules.builtin_single import (
    ConsecutiveAlertParams,
    ConsecutiveAlertRule,
    DefectFlagParams,
    DefectFlagRule,
)
from cv_stream_base.rules.coordinator import RuleCoordinator
from cv_stream_base.rules.models import (
    FrameInferenceSnapshot,
    MultiStreamRuleConfig,
    RuleBindingConfig,
    RuleSpec,
)
from cv_stream_base.rules.temporal import SlidingWindowCounter

# 内置单流后处理规则注册表（挂载在每路 StreamPipeline 内，维护单流时序状态）
BUILTIN_SINGLE_RULE_SPECS: dict[str, RuleSpec] = {
    "consecutive_alert": RuleSpec(
        name="consecutive_alert",
        scope="single",
        label_key="api.rule.consecutive_alert_label",
        description_key="api.rule.consecutive_alert_desc",
        params_model=ConsecutiveAlertParams,
        factory=lambda params: ConsecutiveAlertRule(params),
        supported_modes=("json",),
    ),
    "defect_flag": RuleSpec(
        name="defect_flag",
        scope="single",
        label_key="api.rule.defect_flag_label",
        description_key="api.rule.defect_flag_desc",
        params_model=DefectFlagParams,
        factory=lambda params: DefectFlagRule(params),
        supported_modes=("image",),
    ),
}

# 内置跨摄像头联合规则注册表（挂载在全局 RuleCoordinator 内，对齐多路流推理快照）
BUILTIN_MULTI_RULE_SPECS: dict[str, RuleSpec] = {
    "multi_cam_co_alert": RuleSpec(
        name="multi_cam_co_alert",
        scope="multi",
        label_key="api.rule.multi_cam_co_alert_label",
        description_key="api.rule.multi_cam_co_alert_desc",
        params_model=MultiCamCoAlertParams,
        factory=lambda params: MultiCamCoAlertRule(params),
        supported_modes=("json", "image"),
    ),
}

__all__ = [
    "BUILTIN_MULTI_RULE_SPECS",
    "BUILTIN_SINGLE_RULE_SPECS",
    "ConsecutiveAlertParams",
    "ConsecutiveAlertRule",
    "DefectFlagParams",
    "DefectFlagRule",
    "FrameInferenceSnapshot",
    "MultiCamCoAlertParams",
    "MultiCamCoAlertRule",
    "MultiStreamRule",
    "MultiStreamRuleConfig",
    "RuleBindingConfig",
    "RuleCoordinator",
    "RuleSpec",
    "SlidingWindowCounter",
    "StreamRule",
]
