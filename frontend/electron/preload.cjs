const { contextBridge } = require("electron");

contextBridge.exposeInMainWorld("cvDesktop", {
  platform: process.platform,
  versions: {
    electron: process.versions.electron,
    chrome: process.versions.chrome,
  },
});
