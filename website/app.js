(() => {
  "use strict";

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let motionPaused = reducedMotion;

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
  // Motion Toggle (WCAG Pause/Play synced with Three.js)
  // ------------------------------------------------------------
  const motionToggle = document.getElementById("motionToggle");
  function updateMotionState() {
    document.body.classList.toggle("motion-paused", motionPaused);
    if (motionToggle) {
      motionToggle.textContent = motionPaused ? "Запустить" : "Пауза";
      motionToggle.setAttribute("aria-label", motionPaused ? "Запустить анимацию" : "Пауза анимации");
    }
    window.ZhoraScene?.setPaused(motionPaused);
  }
  updateMotionState();
  motionToggle?.addEventListener("click", () => {
    motionPaused = !motionPaused;
    updateMotionState();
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

    if (reducedMotion || motionPaused) {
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
})();
