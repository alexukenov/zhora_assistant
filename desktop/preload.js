const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("zhoraDesktop", {
  getBootInfo: () => ipcRenderer.invoke("zhora:get-boot-info"),
  openExternal: (url) => ipcRenderer.invoke("zhora:open-external", url),
  openAuthWindow: (opts) => ipcRenderer.invoke("zhora:open-auth-window", opts),
  selectFile: (opts) => ipcRenderer.invoke("zhora:select-file", opts),
  pickTextFile: (opts) => ipcRenderer.invoke("zhora:pick-text-file", opts),
  saveTextFile: (payload) => ipcRenderer.invoke("zhora:save-text-file", payload),
  openDownloadedInstaller: (filePath) => ipcRenderer.invoke("zhora:open-downloaded-installer", filePath),
  showInFolder: (filePath) => ipcRenderer.invoke("zhora:show-in-folder", filePath),
  openSystemNetworkSettings: () => ipcRenderer.invoke("zhora:open-network-settings"),
  openSharingSettings: () => ipcRenderer.invoke("zhora:open-sharing-settings"),
  discoverStations: () => ipcRenderer.invoke("zhora:discover-stations"),
  yandexMusicAuth: () => ipcRenderer.invoke("zhora:yandex-music-auth"),
  setPrefs: (prefs) => ipcRenderer.invoke("zhora:set-prefs", prefs),
  onOpenDonate: (cb) => {
    if (typeof cb === "function") {
      ipcRenderer.on("zhora:open-donate", () => cb());
    }
  },
});
