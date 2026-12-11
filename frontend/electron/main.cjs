const { app, BrowserWindow, ipcMain, session } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");

const MAX_WHEP_SDP_BYTES = 256 * 1024;
const MAX_TTS_TEXT_LENGTH = 2000;
const TTS_TIMEOUT_MS = 30_000;

let activeTts = null;
let mainWindow = null;

function stopActiveTts() {
  if (activeTts) {
    activeTts.killedByStop = true;
    if (activeTts.timeoutId) {
      clearTimeout(activeTts.timeoutId);
      activeTts.timeoutId = null;
    }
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
 * 校验 IPC 调用是否来自主窗口的主 Frame，防止子 Frame 或异常窗口越权调用桌面桥接能力。
 */
function assertMainFrame(event) {
  if (!mainWindow || mainWindow.isDestroyed()) {
    throw new Error("Main window is not available");
  }
  if (!event.senderFrame || event.senderFrame !== mainWindow.webContents.mainFrame) {
    throw new Error("Unauthorized IPC sender frame");
  }
}

/**
 * 仅在非打包开发态且指向本机回环地址时才允许加载 VITE_DEV_SERVER_URL。
 */
function getAllowedDevServerUrl() {
  if (app.isPackaged) return null;
  const raw = process.env.VITE_DEV_SERVER_URL;
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    if (parsed.hostname !== "127.0.0.1" && parsed.hostname !== "localhost") return null;
    return parsed.toString();
  } catch {
    return null;
  }
}

/**
 * 校验 WHEP 信令 URL 合法性：
 * 1) 仅允许 http/https 协议
 * 2) 路径必须以 /whep 或 /whep/<id> 结尾
 * 3) 禁止访问 169.254.* / fe80:* 等链路本地地址，防止 SSRF / 云元数据泄露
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
  const host = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (
    host.startsWith("169.254.") ||
    host.startsWith("::ffff:169.254.") ||
    host.startsWith("::ffff:a9fe:") ||
    /^fe[89ab][0-9a-f]:/i.test(host)
  ) {
    throw new Error("WHEP URL cannot target link-local addresses");
  }
  if (!/\/whep(?:\/[^/]+)?$/.test(parsed.pathname)) {
    throw new Error("WHEP URL path must end with /whep or /whep/<id>");
  }
  return parsed.toString();
}

/**
 * 按字节上限读取响应文本，防止恶意信令服务返回超大响应体耗尽主进程内存。
 */
async function readTextWithLimit(res, maxBytes) {
  const contentLength = Number(res.headers.get("content-length"));
  if (Number.isFinite(contentLength) && contentLength > maxBytes) {
    throw new Error(`WHEP SDP response exceeds ${maxBytes} bytes`);
  }
  if (!res.body) {
    const text = await res.text();
    if (Buffer.byteLength(text, "utf8") > maxBytes) {
      throw new Error(`WHEP SDP response exceeds ${maxBytes} bytes`);
    }
    return text;
  }
  const reader = res.body.getReader();
  const chunks = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel().catch(() => {});
      throw new Error(`WHEP SDP response exceeds ${maxBytes} bytes`);
    }
    chunks.push(Buffer.from(value));
  }
  return Buffer.concat(chunks, total).toString("utf8");
}

/**
 * 注册跨平台系统原生 TTS IPC 通道（作为 Electron 桌面端在浏览器语音包缺失时的离线兜底）：
 * - macOS: 内置 `say`
 * - Windows: PowerShell `System.Speech.Synthesis.SpeechSynthesizer`（通过环境变量传参防注入）
 * - Linux: 依次尝试 `espeak-ng` / `espeak` / `spd-say`
 */
