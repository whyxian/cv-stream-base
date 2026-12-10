const { app, BrowserWindow, ipcMain } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");

let activeTts = null;

function stopActiveTts() {
  if (activeTts) {
    activeTts.killedByStop = true;
    if (!activeTts.proc.killed) {
      try {
        activeTts.proc.kill();
      } catch {
        // 忽略已退出进程
      }
    }
    activeTts = null;
  }
}

/**
 * 校验 WHEP 信令 URL 合法性：仅允许 http/https 协议且路径必须包含 /whep，防止 SSRF。
 */
function assertValidWhepUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(String(rawUrl));
  } catch {
    throw new Error("Invalid WHEP URL");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`Unsupported WHEP URL protocol: ${parsed.protocol}`);
  }
  if (!parsed.pathname.includes("/whep")) {
    throw new Error("WHEP URL path must contain /whep");
  }
  return parsed.toString();
}

/**
 * 注册跨平台系统原生 TTS IPC 通道（作为 Electron 桌面端在浏览器语音包缺失时的离线兜底）：
 * - macOS: 内置 `say`
 * - Windows: PowerShell `System.Speech.Synthesis.SpeechSynthesizer`（通过环境变量传参防注入）
 * - Linux: 依次尝试 `espeak-ng` / `espeak` / `spd-say`
 */
function registerTtsIpc() {
  ipcMain.handle("tts:stop", () => {
    stopActiveTts();
    return { ok: true };
  });

  ipcMain.handle("tts:speak", async (_event, { text, rate = 1.0, volume = 1.0, locale = "" }) => {
    const cleaned = String(text ?? "").trim();
    if (!cleaned) return { ok: true };

    stopActiveTts();

    return new Promise((resolve) => {
      const platform = process.platform;
      const safeRate = Math.max(0.5, Math.min(2.0, Number(rate) || 1.0));
      const safeVol = Math.max(0, Math.min(1, Number(volume) || 1.0));
      const safeLocale = String(locale ?? "").trim();
      const langPrefix = safeLocale.toLowerCase().slice(0, 2);

      const launch = (cmd, args, extraEnv, onLaunchError) => {
        const child = spawn(cmd, args, {
          stdio: "ignore",
          windowsHide: true,
          env: extraEnv ? { ...process.env, ...extraEnv } : process.env,
        });
        const entry = { proc: child, killedByStop: false };
        activeTts = entry;
        child.once("error", (err) => {
          if (activeTts === entry) activeTts = null;
          if (entry.killedByStop) {
            resolve({ ok: true, interrupted: true });
            return;
          }
          if (onLaunchError) {
            onLaunchError(err);
            return;
          }
          resolve({ ok: false, error: err.message });
        });
        child.once("close", (code) => {
          if (activeTts === entry) activeTts = null;
          if (entry.killedByStop) {
            resolve({ ok: true, interrupted: true });
            return;
          }
          resolve({ ok: code === 0 });
        });
      };

      if (platform === "darwin") {
        const wpm = String(Math.round(180 * safeRate));
        launch("say", ["-r", wpm, "--", cleaned]);
      } else if (platform === "win32") {
        const sapiRate = Math.round((safeRate - 1.0) * 5);
        const sapiVol = Math.round(safeVol * 100);
        const script =
          "Add-Type -AssemblyName System.Speech; " +
          "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; " +
          "if ($env:CV_TTS_LOCALE) { try { $s.SelectVoiceByHints([System.Globalization.CultureInfo]::GetCultureInfo($env:CV_TTS_LOCALE)) } catch {} }; " +
          `$s.Rate = ${sapiRate}; $s.Volume = ${sapiVol}; ` +
          "$s.Speak($env:CV_TTS_TEXT);";
        launch("powershell", ["-NoProfile", "-WindowStyle", "Hidden", "-Command", script], {
          CV_TTS_TEXT: cleaned,
          CV_TTS_LOCALE: safeLocale,
        });
      } else {
        const wpm = String(Math.round(160 * safeRate));
        const amp = String(Math.round(safeVol * 200));
        const linuxCandidates = [
          { cmd: "espeak-ng", args: ["-s", wpm, "-a", amp, "--", cleaned] },
          { cmd: "espeak", args: ["-s", wpm, "-a", amp, "--", cleaned] },
          {
            cmd: "spd-say",
            args: [
              "-r",
              String(Math.round((safeRate - 1.0) * 50)),
              "-i",
              String(Math.round((safeVol - 1.0) * 100)),
              ...(langPrefix ? ["-l", langPrefix] : []),
              "--",
              cleaned,
            ],
          },
        ];
        const tryCandidate = (idx) => {
          const cand = linuxCandidates[idx];
          launch(cand.cmd, cand.args, undefined, (err) => {
            if (idx + 1 < linuxCandidates.length) {
              tryCandidate(idx + 1);
            } else {
              resolve({ ok: false, error: err.message });
            }
          });
        };
        tryCandidate(0);
      }
    });
  });
}

