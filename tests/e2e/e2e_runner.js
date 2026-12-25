const { app, BrowserWindow, session } = require("electron");
const path = require("path");

const INDEX_HTML = path.resolve(__dirname, "..", "..", "desktop", "renderer", "index.html");
const PRELOAD_JS = path.resolve(__dirname, "preload_e2e.js");

const FORBIDDEN_PATTERNS = [
  /traceback/i,
  /winerror/i,
  /calledprocesserror/i,
  /attributeerror/i,
  /keyerror/i,
  /typeerror/i,
  /referenceerror/i,
  /\[object Object\]/,
  /\bundefined\b/,
  /вкладку «Колонка»/i,
];

function fail(msg) {
  console.error(`[E2E FAIL] ${msg}`);
  app.exit(1);
}

app.whenReady().then(async () => {
  // Isolate localStorage/session per E2E run
  const tmpUserData = process.env.ZHORA_E2E_USER_DATA;
  if (tmpUserData) {
    app.setPath("userData", tmpUserData);
  }
  await session.defaultSession.clearStorageData();

  const consoleErrors = [];
  const fatalErrors = [];

  const win = new BrowserWindow({
    show: false,
    width: 1280,
    height: 820,
    webPreferences: {
      preload: PRELOAD_JS,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });

  win.webContents.on("console-message", (_ev, level, message, line, sourceId) => {
    if (level >= 3) {
      // Ignore expected favicon/network noise only if unrelated
      consoleErrors.push(`${message} (${sourceId}:${line})`);
    }
  });
  win.webContents.on("render-process-gone", (_ev, details) => {
    fatalErrors.push(`render-process-gone: ${details.reason}`);
  });
  win.webContents.on("did-fail-load", (_ev, code, desc, url) => {
    fatalErrors.push(`did-fail-load ${code}: ${desc} (${url})`);
  });

  await win.loadFile(INDEX_HTML);

  const exec = (code) => win.webContents.executeJavaScript(code, true);

  // Install runtime error monitors inside renderer
  await exec(`
    window.__e2eErrors = [];
    window.addEventListener("error", (e) => window.__e2eErrors.push("onerror: " + (e.message || e.type)));
    window.addEventListener("unhandledrejection", (e) => window.__e2eErrors.push("unhandledrejection: " + (e.reason?.message || String(e.reason))));
  `);

  const runScenario = async (name, fn) => {
    console.log(`[E2E] Running: ${name}`);
    await fn();
    console.log(`[E2E] Passed:  ${name}`);
  };

  const checkVisibleTextClean = async (label) => {
    const texts = await exec(`
      (() => {
        const els = Array.from(document.querySelectorAll(".notice:not(.hidden), .toast, .cp-card-body, .wizard-body, .diag-report-result:not([hidden])"));
        return els.filter(el => el.offsetParent !== null).map(el => (el.innerText || "").trim()).filter(Boolean);
      })()
    `);
    for (const t of texts) {
      for (const re of FORBIDDEN_PATTERNS) {
        if (re.test(t)) {
          throw new Error(`Forbidden text (${re}) leaked in ${label}: ${t.slice(0, 240)}`);
        }
      }
    }
  };

  try {
    // Wait for init() to complete and open first-run wizard
    await exec(`
      new Promise((resolve, reject) => {
        const start = Date.now();
        const tick = () => {
          const ov = document.getElementById("setupWizardOverlay");
          if (ov && !ov.classList.contains("hidden") && window.ZHORA_WIZARD?.isOpen?.()) return resolve(true);
          if (Date.now() - start > 8000) return reject(new Error("Wizard did not auto-open on fresh start"));
          setTimeout(tick, 100);
        };
        tick();
      })
    `);

    // ---- Flow A: Fresh first-run onboarding (no speaker) ----
    await runScenario("Flow A: Step 1 hides Control Panel exit button", async () => {
      const state = await exec(`({
        exitHidden: document.getElementById("btnWizSkipToApp")?.classList.contains("hidden"),
        title: document.querySelector("#wizBody .wiz-title")?.textContent?.trim() || "",
      })`);
      if (!state.exitHidden) {
        throw new Error("Expected #btnWizSkipToApp to be hidden on fresh first run without speaker");
      }
      if (!state.title.includes("Жора")) {
        throw new Error("Unexpected Step 1 title: " + state.title);
      }
      await checkVisibleTextClean("step1-welcome");
    });

    await runScenario("Flow A: Step 1 -> Step 11 walk with empty inputs & invalid manual IP", async () => {
      // Walk through wizard steps clicking Next / verifying exit button stays hidden
      for (let i = 0; i < 16; i++) {
        const info = await exec(`({
          exitHidden: document.getElementById("btnWizSkipToApp")?.classList.contains("hidden"),
          hasManualIp: Boolean(document.getElementById("wizManualIp")),
          hasNext: Boolean(document.getElementById("wizNext") && !document.getElementById("wizNext").classList.contains("hidden")),
          nextDisabled: Boolean(document.getElementById("wizNext")?.disabled),
          secText: (document.getElementById("wizSecondary") && !document.getElementById("wizSecondary").classList.contains("hidden")) ? document.getElementById("wizSecondary").textContent.trim() : "",
          title: document.querySelector("#wizBody .wiz-title")?.textContent?.trim() || "",
        })`);
        if (!info.exitHidden) {
          throw new Error(`Expected #btnWizSkipToApp hidden at step '${info.title}'`);
        }
        await checkVisibleTextClean("wizard:" + info.title);

        if (info.hasManualIp) {
          // Reached discover_speaker with 0 speakers found!
          break;
        }
        // If AI Brain step has empty key and allows test or skip, make sure clicking next or picking option advances
        if (info.hasNext && !info.nextDisabled) {
          await exec(`document.getElementById("wizNext").click()`);
        } else if (info.secText) {
          await exec(`document.getElementById("wizSecondary").click()`);
        } else {
          // Wait briefly in case discover_speaker scan is in progress
          await new Promise((r) => setTimeout(r, 350));
          const scanning = await exec(`Boolean(document.getElementById("wizManualIp"))`);
          if (scanning) break;
          // Try clicking a first choice card if step requires selection
          const picked = await exec(`
            (() => {
              const btn = document.querySelector("#wizBody [data-region], #wizBody [data-wiz-tg], #wizBody [data-wiz-music]");
              if (btn) { btn.click(); return true; }
              return false;
            })()
          `);
          if (!picked) {
            await new Promise((r) => setTimeout(r, 500));
          }
        }
        await new Promise((r) => setTimeout(r, 220));
      }

      // Wait for scan to finish and show 0 speakers found + manual IP input
      await exec(`
        new Promise((resolve, reject) => {
          const start = Date.now();
          const tick = () => {
            if (document.getElementById("wizManualIp")) return resolve(true);
            if (Date.now() - start > 8000) return reject(new Error("Did not reach 0-speaker fallback with #wizManualIp"));
            setTimeout(tick, 150);
          };
          tick();
        })
      `);

      // Test invalid manual IPs ("abc", "999.999.1.1")
      for (const badIp of ["abc", "999.999.1.1"]) {
        const res = await exec(`
          (() => {
            const inp = document.getElementById("wizManualIp");
            inp.value = ${JSON.stringify(badIp)};
            document.getElementById("wizUseManualIp").click();
            const msg = document.getElementById("wizManualRes")?.textContent?.trim() || "";
            return { stillOnDiscover: Boolean(document.getElementById("wizManualIp")), msg };
          })()
        `);
        if (!res.stillOnDiscover || !res.msg.includes("IPv4")) {
          throw new Error(`Invalid IP '${badIp}' was not cleanly rejected: ${JSON.stringify(res)}`);
        }
      }

      // Click "Пропустить в Пункт управления"
      await exec(`document.getElementById("wizSecondary").click()`);
      await new Promise((r) => setTimeout(r, 300));
      const ovHidden = await exec(`document.getElementById("setupWizardOverlay").classList.contains("hidden")`);
      if (!ovHidden) throw new Error("Wizard did not close on skip to Control Panel");
    });

    // ---- Flow B: Control Panel with NO speaker connected ----
    await runScenario("Flow B: Topbar, mascot CTA & return to wizard shows exit button", async () => {
      const top = await exec(`({
        pill: document.getElementById("cpSpeakerPillText")?.textContent?.trim(),
        syncBtn: document.getElementById("btnTopSyncLabel")?.textContent?.trim(),
        mascotCta: document.getElementById("btnMascotAction")?.textContent?.trim(),
        mascotHidden: document.getElementById("btnMascotAction")?.classList.contains("hidden"),
      })`);
      if (top.pill !== "Колонка не подключена") throw new Error("Unexpected pill: " + top.pill);
      if (top.syncBtn !== "Подключить колонку") throw new Error("Unexpected top sync btn: " + top.syncBtn);
      if (top.mascotHidden || top.mascotCta !== "Найти колонку") throw new Error("Unexpected mascot CTA: " + JSON.stringify(top));

      // Clicking #btnTopSync opens wizard at discover_speaker AND #btnWizSkipToApp is now visible (wizDone=1)
      await exec(`document.getElementById("btnTopSync").click()`);
      await new Promise((r) => setTimeout(r, 300));
      const reopened = await exec(`({
        isOpen: window.ZHORA_WIZARD?.isOpen?.(),
        exitHidden: document.getElementById("btnWizSkipToApp")?.classList.contains("hidden"),
      })`);
      if (!reopened.isOpen) throw new Error("#btnTopSync did not open wizard when no speaker");
      if (reopened.exitHidden) throw new Error("Expected #btnWizSkipToApp visible when returning to wizard");
      await exec(`document.getElementById("btnWizSkipToApp").click()`);
      await new Promise((r) => setTimeout(r, 250));
    });

    await runScenario("Flow B: Speaker card has no sync/rollback when disconnected", async () => {
      await exec(`document.querySelector('[data-toggle-card="speaker"]').click()`);
      await new Promise((r) => setTimeout(r, 150));
      const sp = await exec(`({
        hasOpenWiz: Boolean(document.getElementById("spOpenWizard")),
        hasSync: Boolean(document.getElementById("spSyncNow")),
        hasRollback: Boolean(document.getElementById("btnSpRollback")),
      })`);
      if (!sp.hasOpenWiz) throw new Error("Missing #spOpenWizard inside disconnected speaker card");
      if (sp.hasSync || sp.hasRollback) throw new Error("Unexpected sync/rollback controls when no speaker connected");
      await checkVisibleTextClean("speaker-card");
    });

    await runScenario("Flow B: Quick Strip toggles work without false sync prompt", async () => {
      await exec(`document.getElementById("qKids").click()`);
      await exec(`
        new Promise((resolve, reject) => {
          const start = Date.now();
          const tick = () => {
            if (document.body.classList.contains("kids-theme")) return resolve(true);
            if (Date.now() - start > 4000) return reject(new Error("kids-theme not applied when #qKids toggled on"));
            setTimeout(tick, 50);
          };
          tick();
        })
      `);
      for (const id of ["qVpn", "qPc"]) {
        await exec(`document.getElementById(${JSON.stringify(id)}).click()`);
        await new Promise((r) => setTimeout(r, 150));
      }
      const after = await exec(`({
        kidsTheme: document.body.classList.contains("kids-theme"),
        syncBtn: document.getElementById("btnTopSyncLabel")?.textContent?.trim(),
      })`);
      if (!after.kidsTheme) throw new Error("kids-theme disappeared unexpectedly");
      if (after.syncBtn !== "Подключить колонку") throw new Error("Sync button flipped while no speaker: " + after.syncBtn);
      // Turn them back off to keep clean state
      await exec(`document.getElementById("qKids").click(); document.getElementById("qVpn").click(); document.getElementById("qPc").click();`);
      await new Promise((r) => setTimeout(r, 250));
    });

    await runScenario("Flow B: Open and exercise all 9 cards with empty/invalid inputs", async () => {
      // assistant
      await exec(`document.querySelector('[data-toggle-card="assistant"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      await checkVisibleTextClean("card-assistant");

      // llm (empty test)
      await exec(`document.querySelector('[data-toggle-card="llm"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      const llmMsg = await exec(`
        (() => {
          document.getElementById("cpTestLlm").click();
          return document.getElementById("cpResLlm")?.textContent?.trim() || "";
        })()
      `);
      if (!llmMsg.includes("API-ключ")) throw new Error("Empty LLM test did not show friendly guard: " + llmMsg);

      // vpn (invalid key parse)
      await exec(`document.querySelector('[data-toggle-card="vpn"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      await exec(`
        (() => {
          const inp = document.getElementById("cpVpnCfg");
          inp.value = "not-a-valid-vpn-key";
          inp.dispatchEvent(new Event("input", { bubbles: true }));
        })()
      `);
      await new Promise((r) => setTimeout(r, 600));
      await checkVisibleTextClean("card-vpn");

      // music (Yandex + Spotify empty test)
      await exec(`document.querySelector('[data-toggle-card="music"]').click()`);
      await new Promise((r) => setTimeout(r, 150));
      await exec(`document.querySelector('[data-mtab="spotify"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      const spMsg = await exec(`
        (() => {
          document.getElementById("cpTestSp").click();
          return document.getElementById("cpResSp")?.textContent?.trim() || "";
        })()
      `);
      if (!spMsg.includes("Client ID")) throw new Error("Empty Spotify test did not show friendly guard: " + spMsg);

      // telegram (empty connect)
      await exec(`document.querySelector('[data-toggle-card="telegram"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      const tgMsg = await exec(`
        (() => {
          document.getElementById("cpTgConnect").click();
          return document.getElementById("cpResTg")?.textContent?.trim() || "";
        })()
      `);
      if (!tgMsg.includes("токен")) throw new Error("Empty Telegram connect did not show friendly guard: " + tgMsg);

      // calendar (invalid URL)
      await exec(`document.querySelector('[data-toggle-card="calendar"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      await exec(`
        (() => {
          document.getElementById("cpCalNewUrl").value = "ftp://bad";
          document.getElementById("cpCalAddBtn").click();
        })()
      `);
      await new Promise((r) => setTimeout(r, 200));
      await checkVisibleTextClean("card-calendar");

      // tracker (empty test)
      await exec(`document.querySelector('[data-toggle-card="tracker"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      const trkMsg = await exec(`
        (() => {
          document.getElementById("cpTrkTest").click();
          return document.getElementById("cpResTrk")?.textContent?.trim() || "";
        })()
      `);
      if (!trkMsg.includes("ID организации")) throw new Error("Empty Tracker test did not show friendly guard: " + trkMsg);

      // gitlab (empty save without check & empty test)
      await exec(`document.querySelector('[data-toggle-card="gitlab"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      await exec(`document.getElementById("cpGlSaveNoCheck").click()`);
      await new Promise((r) => setTimeout(r, 150));
      const glBadge = await exec(`document.querySelector('[data-card-badge="gitlab"]')?.textContent?.trim()`);
      if (glBadge !== "Выключен") throw new Error("GitLab enabled with empty fields! Badge=" + glBadge);
      const glMsg = await exec(`
        (() => {
          document.getElementById("cpGlTest").click();
          return document.getElementById("cpResGl")?.textContent?.trim() || "";
        })()
      `);
      if (!glMsg.includes("GitLab")) throw new Error("Empty GitLab test did not show friendly guard: " + glMsg);

      // pc
      await exec(`document.querySelector('[data-toggle-card="pc"]').click()`);
      await new Promise((r) => setTimeout(r, 120));
      await checkVisibleTextClean("card-pc");
    });

    await runScenario("Flow B: Diagnostics dialog, logs, clear, copy & report preview", async () => {
      await exec(`document.getElementById("menuOpenDiag").click()`);
      await new Promise((r) => setTimeout(r, 250));
      const open = await exec(`Boolean(document.getElementById("diagDialog")?.open)`);
      if (!open) throw new Error("Diagnostics dialog did not open");

      await exec(`document.querySelector('[data-diag-tab="services"]').click()`);
      await new Promise((r) => setTimeout(r, 200));
      await exec(`document.querySelector('[data-diag-tab="logs"]').click()`);
      await new Promise((r) => setTimeout(r, 200));
      await exec(`document.getElementById("btnClearLogs").click()`);
      await new Promise((r) => setTimeout(r, 150));

      // Report preview with no speaker connected
      await exec(`document.getElementById("btnSendDiagReport").click()`);
      await exec(`
        new Promise((resolve, reject) => {
          const start = Date.now();
          const tick = () => {
            const btn = document.getElementById("btnConfirmSendReport");
            const txt = document.getElementById("diagReportPreview")?.textContent || "";
            if (btn && !btn.disabled && txt.includes("{")) return resolve(true);
            if (Date.now() - start > 5000) return reject(new Error("Report preview did not load: " + txt));
            setTimeout(tick, 100);
          };
          tick();
        })
      `);
      await checkVisibleTextClean("diag-report-preview");
      await exec(`document.getElementById("btnCloseDiag").click()`);
      await new Promise((r) => setTimeout(r, 250));
    });

    await runScenario("Flow B: Reload keeps user in Control Panel (does not bounce to wizard)", async () => {
      await win.webContents.reload();
      await new Promise((r) => setTimeout(r, 800));
      const ovHidden = await exec(`document.getElementById("setupWizardOverlay")?.classList.contains("hidden")`);
      if (!ovHidden) throw new Error("Reload unexpectedly bounced user back into wizard after skipping to Control Panel");
    });

    // Check runtime errors
    const pageErrors = await exec(`window.__e2eErrors || []`);
    if (fatalErrors.length) throw new Error("Fatal Electron errors: " + fatalErrors.join(" | "));
    if (pageErrors.length) throw new Error("Renderer errors: " + pageErrors.join(" | "));
    if (consoleErrors.length) throw new Error("Console errors: " + consoleErrors.join(" | "));

    console.log("[E2E] ALL SCENARIOS PASSED");
    app.exit(0);
  } catch (err) {
    fail(err?.stack || String(err));
  }
});
