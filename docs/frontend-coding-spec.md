# 前端编码规范（React / TypeScript / Tailwind）

> 面向 `frontend/src`。视觉设计红线详见 [FRONTEND-DESIGN.md](./FRONTEND-DESIGN.md)，注释规范详见 [code-commenting-spec.md](./code-commenting-spec.md)。

---

## 1. Palantir Gotham 视觉红线

1. **严禁越界色值**：
   - 仅使用 Palantir 暗色战术色阶：`#141619`（底板）、`#1e2124`（表面）、`#aaaaaa`（银灰文字/细线）、`#767676`（次要文字）、`#ffffff`（高亮主文案/主按钮）、`#2b5945` / `#3d8b68` / `#9ad9bc`（森林绿健康态）、`#d4a017`（琥珀色警告/热更新）、`#ff4136`（异常红）。
   - **禁止**使用 Tailwind 默认彩色工具类（如 `bg-blue-*`、`text-slate-*`、`border-gray-*`、`bg-emerald-*` 等）。
2. **圆角、CSS 变量与边框纪律**：
   - 使用 **Tailwind v4** 规范写法：`rounded-xs`（2px）、`rounded-[3px]`、`rounded-sm`（4px）与状态圆点 `rounded-full`；**禁止** `rounded-md` / `rounded-lg` / `rounded-xl` / `rounded-2xl`。
   - 颜色类优先使用 CSS 变量简写（如 `bg-(--plt-floor)`、`bg-(--plt-surface)`、`border-(--plt-hairline)`、`text-(--plt-ink-on-dark)`），禁止旧版 `bg-[var(--plt-*)]` 写法。
   - 区块分割统一使用 `1px` 细线（`border-(--plt-hairline)` ~ `border-(--plt-hairline-strong)`）；**禁止**渐变（`bg-gradient-*`）与毛玻璃（`backdrop-blur*`）。
3. **遥测数字排版**：
   - 所有 ID、FPS、延迟、错误码、端口号及 `/01` `/02` 索引标签必须添加 `.plt-mono`（启用斜杠零与等宽数字）。
4. **悬停提示与危险确认统一组件**：
   - 图标按钮与状态灯的悬停提示统一使用 `<Tooltip>`（`src/components/Tooltip.tsx`，支持禁用按钮与 `aria-describedby`），**禁止**使用浏览器原生 `title=` 属性。
   - 删除、重启后台流、覆盖未保存草稿等高危/拦截确认统一使用 `<ConfirmDialog>`（`src/components/ConfirmDialog.tsx`，Portal + 焦点陷阱），**严禁**调用阻塞线程的 `window.confirm()` / `window.alert()`。

---

## 2. 布局与交互规范

1. **多视图工作台架构**：
   - 左侧 52px 固定战术导航 Rail 承载一等视图：`实时监控大屏` | `/01 推理服务池` | `/02 摄像头接入` | `/03 跨摄像头联动`。
   - 三类配置工作区紧贴顶栏与 Rail 无缝铺满（`p-0`），统一通过 `<ConfigSplitLayout>`（`src/components/ConfigSplitLayout.tsx`）组合 `ConfigHeader` / `ConfigSidebar` / `ConfigCenterState` / `ConfigFooter` / `ConfigInspector` 构建 **20% : 46% : 34%** 三栏按比例网格（实体列表 + 配置表单 + 右侧 Live Inspector）。
2. **跨视图跳转与状态清理**：
   - 支持从 Inspector 一键跳转到关联摄像头或推理服务；手动点击左侧 Rail 切视图时必须清理上一次跳转遗留的焦点 ID。
3. **无闪烁视频墙**：
   - 切换布局或 1x1 缩放时通过 FLIP `transform` 过渡，禁止卸载重建 `StreamPlayer` 导致 WebRTC 断流。

---

## 3. TypeScript、状态与国际化纪律

1. **严格类型**：
   - 严禁随意使用 `any`（必要时使用 `unknown` + 显式收窄）；所有改动必须通过 `tsc --noEmit`。
2. **Store、语音驱动与 SDK 分层**：
   - HTTP 请求统一收口在 `src/sdk/api.ts`，禁止在业务组件里散落裸 `fetch`（健康探测等极少数例外除外）。
   - 全局实时流列表归 `useStreamStore`，全局 SSE 日志流归 `useBizLogStore`，工作流状态机实时快照归 `useRuleStateStore`（详见 [API 与状态机规范](./api-and-fsm-spec.md)），跨端语音播报偏好与实时播报状态归 `useVoiceStore`（底层队列与 4 级兼容降级链收口在 `src/voice/`），表单草稿归各自工作区局部状态。
3. **i18n 强类型同步**：
   - 所有用户可见文本与 `aria-label` 必须走 `useI18n().t(...)`；英文词典 `en-US.ts` 必须使用 `satisfies Record<MessageKey, string>` 保证编译期零漏译。
   - 删除页面功能时必须同步清理无用的 `ui.*` 词条。
4. **本地校验命令**：
   ```bash
   cd frontend
   pnpm lint
   pnpm typecheck
   pnpm test
   pnpm build
   ```
