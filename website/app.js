(() => {
  "use strict";

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ------------------------------------------------------------
  // Global Kids Mode 0+ Sync (HUD + Story Switch + 3D Stage)
  // ------------------------------------------------------------
  const hudKidsBtn = document.getElementById("hudKidsBtn");
  const storyKidsSwitch = document.getElementById("storyKidsSwitch");
  const storyKidsLabel = document.getElementById("storyKidsLabel");

  function setKidsPreview(on) {
    document.body.classList.toggle("kids-preview", on);
    if (hudKidsBtn) hudKidsBtn.setAttribute("aria-pressed", String(on));
    if (storyKidsSwitch) storyKidsSwitch.setAttribute("aria-checked", String(on));
    if (storyKidsLabel) {
      storyKidsLabel.textContent = on ? "Режим 0+ включён" : "Примерить режим 0+";
    }
    window.ZhoraScene?.setKidsMode(on);
  }

  hudKidsBtn?.addEventListener("click", () => {
    setKidsPreview(!document.body.classList.contains("kids-preview"));
  });
  storyKidsSwitch?.addEventListener("click", () => {
    setKidsPreview(!document.body.classList.contains("kids-preview"));
  });

  // ------------------------------------------------------------
  // Hide Floating Top HUD on Scroll (prevents overlap with headings)
  // ------------------------------------------------------------
  const hud = document.querySelector(".hud");
  function syncHudVisibility() {
    if (!hud) return;
    hud.classList.toggle("is-hidden", window.scrollY > 48);
  }
  syncHudVisibility();
  window.addEventListener("scroll", syncHudVisibility, { passive: true });

  // ------------------------------------------------------------
  // Act 1: Multi-Turn Context Conversations
  // ------------------------------------------------------------
  const CONVERSATIONS = [
    [
      { role: "user", who: "Ты", text: "«Хочу сварить борщ без мяса. Что докупить?»" },
      { role: "zhora", who: "Жора", text: "«Свёклу, капусту, картошку, морковь и фасоль для сытности. Скинуть список в Telegram?»" },
      { role: "user", who: "Ты", text: "«Да, только картошка дома уже есть.»" },
      { role: "zhora", who: "Жора", text: "«Убрал картошку и отправил список в Telegram.»" },
    ],
    [
      { role: "user", who: "Ты", text: "«Во сколько у меня завтра первая встреча?»" },
      { role: "zhora", who: "Жора", text: "«В десять утра, созвон с командой.»" },
      { role: "user", who: "Ты", text: "«Тогда разбуди за полтора часа до неё.»" },
      { role: "zhora", who: "Жора", text: "«Поставил будильник на 8:30.»" },
    ],
  ];

  let convoIndex = 0;
  let convoTimer = 0;
  const convoThread = document.getElementById("convoThread");
  const convoNextBtn = document.getElementById("convoNextBtn");

  function applyConversation(msgs) {
    if (!convoThread) return;
    const items = convoThread.querySelectorAll(".convo-msg");
    msgs.forEach((m, i) => {
      const el = items[i];
      if (!el) return;
      el.classList.toggle("is-user", m.role === "user");
      el.classList.toggle("is-zhora", m.role === "zhora");
      const who = el.querySelector(".convo-who");
      const p = el.querySelector("p");
      if (who) who.textContent = m.who;
      if (p) p.textContent = m.text;
    });
  }

  convoNextBtn?.addEventListener("click", () => {
    if (!convoThread) return;
    window.clearTimeout(convoTimer);
    convoIndex = (convoIndex + 1) % CONVERSATIONS.length;
    const nextMsgs = CONVERSATIONS[convoIndex];
    window.ZhoraScene?.triggerPulse("amber");

    if (reducedMotion) {
      convoThread.classList.remove("is-leaving", "is-entering");
      applyConversation(nextMsgs);
      return;
    }

    convoThread.classList.remove("is-entering");
    convoThread.classList.add("is-leaving");
    convoTimer = window.setTimeout(() => {
      applyConversation(nextMsgs);
      convoThread.classList.remove("is-leaving");
      convoThread.classList.add("is-entering");
      void convoThread.offsetWidth;
      requestAnimationFrame(() => {
        convoThread.classList.remove("is-entering");
      });
    }, 185);
  });

  // ------------------------------------------------------------
  // Act 2: Music Mood Live Ribbon Control
  // ------------------------------------------------------------
  const MUSIC_MOODS = {
    morning: {
      tempo: 1.15,
      energy: 0.56,
      hue: 0.04,
      note: "Свежий темп без резких перепадов, пока варится кофе.",
    },
    rain: {
      tempo: 0.62,
      energy: 0.34,
      hue: 0.72,
      note: "Спокойный тёплый ритм под дождь за окном.",
    },
    evening: {
      tempo: 0.85,
      energy: 0.64,
      hue: 0.24,
      note: "Мягкий вечерний поток, который не мешает разговору.",
    },
  };

  const moodBtns = Array.from(document.querySelectorAll("[data-mood]"));
  const moodNote = document.getElementById("musicMoodNote");
  moodBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const m = MUSIC_MOODS[btn.dataset.mood];
      if (!m) return;
      moodBtns.forEach((b) => {
        const active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", String(active));
      });
      if (moodNote) moodNote.textContent = m.note;
      window.ZhoraScene?.setMusicMood({ mood: btn.dataset.mood, tempo: m.tempo, energy: m.energy, hue: m.hue });
    });
  });

  // ------------------------------------------------------------
  // Gated Beta / Public Release Downloads (/api/release)
  // ------------------------------------------------------------
  function detectVisitorPlatform() {
    const ua = (navigator.userAgent || "").toLowerCase();
    const plat = (navigator.platform || "").toLowerCase();
    if (plat.includes("mac") || ua.includes("mac os")) return "mac";
    if (plat.includes("win") || ua.includes("windows")) return "win";
    if (plat.includes("linux") || ua.includes("linux")) return "linux";
    return "";
  }

  function formatDownloadLabel(base, item) {
    const mb = Number(item?.size_mb || 0);
    return mb > 0 ? `${base} · ${mb.toFixed(0)} МБ` : base;
  }

  function createDlLink(href, label, primary) {
    const a = document.createElement("a");
    a.className = primary ? "platform-dl-btn is-primary" : "platform-dl-btn";
    a.href = href;
    a.textContent = label;
    a.setAttribute("rel", "noopener noreferrer");
    return a;
  }

  function applyReleaseDownloads(data, betaKey) {
    if (!data || !data.ok || !data.available) return;
    const dl = data.downloads || {};
    const hasAny = Object.values(dl).some((x) => x && x.configured);
    if (!hasAny) return;

    const releaseBlock = document.querySelector(".release-block");
    const heading = document.getElementById("release-heading");
    const lead = document.querySelector(".release-lead");
    if (!releaseBlock || !heading) return;

    const ver = String(data.version || "").trim();
    const code = Number(data.version_code || 0);
    const isBeta = !data.public;

    heading.textContent = isBeta
      ? `Закрытое тестирование${ver ? ` · v${ver}` : ""}`
      : `Скачать Станцию Жору${ver ? ` · v${ver}` : ""}`;

    if (lead) {
      lead.textContent = isBeta
        ? "Ссылки открыты по приглашению. Если что-то пойдёт не так при настройке колонки — жми «Помощь → Отправить отчёт» прямо в приложении."
        : "Выбери установщик для своей системы. При обновлении просто запусти новую версию поверх старой.";
    }

    if (code > 0 && !releaseBlock.querySelector(".release-beta-pill")) {
      const pill = document.createElement("div");
      pill.className = "release-beta-pill";
      pill.textContent = `${isBeta ? "Закрытая бета" : "Релиз"} · сборка #${code}${data.released_at ? ` · ${data.released_at}` : ""}`;
      heading.insertAdjacentElement("beforebegin", pill);
    }

    const qSuffix = betaKey ? `&beta=${encodeURIComponent(betaKey)}` : "";
    const goUrl = (key) => `/api/release?go=${encodeURIComponent(key)}${qSuffix}`;
    const visitorPlat = detectVisitorPlatform();

    const cards = Array.from(document.querySelectorAll(".platform-item[data-platform]"));
    cards.forEach((card) => {
      const p = card.dataset.platform;
      const badge = card.querySelector(".platform-badge");
      const meta = card.querySelector(".platform-meta");
      const actions = document.createElement("div");
      actions.className = "platform-dl-actions";
      let configured = false;

      if (p === "win" && dl.win_x64?.configured) {
        configured = true;
        actions.appendChild(createDlLink(goUrl("win_x64"), formatDownloadLabel("Скачать .exe", dl.win_x64), visitorPlat === "win" || !visitorPlat));
        if (meta) meta.textContent = "Установщик NSIS · Windows 10/11 (x64)";
      } else if (p === "mac" && (dl.mac_arm64?.configured || dl.mac_x64?.configured)) {
        configured = true;
        if (dl.mac_arm64?.configured) {
          actions.appendChild(createDlLink(goUrl("mac_arm64"), formatDownloadLabel("Apple Silicon .dmg", dl.mac_arm64), visitorPlat === "mac"));
        }
        if (dl.mac_x64?.configured) {
          actions.appendChild(createDlLink(goUrl("mac_x64"), formatDownloadLabel("Intel .dmg", dl.mac_x64), !dl.mac_arm64?.configured && visitorPlat === "mac"));
        }
        if (meta) meta.textContent = "Образ .dmg · перетащи в «Программы»";
      } else if (p === "linux" && (dl.linux_appimage?.configured || dl.linux_deb?.configured)) {
        configured = true;
        if (dl.linux_appimage?.configured) {
          actions.appendChild(createDlLink(goUrl("linux_appimage"), formatDownloadLabel("AppImage", dl.linux_appimage), visitorPlat === "linux"));
        }
        if (dl.linux_deb?.configured) {
          actions.appendChild(createDlLink(goUrl("linux_deb"), formatDownloadLabel(".deb", dl.linux_deb), !dl.linux_appimage?.configured && visitorPlat === "linux"));
        }
        if (meta) meta.textContent = "Ubuntu / Debian / Arch";
      }

      if (configured) {
        card.classList.add("is-available");
        if (visitorPlat && p === visitorPlat) card.classList.add("is-recommended");
        if (badge) {
          badge.textContent = visitorPlat && p === visitorPlat ? "Твоя ОС" : "Доступно";
          badge.classList.add("is-live");
        }
        card.appendChild(actions);
      }
    });

    if (Array.isArray(data.notes) && data.notes.length > 0 && !releaseBlock.querySelector(".release-notes-list")) {
      const notesWrap = document.createElement("ul");
      notesWrap.className = "release-notes-list";
      data.notes.slice(0, 6).forEach((note) => {
        const li = document.createElement("li");
        li.textContent = String(note);
        notesWrap.appendChild(li);
      });
      const strip = releaseBlock.querySelector(".platform-strip");
      if (strip) strip.insertAdjacentElement("afterend", notesWrap);
    }

    const heroActions = document.querySelector(".hero-actions");
    if (heroActions && !heroActions.querySelector(".btn-beta-jump")) {
      const jump = document.createElement("a");
      jump.className = "btn btn-primary btn-beta-jump";
      jump.href = "#act-release";
      jump.textContent = isBeta ? "Скачать бету" : "Скачать";
      const prevPrimary = heroActions.querySelector(".btn-primary");
      if (prevPrimary) {
        prevPrimary.classList.remove("btn-primary");
        prevPrimary.classList.add("btn-glass");
      }
      heroActions.prepend(jump);
    }

    if (betaKey && window.location.hash !== "#faq") {
      const sec = document.getElementById("act-release");
      if (sec) {
        window.setTimeout(() => sec.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "start" }), 350);
      }
    }
  }

  (() => {
    const params = new URLSearchParams(window.location.search);
    const betaKey = (params.get("beta") || params.get("invite") || params.get("key") || "").trim();
    const url = betaKey ? `/api/release?beta=${encodeURIComponent(betaKey)}` : "/api/release";
    fetch(url, { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => applyReleaseDownloads(data, betaKey))
      .catch(() => {});
  })();
})();
