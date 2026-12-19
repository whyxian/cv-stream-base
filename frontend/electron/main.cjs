const { app, BrowserWindow, ipcMain, session } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");

const MAX_WHEP_SDP_BYTES = 256 * 1024;
const MAX_TTS_TEXT_LENGTH = 2000;
const TTS_TIMEOUT_MS = 30_000;
const WHEP_TIMEOUT_MS = 10_000;
const ALLOWED_PERMISSIONS = new Set(["fullscreen", "clipboard-sanitized-write"]);
const MAX_RENDERER_RELOADS = 5;
const RENDERER_RELOAD_WINDOW_MS = 60_000;

let activeTts = null;
let mainWindow = null;

const clamp = (val, min, max, fallback) => {
  const num = Number(val);
  return Number.isFinite(num) ? Math.max(min, Math.min(max, num)) : fallback;
};

function killProc(proc, signal) {
  if (!proc || proc.killed) return;
  try {
    proc.kill(signal);
  } catch {
    // 忽略已退出进程
  }
}

function stopActiveTts() {
  if (!activeTts) return;
  activeTts.killedByStop = true;
  if (activeTts.timeoutId) clearTimeout(activeTts.timeoutId);
  killProc(activeTts.proc);
  activeTts = null;
}

/** 校验 IPC 调用是否来自主窗口的主 Frame，防止子 Frame 或异常窗口越权调用桌面桥接能力。 */
function assertMainFrame(event) {
  if (!mainWindow || mainWindow.isDestroyed()) throw new Error("Main window is not available");
  if (!event.senderFrame || event.senderFrame !== mainWindow.webContents.mainFrame) {
    throw new Error("Unauthorized IPC sender frame");
  }
}

const registerIpc = (channel, handler) =>
  ipcMain.handle(channel, (event, ...args) => {
    assertMainFrame(event);
    return handler(...args);
  });

/** 仅在非打包开发态且指向本机回环地址时才允许加载 VITE_DEV_SERVER_URL。 */
function getAllowedDevServerUrl() {
  if (app.isPackaged || !process.env.VITE_DEV_SERVER_URL) return null;
  try {
    const p = new URL(process.env.VITE_DEV_SERVER_URL);
    const okProto = p.protocol === "http:" || p.protocol === "https:";
    const okHost = p.hostname === "127.0.0.1" || p.hostname === "localhost";
    return okProto && okHost ? p.toString() : null;
  } catch {
    return null;
  }
}

/** 校验 WHEP 信令 URL：仅允许 http/https、禁止链路本地地址（防 SSRF）、路径须为 /whep 或 /whep/<id>。 */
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
  if (/^(169\.254\.|::ffff:169\.254\.|::ffff:a9fe:|fe[89ab][0-9a-f]:)/i.test(host)) {
    throw new Error("WHEP URL cannot target link-local addresses");
  }
  if (!/\/whep(?:\/[^/]+)?$/.test(parsed.pathname)) {
    throw new Error("WHEP URL path must end with /whep or /whep/<id>");
  }
  return parsed.toString();
}

/** 按字节上限读取响应文本，防止恶意信令服务返回超大响应体耗尽主进程内存。 */
async function readTextWithLimit(res, maxBytes) {
  const errLimit = () => new Error(`WHEP SDP response exceeds ${maxBytes} bytes`);
  const contentLength = Number(res.headers.get("content-length"));
  if (Number.isFinite(contentLength) && contentLength > maxBytes) throw errLimit();
  if (!res.body) {
    const text = await res.text();
    if (Buffer.byteLength(text, "utf8") > maxBytes) throw errLimit();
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
      throw errLimit();
    }
    chunks.push(Buffer.from(value));
  }
  return Buffer.concat(chunks, total).toString("utf8");
}

function spawnTts(cmd, args, extraEnv, resolve, onLaunchError, onNonZeroExit) {
  const child = spawn(cmd, args, {
    stdio: "ignore",
    windowsHide: true,
    env: extraEnv ? { ...process.env, ...extraEnv } : process.env,
  });
  const entry = { proc: child, killedByStop: false, timeoutId: null };
  const clearEntry = () => {
    if (entry.timeoutId) {
      clearTimeout(entry.timeoutId);
      entry.timeoutId = null;
    }
    if (activeTts === entry) activeTts = null;
  };
  entry.timeoutId = setTimeout(() => {
    if (activeTts === entry) activeTts = null;
    entry.killedByStop = true;
    killProc(child, "SIGKILL");
    resolve({ ok: false, error: "TTS process timed out" });
  }, TTS_TIMEOUT_MS);
  activeTts = entry;

  child.once("error", (err) => {
    clearEntry();
    if (entry.killedByStop) return resolve({ ok: true, interrupted: true });
    if (onLaunchError) return onLaunchError(err);
    resolve({ ok: false, error: err.message });
  });
  child.once("close", (code) => {
    clearEntry();
    if (entry.killedByStop) return resolve({ ok: true, interrupted: true });
    if (code !== 0 && onNonZeroExit) return onNonZeroExit(code);
    resolve({ ok: code === 0 });
  });
}

