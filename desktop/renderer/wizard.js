(() => {
  "use strict";

  const B = () => window.ZHORA_WIZARD_BRIDGE;

  const POSE_BASE = "../assets/mascot";
  const POSES = [
    "welcome",
    "map",
    "brain",
    "shield",
    "music",
    "telegram",
    "engineer",
    "party",
    "troubleshoot",
  ];

  // Preload all 9 mascot poses so transitions feel instant
  function preloadPoses() {
    for (const p of POSES) {
      const img = new Image();
      img.src = `${POSE_BASE}/${p}.png`;
    }
  }

  const CHAPTERS = [
    { id: "intro", label: "Знакомство", steps: ["welcome", "location"] },
    { id: "about", label: "Возможности", steps: ["showcase"] },
    { id: "core", label: "Сеть и мозги", steps: ["region_vpn", "ai_brain"] },
    { id: "addons", label: "Музыка и фишки", steps: ["music", "telegram", "integrations"] },
    { id: "speaker", label: "Колонка", steps: ["station_mode", "preflight", "discover_speaker", "flash_speaker"] },
  ];

  const STEPS = [
    "welcome",
    "location",
    "showcase",
    "region_vpn",
    "ai_brain",
    "music",
    "telegram",
    "integrations",
    "station_mode",
    "preflight",
    "discover_speaker",
    "flash_speaker",
  ];

  const CITY_TIMEZONES = [
    { city: "Москва", tz: "Europe/Moscow", admin1: "Москва", country: "Россия" },
    { city: "Санкт-Петербург", tz: "Europe/Moscow", admin1: "Санкт-Петербург", country: "Россия" },
    { city: "Екатеринбург", tz: "Asia/Yekaterinburg", admin1: "Свердловская область", country: "Россия" },
    { city: "Новосибирск", tz: "Asia/Novosibirsk", admin1: "Новосибирская область", country: "Россия" },
    { city: "Казань", tz: "Europe/Moscow", admin1: "Татарстан", country: "Россия" },
    { city: "Краснодар", tz: "Europe/Moscow", admin1: "Краснодарский край", country: "Россия" },
    { city: "Владивосток", tz: "Asia/Vladivostok", admin1: "Приморский край", country: "Россия" },
    { city: "Алматы", tz: "Asia/Almaty", admin1: "Алматы", country: "Казахстан" },
    { city: "Минск", tz: "Europe/Minsk", admin1: "Минск", country: "Беларусь" },
    { city: "Тбилиси", tz: "Asia/Tbilisi", admin1: "Тбилиси", country: "Грузия" },
  ];

  const PERSONA_CARDS = [
    { id: "friendly", title: "Дружелюбный", desc: "Тёплый и живой помощник на каждый день" },
    { id: "witty", title: "С юмором", desc: "Лёгкие шутки и остроумные ответы" },
    { id: "concise", title: "По делу", desc: "Коротко, чётко и без лишней воды" },
    { id: "formal", title: "Деловой", desc: "Вежливо и спокойно, как секретарь" },
  ];

  let curIdx = 0;
  let isOpen = false;
  let wizardFromControlPanel = false;
  let currentPose = "welcome";
  let lastSpeech = "";
  let inRussia = null; // true | false | null
  let musicChoice = "spotify"; // spotify | yandex | apple
  let tgChoice = null; // true | false | null
  let aiPick = "gemini"; // gemini | deepseek | openai | openrouter | groq | custom
  let discoveredSpeakers = [];
  let scanBusy = false;
  let scanError = "";
  let selectedSpeaker = null;
  let flashPollTimer = null;
  let flashStarted = false;
  let flashStarting = false;
  let flashStandStartedAt = 0;
  let flashStandReadyAt = 0;
  let flashRouterApplied = false;
  let flashCleanupDone = false;
  let flashResetModelOverride = "";
  let flashRouterFormOpen = false;
  let flashForceResetGuide = false;
  let flashHotspotInfo = null;
  let flashHotspotStarting = false;
  let flashHotspotError = "";
  let flashHotspotAutoTried = false;
  let flashHotspotStopped = false;
  let flashHotspotFallbackNpcap = false;
  let flashLastRenderedHtml = "";
  let flashEthNpcapState = "";
  let flashEthNpcapError = "";
  let flashEthNpcapOpenUrl = "";
  let flashExpertOpen = false;
  let flashStuckOpen = false;
  let flashRtrUserDraft = "admin";
  let flashRtrPassDraft = "";
  let spotifyOAuthTimer = null;
  let tgPollTimer = null;
  let locSearchTimer = null;
  let locClockTimer = null;
  let beforeNextStep = null;
  let openIntegrations = new Set();
  let calProvider = "google";
  let calAddOpen = false;
  let trkClientIdDraft = "";
  let trkEditing = false;
  let trkDisplayName = "";
  let glEditing = false;
  let glDisplayName = "";
  let flashLastStand = null;
  let flashLastJob = null;
  let flashLastError = "";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  const EYE_OPEN_SVG = `<svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>`;
  const EYE_OFF_SVG = `<svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-6.5 0-10-7-10-7a20.8 20.8 0 0 1 5.06-5.94"/><path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c6.5 0 10 7 10 7a20.8 20.8 0 0 1-3.17 4.49"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="2" y1="2" x2="22" y2="22"/></svg>`;

  function secretInputHtml({ id, placeholder = "", value = "", autocomplete = "off" }) {
    return `<div class="input-row">
      <input type="password" id="${esc(id)}" placeholder="${esc(placeholder)}" value="${esc(value)}" autocomplete="${esc(autocomplete)}" />
      <button type="button" class="btn icon-btn wiz-eye-btn" data-wiz-eye="${esc(id)}" title="Показать или скрыть" aria-label="Показать или скрыть" aria-pressed="false">${EYE_OPEN_SVG}</button>
    </div>`;
  }

  function userName() {
    const raw = (B()?.getConfig()?.assistant?.user_name || "").trim();
    return raw ? raw : "";
  }

  function greetPrefix() {
    const n = userName();
    return n ? `${n}, ` : "";
  }

  function setMascot(pose, speech, mood = "warm") {
    const img = $("#wizMascotImg");
    const aura = $("#wizMascotAura");
    const txt = $("#wizSpeechText");

    if (aura) {
      aura.classList.remove("mood-warm", "mood-cyan", "mood-ok", "mood-warn");
      aura.classList.add(`mood-${mood}`);
    }
    if (img && pose && currentPose !== pose) {
      currentPose = pose;
      img.classList.add("is-swapping");
      setTimeout(() => {
        img.src = `${POSE_BASE}/${pose}.png`;
        img.onload = () => img.classList.remove("is-swapping");
        setTimeout(() => img.classList.remove("is-swapping"), 260);
      }, 110);
    }
    if (txt && typeof speech === "string" && speech !== lastSpeech) {
      lastSpeech = speech;
      txt.textContent = speech;
    }
  }

  function clearTimers() {
    if (flashPollTimer) {
      clearInterval(flashPollTimer);
      flashPollTimer = null;
    }
    if (spotifyOAuthTimer) {
      clearInterval(spotifyOAuthTimer);
      spotifyOAuthTimer = null;
    }
    if (tgPollTimer) {
      clearInterval(tgPollTimer);
      tgPollTimer = null;
    }
    if (locSearchTimer) {
      clearTimeout(locSearchTimer);
      locSearchTimer = null;
    }
    if (locClockTimer) {
      clearInterval(locClockTimer);
      locClockTimer = null;
    }
  }

  function isFlashLocked() {
    if (STEPS[curIdx] !== "flash_speaker") return false;
    return Boolean(
      flashStarting
      || flashLastJob?.state === "running"
      || (flashLastStand?.factory_ota_active && !flashLastStand?.adb_detected)
    );
  }

  function updateChaptersLockState() {
    const locked = isFlashLocked();
    $$("[data-wiz-ch]").forEach((btn) => {
      btn.disabled = locked;
    });
  }

  function renderChapters(stepId) {
    const chWrap = $("#wizChapters");
    if (!chWrap) return;
    const activeChIdx = CHAPTERS.findIndex((c) => c.steps.includes(stepId));
    const locked = isFlashLocked();
    chWrap.innerHTML = CHAPTERS.map((ch, idx) => {
      const cls = idx < activeChIdx ? "done" : idx === activeChIdx ? "active" : "";
      return `<button type="button" class="wiz-chapter ${cls}" data-wiz-ch="${ch.steps[0]}" title="${esc(ch.label)}"${locked ? " disabled" : ""}>
        <span class="wiz-ch-dot" aria-hidden="true"></span>
        <span>${esc(ch.label)}</span>
      </button>`;
    }).join("");
    $$("[data-wiz-ch]", chWrap).forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (isFlashLocked()) return;
        const target = btn.dataset.wizCh;
        const tIdx = STEPS.indexOf(target);
        if (tIdx >= 0 && tIdx !== curIdx) {
          await saveSilently();
          goToStep(target);
        }
      });
    });

    const fill = $("#wizProgressFill");
    if (fill) {
      const pct = Math.round(((curIdx + 1) / STEPS.length) * 100);
      fill.style.width = `${Math.max(6, Math.min(100, pct))}%`;
    }
    const meta = $("#wizStepMeta");
    const chName = activeChIdx >= 0 ? CHAPTERS[activeChIdx].label : "Настройка";
    if (meta) {
      meta.textContent = `${chName} · Шаг ${curIdx + 1} из ${STEPS.length}`;
    }
  }

  async function saveSilently() {
    const br = B();
    if (!br) return;
    try {
      await br.saveConfig(false, true);
    } catch {
      // ignore transient save errors inside wizard
    }
  }

  function setFooter({ prevVisible = true, prevText = "← Назад", secText = "", secHandler = null, nextText = "Далее →", nextDisabled = false, nextVisible = true }) {
    const prev = $("#wizPrev");
    const sec = $("#wizSecondary");
    const next = $("#wizNext");
    if (prev) {
      prev.classList.toggle("hidden", !prevVisible);
      prev.textContent = prevText;
    }
    if (sec) {
      sec.classList.toggle("hidden", !secText);
      sec.textContent = secText;
      sec.onclick = secHandler || null;
    }
    if (next) {
      next.classList.toggle("hidden", !nextVisible);
      next.textContent = nextText;
      next.disabled = Boolean(nextDisabled);
    }
  }

  function updateExitButtonVisibility() {
    const exitBtn = $("#btnWizSkipToApp");
    if (!exitBtn) return;
    const stepId = STEPS[curIdx] || "welcome";
    const jobState = flashLastJob?.state || "";
    const isFlashing = stepId === "flash_speaker" && jobState !== "done";
    // Never show "В Пункт управления →" during onboarding or while actively flashing a speaker.
    exitBtn.classList.toggle("hidden", !wizardFromControlPanel || isFlashing);
  }

  function open(startStepId = "welcome", opts = {}) {
    const br = B();
    if (!br) return;
    const cfg = br.getConfig() || {};
    preloadPoses();
    wizardFromControlPanel = Boolean(opts?.fromControlPanel);

    // Reset transient speaker discovery and flash state on every open
    flashStarted = false;
    flashStarting = false;
    flashStandStartedAt = 0;
    flashStandReadyAt = 0;
    flashCleanupDone = false;
    flashForceResetGuide = false;
    flashRouterFormOpen = false;
    flashHotspotInfo = null;
    flashHotspotStarting = false;
    flashHotspotError = "";
    flashHotspotAutoTried = false;
    flashHotspotStopped = false;
    flashHotspotFallbackNpcap = false;
    flashLastRenderedHtml = "";
    flashEthNpcapState = "";
    flashEthNpcapError = "";
    flashEthNpcapOpenUrl = "";
    flashExpertOpen = false;
    flashStuckOpen = false;
    flashRtrUserDraft = "admin";
    flashRtrPassDraft = "";
    flashLastError = "";
    flashLastJob = null;
    flashLastStand = null;
    discoveredSpeakers = [];
    selectedSpeaker = null;

    // Initialize smart defaults from current config
    if (inRussia === null) {
      if (cfg?.station?.vpn_enabled) inRussia = true;
      else if (String(cfg?.assistant?.city || "").toLowerCase().includes("алмат") || String(cfg?.assistant?.city || "").toLowerCase().includes("минск") || String(cfg?.assistant?.city || "").toLowerCase().includes("тбилиси")) {
        inRussia = false;
      } else {
        inRussia = null;
      }
    }
    if (cfg?.spotify?.enabled) musicChoice = "spotify";
    else musicChoice = "yandex";

    if (tgChoice === null) {
      tgChoice = cfg?.telegram_bot?.enabled ? true : null;
    }
    aiPick = typeof window.detectZhoraLlmPreset === "function"
      ? window.detectZhoraLlmPreset(cfg?.llm)
      : (cfg?.llm?.provider === "openai_compatible" ? "custom" : "gemini");

    const idx = STEPS.indexOf(startStepId);
    curIdx = idx >= 0 ? idx : 0;
    isOpen = true;
    const ov = $("#setupWizardOverlay");
    ov?.classList.remove("hidden");
    updateExitButtonVisibility();
    renderCurrentStep();
  }

  function stopFlashStandIfNeeded(reason = "wizard_leave") {
    if (flashLastJob?.state === "running") return;
    const needStandStop = Boolean(flashStarted || flashStarting || flashLastStand?.running);
    const needHotspotStop = Boolean(flashHotspotInfo && !flashHotspotInfo.already_on);
    if (!needStandStop && !needHotspotStop) return;
    const br = B();
    flashStarted = false;
    flashStarting = false;
    flashLastStand = null;
    if (needHotspotStop) {
      flashHotspotInfo = null;
      br?.api("POST", "/api/provision/hotspot/stop", {}).catch(() => {});
    }
    if (needStandStop) {
      br?.api("POST", "/api/provision/stand/stop", { restore_router: true, reason }).catch(() => {});
    }
  }

  function close({ markDone = false } = {}) {
    clearTimers();
    stopFlashStandIfNeeded(markDone ? "wizard_done" : "wizard_close");
    isOpen = false;
    $("#setupWizardOverlay")?.classList.add("hidden");
    if (markDone) {
      try {
        localStorage.setItem("zhora_wizard_done", "1");
        localStorage.removeItem("zhora_wizard_step");
      } catch {}
    }
    B()?.openControlCenter?.();
  }

  function goToStep(stepId) {
    const idx = STEPS.indexOf(stepId);
    if (idx < 0) return;
    if (STEPS[curIdx] === "flash_speaker" && stepId !== "flash_speaker") {
      stopFlashStandIfNeeded("wizard_step_change");
    }
    clearTimers();
    curIdx = idx;
    renderCurrentStep();
  }

  function nextStep() {
    if (curIdx < STEPS.length - 1) {
      clearTimers();
      curIdx += 1;
      renderCurrentStep();
    } else {
      close({ markDone: true });
    }
  }

  function prevStep() {
    if (curIdx > 0) {
      if (STEPS[curIdx] === "flash_speaker") {
        stopFlashStandIfNeeded("wizard_prev_step");
      }
      clearTimers();
      curIdx -= 1;
      renderCurrentStep();
    }
  }

  // ---------------- Step Renderers ----------------

  function renderCurrentStep() {
    beforeNextStep = null;
    updateExitButtonVisibility();
    const stepId = STEPS[curIdx] || "welcome";
    if (!wizardFromControlPanel) {
      try {
        localStorage.setItem("zhora_wizard_step", stepId === "flash_speaker" ? "discover_speaker" : stepId);
      } catch {}
    }
    renderChapters(stepId);
    const body = $("#wizBody");
    if (!body) return;
    body.scrollTop = 0;

    switch (stepId) {
      case "welcome": renderWelcome(body); break;
      case "location": renderLocation(body); break;
      case "showcase": renderShowcase(body); break;
      case "ai_brain": renderAiBrain(body); break;
      case "region_vpn": renderRegionVpn(body); break;
      case "music": renderMusic(body); break;
      case "telegram": renderTelegram(body); break;
      case "integrations": renderIntegrations(body); break;
      case "station_mode": renderStationMode(body); break;
      case "preflight": renderPreflight(body); break;
      case "discover_speaker": renderDiscoverSpeaker(body); break;
      case "flash_speaker": renderFlashSpeaker(body); break;
      default: renderWelcome(body); break;
    }
    body.querySelector(".wiz-inner")?.classList.add("is-entering");
  }

  function renderWelcome(body) {
    const br = B();
    const cfg = br.getConfig();
    const nameVal = cfg?.assistant?.user_name || "";
    const curStyle = cfg?.assistant?.persona_style || "friendly";
    const curVoice = cfg?.assistant?.voice || "ermil";
    const kidsMode = Boolean(cfg?.assistant?.kids_mode);
    const speech = nameVal
      ? `Привет, ${nameVal}! Приятно познакомиться. Выбери, какой характер и голос тебе ближе — и погнали дальше.`
      : "Привет! Я Жора — твой умный помощник для Яндекс Станции. Давай познакомимся! Как тебя называть?";
    setMascot(kidsMode ? "shield" : "welcome", speech, kidsMode ? "ok" : "warm");

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Знакомство</div>
      <h1 class="wiz-title">Привет! Я Жора</h1>
      <p class="wiz-lead">Превращу твою Яндекс Станцию в умного собеседника с любимой музыкой, заметками и Telegram — без консоли и сложных настроек.</p>

      <div class="wiz-card">
        <div class="wiz-card-title">Как тебя зовут?</div>
        <input type="text" id="wizUserName" class="wiz-input-lg" placeholder="Например: Алекс" value="${esc(nameVal)}" autocomplete="off" />
      </div>

      <div class="wiz-card">
        <div class="wiz-card-title">Какой у меня будет характер?</div>
        <div class="wiz-persona-grid">
          ${PERSONA_CARDS.map((p) => `
            <button type="button" class="wiz-persona-card ${curStyle === p.id ? "active" : ""}" data-wiz-persona="${p.id}">
              <strong>${esc(p.title)}</strong>
              <span>${esc(p.desc)}</span>
            </button>
          `).join("")}
        </div>
      </div>

      <div class="wiz-card">
        <div class="field" style="margin:0">
          <label for="wizVoiceSel">Голос озвучки</label>
          <select id="wizVoiceSel">
            ${br.VOICE_OPTIONS.map(([v, l]) => `<option value="${esc(v)}" ${v === curVoice ? "selected" : ""}>${esc(l)}</option>`).join("")}
          </select>
        </div>
      </div>

      <div class="wiz-card wiz-toggle-card ${kidsMode ? "is-on" : ""}" id="wizKidsCard">
        <label class="wiz-toggle-row" for="wizKidsMode">
          <div class="wiz-toggle-copy">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <span class="wiz-card-title" style="margin:0">Детский режим</span>
              <span class="wiz-pill ok">0+ Безопасно</span>
            </div>
            <p>Фильтрует мат, контент 18+, насилие и любые опасные темы — Жора отвечает бережно и по-доброму.</p>
          </div>
          <input type="checkbox" class="toggle" id="wizKidsMode" ${kidsMode ? "checked" : ""} aria-label="Включить детский режим" />
        </label>
      </div>
    </div>`;

    const nameInp = $("#wizUserName", body);
    nameInp?.addEventListener("input", () => {
      const v = nameInp.value.trim();
      br.setConfigPath("assistant.user_name", v);
      const isKids = Boolean($("#wizKidsMode", body)?.checked);
      setMascot(
        isKids ? "shield" : "welcome",
        v
          ? `Привет, ${v}! Крутое имя. Выбери, как мне лучше общаться и звучать.`
          : "Привет! Я Жора — твой умный помощник для Яндекс Станции. Давай познакомимся!",
        isKids ? "ok" : "warm"
      );
    });
    $$("[data-wiz-persona]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        $$("[data-wiz-persona]", body).forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        br.setConfigPath("assistant.persona_style", btn.dataset.wizPersona);
      });
    });
    $("#wizVoiceSel", body)?.addEventListener("change", (e) => {
      br.setConfigPath("assistant.voice", e.target.value);
    });
    $("#wizKidsMode", body)?.addEventListener("change", (e) => {
      const on = Boolean(e.target.checked);
      br.setConfigPath("assistant.kids_mode", on);
      if (on) {
        br.setConfigPath("assistant.allow_profanity_mirror", false);
      }
      $("#wizKidsCard", body)?.classList.toggle("is-on", on);
      const v = (nameInp?.value || "").trim();
      if (on) {
        setMascot("shield", "Включил детский режим! Буду общаться бережно и не пропущу ничего лишнего.", "ok");
      } else {
        setMascot(
          "welcome",
          v
            ? `Привет, ${v}! Выбери, как мне лучше общаться и звучать.`
            : "Привет! Я Жора — твой умный помощник для Яндекс Станции. Выбери, как мне лучше общаться.",
          "warm"
        );
      }
    });

    setFooter({ prevVisible: false, nextText: "Погнали дальше →" });
  }

  function renderLocation(body) {
    const br = B();
    const cfg = br.getConfig();
    const cityVal = (cfg?.assistant?.city || "Москва").trim();
    const tzVal = (cfg?.assistant?.timezone || "Europe/Moscow").trim();

    let pcTz = "";
    try {
      pcTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch {
      pcTz = "";
    }
    const showPcTzBtn = Boolean(pcTz && br.formatTimeInZone(pcTz) && pcTz !== tzVal);

    let verifiedCity = cityVal;
    let lastSearchSeq = 0;
    let lastResults = [];

    const initClock = br.formatTimeInZone(tzVal);
    const initClockText = initClock ? `Сейчас: ${initClock.time} · ${initClock.weekday}` : "";

    setMascot(
      "map",
      `${greetPrefix()}где ты живёшь? Выбери город из подсказок — я проверю его на карте и сам подставлю верное время.`,
      "cyan"
    );

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Локация и время</div>
      <h1 class="wiz-title">Где ты находишься?</h1>
      <p class="wiz-lead">Начни вводить название города — я проверю его по карте мира для точной погоды, утреннего плана и будильников.</p>

      <div class="wiz-card">
        <div class="wiz-card-head">
          <span class="wiz-card-title" style="margin:0">Твой город</span>
          <span class="wiz-pill ${verifiedCity ? "ok" : ""}" id="wizCityBadge">${verifiedCity ? `✓ ${esc(verifiedCity)}` : "Выбери из списка"}</span>
        </div>
        <div class="wiz-city-search-wrap">
          <input type="text" id="wizCityInp" class="wiz-input-lg" placeholder="Начни вводить название города…" value="${esc(cityVal)}" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="wizCitySuggest" />
          <div class="wiz-city-suggest hidden" id="wizCitySuggest" role="listbox"></div>
        </div>
        <div class="wiz-city-hint hidden" id="wizCityHint"></div>
        <div class="wiz-city-chips">
          ${CITY_TIMEZONES.map((c) => `
            <button type="button" class="wiz-chip ${cityVal.toLowerCase() === c.city.toLowerCase() ? "active" : ""}" data-wiz-city="${esc(c.city)}" data-wiz-tz="${esc(c.tz)}" data-wiz-admin1="${esc(c.admin1 || "")}" data-wiz-country="${esc(c.country || "")}">${esc(c.city)}</button>
          `).join("")}
        </div>
      </div>

      <div class="wiz-card">
        <div class="wiz-card-head">
          <label class="wiz-card-title" for="wizTzSel" style="margin:0">Время и часовой пояс</label>
          <span class="wiz-tz-clock ${initClockText ? "" : "hidden"}" id="wizTzClock">${esc(initClockText)}</span>
        </div>
        <select id="wizTzSel">
          ${br.buildTimezoneOptionsHtml(tzVal)}
        </select>
        <div class="wiz-tz-meta">
          <span class="muted small">Подставляется автоматически при выборе города. Сверь время выше со своими часами — если совпадает, всё настроено верно.</span>
          ${showPcTzBtn ? `<button type="button" class="wiz-pc-tz-btn" id="wizUsePcTz">🕒 По часам этого ПК</button>` : ""}
        </div>
      </div>
    </div>`;

    const cityInp = $("#wizCityInp", body);
    const suggestEl = $("#wizCitySuggest", body);
    const badgeEl = $("#wizCityBadge", body);
    const hintEl = $("#wizCityHint", body);
    const tzSel = $("#wizTzSel", body);
    const clockEl = $("#wizTzClock", body);
    const pcTzBtn = $("#wizUsePcTz", body);

    function setBadge(text, tone = "") {
      if (!badgeEl) return;
      badgeEl.className = "wiz-pill" + (tone ? ` ${tone}` : "");
      badgeEl.textContent = text;
    }

    function setHint(text, tone = "warn") {
      if (!hintEl) return;
      if (!text) {
        hintEl.className = "wiz-city-hint hidden";
        hintEl.textContent = "";
        return;
      }
      hintEl.className = `wiz-city-hint ${tone}`;
      hintEl.textContent = text;
    }

    function shakeInput() {
      if (!cityInp) return;
      cityInp.classList.remove("is-invalid");
      void cityInp.offsetWidth;
      cityInp.classList.add("is-invalid");
    }

    function clearInvalid() {
      cityInp?.classList.remove("is-invalid");
    }

    function hideSuggest() {
      suggestEl?.classList.add("hidden");
      cityInp?.setAttribute("aria-expanded", "false");
    }

    function updateClock(tz) {
      if (!clockEl) return;
      const info = br.formatTimeInZone(tz);
      if (info) {
        clockEl.textContent = `Сейчас: ${info.time} · ${info.weekday}`;
        clockEl.classList.remove("hidden");
      } else {
        clockEl.classList.add("hidden");
      }
    }

    function ensureTzOption(tz) {
      if (!tzSel || !tz) return;
      const exists = Array.from(tzSel.options).some((opt) => opt.value === tz);
      if (!exists) {
        tzSel.innerHTML = br.buildTimezoneOptionsHtml(tz);
      }
      tzSel.value = tz;
    }

    function highlightChip(name) {
      const nl = String(name || "").trim().toLowerCase();
      $$("[data-wiz-city]", body).forEach((x) => {
        x.classList.toggle("active", x.dataset.wizCity.toLowerCase() === nl);
      });
    }

    function applyVerifiedCity(item, { announce = true } = {}) {
      const name = String(item?.name || "").trim();
      const country = String(item?.country || "").trim();
      const tz = String(item?.timezone || "").trim();
      if (!name) return;

      verifiedCity = name;
      clearInvalid();
      setHint("");
      hideSuggest();
      if (cityInp) cityInp.value = name;
      highlightChip(name);
      setBadge(country ? `✓ ${name} · ${country}` : `✓ ${name}`, "ok");
      br.setConfigPath("assistant.city", name);

      if (tz) {
        ensureTzOption(tz);
        br.setConfigPath("assistant.timezone", tz);
        updateClock(tz);
        if (pcTzBtn) {
          pcTzBtn.classList.toggle("hidden", !pcTz || pcTz === tz);
        }
      }

      if (announce) {
        const tm = br.formatTimeInZone(tz || tzSel?.value || tzVal);
        const timePhrase = tm ? ` Сейчас там ${tm.time} (${tm.weekday}).` : "";
        setMascot("map", `Отлично, ${name}! Проверил на карте —${timePhrase} Погода и напоминания будут точными.`, "cyan");
      }
    }

    function renderSuggestions(items) {
      lastResults = Array.isArray(items) ? items : [];
      if (!suggestEl || !lastResults.length) {
        hideSuggest();
        return;
      }
      suggestEl.innerHTML = lastResults.map((r, i) => {
        const meta = [r.admin1, r.country].filter(Boolean).join(", ");
        const tm = br.formatTimeInZone(r.timezone);
        const tmText = tm ? `Сейчас ${tm.time}` : "";
        return `<button type="button" class="wiz-city-opt" role="option" data-city-idx="${i}">
          <div class="wiz-city-opt-main">
            <strong>${esc(r.name)}</strong>
            ${meta ? `<span>${esc(meta)}</span>` : ""}
          </div>
          ${tmText ? `<span class="wiz-city-opt-time">${esc(tmText)}</span>` : ""}
        </button>`;
      }).join("");
      suggestEl.classList.remove("hidden");
      cityInp?.setAttribute("aria-expanded", "true");

      $$("[data-city-idx]", suggestEl).forEach((btn) => {
        btn.addEventListener("mousedown", (e) => {
          e.preventDefault();
          const idx = Number(btn.dataset.cityIdx);
          if (Number.isInteger(idx) && lastResults[idx]) {
            applyVerifiedCity(lastResults[idx]);
          }
        });
      });
    }

    async function fetchCities(rawQuery) {
      const q = String(rawQuery || "").trim();
      const seq = ++lastSearchSeq;
      if (q.length < 2) {
        lastResults = [];
        hideSuggest();
        return { ok: true, results: [], offline: false, seq };
      }
      setBadge("Поиск…", "amber");
      try {
        const res = await br.api("GET", `/api/geo/search?q=${encodeURIComponent(q)}`);
        return { ...(res || {}), seq };
      } catch {
        return { ok: false, results: [], offline: true, seq };
      }
    }

    cityInp?.addEventListener("input", () => {
      const raw = cityInp.value.trim();
      clearInvalid();
      highlightChip(raw);
      if (locSearchTimer) {
        clearTimeout(locSearchTimer);
        locSearchTimer = null;
      }

      if (!raw) {
        verifiedCity = "";
        lastResults = [];
        hideSuggest();
        setBadge("Укажи город", "");
        setHint("");
        return;
      }
      if (verifiedCity && raw.toLowerCase() === verifiedCity.toLowerCase()) {
        setBadge(`✓ ${verifiedCity}`, "ok");
        setHint("");
        hideSuggest();
        return;
      }

      verifiedCity = "";
      setHint("");
      if (raw.length < 2) {
        hideSuggest();
        setBadge("Продолжай ввод…", "");
        return;
      }

      locSearchTimer = setTimeout(async () => {
        const res = await fetchCities(raw);
        if (res.seq !== lastSearchSeq) return;
        const items = Array.isArray(res.results) ? res.results : [];
        if (items.length > 0) {
          setBadge("Выбери из списка", "amber");
          setHint(res.offline ? "Нет связи с онлайн-картой — показаны популярные города." : "", "info");
          renderSuggestions(items);
        } else if (res.offline) {
          hideSuggest();
          setBadge("Офлайн-режим", "amber");
          setHint("Нет связи с картой — проверь название города и выбери свой часовой пояс ниже.", "info");
        } else {
          hideSuggest();
          setBadge("Не найден на карте", "warn");
          setHint(`Не нашёл «${raw}» на карте мира — погода и часовой пояс не подтянутся. Выбери город из подсказок или ближайший крупный город ниже.`, "warn");
          setMascot("troubleshoot", `Хм, город «${raw}» на карте не нашёлся 😅 Выбери ближайший реальный город из подсказок — иначе я не смогу узнавать погоду!`, "warn");
        }
      }, 240);
    });

    cityInp?.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        hideSuggest();
      } else if (e.key === "Enter" && suggestEl && !suggestEl.classList.contains("hidden") && lastResults.length > 0) {
        e.preventDefault();
        applyVerifiedCity(lastResults[0]);
      }
    });

    cityInp?.addEventListener("blur", () => {
      setTimeout(() => hideSuggest(), 150);
    });

    tzSel?.addEventListener("change", () => {
      const tz = tzSel.value;
      br.setConfigPath("assistant.timezone", tz);
      updateClock(tz);
      if (pcTzBtn) {
        pcTzBtn.classList.toggle("hidden", !pcTz || pcTz === tz);
      }
    });

    pcTzBtn?.addEventListener("click", () => {
      if (!pcTz) return;
      ensureTzOption(pcTz);
      br.setConfigPath("assistant.timezone", pcTz);
      updateClock(pcTz);
      pcTzBtn.classList.add("hidden");
      const tm = br.formatTimeInZone(pcTz);
      setMascot("map", `Выставил часовой пояс как на этом компьютере${tm ? ` — сейчас ${tm.time}` : ""}.`, "cyan");
    });

    $$("[data-wiz-city]", body).forEach((chip) => {
      chip.addEventListener("click", () => {
        applyVerifiedCity({
          name: chip.dataset.wizCity,
          admin1: chip.dataset.wizAdmin1 || "",
          country: chip.dataset.wizCountry || "",
          timezone: chip.dataset.wizTz,
        });
      });
    });

    locClockTimer = setInterval(() => {
      if (tzSel?.value) updateClock(tzSel.value);
    }, 30000);

    beforeNextStep = async () => {
      const raw = (cityInp?.value || "").trim();
      if (!raw) {
        setBadge("Укажи город", "warn");
        setHint("Укажи свой город, чтобы Жора знал погоду и верное время.", "warn");
        shakeInput();
        cityInp?.focus();
        return false;
      }
      if (verifiedCity && raw.toLowerCase() === verifiedCity.toLowerCase()) {
        br.setConfigPath("assistant.city", verifiedCity);
        if (tzSel?.value) br.setConfigPath("assistant.timezone", tzSel.value);
        return true;
      }
      if (locSearchTimer) {
        clearTimeout(locSearchTimer);
        locSearchTimer = null;
      }
      const res = await fetchCities(raw);
      const items = Array.isArray(res.results) ? res.results : [];
      const exact = items.find((r) => String(r.name || "").trim().toLowerCase() === raw.toLowerCase());
      if (exact) {
        applyVerifiedCity(exact, { announce: false });
        return true;
      }
      if (items.length === 1) {
        applyVerifiedCity(items[0], { announce: false });
        return true;
      }
      if (items.length > 1) {
        setBadge("Уточни город", "amber");
        setHint(`Уточни, какой именно «${raw}» ты имеешь в виду — нажми на нужный вариант в списке.`, "info");
        renderSuggestions(items);
        cityInp?.focus();
        return false;
      }
      if (res.offline) {
        br.setConfigPath("assistant.city", raw);
        if (tzSel?.value) br.setConfigPath("assistant.timezone", tzSel.value);
        return true;
      }
      hideSuggest();
      setBadge("Не найден на карте", "warn");
      setHint(`Не нашёл «${raw}» на карте мира — погода и часовой пояс не подтянутся. Выбери город из подсказок или ближайший крупный город ниже.`, "warn");
      setMascot("troubleshoot", `Хм, город «${raw}» на карте не нашёлся 😅 Выбери ближайший реальный город из подсказок — иначе я не смогу узнавать погоду!`, "warn");
      shakeInput();
      cityInp?.focus();
      return false;
    };

    setFooter({ nextText: "Далее →" });
  }

  function renderShowcase(body) {
    setMascot(
      "brain",
      `${greetPrefix()}вот чем я могу быть полезен каждый день. Включим только то, что реально нужно — всё лишнее можно пропустить.`,
      "warm"
    );

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Кто такой Жора</div>
      <h1 class="wiz-title">Твоя колонка на стероидах</h1>
      <p class="wiz-lead">Всё работает прямо на твоей Яндекс Станции. Ниже — коротко, что ты получишь через 5 минут настройки.</p>

      <div class="wiz-bento">
        <div class="wiz-bento-card">
          <div class="wiz-bento-ico">🧠</div>
          <h3>Умный собеседник</h3>
          <p>Отвечает на любые вопросы, ищет свежие новости, погоду и курсы — живым языком без шаблонов.</p>
        </div>
        <div class="wiz-bento-card">
          <div class="wiz-bento-ico cyan">🎧</div>
          <h3>Музыка под настроение</h3>
          <p>Spotify прямо на колонке с умной волной по твоему вкусу — или родная Яндекс Музыка из коробки.</p>
        </div>
        <div class="wiz-bento-card">
          <div class="wiz-bento-ico">⚡</div>
          <h3>Автономно 24/7</h3>
          <p>После настройки компьютер можно выключить: Жора и встроенный VPN живут прямо внутри колонки.</p>
        </div>
        <div class="wiz-bento-card">
          <div class="wiz-bento-ico cyan">✈️</div>
          <h3>Двусторонний Telegram</h3>
          <p>Пиши и отправляй голосовые своему боту — Жора ответит и пришлёт план дня прямо в чат.</p>
        </div>
        <div class="wiz-bento-card">
          <div class="wiz-bento-ico">📅</div>
          <h3>Работа и календарь</h3>
          <p>Напомнит о встречах из ICS-календаря, покажет задачи в Яндекс Трекере и PR в GitLab.</p>
        </div>
        <div class="wiz-bento-card">
          <div class="wiz-bento-ico cyan">🎙️</div>
          <h3>Откликается на «Жора»</h3>
          <p>На поддерживаемых моделях (Мини 2) можно заменить слово активации — или оставить «Алиса».</p>
        </div>
      </div>
    </div>`;

    setFooter({ nextText: "Начнём настройку →" });
  }

  function renderAiBrain(body) {
    const br = B();
    const cfg = br.getConfig();
    const hasKey = Boolean((cfg?.llm?.api_key || "").trim());
    const hasAppVpn = Boolean(cfg?.station?.vpn_enabled && String(cfg?.station?.vpn_config || "").trim());
    const presets = Array.isArray(window.ZHORA_LLM_PRESETS) ? window.ZHORA_LLM_PRESETS : [];
    const curId = presets.some((p) => p.id === aiPick)
      ? aiPick
      : (typeof window.detectZhoraLlmPreset === "function" ? window.detectZhoraLlmPreset(cfg?.llm) : "gemini");
    aiPick = curId;
    const preset = presets.find((p) => p.id === curId) || {
      id: "gemini",
      title: "Google Gemini",
      provider: "gemini",
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
      model: "gemini-3.1-flash-lite",
      models: [],
      keyUrl: "https://aistudio.google.com/apikey",
      keyBtn: "Открыть Google AI Studio ↗",
      placeholder: "AIza…",
      note: "В РФ работает через VPN на колонке.",
    };
    const isGemini = preset.id === "gemini";
    const isCustom = preset.id === "custom";
    const modelChipsHtml = Array.isArray(preset.models) && preset.models.length > 1 ? `
      <div class="llm-model-chips">
        ${preset.models.map((m) => `<button type="button" class="wiz-chip ${(cfg?.llm?.model || "") === m ? "active" : ""}" data-wiz-llm-model="${esc(m)}">${esc(m)}</button>`).join("")}
      </div>` : "";

    setMascot(
      "brain",
      isGemini
        ? `${greetPrefix()}чтобы я думал и отвечал, нужен ключ нейросети. Google Gemini сейчас бесплатный и делается за минуту!`
        : preset.id === "deepseek"
          ? `${greetPrefix()}классный выбор — DeepSeek работает из России даже без VPN и отлично говорит по-русски! Вставь ключ и жми «Проверить».`
          : `${greetPrefix()}отличный выбор! Я уже подставил адрес и модель для ${preset.title} — осталось вставить API-ключ и нажать «Проверить ключ».`,
      "cyan"
    );

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Мозги Жоры</div>
      <h1 class="wiz-title">Подключи нейросеть</h1>
      <p class="wiz-lead">Ключ хранится только у тебя на компьютере и в колонке. Поменять провайдера можно в любой момент.</p>

      <div class="llm-preset-grid" role="radiogroup" aria-label="Провайдер нейросети">
        ${presets.map((p) => `
          <button type="button" class="wiz-choice-card llm-preset-card ${p.id === preset.id ? "active" : ""}" role="radio" aria-checked="${p.id === preset.id}" data-wiz-ai="${esc(p.id)}">
            <div class="wiz-choice-head">
              <span class="wiz-choice-title">${esc(p.title)}</span>
              ${p.badge ? `<span class="wiz-pill ${esc(p.badgeCls)}">${esc(p.badge)}</span>` : ""}
            </div>
            <span class="wiz-choice-desc">${esc(p.desc)}</span>
          </button>
        `).join("")}
      </div>

      <div class="wiz-card" style="margin-top:14px">
        <div class="wiz-card-title">${isGemini ? "Как получить бесплатный ключ Gemini за 1 минуту" : `Настройка ${esc(preset.title)}`}</div>
        ${isGemini ? `
          <ol class="wiz-steps-list">
            <li>${hasAppVpn
              ? "Жора проверит ключ через твой встроенный VPN (системный VPN нужен только если AI Studio не открывается в твоём браузере)."
              : "Если ты в РФ и Google не открывается — вернись на шаг назад и добавь ключ VPN."}</li>
            <li>Нажми кнопку ниже, войди в Google и выбери <strong>Create API key</strong>.</li>
            <li>Скопируй ключ (начинается на <code>AIza…</code>) и вставь в поле.</li>
          </ol>
        ` : `<p class="llm-preset-note" style="margin:0 0 12px">${esc(preset.note)}</p>`}

        <div class="field">
          <label for="wizLlmKey">${isGemini ? "Ключ Gemini API" : `API-ключ (${esc(preset.title)})`}</label>
          ${secretInputHtml({ id: "wizLlmKey", placeholder: preset.placeholder || "sk-...", value: cfg?.llm?.api_key || "" })}
        </div>

        ${isCustom ? `
          <div class="field-grid">
            <div class="field">
              <label for="wizLlmBase">Base URL</label>
              <input type="text" id="wizLlmBase" placeholder="https://api.example.com/v1" value="${esc(cfg?.llm?.base_url || "")}" spellcheck="false" autocomplete="off" />
            </div>
            <div class="field">
              <label for="wizLlmModel">Модель</label>
              <input type="text" id="wizLlmModel" placeholder="llama-3.3-70b" value="${esc(cfg?.llm?.model || "")}" spellcheck="false" autocomplete="off" />
            </div>
          </div>
        ` : (!isGemini ? `
          <div class="field">
            <label for="wizLlmModel">Модель</label>
            <input type="text" id="wizLlmModel" placeholder="${esc(preset.model)}" value="${esc(cfg?.llm?.model || preset.model)}" spellcheck="false" autocomplete="off" />
            ${modelChipsHtml}
          </div>
          <details class="llm-adv" style="margin-bottom:12px">
            <summary>Адрес сервера: <code>${esc(cfg?.llm?.base_url || preset.base_url)}</code></summary>
            <div class="field" style="margin:8px 0 0">
              <label for="wizLlmBase">Base URL</label>
              <input type="text" id="wizLlmBase" placeholder="${esc(preset.base_url)}" value="${esc(cfg?.llm?.base_url || preset.base_url)}" spellcheck="false" autocomplete="off" />
            </div>
          </details>
        ` : "")}

        <div class="action-row compact">
          <button type="button" class="btn primary sm" id="wizTestLlm">Проверить ключ</button>
          ${preset.keyUrl ? `<button type="button" class="btn secondary sm" data-wiz-ext="${esc(preset.keyUrl)}">${esc(preset.keyBtn)}</button>` : ""}
        </div>
        <div class="notice hidden" id="wizResLlm" style="margin-top:10px"></div>
      </div>
    </div>`;

    $$("[data-wiz-ai]", body).forEach((b) => {
      b.addEventListener("click", () => {
        const nextId = b.dataset.wizAi;
        const next = presets.find((p) => p.id === nextId);
        if (!next) return;
        const prevId = aiPick;
        aiPick = next.id;
        br.setConfigPath("llm.provider", next.provider);
        if (next.id === "custom") {
          const curBase = String(br.getConfig()?.llm?.base_url || "").trim();
          const isKnown = presets.some((p) => p.id !== "custom" && p.base_url && curBase.includes(p.base_url.replace(/^https:\/\//, "").split("/")[0]));
          if (isKnown) {
            br.setConfigPath("llm.base_url", "");
            br.setConfigPath("llm.model", "");
          }
        } else {
          br.setConfigPath("llm.base_url", next.base_url);
          if (next.id !== prevId || !(br.getConfig()?.llm?.model || "").trim()) {
            br.setConfigPath("llm.model", next.model);
          }
        }
        renderAiBrain(body);
      });
    });
    $$("[data-wiz-llm-model]", body).forEach((b) => {
      b.addEventListener("click", () => {
        br.setConfigPath("llm.model", b.dataset.wizLlmModel);
        renderAiBrain(body);
      });
    });
    $$("[data-wiz-ext]", body).forEach((b) => {
      b.addEventListener("click", () => br.openExternal(b.dataset.wizExt));
    });
    $("#wizLlmKey", body)?.addEventListener("input", (e) => {
      br.setConfigPath("llm.api_key", e.target.value.trim());
    });
    $("#wizLlmBase", body)?.addEventListener("input", (e) => {
      br.setConfigPath("llm.base_url", e.target.value.trim());
    });
    $("#wizLlmModel", body)?.addEventListener("input", (e) => {
      br.setConfigPath("llm.model", e.target.value.trim());
    });
    $("#wizTestLlm", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#wizResLlm", body);
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю связь с нейросетью…";
      resEl.classList.remove("hidden");
      try {
        await saveSilently();
        const res = await br.api("POST", "/api/test/llm", br.getConfig().llm);
        if (res?.ok) {
          resEl.className = "notice ok";
          resEl.textContent = `Отлично работает (${res.latency_ms} мс): «${res.reply}»`;
          setMascot("party", "Ключ рабочий! Мозги на месте, можно идти дальше.", "ok");
        } else {
          const raw = String(res?.error || "");
          resEl.className = "notice err";
          resEl.textContent = humanizeLlmError(raw);
          setMascot("troubleshoot", "Не получилось достучаться до нейросети. Если ты в РФ — проверь, что VPN включён, или проверь сам ключ.", "warn");
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = humanizeLlmError(err?.message || "");
      } finally {
        btn.disabled = false;
      }
    });

    setFooter({
      secText: hasKey ? "" : "Настроить позже",
      secHandler: async () => {
        await saveSilently();
        nextStep();
      },
      nextText: "Далее →",
    });
  }

  function humanizeLlmError(raw) {
    const low = String(raw || "").toLowerCase();
    if (low.includes("401") || low.includes("403") || low.includes("api_key") || low.includes("invalid")) {
      return "Похоже, ключ неверный или скопирован не полностью. Проверь, что нет пробелов в начале и конце.";
    }
    if (low.includes("location") || low.includes("geo") || low.includes("country") || low.includes("timeout") || low.includes("connection") || low.includes("timed out")) {
      return "Не удалось соединиться с Google. Если ты в России — проверь ключ VPN на шаге «Доступ к сервисам» (или включи VPN) и нажми «Проверить ключ» ещё раз.";
    }
    if (low.includes("429") || low.includes("quota")) {
      return "У этого ключа временно закончился бесплатный лимит. Подожди минуту или создай новый ключ в AI Studio.";
    }
    return raw || "Не удалось проверить ключ. Проверь интернет и сам ключ.";
  }

  function renderRegionVpn(body) {
    const br = B();
    const cfg = br.getConfig();
    if (inRussia === true) {
      setMascot("shield", "Отлично! Вставь ключ VPN — я сразу начну использовать его внутри приложения и потом перенесу на колонку. Системный VPN на ПК больше не понадобится!", "cyan");
    } else if (inRussia === false) {
      setMascot("map", "Супер, VPN не понадобится — переходим сразу к настройке нейросети!", "ok");
    } else {
      setMascot("map", `${greetPrefix()}ты находишься в России? От этого зависит, нужен ли встроенный VPN для нейросети, Spotify и настройки колонки.`, "cyan");
    }

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Доступ к сервисам</div>
      <h1 class="wiz-title">Ты находишься в России?</h1>
      <p class="wiz-lead">Нейросеть Gemini, Spotify и GitHub могут требовать VPN. Добавь свой ключ один раз — Жора поднимет тихий встроенный VPN внутри приложения (не мешает локальной сети и прошивке) и перенесёт его на колонку 24/7.</p>

      <div class="wiz-choice-grid">
        <button type="button" class="wiz-choice-card ${inRussia === true ? "active" : ""}" data-wiz-ru="yes">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">🛡️</span>
            <span class="wiz-pill amber">Настроим VPN</span>
          </div>
          <div class="wiz-choice-title">Да, я в России</div>
          <div class="wiz-choice-desc">Вставлю ссылку подписки или ключ VPN — всё будет работать прямо на колонке.</div>
        </button>

        <button type="button" class="wiz-choice-card ${inRussia === false ? "active" : ""}" data-wiz-ru="no">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">🌍</span>
            <span class="wiz-pill ok">Без VPN</span>
          </div>
          <div class="wiz-choice-title">Нет, не в России</div>
          <div class="wiz-choice-desc">Пропускаем настройку VPN и сразу переходим к выбору музыки.</div>
        </button>
      </div>

      ${inRussia === true ? `
        <div class="wiz-card">
          <div class="wiz-card-title">Вставь ключ VPN или ссылку подписки</div>
          <ol class="wiz-steps-list">
            <li>Скопируй ссылку подписки (<code>https://…</code> или <code>ssconf://…</code>) либо отдельный ключ (<code>vless://</code>, <code>vmess://</code>, <code>trojan://</code>, <code>ss://</code>).</li>
            <li>Если у тебя WireGuard, AmneziaWG или Clash / Mihomo — просто загрузи файл <code>.conf</code> или <code>.yaml</code>.</li>
            <li>Яндекс и локальная сеть всегда идут <strong>напрямую</strong> — умный дом не пострадает.</li>
          </ol>
          <textarea id="wizVpnInput" rows="3" spellcheck="false" autocomplete="off"
            placeholder="https://… · vless://… · vmess://… · ss://…"
            style="width:100%;font-family:var(--font-mono);font-size:12px;padding:10px 12px;border-radius:10px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);margin-bottom:10px">${esc(cfg?.station?.vpn_config || "")}</textarea>
          <div class="vpn-actions-row">
            <div class="action-row compact">
              <button type="button" class="btn secondary sm" id="wizPickVpn">Загрузить .conf / .yaml…</button>
              <button type="button" class="btn secondary sm" id="wizTestVpn">Проверить ключ</button>
            </div>
            <span class="vpn-detect-pill hidden" id="wizVpnDetect"></span>
          </div>
          <div class="notice hidden" id="wizVpnTestRes" style="margin-top:10px"></div>
        </div>
      ` : ""}
    </div>`;

    $$("[data-wiz-ru]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        inRussia = btn.dataset.wizRu === "yes";
        br.setConfigPath("station.vpn_enabled", inRussia);
        if (!inRussia) {
          saveSilently();
        }
        renderRegionVpn(body);
      });
    });

    const vpnInp = $("#wizVpnInput", body);
    const updateDetect = async () => {
      const val = (vpnInp?.value || "").trim();
      const pill = $("#wizVpnDetect", body);
      if (!pill) return;
      if (!val) {
        pill.classList.add("hidden");
        return;
      }
      try {
        const res = await br.api("POST", "/api/provision/vpn/parse", { config: val });
        if (res?.ok) {
          pill.className = "vpn-detect-pill ok";
          pill.textContent = `✓ ${res.protocol_label || res.protocol}${res.server ? ` · ${res.server}` : ""}`;
        } else {
          pill.className = "vpn-detect-pill err";
          pill.textContent = res?.error || "Не распознан";
        }
        pill.classList.remove("hidden");
      } catch {
        pill.classList.add("hidden");
      }
    };

    if (vpnInp) {
      updateDetect();
      vpnInp.addEventListener("input", () => {
        br.setConfigPath("station.vpn_config", vpnInp.value.trim());
        br.setConfigPath("station.vpn_fallback_configs", []);
        br.setConfigPath("station.vpn_enabled", true);
        updateDetect();
      });
    }

    $("#wizPickVpn", body)?.addEventListener("click", async () => {
      if (!window.zhoraDesktop?.pickTextFile) {
        br.toast("Загрузка файла доступна в десктопном приложении", "warn");
        return;
      }
      const res = await window.zhoraDesktop.pickTextFile({
        title: "Выбери файл VPN (.conf / .yaml)",
        filters: [{ name: "VPN конфиг", extensions: ["conf", "yaml", "yml", "txt"] }],
      });
      if (res?.ok && res.content) {
        const txt = res.content.trim();
        if (vpnInp) vpnInp.value = txt;
        br.setConfigPath("station.vpn_config", txt);
        br.setConfigPath("station.vpn_fallback_configs", []);
        br.setConfigPath("station.vpn_enabled", true);
        await saveSilently();
        await updateDetect();
        br.toast(`Загружен файл ${res.name || "VPN"}`, "ok");
      }
    });

    $("#wizTestVpn", body)?.addEventListener("click", async (e) => {
      const val = (vpnInp?.value || "").trim();
      const resEl = $("#wizVpnTestRes", body);
      if (!val) {
        br.toast("Сначала вставь ссылку или ключ VPN", "warn");
        vpnInp?.focus();
        return;
      }
      const btn = e.currentTarget;
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю ключ и подбираю самый быстрый сервер…";
      resEl.classList.remove("hidden");
      try {
        const ip = (br.getConfig()?.station?.ip || "").trim();
        const res = await br.api("POST", "/api/provision/vpn/test", { config: val, ip });
        if (res?.ok) {
          const fbs = Array.isArray(res.fallback_configs) ? res.fallback_configs : [];
          if (res.from_subscription) {
            br.setConfigPath("station.vpn_config", val);
            br.setConfigPath("station.vpn_fallback_configs", []);
            await saveSilently();
          } else if (res.resolved_config && vpnInp) {
            vpnInp.value = res.resolved_config;
            br.setConfigPath("station.vpn_config", res.resolved_config);
            br.setConfigPath("station.vpn_fallback_configs", fbs);
            await saveSilently();
          }
          const lat = res.latency_ms != null ? ` (${res.latency_ms} мс)` : "";
          const fbTxt = fbs.length > 0 ? ` · +${fbs.length} резервных` : "";
          resEl.className = "notice ok";
          resEl.textContent = res.validated_only
            ? (res.message || `Ключ ${res.protocol_label || ""} распознан!`)
            : `Работает${lat} · Встроенный VPN Жоры активен — системный VPN на ПК не нужен${fbTxt}`;
          setMascot("party", "VPN проверен и уже активен внутри Жоры! Теперь системный VPN на ПК можно выключить — всё дальше откроется само.", "ok");
          try { await br.refreshStatus?.(); } catch {}
          await updateDetect();
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось подключиться. Проверь ссылку подписки или попробуй другой ключ.";
          setMascot("troubleshoot", "Этот ключ не завёлся. Попробуй другой сервер или проверь, не истекла ли подписка.", "warn");
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = "Не удалось проверить ключ — проверь интернет и попробуй снова.";
      } finally {
        btn.disabled = false;
      }
    });

    setFooter({
      secText: inRussia === true ? "Пропустить VPN" : "",
      secHandler: () => {
        br.setConfigPath("station.vpn_enabled", false);
        inRussia = false;
        nextStep();
      },
      nextText: inRussia === false ? "Далее — к нейросети →" : "Далее →",
    });
  }

  function renderMusic(body) {
    const br = B();
    const cfg = br.getConfig();
    const spSoloist = String(cfg?.spotify?.soloist_key || "").trim();
    const spClientId = String(cfg?.spotify?.client_id || "").trim();
    const spClientSecret = String(cfg?.spotify?.client_secret || "").trim();
    const hasSoloist = Boolean(spSoloist);
    const hasAppCreds = Boolean(spClientId && spClientSecret);
    const spConnected = Boolean(cfg?.spotify?.refresh_token?.trim());
    const spAcc = cfg?.spotify?.account_name || "Spotify";
    const ymConnected = Boolean(cfg?.yandex_music?.oauth_token?.trim());
    const ymAcc = cfg?.yandex_music?.account_name || "Яндекс";
    const ymDevPlat = cfg?.yandex_music?.device_platform || "";
    const moodText = musicChoice === "spotify"
      ? (spConnected
          ? `Spotify полностью готов (${spAcc})! Буду крутить умную волну по твоему вкусу и искать песни по словам.`
          : "Подключим Spotify за 3 простых шага: ключ плеера, ключи приложения и вход в аккаунт в 1 клик.")
      : ymConnected
        ? `Умная Яндекс Музыка подключена (${ymAcc})! Буду подбирать треки, искать по словам и крутить волну прямо на колонке без VPN.`
        : "Супер! Подключи аккаунт Яндекса в 1 клик — и я добавлю умную волну, поиск по словам и Taste DNA прямо перед родным плеером колонки (без VPN).";
    setMascot("music", moodText, spConnected || ymConnected ? "ok" : "cyan");

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Музыка</div>
      <h1 class="wiz-title">Где будем слушать музыку?</h1>
      <p class="wiz-lead">Выбери любимый сервис — можно поменять в любой момент в Пункте управления.</p>

      <div class="wiz-choice-grid cols-3">
        <button type="button" class="wiz-choice-card ${musicChoice === "spotify" ? "active" : ""}" data-wiz-music="spotify">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">🟢</span>
            <span class="wiz-pill ok">Проверено</span>
          </div>
          <div class="wiz-choice-title">Spotify</div>
          <div class="wiz-choice-desc">Spotify Connect на колонке, лайки и умная волна.</div>
        </button>

        <button type="button" class="wiz-choice-card ${musicChoice === "yandex" ? "active" : ""}" data-wiz-music="yandex">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">🟡</span>
            <span class="wiz-pill amber">Умная волна · без VPN</span>
          </div>
          <div class="wiz-choice-title">Яндекс Музыка</div>
          <div class="wiz-choice-desc">Родной плеер колонки + наш умный подбор, поиск по словам и Taste DNA.</div>
        </button>

        <button type="button" class="wiz-choice-card soon" data-wiz-music="apple">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">🍎</span>
            <span class="wiz-pill">Скоро</span>
          </div>
          <div class="wiz-choice-title">Apple Music</div>
          <div class="wiz-choice-desc">Поддержка пока в планах — изучаем возможности.</div>
        </button>
      </div>

      ${musicChoice === "spotify" ? `
        <div class="wiz-step-stack">
          <div class="wiz-mini-step ${hasSoloist ? "is-done" : ""}" id="wizSpStep1">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num" id="wizSpStep1Num">${hasSoloist ? "✓" : "1"}</span>
                <strong>Плеер на колонке (Soloist)</strong>
              </div>
              <span class="wiz-pill ok ${hasSoloist ? "" : "hidden"}" id="wizSpStep1Badge">✓ Готово</span>
              <button type="button" class="btn-link" data-wiz-ext="https://developer.spotify.com/dashboard/soloist" id="wizSpStep1Link">Получить ключ ↗</button>
            </div>
            <div class="wiz-mini-desc">Нужен, чтобы колонка появилась в приложении Spotify как умная колонка.</div>
            ${secretInputHtml({ id: "wizSoloistKey", placeholder: "Вставь Soloist API Key", value: spSoloist })}
          </div>

          <div class="wiz-mini-step ${hasAppCreds ? "is-done" : ""}" id="wizSpStep2">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num" id="wizSpStep2Num">${hasAppCreds ? "✓" : "2"}</span>
                <strong>Поиск треков и библиотека (Spotify App)</strong>
              </div>
              <span class="wiz-pill ${hasAppCreds ? "ok" : "amber"}" id="wizSpStep2Badge">${hasAppCreds ? "✓ Готово" : "Обязательно для входа"}</span>
            </div>
            <div class="wiz-mini-desc">Создай бесплатное приложение в Spotify Dashboard — это делается один раз.</div>
            <details class="subtle-details" style="margin:0 0 12px" ${hasAppCreds ? "" : "open"}>
              <summary>Как получить Client ID и Secret за 1 минуту?</summary>
              <div class="details-body">
                <ol style="margin-top:0">
                  <li>Открой <strong>Spotify Dashboard</strong> и нажми <strong>Create app</strong>.</li>
                  <li>В поле <strong>Redirect URI</strong> укажи:<br/><span class="wiz-copy-uri" style="margin-top:6px"><code>http://127.0.0.1:8888/callback</code></span></li>
                  <li>Скопируй <strong>Client ID</strong> и <strong>Client Secret</strong> из настроек приложения в поля ниже.</li>
                </ol>
                <div class="action-row compact" style="margin-top:12px">
                  <button type="button" class="btn secondary sm" data-wiz-ext="https://developer.spotify.com/dashboard">Открыть Spotify Dashboard ↗</button>
                  <button type="button" class="btn ghost sm" id="wizCopySpUri">Скопировать Redirect URI</button>
                </div>
              </div>
            </details>
            <div class="field-grid" style="margin-bottom:0">
              <div class="field" style="margin-bottom:0">
                <label for="wizSpClientId">Client ID</label>
                <input type="text" id="wizSpClientId" placeholder="из Spotify Dashboard" value="${esc(spClientId)}" autocomplete="off" />
              </div>
              <div class="field" style="margin-bottom:0">
                <label for="wizSpClientSecret">Client Secret</label>
                ${secretInputHtml({ id: "wizSpClientSecret", placeholder: "из Spotify Dashboard", value: spClientSecret })}
              </div>
            </div>
          </div>

          <div class="wiz-mini-step ${spConnected ? "is-done" : (hasAppCreds ? "" : "is-locked")}" id="wizSpStep3">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num">${spConnected ? "✓" : "3"}</span>
                <strong>Войти в аккаунт Spotify</strong>
              </div>
              <span class="wiz-pill ${spConnected ? "ok" : ""}">${spConnected ? "✓ Подключён" : "1 клик"}</span>
            </div>
            <div class="wiz-mini-desc">Жора подтянет твои лайки и топ артистов для умной волны с первой минуты.</div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
              ${spConnected
                ? `<span class="wiz-pill ok" style="padding:7px 12px;font-size:13px">✓ Аккаунт: ${esc(spAcc)}</span>
                   <button type="button" class="btn secondary sm" id="wizSpDisconnect">Отключить</button>`
                : `<button type="button" class="btn primary sm" id="wizSpOAuth" ${hasAppCreds ? "" : "disabled"}>Войти в Spotify</button>
                   <span class="muted small" id="wizSpOAuthHint">${hasAppCreds ? "Откроется окно браузера Spotify" : "Сначала заполни Client ID и Client Secret на шаге 2"}</span>`}
            </div>
            <div class="notice hidden" id="wizSpStatus" style="margin-top:10px"></div>
          </div>
        </div>
      ` : `
        <div class="wiz-step-stack">
          <div class="wiz-mini-step ${ymConnected ? "is-done" : ""}">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num">${ymConnected ? "✓" : "1"}</span>
                <strong>Войти в аккаунт Яндекса</strong>
              </div>
              <span class="wiz-pill ${ymConnected ? "ok" : "amber"}">${ymConnected ? "✓ Подключён" : "1 клик · без VPN"}</span>
            </div>
            <div class="wiz-mini-desc">Жора подтянет твои лайки, подключит поиск песен по словам и умную волну прямо на родном плеере колонки.</div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
              ${ymConnected
                ? `<span class="wiz-pill ok" style="padding:7px 12px;font-size:13px">✓ Вход выполнен: ${esc(ymAcc)}${ymDevPlat ? ` · ${esc(ymDevPlat)}` : ""}</span>
                   <button type="button" class="btn secondary sm" id="wizYmDisconnect">Отключить</button>`
                : `<button type="button" class="btn primary sm" id="wizYmAuth">Войти в Яндекс</button>
                   <span class="muted small">Можно пропустить — тогда останется обычная встроенная Яндекс Музыка Алисы.</span>`}
            </div>
            <div class="notice hidden" id="wizYmStatus" style="margin-top:10px"></div>
          </div>
        </div>
      `}
    </div>`;

    $$("[data-wiz-music]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.dataset.wizMusic;
        if (val === "apple") {
          br.toast("Apple Music пока в планах — выбери Spotify или Яндекс Музыку", "info");
          return;
        }
        musicChoice = val;
        br.setConfigPath("spotify.enabled", val === "spotify");
        if (val === "spotify") {
          br.setConfigPath("yandex_music.enabled", false);
        } else if (br.getConfig()?.yandex_music?.oauth_token?.trim()) {
          br.setConfigPath("yandex_music.enabled", true);
        }
        saveSilently();
        renderMusic(body);
      });
    });
    $$("[data-wiz-ext]", body).forEach((b) => {
      b.addEventListener("click", () => br.openExternal(b.dataset.wizExt));
    });

    function syncSpotifyStepStates() {
      const sKey = ($("#wizSoloistKey", body)?.value || "").trim();
      const cid = ($("#wizSpClientId", body)?.value || "").trim();
      const csec = ($("#wizSpClientSecret", body)?.value || "").trim();
      br.setConfigPath("spotify.soloist_key", sKey);
      br.setConfigPath("spotify.client_id", cid);
      br.setConfigPath("spotify.client_secret", csec);
      br.setConfigPath("spotify.enabled", true);
      br.setConfigPath("yandex_music.enabled", false);

      const s1Done = Boolean(sKey);
      const s2Done = Boolean(cid && csec);
      $("#wizSpStep1", body)?.classList.toggle("is-done", s1Done);
      const s1Num = $("#wizSpStep1Num", body);
      if (s1Num) s1Num.textContent = s1Done ? "✓" : "1";
      $("#wizSpStep1Badge", body)?.classList.toggle("hidden", !s1Done);

      $("#wizSpStep2", body)?.classList.toggle("is-done", s2Done);
      const s2Num = $("#wizSpStep2Num", body);
      if (s2Num) s2Num.textContent = s2Done ? "✓" : "2";
      const s2Badge = $("#wizSpStep2Badge", body);
      if (s2Badge) {
        s2Badge.className = `wiz-pill ${s2Done ? "ok" : "amber"}`;
        s2Badge.textContent = s2Done ? "✓ Готово" : "Обязательно для входа";
      }

      const s3El = $("#wizSpStep3", body);
      if (s3El && !spConnected) {
        s3El.classList.toggle("is-locked", !s2Done);
      }
      const oAuthBtn = $("#wizSpOAuth", body);
      if (oAuthBtn) oAuthBtn.disabled = !s2Done;
      const oAuthHint = $("#wizSpOAuthHint", body);
      if (oAuthHint) {
        oAuthHint.textContent = s2Done
          ? "Откроется окно браузера Spotify"
          : "Сначала заполни Client ID и Client Secret на шаге 2";
      }
    }

    $("#wizSoloistKey", body)?.addEventListener("input", syncSpotifyStepStates);
    $("#wizSpClientId", body)?.addEventListener("input", syncSpotifyStepStates);
    $("#wizSpClientSecret", body)?.addEventListener("input", syncSpotifyStepStates);
    $("#wizCopySpUri", body)?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText("http://127.0.0.1:8888/callback");
        br.toast("Redirect URI скопирован", "ok");
      } catch {
        br.toast("Скопируй вручную: http://127.0.0.1:8888/callback", "info");
      }
    });
    $("#wizYmAuth", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const stEl = $("#wizYmStatus", body);
      btn.disabled = true;
      stEl.className = "notice info";
      stEl.textContent = "Откроется окно входа Яндекса…";
      stEl.classList.remove("hidden");
      try {
        await saveSilently();
        const auth = await br.yandexMusicAuth?.();
        if (!auth?.ok) {
          if (auth?.canceled) {
            stEl.classList.add("hidden");
          } else {
            stEl.className = "notice err";
            stEl.textContent = auth?.error || "Не удалось открыть вход в Яндекс.";
          }
          btn.disabled = false;
          return;
        }
        stEl.textContent = "Проверяю аккаунт и колонку…";
        const res = await br.api("POST", "/api/yandex-music/complete-auth", {
          oauth_token: auth.oauth_token,
          session_cookie: auth.session_cookie || "",
        });
        if (res?.ok) {
          await br.reloadConfig();
          br.toast(`Яндекс Музыка подключена (${res.account_name || "Яндекс"})`, "ok");
          setMascot("party", "Яндекс Музыка подключена! Подтяну твои лайки и буду включать треки прямо через колонку.", "ok");
          renderMusic(body);
        } else {
          stEl.className = "notice err";
          stEl.textContent = res?.error || "Не удалось подключить Яндекс Музыку.";
          btn.disabled = false;
        }
      } catch (err) {
        stEl.className = "notice err";
        stEl.textContent = "Ошибка входа в Яндекс.";
        btn.disabled = false;
      }
    });
    $("#wizYmDisconnect", body)?.addEventListener("click", async () => {
      await br.api("POST", "/api/yandex-music/disconnect", {});
      await br.reloadConfig();
      renderMusic(body);
    });
    $("#wizSpOAuth", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const stEl = $("#wizSpStatus", body);
      btn.disabled = true;
      stEl.className = "notice info";
      stEl.textContent = "Открываю браузер для входа в Spotify…";
      stEl.classList.remove("hidden");
      try {
        await saveSilently();
        const res = await br.api("POST", "/api/spotify/oauth/start", {
          client_id: br.getConfig()?.spotify?.client_id || "",
          client_secret: br.getConfig()?.spotify?.client_secret || "",
        });
        if (!res?.ok || !res.auth_url) {
          stEl.className = "notice err";
          stEl.textContent = res?.error || "Не удалось открыть вход в Spotify.";
          btn.disabled = false;
          return;
        }
        br.openExternal(res.auth_url);
        stEl.textContent = "Подтверди вход в открывшемся окне браузера…";
        if (spotifyOAuthTimer) clearInterval(spotifyOAuthTimer);
        spotifyOAuthTimer = setInterval(async () => {
          try {
            const st = await br.api("GET", "/api/spotify/oauth/status");
            if (st?.state === "done" && st.connected) {
              clearInterval(spotifyOAuthTimer);
              spotifyOAuthTimer = null;
              await br.reloadConfig();
              br.toast("Spotify подключён!", "ok");
              renderMusic(body);
            } else if (st?.state === "error") {
              clearInterval(spotifyOAuthTimer);
              spotifyOAuthTimer = null;
              stEl.className = "notice err";
              stEl.textContent = st.error || "Вход в Spotify не удался.";
              btn.disabled = false;
            }
          } catch {}
        }, 1500);
      } catch (err) {
        stEl.className = "notice err";
        stEl.textContent = "Ошибка запуска входа в Spotify.";
        btn.disabled = false;
      }
    });
    $("#wizSpDisconnect", body)?.addEventListener("click", async () => {
      await br.api("POST", "/api/spotify/oauth/disconnect", {});
      await br.reloadConfig();
      renderMusic(body);
    });

    setFooter({ nextText: "Далее →" });
  }

  function renderTelegram(body) {
    const br = B();
    const cfg = br.getConfig();
    const tgToken = String(cfg?.telegram_bot?.bot_token || "").trim();
    const tgChat = String(cfg?.telegram_bot?.chat_id || "").trim();
    const tgVoice = cfg?.telegram_bot?.voice_bot_enabled !== false;
    const isValidToken = (val) => val.length >= 20 && val.includes(":");
    const hasToken = isValidToken(tgToken);
    const hasChat = Boolean(tgChat);
    const isConnected = hasToken && hasChat;

    if (tgChoice === true) {
      setMascot(
        isConnected ? "party" : "telegram",
        isConnected
          ? "Бот на связи! Теперь мы можем переписываться и болтать голосом в Telegram прямо с телефона."
          : "Подключим Telegram за 2 шага: вставь токен от @BotFather, а чат я подхвачу сам, как только нажмёшь Start.",
        isConnected ? "ok" : "cyan"
      );
    } else if (tgChoice === false) {
      setMascot("telegram", "Без проблем! Telegram всегда можно включить позже в разделе «Возможности».", "warm");
    } else {
      setMascot("telegram", `${greetPrefix()}хочешь личного Telegram-бота? Сможешь слать мне голосовые, получать план дня и заметки прямо в телефон.`, "cyan");
    }

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Telegram-бот</div>
      <h1 class="wiz-title">Двусторонняя связь в Telegram</h1>
      <p class="wiz-lead">Управляй Жорой в дороге, получай утренний план дня и отправляй голосовые сообщения — бот работает прямо с колонки 24/7.</p>

      <div class="wiz-choice-grid">
        <button type="button" class="wiz-choice-card ${tgChoice === true ? "active" : ""}" data-wiz-tg="yes">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">✈️</span>
            <span class="wiz-pill cyan">Удобно</span>
          </div>
          <div class="wiz-choice-title">Да, подключить бота</div>
          <div class="wiz-choice-desc">Пошаговая инструкция с @BotFather — займёт меньше минуты.</div>
        </button>

        <button type="button" class="wiz-choice-card ${tgChoice === false ? "active" : ""}" data-wiz-tg="no">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">⏭️</span>
            <span class="wiz-pill">Позже</span>
          </div>
          <div class="wiz-choice-title">Не сейчас</div>
          <div class="wiz-choice-desc">Пропустить этот шаг — всегда можно включить потом.</div>
        </button>
      </div>

      ${tgChoice === true ? `
        <div class="wiz-step-stack">
          <div class="wiz-mini-step ${hasToken ? "is-done" : ""}" id="wizTgStep1">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num" id="wizTgStep1Num">${hasToken ? "✓" : "1"}</span>
                <strong>Создай бота в @BotFather</strong>
              </div>
              <div style="display:flex;align-items:center;gap:10px">
                <span class="wiz-pill ok ${hasToken ? "" : "hidden"}" id="wizTgStep1Badge">✓ Готово</span>
                <button type="button" class="btn-link" data-wiz-ext="https://t.me/BotFather">Открыть @BotFather ↗</button>
              </div>
            </div>
            <div class="wiz-mini-desc">Открой @BotFather в Telegram, создай бота командой <code>/newbot</code> и вставь токен ниже.</div>
            <details class="subtle-details" style="margin:0 0 12px" ${hasToken ? "" : "open"}>
              <summary>Как получить токен за 30 секунд?</summary>
              <div class="details-body">
                <ol style="margin-top:0">
                  <li>Открой <strong>@BotFather</strong> и отправь команду <code>/newbot</code>.</li>
                  <li>Придумай имя бота (например, <code>Мой Жора</code>) и username на <code>_bot</code>.</li>
                  <li>Скопируй выданный токен вида <code>123456789:AAH…</code> и вставь в поле ниже.</li>
                </ol>
                <div class="action-row compact" style="margin-top:12px">
                  <button type="button" class="btn secondary sm" data-wiz-ext="https://t.me/BotFather">Открыть @BotFather ↗</button>
                  <button type="button" class="btn ghost sm" id="wizCopyNewbot">Скопировать /newbot</button>
                </div>
              </div>
            </details>
            ${secretInputHtml({ id: "wizTgToken", placeholder: "123456789:AAH...", value: tgToken })}
          </div>

          <div class="wiz-mini-step ${isConnected ? "is-done" : (hasToken ? "" : "is-locked")}" id="wizTgStep2">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num" id="wizTgStep2Num">${isConnected ? "✓" : "2"}</span>
                <strong>Привяжи свой Telegram-чат</strong>
              </div>
              <span class="wiz-pill ${isConnected ? "ok" : ""}" id="wizTgStep2Badge">${isConnected ? "✓ Подключён" : "Определится сам"}</span>
            </div>
            <div class="wiz-mini-desc">Жора найдёт твоего бота и сам подхватит чат, как только ты нажмёшь Start.</div>
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
              ${isConnected
                ? `<span class="wiz-pill ok" style="padding:7px 12px;font-size:13px">✓ Чат привязан (ID: ${esc(tgChat)})</span>
                   <button type="button" class="btn secondary sm" id="wizTgSendTest">Отправить тест</button>`
                : `<button type="button" class="btn primary sm" id="wizTestTg" ${hasToken ? "" : "disabled"}>Подключить бота</button>
                   <span class="muted small" id="wizTgStep2Hint">${hasToken ? "Проверит токен и откроет твоего бота" : "Сначала вставь токен на шаге 1"}</span>`}
            </div>
            <div class="tg-wait-box hidden" id="wizTgWaitBox" style="margin-top:12px">
              <p id="wizTgWaitText"></p>
              <button type="button" class="btn primary sm" id="wizOpenMyTgBot">Открыть бота в Telegram ↗</button>
              <div class="tg-wait-status" id="wizTgWaitStatus">Жду /start в Telegram…</div>
            </div>
            <div class="notice hidden" id="wizTgRes" style="margin-top:10px"></div>
            <details class="subtle-details" style="margin-top:12px;border-bottom:none">
              <summary>Ввести Chat ID вручную</summary>
              <div class="details-body" style="padding-bottom:2px">
                <div class="field" style="margin:0">
                  <label for="wizTgChat">Твой Chat ID</label>
                  <input type="text" id="wizTgChat" placeholder="Например: 123456789" value="${esc(tgChat)}" autocomplete="off" />
                  <div class="hint">Узнать свой ID можно у <button type="button" class="btn-link" data-wiz-ext="https://t.me/userinfobot">@userinfobot</button> в Telegram.</div>
                </div>
              </div>
            </details>
          </div>

          <div class="wiz-mini-step ${tgVoice ? "is-done" : ""}" id="wizTgStep3">
            <label class="wiz-toggle-row" for="wizTgVoice">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num" id="wizTgStep3Num">${tgVoice ? "✓" : "3"}</span>
                <div>
                  <strong style="display:block">Отвечать на голосовые</strong>
                  <span class="muted small">Отправляй голосовые сообщения боту — Жора поймёт и ответит.</span>
                </div>
              </div>
              <input type="checkbox" class="toggle" id="wizTgVoice" ${tgVoice ? "checked" : ""} />
            </label>
          </div>
        </div>
      ` : ""}
    </div>`;

    $$("[data-wiz-tg]", body).forEach((b) => {
      b.addEventListener("click", () => {
        if (tgPollTimer) {
          clearInterval(tgPollTimer);
          tgPollTimer = null;
        }
        tgChoice = b.dataset.wizTg === "yes";
        br.setConfigPath("telegram_bot.enabled", tgChoice);
        saveSilently();
        renderTelegram(body);
      });
    });
    $$("[data-wiz-ext]", body).forEach((b) => {
      b.addEventListener("click", () => br.openExternal(b.dataset.wizExt));
    });
    $("#wizCopyNewbot", body)?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText("/newbot");
        br.toast("Команда /newbot скопирована", "ok");
      } catch {
        br.toast("Скопируй вручную: /newbot", "info");
      }
    });

    function syncTgStepStates() {
      const tok = ($("#wizTgToken", body)?.value || "").trim();
      const chatInp = $("#wizTgChat", body);
      const cid = chatInp ? chatInp.value.trim() : String(br.getConfig()?.telegram_bot?.chat_id || "").trim();
      br.setConfigPath("telegram_bot.bot_token", tok);
      if (chatInp) br.setConfigPath("telegram_bot.chat_id", cid);
      br.setConfigPath("telegram_bot.enabled", true);

      const okTok = isValidToken(tok);
      const okBoth = okTok && Boolean(cid);

      $("#wizTgStep1", body)?.classList.toggle("is-done", okTok);
      const s1Num = $("#wizTgStep1Num", body);
      if (s1Num) s1Num.textContent = okTok ? "✓" : "1";
      $("#wizTgStep1Badge", body)?.classList.toggle("hidden", !okTok);

      const s2El = $("#wizTgStep2", body);
      if (s2El) {
        s2El.classList.toggle("is-done", okBoth);
        s2El.classList.toggle("is-locked", !okTok && !cid);
      }
      const s2Num = $("#wizTgStep2Num", body);
      if (s2Num) s2Num.textContent = okBoth ? "✓" : "2";
      const s2Badge = $("#wizTgStep2Badge", body);
      if (s2Badge) {
        s2Badge.className = `wiz-pill ${okBoth ? "ok" : ""}`;
        s2Badge.textContent = okBoth ? "✓ Подключён" : "Определится сам";
      }
      const testBtn = $("#wizTestTg", body);
      if (testBtn) testBtn.disabled = !okTok;
      const s2Hint = $("#wizTgStep2Hint", body);
      if (s2Hint) {
        s2Hint.textContent = okTok
          ? "Проверит токен и откроет твоего бота"
          : "Сначала вставь токен на шаге 1";
      }
    }

    $("#wizTgToken", body)?.addEventListener("input", syncTgStepStates);
    $("#wizTgChat", body)?.addEventListener("input", syncTgStepStates);
    $("#wizTgVoice", body)?.addEventListener("change", (e) => {
      const on = Boolean(e.target.checked);
      br.setConfigPath("telegram_bot.voice_bot_enabled", on);
      $("#wizTgStep3", body)?.classList.toggle("is-done", on);
      const s3Num = $("#wizTgStep3Num", body);
      if (s3Num) s3Num.textContent = on ? "✓" : "3";
    });

    $("#wizTgSendTest", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#wizTgRes", body);
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Отправляю тестовое сообщение…";
      resEl.classList.remove("hidden");
      try {
        await saveSilently();
        const res = await br.api("POST", "/api/test/telegram", {
          ...br.getConfig().telegram_bot,
          send_test: true,
        });
        if (res?.ok) {
          resEl.className = "notice ok";
          resEl.textContent = "✓ Тестовое сообщение отправлено в Telegram!";
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось отправить тест. Проверь токен и Chat ID.";
        }
      } catch {
        resEl.className = "notice err";
        resEl.textContent = "Не удалось отправить сообщение. Проверь интернет.";
      } finally {
        btn.disabled = false;
      }
    });

    $("#wizTestTg", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#wizTgRes", body);
      const waitBox = $("#wizTgWaitBox", body);
      const waitText = $("#wizTgWaitText", body);
      const waitStatus = $("#wizTgWaitStatus", body);
      const openBotBtn = $("#wizOpenMyTgBot", body);
      const curCfg = br.getConfig()?.telegram_bot || {};
      const tok = String(curCfg.bot_token || "").trim();
      const cid = String(curCfg.chat_id || "").trim();
      if (!tok) return;

      if (tgPollTimer) {
        clearInterval(tgPollTimer);
        tgPollTimer = null;
      }
      btn.disabled = true;
      waitBox?.classList.add("hidden");
      resEl.className = "notice";
      resEl.textContent = "Проверяю бота…";
      resEl.classList.remove("hidden");

      try {
        await saveSilently();
        const res = await br.api("POST", "/api/test/telegram", {
          bot_token: tok,
          chat_id: cid,
          send_test_if_found: true,
        });
        if (res?.ok && res.chat_id) {
          br.setConfigPath("telegram_bot.chat_id", String(res.chat_id));
          br.setConfigPath("telegram_bot.enabled", true);
          await saveSilently();
          br.toast("Telegram-бот подключён!", "ok");
          setMascot("party", "Бот на связи! Теперь мы сможем переписываться и болтать голосом в Telegram.", "ok");
          renderTelegram(body);
          return;
        }
        if (res?.conflict) {
          resEl.className = "notice info";
          resEl.textContent = res.hint || "Бот уже запущен в другом месте — введи Chat ID вручную ниже.";
          return;
        }
        if (res?.ok && res.bot_username) {
          resEl.classList.add("hidden");
          const uname = res.bot_username;
          if (waitText) {
            waitText.textContent = `Бот @${uname} найден! Нажми кнопку ниже и отправь ему «Start» в Telegram — я сам подхвачу чат.`;
          }
          if (openBotBtn) {
            openBotBtn.onclick = () => br.openExternal(`https://t.me/${uname}?start=zhora`);
          }
          if (waitStatus) waitStatus.textContent = "Жду /start в Telegram…";
          waitBox?.classList.remove("hidden");

          let attempts = 0;
          tgPollTimer = setInterval(async () => {
            attempts += 1;
            if (attempts > 36) {
              clearInterval(tgPollTimer);
              tgPollTimer = null;
              if (waitStatus) waitStatus.textContent = "Ожидание истекло. Нажми «Подключить бота» ещё раз или введи Chat ID вручную ниже.";
              return;
            }
            if (waitStatus) waitStatus.textContent = `Жду /start в Telegram… (${Math.round(attempts * 2.5)} с)`;
            try {
              const pollRes = await br.api("POST", "/api/test/telegram", {
                bot_token: tok,
                chat_id: "",
                send_test_if_found: true,
              });
              if (pollRes?.ok && pollRes.chat_id) {
                clearInterval(tgPollTimer);
                tgPollTimer = null;
                br.setConfigPath("telegram_bot.chat_id", String(pollRes.chat_id));
                br.setConfigPath("telegram_bot.enabled", true);
                await saveSilently();
                br.toast("Telegram-бот подключён!", "ok");
                setMascot("party", "Бот на связи! Теперь мы сможем переписываться и болтать голосом в Telegram.", "ok");
                renderTelegram(body);
              } else if (pollRes?.conflict) {
                clearInterval(tgPollTimer);
                tgPollTimer = null;
                waitBox?.classList.add("hidden");
                resEl.className = "notice info";
                resEl.textContent = pollRes.hint || "Обнаружен конфликт с другим процессом бота.";
                resEl.classList.remove("hidden");
              }
            } catch {
              // transient poll error — keep waiting
            }
          }, 2500);
          return;
        }
        resEl.className = "notice err";
        resEl.textContent = res?.error || "Проверь токен и попробуй снова.";
      } catch {
        resEl.className = "notice err";
        resEl.textContent = "Не удалось проверить бота. Проверь интернет и токен.";
      } finally {
        btn.disabled = false;
      }
    });

    setFooter({ nextText: "Далее →" });
  }

  function renderIntegrations(body) {
    const br = B();
    const cfg = br.getConfig();
    setMascot(
      "telegram",
      `${greetPrefix()}выбери дополнительные штуки, которые тебе пригодятся. Всё необязательно — можно просто нажать «Дальше».`,
      "warm"
    );

    const LEAD_PRESETS = [60, 30, 15, 10, 5, 2];
    const normalizeLeads = (raw) => {
      if (!Array.isArray(raw)) return [10, 2];
      return [...new Set(raw.map((x) => Math.round(Number(x))).filter((n) => Number.isFinite(n) && n >= 1 && n <= 180))].sort((a, b) => b - a);
    };
    const formatLeadSummary = (arr) => {
      if (!arr.length) return "";
      if (arr.length === 1) return `за ${arr[0]} мин`;
      return `за ${arr.slice(0, -1).join(", ")} и ${arr[arr.length - 1]} мин`;
    };
    const calLeads = normalizeLeads(cfg?.calendar?.remind_leads);
    const allLeadChoices = [...new Set([...LEAD_PRESETS, ...calLeads])].sort((a, b) => b - a);
    const CAL_PROVIDERS = {
      google: {
        label: "Google",
        url: "https://calendar.google.com/calendar/u/0/r/settings",
        hint: "Настройки календаря → «Секретный адрес в формате iCal»",
      },
      yandex: {
        label: "Яндекс",
        url: "https://calendar.yandex.ru/",
        hint: "Наведи на календарь → ⚙ Настройки → Экспорт → ссылка <code>.ics</code>",
      },
      icloud: {
        label: "Apple iCloud",
        url: "https://www.icloud.com/calendar/",
        hint: "Значок шеринга у календаря → «Публичный календарь»",
      },
      outlook: {
        label: "Outlook",
        url: "https://outlook.live.com/calendar/0/options/calendar/SharedCalendars",
        hint: "Опубликовать календарь → скопируй ссылку ICS",
      },
    };
    const normalizeIcsUrl = (raw) => String(raw || "").trim().replace(/^webcal:\/\//i, "https://");
    const inferCalName = (url, fallbackKey = "") => {
      try {
        const host = new URL(normalizeIcsUrl(url)).hostname.toLowerCase();
        if (host.includes("google.")) return "Google";
        if (host.includes("yandex.")) return "Яндекс";
        if (host.includes("icloud.com") || host.includes("apple.com")) return "Apple iCloud";
        if (host.includes("outlook.") || host.includes("office365.") || host.includes("live.com")) return "Outlook";
        if (host.includes("mail.ru")) return "Mail.ru";
      } catch {}
      return (CAL_PROVIDERS[fallbackKey]?.label) || "Календарь";
    };
    const maskCalUrl = (url) => {
      try {
        const u = new URL(normalizeIcsUrl(url));
        const parts = u.pathname.split("/").filter(Boolean);
        const tail = parts.length ? parts[parts.length - 1] : "";
        const shortTail = tail.length > 18 ? `…${tail.slice(-14)}` : tail;
        return shortTail ? `${u.hostname}/…/${shortTail}` : u.hostname;
      } catch {
        return "ссылка .ics";
      }
    };
    const getCalFeeds = () => {
      const cal = br.getConfig()?.calendar || {};
      const out = [];
      const seen = new Set();
      if (Array.isArray(cal.ics_urls)) {
        for (const item of cal.ics_urls) {
          const url = normalizeIcsUrl(typeof item === "string" ? item : item?.url);
          if (!url || seen.has(url)) continue;
          seen.add(url);
          const name = (typeof item === "object" ? String(item?.name || "").trim() : "") || inferCalName(url);
          out.push({ name, url });
        }
      }
      if (!out.length) {
        const legacy = normalizeIcsUrl(cal.ics_url || "");
        if (legacy) out.push({ name: inferCalName(legacy), url: legacy });
      }
      return out;
    };
    const setCalFeeds = (feeds) => {
      br.setConfigPath("calendar.ics_urls", feeds);
      br.setConfigPath("calendar.ics_url", feeds[0]?.url || "");
    };
    const calFeeds = getCalFeeds();
    const curCalProv = CAL_PROVIDERS[calProvider] || CAL_PROVIDERS.google;
    const showAddBox = calFeeds.length === 0 || calAddOpen;
    const speakOn = cfg?.calendar?.speak_reminders !== false;
    const trkOrgId = String(cfg?.tracker?.org_id || "").trim();
    const trkTok = String(cfg?.tracker?.oauth_token || "").trim();
    const trkHasOrg = Boolean(trkOrgId);
    const trkHasTok = Boolean(trkTok);
    const trkConnected = trkHasOrg && trkHasTok && !trkEditing;
    const trkHrs = Number(cfg?.tracker?.daily_hours || 8);

    const glHost = String(cfg?.gitlab?.host || "").trim() || "gitlab.com";
    const glTok = String(cfg?.gitlab?.token || "").trim();
    const glHasTok = Boolean(glTok);
    const glConnected = Boolean(glHost && glHasTok && !glEditing);

    const calDesc = calFeeds.length > 1
      ? `Подключено календарей: ${calFeeds.length}${speakOn && calLeads.length ? ` · напоминания ${formatLeadSummary(calLeads)}` : ""}`
      : (speakOn && calLeads.length
          ? `Расписание встреч и напоминания ${formatLeadSummary(calLeads)}`
          : "Расписание встреч и голосовые напоминания");

    const items = [
      {
        id: "calendar",
        ico: "📅",
        title: "Календарь",
        desc: calDesc,
        on: Boolean(cfg?.calendar?.enabled),
        bodyHtml: `
          ${calFeeds.length ? `
            <div class="cal-feed-list" style="margin-bottom:10px">
              ${calFeeds.map((f, idx) => `
                <div class="cal-feed-item">
                  <span class="cal-feed-dot" aria-hidden="true"></span>
                  <span class="cal-feed-badge">${esc(f.name)}</span>
                  <div class="cal-feed-meta">
                    <div class="cal-feed-url">${esc(maskCalUrl(f.url))}</div>
                  </div>
                  <button type="button" class="cal-feed-del" data-wiz-cal-del="${idx}" title="Удалить" aria-label="Удалить ${esc(f.name)}">×</button>
                </div>
              `).join("")}
            </div>
          ` : ""}
          ${showAddBox ? `
            <div class="cal-add-box">
              <div class="cal-add-head">
                <div class="cal-add-chips">
                  ${Object.entries(CAL_PROVIDERS).map(([k, p]) => `
                    <button type="button" class="wiz-chip ${calProvider === k ? "active" : ""}" data-wiz-cal-prov="${k}">${esc(p.label)}</button>
                  `).join("")}
                </div>
                <div class="cal-add-head-right">
                  <button type="button" class="btn-link" data-wiz-ext="${esc(curCalProv.url)}">Открыть ↗</button>
                  ${calFeeds.length ? `<button type="button" class="cal-feed-del" id="wizCalCloseAdd" title="Скрыть" aria-label="Скрыть">×</button>` : ""}
                </div>
              </div>
              <p class="cal-add-hint">${curCalProv.hint}</p>
              <div class="cal-add-bar">
                <input type="text" id="wizCalUrl" placeholder="Вставь ссылку .ics…" autocomplete="off" spellcheck="false" />
                <button type="button" class="btn secondary sm" id="wizCalAction">Вставить</button>
              </div>
            </div>
          ` : `
            <button type="button" class="btn ghost sm cal-add-trigger" id="wizCalToggleAdd">+ Добавить ещё календарь</button>
          `}
          <div class="notice hidden" id="wizResCal" style="margin-bottom:10px"></div>
          <label class="switch-row" for="wizCalSpeak" style="border:none;padding:4px 0">
            <div><div class="switch-title">Озвучивать напоминания</div></div>
            <input type="checkbox" class="toggle" id="wizCalSpeak" ${speakOn ? "checked" : ""} />
          </label>
          ${speakOn ? `
            <div class="field" style="margin-top:8px;margin-bottom:0">
              <label>Напоминать за</label>
              <div class="cal-leads-wrap">
                ${allLeadChoices.map((m) => `
                  <button type="button" class="wiz-chip ${calLeads.includes(m) ? "active" : ""}" data-wiz-cal-lead="${m}">${m} мин</button>
                `).join("")}
                <div class="cal-lead-add">
                  <input type="number" id="wizCalLeadCustom" min="1" max="180" placeholder="Своё" aria-label="Своё время напоминания в минутах" />
                  <button type="button" class="btn secondary sm" id="wizCalLeadAdd">+</button>
                </div>
              </div>
            </div>
          ` : ""}`,
      },
      {
        id: "tracker",
        ico: "📋",
        title: "Яндекс Трекер",
        desc: "Твои задачи и утренний план дня в Telegram",
        on: Boolean(cfg?.tracker?.enabled),
        bodyHtml: trkConnected ? `
          <div class="wiz-int-connected">
            <span class="cal-feed-dot" aria-hidden="true"></span>
            <div class="wiz-int-connected-meta">
              <strong>Яндекс Трекер подключён</strong>
              <small>${trkDisplayName ? `${esc(trkDisplayName)} · ` : ""}Org ID: ${esc(trkOrgId)}</small>
            </div>
            <button type="button" class="btn ghost sm" id="wizTrkEdit">Изменить</button>
          </div>
          <div class="wiz-hrs-row">
            <span>Рабочий день:</span>
            ${[6, 7, 8, 9, 10].map((h) => `
              <button type="button" class="wiz-chip ${trkHrs === h ? "active" : ""}" data-wiz-trk-hrs="${h}">${h} ч</button>
            `).join("")}
          </div>
        ` : `
          <div class="wiz-step-stack" style="gap:10px">
            <div class="wiz-mini-step compact ${trkHasOrg ? "is-done" : ""}" id="wizTrkStep1">
              <div class="wiz-mini-head">
                <div class="wiz-mini-title-row">
                  <span class="wiz-mini-num" id="wizTrkStep1Num">${trkHasOrg ? "✓" : "1"}</span>
                  <strong>ID организации</strong>
                </div>
                <button type="button" class="btn-link" data-wiz-ext="https://tracker.yandex.ru/settings">Открыть настройки ↗</button>
              </div>
              <div class="wiz-mini-desc">Скопируй «ID организации для API» сверху страницы.</div>
              <div class="cal-add-bar">
                <input type="text" id="wizTrkOrg" placeholder="Например: 123456" value="${esc(trkOrgId)}" autocomplete="off" />
                <button type="button" class="btn secondary sm" id="wizTrkOrgPaste">${trkHasOrg ? "✓" : "Вставить"}</button>
              </div>
            </div>

            <div class="wiz-mini-step compact" id="wizTrkStep2">
              <div class="wiz-mini-head">
                <div class="wiz-mini-title-row">
                  <span class="wiz-mini-num">2</span>
                  <strong>Токен доступа</strong>
                </div>
                <button type="button" class="btn-link" data-wiz-ext="https://oauth.yandex.ru/client/new">Создать приложение ↗</button>
              </div>
              <div class="wiz-mini-desc">Отметь право «Яндекс Трекер → Чтение», вставь ClientID и получи токен.</div>
              <div class="cal-add-bar" style="margin-bottom:8px">
                <input type="text" id="wizTrkClientId" placeholder="ClientID приложения…" value="${esc(trkClientIdDraft)}" autocomplete="off" />
                <button type="button" class="btn secondary sm" id="wizTrkGetTok">Получить токен ↗</button>
              </div>
              <div class="cal-add-bar">
                ${secretInputHtml({ id: "wizTrkTok", placeholder: "Вставь токен y0_… или ссылку из браузера", value: trkTok })}
                <button type="button" class="btn ${trkHasTok ? "primary" : "secondary"} sm" id="wizTrkConnect">${trkHasTok ? "Подключить" : "Вставить"}</button>
              </div>
            </div>
          </div>
          <div class="notice hidden" id="wizResTrk" style="margin-top:10px"></div>`,
      },
      {
        id: "gitlab",
        ico: "🦊",
        title: "GitLab",
        desc: "Проверка твоих MR, пайплайнов и задач",
        on: Boolean(cfg?.gitlab?.enabled),
        bodyHtml: glConnected ? `
          <div class="wiz-int-connected">
            <span class="cal-feed-dot" aria-hidden="true"></span>
            <div class="wiz-int-connected-meta">
              <strong>GitLab подключён</strong>
              <small>${glDisplayName ? `@${esc(glDisplayName)} · ` : ""}${esc(glHost)}</small>
            </div>
            <button type="button" class="btn ghost sm" id="wizGlEdit">Изменить</button>
          </div>
        ` : `
          <div class="wiz-step-stack" style="gap:10px">
            <div class="wiz-mini-step compact ${glHost ? "is-done" : ""}" id="wizGlStep1">
              <div class="wiz-mini-head">
                <div class="wiz-mini-title-row">
                  <span class="wiz-mini-num">${glHost ? "✓" : "1"}</span>
                  <strong>Адрес GitLab</strong>
                </div>
              </div>
              <input type="text" id="wizGlHost" placeholder="gitlab.com" value="${esc(cfg?.gitlab?.host || "gitlab.com")}" autocomplete="off" />
            </div>

            <div class="wiz-mini-step compact" id="wizGlStep2">
              <div class="wiz-mini-head">
                <div class="wiz-mini-title-row">
                  <span class="wiz-mini-num">2</span>
                  <strong>Токен доступа</strong>
                </div>
                <button type="button" class="btn-link" id="wizGlCreateTok">Создать токен ↗</button>
              </div>
              <div class="wiz-mini-desc">Имя и право <code>read_api</code> уже подставлены — создай и скопируй токен.</div>
              <div class="cal-add-bar">
                ${secretInputHtml({ id: "wizGlTok", placeholder: "Вставь токен glpat-…", value: glTok })}
                <button type="button" class="btn ${glHasTok ? "primary" : "secondary"} sm" id="wizGlConnect">${glHasTok ? "Подключить" : "Вставить"}</button>
              </div>
            </div>
          </div>
          <div class="notice hidden" id="wizResGl" style="margin-top:10px"></div>`,
      },
      {
        id: "pc_control",
        ico: "💻",
        title: "Управление компьютером",
        desc: "Открывать сайты и приложения, менять громкость и усыплять ПК голосом",
        on: Boolean(cfg?.pc_control?.enabled),
        bodyHtml: `<p class="muted small" style="margin:0;line-height:1.5">Пока компьютер включён и приложение открыто, колонка сможет им управлять по защищённому локальному каналу. Если ПК спит или выключен — Жора просто скажет, что компьютер не в сети.</p>`,
      },
    ];

    const prevScroll = body.scrollTop;
    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Дополнительные функции</div>
      <h1 class="wiz-title">Подключим ещё что-нибудь?</h1>
      <p class="wiz-lead">Всё опционально — включай только то, чем пользуешься. Параметры откроются прямо здесь.</p>

      <div class="wiz-int-list">
        ${items.map((it) => {
          if (it.soon) {
            return `<div class="wiz-int-card" style="opacity:0.7">
              <div class="wiz-int-head">
                <div class="wiz-int-left">
                  <span class="wiz-int-ico">${it.ico}</span>
                  <div><strong>${esc(it.title)}</strong><small>${esc(it.desc)}</small></div>
                </div>
                <span class="wiz-pill">Скоро</span>
              </div>
            </div>`;
          }
          const expanded = openIntegrations.has(it.id) || (it.on && it.id !== "pc_control");
          return `<div class="wiz-int-card ${it.on ? "is-on" : ""}" data-int-card="${it.id}">
            <div class="wiz-int-head" data-int-head="${it.id}">
              <div class="wiz-int-left">
                <span class="wiz-int-ico">${it.ico}</span>
                <div><strong>${esc(it.title)}</strong><small>${esc(it.desc)}</small></div>
              </div>
              <input type="checkbox" class="toggle" data-int-toggle="${it.id}" ${it.on ? "checked" : ""} aria-label="Включить ${esc(it.title)}" />
            </div>
            ${expanded ? `<div class="wiz-int-body">${it.bodyHtml}</div>` : ""}
          </div>`;
        }).join("")}
      </div>
    </div>`;
    body.scrollTop = prevScroll;

    $$("[data-int-toggle]", body).forEach((cb) => {
      cb.addEventListener("click", (e) => e.stopPropagation());
      cb.addEventListener("change", () => {
        const id = cb.dataset.intToggle;
        br.setConfigPath(`${id}.enabled`, cb.checked);
        if (cb.checked) openIntegrations.add(id);
        else openIntegrations.delete(id);
        saveSilently();
        renderIntegrations(body);
      });
    });
    $$("[data-int-head]", body).forEach((h) => {
      h.addEventListener("click", () => {
        const id = h.dataset.intHead;
        if (openIntegrations.has(id)) openIntegrations.delete(id);
        else openIntegrations.add(id);
        renderIntegrations(body);
      });
    });

    $$("[data-wiz-ext]", body).forEach((b) => {
      b.addEventListener("click", () => br.openExternal(b.dataset.wizExt));
    });
    $$("[data-wiz-cal-prov]", body).forEach((chip) => {
      chip.addEventListener("click", () => {
        calProvider = chip.dataset.wizCalProv;
        openIntegrations.add("calendar");
        renderIntegrations(body);
      });
    });

    const runIntegrationTest = async (btn, resEl, endpoint, section) => {
      if (!resEl) return;
      if (btn) btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю…";
      resEl.classList.remove("hidden");
      try {
        await saveSilently();
        const payload = section === "calendar"
          ? { ics_urls: getCalFeeds() }
          : br.getConfig()[section];
        const res = await br.api("POST", endpoint, payload);
        if (res?.ok) {
          resEl.className = "notice ok";
          if (section === "calendar" && typeof res.events_next_7d === "number") {
            const failNote = Array.isArray(res.failed) && res.failed.length
              ? ` (не ответил: ${res.failed.map((f) => f.name).join(", ")})`
              : "";
            if (res.calendars_total > 1) {
              resEl.textContent = `Календари подключены (${res.calendars_ok}/${res.calendars_total})${failNote}! Встреч на 7 дней: ${res.events_next_7d}${res.next_event ? `. Ближайшая: «${res.next_event}»` : ""}`;
            } else {
              resEl.textContent = `Календарь подключён! Встреч на 7 дней: ${res.events_next_7d}${res.next_event ? `. Ближайшая: «${res.next_event}»` : ""}`;
            }
          } else if (section === "tracker" && res.display) {
            resEl.textContent = `Яндекс Трекер подключён (${res.display})!`;
          } else if (section === "gitlab" && res.username) {
            resEl.textContent = `GitLab подключён (${res.username})!`;
          } else {
            resEl.textContent = res.message || "Подключено и работает!";
          }
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось подключиться — проверь данные.";
        }
      } catch {
        resEl.className = "notice err";
        resEl.textContent = "Ошибка проверки подключения.";
      } finally {
        if (btn) btn.disabled = false;
      }
    };

    // Bind inline integration fields
    const calUrlInp = $("#wizCalUrl", body);
    const calResEl = $("#wizResCal", body);
    const calActionBtn = $("#wizCalAction", body);
    const syncCalActionLabel = () => {
      if (!calActionBtn) return;
      calActionBtn.textContent = (calUrlInp?.value || "").trim() ? "Добавить" : "Вставить";
    };
    const addCalFeed = async (rawUrl) => {
      const clean = normalizeIcsUrl(rawUrl);
      if (!clean || !/^https?:\/\//i.test(clean)) {
        br.toast("Вставь корректную ссылку .ics (https:// или webcal://)", "warn");
        calUrlInp?.focus();
        return;
      }
      const existing = getCalFeeds();
      if (existing.some((f) => f.url === clean)) {
        br.toast("Этот календарь уже добавлен", "info");
        if (calUrlInp) calUrlInp.value = "";
        syncCalActionLabel();
        return;
      }
      const name = inferCalName(clean, calProvider);
      if (calActionBtn) calActionBtn.disabled = true;
      if (calResEl) {
        calResEl.className = "notice";
        calResEl.textContent = `Проверяю «${name}»…`;
        calResEl.classList.remove("hidden");
      }
      try {
        const res = await br.api("POST", "/api/test/calendar", { single_url: clean, name });
        if (res?.ok) {
          const next = [...existing, { name, url: clean }];
          setCalFeeds(next);
          br.setConfigPath("calendar.enabled", true);
          calAddOpen = false;
          openIntegrations.add("calendar");
          await saveSilently();
          br.toast(`Добавлен «${name}» · встреч на 7 дней: ${res.events_next_7d ?? 0}`, "ok");
          renderIntegrations(body);
        } else if (calResEl) {
          calResEl.className = "notice err";
          calResEl.textContent = res?.error || "Не удалось загрузить календарь — проверь ссылку.";
        }
      } catch {
        if (calResEl) {
          calResEl.className = "notice err";
          calResEl.textContent = "Ошибка проверки ссылки календаря.";
        }
      } finally {
        if (calActionBtn) calActionBtn.disabled = false;
      }
    };

    $("#wizCalToggleAdd", body)?.addEventListener("click", () => {
      calAddOpen = true;
      openIntegrations.add("calendar");
      renderIntegrations(body);
      $("#wizCalUrl", body)?.focus({ preventScroll: true });
    });
    $("#wizCalCloseAdd", body)?.addEventListener("click", () => {
      calAddOpen = false;
      renderIntegrations(body);
    });

    $$("[data-wiz-cal-del]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.wizCalDel);
        const cur = getCalFeeds();
        const removed = cur[idx];
        const next = cur.filter((_, i) => i !== idx);
        setCalFeeds(next);
        openIntegrations.add("calendar");
        await saveSilently();
        if (removed) br.toast(`Удалён «${removed.name}»`, "info");
        renderIntegrations(body);
      });
    });

    calUrlInp?.addEventListener("input", (e) => {
      const clean = normalizeIcsUrl(e.target.value);
      if (clean !== e.target.value.trim()) e.target.value = clean;
      syncCalActionLabel();
    });
    calUrlInp?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addCalFeed(calUrlInp.value);
      }
    });
    calUrlInp?.addEventListener("paste", () => {
      setTimeout(() => {
        const clean = normalizeIcsUrl(calUrlInp.value);
        calUrlInp.value = clean;
        syncCalActionLabel();
        if (/^https?:\/\//i.test(clean)) {
          addCalFeed(clean);
        }
      }, 40);
    });
    calActionBtn?.addEventListener("click", async () => {
      const curVal = (calUrlInp?.value || "").trim();
      if (curVal) {
        addCalFeed(curVal);
        return;
      }
      try {
        const txt = await navigator.clipboard.readText();
        const clean = normalizeIcsUrl(txt);
        if (!clean || !/^https?:\/\//i.test(clean)) {
          br.toast("В буфере нет ссылки .ics", "warn");
          calUrlInp?.focus();
          return;
        }
        if (calUrlInp) calUrlInp.value = clean;
        syncCalActionLabel();
        addCalFeed(clean);
      } catch {
        br.toast("Вставь ссылку в поле (Ctrl+V)", "info");
        calUrlInp?.focus();
      }
    });

    beforeNextStep = async () => {
      const pending = normalizeIcsUrl($("#wizCalUrl", body)?.value || "");
      if (pending && /^https?:\/\//i.test(pending)) {
        const cur = getCalFeeds();
        if (!cur.some((f) => f.url === pending)) {
          setCalFeeds([...cur, { name: inferCalName(pending, calProvider), url: pending }]);
          br.setConfigPath("calendar.enabled", true);
          await saveSilently();
        }
      }
      return true;
    };
    $("#wizCalSpeak", body)?.addEventListener("change", (e) => {
      br.setConfigPath("calendar.speak_reminders", e.target.checked);
      openIntegrations.add("calendar");
      saveSilently();
      renderIntegrations(body);
    });
    $$("[data-wiz-cal-lead]", body).forEach((chip) => {
      chip.addEventListener("click", () => {
        const m = Number(chip.dataset.wizCalLead);
        const cur = normalizeLeads(br.getConfig()?.calendar?.remind_leads);
        const next = cur.includes(m) ? cur.filter((x) => x !== m) : [...cur, m].sort((a, b) => b - a);
        br.setConfigPath("calendar.remind_leads", next);
        openIntegrations.add("calendar");
        saveSilently();
        renderIntegrations(body);
      });
    });
    const addCustomCalLead = () => {
      const inp = $("#wizCalLeadCustom", body);
      const val = Math.round(Number(inp?.value || 0));
      if (!Number.isFinite(val) || val < 1 || val > 180) {
        br.toast("Укажи число от 1 до 180 минут", "warn");
        return;
      }
      const cur = normalizeLeads(br.getConfig()?.calendar?.remind_leads);
      const next = [...new Set([...cur, val])].sort((a, b) => b - a);
      br.setConfigPath("calendar.remind_leads", next);
      openIntegrations.add("calendar");
      saveSilently();
      renderIntegrations(body);
    };
    $("#wizCalLeadAdd", body)?.addEventListener("click", addCustomCalLead);
    $("#wizCalLeadCustom", body)?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addCustomCalLead();
      }
    });

    // Yandex Tracker progressive 2-step wiring
    $("#wizTrkEdit", body)?.addEventListener("click", () => {
      trkEditing = true;
      openIntegrations.add("tracker");
      renderIntegrations(body);
    });
    $$("[data-wiz-trk-hrs]", body).forEach((chip) => {
      chip.addEventListener("click", () => {
        br.setConfigPath("tracker.daily_hours", Number(chip.dataset.wizTrkHrs));
        openIntegrations.add("tracker");
        saveSilently();
        renderIntegrations(body);
      });
    });

    const trkOrgInp = $("#wizTrkOrg", body);
    const trkOrgBtn = $("#wizTrkOrgPaste", body);
    const trkTokInp = $("#wizTrkTok", body);
    const trkConnectBtn = $("#wizTrkConnect", body);
    const trkResEl = $("#wizResTrk", body);
    const syncTrkUI = () => {
      const hasOrgNow = Boolean((trkOrgInp?.value || "").trim());
      const hasTokNow = Boolean((trkTokInp?.value || "").trim());
      $("#wizTrkStep1", body)?.classList.toggle("is-done", hasOrgNow);
      const s1Num = $("#wizTrkStep1Num", body);
      if (s1Num) s1Num.textContent = hasOrgNow ? "✓" : "1";
      if (trkOrgBtn) trkOrgBtn.textContent = hasOrgNow ? "✓" : "Вставить";
      if (trkConnectBtn) {
        trkConnectBtn.textContent = hasTokNow ? "Подключить" : "Вставить";
        trkConnectBtn.classList.toggle("primary", hasTokNow);
        trkConnectBtn.classList.toggle("secondary", !hasTokNow);
      }
    };
    const extractOAuthToken = (raw) => {
      const s = String(raw || "").trim();
      const m = s.match(/[#?&]access_token=([^&]+)/i);
      if (m && m[1]) {
        return { token: decodeURIComponent(m[1]).trim(), extracted: true };
      }
      return { token: s, extracted: false };
    };
    const verifyTracker = async () => {
      const org = (trkOrgInp?.value || br.getConfig()?.tracker?.org_id || "").trim();
      const tok = (trkTokInp?.value || br.getConfig()?.tracker?.oauth_token || "").trim();
      if (!org) {
        br.toast("Сначала укажи ID организации (шаг 1)", "warn");
        trkOrgInp?.focus({ preventScroll: true });
        return;
      }
      if (!tok) {
        br.toast("Сначала вставь токен доступа (шаг 2)", "warn");
        trkTokInp?.focus({ preventScroll: true });
        return;
      }
      br.setConfigPath("tracker.org_id", org);
      br.setConfigPath("tracker.oauth_token", tok);
      if (trkConnectBtn) trkConnectBtn.disabled = true;
      if (trkResEl) {
        trkResEl.className = "notice";
        trkResEl.textContent = "Проверяю подключение к Трекеру…";
        trkResEl.classList.remove("hidden");
      }
      try {
        const res = await br.api("POST", "/api/test/tracker", {
          org_id: org,
          oauth_token: tok,
        });
        if (res?.ok) {
          br.setConfigPath("tracker.enabled", true);
          if (res.org_type) br.setConfigPath("tracker.org_type", res.org_type);
          trkDisplayName = res.display || "";
          trkEditing = false;
          openIntegrations.add("tracker");
          await saveSilently();
          br.toast(`Яндекс Трекер подключён${trkDisplayName ? ` (${trkDisplayName})` : ""}!`, "ok");
          renderIntegrations(body);
        } else if (trkResEl) {
          trkResEl.className = "notice err";
          trkResEl.textContent = res?.error || "Не удалось подключиться — проверь токен и ID организации.";
        }
      } catch {
        if (trkResEl) {
          trkResEl.className = "notice err";
          trkResEl.textContent = "Ошибка проверки Трекера.";
        }
      } finally {
        if (trkConnectBtn) trkConnectBtn.disabled = false;
      }
    };

    trkOrgInp?.addEventListener("input", (e) => {
      br.setConfigPath("tracker.org_id", e.target.value.trim());
      syncTrkUI();
    });
    trkOrgBtn?.addEventListener("click", async () => {
      if ((trkOrgInp?.value || "").trim()) return;
      try {
        const txt = (await navigator.clipboard.readText()).trim();
        if (!txt) {
          br.toast("Буфер обмена пуст", "warn");
          return;
        }
        if (trkOrgInp) trkOrgInp.value = txt;
        br.setConfigPath("tracker.org_id", txt);
        syncTrkUI();
        if ((trkTokInp?.value || "").trim()) verifyTracker();
      } catch {
        br.toast("Вставь ID организации (Ctrl+V)", "info");
        trkOrgInp?.focus({ preventScroll: true });
      }
    });
    $("#wizTrkClientId", body)?.addEventListener("input", (e) => {
      trkClientIdDraft = e.target.value.trim();
    });
    $("#wizTrkGetTok", body)?.addEventListener("click", () => {
      const cid = ($("#wizTrkClientId", body)?.value || trkClientIdDraft || "").trim();
      if (!cid) {
        br.toast("Сначала вставь ClientID приложения из Яндекс OAuth", "warn");
        $("#wizTrkClientId", body)?.focus({ preventScroll: true });
        return;
      }
      br.openExternal(`https://oauth.yandex.ru/authorize?response_type=token&client_id=${encodeURIComponent(cid)}`);
    });
    trkTokInp?.addEventListener("input", (e) => {
      const { token, extracted } = extractOAuthToken(e.target.value);
      if (extracted) {
        e.target.value = token;
        br.toast("Токен извлечён из ссылки!", "ok");
      }
      br.setConfigPath("tracker.oauth_token", token);
      syncTrkUI();
    });
    trkTokInp?.addEventListener("paste", () => {
      setTimeout(() => {
        const { token, extracted } = extractOAuthToken(trkTokInp.value);
        trkTokInp.value = token;
        br.setConfigPath("tracker.oauth_token", token);
        syncTrkUI();
        if (extracted) br.toast("Токен извлечён из ссылки!", "ok");
        if (token && (trkOrgInp?.value || "").trim()) {
          verifyTracker();
        }
      }, 40);
    });
    trkTokInp?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        verifyTracker();
      }
    });
    trkConnectBtn?.addEventListener("click", async () => {
      const curTok = (trkTokInp?.value || "").trim();
      if (curTok) {
        verifyTracker();
        return;
      }
      try {
        const txt = (await navigator.clipboard.readText()).trim();
        if (!txt) {
          br.toast("Буфер обмена пуст", "warn");
          return;
        }
        const { token, extracted } = extractOAuthToken(txt);
        if (trkTokInp) trkTokInp.value = token;
        br.setConfigPath("tracker.oauth_token", token);
        syncTrkUI();
        if (extracted) br.toast("Токен извлечён из ссылки!", "ok");
        if ((trkOrgInp?.value || "").trim()) {
          verifyTracker();
        } else {
          br.toast("Теперь укажи ID организации (шаг 1)", "info");
          trkOrgInp?.focus({ preventScroll: true });
        }
      } catch {
        br.toast("Вставь токен в поле (Ctrl+V)", "info");
        trkTokInp?.focus({ preventScroll: true });
      }
    });

    // GitLab progressive 2-step wiring
    $("#wizGlEdit", body)?.addEventListener("click", () => {
      glEditing = true;
      openIntegrations.add("gitlab");
      renderIntegrations(body);
    });
    const glHostInp = $("#wizGlHost", body);
    const glTokInp = $("#wizGlTok", body);
    const glConnectBtn = $("#wizGlConnect", body);
    const glResEl = $("#wizResGl", body);
    const syncGlUI = () => {
      const hasTokNow = Boolean((glTokInp?.value || "").trim());
      if (glConnectBtn) {
        glConnectBtn.textContent = hasTokNow ? "Подключить" : "Вставить";
        glConnectBtn.classList.toggle("primary", hasTokNow);
        glConnectBtn.classList.toggle("secondary", !hasTokNow);
      }
    };
    const verifyGitLab = async () => {
      const rawHost = (glHostInp?.value || br.getConfig()?.gitlab?.host || "gitlab.com").trim();
      const host = rawHost.replace(/^https?:\/\//i, "").replace(/\/+$/, "") || "gitlab.com";
      const tok = (glTokInp?.value || br.getConfig()?.gitlab?.token || "").trim();
      if (!tok) {
        br.toast("Сначала вставь токен GitLab", "warn");
        glTokInp?.focus({ preventScroll: true });
        return;
      }
      br.setConfigPath("gitlab.host", host);
      br.setConfigPath("gitlab.token", tok);
      if (glConnectBtn) glConnectBtn.disabled = true;
      if (glResEl) {
        glResEl.className = "notice";
        glResEl.textContent = "Проверяю подключение к GitLab…";
        glResEl.classList.remove("hidden");
      }
      try {
        const res = await br.api("POST", "/api/test/gitlab", { host, token: tok });
        if (res?.ok) {
          br.setConfigPath("gitlab.enabled", true);
          glDisplayName = res.username || "";
          glEditing = false;
          openIntegrations.add("gitlab");
          await saveSilently();
          br.toast(`GitLab подключён${glDisplayName ? ` (@${glDisplayName})` : ""}!`, "ok");
          renderIntegrations(body);
        } else if (glResEl) {
          glResEl.className = "notice err";
          const msg = res?.error || "Не удалось подключиться — проверь адрес и токен.";
          if (res?.timeout) {
            glResEl.innerHTML = `<div>${esc(msg)}</div><div class="action-row compact" style="margin-top:8px"><button type="button" class="btn secondary sm" id="wizGlSaveAnyway">Сохранить без проверки</button></div>`;
            $("#wizGlSaveAnyway", glResEl)?.addEventListener("click", async () => {
              br.setConfigPath("gitlab.host", host);
              br.setConfigPath("gitlab.token", tok);
              br.setConfigPath("gitlab.enabled", true);
              glDisplayName = "";
              glEditing = false;
              openIntegrations.add("gitlab");
              await saveSilently();
              br.toast("GitLab сохранён без проверки", "info");
              renderIntegrations(body);
            });
          } else {
            glResEl.textContent = msg;
          }
        }
      } catch {
        if (glResEl) {
          glResEl.className = "notice err";
          glResEl.textContent = "Ошибка проверки GitLab.";
        }
      } finally {
        if (glConnectBtn) glConnectBtn.disabled = false;
      }
    };
    glHostInp?.addEventListener("input", (e) => {
      br.setConfigPath("gitlab.host", e.target.value.trim());
    });
    $("#wizGlCreateTok", body)?.addEventListener("click", () => {
      const rawHost = (glHostInp?.value || br.getConfig()?.gitlab?.host || "").trim();
      const host = rawHost.replace(/^https?:\/\//i, "").replace(/\/+$/, "") || "gitlab.com";
      br.openExternal(`https://${host}/-/user_settings/personal_access_tokens?name=Station+Zhora&scopes=read_api`);
    });
    glTokInp?.addEventListener("input", (e) => {
      br.setConfigPath("gitlab.token", e.target.value.trim());
      syncGlUI();
    });
    glTokInp?.addEventListener("paste", () => {
      setTimeout(() => {
        const val = glTokInp.value.trim();
        br.setConfigPath("gitlab.token", val);
        syncGlUI();
        if (val.startsWith("glpat-") && val.length >= 16) verifyGitLab();
      }, 40);
    });
    glTokInp?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        verifyGitLab();
      }
    });
    glConnectBtn?.addEventListener("click", async () => {
      const curTok = (glTokInp?.value || "").trim();
      if (curTok) {
        verifyGitLab();
        return;
      }
      try {
        const txt = (await navigator.clipboard.readText()).trim();
        if (!txt) {
          br.toast("Буфер обмена пуст", "warn");
          return;
        }
        if (glTokInp) glTokInp.value = txt;
        br.setConfigPath("gitlab.token", txt);
        syncGlUI();
        verifyGitLab();
      } catch {
        br.toast("Вставь токен в поле (Ctrl+V)", "info");
        glTokInp?.focus({ preventScroll: true });
      }
    });

    setFooter({
      secText: "Пропустить всё",
      secHandler: () => nextStep(),
      nextText: "Дальше — к колонке →",
    });
  }

  function renderStationMode(body) {
    const br = B();
    const cfg = br.getConfig();
    const mode = cfg?.station?.mode === "pc_bridge" ? "pc_bridge" : "standalone";
    br.setConfigPath("station.mode", mode);
    const hasAppVpn = Boolean(cfg?.station?.vpn_enabled && String(cfg?.station?.vpn_config || "").trim());
    const wwCb = $("#optProvWakeword");
    const wwEnabled = wwCb ? wwCb.checked : true;
    const wwModeEl = $("#optProvWakewordMode");
    const wwMode = wwModeEl ? wwModeEl.value : "zhora_only";

    setMascot(
      "engineer",
      "Переходим к самому главному! Советую автономный режим — один раз настроил, и я живу прямо в колонке 24/7 без компьютера.",
      "warm"
    );

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Режим работы</div>
      <h1 class="wiz-title">Как будет работать колонка?</h1>
      <p class="wiz-lead">Главный приоритет — полная автономность. Но если нужно голосовое управление компьютером, есть опциональный режим моста.</p>

      <div class="wiz-choice-grid">
        <button type="button" class="wiz-choice-card ${mode === "standalone" ? "active" : ""}" data-wiz-mode="standalone">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">⚡</span>
            <span class="wiz-pill ok">Приоритет · Без ПК</span>
          </div>
          <div class="wiz-choice-title">Автономно на колонке</div>
          <div class="wiz-choice-desc">Работает 24/7 сама по себе: AI, VPN, Spotify и Telegram живут внутри колонки. Компьютер нужен только один раз.</div>
        </button>

        <button type="button" class="wiz-choice-card ${mode === "pc_bridge" ? "active" : ""}" data-wiz-mode="pc_bridge">
          <div class="wiz-choice-head">
            <span class="wiz-choice-emoji">💻</span>
            <span class="wiz-pill">Опционально</span>
          </div>
          <div class="wiz-choice-title">Вместе с компьютером</div>
          <div class="wiz-choice-desc">ПК выступает мостом: позволяет управлять компьютером голосом и делит VPN компьютера с колонкой (включая Spotify).</div>
        </button>
      </div>

      ${mode === "pc_bridge" && !hasAppVpn ? `
        <div class="notice" style="margin:0 0 12px">
          <strong>Как работает VPN в режиме моста:</strong> на следующем шаге попросим поставить VPN на компьютере на паузу всего на 2–3 минуты (файлы установки скачиваются напрямую без VPN). Сразу после настройки включи его обратно — Жора автоматически раздаст VPN компьютера на колонку через локальный прокси, включая Spotify и нейросеть.
        </div>
      ` : ""}

      <div class="wiz-card">
        <label class="switch-row" for="wizWwToggle" style="border:none;padding:2px 0">
          <div>
            <div class="switch-title">Откликаться на слово «Жора»</div>
            <div class="switch-desc">Проверено на Станции Мини 2. Если модель не подойдёт — автоматически останется «Алиса».</div>
          </div>
          <input type="checkbox" class="toggle" id="wizWwToggle" ${wwEnabled ? "checked" : ""} />
        </label>
        <div class="field ${wwEnabled ? "" : "hidden"}" id="wizWwModeWrap" style="margin-top:12px">
          <label for="wizWwMode">Режим отклика</label>
          <select id="wizWwMode">
            <option value="zhora_only" ${wwMode === "zhora_only" ? "selected" : ""}>Только «Жора» (меньше ложных срабатываний)</option>
            <option value="zhora_and_alisa" ${wwMode === "zhora_and_alisa" ? "selected" : ""}>«Жора» и «Алиса» (оба слова)</option>
          </select>
        </div>
      </div>
    </div>`;

    $$("[data-wiz-mode]", body).forEach((b) => {
      b.addEventListener("click", () => {
        br.setConfigPath("station.mode", b.dataset.wizMode);
        saveSilently();
        renderStationMode(body);
      });
    });
    $("#wizWwToggle", body)?.addEventListener("change", (e) => {
      const checked = e.target.checked;
      if (wwCb) wwCb.checked = checked;
      $("#wizWwModeWrap", body)?.classList.toggle("hidden", !checked);
    });
    $("#wizWwMode", body)?.addEventListener("change", (e) => {
      if (wwModeEl) wwModeEl.value = e.target.value;
    });

    setFooter({ nextText: "Далее — подготовка →" });
  }

  function renderPreflight(body) {
    const br = B();
    const cfg = br.getConfig();
    const st = br.getStatus() || {};
    const lanIp = st.lan_ip || "определяется…";
    const hasAppVpn = Boolean(cfg?.station?.vpn_enabled && String(cfg?.station?.vpn_config || "").trim());
    setMascot(
      "shield",
      hasAppVpn
        ? "Два важных пункта на 2 минуты, чтобы всё прошло с первого раза. Если ты добавил ключ VPN — Жора сам скачает всё нужное без системного VPN!"
        : "Два важных пункта на 2 минуты, чтобы всё прошло с первого раза. Выключи системный VPN на время перехвата — сразу после настройки его можно вернуть!",
      "warn"
    );

    body.innerHTML = `<div class="wiz-inner">
      <div class="wiz-eyebrow">Перед поиском</div>
      <h1 class="wiz-title">Быстрая проверка за 10 секунд</h1>
      <p class="wiz-lead">${hasAppVpn
        ? "Из-за стороннего VPN на компьютере локальная сеть и порт 53 блокируются — поставь его на паузу. Встроенный VPN Жоры продолжит работать тихо внутри приложения."
        : "Из-за стороннего VPN на компьютере локальная сеть и порт 53 блокируются — поставь его на паузу на 2–3 минуты. Файлы установки обычно скачиваются напрямую, а после настройки VPN можно включить обратно."}</p>

      <div class="wiz-check-card">
        <span class="wiz-check-num">1</span>
        <div>
          <h3>Выключи сторонние VPN-клиенты на этом компьютере</h3>
          <p>${hasAppVpn
            ? "Happ, Amnezia, Clash, Outline, WireGuard — поставь на паузу или закрой в трее. Встроенный VPN Жоры не мешает прошивке и сам скачает компоненты установки."
            : "Happ, Amnezia, Clash, Outline, WireGuard — поставь на паузу или закрой в трее. После завершения настройки колонки VPN можно сразу включить обратно."}</p>
        </div>
      </div>

      <div class="wiz-check-card">
        <span class="wiz-check-num">2</span>
        <div>
          <h3>Компьютер и колонка в одном Wi-Fi</h3>
          <p>Проверь, что колонка включена в розетку и подключена к той же домашней сети, что и этот ПК (твой локальный адрес: <code>${esc(lanIp)}</code>).</p>
        </div>
      </div>
    </div>`;

    setFooter({
      secText: "Пропустить прошивку",
      secHandler: () => close({ markDone: true }),
      nextText: "Готово — найти колонку →",
    });
  }

  async function runWizardScan(body) {
    const br = B();
    scanBusy = true;
    scanError = "";
    renderDiscoverBody(body);
    try {
      const res = window.zhoraDesktop?.discoverStations
        ? await window.zhoraDesktop.discoverStations()
        : await br.api("GET", "/api/station/discover");
      const raw = res?.devices || res?.stations || [];
      discoveredSpeakers = Array.isArray(raw) ? raw.filter((d) => d && d.ip) : [];
      if (discoveredSpeakers.length === 1) {
        selectedSpeaker = discoveredSpeakers[0];
      } else if (discoveredSpeakers.length > 0 && !selectedSpeaker) {
        selectedSpeaker = discoveredSpeakers[0];
      }
    } catch (e) {
      scanError = "Не удалось просканировать сеть. Проверь Wi-Fi и попробуй ещё раз.";
    } finally {
      scanBusy = false;
      if (STEPS[curIdx] === "discover_speaker" && isOpen) {
        renderDiscoverBody(body);
      }
    }
  }

  function renderDiscoverSpeaker(body) {
    renderDiscoverBody(body);
    if (!scanBusy && discoveredSpeakers.length === 0) {
      runWizardScan(body);
    }
  }

  function renderDiscoverBody(body) {
    const br = B();
    if (scanBusy) {
      setMascot("engineer", "Сканирую домашний Wi-Fi… Обычно это занимает 3–5 секунд.", "cyan");
      body.innerHTML = `<div class="wiz-inner">
        <div class="wiz-eyebrow">Поиск колонки</div>
        <h1 class="wiz-title">Ищу твою Яндекс Станцию</h1>
        <p class="wiz-lead">Проверяю устройства в твоей локальной сети…</p>
        <div class="wiz-card">
          <div class="wiz-radar">
            <div class="wiz-radar-rings">
              <span></span><span></span><span></span>
              <div class="wiz-radar-core">📡</div>
            </div>
            <div class="muted small">Подожди пару секунд…</div>
          </div>
        </div>
      </div>`;
      setFooter({ nextVisible: false });
      return;
    }

    if (discoveredSpeakers.length === 1) {
      const sp = discoveredSpeakers[0];
      const spName = sp.name || sp.label || "Яндекс Станция";
      const ready = Boolean(sp.ssh_open || sp.ready);
      selectedSpeaker = sp;

      setMascot("party", `Нашёл! Это «${spName}». Подтверди — и начнём настройку.`, "ok");
      body.innerHTML = `<div class="wiz-inner">
        <div class="wiz-eyebrow">Найдена колонка</div>
        <h1 class="wiz-title">Это твоя колонка?</h1>
        <p class="wiz-lead">Обнаружил одну Яндекс Станцию в твоей сети.</p>

        <div class="wiz-found-hero">
          <div>
            <strong>${esc(spName)}</strong>
            <div class="muted small">В домашнем Wi-Fi · ${esc(sp.ip)}</div>
          </div>
          <span class="wiz-pill ${ready ? "ok" : "amber"}">${ready ? "Уже готова к Жоре" : "Нужна настройка"}</span>
        </div>

        <div class="action-row compact" style="margin-bottom:16px">
          <button type="button" class="btn secondary sm" id="wizRescan">Искать снова</button>
          <button type="button" class="btn ghost sm" id="wizShowManualIp">Указать IP вручную</button>
        </div>
        <div class="wiz-card hidden" id="wizManualIpCard">
          <div class="field">
            <label for="wizManualIp">IP-адрес колонки</label>
            <div class="input-row">
              <input type="text" id="wizManualIp" placeholder="Например: 192.168.0.115" value="${esc(sp.ip)}" />
              <button type="button" class="btn secondary sm" id="wizUseManualIp">Использовать</button>
            </div>
          </div>
        </div>
      </div>`;

      setFooter({
        nextText: ready ? "Проверить и обновить →" : "Да, это моя — настроить! →",
        nextDisabled: false,
      });
    } else if (discoveredSpeakers.length > 1) {
      setMascot("engineer", `Нашёл сразу ${discoveredSpeakers.length} колонки! Выбери ту, которую настраиваем сейчас.`, "cyan");
      body.innerHTML = `<div class="wiz-inner">
        <div class="wiz-eyebrow">Найдено колонок: ${discoveredSpeakers.length}</div>
        <h1 class="wiz-title">Выбери нужную колонку</h1>
        <p class="wiz-lead">Нажми на свою Яндекс Станцию, чтобы продолжить.</p>

        <div class="wiz-speaker-list">
          ${discoveredSpeakers.map((sp, i) => {
            const active = selectedSpeaker?.ip === sp.ip;
            const ready = Boolean(sp.ssh_open || sp.ready);
            return `<div class="wiz-speaker-row ${active ? "active" : ""}" data-wiz-pick="${i}">
              <div>
                <strong>${esc(sp.name || sp.label || "Яндекс Станция")}</strong>
                <div class="muted small">${esc(sp.ip)}</div>
              </div>
              <span class="wiz-pill ${ready ? "ok" : "amber"}">${ready ? "Готова к Жоре" : "Нужна настройка"}</span>
            </div>`;
          }).join("")}
        </div>
        <div class="action-row compact">
          <button type="button" class="btn secondary sm" id="wizRescan">Искать снова</button>
        </div>
      </div>`;
      $$("[data-wiz-pick]", body).forEach((row) => {
        row.addEventListener("click", () => {
          const sp = discoveredSpeakers[Number(row.dataset.wizPick)];
          if (!sp) return;
          selectedSpeaker = sp;
          br.setConfigPath("station.ip", sp.ip);
          if (sp.mac) br.setConfigPath("station.mac", sp.mac);
          if (sp.platform) br.setConfigPath("station.platform", sp.platform);
          renderDiscoverBody(body);
        });
      });
      setFooter({ nextText: "Настроить выбранную →", nextDisabled: !selectedSpeaker });
    } else {
      setMascot("troubleshoot", "Пока не вижу колонку в Wi-Fi. Не страшно — проверь 4 коротких пункта ниже или введи её IP вручную.", "warn");
      const manualVal = br.getConfig()?.station?.ip || "";
      body.innerHTML = `<div class="wiz-inner">
        <div class="wiz-eyebrow">Не найдена</div>
        <h1 class="wiz-title">Колонка пока не отозвалась</h1>
        <p class="wiz-lead">${esc(scanError || "Иногда роутер или VPN прячет устройства в локальной сети. Это легко исправить.")}</p>

        <div class="wiz-card">
          <ol class="wiz-steps-list" style="margin:0">
            <li>Убедись, что колонка включена в розетку и уже говорит.</li>
            <li>Проверь, что ПК и колонка в <strong>одной</strong> сети Wi-Fi (не гостевой).</li>
            <li>Выключи <strong>все</strong> VPN-программы на компьютере (и в трее).</li>
            <li>Попробуй перезагрузить колонку по питанию и нажать «Искать снова».</li>
          </ol>
        </div>

        <div class="wiz-card">
          <div class="wiz-card-title">Или укажи адрес колонки вручную</div>
          <div class="input-row">
            <input type="text" id="wizManualIp" placeholder="Например: 192.168.0.115" value="${esc(manualVal)}" />
            <button type="button" class="btn secondary sm" id="wizUseManualIp">Проверить и взять</button>
          </div>
          <div class="notice hidden" id="wizManualRes" style="margin-top:8px"></div>
        </div>

        <div class="action-row compact">
          <button type="button" class="btn primary sm" id="wizRescan">Искать снова</button>
        </div>
      </div>`;
      setFooter({
        secText: "Пропустить в Пункт управления",
        secHandler: () => close({ markDone: true }),
        nextVisible: false,
      });
    }

    $("#wizRescan", body)?.addEventListener("click", () => runWizardScan(body));
    $("#wizShowManualIp", body)?.addEventListener("click", () => {
      $("#wizManualIpCard", body)?.classList.toggle("hidden");
    });
    $("#wizUseManualIp", body)?.addEventListener("click", async () => {
      const inp = $("#wizManualIp", body);
      const resEl = $("#wizManualRes", body);
      const ip = (inp?.value || "").trim();
      const validIpv4 = /^\d{1,3}(?:\.\d{1,3}){3}$/.test(ip) && ip.split(".").every((o) => Number(o) >= 0 && Number(o) <= 255);
      if (!validIpv4) {
        if (resEl) {
          resEl.className = "notice err";
          resEl.textContent = "Введи корректный IPv4-адрес, например 192.168.0.115";
          resEl.classList.remove("hidden");
        } else {
          br.toast("Введи корректный IPv4-адрес", "warn");
        }
        return;
      }
      br.setConfigPath("station.ip", ip);
      selectedSpeaker = { ip, name: "Яндекс Станция", ready: false };
      flashStarted = false;
      flashLastJob = null;
      flashLastStand = null;
      flashLastError = "";
      await saveSilently();
      goToStep("flash_speaker");
    });
    beforeNextStep = () => {
      if (selectedSpeaker?.ip) {
        br.setConfigPath("station.ip", selectedSpeaker.ip);
        if (selectedSpeaker.mac) br.setConfigPath("station.mac", selectedSpeaker.mac);
        if (selectedSpeaker.platform) br.setConfigPath("station.platform", selectedSpeaker.platform);
      }
      flashStarted = false;
      flashLastJob = null;
      flashLastStand = null;
      flashLastError = "";
      return true;
    };
  }

  // ---------------- Live Provisioning Coach & Recovery Tree ----------------

  async function startFlashFlow(body) {
    const br = B();
    const ip = (selectedSpeaker?.ip || br.getConfig()?.station?.ip || "").trim();
    if (!ip) {
      goToStep("discover_speaker");
      return;
    }
    const provInp = $("#f_prov_ip");
    if (provInp) provInp.value = ip;

    flashStarted = true;
    flashStarting = true;
    flashCleanupDone = false;
    flashForceResetGuide = false;
    flashHotspotInfo = null;
    flashHotspotStarting = false;
    flashHotspotError = "";
    flashHotspotAutoTried = false;
    flashHotspotStopped = false;
    flashHotspotFallbackNpcap = false;
    flashLastRenderedHtml = "";
    flashEthNpcapState = "";
    flashEthNpcapError = "";
    flashEthNpcapOpenUrl = "";
    flashExpertOpen = false;
    flashStuckOpen = false;
    flashRtrUserDraft = "admin";
    flashRtrPassDraft = "";
    flashLastError = "";
    flashLastJob = null;
    flashLastStand = null;
    flashStandStartedAt = Date.now();
    flashStandReadyAt = 0;
    renderFlashUI(body);

    const payload = br.collectProvisionPayload(ip);
    try {
      const curJob = await br.api("GET", "/api/provision/status").catch(() => null);
      if (curJob?.ok && curJob.state === "running") {
        flashLastJob = curJob;
      } else {
        const ins = await br.api("POST", "/api/provision/inspect", { ip });
        if (ins?.platform) br.setConfigPath("station.platform", ins.platform);
        if (ins?.mac) br.setConfigPath("station.mac", ins.mac);
        if (ins?.reachable && ins?.is_root) {
          const startRes = await br.api("POST", "/api/provision/start", payload);
          if (!startRes?.ok) {
            flashLastError = br.humanizeProvisionError(startRes?.error || "Не удалось запустить настройку колонки.");
          }
        } else {
          const mac = selectedSpeaker?.mac || ins?.mac || br.getConfig()?.station?.mac || "";
          const standRes = await br.api("POST", "/api/provision/stand/start", {
            mode: "activate",
            ip,
            dhcp_auto: true,
            mac,
            target_mac: mac,
          });
          if (!standRes?.ok) {
            flashLastError = br.humanizeProvisionError(standRes?.error || "Не удалось запустить стенд подключения.");
          } else if (standRes?.status) {
            flashLastStand = { ok: true, ...standRes.status };
          }
        }
      }
    } catch (err) {
      flashLastError = br.humanizeProvisionError(err?.message || "Не удалось запустить настройку колонки.");
    } finally {
      flashStarting = false;
      if (isOpen && STEPS[curIdx] === "flash_speaker") {
        renderFlashUI(body);
      }
    }

    if (flashPollTimer) clearInterval(flashPollTimer);
    flashPollTimer = setInterval(() => pollFlashTick(body), 1600);
    pollFlashTick(body);
  }

  async function pollFlashTick(body) {
    if (!isOpen || STEPS[curIdx] !== "flash_speaker") {
      clearInterval(flashPollTimer);
      flashPollTimer = null;
      return;
    }
    const br = B();
    try {
      const [standRes, jobRes] = await Promise.all([
        br.api("GET", "/api/provision/stand/status").catch(() => null),
        br.api("GET", "/api/provision/status").catch(() => null),
      ]);
      if (standRes?.ok) {
        flashLastStand = standRes;
        if (standRes.server_ready && !flashStandReadyAt) {
          flashStandReadyAt = Date.now();
        }
        if (standRes.l2_dns_active && flashEthNpcapState) {
          flashEthNpcapState = "";
          flashEthNpcapError = "";
        }
        const ethOnlyWin =
          br.bootInfo?.platform === "win32" &&
          (flashHotspotFallbackNpcap || !Boolean(standRes.wifi_available && standRes.hotspot_supported));
        if (
          ethOnlyWin &&
          flashEthNpcapState === "installing" &&
          standRes.npcap_installed &&
          !standRes.l2_dns_active
        ) {
          flashForceResetGuide = true;
          flashEthNpcapState = "restarting";
          renderFlashUI(body);
          const restartIp = (selectedSpeaker?.ip || br.getConfig()?.station?.ip || "").trim();
          const restartMac = selectedSpeaker?.mac || br.getConfig()?.station?.mac || "";
          await br.api("POST", "/api/provision/stand/stop").catch(() => {});
          const restarted = await br.api("POST", "/api/provision/stand/start", {
            mode: "activate",
            ip: restartIp,
            dhcp_auto: true,
            mac: restartMac,
            target_mac: restartMac,
            force_l2_arp: true,
          }).catch(() => null);
          if (restarted?.status) flashLastStand = { ok: true, ...restarted.status };
          flashEthNpcapState = "";
          flashEthNpcapError = "";
          flashStandReadyAt = Date.now();
          br.toast("Драйвер установлен — автоперехват включён!", "ok");
        }
      }
      if (jobRes?.ok) flashLastJob = jobRes;

      // Auto-transition stand ADB detected -> startProvisionJob (keep DNS stand alive until router restore)
      if (standRes?.adb_detected && (!jobRes || jobRes.state === "idle")) {
        const ip = (standRes.detected_ip || selectedSpeaker?.ip || br.getConfig()?.station?.ip || "").trim();
        if (ip) {
          const startRes = await br.api("POST", "/api/provision/start", br.collectProvisionPayload(ip));
          if (!startRes?.ok) {
            flashLastError = br.humanizeProvisionError(startRes?.error || "Не удалось начать установку на колонку.");
          }
        }
      }
      if (jobRes?.state === "done" && !flashCleanupDone) {
        flashCleanupDone = true;
        if (flashRouterApplied || standRes?.router_applied) {
          await br.api("POST", "/api/provision/router/restore", { router_ip: standRes?.router_ip || "" }).catch(() => null);
          flashRouterApplied = false;
        }
        if (standRes?.running) {
          await br.api("POST", "/api/provision/stand/stop").catch(() => {});
        }
      }
      renderFlashUI(body, { fromPoll: true });
    } catch {
      // silent transient poll issue
    }
  }

  function getNpcapInstallStepsHtml() {
    return `<div class="reset-steps" style="margin-top:10px;margin-bottom:12px">
      <div class="reset-step-card">
        <div class="reset-step-art">
          <span class="reset-step-num">1</span>
          <svg viewBox="0 0 180 78" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
            <rect x="28" y="10" width="124" height="58" rx="6" fill="#1e1b18" stroke="rgba(255,240,222,0.18)" stroke-width="1.2"/>
            <rect x="28" y="10" width="124" height="14" rx="6" fill="#2c2620"/>
            <text x="38" y="20" font-size="7.5" fill="#d6cbbd" font-family="sans-serif">Npcap Setup</text>
            <rect x="38" y="30" width="84" height="4" rx="2" fill="rgba(255,240,222,0.2)"/>
            <rect x="38" y="38" width="68" height="4" rx="2" fill="rgba(255,240,222,0.12)"/>
            <rect x="92" y="49" width="48" height="13" rx="4" fill="#eb953e"/>
            <text x="116" y="58" font-size="7.5" font-weight="700" text-anchor="middle" fill="#18130e" font-family="sans-serif">I Agree</text>
            <path d="M138 18 l5 2.2 v4.5 c0 3.2 -2.1 5.4 -5 6.8 c-2.9 -1.4 -5 -3.6 -5 -6.8 v-4.5 z" fill="#4dc484"/>
            <text x="138" y="28" font-size="7" font-weight="700" text-anchor="middle" fill="#141815" font-family="sans-serif">✓</text>
          </svg>
        </div>
        <div class="reset-step-title">Разреши запуск и прими условия</div>
        <div class="reset-step-desc">Жора сам скачает и откроет установщик. В окне Windows нажми «Да», а затем «I Agree».</div>
      </div>
      <div class="reset-step-card">
        <div class="reset-step-art">
          <span class="reset-step-num">2</span>
          <svg viewBox="0 0 180 78" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
            <rect x="28" y="10" width="124" height="58" rx="6" fill="#1e1b18" stroke="rgba(255,240,222,0.18)" stroke-width="1.2"/>
            <rect x="28" y="10" width="124" height="14" rx="6" fill="#2c2620"/>
            <text x="38" y="20" font-size="7.5" fill="#d6cbbd" font-family="sans-serif">Installation Options</text>
            <rect x="38" y="29" width="7" height="7" rx="1.5" fill="#2c2620" stroke="rgba(255,240,222,0.28)"/>
            <rect x="49" y="31" width="60" height="3.5" rx="1.5" fill="rgba(255,240,222,0.18)"/>
            <rect x="38" y="39" width="7" height="7" rx="1.5" fill="#4dc484"/>
            <text x="41.5" y="44.8" font-size="6.5" font-weight="700" text-anchor="middle" fill="#141815" font-family="sans-serif">✓</text>
            <rect x="49" y="41" width="74" height="3.5" rx="1.5" fill="rgba(255,240,222,0.22)"/>
            <rect x="92" y="50" width="48" height="13" rx="4" fill="#eb953e"/>
            <text x="116" y="59" font-size="7.5" font-weight="700" text-anchor="middle" fill="#18130e" font-family="sans-serif">Install</text>
          </svg>
        </div>
        <div class="reset-step-title">Галочки не меняй — жми Install</div>
        <div class="reset-step-desc">Все нужные пункты уже выбраны по умолчанию. Просто нажми «Install».</div>
      </div>
      <div class="reset-step-card">
        <div class="reset-step-art">
          <span class="reset-step-num">3</span>
          <svg viewBox="0 0 180 78" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
            <rect x="28" y="10" width="124" height="58" rx="6" fill="#1e1b18" stroke="rgba(255,240,222,0.18)" stroke-width="1.2"/>
            <rect x="28" y="10" width="124" height="14" rx="6" fill="#2c2620"/>
            <text x="38" y="20" font-size="7.5" fill="#d6cbbd" font-family="sans-serif">Completed</text>
            <rect x="38" y="33" width="104" height="8" rx="4" fill="rgba(255,240,222,0.1)"/>
            <rect x="38" y="33" width="104" height="8" rx="4" fill="#4dc484"/>
            <rect x="84" y="49" width="58" height="13" rx="4" fill="#4dc484"/>
            <text x="113" y="58" font-size="7" font-weight="700" text-anchor="middle" fill="#141815" font-family="sans-serif">Next → Finish</text>
          </svg>
        </div>
        <div class="reset-step-title">Дождись конца и нажми Finish</div>
        <div class="reset-step-desc">После «Next» и «Finish» Жора сам увидит драйвер и сразу включит автоперехват.</div>
      </div>
    </div>`;
  }

  async function startHotspotAuto(body) {
    if (flashHotspotStarting) return;
    const br = B();
    flashHotspotAutoTried = true;
    flashHotspotStarting = true;
    flashHotspotError = "";
    if (isOpen && STEPS[curIdx] === "flash_speaker") renderFlashUI(body);
    try {
      const res = await br.api("POST", "/api/provision/hotspot/start", {});
      if (res?.ok) {
        flashHotspotInfo = {
          ssid: res.ssid || "Wi-Fi",
          password: res.password || "",
          already_on: Boolean(res.already_on),
        };
        flashHotspotStopped = false;
        br.toast(`Временная сеть включена: ${flashHotspotInfo.ssid}`, "ok");
      } else {
        flashHotspotError = res?.error || "Временная Wi-Fi сеть на этом компьютере недоступна.";
        if (res?.hotspot_unavailable || res?.fallback_settings) {
          flashHotspotFallbackNpcap = true;
          if (flashLastStand?.npcap_installed && !flashLastStand?.l2_dns_active) {
            flashEthNpcapState = "restarting";
            if (isOpen && STEPS[curIdx] === "flash_speaker") renderFlashUI(body);
            const restartIp = (selectedSpeaker?.ip || br.getConfig()?.station?.ip || "").trim();
            const restartMac = selectedSpeaker?.mac || br.getConfig()?.station?.mac || "";
            await br.api("POST", "/api/provision/stand/stop").catch(() => {});
            const restarted = await br.api("POST", "/api/provision/stand/start", {
              mode: "activate",
              ip: restartIp,
              dhcp_auto: true,
              mac: restartMac,
              target_mac: restartMac,
              force_l2_arp: true,
            }).catch(() => null);
            if (restarted?.status) flashLastStand = { ok: true, ...restarted.status };
            flashEthNpcapState = "";
            flashStandReadyAt = Date.now();
            br.toast("Точка доступа недоступна — включил автоперехват через Npcap!", "ok");
          }
        }
      }
    } catch {
      flashHotspotError = "Не удалось автоматически включить временную Wi-Fi сеть.";
    } finally {
      flashHotspotStarting = false;
      if (isOpen && STEPS[curIdx] === "flash_speaker") renderFlashUI(body);
    }
  }

  function renderFlashSpeaker(body) {
    if (!flashStarted) {
      startFlashFlow(body);
      return;
    }
    if (!flashPollTimer && flashLastJob?.state !== "done") {
      flashPollTimer = setInterval(() => pollFlashTick(body), 1600);
      pollFlashTick(body);
    }
    renderFlashUI(body);
  }

  function renderFlashUI(body, opts = {}) {
    if (opts?.fromPoll) {
      const activeId = document.activeElement?.id || "";
      if (["wizRtrUser", "wizRtrPass", "wizResetModelSel"].includes(activeId)) {
        return;
      }
    }
    const br = B();
    const s = flashLastStand || {};
    const j = flashLastJob || {};
    const jobState = j.state || "";
    updateExitButtonVisibility();
    const isWin = br.bootInfo?.platform === "win32";
    const ip = (selectedSpeaker?.ip || br.getConfig()?.station?.ip || "").trim();
    const elapsedSec = flashStandStartedAt ? Math.floor((Date.now() - flashStandStartedAt) / 1000) : 0;
    if (s.server_ready && !flashStandReadyAt) {
      flashStandReadyAt = Date.now();
    }
    const readyElapsedSec = flashStandReadyAt ? Math.floor((Date.now() - flashStandReadyAt) / 1000) : 0;

    // Determine exact stage, pose, speech, and percent
    let pct = 5;
    let pose = "engineer";
    let mood = "cyan";
    let speech = "Подключаюсь к колонке… Не закрывай окно и не выключай питание.";
    let title = "Настраиваем колонку";
    let subtitle = "Следуй подсказкам ниже — почти всё я сделаю сам.";
    let extraHtml = "";
    let stepStates = ["running", "pending", "pending", "pending"];
    let stepLabels = ["Подключаю…", "Ожидание", "Ожидание", "Ожидание"];

    let liveActivityHtml = "";
    if (jobState === "done") {
      pct = 100;
      pose = "party";
      mood = "ok";
      speech = `Ура${userName() ? `, ${userName()}` : ""}! Я поселился в твоей колонке. Скажи мне: «Жора, привет!»`;
      title = "Готово! Колонка настроена";
      subtitle = "Можно закрывать окно и пользоваться.";
      stepStates = ["done", "done", "done", "done"];
      stepLabels = ["Готово", "Готово", "Готово", "Работает!"];
      try {
        localStorage.setItem("zhora_wizard_done", "1");
        localStorage.removeItem("zhora_wizard_step");
      } catch {}

      const confettiColors = ["#eb953e", "#72c8e6", "#4dc484", "#f5c470"];
      const confetti = Array.from({ length: 14 }, (_, i) => {
        const left = 6 + ((i * 7) % 88);
        const delay = ((i * 0.23) % 2.4).toFixed(2);
        const c = confettiColors[i % confettiColors.length];
        return `<i style="left:${left}%;bottom:8px;background:${c};animation-delay:${delay}s"></i>`;
      }).join("");

      const doneCfg = br.getConfig();
      const doneIsBridgeNoAppVpn = doneCfg?.station?.mode === "pc_bridge" && !(doneCfg?.station?.vpn_enabled && String(doneCfg?.station?.vpn_config || "").trim());

      extraHtml = `
        <div class="wiz-celebrate">
          <div class="wiz-confetti" aria-hidden="true">${confetti}</div>
          <h2>Станция Жора готова!</h2>
          <p class="muted small">Попробуй прямо сейчас:</p>
          <div class="wiz-celebrate-phrase">«Жора, привет! Какая погода?»</div>
          <button type="button" class="btn ghost sm wiz-donate-btn" id="wizOpenDonate">Угостить бобрика кофе ☕</button>
        </div>
        ${doneIsBridgeNoAppVpn ? `
          <div class="wiz-card">
            <div class="wiz-card-title">Включи VPN на компьютере обратно</div>
            <p class="muted small">Настройка колонки завершена — теперь можно снова включить свой VPN на компьютере (Happ, Amnezia и др.). Жора автоматически поделится им с колонкой для нейросети, Telegram и Spotify.</p>
          </div>` : ""}
        ${br.getConfig()?.spotify?.enabled ? `
          <div class="wiz-card">
            <div class="wiz-card-title">Один шаг для музыки в Spotify</div>
            <p class="muted small">Открой Spotify на телефоне или ПК (в том же Wi-Fi), нажми значок колонки (Spotify Connect) и выбери свою Станцию.</p>
          </div>` : ""}
        ${(flashHotspotInfo || String(s.detected_ip || "").startsWith("192.168.137.")) && !flashHotspotStopped ? `
          <div class="wiz-card">
            <div class="wiz-card-title">Последний штрих — верни колонку в домашний Wi-Fi</div>
            <p class="muted small">Открой «Дом с Алисой» и переключи Wi-Fi колонки обратно на твой домашний роутер — Жора и все настройки сохранятся.</p>
            ${flashHotspotInfo ? `
              <div class="action-row compact" style="margin-top:8px">
                <button type="button" class="btn secondary sm" id="wizStopHotspot">Выключить временную сеть</button>
              </div>` : ""}
          </div>` : ""}
        ${flashRouterApplied ? `
          <div class="wiz-recovery-box">
            <div class="wiz-recovery-title">Верни DNS роутера в исходное состояние</div>
            <p>Мы временно меняли DNS на роутере для подключения. Теперь нажми кнопку — я всё верну как было.</p>
            <button type="button" class="btn primary sm" id="wizRestoreRouter">Вернуть DNS роутера</button>
          </div>` : ""}
      `;
    } else if (jobState === "error" || flashLastError || s.last_error) {
      const rawErr = j.error || flashLastError || s.last_error || "Что-то пошло не так.";
      const friendly = br.humanizeProvisionError(rawErr);
      const stepMap = {
        connect: 0,
        backup: 0,
        cleanup: 0,
        lock_adb_ota: 0,
        install_ssh: 0,
        install_quasar_bridge: 1,
        install_standalone: 1,
        install_wakeword: 1,
        install_soloist: 2,
        reboot_verify: 3,
      };
      const errIdx = j.current_step && j.current_step in stepMap ? stepMap[j.current_step] : 0;
      pct = Math.max(10, Number(j.percent || 10));
      pose = "troubleshoot";
      mood = "warn";
      speech = "Спокойно, такое бывает! Нажми «Повторить» — я продолжу с места остановки и ничего не сломаю.";
      title = "Небольшая заминка";
      subtitle = "Уже выполненные шаги автоматически пропустятся.";
      stepStates = [0, 1, 2, 3].map((i) => (i < errIdx ? "done" : i === errIdx ? "error" : "pending"));
      stepLabels = [0, 1, 2, 3].map((i) => (i < errIdx ? "Готово" : i === errIdx ? "Нужна попытка" : "Ожидание"));
      extraHtml = `
        <div class="wiz-recovery-box err">
          <div class="wiz-recovery-title">Что случилось</div>
          <p>${esc(friendly)}</p>
          <div class="action-row compact">
            <button type="button" class="btn primary sm" id="wizFlashRetry">Повторить с места остановки</button>
            <button type="button" class="btn secondary sm" id="wizSendDiag">Отправить отчёт</button>
            <button type="button" class="btn ghost sm" id="wizCopyDiag">Скопировать диагностику</button>
          </div>
        </div>`;
    } else if (jobState === "running") {
      flashForceResetGuide = false;
      pct = Math.max(12, Math.min(98, Number(j.percent || 18)));
      pose = "engineer";
      mood = "cyan";
      speech = "Устанавливаю Жору прямо в колонку! Не отключай питание — скоро всё будет готово.";
      title = "Устанавливаю Жору…";
      subtitle = "Обычно занимает 1–3 минуты.";
      const st = Array.isArray(j.steps) ? j.steps : [];
      const rowGroups = [
        ["connect", "backup", "cleanup", "lock_adb_ota", "install_ssh"],
        ["install_quasar_bridge", "install_standalone", "install_wakeword"],
        ["install_soloist"],
        ["reboot_verify"],
      ];
      stepStates = rowGroups.map((ids) => {
        const grp = st.filter((x) => ids.includes(x.id));
        if (!grp.length) return "pending";
        if (grp.some((x) => x.status === "running")) return "running";
        if (grp.every((x) => x.status === "done" || x.status === "skipped")) return "done";
        if (grp.some((x) => x.status === "done")) return "running";
        return "pending";
      });
      stepLabels = rowGroups.map((ids, i) => {
        const grp = st.filter((x) => ids.includes(x.id));
        const runningItem = grp.find((x) => x.status === "running");
        if (runningItem) return runningItem.detail || "Выполняю…";
        if (stepStates[i] === "done") {
          const allSkipped = grp.length > 0 && grp.every((x) => x.status === "skipped");
          return allSkipped ? "Пропущен" : "Готово";
        }
        return "Ожидание";
      });
      const cur = st.find((x) => x.status === "running");
      const activeText = cur?.detail || cur?.title || "Выполняю установку…";
      const jobElapsed = j.started_at ? Math.max(0, Math.floor(Date.now() / 1000 - Number(j.started_at))) : elapsedSec;
      const mm = String(Math.floor(jobElapsed / 60)).padStart(2, "0");
      const ss = String(jobElapsed % 60).padStart(2, "0");
      liveActivityHtml = `<div class="wiz-live-status"><span class="wiz-live-dot" aria-hidden="true"></span><span class="wiz-live-text">${esc(activeText)}</span><span class="wiz-live-time">${mm}:${ss}</span></div>`;
    } else if (s.factory_ota_active && !s.adb_detected) {
      pct = 12;
      pose = "engineer";
      mood = "cyan";
      const ver = s.factory_ota_version ? s.factory_ota_version.split(".").slice(0, 4).join(".") : "";
      speech = "Отлично, поймал заводскую прошивку! Ставлю совместимую версию — не выключай колонку 2–3 минуты.";
      title = `Ставлю совместимую прошивку${ver ? ` (${ver})` : ""}`;
      subtitle = "Колонка перезагрузится сама, и я сразу продолжу установку Жоры.";
      stepLabels = ["Ставлю прошивку…", "Ожидание", "Ожидание", "Ожидание"];
    } else if ((s.tls_cert_rejected || flashForceResetGuide) && !s.adb_detected) {
      pct = 9;
      pose = "engineer";
      mood = "warn";
      const detectedPlat = flashResetModelOverride || s.factory_ota_platform || selectedSpeaker?.platform || br.getConfig()?.station?.platform || "yandexmini_2";
      const guide = br.getResetGuide(detectedPlat) || br.STATION_RESET_MODELS[0];
      speech = flashForceResetGuide
        ? `Хорошо, давай сделаем сброс для «${guide.name}» по картинкам — я уже жду и сразу всё поймаю!`
        : `На колонке стоит свежая прошивка. Сделай сброс для «${guide.name}» по картинкам — я уже жду и сам всё поймаю!`;
      title = `Нужен сброс ${guide.name}`;
      subtitle = "Три простых шага — после подключения к Wi-Fi Жора подхватит колонку сам.";
      stepLabels = ["Жду сброс…", "Ожидание", "Ожидание", "Ожидание"];

      const winHasWifi = Boolean(s.wifi_available && s.hotspot_supported) && !flashHotspotFallbackNpcap;
      if (isWin && winHasWifi && !flashHotspotInfo && !flashHotspotStarting && !flashHotspotAutoTried) {
        setTimeout(() => startHotspotAuto(body), 0);
      }

      let winBannerHtml = "";
      if (isWin && winHasWifi) {
        if (flashHotspotStarting) {
          winBannerHtml = `
            <div class="wiz-recovery-box" style="margin-top:12px">
              <div class="wiz-recovery-title">Включаю временную Wi-Fi сеть для колонки…</div>
              <p>Секунду — поднимаю защищённое подключение напрямую к компьютеру. Интернет на ПК не отключится.</p>
            </div>`;
        } else if (flashHotspotInfo) {
          winBannerHtml = `
            <div class="notice ok" style="margin-top:12px">
              <div class="notice-title">Временная Wi-Fi сеть готова</div>
              <div style="display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-top:8px">
                <span class="small">Имя сети: <strong>${esc(flashHotspotInfo.ssid || "Wi-Fi")}</strong>
                  <button type="button" class="btn ghost sm" id="wizCopyHsSsid" style="margin-left:4px;padding:2px 8px">Копировать</button>
                </span>
                ${flashHotspotInfo.password ? `
                <span class="small">Пароль: <strong>${esc(flashHotspotInfo.password)}</strong>
                  <button type="button" class="btn ghost sm" id="wizCopyHsPass" style="margin-left:4px;padding:2px 8px">Копировать</button>
                </span>` : ""}
              </div>
              <p class="muted small" style="margin:8px 0 0">На шаге 3 выбери в «Доме с Алисой» именно эту сеть — колонка подключится к Жоре напрямую.</p>
              ${s.windivert_active ? `<p class="small" style="color:var(--ok, #4dc484);margin:6px 0 0">● Защищённый перехват активен</p>` : ""}
            </div>`;
        } else if (flashHotspotError) {
          winBannerHtml = `
            <div class="wiz-recovery-box" style="margin-top:12px">
              <div class="wiz-recovery-title">Не удалось включить временную Wi-Fi сеть</div>
              <p>${esc(flashHotspotError)}</p>
              <div class="action-row compact">
                <button type="button" class="btn primary sm" id="wizStartHotspot">Включить временную сеть</button>
                <button type="button" class="btn secondary sm" id="wizOpenHotspotSettings">Открыть настройки хот-спота</button>
              </div>
            </div>`;
        }
      } else if (isWin && !winHasWifi) {
        if (s.l2_dns_active) {
          winBannerHtml = `
            <div class="notice ok" style="margin-top:12px">
              <div class="notice-title">Готово! Автоперехват включён</div>
              <p class="muted small" style="margin:6px 0 0">Теперь заверши сброс и подключи колонку к Wi-Fi в «Доме с Алисой».</p>
            </div>`;
        } else if (flashEthNpcapState === "downloading") {
          winBannerHtml = `
            <div class="wiz-recovery-box" style="margin-top:12px">
              <div class="wiz-recovery-title">Скачиваю компонент Npcap…</div>
              <p>Секунду — загружаю установщик автоматически, на сайт заходить не нужно.</p>
              ${getNpcapInstallStepsHtml()}
            </div>`;
        } else if (flashEthNpcapState === "installing") {
          winBannerHtml = `
            <div class="wiz-recovery-box" style="margin-top:12px">
              <div class="wiz-recovery-title">Заверши установку Npcap</div>
              <p>Окно Жоры не закрывай — как только нажмёшь «Finish», я сам продолжу.</p>
              ${getNpcapInstallStepsHtml()}
              <div class="action-row compact">
                <button type="button" class="btn primary sm" id="wizEthCheckNpcap">Проверить установку</button>
              </div>
            </div>`;
        } else if (flashEthNpcapState === "restarting") {
          winBannerHtml = `
            <div class="wiz-recovery-box" style="margin-top:12px">
              <div class="wiz-recovery-title">Автоперехват включается…</div>
              <p>Перезапускаю локальный стенд. Через пару секунд можно завершать сброс колонки.</p>
            </div>`;
        } else {
          winBannerHtml = `
            <div class="wiz-recovery-box" style="margin-top:12px">
              <div class="wiz-recovery-title">Сначала установи компонент Npcap (1 раз)</div>
              ${flashHotspotFallbackNpcap && flashHotspotError ? `<p class="muted small" style="margin:0 0 8px">${esc(flashHotspotError)} Переключился на автоперехват напрямую по локальной сети:</p>` : `<p>Установи небольшой сетевой компонент (~1 МБ) — Жора сам откроет установщик и продолжит настройку:</p>`}
              ${getNpcapInstallStepsHtml()}
              ${flashEthNpcapError ? `<p class="small" style="color:var(--err, #ff7b72);margin-top:2px">${esc(flashEthNpcapError)}</p>` : ""}
              <div class="action-row compact">
                <button type="button" class="btn primary sm" id="wizEthInstallNpcap">Установить Npcap</button>
                ${flashEthNpcapState === "error" ? `<button type="button" class="btn ghost sm" id="wizEthOpenNpcap">Скачать вручную</button>` : ""}
                ${flashHotspotFallbackNpcap ? `<button type="button" class="btn ghost sm" id="wizOpenHotspotSettings">Настройки хот-спота</button>` : ""}
              </div>
              <p class="muted small" style="margin:10px 0 0">💡 Или настрой колонку один раз с ноутбука с Wi-Fi — там это не понадобится.</p>
            </div>`;
        }
      }

      const showExpertRouter = readyElapsedSec >= 90 || (isWin && !winHasWifi && (s.dhcp_router_faster || readyElapsedSec >= 45));
      extraHtml = `
        ${winBannerHtml}
        <div class="notice warn" style="margin-top:12px">
          <div class="reset-head">
            <div class="notice-title">Инструкция для «${esc(guide.fullName)}»</div>
            <label class="reset-model-picker">
              <span class="reset-model-label">Модель:</span>
              <select id="wizResetModelSel" class="reset-model-select">
                ${br.STATION_RESET_MODELS.map((m) => `<option value="${esc(m.id)}" ${m.id === guide.id ? "selected" : ""}>${esc(m.name)}</option>`).join("")}
              </select>
            </label>
          </div>
          <div class="reset-steps">${br.getResetStepsHtml(guide.id)}</div>
          <div class="reset-footer"><span class="reset-footer-dot" aria-hidden="true"></span><span>Окно не закрывай — как только подключишь колонку к Wi-Fi, я сам продолжу.</span></div>
        </div>
        ${showExpertRouter ? `
          <details id="wizExpertDetails" class="subtle-details" style="margin-top:12px" ${flashExpertOpen ? "open" : ""}>
            <summary>Для опытных пользователей</summary>
            <div class="details-body">
              <p class="muted small" style="margin-bottom:8px">Если временная сеть недоступна или колонка не подхватывается, можно временно прописать DNS на роутере (с автоматическим откатом).</p>
              <div class="action-row compact">
                <button type="button" class="btn secondary sm" id="wizOpenRouterHelp">Настроить DNS на роутере</button>
              </div>
            </div>
          </details>` : ""}`;
    } else if (isWin && s.dns_blocked_locally) {
      pct = 6;
      pose = "troubleshoot";
      mood = "warn";
      speech = "Кажется, VPN на этом компьютере закрыл локальный порт 53. Поставь его на паузу на пару минут — и я сразу поймаю колонку!";
      title = "VPN на ПК мешает подключиться";
      subtitle = "Как только отключишь VPN на компьютере, всё пойдёт само.";
      stepLabels = ["Отключи VPN…", "Ожидание", "Ожидание", "Ожидание"];
      extraHtml = `
        <div class="wiz-recovery-box">
          <div class="wiz-recovery-title">Закрой VPN на компьютере на 2 минуты</div>
          <p>Happ, Amnezia, Clash или другой VPN блокирует локальный DNS. Выключи его, затем выдерни колонку из розетки на 5 секунд и включи обратно.</p>
          <div class="action-row compact">
            <button type="button" class="btn primary sm" id="wizFlashRetry">Проверить снова</button>
          </div>
        </div>`;
    } else if (s.server_ready) {
      if (s.http_quasar_seen) {
        pct = 10;
        pose = "engineer";
        mood = "cyan";
        title = "Открываю доступ к колонке";
        subtitle = "Колонка вышла на связь — осталось несколько секунд.";
        speech = "Поймал колонку! Включаю доступ — не выключай питание, осталось пару секунд.";
        stepLabels = ["Открываю доступ…", "Ожидание", "Ожидание", "Ожидание"];
      } else if (Number(s.dns_queries || 0) > 0) {
        pct = 8;
        pose = "engineer";
        mood = "warm";
        title = "Перезагрузи колонку по питанию";
        subtitle = "Я уже вижу колонку в сети! Перезагрузка запустит подключение к Жоре.";
        speech = "Я уже вижу твою колонку в сети! Выдерни её из розетки на 5 секунд и включи обратно — дальше всё пойдёт само.";
        stepLabels = ["Жду перезагрузку…", "Ожидание", "Ожидание", "Ожидание"];
        extraHtml = `
          <div class="wiz-recovery-box">
            <div class="wiz-recovery-title">Выдерни питание колонки на 5 секунд и включи обратно</div>
            <p>Колонка уже видит наш сервер, но обращается за настройкой только при включении. Окно не закрывай — после включения всё продолжится само.</p>
            ${readyElapsedSec >= 75 ? `
              <details id="wizStuckDetails" class="subtle-details" style="margin-top:10px" ${flashStuckOpen ? "open" : ""}>
                <summary>Если перезагрузка не помогла больше минуты…</summary>
                <div class="details-body">
                  <div class="action-row compact">
                    <button type="button" class="btn secondary sm" id="wizShowResetGuide">Уже перезагружал — показать сброс</button>
                    ${isWin && Boolean(s.wifi_available && s.hotspot_supported) && !flashHotspotFallbackNpcap ? `<button type="button" class="btn primary sm" id="wizStartHotspot">Включить временную сеть</button>` : ""}
                  </div>
                </div>
              </details>` : ""}
          </div>`;
      } else {
        pct = 5;
        pose = "engineer";
        mood = "warm";
        title = "Перезагрузи колонку по питанию";
        subtitle = "Выдерни кабель питания колонки на 5 секунд и вставь обратно — я сразу её поймаю.";
        speech = "Сервер готов! Выдерни колонку из розетки на 5 секунд и включи обратно — я сам подхвачу её в сети.";
        stepLabels = ["Жду перезагрузку…", "Ожидание", "Ожидание", "Ожидание"];
        extraHtml = `
          <div class="wiz-recovery-box">
            <div class="wiz-recovery-title">Выдерни питание колонки на 5 секунд и включи обратно</div>
            <p>Окно не закрывай — как только колонка загрузится, я автоматически продолжу настройку.</p>
            ${readyElapsedSec >= 75 ? `
              <details id="wizStuckDetails" class="subtle-details" style="margin-top:10px" ${flashStuckOpen ? "open" : ""}>
                <summary>Если перезагрузка не помогла больше минуты…</summary>
                <div class="details-body">
                  <div class="action-row compact">
                    <button type="button" class="btn secondary sm" id="wizShowResetGuide">Показать сброс колонки</button>
                    ${isWin && Boolean(s.wifi_available && s.hotspot_supported) && !flashHotspotFallbackNpcap ? `<button type="button" class="btn primary sm" id="wizStartHotspot">Включить временную сеть</button>` : ""}
                  </div>
                </div>
              </details>` : ""}
          </div>`;
      }
    } else if (flashStarting || !s.running) {
      pct = 3;
      pose = "engineer";
      mood = "cyan";
      title = "Подготавливаю подключение…";
      subtitle = "Проверяю колонку и подготавливаю нужные компоненты.";
      speech = "Секунду — проверяю колонку и готовлю всё для подключения. Сейчас появится запрос прав.";
      stepLabels = ["Подготовка…", "Ожидание", "Ожидание", "Ожидание"];
    } else {
      pct = 4;
      pose = "shield";
      mood = "warm";
      speech = isWin
        ? "Сейчас Windows попросит разрешение администратора — смело жми «Да», дальше всё пойдёт само!"
        : "Подтверди пароль компьютера в системном окне — дальше я всё сделаю сам.";
      stepLabels = [isWin ? "Жду «Да» в Windows" : "Жду пароль", "Ожидание", "Ожидание", "Ожидание"];
    }

    if (flashRouterFormOpen && jobState !== "done") {
      const routerAutoOk = Boolean(s.router_info?.auto_dns);
      const rtrIp = s.router_ip || "192.168.0.1";
      const localIp = s.local_ip || s.pc_ip || "";
      if (routerAutoOk) {
        extraHtml += `
          <div class="wiz-card" style="margin-top:12px">
            <div class="wiz-card-title">Автонастройка роутера (с откатом в 1 клик)</div>
            <p class="muted small" style="margin-bottom:10px">Введи пароль с наклейки снизу роутера. После установки колонки я сам верну исходный DNS.</p>
            <div class="field-grid">
              <div class="field"><label for="wizRtrUser">Логин</label><input type="text" id="wizRtrUser" value="${esc(flashRtrUserDraft || "admin")}" /></div>
              <div class="field"><label for="wizRtrPass">Пароль</label>${secretInputHtml({ id: "wizRtrPass", placeholder: "С наклейки роутера", value: flashRtrPassDraft || "" })}</div>
            </div>
            <div class="action-row compact">
              <button type="button" class="btn primary sm" id="wizApplyRouter">Настроить роутер</button>
              <button type="button" class="btn ghost sm" id="wizCloseRouter">Скрыть</button>
            </div>
            <div class="notice hidden" id="wizRtrRes" style="margin-top:8px"></div>
          </div>`;
      } else {
        extraHtml += `
          <div class="wiz-card" style="margin-top:12px">
            <div class="wiz-card-title">Ручная настройка DNS на роутере</div>
            <p class="muted small" style="margin-bottom:10px">Эта модель роутера не поддерживает автоматическую смену DNS — обычно проще использовать автоперехват через Npcap выше. Если хочешь вручную:</p>
            <ol class="wiz-steps-list">
              <li>Открой настройки роутера <a href="#" id="wizOpenRouterAdmin">${esc("http://" + rtrIp)} ↗</a>.</li>
              <li>Найди раздел <strong>Локальная сеть (LAN) → DHCP → Основной DNS</strong>.</li>
              <li>Впиши IP этого компьютера: <code>${esc(localIp || "узнай в параметрах сети")}</code>${localIp ? ` <button type="button" class="btn ghost sm" id="wizCopyPcIp" style="margin-left:4px;padding:2px 8px">Копировать</button>` : ""}</li>
              <li>Сохрани, затем перезагрузи колонку. После установки верни DNS в «Авто».</li>
            </ol>
            <div class="action-row compact">
              <button type="button" class="btn ghost sm" id="wizCloseRouter">Скрыть</button>
            </div>
          </div>`;
      }
    }

    setMascot(pose, speech, mood);

    const stepNames = [
      "Подключение к колонке",
      "Установка Жоры",
      "Подключение Spotify",
      "Перезагрузка и проверка",
    ];
    const progressActive = jobState === "running" || Boolean(s.factory_ota_active && !s.adb_detected) || Boolean(s.server_ready && jobState !== "done" && jobState !== "error");
    const prevScroll = body.scrollTop;
    const nextHtml = `<div class="wiz-inner">
      <div class="wiz-eyebrow">${jobState === "done" ? "Успех!" : "Настройка колонки"}</div>
      <h1 class="wiz-title">${esc(title)}</h1>
      <p class="wiz-lead">${esc(subtitle)}</p>

      <div class="wiz-card">
        <div class="wiz-progress-head">
          <span class="muted small">${esc(ip || "Яндекс Станция")}</span>
          <strong>${Math.round(pct)}%</strong>
        </div>
        <div class="progress-track"><div class="progress-fill ${progressActive ? "is-running" : ""}" style="width:${pct}%"></div></div>
        ${liveActivityHtml}
        <div class="consumer-steps" style="margin-top:14px">
          ${stepNames.map((nm, i) => `
            <div class="consumer-step ${stepStates[i]}">
              <span class="consumer-step-main"><span class="consumer-dot" aria-hidden="true"></span><span>${nm}</span></span>
              <span class="consumer-step-state">${esc(stepLabels[i])}</span>
            </div>
          `).join("")}
        </div>
      </div>

      ${extraHtml}
    </div>`;
    if (opts?.fromPoll && nextHtml === flashLastRenderedHtml) {
      return;
    }
    flashLastRenderedHtml = nextHtml;
    body.innerHTML = nextHtml;
    body.scrollTop = prevScroll;

    // Bind dynamic handlers
    $("#wizExpertDetails", body)?.addEventListener("toggle", (e) => {
      flashExpertOpen = Boolean(e.currentTarget.open);
    });
    $("#wizStuckDetails", body)?.addEventListener("toggle", (e) => {
      flashStuckOpen = Boolean(e.currentTarget.open);
    });
    $("#wizRtrUser", body)?.addEventListener("input", (e) => {
      flashRtrUserDraft = e.target.value;
    });
    $("#wizRtrPass", body)?.addEventListener("input", (e) => {
      flashRtrPassDraft = e.target.value;
    });
    $("#wizResetModelSel", body)?.addEventListener("change", (e) => {
      flashResetModelOverride = e.target.value;
      renderFlashUI(body);
    });
    $("#wizFlashRetry", body)?.addEventListener("click", () => {
      flashStarted = false;
      startFlashFlow(body);
    });
    $("#wizShowResetGuide", body)?.addEventListener("click", () => {
      flashForceResetGuide = true;
      renderFlashUI(body);
    });
    $("#wizOpenRouterHelp", body)?.addEventListener("click", () => {
      flashRouterFormOpen = true;
      renderFlashUI(body);
    });
    $("#wizCloseRouter", body)?.addEventListener("click", () => {
      flashRouterFormOpen = false;
      renderFlashUI(body);
    });
    $("#wizApplyRouter", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#wizRtrRes", body);
      const password = $("#wizRtrPass", body)?.value || "";
      const username = ($("#wizRtrUser", body)?.value || "admin").trim();
      if (!password) {
        br.toast("Введи пароль от роутера", "warn");
        return;
      }
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Настраиваю роутер…";
      resEl.classList.remove("hidden");
      try {
        const res = await br.api("POST", "/api/provision/router/apply", {
          router_ip: s.router_ip || "",
          brand: s.router_info?.brand || "",
          username,
          password,
          pc_ip: s.pc_ip || "",
        });
        if (res?.ok) {
          flashRouterApplied = true;
          flashRouterFormOpen = false;
          resEl.className = "notice ok";
          resEl.textContent = "Готово! Теперь перезагрузи колонку по питанию на 5 секунд.";
          br.toast("Роутер настроен! Перезагрузи колонку.", "ok");
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось автоматически настроить роутер.";
        }
      } catch {
        resEl.className = "notice err";
        resEl.textContent = "Ошибка подключения к роутеру.";
      } finally {
        btn.disabled = false;
      }
    });
    $("#wizRestoreRouter", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await br.api("POST", "/api/provision/router/restore", { router_ip: s.router_ip || "" });
        if (res?.ok) {
          flashRouterApplied = false;
          br.toast("DNS роутера успешно возвращён!", "ok");
          renderFlashUI(body);
        } else {
          br.toast(res?.error || "Не удалось вернуть DNS — проверь карточку колонки в Пункте управления.", "warn");
        }
      } finally {
        btn.disabled = false;
      }
    });
    $("#wizCopyHsSsid", body)?.addEventListener("click", () => {
      const val = flashHotspotInfo?.ssid || "";
      if (!val) return;
      navigator.clipboard?.writeText(val).then(() => br.toast("Имя сети скопировано", "ok")).catch(() => {});
    });
    $("#wizCopyHsPass", body)?.addEventListener("click", () => {
      const val = flashHotspotInfo?.password || "";
      if (!val) return;
      navigator.clipboard?.writeText(val).then(() => br.toast("Пароль скопирован", "ok")).catch(() => {});
    });
    $("#wizStartHotspot", body)?.addEventListener("click", () => {
      flashHotspotAutoTried = false;
      startHotspotAuto(body);
    });
    $("#wizOpenHotspotSettings", body)?.addEventListener("click", async () => {
      if (typeof window.zhoraDesktop?.openSharingSettings === "function") {
        await window.zhoraDesktop.openSharingSettings();
      } else {
        br.openExternal("ms-settings:network-mobilehotspot");
      }
    });
    $("#wizOpenRouterAdmin", body)?.addEventListener("click", (e) => {
      e.preventDefault();
      br.openExternal(`http://${s.router_ip || "192.168.0.1"}`);
    });
    $("#wizCopyPcIp", body)?.addEventListener("click", () => {
      const val = s.local_ip || s.pc_ip || "";
      if (!val) return;
      navigator.clipboard?.writeText(val).then(() => br.toast("IP компьютера скопирован", "ok")).catch(() => {});
    });
    $("#wizOpenDonate", body)?.addEventListener("click", () => {
      if (typeof br.openDonate === "function") br.openDonate("ru");
      else br.openExternal("https://zhora.pro/donate");
    });
    $("#wizEthInstallNpcap", body)?.addEventListener("click", async () => {
      flashEthNpcapState = "downloading";
      flashEthNpcapError = "";
      renderFlashUI(body);
      try {
        const res = await br.api("POST", "/api/provision/npcap/install", {});
        if (res?.already_installed) {
          flashForceResetGuide = true;
          flashEthNpcapState = "restarting";
          renderFlashUI(body);
          const restartIp = (selectedSpeaker?.ip || br.getConfig()?.station?.ip || "").trim();
          const restartMac = selectedSpeaker?.mac || br.getConfig()?.station?.mac || "";
          await br.api("POST", "/api/provision/stand/stop").catch(() => {});
          const restarted = await br.api("POST", "/api/provision/stand/start", {
            mode: "activate",
            ip: restartIp,
            dhcp_auto: true,
            mac: restartMac,
            target_mac: restartMac,
            force_l2_arp: Boolean(flashHotspotFallbackNpcap || !Boolean(s.wifi_available && s.hotspot_supported)),
          }).catch(() => null);
          if (restarted?.status) flashLastStand = { ok: true, ...restarted.status };
          flashEthNpcapState = "";
          flashStandReadyAt = Date.now();
          br.toast("Драйвер уже установлен — автоперехват включён!", "ok");
        } else if (res?.ok && res?.launched) {
          flashEthNpcapState = "installing";
          br.toast("Откроется окно Npcap — следуй 3 шагам на экране.", "info");
        } else {
          flashEthNpcapState = "error";
          flashEthNpcapOpenUrl = res?.open_url || "https://npcap.com/#download";
          flashEthNpcapError = res?.error || "Не удалось скачать установщик Npcap автоматически.";
        }
      } catch {
        flashEthNpcapState = "error";
        flashEthNpcapOpenUrl = "https://npcap.com/#download";
        flashEthNpcapError = "Ошибка загрузки установщика Npcap. Попробуй скачать вручную.";
      }
      renderFlashUI(body);
    });
    $("#wizEthCheckNpcap", body)?.addEventListener("click", () => {
      pollFlashTick(body);
    });
    $("#wizEthOpenNpcap", body)?.addEventListener("click", () => {
      br.openExternal(flashEthNpcapOpenUrl || "https://npcap.com/#download");
    });
    $("#wizStopHotspot", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await br.api("POST", "/api/provision/hotspot/stop", {});
        if (res?.ok) {
          flashHotspotStopped = true;
          flashHotspotInfo = null;
          br.toast("Временная сеть выключена", "ok");
          renderFlashUI(body);
        } else {
          br.toast(res?.error || "Не удалось выключить временную сеть.", "warn");
        }
      } finally {
        btn.disabled = false;
      }
    });
    $("#wizCopyDiag", body)?.addEventListener("click", () => br.copyDiag());
    $("#wizSendDiag", body)?.addEventListener("click", () => br.openReport?.("provision_error"));

    if (jobState === "done") {
      updateChaptersLockState();
      setFooter({
        prevVisible: false,
        nextText: "Открыть Пункт управления →",
      });
    } else {
      updateChaptersLockState();
      setFooter({
        prevVisible: false,
        secText: "Отменить",
        secHandler: async () => {
          if (flashHotspotInfo && !flashHotspotInfo.already_on) {
            await br.api("POST", "/api/provision/hotspot/stop", {}).catch(() => {});
          }
          await br.api("POST", "/api/provision/stand/stop").catch(() => {});
          await br.api("POST", "/api/provision/cancel").catch(() => {});
          flashStarted = false;
          flashStarting = false;
          flashStandStartedAt = 0;
          flashStandReadyAt = 0;
          flashForceResetGuide = false;
          flashRouterFormOpen = false;
          flashHotspotInfo = null;
          flashHotspotStarting = false;
          flashHotspotError = "";
          flashHotspotAutoTried = false;
          flashHotspotStopped = false;
          flashEthNpcapState = "";
          flashEthNpcapError = "";
          flashEthNpcapOpenUrl = "";
          flashExpertOpen = false;
          flashStuckOpen = false;
          flashRtrUserDraft = "admin";
          flashRtrPassDraft = "";
          flashLastError = "";
          flashLastJob = null;
          flashLastStand = null;
          goToStep("discover_speaker");
        },
        nextVisible: false,
      });
    }
  }

  function bindShell() {
    $("#wizPrev")?.addEventListener("click", async () => {
      await saveSilently();
      if (STEPS[curIdx] === "flash_speaker") {
        flashStarted = false;
        flashStarting = false;
      }
      prevStep();
    });
    $("#wizNext")?.addEventListener("click", async () => {
      const stepId = STEPS[curIdx];
      if (typeof beforeNextStep === "function") {
        const ok = await beforeNextStep();
        if (!ok) return;
      }
      await saveSilently();
      if (stepId === "flash_speaker" && flashLastJob?.state === "done") {
        close({ markDone: true });
        return;
      }
      if (stepId === "discover_speaker" && selectedSpeaker) {
        flashStarted = false;
        flashStarting = false;
        nextStep();
        return;
      }
      nextStep();
    });
    $("#btnWizReport")?.addEventListener("click", () => {
      const stepId = STEPS[curIdx] || "step";
      const trig = stepId === "flash_speaker" ? "provision_stuck" : `wizard_${stepId}`;
      B()?.openReport?.(trig);
    });
    $("#btnWizSkipToApp")?.addEventListener("click", async () => {
      await saveSilently();
      close({ markDone: false });
    });
    $("#setupWizardOverlay")?.addEventListener("click", (e) => {
      const btn = e.target.closest?.("[data-wiz-eye]");
      if (!btn) return;
      const inp = document.getElementById(btn.dataset.wizEye);
      if (!inp) return;
      const isShown = inp.type === "password";
      inp.type = isShown ? "text" : "password";
      btn.innerHTML = isShown ? EYE_OFF_SVG : EYE_OPEN_SVG;
      btn.setAttribute("aria-pressed", String(isShown));
      btn.classList.toggle("is-shown", isShown);
    });
  }

  window.ZHORA_WIZARD = {
    open,
    close,
    isOpen: () => isOpen,
  };

  document.addEventListener("DOMContentLoaded", bindShell);
})();
