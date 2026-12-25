const { contextBridge } = require("electron");

contextBridge.exposeInMainWorld("zhoraDesktop", {
  getBootInfo: async () => ({
    controlUrl: process.env.ZHORA_E2E_URL || "http://127.0.0.1:18790",
    controlToken: process.env.ZHORA_E2E_TOKEN || "",
    platform: process.platform,
    version: "1.0.0-e2e",
  }),
  openExternal: async (url) => ({ ok: true, url }),
  openAuthWindow: async () => ({ ok: true, mode: "external" }),
  selectFile: async () => ({ ok: false, canceled: true }),
  pickTextFile: async () => ({ ok: false, canceled: true }),
  saveTextFile: async () => ({ ok: false, canceled: true }),
  openSystemNetworkSettings: async () => ({ ok: true }),
  openSharingSettings: async () => ({ ok: true }),
  discoverStations: async () => [],
  yandexMusicAuth: async () => ({ ok: false, error: "Вход отменён" }),
  setPrefs: async () => ({ ok: true }),
});
