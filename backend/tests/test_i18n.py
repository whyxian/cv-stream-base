from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from cv_stream_base.config import AppSettings, LoggingConfig, StorageConfig
from cv_stream_base.core.i18n import (
    CATALOGS,
    SUPPORTED_LOCALES,
    get_default_locale,
    normalize_locale,
    set_default_locale,
    t,
)
from cv_stream_base.core.logging import ErrorCode, LogHub
from cv_stream_base.core.logging.error_codes import get_error_hint, get_error_summary
from cv_stream_base.core.storage import AppDatabase
from cv_stream_base.main import create_app

_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_KEY_FORMAT_RE = re.compile(r"^(ui|log|api)\.[a-z0-9_]+\.[a-z0-9_]+$")


def test_catalog_keys_and_placeholders_are_in_sync() -> None:
    """守门测试：保证所有语言词条文件的 key 集合、三段命名规范与 {param} 占位符 100% 对齐。"""
    base_keys = set(CATALOGS["zh-CN"].keys())
    assert base_keys, "zh-CN catalog must not be empty"

    for key in base_keys:
        assert _KEY_FORMAT_RE.match(key), f"Key does not match <layer>.<domain>.<id>: {key}"

    for locale in SUPPORTED_LOCALES:
        locale_keys = set(CATALOGS[locale].keys())
        assert locale_keys == base_keys, (
            f"Locale {locale} key mismatch: "
            f"missing={base_keys - locale_keys}, extra={locale_keys - base_keys}"
        )
        for key in base_keys:
            base_ph = set(_PLACEHOLDER_RE.findall(CATALOGS["zh-CN"][key]))
            cur_ph = set(_PLACEHOLDER_RE.findall(CATALOGS[locale][key]))
            assert cur_ph == base_ph, (
                f"Placeholder mismatch for {key} in {locale}: expected {base_ph}, got {cur_ph}"
            )


def test_error_codes_have_localized_summary_and_hint() -> None:
    """确认全部 13 个 ErrorCode 在所有受支持语言下均能解析出摘要与排查建议。"""
    for code in ErrorCode:
        for locale in SUPPORTED_LOCALES:
            summary = get_error_summary(code, locale=locale)
            hint = get_error_hint(code, locale=locale)
            assert summary and not summary.startswith("log.err.")
            assert hint and not hint.startswith("log.err.")


def test_normalize_locale_and_safe_formatting() -> None:
    prev = get_default_locale()
    try:
        set_default_locale("zh-CN")
        assert normalize_locale("en-US,en;q=0.9,zh-CN;q=0.8") == "en-US"
        assert normalize_locale("zh-TW,zh;q=0.9,en;q=0.5") == "zh-CN"
        assert normalize_locale("fr-FR,de;q=0.8") == "zh-CN"
        assert normalize_locale(None) == "zh-CN"

        # 缺参时安全保留占位符，绝不抛出 KeyError
        rendered = t("log.biz.rtsp_reconnecting", locale="en-US", name="Cam01")
        assert "Cam01" in rendered
        assert "{attempt}" in rendered
    finally:
        set_default_locale(prev)


def test_dual_track_biz_log_persists_message_key_and_params(tmp_path: Path) -> None:
    """验证 L1 业务日志同时落盘默认语言文本与结构化 message_key / message_params（JSONL + SQLite）。"""
    prev = get_default_locale()
    try:
        set_default_locale("zh-CN")
        db = AppDatabase(tmp_path / "test.db")
        hub = LogHub(LoggingConfig(root_dir=str(tmp_path / "logs")), db=db)
        log = hub.get_logger("rtsp_ingest", stream_id="cam_01")

        entry = log.biz_error(
            message_key="log.biz.rtsp_reconnecting",
            message_params={"name": "1号工位", "delay": "2.0", "attempt": 3},
            code=ErrorCode.RTSP_CONNECT_FAILED,
            dev_msg=t("log.dev.rtsp_connect_error"),
        )
        hub.flush()
        hub.close()

        assert entry is not None
        assert entry.message_key == "log.biz.rtsp_reconnecting"
        assert entry.message_params == {"name": "1号工位", "delay": "2.0", "attempt": 3}
        assert "第 3 次重连" in entry.message

        rows = db.query_biz_logs(stream_id="cam_01")
        assert len(rows) == 1
        assert rows[0].message_key == "log.biz.rtsp_reconnecting"
        assert rows[0].message_params["attempt"] == 3
        db.close()
    finally:
        set_default_locale(prev)


def test_api_accept_language_localizes_meta_and_errors(tmp_path: Path) -> None:
    """验证 FastAPI 接口依据 Accept-Language 动态返回对应语言的适配器 Schema 与错误提示。"""
    settings = AppSettings(
        locale="zh-CN",
        storage=StorageConfig(db_path=str(tmp_path / "api.db")),
        logging=LoggingConfig(root_dir=str(tmp_path / "logs")),
        streams=[],
    )
    app = create_app(settings, auto_start_streams=False)
    with TestClient(app) as client:
        # 1) /api/streams/meta 随 Accept-Language 切换协议驱动与规则名称及参数 Schema 标题
        zh_meta = client.get("/api/streams/meta", headers={"Accept-Language": "zh-CN"}).json()
        en_meta = client.get("/api/streams/meta", headers={"Accept-Language": "en-US"}).json()

        zh_mock = next(i for i in zh_meta["inference_drivers"] if i["name"] == "mock_json")
        en_mock = next(i for i in en_meta["inference_drivers"] if i["name"] == "mock_json")
        assert "示例" in zh_mock["label"]
        assert "Demo" in en_mock["label"]
        assert "模拟异常周期" in zh_mock["params_schema"]["properties"]["alert_every_frames"]["title"]
        assert "Alert Cycle" in en_mock["params_schema"]["properties"]["alert_every_frames"]["title"]

        # 2) 404 错误提示随 Accept-Language 切换
        zh_404 = client.get("/api/streams/missing/config", headers={"Accept-Language": "zh-CN"})
        en_404 = client.get("/api/streams/missing/config", headers={"Accept-Language": "en-US"})
        assert zh_404.status_code == 404 and "未找到视频流" in zh_404.json()["detail"]
        assert en_404.status_code == 404 and "Stream not found" in en_404.json()["detail"]
