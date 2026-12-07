const { app, BrowserWindow, ipcMain } = require("electron");
const path = require("node:path");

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
    title: "CV Stream Base · 视觉流监控基座",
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
  createWindow();
  // 2) macOS 惯例：点击 Dock 图标且无打开窗口时重建主窗口
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("window-all-closed", () => {
  // 非 macOS 平台关闭所有窗口后直接退出进程；macOS 保持驻留 Dock
  if (process.platform !== "darwin") {
    app.quit();
  }
});
