from __future__ import annotations

from collections import deque


class SlidingWindowCounter:
    """
    面向工业视觉防抖的通用时序计数器，支持两种判定模式并内置告警冷却：
      1) 连续 N 帧命中（consecutive_hits >= min_consecutive）
      2) 最近 M 帧滑动窗口内至少命中 K 帧（抗单帧偶发漏检）
    """

    def __init__(
        self,
        *,
        min_consecutive: int = 3,
        window_size: int = 5,
        min_hits_in_window: int = 3,
        cooldown_sec: float = 10.0,
    ) -> None:
        self._min_consecutive = max(1, min_consecutive)
        self._window_size = max(1, window_size)
        self._min_hits_in_window = max(1, min(min_hits_in_window, self._window_size))
        self._cooldown_sec = max(0.0, cooldown_sec)

        self._window: deque[bool] = deque(maxlen=self._window_size)
        self._consecutive_hits = 0
        self._last_trigger_mono = -1e18

    @property
    def consecutive_hits(self) -> int:
        return self._consecutive_hits

    @property
    def window_hits(self) -> int:
        return sum(1 for hit in self._window if hit)

    def record(self, hit: bool, *, now_mono: float) -> bool:
        """
        记录当前帧是否命中目标条件；若满足时序阈值且已过冷却期则返回 True 并更新冷却时间戳。
        """
        # 1) 更新连续计数与固定长度滑窗队列
        self._window.append(hit)
        if hit:
            self._consecutive_hits += 1
        else:
            self._consecutive_hits = 0

        if not hit:
            return False

        # 2) 判断是否达到连续帧阈值或滑窗占比阈值
        triggered = (
            self._consecutive_hits >= self._min_consecutive
            or self.window_hits >= self._min_hits_in_window
        )
        if not triggered:
            return False

        # 3) 冷却期限流：同一违规持续期间按 cooldown_sec 节流，防止告警日志刷屏
        if (now_mono - self._last_trigger_mono) < self._cooldown_sec:
            return False

        self._last_trigger_mono = now_mono
        return True

    def reset(self) -> None:
        """清空历史帧状态与冷却记录（通常在配置热更新或流重启时调用）。"""
        self._window.clear()
        self._consecutive_hits = 0
        self._last_trigger_mono = -1e18
