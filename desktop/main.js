const { app, BrowserWindow, Tray, Menu, ipcMain, dialog, shell, nativeImage, session } = require("electron");
if (process.platform === "win32") {
  // Prevent DX11/DirectComposition MPO dual-monitor flickering on NVIDIA/AMD systems.
  app.disableHardwareAcceleration();
}
const { spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const net = require("net");
const path = require("path");
const { discoverDevices } = require("./discovery");
const appPkg = require("./package.json");
const ALLOWED_INSTALLER_EXTS = new Set([".dmg", ".exe", ".appimage", ".deb", ".zip"]);

let mainWindow = null;
let tray = null;
let engineProc = null;
let isQuitting = false;
let minimizeToTray = true;
let donateUrl = "https://zhora.pro/donate";
const LEGACY_DONATE_PLACEHOLDER = "https://boosty.to/your-handle";
let controlUrl = "";
let controlToken = crypto.randomBytes(24).toString("hex");

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
}

app.on("second-instance", () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  }
});

function findFreePort(preferred = 18790) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", () => {
      const srv2 = net.createServer();
      srv2.unref();
      srv2.listen(0, "127.0.0.1", () => {
        const port = srv2.address().port;
        srv2.close(() => resolve(port));
      });
    });
    srv.listen(preferred, "127.0.0.1", () => {
      srv.close(() => resolve(preferred));
    });
  });
}

function waitForHealth(url, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    function ping() {
      const req = http.get(`${url}/api/health`, { timeout: 1000 }, (res) => {
        res.resume();
        if (res.statusCode === 200) {
          resolve();
        } else {
          retry();
        }
      });
      req.on("error", retry);
      req.on("timeout", () => {
        req.destroy();
        retry();
      });
    }
    function retry() {
      if (Date.now() > deadline) {
        reject(new Error("Движок Станции Жора не ответил вовремя"));
      } else {
        setTimeout(ping, 250);
      }
    }
    ping();
  });
}

function resolveEngineLaunch(controlPort) {
  const exeName = process.platform === "win32" ? "zhora-engine.exe" : "zhora-engine";
  const packedExe = path.join(process.resourcesPath || "", "engine", exeName);
  if (app.isPackaged && fs.existsSync(packedExe)) {
    return { cmd: packedExe, args: ["--control-port", String(controlPort)], cwd: path.dirname(packedExe) };
  }

  const repoRoot = path.resolve(__dirname, "..");
  const daemonPath = path.join(repoRoot, "zhora_daemon.py");
  const venvCandidates = process.platform === "win32"
    ? [
        path.join(repoRoot, "tg_venv", "Scripts", "python.exe"),
        path.join(repoRoot, "packaging", ".build_venv", "Scripts", "python.exe"),
      ]
    : [
        path.join(repoRoot, "tg_venv", "bin", "python"),
        path.join(repoRoot, "packaging", ".build_venv", "bin", "python"),
      ];
  const foundVenv = venvCandidates.find((p) => fs.existsSync(p));
  const py = foundVenv || (process.platform === "win32" ? "python" : "python3");
  return { cmd: py, args: [daemonPath, "--control-port", String(controlPort)], cwd: repoRoot };
}

