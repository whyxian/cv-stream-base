const { contextBridge, ipcRenderer } = require("electron");

// 通过 contextBridge 在隔离上下文中向渲染进程暴露最小化桌面端能力（window.cvDesktop）：
// 1) 避免直接暴露 ipcRenderer 扩大安全攻击面
// 2) whepPost / whepDelete 经主进程代发 WHEP 信令，绕过 file:// 渲染进程的 Sec-Fetch-Site 403 限制
contextBridge.exposeInMainWorld("cvDesktop", {
  platform: process.platform,
  versions: {
    electron: process.versions.electron,
    chrome: process.versions.chrome,
  },
  whepPost: (url, sdp) => ipcRenderer.invoke("whep:post", { url, sdp }),
  whepDelete: (url) => ipcRenderer.invoke("whep:delete", { url }),
  speak: (text, opts) =>
    ipcRenderer.invoke("tts:speak", {
      text,
      rate: opts?.rate,
      volume: opts?.volume,
      locale: opts?.locale,
    }),
  stopSpeak: () => ipcRenderer.invoke("tts:stop"),
});
