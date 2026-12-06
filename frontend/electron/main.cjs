const { app, BrowserWindow, ipcMain } = require("electron");
const path = require("node:path");

function registerWhepIpc() {
  // 通过 Electron 主进程（Node 环境）代发 WHEP SDP 握手请求，
  // 彻底避开 file:// 渲染进程自带的 Sec-Fetch-Site: cross-site 触发 MediaMTX 403 拦截。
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

  ipcMain.handle("whep:delete", async (_event, { url }) => {
    try {
      await fetch(url, { method: "DELETE" });
    } catch {
      // 忽略关闭会话时的网络异常
    }
  });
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
  registerWhepIpc();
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
