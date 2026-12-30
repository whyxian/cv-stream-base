from cv_stream_base.demos.bundle import DemoBundle, load_demo_bundle
from cv_stream_base.demos.drivers import (
    DEMO_INFERENCE_SPECS,
    DemoMultiFrameVerifyDetector,
    DemoQcInspectDetector,
    DemoSafetyFenceDetector,
    DemoSopActionDetector,
    DemoSurfaceDefectDetector,
)
from cv_stream_base.demos.layers import DemoWatermarkLayer
from cv_stream_base.demos.rules import (
    DEMO_MULTI_RULE_SPECS,
    DEMO_SINGLE_RULE_SPECS,
    DemoLineRelayFsmRule,
    DemoMultiViewVerifyRule,
    DemoRoiTrajectoryRule,
    DemoStationDualCamFsmRule,
    DemoTemporalCascadeRule,
)
from cv_stream_base.demos.seed_data import seed_demo_data_if_needed

__all__ = [
    "DEMO_INFERENCE_SPECS",
    "DEMO_MULTI_RULE_SPECS",
    "DEMO_SINGLE_RULE_SPECS",
    "DemoBundle",
    "DemoLineRelayFsmRule",
    "DemoMultiFrameVerifyDetector",
    "DemoMultiViewVerifyRule",
    "DemoQcInspectDetector",
    "DemoRoiTrajectoryRule",
    "DemoSafetyFenceDetector",
    "DemoSopActionDetector",
    "DemoStationDualCamFsmRule",
    "DemoSurfaceDefectDetector",
    "DemoTemporalCascadeRule",
    "DemoWatermarkLayer",
    "load_demo_bundle",
    "seed_demo_data_if_needed",
]