async function startEngine() {
  const port = await findFreePort(18790);
  controlUrl = `http://127.0.0.1:${port}`;
  const launch = resolveEngineLaunch(port);
  const dataDir = path.join(app.getPath("appData"), "StationZhora");
  fs.mkdirSync(dataDir, { recursive: true });
  // Migrate config.json from legacy Cyrillic userData path if present
  try {
    const legacyCfg = path.join(app.getPath("userData"), "config.json");
    const newCfg = path.join(dataDir, "config.json");
    if (legacyCfg !== newCfg && fs.existsSync(legacyCfg) && !fs.existsSync(newCfg)) {
      fs.copyFileSync(legacyCfg, newCfg);
    }
  } catch {
    // ignore migration errors
  }

  let envPath = process.env.PATH || "";
  if (process.platform !== "win32") {
    const extras = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/sbin", "/sbin"];
    const parts = envPath.split(":").filter(Boolean);
    for (const dir of extras) {
      if (!parts.includes(dir)) parts.push(dir);
    }
    envPath = parts.join(":");
  }

  engineProc = spawn(launch.cmd, launch.args, {
    cwd: launch.cwd,
    env: {
      ...process.env,
      PATH: envPath,
      ZHORA_DATA_DIR: dataDir,
      ZHORA_CONTROL_PORT: String(port),
      ZHORA_CONTROL_TOKEN: controlToken,
      PYTHONUNBUFFERED: "1",
      ...(process.platform === "win32"
        ? { PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" }
        : {}),
    },
    stdio: ["ignore", "pipe", "pipe"],
    ...(process.platform === "win32" ? { windowsHide: true } : {}),
  });

  engineProc.stdout.on("data", (buf) => process.stdout.write(buf));
  engineProc.stderr.on("data", (buf) => process.stderr.write(buf));
  engineProc.on("exit", (code) => {
    engineProc = null;
    if (!isQuitting) {
      console.error(`[main] engine exited unexpectedly with code ${code}`);
    }
  });

  await waitForHealth(controlUrl, 20000);
}

function stopEngine() {
  if (!engineProc) return;
  try {
    engineProc.kill("SIGTERM");
  } catch {
    // ignore
  }
  const proc = engineProc;
  setTimeout(() => {
    try {
      if (proc && !proc.killed) proc.kill("SIGKILL");
    } catch {
      // ignore
    }
  }, 2000);
  engineProc = null;
}

function callControl(method, endpoint) {
  return new Promise((resolve) => {
    const url = new URL(`${controlUrl}${endpoint}`);
    const req = http.request({
      hostname: url.hostname,
      port: url.port,
      path: url.pathname,
      method,
      headers: { "X-Zhora-Token": controlToken },
      timeout: 5000,
    }, (res) => {
      res.resume();
      resolve(res.statusCode);
    });
    req.on("error", () => resolve(0));
    req.end();
  });
}

function fetchAppVpnStatus() {
  if (!controlUrl) return Promise.resolve({ active: false, proxy_url: "" });
  return new Promise((resolve) => {
    let url;
    try {
      url = new URL(`${controlUrl}/api/app-vpn/status`);
    } catch {
      resolve({ active: false, proxy_url: "" });
      return;
    }
    const req = http.request({
      hostname: url.hostname,
      port: url.port,
      path: url.pathname,
      method: "GET",
      headers: { "X-Zhora-Token": controlToken },
      timeout: 2000,
    }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => {
        try {
          const data = JSON.parse(Buffer.concat(chunks).toString("utf-8"));
          resolve({
            active: Boolean(data?.active && data?.proxy_url),
            proxy_url: String(data?.proxy_url || "").trim(),
          });
        } catch {
          resolve({ active: false, proxy_url: "" });
        }
      });
    });
    req.on("timeout", () => {
      req.destroy();
      resolve({ active: false, proxy_url: "" });
    });
    req.on("error", () => resolve({ active: false, proxy_url: "" }));
    req.end();
  });
}

