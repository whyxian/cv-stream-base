# Mock 测试视频目录

把现场发来的测试视频文件（支持 `.mp4` / `.avi` / `.mkv` / `.mov` / `.flv`）直接放进本目录，然后启动 Mock RTSP 服务即可自动将每个文件循环转换为实时 RTSP 流。

例如放入：
- `line1_defect.mp4`  →  `rtsp://127.0.0.1:8554/mock/line1_defect`
- `worker_action.mp4` →  `rtsp://127.0.0.1:8554/mock/worker_action`

如果本目录为空，启动时附带 `--synthetic-if-empty`（默认开启）会自动生成带实时时钟与移动检测目标的合成 RTSP 测试流。
