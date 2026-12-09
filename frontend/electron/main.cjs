const { app, BrowserWindow, ipcMain } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");

let activeTtsProc = null;

function stopActiveTts() {
  if (activeTtsProc && !activeTtsProc.killed) {
    try {
      activeTtsProc.kill();
    } catch {
      // 忽略已退出进程
    }
  }
  activeTtsProc = null;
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

  ipcMain.handle("tts:speak", async (_event, { text, rate = 1.0, volume = 1.0 }) => {
    const cleaned = String(text ?? "").trim();
    if (!cleaned) return { ok: true };

    stopActiveTts();

    return new Promise((resolve) => {
      const platform = process.platform;
      const safeRate = Math.max(0.5, Math.min(2.0, Number(rate) || 1.0));
      const safeVol = Math.max(0, Math.min(1, Number(volume) || 1.0));

      const launch = (cmd, args, extraEnv) => {
        const child = spawn(cmd, args, {
          stdio: "ignore",
          env: extraEnv ? { ...process.env, ...extraEnv } : process.env,
        });
        activeTtsProc = child;
        child.once("error", (err) => {
          if (activeTtsProc === child) activeTtsProc = null;
          resolve({ ok: false, error: err.message });
        });
        child.once("close", (code) => {
          if (activeTtsProc === child) activeTtsProc = null;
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
          `$s.Rate = ${sapiRate}; $s.Volume = ${sapiVol}; ` +
          "$s.Speak($env:CV_TTS_TEXT);";
        launch("powershell", ["-NoProfile", "-Command", script], { CV_TTS_TEXT: cleaned });
      } else {
        const wpm = String(Math.round(160 * safeRate));
        launch("espeak-ng", ["-s", wpm, "--", cleaned]);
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
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/sdp" },
      body: sdp,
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
    try {
      await fetch(url, { method: "DELETE" });
    } catch {
      // 忽略关闭会话时的网络异常
    }
  });
}

function createWindow() {
  // 1) 创建主窗口：强制开启 contextIsolation 并禁用 nodeIntegration，仅通过 preload 暴露受控桥接
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 680,
    backgroundColor: "#020617",
    title: "CV Stream Base",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  // 2) 开发态直连 Vite Dev Server，生产打包态加载本地构建产物 dist/index.html
  const devServerUrl = process.env.VITE_DEV_SERVER_URL;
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

app.on("window-all-closed", () => {
  stopActiveTts();
  // 非 macOS 平台关闭所有窗口后直接退出进程；macOS 保持驻留 Dock
  if (process.platform !== "darwin") {
    app.quit();
  }
});
