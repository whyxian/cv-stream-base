from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ErrorCode(StrEnum):
    """
    统一结构化错误码（格式：E-<模块>-<序号>）。
    同时服务于三处：现场前端中文排障提示、SQLite 按错误码检索、AI Incident 快照文件命名。
    """

    # RTSP 拉流相关错误码
    RTSP_CONNECT_FAILED = "E-RTSP-001"
    RTSP_READ_TIMEOUT = "E-RTSP-002"
    RTSP_DECODE_ERROR = "E-RTSP-003"
    RTSP_RETRY_EXHAUSTED = "E-RTSP-004"

    # 算法适配器相关错误码
    ALGO_TIMEOUT = "E-ALGO-001"
    ALGO_HTTP_ERROR = "E-ALGO-002"
    ALGO_INVALID_RESPONSE = "E-ALGO-003"
    ALGO_RUNTIME_ERROR = "E-ALGO-004"

    # 视频推流相关错误码
    PUSH_FFMPEG_MISSING = "E-PUSH-001"
    PUSH_PROCESS_CRASHED = "E-PUSH-002"
    PUSH_PIPE_BROKEN = "E-PUSH-003"

    # 管线与系统通用错误码
    PIPE_INIT_ERROR = "E-PIPE-001"
    SYS_UNEXPECTED = "E-SYS-001"


@dataclass(frozen=True)
class ErrorMeta:
    code: ErrorCode
    summary_zh: str
    it_hint_zh: str


ERROR_CATALOG: dict[ErrorCode, ErrorMeta] = {
    ErrorCode.RTSP_CONNECT_FAILED: ErrorMeta(
        code=ErrorCode.RTSP_CONNECT_FAILED,
        summary_zh="摄像头连接失败",
        it_hint_zh="请检查摄像头供电、网线连接、RTSP地址及账号密码",
    ),
    ErrorCode.RTSP_READ_TIMEOUT: ErrorMeta(
        code=ErrorCode.RTSP_READ_TIMEOUT,
        summary_zh="摄像头画面接收超时",
        it_hint_zh="摄像头可能出现网络抖动或死机，系统将自动尝试重连",
    ),
    ErrorCode.RTSP_DECODE_ERROR: ErrorMeta(
        code=ErrorCode.RTSP_DECODE_ERROR,
        summary_zh="视频画面解码异常",
        it_hint_zh="可能存在网络丢包或编码格式变化，请确认已启用 TCP 传输",
    ),
    ErrorCode.RTSP_RETRY_EXHAUSTED: ErrorMeta(
        code=ErrorCode.RTSP_RETRY_EXHAUSTED,
        summary_zh="摄像头重连次数已耗尽",
        it_hint_zh="请通知IT人员排查现场网络与设备后手动重启流",
    ),
    ErrorCode.ALGO_TIMEOUT: ErrorMeta(
        code=ErrorCode.ALGO_TIMEOUT,
        summary_zh="算法服务响应超时",
        it_hint_zh="请检查算法服务器负载及内网延迟",
    ),
    ErrorCode.ALGO_HTTP_ERROR: ErrorMeta(
        code=ErrorCode.ALGO_HTTP_ERROR,
        summary_zh="算法服务接口调用异常",
        it_hint_zh="请通知IT检查算法服务进程及接口状态码",
    ),
    ErrorCode.ALGO_INVALID_RESPONSE: ErrorMeta(
        code=ErrorCode.ALGO_INVALID_RESPONSE,
        summary_zh="算法返回结果格式异常",
        it_hint_zh="请联系研发核对算法接口返回字段或图像编码格式",
    ),
    ErrorCode.ALGO_RUNTIME_ERROR: ErrorMeta(
        code=ErrorCode.ALGO_RUNTIME_ERROR,
        summary_zh="算法处理执行异常",
        it_hint_zh="请联系IT查看对应错误码的AI诊断快照",
    ),
    ErrorCode.PUSH_FFMPEG_MISSING: ErrorMeta(
        code=ErrorCode.PUSH_FFMPEG_MISSING,
        summary_zh="推流组件未就绪（缺少FFmpeg）",
        it_hint_zh="请联系IT确认运行环境已安装 FFmpeg 并配置至 PATH",
    ),
    ErrorCode.PUSH_PROCESS_CRASHED: ErrorMeta(
        code=ErrorCode.PUSH_PROCESS_CRASHED,
        summary_zh="视频推流通道异常中断",
        it_hint_zh="请检查 MediaMTX 流媒体服务状态，系统正在自动重启推流",
    ),
    ErrorCode.PUSH_PIPE_BROKEN: ErrorMeta(
        code=ErrorCode.PUSH_PIPE_BROKEN,
        summary_zh="视频推流写入失败",
        it_hint_zh="推流网关连接已断开，系统正在自动重建推流通道",
    ),
    ErrorCode.PIPE_INIT_ERROR: ErrorMeta(
        code=ErrorCode.PIPE_INIT_ERROR,
        summary_zh="视频处理管线初始化失败",
        it_hint_zh="请核对配置文件中的流参数与算法适配器名称",
    ),
    ErrorCode.SYS_UNEXPECTED: ErrorMeta(
        code=ErrorCode.SYS_UNEXPECTED,
        summary_zh="系统发生未预期异常",
        it_hint_zh="请将错误码反馈给IT，并通过AI诊断快照定位问题",
    ),
}


def get_error_hint(code: ErrorCode | str | None) -> str | None:
    """根据错误码查询面向现场/IT 的中文排查建议；允许传入字符串并容忍未知错误码。"""
    if code is None:
        return None
    # 1) 兼容调用方传入裸字符串或 ErrorCode 枚举，未知错误码直接安全降级为 None
    try:
        enum_code = ErrorCode(code) if not isinstance(code, ErrorCode) else code
    except ValueError:
        return None
    # 2) 从静态目录中提取对应的排查指引
    meta = ERROR_CATALOG.get(enum_code)
    return meta.it_hint_zh if meta else None
