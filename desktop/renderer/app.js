(() => {
  "use strict";

  const SERVICE_LABELS = {
    llm_proxy: "Голосовой движок (LLM-прокси)",
    vpn_proxy: "VPN-мост для Spotify на колонке",
    calendar_watcher: "Служба календаря и напоминаний",
    tg_voice_bot: "Telegram-бот",
    station_watchdog: "Автосинхронизация IP колонки",
  };

  const VOICE_OPTIONS = [
    ["ermil", "Ермил (спокойный, низкий · по умолчанию)"],
    ["zahar", "Захар (энергичный, уверенный)"],
    ["valtz", "Вальц (глубокий, дикторский)"],
    ["anton_samokhvalov", "Антон (выразительный, тёплый)"],
    ["kostya", "Костя (бодрый, разговорный)"],
    ["zahar:pitch_down", "Захар Бас (глубокий низкий тембр)"],
    ["ermil:pitch_down", "Ермил Бас (брутальный сверхнизкий)"],
    ["zahar:fast", "Захар Быстрый (живой, динамичный)"],
  ];

  const STYLE_OPTIONS = [
    ["friendly", "Дружелюбный"],
    ["witty", "Живой, с лёгким юмором"],
    ["concise", "Коротко и по делу"],
    ["formal", "Вежливо, на «вы»"],
  ];

  const PERSONA_CARDS = [
    { id: "friendly", title: "Дружелюбный", desc: "Тёплый и живой на каждый день" },
    { id: "witty", title: "С юмором", desc: "Лёгкие шутки и остроумные ответы" },
    { id: "concise", title: "По делу", desc: "Коротко, чётко и без воды" },
    { id: "formal", title: "Деловой", desc: "Вежливо и спокойно, на «вы»" },
  ];

  const QUICK_CITIES = [
    { city: "Москва", tz: "Europe/Moscow" },
    { city: "Санкт-Петербург", tz: "Europe/Moscow" },
    { city: "Екатеринбург", tz: "Asia/Yekaterinburg" },
    { city: "Новосибирск", tz: "Asia/Novosibirsk" },
    { city: "Казань", tz: "Europe/Moscow" },
    { city: "Краснодар", tz: "Europe/Moscow" },
    { city: "Алматы", tz: "Asia/Almaty" },
    { city: "Минск", tz: "Europe/Minsk" },
  ];

  const TIMEZONES = [
    ["Europe/Kaliningrad", "Калининград (МСК−1 · UTC+2)", "Россия"],
    ["Europe/Moscow", "Москва, Санкт-Петербург, Казань (МСК · UTC+3)", "Россия"],
    ["Europe/Samara", "Самара, Ижевск, Астрахань (МСК+1 · UTC+4)", "Россия"],
    ["Asia/Yekaterinburg", "Екатеринбург, Уфа, Челябинск, Пермь (МСК+2 · UTC+5)", "Россия"],
    ["Asia/Omsk", "Омск (МСК+3 · UTC+6)", "Россия"],
    ["Asia/Novosibirsk", "Новосибирск, Томск, Барнаул (МСК+4 · UTC+7)", "Россия"],
    ["Asia/Krasnoyarsk", "Красноярск, Кемерово, Абакан (МСК+4 · UTC+7)", "Россия"],
    ["Asia/Irkutsk", "Иркутск, Улан-Удэ (МСК+5 · UTC+8)", "Россия"],
    ["Asia/Yakutsk", "Якутск, Чита, Благовещенск (МСК+6 · UTC+9)", "Россия"],
    ["Asia/Vladivostok", "Владивосток, Хабаровск (МСК+7 · UTC+10)", "Россия"],
    ["Asia/Magadan", "Магадан, Южно-Сахалинск (МСК+8 · UTC+11)", "Россия"],
    ["Asia/Kamchatka", "Петропавловск-Камчатский, Анадырь (МСК+9 · UTC+12)", "Россия"],
    ["Europe/Minsk", "Минск, Беларусь (UTC+3)", "СНГ и соседи"],
    ["Europe/Kyiv", "Киев, Украина (UTC+2 / +3)", "СНГ и соседи"],
    ["Europe/Chisinau", "Кишинёв, Молдова (UTC+2 / +3)", "СНГ и соседи"],
    ["Asia/Tbilisi", "Тбилиси, Батуми, Грузия (UTC+4)", "СНГ и соседи"],
    ["Asia/Yerevan", "Ереван, Армения (UTC+4)", "СНГ и соседи"],
    ["Asia/Baku", "Баку, Азербайджан (UTC+4)", "СНГ и соседи"],
    ["Asia/Almaty", "Алматы, Астана, Казахстан (UTC+5)", "СНГ и соседи"],
    ["Asia/Tashkent", "Ташкент, Узбекистан (UTC+5)", "СНГ и соседи"],
    ["Asia/Bishkek", "Бишкек, Кыргызстан (UTC+6)", "СНГ и соседи"],
    ["Asia/Dushanbe", "Душанбе, Таджикистан (UTC+5)", "СНГ и соседи"],
    ["Asia/Ashgabat", "Ашхабад, Туркменистан (UTC+5)", "СНГ и соседи"],
    ["Europe/London", "Лондон, Лиссабон (UTC+0 / +1)", "Европа и Ближний Восток"],
    ["Europe/Berlin", "Берлин, Париж, Рим, Мадрид, Белград (UTC+1 / +2)", "Европа и Ближний Восток"],
    ["Europe/Warsaw", "Варшава, Прага, Вена, Будапешт (UTC+1 / +2)", "Европа и Ближний Восток"],
    ["Europe/Helsinki", "Хельсинки, Таллин, Рига, Афины (UTC+2 / +3)", "Европа и Ближний Восток"],
    ["Asia/Jerusalem", "Тель-Авив, Иерусалим (UTC+2 / +3)", "Европа и Ближний Восток"],
    ["Asia/Nicosia", "Лимасол, Никосия, Кипр (UTC+2 / +3)", "Европа и Ближний Восток"],
    ["Europe/Istanbul", "Стамбул, Анталья, Турция (UTC+3)", "Европа и Ближний Восток"],
    ["Asia/Dubai", "Дубай, Абу-Даби, ОАЭ (UTC+4)", "Европа и Ближний Восток"],
    ["Asia/Kolkata", "Дели, Мумбаи, Гоа, Индия (UTC+5:30)", "Азия и Океания"],
    ["Asia/Bangkok", "Бангкок, Пхукет, Хошимин (UTC+7)", "Азия и Океания"],
    ["Asia/Makassar", "Бали (Денпасар), Сингапур, Гонконг (UTC+8)", "Азия и Океания"],
    ["Asia/Shanghai", "Пекин, Шанхай, Китай (UTC+8)", "Азия и Океания"],
    ["Asia/Tokyo", "Токио, Сеул (UTC+9)", "Азия и Океания"],
    ["Australia/Sydney", "Сидней, Мельбурн (UTC+10 / +11)", "Азия и Океания"],
    ["Pacific/Auckland", "Окленд, Новая Зеландия (UTC+12 / +13)", "Азия и Океания"],
    ["America/New_York", "Нью-Йорк, Майами, Торонто (UTC−5 / −4)", "Америка"],
    ["America/Chicago", "Чикаго, Мехико (UTC−6 / −5)", "Америка"],
    ["America/Los_Angeles", "Лос-Анджелес, Сан-Франциско, Ванкувер (UTC−8 / −7)", "Америка"],
    ["America/Sao_Paulo", "Сан-Паулу, Рио-де-Жанейро (UTC−3)", "Америка"],
    ["America/Argentina/Buenos_Aires", "Буэнос-Айрес, Аргентина (UTC−3)", "Америка"],
  ];

  const ICONS = {
    voice: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>`,
    brain: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4.5a2.5 2.5 0 0 0-4.96-.46 2.5 2.5 0 0 0-1.98 3 2.5 2.5 0 0 0 1.32 4.24 3 3 0 0 0 .34 5.58 2.5 2.5 0 0 0 2.96 3.08A2.5 2.5 0 0 0 12 19.5"/><path d="M12 4.5a2.5 2.5 0 0 1 4.96-.46 2.5 2.5 0 0 1 1.98 3 2.5 2.5 0 0 1-1.32 4.24 3 3 0 0 1-.34 5.58 2.5 2.5 0 0 1-2.96 3.08A2.5 2.5 0 0 1 12 19.5"/><path d="M12 4.5v15"/></svg>`,
    shield: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/></svg>`,
    music: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`,
    alarm: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2"/><path d="M5 3 2 6"/><path d="m22 6-3-3"/><path d="M6.38 18.7 4 21"/><path d="M17.64 18.67 20 21"/></svg>`,
    bell: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>`,
    send: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>`,
    calendar: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="3"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`,
    tracker: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 10h8M8 14h5"/></svg>`,
    gitlab: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21 3 14l2.5-9L9 11h6l3.5-6L21 14l-9 7Z"/></svg>`,
    laptop: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2"/><line x1="2" y1="20" x2="22" y2="20"/></svg>`,
    speaker: `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="3" width="12" height="18" rx="4"/><circle cx="12" cy="14" r="3"/><line x1="12" y1="7" x2="12.01" y2="7"/></svg>`,
    chevron: `<svg class="ico cp-chevron" viewBox="0 0 24 24" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>`,
    refresh: `<svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12a9 9 0 0 1 15-6.7L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-15 6.7L3 16"/><path d="M8 16H3v5"/></svg>`,
    eye: `<svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>`,
    eyeOff: `<svg class="ico sm" viewBox="0 0 24 24" aria-hidden="true"><path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-6.5 0-10-7-10-7a20.8 20.8 0 0 1 5.06-5.94"/><path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c6.5 0 10 7 10 7a20.8 20.8 0 0 1-3.17 4.49"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="2" y1="2" x2="22" y2="22"/></svg>`,
  };

  const POSE_BASE = "../assets/mascot";
  const POSES = ["welcome", "map", "brain", "shield", "music", "telegram", "engineer", "party", "troubleshoot"];

  const CORE_CARDS = ["assistant", "llm", "vpn", "music", "alarms", "reminders"];
  const INT_CARDS = ["telegram", "calendar", "tracker", "gitlab", "pc"];
  const ALL_CARDS = [...CORE_CARDS, ...INT_CARDS];

  const CAL_PROVIDERS = {
    google: {
      label: "Google",
      url: "https://calendar.google.com/calendar/u/0/r/settings",
      btn: "Открыть Google Календарь ↗",
      hint: "Настройки → выбери календарь → Интеграция календаря → скопируй секретный адрес в формате iCal (.ics).",
    },
    yandex: {
      label: "Яндекс",
      url: "https://calendar.yandex.ru/",
      btn: "Открыть Яндекс Календарь ↗",
      hint: "Наведи на календарь слева → Настройки → Экспорт → скопируй приватную ссылку .ics.",
    },
    icloud: {
      label: "Apple iCloud",
      url: "https://www.icloud.com/calendar/",
      btn: "Открыть iCloud ↗",
      hint: "Иконка доступа справа от календаря → Публичный календарь → скопируй ссылку webcal://.",
    },
    outlook: {
      label: "Outlook",
      url: "https://outlook.live.com/calendar/0/options/calendar/SharedCalendars",
      btn: "Открыть Outlook ↗",
      hint: "Опубликовать календарь → скопируй ссылку ICS.",
    },
  };

  const LLM_PRESETS = [
    {
      id: "gemini",
      title: "Google Gemini",
      badge: "Бесплатно",
      badgeCls: "ok",
      provider: "gemini",
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
      model: "gemini-3.1-flash-lite",
      models: [],
      keyUrl: "https://aistudio.google.com/apikey",
      keyBtn: "Получить бесплатный ключ ↗",
      placeholder: "AIza…",
      desc: "Быстрый, бесплатный и с голосовыми в Telegram.",
      note: "В РФ работает через VPN на колонке.",
    },
    {
      id: "deepseek",
      title: "DeepSeek",
      badge: "Без VPN",
      badgeCls: "cyan",
      provider: "openai_compatible",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      models: ["deepseek-chat"],
      keyUrl: "https://platform.deepseek.com/api_keys",
      keyBtn: "Получить ключ DeepSeek ↗",
      placeholder: "sk-…",
      desc: "Отличный русский, работает в РФ без VPN.",
      note: "Работает из России без VPN. Выбрана быстрая deepseek-chat (reasoner слишком долгий для голоса). Голосовые в Telegram-боте доступны только на Gemini.",
    },
    {
      id: "openai",
      title: "ChatGPT (OpenAI)",
      badge: "GPT",
      badgeCls: "",
      provider: "openai_compatible",
      base_url: "https://api.openai.com/v1",
      model: "gpt-4o-mini",
      models: ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o"],
      keyUrl: "https://platform.openai.com/api-keys",
      keyBtn: "Ключи OpenAI ↗",
      placeholder: "sk-proj-…",
      desc: "Классический ChatGPT, точный вызов команд.",
      note: "В РФ нужен VPN на колонке. Для быстрого голоса лучше gpt-4o-mini или gpt-4.1-mini.",
    },
    {
      id: "openrouter",
      title: "OpenRouter",
      badge: "100+ моделей",
      badgeCls: "",
      provider: "openai_compatible",
      base_url: "https://openrouter.ai/api/v1",
      model: "openai/gpt-4o-mini",
      models: ["openai/gpt-4o-mini", "deepseek/deepseek-chat", "anthropic/claude-3.5-haiku", "google/gemini-2.5-flash"],
      keyUrl: "https://openrouter.ai/keys",
      keyBtn: "Ключи OpenRouter ↗",
      placeholder: "sk-or-v1-…",
      desc: "Один ключ для Claude, GPT, DeepSeek и Gemini.",
      note: "Модель задаётся в формате автор/модель (можно выбрать кнопкой ниже или вписать свою).",
    },
    {
      id: "groq",
      title: "Groq",
      badge: "Молния",
      badgeCls: "ok",
      provider: "openai_compatible",
      base_url: "https://api.groq.com/openai/v1",
      model: "llama-3.3-70b-versatile",
      models: ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct"],
      keyUrl: "https://console.groq.com/keys",
      keyBtn: "Получить ключ Groq ↗",
      placeholder: "gsk_…",
      desc: "Сверхбыстрые ответы на Llama, есть бесплатный лимит.",
      note: "Молниеносный голосовой отклик; в РФ может понадобиться VPN.",
    },
    {
      id: "custom",
      title: "Свой сервер",
      badge: "Ollama / API",
      badgeCls: "",
      provider: "openai_compatible",
      base_url: "",
      model: "",
      models: [],
      keyUrl: "",
      keyBtn: "",
      placeholder: "sk-… (для локальной Ollama: ollama)",
      desc: "Ollama, vLLM или корпоративный OpenAI API.",
      note: "Укажи полный адрес до /v1 (например http://192.168.1.10:11434/v1).",
    },
  ];

  function detectLlmPreset(llm) {
    const prov = String(llm?.provider || "gemini").trim().toLowerCase();
    const base = String(llm?.base_url || "").trim().toLowerCase();
    if (prov !== "openai_compatible" || base.includes("googleapis.com")) return "gemini";
    if (base.includes("api.deepseek.com")) return "deepseek";
    if (base.includes("api.openai.com")) return "openai";
    if (base.includes("openrouter.ai")) return "openrouter";
    if (base.includes("api.groq.com")) return "groq";
    return "custom";
  }

  function llmPresetById(id) {
    return LLM_PRESETS.find((p) => p.id === id) || LLM_PRESETS[0];
  }

  // Expose catalog for wizard.js (single source of truth)
  window.ZHORA_LLM_PRESETS = LLM_PRESETS;
  window.detectZhoraLlmPreset = detectLlmPreset;

  // --- App State ---
  let bootInfo = null;
  let config = null;
  let status = null;
  let lastInspectInfo = null;
  let speakerInspectInFlight = false;
  let stationPullInFlight = false;
  let initialStationPulled = false;
  let lastStationPullAt = 0;
  let routerDnsStatus = { has_backup: false, can_auto_restore: false };
  let standaloneNeedsSync = false;

  let activeCardId = null; // null | "speaker" | cardId
  let llmSelectedPreset = null;
  let musicTab = "yandex"; // "yandex" | "spotify"
  let remindersCache = null;
  let remindersOffline = false;
  let remindersError = "";
  let remindersLoading = false;
  let remAddOpen = false;
  let remEditingId = null;
  let alarmsCache = null;
  let alarmsOffline = false;
  let alarmsError = "";
  let alarmsLoading = false;
  let alarmAddOpen = false;
  let alarmEditingId = null;
  let alarmFormDraft = null;
  let alarmRinging = null;
  let calAddOpen = false;
  let calProvider = "google";
  let trkEditing = false;
  let glEditing = false;
  let tgEditing = false;
  let tgPollTimer = null;
  let spotifyOAuthPollTimer = null;
  let soloistPollTimer = null;
  let statusTimer = null;
  let speakerTimer = null;
  let currentPose = "welcome";
  let lastSpeech = "";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // --- Helpers ---
  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(msg, type = "ok") {
    const el = $("#toast");
    if (!el) return;
    el.textContent = msg;
    el.className = `toast show ${type}`;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("show"), 3200);
  }

  function getPath(obj, dotPath) {
    return dotPath.split(".").reduce((acc, k) => (acc && acc[k] !== undefined ? acc[k] : undefined), obj);
  }

  function setPath(obj, dotPath, value) {
    const keys = dotPath.split(".");
    let cur = obj;
    for (let i = 0; i < keys.length - 1; i++) {
      if (!cur[keys[i]] || typeof cur[keys[i]] !== "object") cur[keys[i]] = {};
      cur = cur[keys[i]];
    }
    cur[keys[keys.length - 1]] = value;
  }

  async function api(method, endpoint, body = undefined) {
    const opts = {
      method,
      headers: { "X-Zhora-Token": bootInfo.controlToken },
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(`${bootInfo.controlUrl}${endpoint}`, opts);
    return resp.json();
  }

  function openExternal(url) {
    if (window.zhoraDesktop?.openExternal) {
      window.zhoraDesktop.openExternal(url);
    } else {
      window.open(url, "_blank");
    }
  }

  function openAuthWindow(opts) {
    if (window.zhoraDesktop?.openAuthWindow) {
      return window.zhoraDesktop.openAuthWindow(opts);
    }
    if (opts?.url) openExternal(opts.url);
    return Promise.resolve({ ok: true, mode: "external" });
  }

  async function copyText(text, label = "Скопировано") {
    try {
      await navigator.clipboard.writeText(text);
      toast(label, "ok");
    } catch {
      toast("Не удалось скопировать", "err");
    }
  }

  function formatTimezoneLabel(ianaTz) {
    const raw = String(ianaTz || "").trim();
    if (!raw) return "Не выбран";
    const found = TIMEZONES.find(([id]) => id === raw);
    if (found) return found[1];
    try {
      const parts = new Intl.DateTimeFormat("ru-RU", {
        timeZone: raw,
        timeZoneName: "shortOffset",
      }).formatToParts(new Date());
      const tzPart = parts.find((p) => p.type === "timeZoneName")?.value || "";
      const offset = tzPart ? tzPart.replace("GMT", "UTC") : "";
      const cityPart = raw.split("/").pop().replace(/_/g, " ");
      return offset ? `${cityPart} (${offset})` : cityPart;
    } catch {
      return raw;
    }
  }

  function formatTimeInZone(ianaTz) {
    const raw = String(ianaTz || "").trim();
    if (!raw) return null;
    try {
      const now = new Date();
      return {
        time: new Intl.DateTimeFormat("ru-RU", { timeZone: raw, hour: "2-digit", minute: "2-digit", hour12: false }).format(now),
        weekday: new Intl.DateTimeFormat("ru-RU", { timeZone: raw, weekday: "long" }).format(now),
      };
    } catch {
      return null;
    }
  }

  function buildTimezoneOptionsHtml(selectedTz) {
    const sel = String(selectedTz || "").trim();
    const groups = new Map();
    let hasExact = false;
    for (const [id, label, grp] of TIMEZONES) {
      if (id === sel) hasExact = true;
      if (!groups.has(grp)) groups.set(grp, []);
      groups.get(grp).push([id, label]);
    }
    let html = "";
    if (sel && !hasExact) {
      html += `<option value="${esc(sel)}" selected>${esc(formatTimezoneLabel(sel))}</option>`;
    }
    for (const [grp, items] of groups.entries()) {
      html += `<optgroup label="${esc(grp)}">`;
      for (const [id, label] of items) {
        html += `<option value="${esc(id)}" ${id === sel ? "selected" : ""}>${esc(label)}</option>`;
      }
      html += `</optgroup>`;
    }
    return html;
  }

  function secretInputHtml({ id, placeholder = "", value = "", cfgPath = "" }) {
    const cfgAttr = cfgPath ? `data-cfg="${esc(cfgPath)}"` : "";
    return `<div class="input-row">
      <input type="password" id="${esc(id)}" ${cfgAttr} placeholder="${esc(placeholder)}" value="${esc(value)}" autocomplete="off" spellcheck="false" />
      <button type="button" class="btn icon-btn" data-eye="${esc(id)}" title="Показать или скрыть" aria-label="Показать или скрыть" aria-pressed="false">${ICONS.eye}</button>
    </div>`;
  }

  function bindEyeToggles(root) {
    $$("[data-eye]", root).forEach((btn) => {
      if (btn.dataset.eyeBound) return;
      btn.dataset.eyeBound = "1";
      btn.addEventListener("click", () => {
        const inp = document.getElementById(btn.dataset.eye);
        if (!inp) return;
        const show = inp.type === "password";
        inp.type = show ? "text" : "password";
        btn.setAttribute("aria-pressed", show ? "true" : "false");
        btn.innerHTML = show ? ICONS.eyeOff : ICONS.eye;
      });
    });
  }

  function normalizeIcsUrl(raw) {
    return String(raw || "").trim().replace(/^webcal:\/\//i, "https://");
  }

  function inferCalName(url) {
    try {
      const host = new URL(normalizeIcsUrl(url)).hostname.toLowerCase();
      if (host.includes("google.")) return "Google";
      if (host.includes("yandex.")) return "Яндекс";
      if (host.includes("icloud.com") || host.includes("apple.com")) return "Apple iCloud";
      if (host.includes("outlook.") || host.includes("office365.") || host.includes("live.com")) return "Outlook";
      if (host.includes("mail.ru")) return "Mail.ru";
    } catch {}
    return "Календарь";
  }

  function maskCalUrl(url) {
    try {
      const u = new URL(normalizeIcsUrl(url));
      const parts = u.pathname.split("/").filter(Boolean);
      const tail = parts.length ? parts[parts.length - 1] : "";
      const shortTail = tail.length > 18 ? `…${tail.slice(-14)}` : tail;
      return shortTail ? `${u.hostname}/…/${shortTail}` : u.hostname;
    } catch {
      return "ссылка .ics";
    }
  }

  function getCalFeeds() {
    const cal = config?.calendar || {};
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
  }

  function setCalFeeds(feeds) {
    setPath(config, "calendar.ics_urls", feeds);
    setPath(config, "calendar.ics_url", feeds[0]?.url || "");
  }

  function isStandaloneMode() {
    return String(config?.station?.mode || "").trim().toLowerCase() === "standalone";
  }

  function humanizeProvisionError(rawMsg) {
    const raw = String(rawMsg || "").trim();
    const low = raw.toLowerCase();
    if (!raw) return "Не получилось завершить шаг — попробуй снова.";
    if (low.includes("отмен") || low.includes("canceled") || low.includes("cancelled")) {
      return "Запрос прав администратора отменён. Нажми «Повторить» и подтверди разрешение.";
    }
    if (low.includes("занят") || low.includes("eaddrinuse") || low.includes("10048")) {
      return "Порт временно занят другой программой. Закрой лишние программы или попробуй через пару секунд.";
    }
    if (low.includes("недостаточно места") || low.includes("enospc") || low.includes("no space")) {
      return "На колонке не хватило места. Перезагрузи её по питанию и повтори попытку.";
    }
    if (low.includes("timeout") || low.includes("timed out") || low.includes("не вернулась")) {
      return "Колонка отвечает дольше обычного. Проверь питание и Wi-Fi.";
    }
    if (low.includes("auth failed") || low.includes("permission denied") || low.includes("connection refused")) {
      return "Колонка пока не пустила к себе. Выдерни питание на 5 секунд и включи обратно.";
    }
    if (low.includes("10061") || low.includes("actively refused") || low.includes("econnrefused") || low.includes("proxyerror")) {
      return "Системный прокси или выключенный VPN заблокировал загрузку. Проверь интернет на ПК.";
    }
    if (low.includes("urlopen") || low.includes("winerror") || low.includes("errno") || low.includes("traceback") || low.includes("incompleteread") || low.includes("remotedisconnected") || low.includes("httpexception")) {
      return "Сбой связи при загрузке или подключении. Проверь Wi-Fi и попробуй снова.";
    }
    return raw.length > 220 ? `${raw.slice(0, 220)}…` : raw;
  }

  // --- Modern Web Guidance Top-Layer Dialog Helpers ---
  let supportsDisplayTransition;
  function canTransitionDisplay() {
    if (supportsDisplayTransition !== undefined) return supportsDisplayTransition;
    if (!window.CSS?.supports?.("transition-behavior", "allow-discrete") || !document.body) return false;
    const probe = document.createElement("div");
    probe.style.cssText = "transition: display 1s allow-discrete !important; display: block;";
    document.body.appendChild(probe);
    getComputedStyle(probe).display;
    probe.style.display = "none";
    supportsDisplayTransition = getComputedStyle(probe).display === "block";
    probe.remove();
    return supportsDisplayTransition;
  }

  function supportsTopLayerExit() {
    return Boolean(window.CSS?.supports?.("overlay", "auto") && canTransitionDisplay());
  }

  async function closeTopLayer(dialog) {
    if (!dialog || !dialog.open) return;
    if (!supportsTopLayerExit()) {
      dialog.setAttribute("data-closing", "");
      const animations = dialog.getAnimations({ subtree: true });
      if (animations.length > 0) {
        await Promise.race([
          Promise.allSettled(animations.map((a) => a.finished)),
          new Promise((r) => setTimeout(r, 1200)),
        ]);
      }
      if (!dialog.hasAttribute("data-closing")) return;
      dialog.removeAttribute("data-closing");
    }
    dialog.close();
  }

  function installDialogLightDismiss(dialog) {
    if (!dialog) return;
    dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      closeTopLayer(dialog);
    });
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      dialog.addEventListener("click", (e) => {
        if (e.target !== dialog) return;
        const r = dialog.getBoundingClientRect();
        const inside = r.top <= e.clientY && e.clientY <= r.top + r.height && r.left <= e.clientX && e.clientX <= r.left + r.width;
        if (!inside) closeTopLayer(dialog);
      });
    }
  }

  // --- Config Save & Station Sync ---
  async function saveConfig(restart = false, silent = true, markSync = true) {
    if (!config) return false;
    try {
      const res = await api("POST", "/api/config", { config, restart });
      if (!res?.ok) {
        if (!silent) toast(res?.error || "Не удалось сохранить настройки", "err");
        return false;
      }
      if (res.config) config = res.config;
      if (window.zhoraDesktop?.setPrefs) {
        window.zhoraDesktop.setPrefs({
          auto_start: Boolean(config?.system?.auto_start),
          minimize_to_tray: Boolean(config?.system?.minimize_to_tray ?? true),
        }).catch(() => {});
      }
      if (markSync && isStandaloneMode() && (config?.station?.ip || "").trim()) {
        standaloneNeedsSync = true;
      }
      applyTheme();
      updateSyncUI();
      updateAllCardHeaders();
      renderQuickStrip();
      updateSpeakerPill();
      if (activeCardId === "music") {
        const s1 = $("#cpSpStep1");
        if (s1) {
          const spSoloistOk = Boolean((config?.spotify?.soloist_key || "").trim() || lastInspectInfo?.soloist_has_key);
          const soloistOnSpeaker = Boolean(lastInspectInfo?.soloist_installed);
          s1.classList.toggle("is-done", spSoloistOk);
          const num = $("#cpSpStep1Num");
          if (num) num.textContent = spSoloistOk ? "✓" : "1";
          const badge = $("#cpSpStep1Badge");
          if (badge) {
            badge.className = `wiz-pill ${spSoloistOk ? "ok" : "amber"}`;
            badge.textContent = soloistOnSpeaker && spSoloistOk ? "✓ Установлен" : spSoloistOk ? "✓ Ключ указан" : "Нужен для колонки";
          }
          const note = $("#cpSpStep1Note");
          if (note) {
            note.textContent = `Нужен, чтобы колонка появилась в Spotify Connect.${!soloistOnSpeaker ? " При нажатии «Загрузить в колонку» плеер Soloist установится на колонку автоматически (займёт 1–2 минуты)." : ""}`;
          }
        }
      }
      updateMascotForContext();
      if (!silent) toast("Сохранено", "ok");
      return true;
    } catch (e) {
      if (!silent) toast(`Ошибка сохранения: ${e.message}`, "err");
      return false;
    }
  }

  async function syncStandaloneToStation({ button = null, silent = false } = {}) {
    if (!isStandaloneMode()) return null;
    const ip = (config?.station?.ip || "").trim();
    if (!ip) {
      toast("Сначала подключи колонку", "warn");
      window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: true });
      return { ok: false, error: "no_station" };
    }
    const willInstallSoloist = Boolean(config?.spotify?.enabled && lastInspectInfo && !lastInspectInfo.soloist_installed);
    const prev = button ? button.textContent : "";
    if (button) {
      button.disabled = true;
      button.textContent = willInstallSoloist ? "Устанавливаю Spotify…" : "Загружаю…";
    }
    setCpMascot(
      "engineer",
      willInstallSoloist
        ? "Устанавливаю Spotify-плеер на колонку — это займёт 1–2 минуты, не выключай колонку!"
        : "Заливаю свежие настройки прямо в колонку — пару секунд!",
      "warm"
    );
    try {
      await saveConfig(false, true, false);
      const res = await api("POST", "/api/station/sync-standalone-config", { ip });
      if (res?.ok) {
        standaloneNeedsSync = false;
        updateSyncUI();
        if (res.soloist_installed) {
          toast("Spotify-плеер установлен! Выбери колонку один раз в приложении Spotify.", "ok");
          setCpMascot("party", "Готово! Плеер Spotify уже на колонке — выбери меня один раз в Spotify Connect.", "ok");
        } else if (res.soloist_removed) {
          toast("Настройки загружены, плеер Spotify удалён с колонки", "ok");
          setCpMascot("party", "Готово! Настройки на колонке, лишний плеер Spotify убрал.", "ok");
        } else {
          const mods = Array.isArray(res.modules) && res.modules.length ? ` (${res.modules.join(", ")})` : "";
          toast(`Настройки загружены в колонку${mods}`, "ok");
          setCpMascot("party", "Готово! Всё уже на колонке и работает.", "ok");
        }
        refreshSpeakerInspect();
      } else {
        standaloneNeedsSync = true;
        updateSyncUI();
        if (!silent) toast(res?.error || "Не удалось загрузить настройки в колонку", "warn");
        setCpMascot("troubleshoot", "Колонка пока не ответила — проверь питание и Wi-Fi.", "warn");
      }
      return res;
    } catch (e) {
      standaloneNeedsSync = true;
      updateSyncUI();
      if (!silent) toast(`Ошибка загрузки: ${e.message}`, "err");
      setCpMascot("troubleshoot", "Не получилось достучаться до колонки.", "warn");
      return { ok: false, error: e.message };
    } finally {
      if (button) {
        button.disabled = false;
        if (prev) button.textContent = prev;
      }
      updateSyncUI();
    }
  }

  function updateSyncUI() {
    const btn = $("#btnTopSync");
    const lbl = $("#btnTopSyncLabel");
    const modeBadge = $("#cpModeBadge");
    if (modeBadge) {
      modeBadge.textContent = isStandaloneMode() ? "Автономно 24/7" : "Вместе с ПК";
    }
    if (!btn || !lbl) return;
    const hasIp = Boolean((config?.station?.ip || "").trim());
    if (!hasIp) {
      btn.className = "btn primary sm cp-sync-btn";
      lbl.textContent = "Подключить колонку";
    } else if (isStandaloneMode()) {
      const healthy = Boolean(lastInspectInfo?.reachable && lastInspectInfo?.quasar_bridge_healthy);
      if (lastInspectInfo && !lastInspectInfo.reachable) {
        btn.className = "btn secondary sm cp-sync-btn";
        lbl.textContent = "Нет связи";
      } else if (lastInspectInfo && !lastInspectInfo.quasar_bridge_healthy) {
        btn.className = "btn primary sm cp-sync-btn is-dirty";
        lbl.textContent = "Настроить колонку";
      } else if (standaloneNeedsSync) {
        btn.className = "btn primary sm cp-sync-btn is-dirty";
        lbl.textContent = "Загрузить в колонку";
      } else if (healthy) {
        btn.className = "btn secondary sm cp-sync-btn is-synced";
        lbl.textContent = "На колонке ✓";
      } else {
        btn.className = "btn secondary sm cp-sync-btn";
        lbl.textContent = "Проверка…";
      }
    } else {
      const running = Boolean(status?.services?.llm_proxy?.running);
      btn.className = running ? "btn secondary sm cp-sync-btn is-synced" : "btn primary sm cp-sync-btn is-dirty";
      lbl.textContent = running ? "ПК-мост работает" : "Запустить ПК-мост";
    }
  }

  function applyTheme() {
    document.body.classList.toggle("kids-theme", Boolean(config?.assistant?.kids_mode));
  }

  // --- Live Reactive Mascot ---
  function preloadPoses() {
    for (const p of POSES) {
      const img = new Image();
      img.src = `${POSE_BASE}/${p}.png`;
    }
  }

  function setCpMascot(pose, speech, mood = "warm") {
    const img = $("#cpMascotImg");
    const aura = $("#cpMascotAura");
    const txt = $("#cpSpeechText");
    if (aura) {
      aura.classList.remove("mood-warm", "mood-cyan", "mood-ok", "mood-warn");
      aura.classList.add(`mood-${mood}`);
    }
    if (img && pose && pose !== currentPose) {
      currentPose = pose;
      img.classList.add("is-swapping");
      setTimeout(() => {
        img.src = `${POSE_BASE}/${pose}.png`;
        img.onload = () => img.classList.remove("is-swapping");
        setTimeout(() => img.classList.remove("is-swapping"), 260);
      }, 100);
    }
    if (txt && typeof speech === "string" && speech !== lastSpeech) {
      lastSpeech = speech;
      txt.textContent = speech;
    }
  }

  function updateMascotForContext() {
    if (!config) return;
    const kids = Boolean(config?.assistant?.kids_mode);
    const name = (config?.assistant?.user_name || "").trim();
    const prefix = name ? `${name}, ` : "";

    if (activeCardId === "assistant") {
      setCpMascot(kids ? "party" : "welcome", kids ? "Детский режим включён! Фильтрую всё взрослое и общаюсь бережно." : "Здесь можно поменять мой голос, характер, город и детский режим 0+.", kids ? "cyan" : "warm");
      return;
    }
    if (activeCardId === "llm") {
      setCpMascot("brain", "Это мои мозги! Вставь ключ Gemini или OpenAI-совместимого сервиса.", "warm");
      return;
    }
    if (activeCardId === "vpn") {
      setCpMascot("shield", "Меняй подписку или ключ прямо здесь — потом жми «Загрузить в колонку», перепрошивать не нужно.", "cyan");
      return;
    }
    if (activeCardId === "music") {
      setCpMascot("music", "Выбирай Яндекс Музыку из коробки или Spotify. Умная волна и поиск по словам работают с обоими!", "cyan");
      return;
    }
    if (activeCardId === "alarms") {
      setCpMascot("music", "Могу разбудить тебя любимой песней из Spotify или Яндекс Музыки — с плавным подъёмом и кнопками в Telegram!", "warm");
      return;
    }
    if (activeCardId === "reminders") {
      setCpMascot("welcome", "Все твои напоминания живут прямо на колонке 24/7 — присылаю в Telegram и озвучиваю голосом.", "warm");
      return;
    }
    if (activeCardId === "telegram") {
      setCpMascot("telegram", "Подключи бота — буду присылать планы дня, ссылки на встречи и принимать голосовые.", "cyan");
      return;
    }
    if (activeCardId === "calendar") {
      setCpMascot("map", "Могу следить сразу за несколькими календарями — Google, Яндекс, iCloud и Outlook.", "warm");
      return;
    }
    if (activeCardId === "tracker" || activeCardId === "gitlab" || activeCardId === "pc" || activeCardId === "speaker") {
      const textMap = {
        tracker: "Подключи Яндекс Трекер — буду собирать задачи и утренний план дня.",
        gitlab: "Подключи GitLab — подскажу статус пайплайнов и твоих MR голосом.",
        pc: "Пока компьютер включён, могу открывать сайты, приложения и менять громкость ПК.",
        speaker: "Тут статус твоей колонки, переключение режима и быстрая загрузка настроек.",
      };
      setCpMascot("engineer", textMap[activeCardId], "warm");
      return;
    }

    if (!(config?.station?.ip || "").trim()) {
      setCpMascot("troubleshoot", `${prefix}колонка пока не подключена. Нажми «Найти колонку», и я всё настрою сам!`, "warn");
      return;
    }
    if (!(config?.llm?.api_key || "").trim()) {
      setCpMascot("brain", `${prefix}не хватает ключа нейросети. Раскрой карточку «Интеллект» справа!`, "warn");
      return;
    }
    if (standaloneNeedsSync && isStandaloneMode()) {
      setCpMascot("engineer", `${prefix}настройки обновлены! Нажми «Загрузить в колонку», чтобы я их подхватил.`, "warn");
      return;
    }
    if (lastInspectInfo && !lastInspectInfo.reachable) {
      setCpMascot("troubleshoot", `${prefix}колонка сейчас не отвечает по Wi-Fi. Проверь, включена ли она в розетку.`, "warn");
      return;
    }
    if (kids) {
      setCpMascot("party", `${prefix}включён детский режим 0+! Всё чисто, безопасно и на связи.`, "cyan");
      return;
    }
    setCpMascot("party", `${prefix}я на связи и готов помочь! Нажми на любую карточку справа, чтобы что-то подкрутить.`, "ok");
  }

  // --- Speaker Card & Status ---
  function getSpeakerModelName() {
    const plat = config?.station?.platform || lastInspectInfo?.platform || "";
    const guide = window.ZHORA_STATION_MODELS?.getStationResetGuide?.(plat);
    return guide?.fullName || "Яндекс Станция";
  }

  function activeMusicLabel() {
    const sp = Boolean(config?.spotify?.enabled);
    const ym = Boolean(config?.yandex_music?.enabled && (config?.yandex_music?.oauth_token || "").trim());
    if (sp) return "Spotify";
    if (ym) return "Яндекс Музыка";
    return "Алиса из коробки";
  }

  function updateSpeakerPill() {
    const dot = $("#cpSpeakerPillDot");
    const txt = $("#cpSpeakerPillText");
    if (!dot || !txt) return;
    const ip = (config?.station?.ip || "").trim();
    if (!ip) {
      dot.className = "cp-live-dot warn";
      txt.textContent = "Колонка не подключена";
      return;
    }
    const name = getSpeakerModelName().replace(/^Яндекс\s+/, "");
    if (lastInspectInfo?.reachable && lastInspectInfo?.quasar_bridge_healthy) {
      dot.className = "cp-live-dot ok";
      txt.textContent = `${name} · В сети`;
    } else if (lastInspectInfo && !lastInspectInfo.reachable) {
      dot.className = "cp-live-dot err";
      txt.textContent = `${name} · Не в сети`;
    } else {
      dot.className = "cp-live-dot warn";
      txt.textContent = `${name} · ${ip}`;
    }
  }

  function renderSpeakerCard() {
    const host = $("#cpSpeakerCard");
    if (!host || !config) return;
    const ip = (config?.station?.ip || "").trim();
    const isOpen = activeCardId === "speaker";
    host.classList.toggle("is-open", isOpen);

    const modelName = ip ? getSpeakerModelName() : "Подключить Яндекс Станцию";
    const online = Boolean(lastInspectInfo?.reachable && lastInspectInfo?.quasar_bridge_healthy);
    const badgeText = !ip ? "Не выбрана" : online ? "В сети" : lastInspectInfo ? "Нет связи" : "Проверка…";
    const badgeCls = !ip ? "warn" : online ? "ok" : lastInspectInfo ? "err" : "";
    const vpnOn = Boolean(config?.station?.vpn_enabled && (config?.station?.vpn_config || "").trim());
    const vpnSub = /^(?:https?|ssconf):\/\//i.test(String(config?.station?.vpn_config || "").trim());
    const wwText = lastInspectInfo?.wakeword_mode === "zhora_only" ? "Только «Жора»"
      : lastInspectInfo?.wakeword_mode === "zhora_and_alisa" ? "«Жора» и «Алиса»"
      : "«Алиса»";

    const pills = ip
      ? `<div class="cp-speaker-meta-pills">
          <span class="wiz-pill ${isStandaloneMode() ? "ok" : "amber"}">${isStandaloneMode() ? "Автономно 24/7" : "Вместе с ПК"}</span>
          <span class="wiz-pill cyan">${esc(activeMusicLabel())}</span>
          ${vpnOn ? `<span class="wiz-pill">${vpnSub ? "VPN · мульти-подписка" : "VPN включён"}</span>` : ""}
        </div>`
      : `<div class="cp-card-sub">Запусти мастер, чтобы автоматически найти и настроить колонку.</div>`;

    host.innerHTML = `
      <button type="button" class="cp-card-head" data-toggle-card="speaker" aria-expanded="${isOpen}">
        <div class="cp-card-left">
          <span class="cp-card-ico">${ICONS.speaker}</span>
          <div class="cp-card-copy">
            <span class="cp-card-title">${esc(modelName)}</span>
            ${pills}
          </div>
        </div>
        <div class="cp-card-right">
          <span class="status-badge ${badgeCls}">${esc(badgeText)}</span>
          ${ICONS.chevron}
        </div>
      </button>
      <div class="cp-card-collapse">
        <div class="cp-card-collapse-inner">
          <div class="cp-card-body">
            ${!ip ? `
              <p class="muted small">Колонка ещё не привязана. Мастер найдёт её в домашнем Wi-Fi и проведёт по всем шагам с иллюстрациями.</p>
              <div class="action-row compact">
                <button type="button" class="btn primary sm" id="spOpenWizard">Найти и настроить колонку</button>
              </div>
            ` : `
              <div class="cp-speaker-grid">
                <div class="cp-stat-tile"><span>Адрес (IP)</span><strong>${esc(ip)}</strong></div>
                <div class="cp-stat-tile"><span>Ассистент Жора</span><strong>${online ? "Работает" : lastInspectInfo ? "Нет связи" : "Проверка…"}</strong></div>
                <div class="cp-stat-tile"><span>Слово активации</span><strong>${esc(wwText)}</strong></div>
                <div class="cp-stat-tile"><span>Музыка</span><strong>${esc(activeMusicLabel())}</strong></div>
              </div>

              <div class="wiz-choice-grid" style="margin:4px 0 0">
                <button type="button" class="wiz-choice-card ${isStandaloneMode() ? "active" : ""}" data-sp-mode="standalone">
                  <div class="wiz-choice-head">
                    <span class="wiz-choice-title">Автономно на колонке</span>
                    <span class="wiz-pill ok">Без ПК</span>
                  </div>
                  <span class="wiz-choice-desc">Работает 24/7 сама по себе прямо на колонке.</span>
                </button>
                <button type="button" class="wiz-choice-card ${!isStandaloneMode() ? "active" : ""}" data-sp-mode="pc_bridge">
                  <div class="wiz-choice-head">
                    <span class="wiz-choice-title">Вместе с компьютером</span>
                  </div>
                  <span class="wiz-choice-desc">Использует этот ПК и его VPN как мост.</span>
                </button>
              </div>

              <div class="action-row compact">
                ${isStandaloneMode() ? `<button type="button" class="btn primary sm" id="spSyncNow">Загрузить настройки в колонку</button>` : ""}
                <button type="button" class="btn secondary sm" id="spRefresh">${ICONS.refresh}<span>Обновить с колонки</span></button>
                <button type="button" class="btn secondary sm" id="spReconfigure">Перенастроить / сменить колонку</button>
              </div>

              <details class="subtle-details" style="margin-top:4px">
                <summary>Вернуть заводскую Алису</summary>
                <div class="details-body">
                  <p class="muted small" style="margin-bottom:8px">Откатывает Жору и возвращает стандартную работу колонки.</p>
                  <div class="check-group" style="margin-bottom:10px">
                    <label class="check-row"><input type="checkbox" id="optRollbackWakeword" /> <span>Вернуть активацию «Алиса»</span></label>
                    <label class="check-row"><input type="checkbox" id="optRollbackOta" /> <span>Вернуть обновления Яндекс (OTA)</span></label>
                  </div>
                  <button type="button" class="btn danger sm" id="btnSpRollback">Откатить колонку</button>
                  <div class="notice hidden" id="spRollbackRes" style="margin-top:8px"></div>
                </div>
              </details>
            `}
          </div>
        </div>
      </div>
    `;

    host.querySelector('[data-toggle-card="speaker"]')?.addEventListener("click", () => toggleCard("speaker"));
    $("#spOpenWizard", host)?.addEventListener("click", () => window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: true }));
    $("#spReconfigure", host)?.addEventListener("click", () => window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: true }));
    $("#spRefresh", host)?.addEventListener("click", async () => {
      await refreshSpeakerInspect({ forcePull: true });
    });
    $("#spSyncNow", host)?.addEventListener("click", (e) => syncStandaloneToStation({ button: e.currentTarget }));
    $$("[data-sp-mode]", host).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextMode = btn.dataset.spMode;
        if (config?.station?.mode === nextMode) return;
        setPath(config, "station.mode", nextMode);
        await saveConfig(true, true, true);
        renderSpeakerCard();
        toast(nextMode === "standalone" ? "Выбран автономный режим" : "Выбран режим с компьютером", "ok");
      });
    });
    $("#btnSpRollback", host)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#spRollbackRes", host);
      btn.disabled = true;
      if (resEl) {
        resEl.className = "notice";
        resEl.textContent = "Откатываю колонку…";
        resEl.classList.remove("hidden");
      }
      try {
        const res = await api("POST", "/api/provision/rollback", {
          ip,
          restore_wakeword: Boolean($("#optRollbackWakeword", host)?.checked),
          restore_ota: Boolean($("#optRollbackOta", host)?.checked),
        });
        if (res?.ok) {
          if (resEl) {
            resEl.className = "notice ok";
            resEl.textContent = "Готово! Заводская Алиса восстановлена.";
          }
          refreshSpeakerInspect();
        } else if (resEl) {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось откатить колонку.";
        }
      } catch (err) {
        if (resEl) {
          resEl.className = "notice err";
          resEl.textContent = err?.message || "Ошибка связи при откате.";
        }
      } finally {
        btn.disabled = false;
      }
    });
  }

  async function pullStateFromStation({ silent = true, force = false } = {}) {
    if (!isStandaloneMode()) return null;
    const ip = (config?.station?.ip || "").trim();
    if (!ip || stationPullInFlight) return null;
    if (!force && standaloneNeedsSync) return null;
    stationPullInFlight = true;
    try {
      const res = await api("POST", "/api/station/pull-standalone-config", { ip });
      if (res?.ok && res.has_standalone_config) {
        if (res.config && typeof res.config === "object") {
          config = res.config;
          if (res.changed) llmSelectedPreset = null;
        }
        remindersCache = Array.isArray(res.reminders) ? res.reminders : [];
        remindersOffline = false;
        remindersError = "";
        if (Array.isArray(res.alarms)) {
          alarmsCache = res.alarms;
          alarmsOffline = false;
          alarmsError = "";
        }
        if (force) standaloneNeedsSync = false;
        lastStationPullAt = Date.now();
        initialStationPulled = true;
        applyTheme();
        updateAllCardHeaders();
        renderQuickStrip();
        renderSpeakerCard();
        updateSpeakerPill();
        updateSyncUI();
        updateContextualBanners();
        updateMascotForContext();
        if (activeCardId && activeCardId !== "speaker" && (res.changed || force || activeCardId === "reminders" || activeCardId === "alarms")) {
          renderCardBody(activeCardId, { skipAutoFetch: true });
        }
        if (!silent) {
          toast(res.changed ? "Настройки и напоминания обновлены с колонки" : "Настройки на этом ПК уже актуальны", "ok");
        } else if (res.changed) {
          toast("Подтянул актуальные настройки с колонки", "ok");
        }
        return res;
      }
      if (!silent && res?.error) {
        toast(res.error, "warn");
      }
      return res;
    } catch {
      if (!silent) toast("Не получилось обновить настройки с колонки", "warn");
      return null;
    } finally {
      stationPullInFlight = false;
    }
  }

  async function refreshSpeakerInspect({ forcePull = false } = {}) {
    const ip = (config?.station?.ip || "").trim();
    if (!ip || speakerInspectInFlight) return;
    speakerInspectInFlight = true;
    let shouldPull = false;
    try {
      const res = await api("POST", "/api/provision/inspect", { ip });
      if (res && typeof res === "object") {
        lastInspectInfo = res;
        if (res.platform && res.platform !== config?.station?.platform) {
          setPath(config, "station.platform", res.platform);
        }
        if (isStandaloneMode() && res.reachable && res.standalone_installed) {
          shouldPull = forcePull || (!standaloneNeedsSync && !initialStationPulled);
        }
      }
    } catch {
      lastInspectInfo = { reachable: false };
    } finally {
      speakerInspectInFlight = false;
      updateSpeakerPill();
      updateSyncUI();
      updateContextualBanners();
      if (activeCardId !== "speaker") {
        renderSpeakerCard();
      } else {
        const badge = $("#cpSpeakerCard .status-badge");
        if (badge) {
          const online = Boolean(lastInspectInfo?.reachable && lastInspectInfo?.quasar_bridge_healthy);
          badge.className = `status-badge ${online ? "ok" : "err"}`;
          badge.textContent = online ? "В сети" : "Нет связи";
        }
      }
      if (activeCardId === "music") {
        const s1 = $("#cpSpStep1");
        if (s1) {
          const spSoloistOk = Boolean((config?.spotify?.soloist_key || "").trim() || lastInspectInfo?.soloist_has_key);
          const soloistOnSpeaker = Boolean(lastInspectInfo?.soloist_installed);
          s1.classList.toggle("is-done", spSoloistOk);
          const num = $("#cpSpStep1Num");
          if (num) num.textContent = spSoloistOk ? "✓" : "1";
          const badge = $("#cpSpStep1Badge");
          if (badge) {
            badge.className = `wiz-pill ${spSoloistOk ? "ok" : "amber"}`;
            badge.textContent = soloistOnSpeaker && spSoloistOk ? "✓ Установлен" : spSoloistOk ? "✓ Ключ указан" : "Нужен для колонки";
          }
          const note = $("#cpSpStep1Note");
          if (note) {
            note.textContent = `Нужен, чтобы колонка появилась в Spotify Connect.${!soloistOnSpeaker ? " При нажатии «Загрузить в колонку» плеер Soloist установится на колонку автоматически (займёт 1–2 минуты)." : ""}`;
          }
        }
      }
      updateMascotForContext();
    }
    if (shouldPull) {
      await pullStateFromStation({ silent: !forcePull, force: forcePull });
    } else if (forcePull && lastInspectInfo && !lastInspectInfo.reachable) {
      toast("Колонка сейчас не в сети", "warn");
    } else if (forcePull) {
      toast("Статус обновлён", "ok");
    }
  }

  function updateContextualBanners() {
    const portBanner = $("#cpPortBanner");
    if (portBanner) {
      const conflict = status?.port_conflict;
      portBanner.classList.toggle("hidden", !conflict);
      if (conflict && $("#cpPortBannerText")) {
        $("#cpPortBannerText").textContent = conflict.message || "Порт занят другой программой — можно подобрать свободный автоматически.";
      }
    }

    const orphanBanner = $("#cpOrphanDnsBanner");
    if (orphanBanner) {
      const show = Boolean(routerDnsStatus?.has_backup);
      orphanBanner.classList.toggle("hidden", !show);
      if (show) {
        $("#orphanDnsCreds")?.classList.toggle("hidden", Boolean(routerDnsStatus.can_auto_restore));
      }
    }

    const soloistBanner = $("#cpSoloistBanner");
    if (soloistBanner) {
      const needPair = Boolean(
        config?.spotify?.enabled &&
        lastInspectInfo?.soloist_running &&
        lastInspectInfo?.soloist_logged_in === false
      );
      soloistBanner.classList.toggle("hidden", !needPair);
    }
  }

  // --- Quick Toggle Strip ---
  function renderQuickStrip() {
    const host = $("#cpQuickStrip");
    if (!host || !config) return;
    const kids = Boolean(config?.assistant?.kids_mode);
    const vpnOn = Boolean(config?.station?.vpn_enabled);
    const pcOn = Boolean(config?.pc_control?.enabled);

    host.innerHTML = `
      <label class="cp-quick-chip kids ${kids ? "is-on" : ""}">
        <div class="cp-quick-label">
          <strong>Детский режим 0+</strong>
          <span>${kids ? "Фильтр 18+ активен" : "Обычный режим"}</span>
        </div>
        <input type="checkbox" class="toggle" id="qKids" ${kids ? "checked" : ""} />
      </label>
      <label class="cp-quick-chip ${vpnOn ? "is-on" : ""}">
        <div class="cp-quick-label">
          <strong>VPN на колонке</strong>
          <span>${vpnOn ? "Включён" : "Выключен"}</span>
        </div>
        <input type="checkbox" class="toggle" id="qVpn" ${vpnOn ? "checked" : ""} />
      </label>
      <label class="cp-quick-chip ${pcOn ? "is-on" : ""}">
        <div class="cp-quick-label">
          <strong>Управление ПК</strong>
          <span>${pcOn ? "Разрешено" : "Выключено"}</span>
        </div>
        <input type="checkbox" class="toggle" id="qPc" ${pcOn ? "checked" : ""} />
      </label>
    `;

    $("#qKids", host)?.addEventListener("change", async (e) => {
      const on = Boolean(e.target.checked);
      setPath(config, "assistant.kids_mode", on);
      if (on) setPath(config, "assistant.allow_profanity_mirror", false);
      await saveConfig(true, true, true);
      if (activeCardId === "assistant") renderCardBody("assistant");
      toast(on ? "Детский режим 0+ включён" : "Детский режим выключен", "ok");
    });
    $("#qVpn", host)?.addEventListener("change", async (e) => {
      const on = Boolean(e.target.checked);
      setPath(config, "station.vpn_enabled", on);
      await saveConfig(false, true, true);
      if (activeCardId === "vpn") renderCardBody("vpn");
      toast(on ? "VPN включён" : "VPN выключен", "ok");
    });
    $("#qPc", host)?.addEventListener("change", async (e) => {
      const on = Boolean(e.target.checked);
      setPath(config, "pc_control.enabled", on);
      await saveConfig(true, true, true);
      if (activeCardId === "pc") renderCardBody("pc");
      toast(on ? "Управление ПК включено" : "Управление ПК выключено", "ok");
    });
  }

  // --- Card Metadata (single source of truth for headers & badges) ---
  function getCardMeta(id) {
    const voiceLabel = (VOICE_OPTIONS.find(([v]) => v === config?.assistant?.voice) || [null, "Ермил"])[1].split(" (")[0];
    const kids = Boolean(config?.assistant?.kids_mode);
    const hasKey = Boolean((config?.llm?.api_key || "").trim());
    const vpnOn = Boolean(config?.station?.vpn_enabled);
    const vpnCfg = String(config?.station?.vpn_config || "").trim();
    const vpnIsSub = /^(?:https?|ssconf):\/\//i.test(vpnCfg);
    const vpnFbCount = Array.isArray(config?.station?.vpn_fallback_configs)
      ? config.station.vpn_fallback_configs.filter((x) => String(x || "").trim()).length
      : 0;
    const spOn = Boolean(config?.spotify?.enabled);
    const ymOn = Boolean(config?.yandex_music?.enabled && (config?.yandex_music?.oauth_token || "").trim());
    const tgOn = Boolean(config?.telegram_bot?.enabled);
    const tgReady = Boolean(tgOn && (config?.telegram_bot?.bot_token || "").trim() && (config?.telegram_bot?.chat_id || "").trim());
    const calFeeds = getCalFeeds();
    const calOn = Boolean(config?.calendar?.enabled);
    const calReady = Boolean(calOn && calFeeds.length > 0);
    const trkOn = Boolean(config?.tracker?.enabled);
    const trkReady = Boolean(trkOn && (config?.tracker?.oauth_token || "").trim() && (config?.tracker?.org_id || "").trim());
    const glOn = Boolean(config?.gitlab?.enabled);
    const glReady = Boolean(glOn && (config?.gitlab?.host || "").trim() && (config?.gitlab?.token || "").trim());
    const pcOn = Boolean(config?.pc_control?.enabled);

    switch (id) {
      case "assistant":
        return {
          title: "Голос и характер",
          sub: `${voiceLabel} · ${config?.assistant?.city || "Город не указан"}${kids ? " · Детский режим 0+" : ""}`,
          icon: ICONS.voice,
          badge: kids ? "0+" : voiceLabel,
          badgeCls: kids ? "cyan" : "ok",
          isOn: true,
        };
      case "llm": {
        const lp = llmPresetById(detectLlmPreset(config?.llm));
        const mod = String(config?.llm?.model || "").trim();
        const sub = lp.id === "gemini"
          ? "Google Gemini (рекомендуется)"
          : mod ? `${lp.title} · ${mod}` : lp.title;
        return {
          title: "Интеллект",
          sub,
          icon: ICONS.brain,
          badge: hasKey ? "Подключён" : "Нужен ключ",
          badgeCls: hasKey ? "ok" : "warn",
          isOn: hasKey,
        };
      }
      case "vpn":
        return {
          title: "VPN на колонке",
          sub: "Для нейросети и Spotify из России. Яндекс всегда идёт напрямую.",
          icon: ICONS.shield,
          badge: vpnOn ? (vpnCfg ? (vpnIsSub ? "Подписка (мульти)" : vpnFbCount > 0 ? `+${vpnFbCount} рез.` : "Включён") : "Нужен ключ") : "Выключен",
          badgeCls: vpnOn ? (vpnCfg ? "ok" : "warn") : "",
          isOn: vpnOn,
        };
      case "music":
        return {
          title: "Музыка",
          sub: ymOn ? `Яндекс Музыка · ${config?.yandex_music?.account_name || "умная волна"}` : spOn ? "Spotify · умная волна и поиск по словам" : "Выбери Яндекс Музыку или Spotify",
          icon: ICONS.music,
          badge: ymOn ? "Яндекс Музыка" : spOn ? "Spotify" : "Не выбран",
          badgeCls: (ymOn || spOn) ? "ok" : "warn",
          isOn: ymOn || spOn,
        };
      case "alarms": {
        const almEngine = (config?.alarms?.engine || "zhora") === "alice" ? "alice" : "zhora";
        if (almEngine === "alice") {
          return {
            title: "Будильники",
            sub: "Встроенный будильник Алисы (выключается кнопкой на корпусе колонки).",
            icon: ICONS.alarm,
            badge: alarmRinging ? "Звонит!" : "Алиса",
            badgeCls: alarmRinging ? "warn" : "",
            isOn: true,
          };
        }
        const list = Array.isArray(alarmsCache) ? alarmsCache : null;
        const activeList = list ? list.filter((x) => x.enabled !== false) : null;
        const earliest = activeList && activeList.length
          ? activeList.slice().sort((a, b) => String(a.time || "").localeCompare(String(b.time || "")))[0].time
          : "";
        return {
          title: "Будильники",
          sub: "Под песню из Spotify / Яндекс Музыки, повторы по дням и кнопки в Telegram.",
          icon: ICONS.alarm,
          badge: alarmRinging ? "Звонит!" : activeList !== null ? (activeList.length > 0 ? `${activeList.length} активн.${earliest ? ` · ${earliest}` : ""}` : "Пусто") : "24/7",
          badgeCls: alarmRinging ? "warn" : (activeList && activeList.length > 0) ? "ok" : "",
          isOn: true,
        };
      }
      case "reminders": {
        const remLead = Number.isFinite(Number(config?.reminders?.default_lead_minutes)) ? Number(config.reminders.default_lead_minutes) : 30;
        const remCount = Array.isArray(remindersCache) ? remindersCache.length : null;
        return {
          title: "Напоминания",
          sub: remLead > 0 ? `События заранее за ${remLead} мин · хранятся на колонке 24/7.` : "Напоминаю ровно вовремя · хранятся на колонке 24/7.",
          icon: ICONS.bell,
          badge: remCount !== null ? (remCount > 0 ? `${remCount} активн.` : "Пусто") : (remLead > 0 ? `за ${remLead} мин` : "Вовремя"),
          badgeCls: remCount > 0 ? "ok" : "",
          isOn: true,
        };
      }
      case "telegram":
        return {
          title: "Telegram-бот",
          sub: "Планы дня, ссылки и двустороннее общение голосом и текстом.",
          icon: ICONS.send,
          badge: tgReady ? "Подключён" : tgOn ? "Нужен токен" : "Выключен",
          badgeCls: tgReady ? "ok" : tgOn ? "warn" : "",
          isOn: tgOn,
        };
      case "calendar":
        return {
          title: "Календарь",
          sub: "Google, Яндекс, Apple iCloud и Outlook в одном расписании.",
          icon: ICONS.calendar,
          badge: calReady ? (calFeeds.length > 1 ? `${calFeeds.length} календаря` : "Подключён") : calOn ? "Нужна ссылка" : "Выключен",
          badgeCls: calReady ? "ok" : calOn ? "warn" : "",
          isOn: calOn,
        };
      case "tracker":
        return {
          title: "Яндекс Трекер",
          sub: "Твои задачи и утренний план рабочего дня.",
          icon: ICONS.tracker,
          badge: trkReady ? "Подключён" : trkOn ? "Настроить" : "Выключен",
          badgeCls: trkReady ? "ok" : trkOn ? "warn" : "",
          isOn: trkOn,
        };
      case "gitlab":
        return {
          title: "GitLab",
          sub: "Проверка пайплайнов, MR и задач голосом.",
          icon: ICONS.gitlab,
          badge: glReady ? (config?.gitlab?.host || "Подключён") : glOn ? "Настроить" : "Выключен",
          badgeCls: glReady ? "ok" : glOn ? "warn" : "",
          isOn: glOn,
        };
      case "pc":
      default:
        return {
          title: "Управление компьютером",
          sub: "Сайты, приложения, громкость ПК, автозапуск и трей.",
          icon: ICONS.laptop,
          badge: pcOn ? "Включено" : "Выключено",
          badgeCls: pcOn ? "ok" : "",
          isOn: pcOn,
        };
    }
  }

  function mountCards() {
    const buildShell = (id) => {
      const m = getCardMeta(id);
      return `
        <article class="cp-card ${m.isOn ? "is-on" : ""}" id="cpCard-${id}" data-card-id="${id}">
          <button type="button" class="cp-card-head" data-toggle-card="${id}" aria-expanded="false">
            <div class="cp-card-left">
              <span class="cp-card-ico">${m.icon}</span>
              <div class="cp-card-copy">
                <span class="cp-card-title">${esc(m.title)}</span>
                <span class="cp-card-sub" data-card-sub="${id}">${esc(m.sub)}</span>
              </div>
            </div>
            <div class="cp-card-right">
              <span class="status-badge ${m.badgeCls}" data-card-badge="${id}">${esc(m.badge)}</span>
              ${ICONS.chevron}
            </div>
          </button>
          <div class="cp-card-collapse">
            <div class="cp-card-collapse-inner">
              <div class="cp-card-body" id="cpBody-${id}"></div>
            </div>
          </div>
        </article>`;
    };
    const core = $("#cpGroupCore");
    const ints = $("#cpGroupIntegrations");
    if (core) core.innerHTML = CORE_CARDS.map(buildShell).join("");
    if (ints) ints.innerHTML = INT_CARDS.map(buildShell).join("");

    $$("[data-toggle-card]").forEach((btn) => {
      btn.addEventListener("click", () => toggleCard(btn.dataset.toggleCard));
    });
  }

  function updateAllCardHeaders() {
    if (!config) return;
    for (const id of ALL_CARDS) {
      const card = $(`#cpCard-${id}`);
      if (!card) continue;
      const m = getCardMeta(id);
      card.classList.toggle("is-on", m.isOn);
      const sub = card.querySelector(`[data-card-sub="${id}"]`);
      const badge = card.querySelector(`[data-card-badge="${id}"]`);
      if (sub) sub.textContent = m.sub;
      if (badge) {
        badge.textContent = m.badge;
        badge.className = `status-badge ${m.badgeCls}`;
      }
    }
  }

  function clearCardTimers() {
    if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
    if (spotifyOAuthPollTimer) { clearInterval(spotifyOAuthPollTimer); spotifyOAuthPollTimer = null; }
    if (soloistPollTimer) { clearInterval(soloistPollTimer); soloistPollTimer = null; }
  }

  function toggleCard(id) {
    clearCardTimers();
    const prev = activeCardId;
    activeCardId = prev === id ? null : id;

    // Close speaker card if needed
    const spCard = $("#cpSpeakerCard");
    if (spCard) {
      const spOpen = activeCardId === "speaker";
      spCard.classList.toggle("is-open", spOpen);
      spCard.querySelector('[data-toggle-card="speaker"]')?.setAttribute("aria-expanded", String(spOpen));
      if (spOpen) renderSpeakerCard();
    }

    for (const cid of ALL_CARDS) {
      const card = $(`#cpCard-${cid}`);
      if (!card) continue;
      const open = activeCardId === cid;
      card.classList.toggle("is-open", open);
      card.querySelector(`[data-toggle-card="${cid}"]`)?.setAttribute("aria-expanded", String(open));
      if (open) {
        if (cid === "music") {
          musicTab = config?.spotify?.enabled ? "spotify" : "yandex";
        }
        renderCardBody(cid);
        setTimeout(() => card.scrollIntoView({ behavior: "smooth", block: "nearest" }), 60);
      }
    }
    updateMascotForContext();
  }

  function bindAutoInputs(root, onAfterSave = null) {
    let t = null;
    $$("[data-cfg]", root).forEach((el) => {
      const path = el.dataset.cfg;
      if (el.type === "checkbox") {
        el.addEventListener("change", async () => {
          setPath(config, path, Boolean(el.checked));
          await saveConfig(true, true, true);
          if (onAfterSave) onAfterSave(path);
        });
      } else if (el.tagName === "SELECT") {
        el.addEventListener("change", async () => {
          setPath(config, path, el.value);
          await saveConfig(true, true, true);
          if (onAfterSave) onAfterSave(path);
        });
      } else {
        el.addEventListener("input", () => {
          setPath(config, path, el.value.trim());
          clearTimeout(t);
          t = setTimeout(async () => {
            await saveConfig(false, true, true);
            if (onAfterSave) onAfterSave(path);
          }, 350);
        });
      }
    });
  }

  // --- Per-Card Bodies ---
  function renderCardBody(id, opts = {}) {
    const body = $(`#cpBody-${id}`);
    if (!body || !config) return;
    switch (id) {
      case "assistant": renderAssistantBody(body); break;
      case "llm": renderLlmBody(body); break;
      case "vpn": renderVpnBody(body); break;
      case "music": renderMusicBody(body); break;
      case "alarms": renderAlarmsBody(body, Boolean(opts.skipAutoFetch)); break;
      case "reminders": renderRemindersBody(body, Boolean(opts.skipAutoFetch)); break;
      case "telegram": renderTelegramBody(body); break;
      case "calendar": renderCalendarBody(body); break;
      case "tracker": renderTrackerBody(body); break;
      case "gitlab": renderGitlabBody(body); break;
      case "pc": renderPcBody(body); break;
    }
    bindEyeToggles(body);
  }

  function formatSensitivityLabel(pct) {
    const v = Number(pct) || 60;
    if (v <= 25) return "Строгая";
    if (v <= 45) return "Спокойная";
    if (v <= 70) return "Сбалансированно";
    if (v <= 85) return "Высокая";
    return "Максимальная";
  }

  function renderAssistantBody(body) {
    const a = config.assistant || {};
    const curCity = a.city || "";
    const curTz = a.timezone || "Europe/Moscow";
    const clock = formatTimeInZone(curTz);
    const kids = Boolean(a.kids_mode);
    const wwSensRaw = Number(a.wakeword_sensitivity);
    const wwSens = Number.isFinite(wwSensRaw) ? Math.max(10, Math.min(100, Math.round(wwSensRaw))) : 60;
    const wwPresets = [
      [25, "Строгая · 25%"],
      [60, "Сбалансированно · 60%"],
      [80, "Высокая · 80%"],
      [100, "Макс · 100%"],
    ];
    const wwNotInstalled = Boolean(lastInspectInfo && lastInspectInfo.reachable && !lastInspectInfo.wakeword_installed);

    body.innerHTML = `
      <div class="field-grid">
        <div class="field">
          <label for="cpUserName">Как тебя называть</label>
          <input type="text" id="cpUserName" data-cfg="assistant.user_name" value="${esc(a.user_name || "")}" placeholder="Например: Алексей" />
        </div>
        <div class="field">
          <label for="cpAsstName">Имя ассистента</label>
          <input type="text" id="cpAsstName" data-cfg="assistant.name" value="${esc(a.name || "Жора")}" placeholder="Жора" />
        </div>
      </div>

      <div class="field-grid">
        <div class="field cp-geo-wrap">
          <label for="cpCity">Город (для погоды и времени)</label>
          <input type="text" id="cpCity" value="${esc(curCity)}" placeholder="Начни вводить город…" autocomplete="off" />
          <div class="cp-geo-dropdown hidden" id="cpGeoDrop"></div>
        </div>
        <div class="field">
          <label for="cpTz">Часовой пояс ${clock ? `<span class="muted small">· сейчас ${esc(clock.time)}</span>` : ""}</label>
          <select id="cpTz" data-cfg="assistant.timezone">${buildTimezoneOptionsHtml(curTz)}</select>
        </div>
      </div>

      <div class="wiz-city-chips" style="margin-top:-4px">
        ${QUICK_CITIES.map((c) => `<button type="button" class="wiz-chip ${curCity === c.city ? "active" : ""}" data-qcity="${esc(c.city)}" data-qtz="${esc(c.tz)}">${esc(c.city)}</button>`).join("")}
      </div>

      <div class="field">
        <label for="cpVoice">Голос озвучки</label>
        <select id="cpVoice" data-cfg="assistant.voice">
          ${VOICE_OPTIONS.map(([val, label]) => `<option value="${esc(val)}" ${val === (a.voice || "ermil") ? "selected" : ""}>${esc(label)}</option>`).join("")}
        </select>
      </div>

      <div class="cp-range-card">
        <div class="cp-range-head">
          <span class="cp-range-title">Чувствительность отклика на «Жора»</span>
          <span class="cp-range-val" id="cpWwSensVal">${wwSens}% · ${esc(formatSensitivityLabel(wwSens))}</span>
        </div>
        <div class="cp-range-desc">${wwNotInstalled
          ? "На колонке сейчас заводская активация «Алиса» — настройка сработает после установки модели «Жора»."
          : "Выше — лучше слышит тихое «Жора» издалека, но чаще откликается на похожие слова. После «Загрузить в колонку» применится за пару секунд."}</div>
        <input type="range" class="cp-range" id="cpWwSens" min="10" max="100" step="5" value="${wwSens}" />
        <div class="cp-range-presets">
          ${wwPresets.map(([v, lbl]) => `<button type="button" class="wiz-chip ${wwSens === v ? "active" : ""}" data-ww-preset="${v}">${esc(lbl)}</button>`).join("")}
        </div>
      </div>

      <label class="switch-row">
        <div>
          <div class="switch-title">Дослушивать после ответа</div>
          <div class="switch-desc">После ответа колонка сама открывает микрофон на 5 сек для продолжения диалога. Выключи, если мешает фоновая музыка или рядом стоящая колонка.</div>
        </div>
        <input type="checkbox" class="toggle" id="cpListenAfterReply" ${a.listen_after_reply !== false ? "checked" : ""} />
      </label>

      <div class="field">
        <label>Характер общения</label>
        <div class="wiz-persona-grid">
          ${PERSONA_CARDS.map((p) => `
            <button type="button" class="wiz-persona-card ${(a.persona_style || "friendly") === p.id ? "active" : ""}" data-persona="${p.id}">
              <strong>${esc(p.title)}</strong>
              <span>${esc(p.desc)}</span>
            </button>`).join("")}
        </div>
      </div>

      <label class="switch-row">
        <div>
          <div class="switch-title">Детский режим (0+)</div>
          <div class="switch-desc">Строго фильтрует мат, темы 18+, насилие и опасный контент.</div>
        </div>
        <input type="checkbox" class="toggle" id="cpKidsToggle" ${kids ? "checked" : ""} />
      </label>

      <label class="switch-row">
        <div>
          <div class="switch-title">Зеркалить резкий тон</div>
          <div class="switch-desc">Отвечает дерзко, только если ты сам заговорил резко.</div>
        </div>
        <input type="checkbox" class="toggle" id="cpProfToggle" ${a.allow_profanity_mirror && !kids ? "checked" : ""} ${kids ? "disabled" : ""} />
      </label>

      <div class="field">
        <label for="cpCustomPrompt">Дополнительные указания (по желанию)</label>
        <textarea id="cpCustomPrompt" data-cfg="assistant.custom_prompt" rows="2" placeholder="Например: отвечай максимально коротко, без лишних шуток.">${esc(a.custom_prompt || "")}</textarea>
      </div>
    `;

    bindAutoInputs(body);

    $$("[data-qcity]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "assistant.city", btn.dataset.qcity);
        setPath(config, "assistant.timezone", btn.dataset.qtz);
        await saveConfig(true, true, true);
        renderAssistantBody(body);
        toast(`Город: ${btn.dataset.qcity}`, "ok");
      });
    });

    $$("[data-persona]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "assistant.persona_style", btn.dataset.persona);
        $$("[data-persona]", body).forEach((b) => b.classList.toggle("active", b === btn));
        await saveConfig(true, true, true);
      });
    });

    $("#cpKidsToggle", body)?.addEventListener("change", async (e) => {
      const on = Boolean(e.target.checked);
      setPath(config, "assistant.kids_mode", on);
      if (on) setPath(config, "assistant.allow_profanity_mirror", false);
      await saveConfig(true, true, true);
      renderAssistantBody(body);
    });

    $("#cpProfToggle", body)?.addEventListener("change", async (e) => {
      const on = Boolean(e.target.checked);
      setPath(config, "assistant.allow_profanity_mirror", on);
      if (on) setPath(config, "assistant.kids_mode", false);
      await saveConfig(true, true, true);
      renderAssistantBody(body);
    });

    const wwSlider = $("#cpWwSens", body);
    const wwValEl = $("#cpWwSensVal", body);
    const updateWwUi = (val) => {
      if (wwSlider) wwSlider.value = String(val);
      if (wwValEl) wwValEl.textContent = `${val}% · ${formatSensitivityLabel(val)}`;
      $$("[data-ww-preset]", body).forEach((b) => b.classList.toggle("active", Number(b.dataset.wwPreset) === Number(val)));
    };
    wwSlider?.addEventListener("input", () => updateWwUi(Number(wwSlider.value)));
    wwSlider?.addEventListener("change", async () => {
      const val = Number(wwSlider.value);
      setPath(config, "assistant.wakeword_sensitivity", val);
      await saveConfig(false, true, true);
    });
    $$("[data-ww-preset]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const val = Number(btn.dataset.wwPreset);
        updateWwUi(val);
        setPath(config, "assistant.wakeword_sensitivity", val);
        await saveConfig(false, true, true);
      });
    });

    $("#cpListenAfterReply", body)?.addEventListener("change", async (e) => {
      setPath(config, "assistant.listen_after_reply", Boolean(e.target.checked));
      await saveConfig(false, true, true);
    });

    // Smart city autocomplete via /api/geo/search
    const cityInp = $("#cpCity", body);
    const drop = $("#cpGeoDrop", body);
    let geoTimer = null;
    cityInp?.addEventListener("input", () => {
      clearTimeout(geoTimer);
      const q = (cityInp.value || "").trim();
      if (q.length < 2) {
        drop?.classList.add("hidden");
        return;
      }
      geoTimer = setTimeout(async () => {
        try {
          const res = await api("GET", `/api/geo/search?q=${encodeURIComponent(q)}`);
          const items = Array.isArray(res?.results) ? res.results : [];
          if (!items.length || !drop) {
            drop?.classList.add("hidden");
            return;
          }
          drop.innerHTML = items.slice(0, 6).map((it) => `
            <button type="button" class="cp-geo-item" data-geo-city="${esc(it.name || it.city || "")}" data-geo-tz="${esc(it.timezone || "Europe/Moscow")}">
              <span>${esc(it.name || it.city || "")}</span>
              <small>${esc([it.admin1, it.country].filter(Boolean).join(", "))}</small>
            </button>`).join("");
          drop.classList.remove("hidden");
          $$("[data-geo-city]", drop).forEach((b) => {
            b.addEventListener("click", async () => {
              setPath(config, "assistant.city", b.dataset.geoCity);
              setPath(config, "assistant.timezone", b.dataset.geoTz);
              drop.classList.add("hidden");
              await saveConfig(true, true, true);
              renderAssistantBody(body);
              toast(`Город: ${b.dataset.geoCity}`, "ok");
            });
          });
        } catch {
          drop?.classList.add("hidden");
        }
      }, 280);
    });
  }

  function renderLlmBody(body) {
    const llm = config.llm || {};
    const curId = llmSelectedPreset || detectLlmPreset(llm);
    const preset = llmPresetById(curId);
    const isGemini = preset.id === "gemini";
    const isCustom = preset.id === "custom";
    const apiKey = String(llm.api_key || "").trim();
    const keyMismatchWarn = (() => {
      if (!apiKey) return "";
      if (isGemini && apiKey.startsWith("sk-")) {
        return "Похоже, сейчас вставлен ключ от OpenAI / DeepSeek / OpenRouter (начинается на sk-). Для Google Gemini нужен ключ AIza…";
      }
      if (!isGemini && apiKey.startsWith("AIza")) {
        return `Похоже, сейчас вставлен ключ от Google Gemini (начинается на AIza…). Для ${preset.title} нужен отдельный API-ключ.`;
      }
      return "";
    })();

    const modelChipsHtml = preset.models.length > 1 ? `
      <div class="llm-model-chips">
        ${preset.models.map((m) => `<button type="button" class="wiz-chip ${(llm.model || "") === m ? "active" : ""}" data-llm-model="${esc(m)}">${esc(m)}</button>`).join("")}
      </div>` : "";

    body.innerHTML = `
      <div class="llm-preset-grid" role="radiogroup" aria-label="Провайдер нейросети">
        ${LLM_PRESETS.map((p) => `
          <button type="button" class="wiz-choice-card llm-preset-card ${p.id === preset.id ? "active" : ""}" role="radio" aria-checked="${p.id === preset.id}" data-llm-preset="${esc(p.id)}">
            <div class="wiz-choice-head">
              <span class="wiz-choice-title">${esc(p.title)}</span>
              ${p.badge ? `<span class="wiz-pill ${esc(p.badgeCls)}">${esc(p.badge)}</span>` : ""}
            </div>
            <span class="wiz-choice-desc">${esc(p.desc)}</span>
          </button>
        `).join("")}
      </div>

      <div class="llm-config-panel">
        <div class="llm-preset-note">${esc(preset.note)}</div>

        <div class="field" style="margin:0">
          <label for="cpLlmKey">API-ключ (${esc(preset.title)})</label>
          ${secretInputHtml({ id: "cpLlmKey", cfgPath: "llm.api_key", value: llm.api_key || "", placeholder: preset.placeholder })}
        </div>

        ${keyMismatchWarn ? `<div class="notice warn">${esc(keyMismatchWarn)}</div>` : ""}

        ${isCustom ? `
          <div class="field-grid">
            <div class="field" style="margin:0">
              <label for="cpLlmBase">Base URL</label>
              <input type="text" id="cpLlmBase" data-cfg="llm.base_url" value="${esc(llm.base_url || "")}" placeholder="https://api.example.com/v1" spellcheck="false" autocomplete="off" />
            </div>
            <div class="field" style="margin:0">
              <label for="cpLlmModel">Модель</label>
              <input type="text" id="cpLlmModel" data-cfg="llm.model" value="${esc(llm.model || "")}" placeholder="llama-3.3-70b" spellcheck="false" autocomplete="off" />
            </div>
          </div>
        ` : (!isGemini ? `
          <div class="field" style="margin:0">
            <label for="cpLlmModel">Модель</label>
            <input type="text" id="cpLlmModel" data-cfg="llm.model" value="${esc(llm.model || "")}" placeholder="${esc(preset.model)}" spellcheck="false" autocomplete="off" />
            ${modelChipsHtml}
          </div>
          <details class="llm-adv">
            <summary>Адрес сервера: <code>${esc(llm.base_url || preset.base_url)}</code></summary>
            <div class="field" style="margin:8px 0 0">
              <label for="cpLlmBase">Base URL (менять не нужно, если не используешь свой прокси)</label>
              <input type="text" id="cpLlmBase" data-cfg="llm.base_url" value="${esc(llm.base_url || preset.base_url)}" placeholder="${esc(preset.base_url)}" spellcheck="false" autocomplete="off" />
            </div>
          </details>
        ` : "")}

        <div class="action-row compact">
          <button type="button" class="btn primary sm" id="cpTestLlm">Проверить ключ</button>
          ${preset.keyUrl ? `<button type="button" class="btn secondary sm" id="cpGetLlmKey">${esc(preset.keyBtn)}</button>` : ""}
        </div>
        <div class="notice hidden" id="cpResLlm"></div>
      </div>
    `;

    bindAutoInputs(body);

    $$("[data-llm-preset]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextId = btn.dataset.llmPreset;
        const next = llmPresetById(nextId);
        const prevId = llmSelectedPreset || detectLlmPreset(config?.llm);
        llmSelectedPreset = next.id;
        setPath(config, "llm.provider", next.provider);
        if (next.id === "custom") {
          const curBase = String(config?.llm?.base_url || "").trim();
          const isKnown = LLM_PRESETS.some((p) => p.id !== "custom" && p.base_url && curBase.includes(p.base_url.replace(/^https:\/\//, "").split("/")[0]));
          if (isKnown) {
            setPath(config, "llm.base_url", "");
            setPath(config, "llm.model", "");
          }
        } else {
          setPath(config, "llm.base_url", next.base_url);
          if (next.id !== prevId || !(config?.llm?.model || "").trim()) {
            setPath(config, "llm.model", next.model);
          }
        }
        await saveConfig(true, true, true);
        updateAllCardHeaders();
        renderLlmBody(body);
      });
    });

    $$("[data-llm-model]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "llm.model", btn.dataset.llmModel);
        await saveConfig(true, true, true);
        updateAllCardHeaders();
        renderLlmBody(body);
      });
    });

    $("#cpGetLlmKey", body)?.addEventListener("click", () => {
      if (preset.keyUrl) openExternal(preset.keyUrl);
    });
    $("#cpTestLlm", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#cpResLlm", body);
      const apiKey = (config?.llm?.api_key || "").trim();
      if (!apiKey) {
        resEl.className = "notice err";
        resEl.textContent = "Сначала вставь API-ключ нейросети.";
        resEl.classList.remove("hidden");
        $("#cpLlmKey", body)?.focus();
        return;
      }
      if ((config?.llm?.provider || "gemini") === "openai_compatible" && !(config?.llm?.base_url || "").trim()) {
        resEl.className = "notice err";
        resEl.textContent = "Укажи Base URL сервера нейросети.";
        resEl.classList.remove("hidden");
        $("#cpLlmBase", body)?.focus();
        return;
      }
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю ключ…";
      resEl.classList.remove("hidden");
      try {
        await saveConfig(false, true, true);
        const res = await api("POST", "/api/test/llm", config.llm);
        if (res?.ok) {
          resEl.className = "notice ok";
          resEl.textContent = `Работает (${res.latency_ms} мс): «${res.reply}»`;
          setCpMascot("party", "Ключ рабочий! Готов отвечать на любые вопросы.", "ok");
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Ключ не подошёл.";
          setCpMascot("troubleshoot", "Не получилось достучаться до нейросети — проверь ключ и VPN.", "warn");
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = err?.message || "Ошибка проверки.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderVpnBody(body) {
    const st = config.station || {};
    body.innerHTML = `
      <label class="switch-row">
        <div>
          <div class="switch-title">Включить VPN на колонке</div>
          <div class="switch-desc">Нужен в России для Gemini, Telegram-бота и Spotify.</div>
        </div>
        <input type="checkbox" class="toggle" id="cpVpnToggle" data-cfg="station.vpn_enabled" ${st.vpn_enabled ? "checked" : ""} />
      </label>

      <div class="field">
        <label for="cpVpnCfg">Ссылка подписки или ключ VPN</label>
        <textarea id="cpVpnCfg" rows="3" spellcheck="false" autocomplete="off"
          placeholder="Вставь подписку (https://…), ключ (vless://, vmess://, ss://) или загрузи файл .conf / .yaml">${esc(st.vpn_config || "")}</textarea>
      </div>

      <div class="vpn-actions-row">
        <div class="action-row compact">
          <button type="button" class="btn secondary sm" id="cpPickVpnFile">Загрузить файл…</button>
          <button type="button" class="btn primary sm" id="cpTestVpn">Проверить ключ</button>
        </div>
        <span class="vpn-detect-pill hidden" id="cpVpnDetect"></span>
      </div>
      <div class="notice hidden" id="cpResVpn"></div>
      <div class="notice warn hidden" id="cpVpnHint"></div>
    `;

    bindAutoInputs(body);
    const inp = $("#cpVpnCfg", body);
    const pill = $("#cpVpnDetect", body);
    const hint = $("#cpVpnHint", body);
    const resEl = $("#cpResVpn", body);
    const toggle = $("#cpVpnToggle", body);
    let t = null;

    const refreshPreview = async () => {
      const raw = (inp?.value || "").trim();
      if (!pill) return;
      if (!raw) {
        pill.classList.add("hidden");
        hint?.classList.add("hidden");
        return;
      }
      try {
        const res = await api("POST", "/api/provision/vpn/parse", { config: raw });
        if (res?.ok) {
          pill.textContent = `✓ ${res.protocol_label || res.protocol} · ${res.label || res.server}`;
          pill.className = "vpn-detect-pill ok";
          if (hint) {
            if (res.protocol === "subscription") {
              hint.textContent = "Ссылка подписки сохранится целиком — при загрузке в колонку Жора сам подтянет рабочий сервер и до 3 резервных.";
              hint.className = "notice";
            } else if (res.protocol === "wireguard" || res.protocol === "shadowsocks") {
              hint.textContent = "В РФ этот протокол иногда блокируется провайдерами. Надёжнее всего VLESS (Reality) или AmneziaWG.";
              hint.className = "notice warn";
            } else {
              hint.classList.add("hidden");
            }
          }
        } else {
          pill.textContent = "Формат не распознан";
          pill.className = "vpn-detect-pill err";
          hint?.classList.add("hidden");
        }
        pill.classList.remove("hidden");
      } catch {
        pill.classList.add("hidden");
      }
    };
    if ((inp?.value || "").trim()) refreshPreview();

    inp?.addEventListener("input", () => {
      const val = (inp.value || "").trim();
      setPath(config, "station.vpn_config", val);
      setPath(config, "station.vpn_fallback_configs", []);
      resEl?.classList.add("hidden");
      clearTimeout(t);
      t = setTimeout(async () => {
        await saveConfig(false, true, true);
        refreshPreview();
      }, 300);
    });

    $("#cpPickVpnFile", body)?.addEventListener("click", async () => {
      if (!window.zhoraDesktop?.pickTextFile) {
        toast("Загрузка файла доступна в приложении", "warn");
        return;
      }
      const res = await window.zhoraDesktop.pickTextFile({
        title: "Выбери файл VPN (.conf / .yaml)",
        filters: [{ name: "VPN конфиг", extensions: ["conf", "yaml", "yml", "txt"] }],
      });
      if (res?.ok && res.content) {
        inp.value = res.content.trim();
        setPath(config, "station.vpn_config", inp.value);
        setPath(config, "station.vpn_fallback_configs", []);
        setPath(config, "station.vpn_enabled", true);
        if (toggle) toggle.checked = true;
        await saveConfig(false, true, true);
        refreshPreview();
        toast(`Загружен ${res.name || "VPN-файл"}`, "ok");
      }
    });

    $("#cpTestVpn", body)?.addEventListener("click", async (e) => {
      const raw = (inp?.value || "").trim();
      if (!raw) {
        toast("Сначала вставь ссылку подписки или ключ VPN", "warn");
        inp?.focus();
        return;
      }
      const btn = e.currentTarget;
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю подключение…";
      resEl.classList.remove("hidden");
      try {
        const ip = (config?.station?.ip || "").trim();
        const res = await api("POST", "/api/provision/vpn/test", { config: raw, ip });
        if (res?.ok) {
          const fbs = Array.isArray(res.fallback_configs) ? res.fallback_configs : [];
          if (res.from_subscription) {
            setPath(config, "station.vpn_config", raw);
            setPath(config, "station.vpn_fallback_configs", []);
          } else if (res.resolved_config) {
            inp.value = res.resolved_config;
            setPath(config, "station.vpn_config", res.resolved_config);
            setPath(config, "station.vpn_fallback_configs", fbs);
          }
          setPath(config, "station.vpn_enabled", true);
          if (toggle) toggle.checked = true;
          await saveConfig(false, true, true);
          const lat = res.latency_ms != null ? ` (${res.latency_ms} мс)` : "";
          const where = res.tested_on === "station" ? "прямо на колонке" : "на этом ПК";
          const fbTxt = fbs.length > 0 ? ` · +${fbs.length} рез.` : "";
          const subNote = res.from_subscription ? ` (из подписки · ${res.nodes_count || "?"} серв.${fbTxt})` : "";
          resEl.className = "notice ok";
          resEl.textContent = `Работает ${where}${lat} · ${res.protocol_label || res.protocol} · ${res.label || res.server}${subNote}`;
          setCpMascot("party", "VPN работает! Жми «Загрузить в колонку», чтобы применить.", "ok");
          refreshPreview();
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось подключиться.";
          setCpMascot("troubleshoot", "Этот ключ не завёлся. Попробуй другую ссылку или сервер.", "warn");
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = err?.message || "Ошибка проверки VPN.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderMusicBody(body) {
    const ym = config.yandex_music || {};
    const sp = config.spotify || {};
    const ymReady = Boolean(ym.enabled && (ym.oauth_token || "").trim());
    const spKeysOk = Boolean((sp.client_id || "").trim() && (sp.client_secret || "").trim());
    const spOAuthOk = Boolean((sp.refresh_token || "").trim());

    body.innerHTML = `
      <div class="cp-seg" role="tablist" aria-label="Музыкальный сервис">
        <button type="button" role="tab" aria-selected="${musicTab === "yandex"}" data-mtab="yandex">Яндекс Музыка</button>
        <button type="button" role="tab" aria-selected="${musicTab === "spotify"}" data-mtab="spotify">Spotify</button>
      </div>
      <div id="cpMusicPane"></div>
    `;

    $$("[data-mtab]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        musicTab = btn.dataset.mtab;
        renderMusicBody(body);
      });
    });

    const pane = $("#cpMusicPane", body);
    if (!pane) return;

    if (musicTab === "yandex") {
      pane.innerHTML = ymReady ? `
        <div class="wiz-mini-step is-done">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">✓</span>
              <strong>Яндекс Музыка подключена</strong>
            </div>
            <button type="button" class="btn secondary sm" id="cpYmDisconnect">Отключить</button>
          </div>
          <div class="muted small">Аккаунт: <strong>${esc(ym.account_name || "Яндекс")}</strong> · Умная волна и поиск по словам работают прямо через родной плеер колонки без VPN.</div>
        </div>
      ` : `
        <div class="wiz-mini-step">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">1</span>
              <strong>Вход в Яндекс Музыку в 1 клик</strong>
            </div>
          </div>
          <div class="wiz-mini-desc">Сохраняется родной плеер колонки без VPN, а сверху подключается наша умная волна, поиск по словам и Taste DNA.</div>
          <div class="action-row compact">
            <button type="button" class="btn primary sm" id="cpYmAuth">Войти в Яндекс</button>
          </div>
          <div class="notice hidden" id="cpYmStatus" style="margin-top:10px"></div>
        </div>
      `;

      $("#cpYmAuth", pane)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const stEl = $("#cpYmStatus", pane);
        btn.disabled = true;
        stEl.className = "notice info";
        stEl.textContent = "Открываю окно входа Яндекса…";
        stEl.classList.remove("hidden");
        try {
          const auth = await window.zhoraDesktop?.yandexMusicAuth?.();
          if (!auth?.ok) {
            if (auth?.canceled) stEl.classList.add("hidden");
            else {
              stEl.className = "notice err";
              stEl.textContent = auth?.error || "Не удалось открыть вход в Яндекс.";
            }
            btn.disabled = false;
            return;
          }
          stEl.textContent = "Проверяю аккаунт и колонку…";
          const res = await api("POST", "/api/yandex-music/complete-auth", {
            oauth_token: auth.oauth_token,
            session_cookie: auth.session_cookie || "",
          });
          if (res?.ok) {
            const cfgRes = await api("GET", "/api/config");
            if (cfgRes?.ok && cfgRes.config) config = cfgRes.config;
            standaloneNeedsSync = isStandaloneMode() && Boolean((config?.station?.ip || "").trim());
            updateSyncUI();
            updateAllCardHeaders();
            renderSpeakerCard();
            renderMusicBody(body);
            toast(`Яндекс Музыка подключена (${res.account_name || "Яндекс"})`, "ok");
            setCpMascot("party", "Яндекс Музыка подключена! Загрузи настройки в колонку.", "ok");
          } else {
            stEl.className = "notice err";
            stEl.textContent = res?.error || "Не удалось подключить Яндекс Музыку.";
            btn.disabled = false;
          }
        } catch (err) {
          stEl.className = "notice err";
          stEl.textContent = err?.message || "Ошибка входа в Яндекс.";
          btn.disabled = false;
        }
      });

      $("#cpYmDisconnect", pane)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          const res = await api("POST", "/api/yandex-music/disconnect", {});
          if (res?.config) {
            config = res.config;
          } else {
            const cfgRes = await api("GET", "/api/config");
            if (cfgRes?.ok && cfgRes.config) config = cfgRes.config;
          }
          standaloneNeedsSync = isStandaloneMode() && Boolean((config?.station?.ip || "").trim());
          updateSyncUI();
          updateAllCardHeaders();
          renderSpeakerCard();
          renderMusicBody(body);
          toast("Яндекс Музыка отключена", "info");
        } catch (err) {
          toast(err?.message || "Не удалось отключить Яндекс Музыку", "warn");
        } finally {
          btn.disabled = false;
        }
      });
    } else {
      const redirectUri = "http://127.0.0.1:8888/callback";
      const spSoloistOk = Boolean((sp.soloist_key || "").trim() || lastInspectInfo?.soloist_has_key);
      const soloistOnSpeaker = Boolean(lastInspectInfo?.soloist_installed);
      const duckRaw = Number(sp.duck_volume_pct);
      const duckPct = Number.isFinite(duckRaw) ? Math.max(15, Math.min(100, Math.round(duckRaw))) : 50;
      const duckPresets = [
        [30, "Тихо · 30%"],
        [50, "Комфортно · 50%"],
        [65, "Громче · 65%"],
        [100, "Не приглушать · 100%"],
      ];
      pane.innerHTML = `
        <div class="wiz-step-stack">
          <div class="wiz-mini-step ${spSoloistOk ? "is-done" : ""}" id="cpSpStep1">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num" id="cpSpStep1Num">${spSoloistOk ? "✓" : "1"}</span>
                <strong>Плеер на колонке (Soloist)</strong>
              </div>
              <span class="wiz-pill ${spSoloistOk ? "ok" : "amber"}" id="cpSpStep1Badge">${soloistOnSpeaker && spSoloistOk ? "✓ Установлен" : spSoloistOk ? "✓ Ключ указан" : "Нужен для колонки"}</span>
              <button type="button" class="btn-link" id="cpSpSoloistLink">Получить ключ ↗</button>
            </div>
            <div class="wiz-mini-desc" id="cpSpStep1Note">Нужен, чтобы колонка появилась в Spotify Connect.${!soloistOnSpeaker ? " При нажатии «Загрузить в колонку» плеер Soloist установится на колонку автоматически (займёт 1–2 минуты)." : ""}</div>
            ${secretInputHtml({ id: "cpSpSoloist", cfgPath: "spotify.soloist_key", value: sp.soloist_key || "", placeholder: "Вставь Soloist API Key" })}
          </div>

          <div class="wiz-mini-step ${spKeysOk ? "is-done" : ""}">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num">${spKeysOk ? "✓" : "2"}</span>
                <strong>Ключи приложения Spotify</strong>
              </div>
              <button type="button" class="btn secondary sm" id="cpSpDash">Spotify Dashboard ↗</button>
            </div>
            <div class="wiz-mini-desc">
              Создай приложение в Dashboard и добавь Redirect URI:
              <span class="wiz-copy-uri"><code>${esc(redirectUri)}</code> <button type="button" class="btn-link" id="cpCopySpUri">Копировать</button></span>
            </div>
            <div class="field-grid">
              <div class="field">
                <label for="cpSpId">Client ID</label>
                <input type="text" id="cpSpId" data-cfg="spotify.client_id" value="${esc(sp.client_id || "")}" placeholder="Client ID" />
              </div>
              <div class="field">
                <label for="cpSpSec">Client Secret</label>
                ${secretInputHtml({ id: "cpSpSec", cfgPath: "spotify.client_secret", value: sp.client_secret || "", placeholder: "Client Secret" })}
              </div>
            </div>
            <div class="action-row compact" style="margin-top:8px">
              <button type="button" class="btn secondary sm" id="cpTestSp">Проверить и включить Spotify</button>
            </div>
            <div class="notice hidden" id="cpResSp" style="margin-top:8px"></div>
          </div>

          <div class="wiz-mini-step ${spOAuthOk ? "is-done" : ""}">
            <div class="wiz-mini-head">
              <div class="wiz-mini-title-row">
                <span class="wiz-mini-num">${spOAuthOk ? "✓" : "3"}</span>
                <strong>${spOAuthOk ? `Аккаунт Spotify подключён (${esc(sp.account_name || "OK")})` : "Вход в аккаунт для умного подбора"}</strong>
              </div>
              ${spOAuthOk ? `<button type="button" class="btn secondary sm" id="cpSpDisc">Отключить</button>` : ""}
            </div>
            ${!spOAuthOk ? `
              <div class="wiz-mini-desc">Подтянет твои лайки и топ-артистов для Taste DNA.</div>
              <button type="button" class="btn primary sm" id="cpSpOAuth" ${spKeysOk ? "" : "disabled"}>Войти в Spotify</button>
              <div class="notice hidden" id="cpSpOAuthRes" style="margin-top:8px"></div>
            ` : ""}
          </div>

          <div class="cp-range-card">
            <div class="cp-range-head">
              <span class="cp-range-title">Приглушение музыки, когда Жора говорит</span>
              <span class="cp-range-val" id="cpSpDuckVal">${duckPct === 100 ? "100% · не приглушать" : `${duckPct}%`}</span>
            </div>
            <div class="cp-range-desc">До скольких процентов от текущей громкости опускать Spotify на время ответа (и плавно возвращать обратно).</div>
            <input type="range" class="cp-range" id="cpSpDuck" min="15" max="100" step="5" value="${duckPct}" />
            <div class="cp-range-presets">
              ${duckPresets.map(([v, lbl]) => `<button type="button" class="wiz-chip ${duckPct === v ? "active" : ""}" data-duck-preset="${v}">${esc(lbl)}</button>`).join("")}
            </div>
          </div>
        </div>
      `;

      bindAutoInputs(pane);
      bindEyeToggles(pane);
      const duckSlider = $("#cpSpDuck", pane);
      const duckValEl = $("#cpSpDuckVal", pane);
      const updateDuckUi = (val) => {
        if (duckSlider) duckSlider.value = String(val);
        if (duckValEl) duckValEl.textContent = Number(val) === 100 ? "100% · не приглушать" : `${val}%`;
        $$("[data-duck-preset]", pane).forEach((b) => b.classList.toggle("active", Number(b.dataset.duckPreset) === Number(val)));
      };
      duckSlider?.addEventListener("input", () => updateDuckUi(Number(duckSlider.value)));
      duckSlider?.addEventListener("change", async () => {
        const val = Number(duckSlider.value);
        setPath(config, "spotify.duck_volume_pct", val);
        await saveConfig(false, true, true);
      });
      $$("[data-duck-preset]", pane).forEach((btn) => {
        btn.addEventListener("click", async () => {
          const val = Number(btn.dataset.duckPreset);
          updateDuckUi(val);
          setPath(config, "spotify.duck_volume_pct", val);
          await saveConfig(false, true, true);
        });
      });
      $("#cpSpSoloist", pane)?.addEventListener("input", (e) => {
        const ok = Boolean((e.target.value || "").trim() || lastInspectInfo?.soloist_has_key);
        const onSpeaker = Boolean(lastInspectInfo?.soloist_installed);
        $("#cpSpStep1", pane)?.classList.toggle("is-done", ok);
        const num = $("#cpSpStep1Num", pane);
        if (num) num.textContent = ok ? "✓" : "1";
        const badge = $("#cpSpStep1Badge", pane);
        if (badge) {
          badge.className = `wiz-pill ${ok ? "ok" : "amber"}`;
          badge.textContent = onSpeaker && ok ? "✓ Установлен" : ok ? "✓ Ключ указан" : "Нужен для колонки";
        }
      });
      $("#cpSpSoloistLink", pane)?.addEventListener("click", () => openExternal("https://developer.spotify.com/dashboard/soloist"));
      $("#cpSpDash", pane)?.addEventListener("click", () => openExternal("https://developer.spotify.com/dashboard"));
      $("#cpCopySpUri", pane)?.addEventListener("click", () => copyText(redirectUri, "Redirect URI скопирован"));
      $("#cpTestSp", pane)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const resEl = $("#cpResSp", pane);
        if (!(config?.spotify?.client_id || "").trim() || !(config?.spotify?.client_secret || "").trim()) {
          resEl.className = "notice err";
          resEl.textContent = "Сначала заполни Client ID и Client Secret из Spotify Dashboard.";
          resEl.classList.remove("hidden");
          return;
        }
        btn.disabled = true;
        resEl.className = "notice";
        resEl.textContent = "Проверяю Spotify…";
        resEl.classList.remove("hidden");
        try {
          await saveConfig(false, true, true);
          const res = await api("POST", "/api/test/spotify", config.spotify);
          if (res?.ok) {
            setPath(config, "spotify.enabled", true);
            setPath(config, "yandex_music.enabled", false);
            await saveConfig(true, true, true);
            const hasSol = Boolean((config?.spotify?.soloist_key || "").trim() || lastInspectInfo?.soloist_has_key);
            renderMusicBody(body);
            toast(
              hasSol
                ? "Spotify включён! Нажми «Загрузить в колонку»."
                : "Spotify включён! Укажи ключ Soloist в шаге 1 и нажми «Загрузить в колонку».",
              "ok"
            );
          } else {
            resEl.className = "notice err";
            resEl.textContent = res?.error || "Не удалось подключиться к Spotify.";
          }
        } catch (err) {
          resEl.className = "notice err";
          resEl.textContent = err?.message || "Ошибка проверки.";
        } finally {
          btn.disabled = false;
        }
      });

      $("#cpSpOAuth", pane)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const stEl = $("#cpSpOAuthRes", pane);
        btn.disabled = true;
        stEl.className = "notice info";
        stEl.textContent = "Открываю браузер для входа…";
        stEl.classList.remove("hidden");
        try {
          await saveConfig(false, true, true);
          const res = await api("POST", "/api/spotify/oauth/start", {
            client_id: config?.spotify?.client_id || "",
            client_secret: config?.spotify?.client_secret || "",
          });
          if (!res?.ok || !res.auth_url) {
            stEl.className = "notice err";
            stEl.textContent = res?.error || "Не удалось начать вход в Spotify.";
            btn.disabled = false;
            return;
          }
          openExternal(res.auth_url);
          stEl.textContent = "Жду подтверждения в браузере…";
          if (spotifyOAuthPollTimer) clearInterval(spotifyOAuthPollTimer);
          spotifyOAuthPollTimer = setInterval(async () => {
            try {
              const st = await api("GET", "/api/spotify/oauth/status");
              if (st?.state === "done" && st.connected) {
                clearInterval(spotifyOAuthPollTimer);
                spotifyOAuthPollTimer = null;
                const cfgRes = await api("GET", "/api/config");
                if (cfgRes?.ok && cfgRes.config) config = cfgRes.config;
                standaloneNeedsSync = isStandaloneMode() && Boolean((config?.station?.ip || "").trim());
                updateSyncUI();
                updateAllCardHeaders();
                renderMusicBody(body);
                toast("Аккаунт Spotify подключён!", "ok");
              } else if (st?.state === "error") {
                clearInterval(spotifyOAuthPollTimer);
                spotifyOAuthPollTimer = null;
                stEl.className = "notice err";
                stEl.textContent = st.error || "Ошибка входа в Spotify.";
                btn.disabled = false;
              }
            } catch {}
          }, 1500);
        } catch (err) {
          stEl.className = "notice err";
          stEl.textContent = err?.message || "Ошибка запроса.";
          btn.disabled = false;
        }
      });

      $("#cpSpDisc", pane)?.addEventListener("click", async () => {
        await api("POST", "/api/spotify/oauth/disconnect", {});
        const cfgRes = await api("GET", "/api/config");
        if (cfgRes?.ok && cfgRes.config) config = cfgRes.config;
        standaloneNeedsSync = isStandaloneMode() && Boolean((config?.station?.ip || "").trim());
        updateSyncUI();
        updateAllCardHeaders();
        renderMusicBody(body);
        toast("Аккаунт Spotify отключён", "info");
      });
    }
  }

  function renderTelegramBody(body) {
    const tg = config.telegram_bot || {};
    const ready = Boolean(tg.enabled && (tg.bot_token || "").trim() && (tg.chat_id || "").trim());

    if (ready && !tgEditing) {
      body.innerHTML = `
        <div class="wiz-mini-step is-done">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">✓</span>
              <strong>Telegram-бот подключён</strong>
            </div>
            <div class="action-row compact">
              <button type="button" class="btn secondary sm" id="cpTgTest">Отправить тест</button>
              <button type="button" class="btn secondary sm" id="cpTgEdit">Изменить</button>
            </div>
          </div>
          <div class="muted small">Присылает планы дня, ссылки и принимает голосовые прямо на колонке.</div>
          <div class="notice hidden" id="cpResTg" style="margin-top:8px"></div>
        </div>
      `;
      $("#cpTgEdit", body)?.addEventListener("click", () => { tgEditing = true; renderTelegramBody(body); });
      $("#cpTgTest", body)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const resEl = $("#cpResTg", body);
        btn.disabled = true;
        try {
          const res = await api("POST", "/api/test/telegram", { ...config.telegram_bot, send_test: true });
          resEl.className = res?.ok ? "notice ok" : "notice err";
          resEl.textContent = res?.ok ? "Тестовое сообщение отправлено!" : (res?.error || "Ошибка отправки.");
          resEl.classList.remove("hidden");
        } finally {
          btn.disabled = false;
        }
      });
      return;
    }

    body.innerHTML = `
      <div class="wiz-step-stack">
        <div class="wiz-mini-step">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">1</span>
              <strong>Создай бота в @BotFather</strong>
            </div>
            <button type="button" class="btn secondary sm" id="cpOpenBF">Открыть @BotFather ↗</button>
          </div>
          <div class="field">
            <label for="cpTgTok">Токен бота</label>
            ${secretInputHtml({ id: "cpTgTok", cfgPath: "telegram_bot.bot_token", value: tg.bot_token || "", placeholder: "123456:ABC-DEF…" })}
          </div>
        </div>
        <div class="wiz-mini-step">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">2</span>
              <strong>Привяжи свой чат</strong>
            </div>
          </div>
          <div class="wiz-mini-desc">Напиши боту «Привет» в Telegram и нажми кнопку ниже — я найду твой чат автоматически.</div>
          <div class="action-row compact">
            <button type="button" class="btn primary sm" id="cpTgConnect">Подключить и проверить</button>
            ${ready ? `<button type="button" class="btn secondary sm" id="cpTgCancel">Отмена</button>` : ""}
          </div>
          <div class="notice hidden" id="cpResTg" style="margin-top:8px"></div>
        </div>
      </div>
    `;

    bindAutoInputs(body);
    $("#cpOpenBF", body)?.addEventListener("click", () => openExternal("https://t.me/BotFather"));
    $("#cpTgCancel", body)?.addEventListener("click", () => { tgEditing = false; renderTelegramBody(body); });
    $("#cpTgConnect", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#cpResTg", body);
      if (!(config?.telegram_bot?.bot_token || "").trim()) {
        resEl.className = "notice err";
        resEl.textContent = "Сначала вставь токен бота от @BotFather.";
        resEl.classList.remove("hidden");
        $("#cpTgTok", body)?.focus();
        return;
      }
      btn.disabled = true;
      resEl.className = "notice info";
      resEl.textContent = "Ищу твой чат и отправляю тест…";
      resEl.classList.remove("hidden");
      try {
        await saveConfig(false, true, true);
        const res = await api("POST", "/api/test/telegram", { ...config.telegram_bot, send_test_if_found: true });
        if (res?.ok && res.chat_id) {
          setPath(config, "telegram_bot.chat_id", String(res.chat_id));
          setPath(config, "telegram_bot.enabled", true);
          tgEditing = false;
          await saveConfig(true, true, true);
          renderTelegramBody(body);
          toast("Telegram-бот подключён!", "ok");
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || res?.hint || "Сначала напиши боту любое сообщение в Telegram.";
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = err?.message || "Ошибка подключения.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  function formatRemHuman(isoStr, tz) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return isoStr;
    try {
      const optsDate = { day: "numeric", month: "short", timeZone: tz || undefined };
      const optsTime = { hour: "2-digit", minute: "2-digit", timeZone: tz || undefined };
      const now = new Date();
      const dayKey = (dt) => new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: tz || undefined }).format(dt);
      const tKey = dayKey(d);
      const todayKey = dayKey(now);
      const tomorrowKey = dayKey(new Date(now.getTime() + 86400000));
      const hm = new Intl.DateTimeFormat("ru-RU", optsTime).format(d);
      if (tKey === todayKey) return `сегодня в ${hm}`;
      if (tKey === tomorrowKey) return `завтра в ${hm}`;
      return `${new Intl.DateTimeFormat("ru-RU", optsDate).format(d)} в ${hm}`;
    } catch {
      return d.toLocaleString("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    }
  }

  function defaultFutureInput(tz) {
    const d = new Date(Date.now() + 2 * 3600000);
    d.setMinutes(0, 0, 0);
    try {
      const parts = new Intl.DateTimeFormat("en-CA", {
        year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hour12: false,
        timeZone: tz || undefined,
      }).formatToParts(d);
      const get = (t) => (parts.find((p) => p.type === t) || {}).value || "00";
      const hh = get("hour") === "24" ? "00" : get("hour");
      return `${get("year")}-${get("month")}-${get("day")}T${hh}:${get("minute")}`;
    } catch {
      return "";
    }
  }

  function formatAlarmRepeatRu(days) {
    const arr = Array.isArray(days) ? days.map(Number).filter((d) => d >= 1 && d <= 7).sort((a, b) => a - b) : [];
    if (!arr.length) return "один раз";
    if (arr.length === 7) return "каждый день";
    if (arr.length === 5 && arr.join(",") === "1,2,3,4,5") return "по будням";
    if (arr.length === 2 && arr.join(",") === "6,7") return "по выходным";
    const names = ["", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
    return arr.map((d) => names[d]).join(", ");
  }

  function newAlarmDraft(it = null) {
    if (it) {
      return {
        id: it.id,
        time: it.time || "08:00",
        date: it.date || "",
        repeat_days: Array.isArray(it.repeat_days) ? it.repeat_days.map(Number).filter((d) => d >= 1 && d <= 7) : [],
        label: it.label || "",
        sound_type: it.sound_type || "default",
        music_query: it.music_query || "",
        music_kind: it.music_kind || "auto",
        enabled: it.enabled !== false,
      };
    }
    return {
      id: null,
      time: "08:00",
      date: "",
      repeat_days: [1, 2, 3, 4, 5],
      label: "",
      sound_type: "default",
      music_query: "",
      music_kind: "auto",
      enabled: true,
    };
  }

  function formatAlarmSoundTag(it, almCfg) {
    const st = it.sound_type || "default";
    const effType = st === "chime" ? "chime" : (st === "default" && (almCfg.default_sound_type || "music") === "chime") ? "chime" : "music";
    if (effType === "chime") return "🔔 Мелодия колонки";
    const q = (it.music_query || almCfg.default_music_query || "").trim();
    return q ? `🎵 ${q}` : "🎵 Бодрый микс";
  }

  async function loadAlarmsFromApi(body) {
    alarmsLoading = true;
    renderAlarmsBody(body, true);
    try {
      const res = await api("GET", "/api/alarms");
      if (res?.ok) {
        alarmsCache = Array.isArray(res.alarms) ? res.alarms : [];
        alarmRinging = res.ringing && res.ringing.ringing ? res.ringing : null;
        alarmsOffline = false;
        alarmsError = "";
      } else {
        alarmsOffline = Boolean(res?.offline);
        alarmsError = res?.error || "Не удалось загрузить будильники.";
        if (!Array.isArray(alarmsCache)) alarmsCache = null;
      }
    } catch {
      alarmsOffline = true;
      alarmsError = "Не удалось связаться с приложением.";
    } finally {
      alarmsLoading = false;
      updateAllCardHeaders();
      if (activeCardId === "alarms") {
        const curBody = $("#cpBody-alarms");
        if (curBody) renderAlarmsBody(curBody, true);
      }
    }
  }

  function renderAlarmFormHtml(draft) {
    const dayLabels = [[1, "Пн"], [2, "Вт"], [3, "Ср"], [4, "Чт"], [5, "Пт"], [6, "Сб"], [7, "Вс"]];
    const days = Array.isArray(draft.repeat_days) ? draft.repeat_days : [];
    const sortedKey = days.slice().sort((a, b) => a - b).join(",");
    const isOneShot = days.length === 0;
    const isWeekdays = sortedKey === "1,2,3,4,5";
    const isWeekends = sortedKey === "6,7";
    const isDaily = sortedKey === "1,2,3,4,5,6,7";
    const showMusic = draft.sound_type === "music";

    return `
      <div class="rem-form alarm-form" style="margin-bottom:12px">
        <div class="alarm-form-top">
          <input type="time" id="cpAlarmTime" class="alarm-time-input" value="${esc(draft.time || "08:00")}" />
          <input type="text" id="cpAlarmLabel" value="${esc(draft.label || "")}" placeholder="Название (например: На работу)" autocomplete="off" />
        </div>
        <div class="alarm-presets">
          <button type="button" class="wiz-chip ${isOneShot ? "active" : ""}" data-alm-preset="once">Один раз</button>
          <button type="button" class="wiz-chip ${isWeekdays ? "active" : ""}" data-alm-preset="weekdays">Будни</button>
          <button type="button" class="wiz-chip ${isWeekends ? "active" : ""}" data-alm-preset="weekends">Выходные</button>
          <button type="button" class="wiz-chip ${isDaily ? "active" : ""}" data-alm-preset="daily">Каждый день</button>
        </div>
        <div class="alarm-days">
          ${dayLabels.map(([d, lbl]) => `<button type="button" class="alarm-day-chip ${days.includes(d) ? "active" : ""}" data-alm-day="${d}">${esc(lbl)}</button>`).join("")}
        </div>
        ${isOneShot ? `
          <div class="field" style="margin:2px 0">
            <label>Дата (оставь пустым — ближайшее срабатывание)</label>
            <input type="date" id="cpAlarmDate" value="${esc(draft.date || "")}" />
          </div>
        ` : ""}
        <div class="rem-form-row">
          <select id="cpAlarmSoundType">
            <option value="default" ${draft.sound_type === "default" ? "selected" : ""}>Звук: по умолчанию</option>
            <option value="music" ${draft.sound_type === "music" ? "selected" : ""}>Звук: своя музыка</option>
            <option value="chime" ${draft.sound_type === "chime" ? "selected" : ""}>Звук: мелодия колонки</option>
          </select>
          ${showMusic ? `
            <select id="cpAlarmMusicKind">
              <option value="auto" ${draft.music_kind === "auto" ? "selected" : ""}>Авто</option>
              <option value="track" ${draft.music_kind === "track" ? "selected" : ""}>Трек</option>
              <option value="artist" ${draft.music_kind === "artist" ? "selected" : ""}>Исполнитель</option>
              <option value="playlist" ${draft.music_kind === "playlist" ? "selected" : ""}>Плейлист</option>
              <option value="mix" ${draft.music_kind === "mix" ? "selected" : ""}>Умный микс</option>
            </select>
          ` : `<div></div>`}
        </div>
        ${showMusic ? `
          <input type="text" id="cpAlarmMusicQuery" value="${esc(draft.music_query || "")}" placeholder="Песня, артист или настроение (например: Ассаи или бодрый инди)" autocomplete="off" />
        ` : ""}
        <div class="action-row compact">
          <button type="button" class="btn primary sm" id="cpAlarmSave">${draft.id ? "Сохранить" : "Добавить"}</button>
          <button type="button" class="btn secondary sm" id="cpAlarmCancel">Отмена</button>
        </div>
      </div>`;
  }

  function renderAlarmsBody(body, skipAutoFetch = false) {
    const almCfg = config.alarms || {};
    const almEngine = almCfg.engine === "alice" ? "alice" : "zhora";
    const defSound = almCfg.default_sound_type === "chime" ? "chime" : "music";
    const defFade = Number.isFinite(Number(almCfg.fade_in_seconds)) ? Number(almCfg.fade_in_seconds) : 25;
    const defSnooze = Number.isFinite(Number(almCfg.snooze_minutes)) ? Number(almCfg.snooze_minutes) : 10;
    const tgNotify = almCfg.notify_telegram !== false;
    const spActive = Boolean(config?.spotify?.enabled);
    const ymActive = Boolean(config?.yandex_music?.enabled && (config?.yandex_music?.oauth_token || "").trim());
    const musicSoundLabel = ymActive ? "Яндекс Музыка" : spActive ? "Музыка из Spotify" : "Музыка";

    const engineSegHtml = `
      <div class="cp-seg" role="tablist" aria-label="Кто будит">
        <button type="button" role="tab" aria-selected="${almEngine === "zhora"}" data-alm-engine="zhora">Будильник Жоры</button>
        <button type="button" role="tab" aria-selected="${almEngine === "alice"}" data-alm-engine="alice">Встроенный Алисы</button>
      </div>`;

    const ringingBanner = alarmRinging ? `
      <div class="alarm-ringing-banner">
        <div>
          <div class="alarm-ringing-title">🔔 Сейчас звонит будильник${alarmRinging.alarm?.time ? ` — ${esc(alarmRinging.alarm.time)}` : ""}</div>
          <div class="muted small">${esc(alarmRinging.track_title || alarmRinging.alarm?.label || "Нажми «Выключить» или «Отложить»")}</div>
        </div>
        <div class="action-row compact">
          <button type="button" class="btn primary sm" id="cpAlarmStopNow">Выключить</button>
          <button type="button" class="btn secondary sm" id="cpAlarmSnoozeNow">Отложить (${esc(String(defSnooze))} мин)</button>
        </div>
      </div>` : "";

    const bindEngineHandlers = () => {
      $$("[data-alm-engine]", body).forEach((btn) => {
        btn.addEventListener("click", async () => {
          const next = btn.dataset.almEngine === "alice" ? "alice" : "zhora";
          if (next === almEngine) return;
          setPath(config, "alarms.engine", next);
          await saveConfig(true, true, true);
          updateAllCardHeaders();
          if (next === "zhora" && !Array.isArray(alarmsCache)) {
            loadAlarmsFromApi(body);
          } else {
            renderAlarmsBody(body, true);
          }
          toast(
            next === "alice"
              ? "Переключил на Алису — нажми «Загрузить в колонку»"
              : "Переключил на Жору — нажми «Загрузить в колонку»",
            "ok"
          );
        });
      });
    };

    const bindRingingHandlers = () => {
      $("#cpAlarmStopNow", body)?.addEventListener("click", async () => {
        const res = await api("POST", "/api/alarms/control", { action: "stop" });
        if (res?.ok) {
          alarmRinging = null;
          toast("Будильник выключен", "ok");
          updateAllCardHeaders();
          renderAlarmsBody(body, true);
        } else {
          toast(res?.summary || res?.error || "Не удалось выключить", "warn");
        }
      });
      $("#cpAlarmSnoozeNow", body)?.addEventListener("click", async () => {
        const res = await api("POST", "/api/alarms/control", { action: "snooze", minutes: defSnooze });
        if (res?.ok) {
          alarmRinging = null;
          toast(res.summary || `Отложил на ${defSnooze} мин`, "ok");
          loadAlarmsFromApi(body);
        } else {
          toast(res?.summary || res?.error || "Не удалось отложить", "warn");
        }
      });
    };

    if (almEngine === "alice") {
      body.innerHTML = `
        ${ringingBanner}
        <div class="alarm-top-bar">
          ${engineSegHtml}
        </div>
        <div class="notice info">
          Фразы со словами <em>«будильник»</em>, <em>«разбуди»</em> и <em>«побудка»</em> уходят напрямую во встроенный будильник Алисы. Он выключается тапом по кнопке на корпусе колонки, но музыка в нём работает только с подпиской Яндекс Плюс. Твои сохранённые будильники Жоры не удаляются — при возврате они снова включатся. После переключения нажми <strong>«Загрузить в колонку»</strong>.
        </div>
      `;
      bindEngineHandlers();
      bindRingingHandlers();
      return;
    }

    const listHtml = (() => {
      if (alarmsLoading && !Array.isArray(alarmsCache)) {
        return `<div class="alarm-empty"><p class="muted small" style="margin:0">Загружаю будильники с колонки…</p></div>`;
      }
      if (alarmsOffline && !Array.isArray(alarmsCache)) {
        return `<div class="notice warn">${esc(alarmsError || "Колонка сейчас не в сети.")}</div>`;
      }
      if (!Array.isArray(alarmsCache) || alarmsCache.length === 0) {
        return `<div class="alarm-empty"><p class="muted small" style="margin:0">Будильников пока нет. Скажи <em>«Жора, разбуди завтра в 8:00 под Ассаи»</em> или нажми <strong>«+ Новый будильник»</strong> выше. Список также доступен в Telegram: <code>/alarms</code>.</p></div>`;
      }
      return `
        <div class="rem-list">
          ${alarmsCache.map((it) => {
            if (alarmEditingId === it.id && alarmFormDraft) {
              return renderAlarmFormHtml(alarmFormDraft);
            }
            const repTxt = formatAlarmRepeatRu(it.repeat_days);
            const metaParts = [repTxt];
            if (!it.repeat_days?.length && it.date) metaParts.push(it.date);
            if (it.label) metaParts.push(it.label);
            if (it.snooze_until_local) metaParts.push(`отложен до ${it.snooze_until_local}`);
            const soundTag = formatAlarmSoundTag(it, almCfg);
            return `
              <div class="rem-row alarm-row ${it.enabled === false ? "is-off" : ""}">
                <div class="alarm-time">${esc(it.time || "00:00")}</div>
                <div class="rem-copy">
                  <div class="rem-meta">${esc(metaParts.join(" · "))}</div>
                  <div class="alarm-sound-tag">${esc(soundTag)}</div>
                </div>
                <div class="rem-actions">
                  <input type="checkbox" class="toggle" data-alm-toggle="${esc(it.id)}" ${it.enabled !== false ? "checked" : ""} aria-label="Включить будильник" />
                  <button type="button" class="btn secondary sm" data-alm-edit="${esc(it.id)}">Изменить</button>
                  <button type="button" class="btn-link" data-alm-del="${esc(it.id)}" aria-label="Удалить">×</button>
                </div>
              </div>`;
          }).join("")}
        </div>`;
    })();

    body.innerHTML = `
      ${ringingBanner}
      <div class="alarm-top-bar">
        ${engineSegHtml}
        <div class="action-row compact">
          <button type="button" class="btn primary sm" id="cpAlarmToggleAdd">${alarmAddOpen ? "Скрыть форму" : "+ Новый будильник"}</button>
          <button type="button" class="btn secondary sm" id="cpAlarmRefresh" ${alarmsLoading ? "disabled" : ""}>${ICONS.refresh} Обновить</button>
        </div>
      </div>

      ${alarmsOffline && Array.isArray(alarmsCache) ? `<div class="notice warn" style="margin-bottom:10px">${esc(alarmsError || "Колонка сейчас не в сети.")}</div>` : ""}

      ${alarmAddOpen && !alarmEditingId && alarmFormDraft ? renderAlarmFormHtml(alarmFormDraft) : ""}

      ${listHtml}

      <div class="alarm-prefs-card">
        <div class="alarm-prefs-title">Настройки по умолчанию</div>

        <div class="field" style="margin:0">
          <label>Звук пробуждения</label>
          <div class="cp-seg" role="tablist" aria-label="Звук пробуждения">
            <button type="button" role="tab" aria-selected="${defSound === "music"}" data-alm-def-sound="music">${esc(musicSoundLabel)}</button>
            <button type="button" role="tab" aria-selected="${defSound === "chime"}" data-alm-def-sound="chime">Мелодия колонки</button>
          </div>
          ${defSound === "music" ? `
            <input type="text" data-cfg="alarms.default_music_query" value="${esc(almCfg.default_music_query || "")}" placeholder="По умолчанию: бодрый микс (или укажи трек / артиста)" style="margin-top:8px" />
            <p class="muted small" style="margin-top:4px;margin-bottom:0">Без Wi-Fi или VPN автоматически включится встроенная мелодия.</p>
          ` : ""}
        </div>

        <div class="alarm-prefs-grid">
          <div class="field" style="margin:0">
            <label>Плавное нарастание</label>
            <div class="cal-leads-wrap">
              ${[[0, "Выкл"], [15, "15 с"], [25, "25 с"], [45, "45 с"]].map(([s, lbl]) => `<button type="button" class="wiz-chip ${defFade === s ? "active" : ""}" data-alm-def-fade="${s}">${esc(lbl)}</button>`).join("")}
            </div>
          </div>
          <div class="field" style="margin:0">
            <label>Отложить на</label>
            <div class="cal-leads-wrap">
              ${[[5, "5 мин"], [10, "10 мин"], [15, "15 мин"]].map(([m, lbl]) => `<button type="button" class="wiz-chip ${defSnooze === m ? "active" : ""}" data-alm-def-snooze="${m}">${esc(lbl)}</button>`).join("")}
            </div>
          </div>
        </div>

        <div class="alarm-prefs-divider"></div>

        <label class="switch-row" style="padding:0;border:none;background:none">
          <div>
            <div class="switch-title">Уведомлять в Telegram с кнопками</div>
            <div class="switch-desc">При срабатывании пришлю сообщение с кнопками «Выключить» и «Отложить».</div>
          </div>
          <input type="checkbox" class="toggle" data-cfg="alarms.notify_telegram" ${tgNotify ? "checked" : ""} />
        </label>
      </div>
    `;

    bindAutoInputs(body);
    bindEngineHandlers();
    bindRingingHandlers();

    const syncDraftInputs = () => {
      if (!alarmFormDraft) return;
      const tEl = $("#cpAlarmTime", body);
      const lEl = $("#cpAlarmLabel", body);
      const dEl = $("#cpAlarmDate", body);
      const stEl = $("#cpAlarmSoundType", body);
      const mkEl = $("#cpAlarmMusicKind", body);
      const mqEl = $("#cpAlarmMusicQuery", body);
      if (tEl) alarmFormDraft.time = tEl.value || alarmFormDraft.time;
      if (lEl) alarmFormDraft.label = lEl.value;
      if (dEl) alarmFormDraft.date = dEl.value;
      if (stEl) alarmFormDraft.sound_type = stEl.value;
      if (mkEl) alarmFormDraft.music_kind = mkEl.value;
      if (mqEl) alarmFormDraft.music_query = mqEl.value;
    };

    $$("[data-alm-def-sound]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "alarms.default_sound_type", btn.dataset.almDefSound);
        await saveConfig(true, true, true);
        renderAlarmsBody(body, true);
        toast("Настройка звука сохранена", "ok");
      });
    });
    $$("[data-alm-def-fade]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "alarms.fade_in_seconds", Number(btn.dataset.almDefFade));
        await saveConfig(true, true, true);
        renderAlarmsBody(body, true);
      });
    });
    $$("[data-alm-def-snooze]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "alarms.snooze_minutes", Number(btn.dataset.almDefSnooze));
        await saveConfig(true, true, true);
        renderAlarmsBody(body, true);
      });
    });

    $("#cpAlarmRefresh", body)?.addEventListener("click", () => loadAlarmsFromApi(body));
    $("#cpAlarmToggleAdd", body)?.addEventListener("click", () => {
      alarmAddOpen = !alarmAddOpen;
      alarmEditingId = null;
      alarmFormDraft = alarmAddOpen ? newAlarmDraft() : null;
      renderAlarmsBody(body, true);
    });
    $("#cpAlarmCancel", body)?.addEventListener("click", () => {
      alarmAddOpen = false;
      alarmEditingId = null;
      alarmFormDraft = null;
      renderAlarmsBody(body, true);
    });

    $$("[data-alm-preset]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        syncDraftInputs();
        const p = btn.dataset.almPreset;
        if (p === "once") alarmFormDraft.repeat_days = [];
        else if (p === "weekdays") alarmFormDraft.repeat_days = [1, 2, 3, 4, 5];
        else if (p === "weekends") alarmFormDraft.repeat_days = [6, 7];
        else if (p === "daily") alarmFormDraft.repeat_days = [1, 2, 3, 4, 5, 6, 7];
        renderAlarmsBody(body, true);
      });
    });
    $$("[data-alm-day]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        syncDraftInputs();
        const d = Number(btn.dataset.almDay);
        const cur = new Set(alarmFormDraft.repeat_days || []);
        if (cur.has(d)) cur.delete(d);
        else cur.add(d);
        alarmFormDraft.repeat_days = Array.from(cur).sort((a, b) => a - b);
        renderAlarmsBody(body, true);
      });
    });
    $("#cpAlarmSoundType", body)?.addEventListener("change", () => {
      syncDraftInputs();
      renderAlarmsBody(body, true);
    });

    $("#cpAlarmSave", body)?.addEventListener("click", async () => {
      syncDraftInputs();
      if (!alarmFormDraft?.time) {
        toast("Укажи время будильника", "warn");
        return;
      }
      const payload = { ...alarmFormDraft };
      const isEdit = Boolean(payload.id);
      const res = await api(isEdit ? "PUT" : "POST", "/api/alarms", payload);
      if (!res?.ok) {
        toast(res?.error || "Не удалось сохранить будильник", "warn");
        return;
      }
      alarmsCache = Array.isArray(res.alarms) ? res.alarms : [];
      alarmsOffline = false;
      alarmAddOpen = false;
      alarmEditingId = null;
      alarmFormDraft = null;
      updateAllCardHeaders();
      renderAlarmsBody(body, true);
      toast(isEdit ? "Будильник обновлён" : "Будильник добавлен", "ok");
    });

    $$("[data-alm-toggle]", body).forEach((chk) => {
      chk.addEventListener("change", async () => {
        const id = chk.dataset.almToggle;
        const res = await api("PUT", "/api/alarms", { id, enabled: chk.checked });
        if (!res?.ok) {
          chk.checked = !chk.checked;
          toast(res?.error || "Не удалось переключить будильник", "warn");
          return;
        }
        alarmsCache = Array.isArray(res.alarms) ? res.alarms : [];
        updateAllCardHeaders();
        renderAlarmsBody(body, true);
      });
    });
    $$("[data-alm-edit]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        const it = (alarmsCache || []).find((x) => x.id === btn.dataset.almEdit);
        if (!it) return;
        alarmEditingId = it.id;
        alarmAddOpen = false;
        alarmFormDraft = newAlarmDraft(it);
        renderAlarmsBody(body, true);
      });
    });
    $$("[data-alm-del]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.almDel;
        const res = await api("DELETE", "/api/alarms", { id });
        if (!res?.ok) {
          toast(res?.error || "Не удалось удалить будильник", "warn");
          return;
        }
        alarmsCache = Array.isArray(res.alarms) ? res.alarms : [];
        updateAllCardHeaders();
        renderAlarmsBody(body, true);
        toast("Будильник удалён", "info");
      });
    });

    if (!skipAutoFetch && !alarmsLoading) {
      loadAlarmsFromApi(body);
    }
  }

  async function loadRemindersFromApi(body) {
    remindersLoading = true;
    renderRemindersBody(body, true);
    try {
      const res = await api("GET", "/api/reminders");
      if (res?.ok) {
        remindersCache = Array.isArray(res.reminders) ? res.reminders : [];
        remindersOffline = false;
        remindersError = "";
      } else {
        remindersOffline = Boolean(res?.offline);
        remindersError = res?.error || "Не удалось загрузить напоминания.";
        if (!Array.isArray(remindersCache)) remindersCache = null;
      }
    } catch {
      remindersOffline = true;
      remindersError = "Не удалось связаться с приложением.";
    } finally {
      remindersLoading = false;
      updateAllCardHeaders();
      if (activeCardId === "reminders") {
        const curBody = $("#cpBody-reminders");
        if (curBody) renderRemindersBody(curBody, true);
      }
    }
  }

  function renderRemindersBody(body, skipAutoFetch = false) {
    const remCfg = config.reminders || {};
    const defLead = Number.isFinite(Number(remCfg.default_lead_minutes)) ? Number(remCfg.default_lead_minutes) : 30;
    const speakOn = remCfg.speak_reminders !== false;
    const tz = config?.assistant?.timezone || "Europe/Moscow";
    const leadPresets = [
      [0, "Вовремя"],
      [10, "за 10 мин"],
      [15, "за 15 мин"],
      [30, "за 30 мин"],
      [60, "за 1 час"],
    ];

    const listHtml = (() => {
      if (remindersLoading && !Array.isArray(remindersCache)) {
        return `<p class="muted small">Загружаю напоминания с колонки…</p>`;
      }
      if (remindersOffline && !Array.isArray(remindersCache)) {
        return `<div class="notice warn">${esc(remindersError || "Колонка сейчас не в сети.")}</div>`;
      }
      if (!Array.isArray(remindersCache) || remindersCache.length === 0) {
        return `<p class="muted small">Активных напоминаний пока нет. Можно добавить здесь, голосом на колонке или в Telegram-боте (<code>/reminders</code>).</p>`;
      }
      return `
        <div class="rem-list">
          ${remindersCache.map((it) => {
            if (remEditingId === it.id) {
              return `
                <div class="rem-form">
                  <input type="text" id="cpRemEditText" value="${esc(it.text || "")}" placeholder="Что напомнить?" />
                  <div class="rem-form-row">
                    <input type="datetime-local" id="cpRemEditAt" value="${esc(it.event_at_input || "")}" />
                    <select id="cpRemEditLead">
                      ${leadPresets.map(([v, lbl]) => `<option value="${v}" ${Number(it.lead_minutes || 0) === v ? "selected" : ""}>${esc(lbl)}</option>`).join("")}
                    </select>
                  </div>
                  <div class="action-row compact">
                    <button type="button" class="btn primary sm" id="cpRemEditSave">Сохранить</button>
                    <button type="button" class="btn secondary sm" id="cpRemEditCancel">Отмена</button>
                  </div>
                </div>`;
            }
            const evTxt = it.event_at ? formatRemHuman(it.event_at, tz) : "";
            const remTxt = formatRemHuman(it.remind_at, tz);
            const meta = it.lead_minutes > 0 && evTxt
              ? `Начало: ${evTxt} · напомню ${remTxt} (за ${it.lead_minutes} мин)`
              : `Напомню: ${remTxt}`;
            return `
              <div class="rem-row">
                <div class="rem-copy">
                  <div class="rem-title">${esc(it.text || "")}</div>
                  <div class="rem-meta">${esc(meta)}</div>
                </div>
                <div class="rem-actions">
                  <button type="button" class="btn secondary sm" data-rem-edit="${esc(it.id)}">Изменить</button>
                  <button type="button" class="btn-link" data-rem-del="${esc(it.id)}" aria-label="Удалить">×</button>
                </div>
              </div>`;
          }).join("")}
        </div>`;
    })();

    body.innerHTML = `
      ${remindersOffline && Array.isArray(remindersCache) ? `<div class="notice warn" style="margin-bottom:10px">${esc(remindersError || "Колонка сейчас не в сети.")}</div>` : ""}

      <div class="field">
        <label>Для событий с началом напоминать по умолчанию</label>
        <div class="cal-leads-wrap">
          ${leadPresets.map(([m, lbl]) => `<button type="button" class="wiz-chip ${defLead === m ? "active" : ""}" data-rem-def-lead="${m}">${esc(lbl)}</button>`).join("")}
        </div>
        <p class="muted small" style="margin-top:6px">Для «через 15 минут» и «ровно в 16:00» напоминание сработает точно в указанное время.</p>
      </div>

      <label class="switch-row">
        <div>
          <div class="switch-title">Озвучивать голосом на колонке</div>
          <div class="switch-desc">Уведомление также придёт в Telegram-бот, если он подключён.</div>
        </div>
        <input type="checkbox" class="toggle" data-cfg="reminders.speak_reminders" ${speakOn ? "checked" : ""} />
      </label>

      <div class="action-row compact" style="margin:10px 0">
        <button type="button" class="btn primary sm" id="cpRemToggleAdd">${remAddOpen ? "Скрыть форму" : "+ Новое напоминание"}</button>
        <button type="button" class="btn secondary sm" id="cpRemRefresh" ${remindersLoading ? "disabled" : ""}>${ICONS.refresh} Обновить</button>
      </div>

      ${remAddOpen ? `
        <div class="rem-form" style="margin-bottom:12px">
          <input type="text" id="cpRemNewText" placeholder="Например: ехать на каток" autocomplete="off" />
          <div class="rem-form-row">
            <input type="datetime-local" id="cpRemNewAt" value="${esc(defaultFutureInput(tz))}" />
            <select id="cpRemNewLead">
              ${leadPresets.map(([v, lbl]) => `<option value="${v}" ${defLead === v ? "selected" : ""}>${esc(lbl)}</option>`).join("")}
            </select>
          </div>
          <div class="action-row compact">
            <button type="button" class="btn primary sm" id="cpRemNewSave">Добавить</button>
            <button type="button" class="btn secondary sm" id="cpRemNewCancel">Отмена</button>
          </div>
        </div>
      ` : ""}

      ${listHtml}
    `;

    bindAutoInputs(body);

    $$("[data-rem-def-lead]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        setPath(config, "reminders.default_lead_minutes", Number(btn.dataset.remDefLead));
        await saveConfig(true, true, true);
        renderRemindersBody(body, true);
        toast("Отступ по умолчанию сохранён", "ok");
      });
    });

    $("#cpRemRefresh", body)?.addEventListener("click", () => loadRemindersFromApi(body));
    $("#cpRemToggleAdd", body)?.addEventListener("click", () => {
      remAddOpen = !remAddOpen;
      remEditingId = null;
      renderRemindersBody(body, true);
    });
    $("#cpRemNewCancel", body)?.addEventListener("click", () => {
      remAddOpen = false;
      renderRemindersBody(body, true);
    });
    $("#cpRemNewSave", body)?.addEventListener("click", async () => {
      const text = ($("#cpRemNewText", body)?.value || "").trim();
      const event_at = ($("#cpRemNewAt", body)?.value || "").trim();
      const lead_minutes = Number($("#cpRemNewLead", body)?.value ?? defLead);
      if (!text || !event_at) {
        toast("Укажи текст, дату и время", "warn");
        return;
      }
      const res = await api("POST", "/api/reminders", { text, event_at, lead_minutes });
      if (!res?.ok) {
        toast(res?.error || "Не удалось сохранить напоминание", "warn");
        return;
      }
      remindersCache = Array.isArray(res.reminders) ? res.reminders : [];
      remindersOffline = false;
      remAddOpen = false;
      updateAllCardHeaders();
      renderRemindersBody(body, true);
      toast("Напоминание сохранено", "ok");
    });

    $$("[data-rem-edit]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        remEditingId = btn.dataset.remEdit;
        remAddOpen = false;
        renderRemindersBody(body, true);
      });
    });
    $("#cpRemEditCancel", body)?.addEventListener("click", () => {
      remEditingId = null;
      renderRemindersBody(body, true);
    });
    $("#cpRemEditSave", body)?.addEventListener("click", async () => {
      const id = remEditingId;
      const text = ($("#cpRemEditText", body)?.value || "").trim();
      const event_at = ($("#cpRemEditAt", body)?.value || "").trim();
      const lead_minutes = Number($("#cpRemEditLead", body)?.value ?? defLead);
      if (!text || !event_at) {
        toast("Укажи текст, дату и время", "warn");
        return;
      }
      const res = await api("PUT", "/api/reminders", { id, text, event_at, lead_minutes });
      if (!res?.ok) {
        toast(res?.error || "Не удалось обновить напоминание", "warn");
        return;
      }
      remindersCache = Array.isArray(res.reminders) ? res.reminders : [];
      remEditingId = null;
      updateAllCardHeaders();
      renderRemindersBody(body, true);
      toast("Напоминание обновлено", "ok");
    });
    $$("[data-rem-del]", body).forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.remDel;
        const res = await api("DELETE", "/api/reminders", { id });
        if (!res?.ok) {
          toast(res?.error || "Не удалось удалить напоминание", "warn");
          return;
        }
        remindersCache = Array.isArray(res.reminders) ? res.reminders : [];
        updateAllCardHeaders();
        renderRemindersBody(body, true);
        toast("Напоминание удалено", "info");
      });
    });

    if (!skipAutoFetch && !remindersLoading) {
      loadRemindersFromApi(body);
    }
  }

  function renderCalendarBody(body) {
    const cal = config.calendar || {};
    const feeds = getCalFeeds();
    const leads = Array.isArray(cal.remind_leads) && cal.remind_leads.length ? cal.remind_leads : [10, 2];
    const presetLeads = [60, 30, 15, 10, 5, 2];
    const prov = CAL_PROVIDERS[calProvider] || CAL_PROVIDERS.google;

    body.innerHTML = `
      <label class="switch-row">
        <div>
          <div class="switch-title">Включить календарь</div>
          <div class="switch-desc">Расписание встреч и голосовые напоминания.</div>
        </div>
        <input type="checkbox" class="toggle" data-cfg="calendar.enabled" ${cal.enabled ? "checked" : ""} />
      </label>

      ${feeds.length ? `
        <div class="cal-feed-list">
          ${feeds.map((f, i) => `
            <div class="cal-feed-row">
              <span class="wiz-pill amber">${esc(f.name)}</span>
              <span class="cal-feed-url">${esc(maskCalUrl(f.url))}</span>
              <button type="button" class="btn-link" data-cal-del="${i}" aria-label="Удалить">×</button>
            </div>`).join("")}
        </div>
      ` : ""}

      <div class="action-row compact">
        <button type="button" class="btn secondary sm" id="cpCalToggleAdd">${calAddOpen ? "Скрыть форму" : "+ Добавить календарь"}</button>
        ${feeds.length ? `<button type="button" class="btn secondary sm" id="cpCalCheckAll">Проверить все</button>` : ""}
      </div>

      ${(calAddOpen || !feeds.length) ? `
        <div class="wiz-mini-step">
          <div class="wiz-city-chips" style="margin:0 0 10px">
            ${Object.entries(CAL_PROVIDERS).map(([k, v]) => `<button type="button" class="wiz-chip ${k === calProvider ? "active" : ""}" data-cal-prov="${k}">${esc(v.label)}</button>`).join("")}
          </div>
          <p class="muted small" style="margin-bottom:10px">${esc(prov.hint)}</p>
          <div class="action-row compact" style="margin-bottom:10px">
            <button type="button" class="btn secondary sm" id="cpCalOpenProv">${esc(prov.btn)}</button>
            <button type="button" class="btn secondary sm" id="cpCalPaste">Вставить из буфера</button>
          </div>
          <div class="input-row">
            <input type="text" id="cpCalNewUrl" placeholder="https://…/basic.ics" autocomplete="off" />
            <button type="button" class="btn primary sm" id="cpCalAddBtn">Добавить</button>
          </div>
        </div>
      ` : ""}

      <div class="notice hidden" id="cpResCal"></div>

      <div class="field">
        <label>Напоминать до встречи за</label>
        <div class="cal-leads-wrap">
          ${presetLeads.map((m) => `<button type="button" class="wiz-chip ${leads.includes(m) ? "active" : ""}" data-cal-lead="${m}">${m} мин</button>`).join("")}
        </div>
      </div>

      <label class="switch-row">
        <div>
          <div class="switch-title">Озвучивать напоминания</div>
          <div class="switch-desc">Тихие часы: не бужу с ${esc(cal.quiet_start || "22:00")} до ${esc(cal.quiet_end || "08:30")}.</div>
        </div>
        <input type="checkbox" class="toggle" data-cfg="calendar.speak_reminders" ${cal.speak_reminders !== false ? "checked" : ""} />
      </label>
    `;

    bindAutoInputs(body);
    $("#cpCalToggleAdd", body)?.addEventListener("click", () => { calAddOpen = !calAddOpen; renderCalendarBody(body); });
    $$("[data-cal-prov]", body).forEach((b) => {
      b.addEventListener("click", () => { calProvider = b.dataset.calProv; renderCalendarBody(body); });
    });
    $("#cpCalOpenProv", body)?.addEventListener("click", () => openExternal(prov.url));

    const addFeed = async (raw) => {
      const clean = normalizeIcsUrl(raw);
      const resEl = $("#cpResCal", body);
      if (!/^https?:\/\//i.test(clean)) {
        toast("Нужна ссылка .ics (https:// или webcal://)", "warn");
        return;
      }
      const cur = getCalFeeds();
      if (cur.some((f) => f.url === clean)) {
        toast("Этот календарь уже добавлен", "info");
        return;
      }
      const name = inferCalName(clean);
      resEl.className = "notice";
      resEl.textContent = `Проверяю «${name}»…`;
      resEl.classList.remove("hidden");
      try {
        const res = await api("POST", "/api/test/calendar", { single_url: clean, name });
        if (res?.ok) {
          setCalFeeds([...cur, { name, url: clean }]);
          setPath(config, "calendar.enabled", true);
          calAddOpen = false;
          await saveConfig(true, true, true);
          renderCalendarBody(body);
          toast(`Добавлен «${name}» · встреч: ${res.events_next_7d ?? 0}`, "ok");
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось загрузить календарь.";
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = err?.message || "Ошибка проверки.";
      }
    };

    $("#cpCalAddBtn", body)?.addEventListener("click", () => addFeed($("#cpCalNewUrl", body)?.value));
    $("#cpCalPaste", body)?.addEventListener("click", async () => {
      try {
        const txt = await navigator.clipboard.readText();
        const inp = $("#cpCalNewUrl", body);
        if (inp) inp.value = normalizeIcsUrl(txt);
        await addFeed(txt);
      } catch {
        toast("Вставь ссылку вручную (Ctrl+V)", "info");
      }
    });
    $$("[data-cal-del]", body).forEach((b) => {
      b.addEventListener("click", async () => {
        const idx = Number(b.dataset.calDel);
        setCalFeeds(getCalFeeds().filter((_, i) => i !== idx));
        await saveConfig(true, true, true);
        renderCalendarBody(body);
      });
    });
    $$("[data-cal-lead]", body).forEach((b) => {
      b.addEventListener("click", async () => {
        const m = Number(b.dataset.calLead);
        const cur = Array.isArray(config.calendar?.remind_leads) ? [...config.calendar.remind_leads] : [10, 2];
        const next = cur.includes(m) ? cur.filter((x) => x !== m) : [...cur, m].sort((a, z) => z - a);
        setPath(config, "calendar.remind_leads", next.length ? next : [10]);
        await saveConfig(true, true, true);
        renderCalendarBody(body);
      });
    });
    $("#cpCalCheckAll", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#cpResCal", body);
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю календари…";
      resEl.classList.remove("hidden");
      try {
        const res = await api("POST", "/api/test/calendar", { ics_urls: getCalFeeds() });
        resEl.className = res?.ok ? "notice ok" : "notice err";
        resEl.textContent = res?.ok ? `Всё работает! Встреч на 7 дней: ${res.events_next_7d ?? 0}` : (res?.error || "Ошибка проверки.");
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderTrackerBody(body) {
    const tr = config.tracker || {};
    const ready = Boolean(tr.enabled && (tr.oauth_token || "").trim() && (tr.org_id || "").trim());

    if (ready && !trkEditing) {
      body.innerHTML = `
        <div class="wiz-mini-step is-done">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">✓</span>
              <strong>Яндекс Трекер подключён</strong>
            </div>
            <button type="button" class="btn secondary sm" id="cpTrkEdit">Изменить</button>
          </div>
          <div class="muted small">Org ID: ${esc(tr.org_id)} · Рабочий день: ${esc(tr.daily_hours || 8)} ч</div>
          <div class="wiz-city-chips" style="margin-top:10px">
            ${[6, 7, 8, 9, 10].map((h) => `<button type="button" class="wiz-chip ${Number(tr.daily_hours || 8) === h ? "active" : ""}" data-trk-h="${h}">${h} ч</button>`).join("")}
          </div>
        </div>
      `;
      $("#cpTrkEdit", body)?.addEventListener("click", () => { trkEditing = true; renderTrackerBody(body); });
      $$("[data-trk-h]", body).forEach((b) => {
        b.addEventListener("click", async () => {
          setPath(config, "tracker.daily_hours", Number(b.dataset.trkH));
          await saveConfig(false, true, true);
          renderTrackerBody(body);
        });
      });
      return;
    }

    body.innerHTML = `
      <div class="field-grid">
        <div class="field">
          <label for="cpTrkOrg">ID организации</label>
          <input type="text" id="cpTrkOrg" data-cfg="tracker.org_id" value="${esc(tr.org_id || "")}" placeholder="Например: 123456" />
        </div>
        <div class="field">
          <label for="cpTrkQueue">Очередь по умолчанию</label>
          <input type="text" id="cpTrkQueue" data-cfg="tracker.default_queue" value="${esc(tr.default_queue || "")}" placeholder="Например: TEAM" />
        </div>
      </div>
      <div class="field">
        <label for="cpTrkTok">OAuth-токен Трекера</label>
        ${secretInputHtml({ id: "cpTrkTok", cfgPath: "tracker.oauth_token", value: tr.oauth_token || "", placeholder: "y0_…" })}
      </div>
      <div class="action-row compact">
        <button type="button" class="btn primary sm" id="cpTrkTest">Подключить</button>
        <button type="button" class="btn secondary sm" id="cpTrkOpenSet">Настройки Трекера ↗</button>
        <button type="button" class="btn secondary sm" id="cpTrkOpenOAuth">Создать OAuth ↗</button>
        ${ready ? `<button type="button" class="btn secondary sm" id="cpTrkCancel">Отмена</button>` : ""}
      </div>
      <div class="notice hidden" id="cpResTrk"></div>
    `;

    bindAutoInputs(body);
    $("#cpTrkOpenSet", body)?.addEventListener("click", () => openExternal("https://tracker.yandex.ru/settings"));
    $("#cpTrkOpenOAuth", body)?.addEventListener("click", () => openExternal("https://oauth.yandex.ru/client/new"));
    $("#cpTrkCancel", body)?.addEventListener("click", () => { trkEditing = false; renderTrackerBody(body); });
    $("#cpTrkTest", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#cpResTrk", body);
      if (!(config?.tracker?.org_id || "").trim() || !(config?.tracker?.oauth_token || "").trim()) {
        resEl.className = "notice err";
        resEl.textContent = "Сначала укажи ID организации и OAuth-токен Трекера.";
        resEl.classList.remove("hidden");
        return;
      }
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю Трекер…";
      resEl.classList.remove("hidden");
      try {
        await saveConfig(false, true, true);
        const res = await api("POST", "/api/test/tracker", { org_id: config.tracker.org_id, oauth_token: config.tracker.oauth_token });
        if (res?.ok) {
          setPath(config, "tracker.enabled", true);
          if (res.org_type) setPath(config, "tracker.org_type", res.org_type);
          trkEditing = false;
          await saveConfig(true, true, true);
          renderTrackerBody(body);
          toast("Яндекс Трекер подключён!", "ok");
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось подключиться к Трекеру.";
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = err?.message || "Ошибка проверки.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderGitlabBody(body) {
    const gl = config.gitlab || {};
    const ready = Boolean(gl.enabled && (gl.host || "").trim() && (gl.token || "").trim());

    if (ready && !glEditing) {
      body.innerHTML = `
        <div class="wiz-mini-step is-done">
          <div class="wiz-mini-head">
            <div class="wiz-mini-title-row">
              <span class="wiz-mini-num">✓</span>
              <strong>GitLab подключён</strong>
            </div>
            <button type="button" class="btn secondary sm" id="cpGlEdit">Изменить</button>
          </div>
          <div class="muted small">Сервер: ${esc(gl.host)}</div>
        </div>
      `;
      $("#cpGlEdit", body)?.addEventListener("click", () => { glEditing = true; renderGitlabBody(body); });
      return;
    }

    body.innerHTML = `
      <div class="field">
        <label for="cpGlHost">Адрес GitLab (без https://)</label>
        <input type="text" id="cpGlHost" data-cfg="gitlab.host" value="${esc(gl.host || "")}" placeholder="gitlab.com" />
      </div>
      <div class="field">
        <label for="cpGlTok">Токен доступа (read_api)</label>
        ${secretInputHtml({ id: "cpGlTok", cfgPath: "gitlab.token", value: gl.token || "", placeholder: "glpat-…" })}
      </div>
      <div class="action-row compact">
        <button type="button" class="btn primary sm" id="cpGlTest">Подключить</button>
        <button type="button" class="btn secondary sm" id="cpGlOpenTok">Создать токен ↗</button>
        <button type="button" class="btn ghost sm" id="cpGlSaveNoCheck">Сохранить без проверки</button>
        ${ready ? `<button type="button" class="btn secondary sm" id="cpGlCancel">Отмена</button>` : ""}
      </div>
      <div class="notice hidden" id="cpResGl"></div>
    `;

    bindAutoInputs(body);
    $("#cpGlOpenTok", body)?.addEventListener("click", () => {
      const h = (config?.gitlab?.host || "gitlab.com").replace(/^https?:\/\//i, "").replace(/\/+$/, "") || "gitlab.com";
      openExternal(`https://${h}/-/user_settings/personal_access_tokens?name=StationZhora&scopes=read_api`);
    });
    $("#cpGlCancel", body)?.addEventListener("click", () => { glEditing = false; renderGitlabBody(body); });
    $("#cpGlSaveNoCheck", body)?.addEventListener("click", async () => {
      if (!(config?.gitlab?.host || "").trim() || !(config?.gitlab?.token || "").trim()) {
        toast("Укажи адрес GitLab и токен доступа", "warn");
        return;
      }
      setPath(config, "gitlab.enabled", true);
      glEditing = false;
      await saveConfig(true, true, true);
      renderGitlabBody(body);
      toast("GitLab сохранён", "ok");
    });
    $("#cpGlTest", body)?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const resEl = $("#cpResGl", body);
      if (!(config?.gitlab?.host || "").trim() || !(config?.gitlab?.token || "").trim()) {
        resEl.className = "notice err";
        resEl.textContent = "Сначала укажи адрес GitLab и токен доступа.";
        resEl.classList.remove("hidden");
        return;
      }
      btn.disabled = true;
      resEl.className = "notice";
      resEl.textContent = "Проверяю GitLab…";
      resEl.classList.remove("hidden");
      try {
        await saveConfig(false, true, true);
        const res = await api("POST", "/api/test/gitlab", { host: config.gitlab.host, token: config.gitlab.token });
        if (res?.ok) {
          setPath(config, "gitlab.enabled", true);
          glEditing = false;
          await saveConfig(true, true, true);
          renderGitlabBody(body);
          toast("GitLab подключён!", "ok");
        } else {
          resEl.className = "notice err";
          resEl.textContent = res?.error || "Не удалось подключиться к GitLab.";
        }
      } catch (err) {
        resEl.className = "notice err";
        resEl.textContent = err?.message || "Ошибка связи.";
      } finally {
        btn.disabled = false;
      }
    });
  }

  function renderPcBody(body) {
    body.innerHTML = `
      <label class="switch-row">
        <div>
          <div class="switch-title">Управлять ПК голосом</div>
          <div class="switch-desc">Открывать сайты, программы, менять громкость ПК и статус батареи.</div>
        </div>
        <input type="checkbox" class="toggle" data-cfg="pc_control.enabled" ${config?.pc_control?.enabled ? "checked" : ""} />
      </label>
      <label class="switch-row">
        <div>
          <div class="switch-title">Запускать при входе в систему</div>
          <div class="switch-desc">Чтобы Жора был на связи сразу после включения компьютера.</div>
        </div>
        <input type="checkbox" class="toggle" data-cfg="system.auto_start" ${config?.system?.auto_start ? "checked" : ""} />
      </label>
      <label class="switch-row">
        <div>
          <div class="switch-title">Сворачивать в трей при закрытии</div>
          <div class="switch-desc">Окно скроется, а приложение продолжит работать в фоне.</div>
        </div>
        <input type="checkbox" class="toggle" data-cfg="system.minimize_to_tray" ${config?.system?.minimize_to_tray !== false ? "checked" : ""} />
      </label>
    `;
    bindAutoInputs(body);
  }

  // --- Status ---
  async function refreshStatus() {
    try {
      const res = await api("GET", "/api/status");
      if (!res?.ok) return;
      status = res;
      updateSyncUI();
      updateContextualBanners();
    } catch {
      // daemon may be restarting
    }
  }

  let activeReportTrigger = "manual";
  let lastReportBundle = null;

  async function refreshReportPreview(opts = {}) {
    const previewEl = $("#reportPreview");
    const incDialogs = Boolean($("#reportIncludeDialogs")?.checked);
    const incStation = Boolean(opts.includeStation);
    if (previewEl) previewEl.textContent = "Подготовка отчёта…";
    try {
      const qs = `trigger=${encodeURIComponent(activeReportTrigger)}&station_diag=${incStation ? "1" : "0"}&include_conversations=${incDialogs ? "1" : "0"}`;
      const res = await api("GET", `/api/diagnostics/preview?${qs}`);
      if (res?.ok && res.bundle) {
        lastReportBundle = res.bundle;
        if (previewEl) previewEl.textContent = JSON.stringify(res.bundle, null, 2);
        return res.bundle;
      }
      if (previewEl) previewEl.textContent = res?.error || "Не удалось собрать предпросмотр (отправить всё равно можно).";
    } catch {
      if (previewEl) previewEl.textContent = "Не удалось собрать предпросмотр (отправить всё равно можно).";
    }
    return null;
  }

  async function copyDiagnostics() {
    try {
      const incDialogs = Boolean($("#reportIncludeDialogs")?.checked);
      const preview = await api("GET", `/api/diagnostics/preview?trigger=${encodeURIComponent(activeReportTrigger)}&station_diag=0&include_conversations=${incDialogs ? "1" : "0"}`).catch(() => null);
      if (preview?.ok && preview.bundle) {
        await copyText(JSON.stringify(preview.bundle, null, 2), "Диагностика скопирована");
        return;
      }
      const logs = await api("GET", "/api/logs?limit=150");
      const summary = {
        app: bootInfo?.version || "1.0.0",
        platform: bootInfo?.platform || navigator.platform,
        mode: config?.station?.mode || "standalone",
        station_platform: config?.station?.platform || "",
        station_online: Boolean(lastInspectInfo?.reachable),
        music: activeMusicLabel(),
        vpn_enabled: Boolean(config?.station?.vpn_enabled),
        recent_logs: (logs?.logs || []).slice(-60).map((l) => `[${l.time}] ${l.text}`),
      };
      await copyText(JSON.stringify(summary, null, 2), "Диагностика скопирована");
    } catch {
      toast("Не удалось скопировать диагностику", "err");
    }
  }

  function openDiagnosticReport(trigger = "manual") {
    activeReportTrigger = trigger || "manual";
    lastReportBundle = null;
    const dlg = $("#reportDialog");
    if (!dlg) return;
    const resultEl = $("#reportResult");
    const sendBtn = $("#btnConfirmSendReport");
    const noteEl = $("#reportUserNote");
    const dialogsChk = $("#reportIncludeDialogs");
    const previewWrap = $("#reportPreviewWrap");
    if (resultEl) {
      resultEl.hidden = true;
      resultEl.innerHTML = "";
    }
    if (noteEl) noteEl.value = "";
    if (dialogsChk) dialogsChk.checked = false;
    if (previewWrap) previewWrap.open = false;
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.textContent = "Отправить отчёт";
    }
    if (!dlg.open) dlg.showModal();
    refreshReportPreview({ includeStation: false });
  }

  async function confirmSendDiagnosticReport() {
    const sendBtn = $("#btnConfirmSendReport");
    const noteEl = $("#reportUserNote");
    const dialogsChk = $("#reportIncludeDialogs");
    const resultEl = $("#reportResult");
    if (sendBtn) {
      sendBtn.disabled = true;
      sendBtn.textContent = "Отправляю…";
    }
    if (resultEl) {
      resultEl.hidden = false;
      resultEl.className = "diag-report-result";
      resultEl.textContent = "Собираю данные и отправляю отчёт…";
    }
    try {
      const res = await api("POST", "/api/diagnostics/submit", {
        trigger: activeReportTrigger,
        user_note: (noteEl?.value || "").trim(),
        include_station_diag: true,
        include_conversations: Boolean(dialogsChk?.checked),
      });
      if (res?.ok && res.report_id) {
        if (resultEl) {
          resultEl.className = "diag-report-result is-ok";
          resultEl.innerHTML = `<span>Спасибо, отчёт отправлен! Код: <strong>${esc(res.report_id)}</strong></span> <button type="button" class="btn secondary sm" id="btnCopyReportId">Скопировать код</button>`;
          $("#btnCopyReportId")?.addEventListener("click", () => copyText(res.report_id, "Код отчёта скопирован"));
        }
        if (sendBtn) {
          sendBtn.disabled = false;
          sendBtn.textContent = "Отправить ещё";
        }
        toast(`Отчёт отправлен (${res.report_id})`, "ok");
      } else {
        if (resultEl) {
          resultEl.className = "diag-report-result is-err";
          resultEl.textContent = res?.error || "Не удалось отправить отчёт. Можно нажать «Скопировать текстом».";
        }
        if (sendBtn) {
          sendBtn.disabled = false;
          sendBtn.textContent = "Попробовать снова";
        }
      }
    } catch {
      if (resultEl) {
        resultEl.className = "diag-report-result is-err";
        resultEl.textContent = "Не удалось отправить отчёт. Проверь интернет и попробуй ещё раз или скопируй текстом.";
      }
      if (sendBtn) {
        sendBtn.disabled = false;
        sendBtn.textContent = "Попробовать снова";
      }
    }
  }

  let donateState = {
    loaded: false,
    loading: false,
    activeTab: "ru",
    ru: { url: "https://zhora.pro/api/donate?go=ru", configured: false },
    world: { url: "https://zhora.pro/api/donate?go=world", configured: false },
  };

  function renderDonateQr() {
    const qrApi = window.ZHORA_QR;
    const ruEl = $("#donateQrRu");
    const worldEl = $("#donateQrWorld");
    if (qrApi && typeof qrApi.toSvg === "function") {
      try {
        if (ruEl) ruEl.innerHTML = qrApi.toSvg(donateState.ru.url, { label: "QR-код CloudTips" });
        if (worldEl) worldEl.innerHTML = qrApi.toSvg(donateState.world.url, { label: "QR-код Tribute в Telegram" });
      } catch {}
    }
  }

  function switchDonateTab(tab = "ru") {
    const next = tab === "world" ? "world" : "ru";
    donateState.activeTab = next;
    const ruBtn = $("#donateTabBtnRu");
    const worldBtn = $("#donateTabBtnWorld");
    const ruPane = $("#donatePaneRu");
    const worldPane = $("#donatePaneWorld");
    if (ruBtn) ruBtn.setAttribute("aria-selected", String(next === "ru"));
    if (worldBtn) worldBtn.setAttribute("aria-selected", String(next === "world"));
    if (ruPane) ruPane.hidden = next !== "ru";
    if (worldPane) worldPane.hidden = next !== "world";
  }

  async function loadDonateLinks() {
    if (donateState.loaded || donateState.loading) return;
    donateState.loading = true;
    try {
      const res = await api("GET", "/api/donate/links");
      if (res?.ok) {
        if (res.ru?.url && /^https:\/\//i.test(res.ru.url)) {
          donateState.ru = { url: res.ru.url, configured: Boolean(res.ru.configured) };
        }
        if (res.world?.url && /^https:\/\//i.test(res.world.url)) {
          donateState.world = { url: res.world.url, configured: Boolean(res.world.configured) };
        }
        donateState.loaded = res.source === "remote";
        renderDonateQr();
      }
    } catch {
      // keep safe zhora.pro defaults
    } finally {
      donateState.loading = false;
    }
  }

  function openDonateDialog(initialTab = "ru") {
    const dlg = $("#donateDialog");
    if (!dlg) {
      openExternal("https://zhora.pro/donate");
      return;
    }
    switchDonateTab(initialTab);
    renderDonateQr();
    if (!dlg.open) dlg.showModal();
    loadDonateLinks();
  }

  function closeDonateDialog() {
    closeTopLayer($("#donateDialog"));
  }

  async function refreshRouterStatus() {
    try {
      const res = await api("GET", "/api/provision/router/status");
      if (res?.ok) {
        routerDnsStatus = res;
        updateContextualBanners();
      }
    } catch {}
  }

  // --- Bind Shell Controls ---
  function bindShell() {
    const topMenu = $("#cpTopMenu");
    const closeMenu = () => {
      try { if (topMenu?.matches?.(":popover-open")) topMenu.hidePopover(); } catch {}
    };

    $("#cpSpeakerPill")?.addEventListener("click", () => {
      if (activeCardId !== "speaker") toggleCard("speaker");
      $("#cpSpeakerCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });

    $("#btnTopSync")?.addEventListener("click", async (e) => {
      if (!(config?.station?.ip || "").trim()) {
        window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: true });
        return;
      }
      if (isStandaloneMode()) {
        if (lastInspectInfo && (!lastInspectInfo.reachable || !lastInspectInfo.quasar_bridge_healthy)) {
          window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: true });
          return;
        }
        await syncStandaloneToStation({ button: e.currentTarget });
      } else {
        const running = Boolean(status?.services?.llm_proxy?.running);
        await api("POST", `/api/services/llm_proxy/${running ? "stop" : "start"}`);
        await refreshStatus();
      }
    });

    $("#menuOpenWizard")?.addEventListener("click", () => { closeMenu(); window.ZHORA_WIZARD?.open("welcome", { fromControlPanel: true }); });
    $("#menuChangeSpeaker")?.addEventListener("click", () => { closeMenu(); window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: true }); });
    $("#menuSendReport")?.addEventListener("click", () => { closeMenu(); openDiagnosticReport("manual"); });
    $("#btnTopReport")?.addEventListener("click", () => openDiagnosticReport("manual"));
    $("#menuDonate")?.addEventListener("click", () => {
      closeMenu();
      openDonateDialog("ru");
    });
    $("#menuCheckUpdates")?.addEventListener("click", () => {
      closeMenu();
      checkForUpdates({ silent: false, force: true });
    });
    $("#btnTopUpdate")?.addEventListener("click", () => {
      if (latestUpdateInfo?.update_available) {
        openUpdateDialog(latestUpdateInfo);
      } else {
        checkForUpdates({ silent: false, force: true });
      }
    });

    const updateDlg = $("#updateDialog");
    installDialogLightDismiss(updateDlg);
    $("#btnCloseUpdate")?.addEventListener("click", () => closeTopLayer(updateDlg));
    $("#btnStartUpdateDownload")?.addEventListener("click", () => startUpdateDownload());
    $("#btnOpenInstaller")?.addEventListener("click", async () => {
      if (!updateDownloadedPath) return;
      const res = await window.zhoraDesktop?.openDownloadedInstaller?.(updateDownloadedPath);
      if (res && !res.ok) toast(res.error || "Не удалось открыть установщик.", "error");
    });
    $("#btnShowInstallerFolder")?.addEventListener("click", async () => {
      if (!updateDownloadedPath) return;
      await window.zhoraDesktop?.showInFolder?.(updateDownloadedPath);
    });
    $("#btnOpenUpdateBrowser")?.addEventListener("click", () => {
      const url = latestUpdateInfo?.download?.url || "";
      if (url) openExternal(url);
    });

    // Donate Modal
    const donateDlg = $("#donateDialog");
    installDialogLightDismiss(donateDlg);
    $("#btnCloseDonate")?.addEventListener("click", () => closeDonateDialog());
    $$("[data-donate-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchDonateTab(btn.dataset.donateTab));
    });
    $("#btnOpenDonateRu")?.addEventListener("click", () => openExternal(donateState.ru.url));
    $("#btnCopyDonateRu")?.addEventListener("click", () => copyText(donateState.ru.url, "Ссылка скопирована"));
    $("#btnOpenDonateWorld")?.addEventListener("click", () => openExternal(donateState.world.url));
    $("#btnCopyDonateWorld")?.addEventListener("click", () => copyText(donateState.world.url, "Ссылка скопирована"));
    window.zhoraDesktop?.onOpenDonate?.(() => openDonateDialog("ru"));

    $("#btnFixPorts")?.addEventListener("click", async () => {
      await api("POST", "/api/services/fix-ports");
      toast("Порты обновлены", "ok");
      await refreshStatus();
    });
    $("#btnOrphanDnsRestore")?.addEventListener("click", async () => {
      const payload = {
        user: ($("#f_orphan_router_user")?.value || "admin").trim(),
        password: $("#f_orphan_router_pass")?.value || "",
      };
      const res = await api("POST", "/api/provision/router/restore", payload);
      if (res?.ok) {
        toast("Обычный DNS роутера восстановлен", "ok");
        await refreshRouterStatus();
      } else {
        toast(res?.error || "Не удалось восстановить DNS", "err");
      }
    });
    $("#btnCheckSoloistLogin")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await api("POST", "/api/spotify/check-station");
        if (res?.logged_in) {
          toast("Spotify подключён к колонке!", "ok");
          await refreshSpeakerInspect();
        } else {
          toast("Пока не вижу выбора колонки в Spotify Connect.", "info");
        }
      } finally {
        btn.disabled = false;
      }
    });

    // Always-available friendly Report Modal
    const reportDlg = $("#reportDialog");
    installDialogLightDismiss(reportDlg);
    $("#btnCloseReport")?.addEventListener("click", () => closeTopLayer(reportDlg));
    $("#btnCancelSendReport")?.addEventListener("click", () => closeTopLayer(reportDlg));
    $("#btnConfirmSendReport")?.addEventListener("click", () => confirmSendDiagnosticReport());
    $("#btnCopyReportJson")?.addEventListener("click", () => copyDiagnostics());
    $("#reportIncludeDialogs")?.addEventListener("change", () => {
      if ($("#reportPreviewWrap")?.open) refreshReportPreview({ includeStation: false });
    });
    $("#reportPreviewWrap")?.addEventListener("toggle", (e) => {
      if (e.currentTarget?.open) refreshReportPreview({ includeStation: false });
    });
  }

  // --- Init ---
  async function init() {
    bootInfo = window.zhoraDesktop?.getBootInfo
      ? await window.zhoraDesktop.getBootInfo()
      : { controlUrl: window.location.origin, controlToken: "", platform: "win32", version: "1.0.0" };

    document.body.classList.add(`platform-${bootInfo.platform || "win32"}`);
    if ($("#appVersion")) {
      const vc = Number(bootInfo.versionCode || 0);
      $("#appVersion").textContent = vc > 0
        ? `v${bootInfo.version || "1.0.0"} · #${vc}`
        : `v${bootInfo.version || "1.0.0"}`;
    }
    preloadPoses();

    const cfgRes = await api("GET", "/api/config");
    config = cfgRes?.config || {};

    bindShell();
    applyTheme();
    mountCards();
    renderQuickStrip();
    renderSpeakerCard();
    updateSpeakerPill();
    updateSyncUI();
    updateMascotForContext();

    // Full bridge preserved for fullscreen storytelling wizard.js
    const sm = window.ZHORA_STATION_MODELS || {};
    window.ZHORA_WIZARD_BRIDGE = {
      api,
      openExternal,
      openAuthWindow,
      toast,
      yandexMusicAuth: () => window.zhoraDesktop?.yandexMusicAuth?.(),
      get bootInfo() { return bootInfo; },
      getConfig: () => config,
      setConfigPath: (dotPath, val) => setPath(config, dotPath, val),
      reloadConfig: async () => {
        const res = await api("GET", "/api/config");
        if (res?.ok && res.config) config = res.config;
        applyTheme();
        updateAllCardHeaders();
        renderQuickStrip();
        renderSpeakerCard();
        updateSpeakerPill();
        updateSyncUI();
        return config;
      },
      saveConfig: (restart = false, silent = true) => saveConfig(restart, silent, false),
      getStatus: () => status,
      refreshStatus,
      VOICE_OPTIONS,
      STYLE_OPTIONS,
      TIMEZONES,
      formatTimezoneLabel,
      formatTimeInZone,
      buildTimezoneOptionsHtml,
      STATION_RESET_MODELS: sm.STATION_RESET_MODELS || [],
      getResetGuide: (plat) => sm.getStationResetGuide?.(plat) || null,
      getResetStepsHtml: (plat) => sm.getFactoryResetStepsHtml?.(plat) || "",
      humanizeProvisionError,
      collectProvisionPayload: (ip) => {
        const stMode = config?.station?.mode === "pc_bridge" ? "pc_bridge" : "standalone";
        const vpnEnabled = stMode === "standalone" && Boolean(config?.station?.vpn_enabled);
        const vpnConfig = vpnEnabled ? String(config?.station?.vpn_config || "").trim() : "";
        const sp = config?.spotify || {};
        const spReady = Boolean(sp.enabled && String(sp.soloist_key || "").trim());
        return {
          ip,
          install_ssh_ota: true,
          install_quasar_bridge: true,
          station_mode: stMode,
          vpn_enabled: vpnEnabled,
          vpn_config: vpnConfig,
          install_soloist: spReady,
          soloist_key: String(sp.soloist_key || "").trim(),
          install_wakeword: true,
          wakeword_mode: "zhora_only",
          reboot_after: true,
        };
      },
      openControlCenter: () => {
        standaloneNeedsSync = false;
        applyTheme();
        updateAllCardHeaders();
        renderQuickStrip();
        renderSpeakerCard();
        updateSpeakerPill();
        updateSyncUI();
        refreshStatus();
        refreshSpeakerInspect();
        ensureStandStoppedInControlCenter("open_control_center");
        if (activeCardId === "music") {
        const s1 = $("#cpSpStep1");
        if (s1) {
          const spSoloistOk = Boolean((config?.spotify?.soloist_key || "").trim() || lastInspectInfo?.soloist_has_key);
          const soloistOnSpeaker = Boolean(lastInspectInfo?.soloist_installed);
          s1.classList.toggle("is-done", spSoloistOk);
          const num = $("#cpSpStep1Num");
          if (num) num.textContent = spSoloistOk ? "✓" : "1";
          const badge = $("#cpSpStep1Badge");
          if (badge) {
            badge.className = `wiz-pill ${spSoloistOk ? "ok" : "amber"}`;
            badge.textContent = soloistOnSpeaker && spSoloistOk ? "✓ Установлен" : spSoloistOk ? "✓ Ключ указан" : "Нужен для колонки";
          }
          const note = $("#cpSpStep1Note");
          if (note) {
            note.textContent = `Нужен, чтобы колонка появилась в Spotify Connect.${!soloistOnSpeaker ? " При нажатии «Загрузить в колонку» плеер Soloist установится на колонку автоматически (займёт 1–2 минуты)." : ""}`;
          }
        }
      }
      updateMascotForContext();
      },
      copyDiag: () => copyDiagnostics(),
      openReport: (trigger) => openDiagnosticReport(trigger),
      openDonate: (tab) => openDonateDialog(tab || "ru"),
    };

    await refreshStatus();
    refreshRouterStatus();
    const hasConfiguredIp = Boolean((config?.station?.ip || "").trim());
    if (hasConfiguredIp) {
      await refreshSpeakerInspect();
    }

    // Launch fullscreen storytelling wizard automatically on first run or incomplete setup
    const wizDone = (() => {
      try { return localStorage.getItem("zhora_wizard_done") === "1"; } catch { return false; }
    })();
    const savedWizStep = (() => {
      try { return localStorage.getItem("zhora_wizard_step") || ""; } catch { return ""; }
    })();
    if (!wizDone) {
      if (hasConfiguredIp && lastInspectInfo?.reachable && lastInspectInfo?.quasar_bridge_healthy) {
        try {
          localStorage.setItem("zhora_wizard_done", "1");
          localStorage.removeItem("zhora_wizard_step");
        } catch {}
      } else if (savedWizStep) {
        window.ZHORA_WIZARD?.open(
          savedWizStep === "flash_speaker" ? "discover_speaker" : savedWizStep,
          { fromControlPanel: false }
        );
      } else if (hasConfiguredIp) {
        window.ZHORA_WIZARD?.open("discover_speaker", { fromControlPanel: false });
      } else if (config?.llm?.api_key?.trim()) {
        window.ZHORA_WIZARD?.open("music", { fromControlPanel: false });
      } else {
        window.ZHORA_WIZARD?.open("welcome", { fromControlPanel: false });
      }
    }

    if (!window.ZHORA_WIZARD?.isOpen?.()) {
      ensureStandStoppedInControlCenter("app_boot");
    }

    statusTimer = setInterval(refreshStatus, 6000);
    setTimeout(() => { checkForUpdates({ silent: true, force: false }); }, 4000);
    speakerTimer = setInterval(() => {
      if ((config?.station?.ip || "").trim() && !document.hidden) {
        refreshSpeakerInspect();
      }
    }, 15000);

    window.addEventListener("focus", () => {
      if (!isStandaloneMode() || standaloneNeedsSync) return;
      if (!(config?.station?.ip || "").trim()) return;
      if (Date.now() - lastStationPullAt < 30000) return;
      const wiz = $("#setupWizardOverlay");
      if (wiz && !wiz.classList.contains("hidden")) return;
      if (document.querySelector("dialog[open]")) return;
      const tag = document.activeElement?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (lastInspectInfo && lastInspectInfo.reachable && lastInspectInfo.standalone_installed) {
        pullStateFromStation({ silent: true, force: false });
      }
    });

    window.addEventListener("beforeunload", () => {
      clearCardTimers();
      clearInterval(statusTimer);
      clearInterval(speakerTimer);
    });
  }

  let latestUpdateInfo = null;
  let updatePollTimer = null;
  let updateDownloadedPath = "";

  function updateInstallHintText() {
    if (bootInfo?.platform === "darwin") {
      return "После загрузки открой .dmg и перетащи «Станцию Жору» в папку «Программы» с заменой.";
    }
    if (bootInfo?.platform === "win32") {
      return "После загрузки запусти .exe — он обновит приложение поверх текущей версии с сохранением настроек.";
    }
    return "После загрузки установи новый .deb или замени файл AppImage.";
  }

  function formatBytesMb(bytes) {
    const b = Number(bytes || 0);
    if (b <= 0) return "0 МБ";
    return `${(b / (1024 * 1024)).toFixed(1)} МБ`;
  }

  function stopUpdatePoll() {
    if (updatePollTimer) {
      clearInterval(updatePollTimer);
      updatePollTimer = null;
    }
  }

  function renderUpdateDownloadState(st) {
    const wrap = $("#updateProgressWrap");
    const fill = $("#updateProgressFill");
    const text = $("#updateProgressText");
    const errBox = $("#updateErrorBox");
    const dlBtn = $("#btnStartUpdateDownload");
    const openBtn = $("#btnOpenInstaller");
    const showBtn = $("#btnShowInstallerFolder");
    if (!wrap || !fill || !text || !errBox || !dlBtn || !openBtn || !showBtn) return;

    const state = st?.state || "idle";
    errBox.classList.add("hidden");
    errBox.textContent = "";

    if (state === "downloading") {
      wrap.classList.remove("hidden");
      const pct = Number(st?.pct || 0);
      fill.style.width = `${Math.max(4, Math.min(100, pct))}%`;
      text.textContent = st?.total_bytes > 0
        ? `Загрузка: ${formatBytesMb(st.downloaded_bytes)} из ${formatBytesMb(st.total_bytes)} (${pct}%)`
        : `Загрузка: ${formatBytesMb(st.downloaded_bytes)}…`;
      dlBtn.disabled = true;
      dlBtn.textContent = "Загружаю…";
      openBtn.classList.add("hidden");
      showBtn.classList.add("hidden");
    } else if (state === "ready" && st?.file_path) {
      updateDownloadedPath = st.file_path;
      wrap.classList.remove("hidden");
      fill.style.width = "100%";
      text.textContent = `Готово: ${st.filename || "файл"} сохранён в «Загрузки».`;
      dlBtn.classList.add("hidden");
      openBtn.classList.remove("hidden");
      showBtn.classList.remove("hidden");
    } else if (state === "error") {
      wrap.classList.add("hidden");
      errBox.textContent = st?.error || "Не удалось скачать обновление.";
      errBox.classList.remove("hidden");
      dlBtn.classList.remove("hidden");
      dlBtn.disabled = false;
      dlBtn.textContent = "Повторить загрузку";
      openBtn.classList.add("hidden");
      showBtn.classList.add("hidden");
    } else {
      wrap.classList.add("hidden");
      fill.style.width = "0%";
      dlBtn.classList.remove("hidden");
      dlBtn.disabled = false;
      const sz = Number(latestUpdateInfo?.download?.size_mb || 0);
      dlBtn.textContent = sz > 0 ? `Скачать обновление · ${sz.toFixed(0)} МБ` : "Скачать обновление";
      openBtn.classList.add("hidden");
      showBtn.classList.add("hidden");
    }
  }

  function openUpdateDialog(info) {
    const dlg = $("#updateDialog");
    if (!dlg) return;
    latestUpdateInfo = info || latestUpdateInfo;
    const curVer = info?.current_version || bootInfo?.version || "1.0.0";
    const curCode = Number(info?.current_version_code || bootInfo?.versionCode || 0);
    const latVer = info?.latest_version || curVer;
    const latCode = Number(info?.latest_version_code || 0);
    if ($("#updateCurrentVer")) $("#updateCurrentVer").textContent = curCode > 0 ? `v${curVer} (#${curCode})` : `v${curVer}`;
    if ($("#updateLatestVer")) $("#updateLatestVer").textContent = latCode > 0 ? `v${latVer} (#${latCode})` : `v${latVer}`;
    if ($("#updateDialogSub")) {
      $("#updateDialogSub").textContent = info?.released_at
        ? `Сборка от ${info.released_at}`
        : "Доступна новая сборка";
    }
    const notesEl = $("#updateNotesList");
    if (notesEl) {
      notesEl.innerHTML = "";
      const notes = Array.isArray(info?.notes) ? info.notes : [];
      notes.forEach((n) => {
        const li = document.createElement("li");
        li.textContent = String(n);
        notesEl.appendChild(li);
      });
      notesEl.classList.toggle("hidden", notes.length === 0);
    }
    if ($("#updateInstallHint")) $("#updateInstallHint").textContent = updateInstallHintText();
    const browserBtn = $("#btnOpenUpdateBrowser");
    if (browserBtn) browserBtn.classList.toggle("hidden", !info?.download?.url);
    renderUpdateDownloadState({ state: "idle" });
    api("GET", "/api/updates/download-status").then((st) => {
      if (st?.ok && (st.state === "downloading" || (st.state === "ready" && st.filename && st.filename === info?.download?.filename))) {
        renderUpdateDownloadState(st);
        if (st.state === "downloading") pollUpdateDownload();
      }
    }).catch(() => {});
    if (!dlg.open) dlg.showModal();
  }

  function pollUpdateDownload() {
    stopUpdatePoll();
    updatePollTimer = setInterval(async () => {
      try {
        const st = await api("GET", "/api/updates/download-status");
        if (!st?.ok) return;
        renderUpdateDownloadState(st);
        if (st.state !== "downloading") {
          stopUpdatePoll();
          if (st.state === "ready") toast("Обновление скачано — можно устанавливать!", "ok");
        }
      } catch {
        // transient
      }
    }, 400);
  }

  async function startUpdateDownload() {
    const dl = latestUpdateInfo?.download || {};
    if (!dl.url) {
      toast("Ссылка на обновление для твоей системы пока не настроена.", "warn");
      return;
    }
    renderUpdateDownloadState({ state: "downloading", downloaded_bytes: 0, total_bytes: 0, pct: 0 });
    try {
      const res = await api("POST", "/api/updates/download", {
        url: dl.url,
        filename: dl.filename || "",
        sha256: dl.sha256 || "",
      });
      if (!res?.ok) {
        renderUpdateDownloadState({ state: "error", error: res?.error || "Не удалось начать загрузку." });
        return;
      }
      pollUpdateDownload();
    } catch (err) {
      renderUpdateDownloadState({ state: "error", error: String(err?.message || "Ошибка запуска загрузки.") });
    }
  }

  async function checkForUpdates({ silent = true, force = false } = {}) {
    try {
      const res = await api("GET", `/api/updates/check${force ? "?force=1" : ""}`);
      if (!res?.ok) {
        if (!silent) toast(res?.error || "Не удалось проверить обновления.", "warn");
        return;
      }
      latestUpdateInfo = res;
      const btn = $("#btnTopUpdate");
      const lbl = $("#btnTopUpdateLabel");
      if (res.update_available) {
        if (lbl) lbl.textContent = `Обновить до v${res.latest_version || "новой"}`;
        btn?.classList.remove("hidden");
        if (!silent) openUpdateDialog(res);
      } else {
        btn?.classList.add("hidden");
        if (!silent) {
          const cur = res.current_version || bootInfo?.version || "1.0.0";
          const code = Number(res.current_version_code || bootInfo?.versionCode || 0);
          toast(`У тебя уже самая свежая версия v${cur}${code > 0 ? ` (#${code})` : ""}`, "ok");
        }
      }
    } catch {
      if (!silent) toast("Не удалось проверить обновления.", "warn");
    }
  }

  async function ensureStandStoppedInControlCenter(reason = "control_center") {
    if (window.ZHORA_WIZARD?.isOpen?.()) return;
    try {
      const [standRes, jobRes] = await Promise.all([
        api("GET", "/api/provision/stand/status").catch(() => null),
        api("GET", "/api/provision/status").catch(() => null),
      ]);
      if (standRes?.running && jobRes?.state !== "running") {
        await api("POST", "/api/provision/stand/stop", { restore_router: true, reason }).catch(() => null);
        refreshRouterStatus();
      }
    } catch {
      // ignore transient status checks
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