/**
 * 注册 WHEP 信令代发 IPC 通道。
 * Electron 打包后页面通过 file:// 加载，渲染进程直接 fetch 会携带 Sec-Fetch-Site: cross-site，
 * 容易触发 MediaMTX 403 拦截；改由主进程 Node 环境代发可彻底规避该限制。
 */
function registerWhepIpc() {
  // 1) 代发 WHEP SDP Offer 握手请求，并将状态码、Location 资源头与 Answer SDP 透传回渲染进程
  ipcMain.handle("whep:post", async (_event, { url, sdp }) => {
    const validUrl = assertValidWhepUrl(url);
    const res = await fetch(validUrl, {
      method: "POST",
      headers: { "Content-Type": "application/sdp" },
      body: sdp,
      signal: AbortSignal.timeout(10_000),
    });
    const text = await res.text();
    return {
      ok: res.ok,
      status: res.status,
      location: res.headers.get("location"),
      sdp: text,
    };
  });

  // 2) 代发 WHEP 会话释放请求（DELETE），在播放器关闭或重连时通知 MediaMTX 清理服务端资源
  ipcMain.handle("whep:delete", async (_event, { url }) => {
    const validUrl = assertValidWhepUrl(url);
    try {
      await fetch(validUrl, {
        method: "DELETE",
        signal: AbortSignal.timeout(10_000),
      });
    } catch {
      // 忽略关闭会话时的网络异常
    }
  });
}

function createWindow() {
  // 1) 创建主窗口：强制开启 contextIsolation + sandbox 并禁用 nodeIntegration，仅通过 preload 暴露受控桥接
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 680,
    backgroundColor: "#141619",
    title: "CV Stream Base",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  // 2) 拦截非预期的页面导航与弹窗，防止外部链接劫持桌面端上下文
  const devServerUrl = process.env.VITE_DEV_SERVER_URL;
  win.webContents.on("will-navigate", (event, targetUrl) => {
    if (devServerUrl) {
      try {
        if (new URL(targetUrl).origin === new URL(devServerUrl).origin) return;
      } catch {
        // 忽略无效 URL 并阻止导航
      }
    }
    event.preventDefault();
  });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));

  // 3) 开发态直连 Vite Dev Server，生产打包态加载本地构建产物 dist/index.html
  if (devServerUrl) {
    win.loadURL(devServerUrl);
  } else {
    win.loadFile(path.join(__dirname, "../dist/index.html"));
  }
}

app.whenReady().then(() => {
  // 1) 先注册 IPC 再建窗，确保渲染进程首帧即可调用 window.cvDesktop 桥接能力
  registerWhepIpc();
  registerTtsIpc();
  createWindow();
  // 2) macOS 惯例：点击 Dock 图标且无打开窗口时重建主窗口
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("before-quit", () => {
  stopActiveTts();
});

app.on("window-all-closed", () => {
  stopActiveTts();
  // 非 macOS 平台关闭所有窗口后直接退出进程；macOS 保持驻留 Dock
  if (process.platform !== "darwin") {
    app.quit();
  }
});