function registerTtsIpc() {
  ipcMain.handle("tts:stop", (event) => {
    assertMainFrame(event);
    stopActiveTts();
    return { ok: true };
  });

  ipcMain.handle("tts:speak", async (event, payload) => {
    assertMainFrame(event);
    const { text, rate = 1.0, volume = 1.0, locale = "" } = payload ?? {};
    // 剔除 macOS say 内联控制指令 [[...]] 并截断超长文本，防止命令注入或长时间阻塞
    const cleaned = String(text ?? "")
      .replace(/\[\[[\s\S]*?\]\]/g, "")
      .trim()
      .slice(0, MAX_TTS_TEXT_LENGTH);
    if (!cleaned) return { ok: true };

    const rawRate = Number(rate);
    const safeRate = Math.max(0.5, Math.min(2.0, Number.isFinite(rawRate) ? rawRate : 1.0));
    const rawVol = Number(volume);
    const safeVol = Math.max(0, Math.min(1, Number.isFinite(rawVol) ? rawVol : 1.0));
    if (safeVol === 0) {
      stopActiveTts();
      return { ok: true };
    }

    stopActiveTts();

    return new Promise((resolve) => {
      const platform = process.platform;
      const safeLocale = String(locale ?? "").trim();
      const langPrefix = safeLocale.toLowerCase().slice(0, 2);

      const launch = (cmd, args, extraEnv, onLaunchError, onNonZeroExit) => {
        const child = spawn(cmd, args, {
          stdio: "ignore",
          windowsHide: true,
          env: extraEnv ? { ...process.env, ...extraEnv } : process.env,
        });
        const entry = { proc: child, killedByStop: false, timeoutId: null };
        entry.timeoutId = setTimeout(() => {
          if (activeTts === entry) activeTts = null;
          entry.killedByStop = true;
          if (!child.killed) {
            try {
              child.kill("SIGKILL");
            } catch {
              // 忽略已退出进程
            }
          }
          resolve({ ok: false, error: "TTS process timed out" });
        }, TTS_TIMEOUT_MS);
        activeTts = entry;
        child.once("error", (err) => {
          if (entry.timeoutId) {
            clearTimeout(entry.timeoutId);
            entry.timeoutId = null;
          }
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
          if (entry.timeoutId) {
            clearTimeout(entry.timeoutId);
            entry.timeoutId = null;
          }
          if (activeTts === entry) activeTts = null;
          if (entry.killedByStop) {
            resolve({ ok: true, interrupted: true });
            return;
          }
          if (code !== 0 && onNonZeroExit) {
            onNonZeroExit(code);
            return;
          }
          resolve({ ok: code === 0 });
        });
      };

      if (platform === "darwin") {
        const wpm = String(Math.round(180 * safeRate));
        const macVoice = langPrefix === "zh" ? "Tingting" : langPrefix === "en" ? "Samantha" : "";
        if (macVoice) {
          // 优先指定系统匹配语音；若本机未安装该语音包则回退默认语音
          launch("say", ["-v", macVoice, "-r", wpm, "--", cleaned], undefined, undefined, () => {
            launch("say", ["-r", wpm, "--", cleaned]);
          });
        } else {
          launch("say", ["-r", wpm, "--", cleaned]);
        }
      } else if (platform === "win32") {
        const sapiRate = Math.round((safeRate - 1.0) * 5);
        const sapiVol = Math.round(safeVol * 100);
        const script =
          "Add-Type -AssemblyName System.Speech; " +
          "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; " +
          "if ($env:CV_TTS_LOCALE) { try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet, [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [System.Globalization.CultureInfo]::GetCultureInfo($env:CV_TTS_LOCALE)) } catch {} }; " +
          `$s.Rate = ${sapiRate}; $s.Volume = ${sapiVol}; ` +
          "$s.Speak($env:CV_TTS_TEXT);";
        launch("powershell", ["-NoProfile", "-WindowStyle", "Hidden", "-Command", script], {
          CV_TTS_TEXT: cleaned,
          CV_TTS_LOCALE: safeLocale,
        });
      } else {
        const wpm = String(Math.round(160 * safeRate));
        const amp = String(Math.round(safeVol * 200));
        const spdBaseArgs = [
          "-w",
          "-r",
          String(Math.round((safeRate - 1.0) * 50)),
          "-i",
          String(Math.round((safeVol - 1.0) * 100)),
        ];
        const linuxCandidates = [
          ...(langPrefix
            ? [{ cmd: "espeak-ng", args: ["-v", langPrefix, "-s", wpm, "-a", amp, "--", cleaned] }]
            : []),
          { cmd: "espeak-ng", args: ["-s", wpm, "-a", amp, "--", cleaned] },
          ...(langPrefix
            ? [{ cmd: "espeak", args: ["-v", langPrefix, "-s", wpm, "-a", amp, "--", cleaned] }]
            : []),
          { cmd: "espeak", args: ["-s", wpm, "-a", amp, "--", cleaned] },
          ...(langPrefix
            ? [{ cmd: "spd-say", args: [...spdBaseArgs, "-l", langPrefix, "--", cleaned] }]
            : []),
          { cmd: "spd-say", args: [...spdBaseArgs, "--", cleaned] },
        ];
        const tryCandidate = (idx) => {
          const cand = linuxCandidates[idx];
          const nextOrFail = (errMsg, skipSameCmd) => {
            let nextIdx = idx + 1;
            if (skipSameCmd) {
              while (nextIdx < linuxCandidates.length && linuxCandidates[nextIdx].cmd === cand.cmd) {
                nextIdx++;
              }
            }
            if (nextIdx < linuxCandidates.length) {
              tryCandidate(nextIdx);
            } else {
              resolve({ ok: false, error: errMsg });
            }
          };
          launch(
            cand.cmd,
            cand.args,
            undefined,
            (err) => nextOrFail(err.message, true),
            (code) => nextOrFail(`${cand.cmd} exited with code ${code}`, false),
          );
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
  ipcMain.handle("whep:post", async (event, payload) => {
    assertMainFrame(event);
    if (!payload || typeof payload !== "object") {
      throw new Error("Invalid WHEP post payload");
    }
    const { url, sdp } = payload;
    if (typeof sdp !== "string") {
      throw new Error("Invalid WHEP SDP payload");
    }
    if (Buffer.byteLength(sdp, "utf8") > MAX_WHEP_SDP_BYTES) {
      throw new Error(`WHEP SDP request exceeds ${MAX_WHEP_SDP_BYTES} bytes`);
    }
    const validUrl = assertValidWhepUrl(url);
    const res = await fetch(validUrl, {
      method: "POST",
      headers: { "Content-Type": "application/sdp" },
      body: sdp,
      redirect: "error",
      signal: AbortSignal.timeout(10_000),
    });
    const text = await readTextWithLimit(res, MAX_WHEP_SDP_BYTES);
    return {
      ok: res.ok,
      status: res.status,
      location: res.headers.get("location"),
      sdp: text,
    };
  });

  // 2) 代发 WHEP 会话释放请求（DELETE），在播放器关闭或重连时通知 MediaMTX 清理服务端资源
  ipcMain.handle("whep:delete", async (event, payload) => {
    assertMainFrame(event);
    if (!payload || typeof payload !== "object") {
      throw new Error("Invalid WHEP delete payload");
    }
    const { url } = payload;
    const validUrl = assertValidWhepUrl(url);
    try {
      await fetch(validUrl, {
        method: "DELETE",
        redirect: "error",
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
  mainWindow = win;
  win.on("closed", () => {
    if (mainWindow === win) {
      mainWindow = null;
    }
  });

  // 2) 拦截非预期的页面导航、重定向、WebView 挂载与弹窗，防止外部链接劫持桌面端上下文
  const devServerUrl = getAllowedDevServerUrl();
  const isAllowedOrigin = (targetUrl) => {
    if (!devServerUrl) return false;
    try {
      return new URL(targetUrl).origin === new URL(devServerUrl).origin;
    } catch {
      return false;
    }
  };
  win.webContents.on("will-navigate", (event, targetUrl) => {
    if (isAllowedOrigin(targetUrl)) return;
    event.preventDefault();
  });
  win.webContents.on("will-redirect", (event, targetUrl) => {
    if (isAllowedOrigin(targetUrl)) return;
    event.preventDefault();
  });
  win.webContents.on("will-attach-webview", (event) => {
    event.preventDefault();
  });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));

  // 3) 开发态直连 Vite Dev Server，生产打包态加载本地构建产物 dist/index.html
  if (devServerUrl) {
    win.loadURL(devServerUrl).catch((err) => {
      console.error("Failed to load dev server URL:", err);
    });
  } else {
    win.loadFile(path.join(__dirname, "../dist/index.html")).catch((err) => {
      console.error("Failed to load dist/index.html:", err);
    });
  }
}

app
  .whenReady()
  .then(() => {
    // 默认拒绝所有敏感权限请求与权限检查，遵循最小权限原则
    session.defaultSession.setPermissionRequestHandler((_webContents, _permission, callback) => {
      callback(false);
    });
    session.defaultSession.setPermissionCheckHandler(() => false);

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
  })
  .catch((err) => {
    console.error("Electron app initialization failed:", err);
    app.quit();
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
