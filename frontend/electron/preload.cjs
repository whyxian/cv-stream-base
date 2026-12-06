const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("cvDesktop", {
  platform: process.platform,
  versions: {
    electron: process.versions.electron,
    chrome: process.versions.chrome,
  },
  whepPost: (url, sdp) => ipcRenderer.invoke("whep:post", { url, sdp }),
  whepDelete: (url) => ipcRenderer.invoke("whep:delete", { url }),
});
