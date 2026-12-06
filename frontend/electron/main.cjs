const { app, BrowserWindow, session } = require("electron");
const path = require("node:path");

function setupMediaMtxHeaderFix() {
  // 打包后的 Electron 通过 file:// 加载页面，Chromium 发起 HTTP/WHEP POST 时会附带
  // Origin: null 与 Sec-Fetch-Site: cross-site，会被新版 MediaMTX 拦截返回 HTTP 403。
  // 在桌面端主进程侧剥离这两个浏览器跨站头，兼容任意局域网 MediaMTX 网关。
  session.defaultSession.webRequest.onBeforeSendHeaders(
    { urls: ["http://*/*", "https://*/*"] },
    (details, callback) => {
      const headers = { ...details.requestHeaders };
      const originKey = Object.keys(headers).find((k) => k.toLowerCase() === "origin");
      if (originKey && (headers[originKey] === "null" || headers[originKey].startsWith("file://"))) {
        delete headers[originKey];
        for (const k of Object.keys(headers)) {
          if (k.toLowerCase().startsWith("sec-fetch-")) {
            delete headers[k];
          }
        }
      }
      callback({ requestHeaders: headers });
    },
  );
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 680,
    backgroundColor: "#020617",
    title: "CV Stream Base · 视觉流监控基座",
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  const devServerUrl = process.env.VITE_DEV_SERVER_URL;
  if (devServerUrl) {
    win.loadURL(devServerUrl);
  } else {
    win.loadFile(path.join(__dirname, "../dist/index.html"));
  }
}

app.whenReady().then(() => {
  setupMediaMtxHeaderFix();
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});