function createTray() {
  const iconPath = path.join(__dirname, "assets", "tray-icon.png");
  let img = fs.existsSync(iconPath) ? nativeImage.createFromPath(iconPath) : nativeImage.createEmpty();
  if (process.platform === "darwin" && !img.isEmpty()) {
    img = img.resize({ width: 18, height: 18 });
  }
  tray = new Tray(img);
  tray.setToolTip("Станция Жора — голосовой ассистент");
  const menu = Menu.buildFromTemplate([
    { label: "Станция Жора", enabled: false },
    { type: "separator" },
    {
      label: "Открыть окно",
      click: () => {
        if (mainWindow) {
          mainWindow.show();
          mainWindow.focus();
        }
      },
    },
    {
      label: "Перезапустить движок",
      click: async () => {
        await callControl("POST", "/api/services/llm_proxy/restart");
      },
    },
    {
      label: "Поддержать проект ☕",
      click: () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          if (mainWindow.isMinimized()) mainWindow.restore();
          mainWindow.show();
          mainWindow.focus();
          mainWindow.webContents.send("zhora:open-donate");
          return;
        }
        if (donateUrl && /^https?:\/\//i.test(donateUrl)) shell.openExternal(donateUrl);
      },
    },
    { type: "separator" },
    {
      label: "Выход",
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
  tray.on("click", () => {
    if (mainWindow) {
      if (mainWindow.isVisible()) mainWindow.hide();
      else {
        mainWindow.show();
        mainWindow.focus();
      }
    }
  });
}

function createWindow() {
  const iconPath = path.join(__dirname, "assets", "icon.png");
  mainWindow = new BrowserWindow({
    width: 1180,
    height: 780,
    minWidth: 940,
    minHeight: 620,
    title: "Станция Жора",
    backgroundColor: "#11100e",
    ...(process.platform === "darwin"
      ? { titleBarStyle: "hiddenInset", trafficLightPosition: { x: 16, y: 16 } }
      : {}),
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  mainWindow.setMenuBarVisibility(false);
  mainWindow.loadFile(path.join(__dirname, "renderer", "index.html"));

  mainWindow.on("close", (e) => {
    if (!isQuitting && minimizeToTray && tray) {
      e.preventDefault();
      mainWindow.hide();
    }
  });
}

function setLinuxAutostart(enabled) {
  const dir = path.join(app.getPath("home"), ".config", "autostart");
  const file = path.join(dir, "station-zhora.desktop");
  if (!enabled) {
    if (fs.existsSync(file)) fs.unlinkSync(file);
    return;
  }
  fs.mkdirSync(dir, { recursive: true });
  const execPath = process.env.APPIMAGE || process.execPath;
  const content = [
    "[Desktop Entry]",
    "Type=Application",
    "Name=Станция Жора",
    `Exec="${execPath}"`,
    "X-GNOME-Autostart-enabled=true",
    "Terminal=false",
    "",
  ].join("\n");
  fs.writeFileSync(file, content, "utf-8");
}

function registerIpc() {
  ipcMain.handle("zhora:get-boot-info", () => ({
    controlUrl,
    controlToken,
    version: app.getVersion(),
    versionCode: Number(appPkg.zhora?.versionCode || 0),
    channel: String(appPkg.zhora?.channel || "beta"),
    platform: process.platform,
    dataDir: path.join(app.getPath("appData"), "StationZhora"),
  }));

  ipcMain.handle("zhora:open-network-settings", () => {
    if (process.platform === "darwin") {
      return shell.openExternal("x-apple.systempreferences:com.apple.preference.security?Privacy_LocalNetwork");
    }
    if (process.platform === "win32") {
      return shell.openExternal("ms-settings:windowsdefender");
    }
    return false;
  });

  ipcMain.handle("zhora:open-sharing-settings", () => {
    if (process.platform === "darwin") {
      return shell.openExternal("x-apple.systempreferences:com.apple.Sharing-Settings.extension");
    }
    if (process.platform === "win32") {
      return shell.openExternal("ms-settings:network-mobilehotspot");
    }
    return false;
  });

  ipcMain.handle("zhora:discover-stations", () => discoverDevices());

  ipcMain.handle("zhora:yandex-music-auth", async () => {
    const partition = "zhora-yandex-auth";
    const authSession = session.fromPartition(partition);
    try {
      await authSession.clearStorageData();
    } catch {
      // ignore cleanup errors
    }

    return new Promise((resolve) => {
      let settled = false;
      const done = (payload) => {
        if (settled) return;
        settled = true;
        resolve(payload);
      };

      const authWin = new BrowserWindow({
        width: 520,
        height: 680,
        title: "Вход в Яндекс Музыку",
        parent: mainWindow || undefined,
        modal: Boolean(mainWindow),
        autoHideMenuBar: true,
        backgroundColor: "#141210",
        webPreferences: {
          partition,
          nodeIntegration: false,
          contextIsolation: true,
        },
      });

      const tryCaptureUrl = async (targetUrl) => {
        if (settled || typeof targetUrl !== "string") return;
        const m = targetUrl.match(/[#?&]access_token=([^&]+)/i);
        if (!m || !m[1]) return;
        const oauthToken = decodeURIComponent(m[1]).trim();
        let sessionCookie = "";
        try {
          const cookies = await authSession.cookies.get({ domain: ".yandex.ru" });
          const pairs = [];
          for (const c of cookies || []) {
            if (c.name === "Session_id" || c.name === "sessionid2") {
              pairs.push(`${c.name}=${c.value}`);
            }
          }
          sessionCookie = pairs.join("; ");
        } catch {
          sessionCookie = "";
        }
        done({ ok: true, oauth_token: oauthToken, session_cookie: sessionCookie });
        if (!authWin.isDestroyed()) {
          authWin.close();
        }
      };

      const wc = authWin.webContents;
      wc.on("will-redirect", (_evt, url) => { tryCaptureUrl(url); });
      wc.on("did-redirect-navigation", (_evt, url) => { tryCaptureUrl(url); });
      wc.on("did-navigate", (_evt, url) => { tryCaptureUrl(url); });
      wc.on("did-navigate-in-page", (_evt, url) => { tryCaptureUrl(url); });

      authWin.on("closed", () => {
        done({ ok: false, canceled: true });
      });

      authWin.loadURL(
        "https://oauth.yandex.ru/authorize?response_type=token&client_id=23cabbbdc6cd418abb4b39c32c41195d"
      ).catch((err) => {
        done({ ok: false, error: String(err?.message || err) });
        if (!authWin.isDestroyed()) authWin.close();
      });
    });
  });

  ipcMain.handle("zhora:open-external", (_evt, url) => {
    if (typeof url === "string" && /^https?:\/\//i.test(url.trim())) {
      return shell.openExternal(url.trim());
    }
    return false;
  });

  ipcMain.handle("zhora:open-auth-window", async (_evt, opts = {}) => {
    const targetUrl = String(opts?.url || "").trim();
    if (!/^https?:\/\//i.test(targetUrl)) {
      return { ok: false, error: "Invalid URL" };
    }
    if (opts?.forceSystemBrowser) {
      await shell.openExternal(targetUrl);
      return { ok: true, mode: "external" };
    }
    const vpnSt = await fetchAppVpnStatus();
    if (!vpnSt?.active || !vpnSt?.proxy_url) {
      await shell.openExternal(targetUrl);
      return { ok: true, mode: "external" };
    }

    const partition = "persist:zhora-vpn-web";
    const webSession = session.fromPartition(partition);
    try {
      await webSession.setProxy({
        proxyRules: vpnSt.proxy_url,
        proxyBypassRules: "127.0.0.1,localhost,<local>",
      });
    } catch {
      await shell.openExternal(targetUrl);
      return { ok: true, mode: "external" };
    }

    const win = new BrowserWindow({
      width: 980,
      height: 740,
      title: String(opts?.title || "Станция Жора — вход"),
      parent: mainWindow || undefined,
      modal: false,
      autoHideMenuBar: true,
      backgroundColor: "#141210",
      webPreferences: {
        partition,
        nodeIntegration: false,
        contextIsolation: true,
        sandbox: true,
      },
    });

    const wc = win.webContents;
    try {
      wc.setUserAgent(wc.getUserAgent().replace(/\s*Electron\/[^\s]+/i, ""));
    } catch {
      // ignore UA errors
    }

    wc.setWindowOpenHandler(({ url: childUrl }) => {
      if (typeof childUrl === "string" && /^https?:\/\//i.test(childUrl)) {
        wc.loadURL(childUrl).catch(() => {});
      }
      return { action: "deny" };
    });

    wc.on("context-menu", (_event, params) => {
      const items = [];
      if (params?.selectionText) {
        items.push({ role: "copy", label: "Копировать" });
      }
      if (params?.isEditable) {
        items.push({ role: "paste", label: "Вставить" });
      }
      items.push({ role: "selectAll", label: "Выделить всё" });
      items.push({ type: "separator" });
      items.push({
        label: "Открыть в обычном браузере",
        click: () => {
          const cur = wc.getURL() || targetUrl;
          if (/^https?:\/\//i.test(cur)) shell.openExternal(cur);
        },
      });
      Menu.buildFromTemplate(items).popup({ window: win });
    });

    const closePrefix = String(opts?.closeOnUrlPrefix || "").trim();
    if (closePrefix) {
      let closing = false;
      wc.on("did-finish-load", () => {
        if (closing || win.isDestroyed()) return;
        const curUrl = wc.getURL() || "";
        if (curUrl.startsWith(closePrefix)) {
          closing = true;
          setTimeout(() => {
            if (!win.isDestroyed()) win.close();
          }, 900);
        }
      });
    }

    win.loadURL(targetUrl).catch(() => {});
    return { ok: true, mode: "proxied" };
  });

  ipcMain.handle("zhora:select-file", async (_evt, opts = {}) => {
    const res = await dialog.showOpenDialog(mainWindow, {
      title: opts.title || "Выбрать файл",
      properties: ["openFile"],
      filters: opts.filters || [],
    });
    if (res.canceled || !res.filePaths.length) return "";
    return res.filePaths[0];
  });

  ipcMain.handle("zhora:pick-text-file", async (_evt, opts = {}) => {
    const res = await dialog.showOpenDialog(mainWindow, {
      title: opts.title || "Выбрать файл",
      properties: ["openFile"],
      filters: opts.filters || [],
    });
    if (res.canceled || !res.filePaths.length) return { ok: false, canceled: true };
    const fp = res.filePaths[0];
    try {
      const stat = fs.statSync(fp);
      if (stat.size > 256 * 1024) {
        return { ok: false, error: "Файл слишком большой (максимум 256 КБ)." };
      }
      const content = fs.readFileSync(fp, "utf-8");
      return { ok: true, path: fp, name: path.basename(fp), content };
    } catch (err) {
      return { ok: false, error: String(err.message || err) };
    }
  });

  ipcMain.handle("zhora:save-text-file", async (_evt, payload = {}) => {
    const res = await dialog.showSaveDialog(mainWindow, {
      title: payload.title || "Сохранить файл",
      defaultPath: payload.defaultName || "config.json",
    });
    if (res.canceled || !res.filePath) return { ok: false };
    fs.writeFileSync(res.filePath, String(payload.content || ""), "utf-8");
    return { ok: true, path: res.filePath };
  });

  function resolveDownloadPath(rawPath) {
    if (typeof rawPath !== "string" || !rawPath.trim()) return "";
    const dlDir = path.resolve(app.getPath("downloads"));
    const target = path.resolve(rawPath.trim());
    const rel = path.relative(dlDir, target);
    if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) return "";
    if (!fs.existsSync(target) || !fs.statSync(target).isFile()) return "";
    return target;
  }

  ipcMain.handle("zhora:open-downloaded-installer", async (_evt, filePath) => {
    const resolved = resolveDownloadPath(filePath);
    if (!resolved) return { ok: false, error: "Файл установщика не найден в папке «Загрузки»." };
    const ext = path.extname(resolved).toLowerCase();
    if (!ALLOWED_INSTALLER_EXTS.has(ext)) {
      return { ok: false, error: "Неподдерживаемый тип файла." };
    }
    const err = await shell.openPath(resolved);
    return err ? { ok: false, error: err } : { ok: true };
  });

  ipcMain.handle("zhora:show-in-folder", (_evt, filePath) => {
    const resolved = resolveDownloadPath(filePath);
    if (!resolved) return { ok: false, error: "Файл не найден." };
    shell.showItemInFolder(resolved);
    return { ok: true };
  });

  ipcMain.handle("zhora:set-prefs", (_evt, prefs = {}) => {
    if (typeof prefs.minimizeToTray === "boolean") {
      minimizeToTray = prefs.minimizeToTray;
    }
    if (typeof prefs.donateUrl === "string" && /^https?:\/\//i.test(prefs.donateUrl.trim())) {
      const nextUrl = prefs.donateUrl.trim();
      donateUrl = nextUrl.replace(/\/+$/, "") === LEGACY_DONATE_PLACEHOLDER
        ? "https://zhora.pro/donate"
        : nextUrl;
    }
    if (typeof prefs.autoStart === "boolean") {
      try {
        if (process.platform === "linux") {
          setLinuxAutostart(prefs.autoStart);
        } else {
          app.setLoginItemSettings({ openAtLogin: prefs.autoStart });
        }
      } catch (err) {
        return { ok: false, error: String(err) };
      }
    }
    return { ok: true };
  });
}

app.whenReady().then(async () => {
  registerIpc();
  try {
    await startEngine();
  } catch (err) {
    dialog.showErrorBox(
      "Станция Жора — ошибка запуска",
      `Не удалось запустить фоновый движок:\n${err.message}`
    );
  }
  createWindow();
  try {
    createTray();
  } catch {
    // tray icon optional if headless
  }
});

app.on("activate", () => {
  if (mainWindow) mainWindow.show();
});

let quitCleanupDone = false;
app.on("before-quit", (event) => {
  if (!quitCleanupDone && engineProc) {
    event.preventDefault();
    quitCleanupDone = true;
    isQuitting = true;
    const timeout = new Promise((resolve) => setTimeout(resolve, 3500));
    Promise.race([
      callControl("POST", "/api/provision/router/restore"),
      timeout,
    ]).finally(() => {
      stopEngine();
      app.exit(0);
    });
    return;
  }
  isQuitting = true;
  stopEngine();
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin" && (!minimizeToTray || isQuitting)) {
    app.quit();
  }
});