function buildLinuxTtsCandidates(cleaned, safeRate, safeVol, langPrefix) {
  const wpm = String(Math.round(160 * safeRate));
  const amp = String(Math.round(safeVol * 200));
  const spdBase = [
    "-w",
    "-r",
    String(Math.round((safeRate - 1.0) * 50)),
    "-i",
    String(Math.round((safeVol - 1.0) * 100)),
  ];
  const withLang = (cmd, langArgs, baseArgs) => [
    ...(langPrefix ? [{ cmd, args: [...langArgs, "--", cleaned] }] : []),
    { cmd, args: [...baseArgs, "--", cleaned] },
  ];
  return [
    ...withLang("espeak-ng", ["-v", langPrefix, "-s", wpm, "-a", amp], ["-s", wpm, "-a", amp]),
    ...withLang("espeak", ["-v", langPrefix, "-s", wpm, "-a", amp], ["-s", wpm, "-a", amp]),
    ...withLang("spd-say", [...spdBase, "-l", langPrefix], spdBase),
  ];
}

/** 注册跨平台系统原生 TTS IPC 通道（macOS say / Windows SAPI / Linux espeak-ng）。 */
function registerTtsIpc() {
  registerIpc("tts:stop", () => {
    stopActiveTts();
    return { ok: true };
  });

  registerIpc("tts:speak", async (payload) => {
    const { text, rate = 1.0, volume = 1.0, locale = "" } = payload ?? {};
    // 剔除 macOS say 内联控制指令 [[...]] 并截断超长文本，防止命令注入或长时间阻塞
    const cleaned = String(text ?? "")
      .replace(/\[\[[\s\S]*?\]\]/g, "")
      .trim()
      .slice(0, MAX_TTS_TEXT_LENGTH);
    if (!cleaned) return { ok: true };

    const safeRate = clamp(rate, 0.5, 2.0, 1.0);
    const safeVol = clamp(volume, 0, 1, 1.0);
    if (safeVol === 0) {
      stopActiveTts();
      return { ok: true };
    }
    stopActiveTts();

    return new Promise((resolve) => {
      const safeLocale = String(locale ?? "").trim();
      const langPrefix = safeLocale.toLowerCase().slice(0, 2);

      if (process.platform === "darwin") {
        const wpm = String(Math.round(180 * safeRate));
        const macVoice = langPrefix === "zh" ? "Tingting" : langPrefix === "en" ? "Samantha" : "";
        if (macVoice) {
          spawnTts(
            "say",
            ["-v", macVoice, "-r", wpm, "--", cleaned],
            undefined,
            resolve,
            undefined,
            () => {
              spawnTts("say", ["-r", wpm, "--", cleaned], undefined, resolve);
            },
          );
        } else {
          spawnTts("say", ["-r", wpm, "--", cleaned], undefined, resolve);
        }
      } else if (process.platform === "win32") {
        const script =
          "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; " +
          "if ($env:CV_TTS_LOCALE) { try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet, [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [System.Globalization.CultureInfo]::GetCultureInfo($env:CV_TTS_LOCALE)) } catch {} }; " +
          `$s.Rate = ${Math.round((safeRate - 1.0) * 5)}; $s.Volume = ${Math.round(safeVol * 100)}; $s.Speak($env:CV_TTS_TEXT);`;
        spawnTts(
          "powershell",
          ["-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
          {
            CV_TTS_TEXT: cleaned,
            CV_TTS_LOCALE: safeLocale,
          },
          resolve,
        );
      } else {
        const candidates = buildLinuxTtsCandidates(cleaned, safeRate, safeVol, langPrefix);
        const tryAt = (idx) => {
          const cand = candidates[idx];
          const next = (errMsg, skipSame) => {
            let n = idx + 1;
            if (skipSame) while (n < candidates.length && candidates[n].cmd === cand.cmd) n++;
            if (n < candidates.length) tryAt(n);
            else resolve({ ok: false, error: errMsg });
          };
          spawnTts(
            cand.cmd,
            cand.args,
            undefined,
            resolve,
            (e) => next(e.message, true),
            (c) => next(`${cand.cmd} exited with code ${c}`, false),
          );
        };
        tryAt(0);
      }
    });
  });
}

/** 注册 WHEP 信令代发 IPC 通道，规避 Electron file:// 携带 Sec-Fetch-Site: cross-site 被 MediaMTX 403 拦截。 */
function registerWhepIpc() {
  registerIpc("whep:post", async (payload) => {
    if (!payload || typeof payload !== "object") throw new Error("Invalid WHEP post payload");
    const { url, sdp } = payload;
    if (typeof sdp !== "string") throw new Error("Invalid WHEP SDP payload");
    if (Buffer.byteLength(sdp, "utf8") > MAX_WHEP_SDP_BYTES) {
      throw new Error(`WHEP SDP request exceeds ${MAX_WHEP_SDP_BYTES} bytes`);
    }
    const res = await fetch(assertValidWhepUrl(url), {
      method: "POST",
      headers: { "Content-Type": "application/sdp" },
      body: sdp,
      redirect: "error",
      signal: AbortSignal.timeout(WHEP_TIMEOUT_MS),
    });
    return {
      ok: res.ok,
      status: res.status,
      location: res.headers.get("location"),
      sdp: await readTextWithLimit(res, MAX_WHEP_SDP_BYTES),
    };
  });

  registerIpc("whep:delete", async (payload) => {
    if (!payload || typeof payload !== "object") throw new Error("Invalid WHEP delete payload");
    try {
      await fetch(assertValidWhepUrl(payload.url), {
        method: "DELETE",
        redirect: "error",
        signal: AbortSignal.timeout(WHEP_TIMEOUT_MS),
      });
    } catch {
      // 忽略关闭会话时的网络异常
    }
  });
}

/** 监听渲染进程异常崩溃并做限频自动重载，避免 7x24 值守大屏永久白屏。 */
function attachRendererRecovery(win) {
  let reloadTimestamps = [];
  win.webContents.on("render-process-gone", (_event, details) => {
    if (details.reason === "clean-exit") return;
    const now = Date.now();
    reloadTimestamps = reloadTimestamps.filter((ts) => now - ts < RENDERER_RELOAD_WINDOW_MS);
    if (reloadTimestamps.length >= MAX_RENDERER_RELOADS) {
      console.error(`Renderer crashed (${details.reason}); reload limit reached.`);
      return;
    }
    reloadTimestamps.push(now);
    console.error(`Renderer process gone (${details.reason}); reloading window...`);
    setTimeout(() => {
      if (!win.isDestroyed()) win.reload();
    }, 1000);
  });
}

function createWindow() {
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
    if (mainWindow === win) mainWindow = null;
  });

  // 拦截非预期页面导航、重定向、WebView 挂载与弹窗，防止外部链接劫持桌面端上下文
  const devServerUrl = getAllowedDevServerUrl();
  const isAllowedOrigin = (targetUrl) => {
    if (!devServerUrl) return false;
    try {
      return new URL(targetUrl).origin === new URL(devServerUrl).origin;
    } catch {
      return false;
    }
  };
  for (const ev of ["will-navigate", "will-redirect"]) {
    win.webContents.on(ev, (e, url) => {
      if (!isAllowedOrigin(url)) e.preventDefault();
    });
  }
  win.webContents.on("will-attach-webview", (e) => e.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  attachRendererRecovery(win);

  const loader = devServerUrl
    ? win.loadURL(devServerUrl)
    : win.loadFile(path.join(__dirname, "../dist/index.html"));
  loader.catch((err) => console.error("Failed to load window:", err));
}

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  });

  app
    .whenReady()
    .then(() => {
      session.defaultSession.setPermissionRequestHandler((_wc, permission, cb) =>
        cb(ALLOWED_PERMISSIONS.has(permission)),
      );
      session.defaultSession.setPermissionCheckHandler((_wc, permission) =>
        ALLOWED_PERMISSIONS.has(permission),
      );
      registerWhepIpc();
      registerTtsIpc();
      createWindow();
      app.on("activate", () => {
        if (BrowserWindow.getAllWindows().length === 0) createWindow();
      });
    })
    .catch((err) => {
      console.error("Electron app initialization failed:", err);
      app.quit();
    });
}

app.on("before-quit", stopActiveTts);
app.on("window-all-closed", () => {
  stopActiveTts();
  if (process.platform !== "darwin") app.quit();
});
