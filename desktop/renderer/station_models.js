(() => {
  "use strict";

  const STATION_RESET_MODELS = [
    {
      id: "yandexmini_2",
      name: "Станция Мини 2",
      fullName: "Яндекс Станция Мини 2",
      kind: "hold_mic",
      btnHint: "сзади над разъёмом питания",
      holdSec: "5",
    },
    {
      id: "yandexmicro",
      name: "Станция Лайт (1-е пок.)",
      fullName: "Яндекс Станция Лайт",
      kind: "touch_pause",
      holdSec: "6",
    },
    {
      id: "plum",
      name: "Станция Лайт 2",
      fullName: "Яндекс Станция Лайт 2",
      kind: "hold_mic",
      btnHint: "сзади корпуса",
      holdSec: "5",
    },
    {
      id: "yandexmini",
      name: "Станция Мини (1-е пок.)",
      fullName: "Яндекс Станция Мини",
      kind: "hold_mic",
      btnHint: "на корпусе возле кабеля",
      holdSec: "5",
    },
    {
      id: "bergamot",
      name: "Станция Мини 3",
      fullName: "Яндекс Станция Мини 3",
      kind: "hold_mic",
      btnHint: "сзади корпуса",
      holdSec: "5",
    },
    {
      id: "pickle",
      name: "Станция Мини 3 Про",
      fullName: "Яндекс Станция Мини 3 Про",
      kind: "hold_mic",
      btnHint: "сзади корпуса",
      holdSec: "5",
    },
    {
      id: "yandexmidi",
      name: "Станция 2",
      fullName: "Яндекс Станция 2",
      kind: "hold_mic",
      btnHint: "сзади корпуса",
      holdSec: "5",
    },
    {
      id: "cucumber",
      name: "Станция Миди",
      fullName: "Яндекс Станция Миди",
      kind: "hold_mic",
      btnHint: "сзади корпуса",
      holdSec: "5",
    },
    {
      id: "orion",
      name: "Станция 3",
      fullName: "Яндекс Станция 3",
      kind: "hold_mic",
      btnHint: "сзади корпуса",
      holdSec: "5",
    },
    {
      id: "yandexstation",
      name: "Станция (1-е пок.)",
      fullName: "Яндекс Станция (1-е поколение)",
      kind: "hold_alice",
      holdSec: "5",
    },
    {
      id: "yandexstation_2",
      name: "Станция Макс",
      fullName: "Яндекс Станция Макс",
      kind: "hold_alice",
      holdSec: "5",
    },
    {
      id: "chiron",
      name: "Станция Дуо Макс",
      fullName: "Яндекс Станция Дуо Макс",
      kind: "duo_max_vol_up",
    },
    {
      id: "mango",
      name: "Станция Стрит",
      fullName: "Яндекс Станция Стрит",
      kind: "street_combo",
    },
  ];

  const STATION_PLATFORM_ALIASES = {
    yandexmicro_2: "plum",
    yandexmini_3: "bergamot",
    yandexmax: "yandexstation_2",
    yandexstation_max: "yandexstation_2",
  };

  function normalizeStationPlatform(raw) {
    const k = String(raw || "").trim().toLowerCase();
    if (!k) return "";
    const mapped = STATION_PLATFORM_ALIASES[k] || k;
    return STATION_RESET_MODELS.some((m) => m.id === mapped) ? mapped : "";
  }

  function getStationResetGuide(raw) {
    const id = normalizeStationPlatform(raw);
    return id ? STATION_RESET_MODELS.find((m) => m.id === id) || null : null;
  }

  function _resetStepCardHtml(num, svgInner, title, desc) {
    return `
      <div class="reset-step-card">
        <div class="reset-step-art">
          <span class="reset-step-num" aria-hidden="true">${num}</span>
          <svg viewBox="0 0 180 78" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
            ${svgInner}
          </svg>
        </div>
        <div class="reset-step-title">${title}</div>
        <div class="reset-step-desc">${desc}</div>
      </div>`;
  }

  function _resetWifiSvg(isTall = false, hasScreen = false, isPortable = false) {
    const phone = `
      <rect x="34" y="15" width="32" height="50" rx="6" fill="#2a241f" stroke="#6c6054" stroke-width="1.5"/>
      <rect x="38" y="21" width="24" height="36" rx="2.5" fill="#1b1815"/>
      <path d="M44 37.5C47.3 34.4 52.7 34.4 56 37.5" stroke="#f5efe6" stroke-opacity="0.55" stroke-width="1.5" stroke-linecap="round"/>
      <path d="M46.5 41C48.4 39.2 51.6 39.2 53.5 41" stroke="#eb953e" stroke-width="1.6" stroke-linecap="round"/>
      <circle cx="50" cy="44.2" r="1.5" fill="#eb953e"/>
      <rect x="46" y="59.5" width="8" height="2" rx="1" fill="#5a4f44"/>`;
    const waves = `
      <path d="M77 29C81.8 33.5 81.8 44.5 77 49" stroke="#eb953e" stroke-opacity="0.45" stroke-width="1.8" stroke-linecap="round"/>
      <path d="M84 24.5C91 31.2 91 46.8 84 53.5" stroke="#eb953e" stroke-opacity="0.72" stroke-width="1.8" stroke-linecap="round"/>
      <path d="M91 20C100.2 29 100.2 49 91 58" stroke="#eb953e" stroke-width="1.8" stroke-linecap="round"/>`;
    let speaker = `
      <rect x="111" y="22" width="40" height="38" rx="10" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
      <ellipse cx="131" cy="25" rx="17" ry="4.5" fill="#1b1815" stroke="#5a4f44" stroke-width="1.2"/>
      <ellipse cx="131" cy="25" rx="11" ry="2.5" fill="none" stroke="#4dc484" stroke-width="1.8"/>
      <circle cx="131" cy="42" r="4.5" fill="#4dc484" fill-opacity="0.18"/>
      <circle cx="131" cy="42" r="2.2" fill="#4dc484"/>`;
    if (isTall) {
      speaker = `
        <rect x="115" y="13" width="32" height="52" rx="7" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
        <ellipse cx="131" cy="16.5" rx="13" ry="3.2" fill="#1b1815" stroke="#4dc484" stroke-width="1.6"/>
        <rect x="122" y="27" width="18" height="28" rx="3" fill="#1b1815" fill-opacity="0.65"/>
        <circle cx="131" cy="41" r="4.5" fill="#4dc484" fill-opacity="0.18"/>
        <circle cx="131" cy="41" r="2.2" fill="#4dc484"/>`;
    } else if (hasScreen) {
      speaker = `
        <rect x="108" y="20" width="46" height="30" rx="5" fill="#1b1815" stroke="#4dc484" stroke-width="1.6"/>
        <rect x="112" y="24" width="38" height="22" rx="3" fill="#2a241f"/>
        <path d="M124 35L129 40L138 30" stroke="#4dc484" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
        <path d="M119 50L114 61H148L143 50" fill="#2a241f" stroke="#5a4f44" stroke-width="1.4" stroke-linejoin="round"/>`;
    } else if (isPortable) {
      speaker = `
        <rect x="109" y="23" width="44" height="35" rx="12" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
        <rect x="120" y="26" width="22" height="4" rx="2" fill="#4dc484"/>
        <circle cx="131" cy="43" r="4.5" fill="#4dc484" fill-opacity="0.18"/>
        <circle cx="131" cy="43" r="2.2" fill="#4dc484"/>`;
    }
    return phone + waves + speaker;
  }

  function getFactoryResetStepsHtml(modelId) {
    const model = getStationResetGuide(modelId) || STATION_RESET_MODELS[0];
    const kind = model.kind || "hold_mic";

    if (kind === "touch_pause") {
      const step1Svg = `
        <rect x="33" y="24" width="42" height="34" rx="11" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
        <ellipse cx="54" cy="27" rx="18" ry="4.5" fill="#1b1815" stroke="#5a4f44" stroke-width="1.2"/>
        <ellipse cx="54" cy="27" rx="11" ry="2.4" fill="none" stroke="#eb953e" stroke-opacity="0.45" stroke-width="1.4"/>
        <path d="M84 35H104M104 35L99.5 31M104 35L99.5 39" stroke="#eb953e" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
        <path d="M104 49H84M84 49L88.5 45M84 49L88.5 53" stroke="#4dc484" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="112" y="39" width="7" height="6" rx="1" fill="#b7ac9e"/>
        <rect x="119" y="36" width="17" height="12" rx="3" fill="#2a241f" stroke="#8a8074" stroke-width="1.5"/>
        <path d="M136 42H147C152 42 155 45.5 155 50.5V58" stroke="#8a8074" stroke-width="2.3" stroke-linecap="round"/>`;
      const step2Svg = `
        <circle cx="78" cy="39" r="30" fill="#f2c94c" fill-opacity="0.1"/>
        <circle cx="78" cy="39" r="25" fill="#2a241f" stroke="#f2c94c" stroke-width="2.5"/>
        <circle cx="78" cy="39" r="19" fill="#1b1815" stroke="#f2c94c" stroke-opacity="0.42" stroke-width="1.1"/>
        <path d="M78 24V28M76 26H80" stroke="#8a8074" stroke-width="1.4" stroke-linecap="round"/>
        <path d="M76 52H80" stroke="#8a8074" stroke-width="1.4" stroke-linecap="round"/>
        <circle cx="63" cy="39" r="2.2" fill="#8a8074"/>
        <circle cx="93" cy="39" r="2.2" fill="#8a8074"/>
        <circle cx="78" cy="39" r="10.5" fill="#eb953e" fill-opacity="0.18" stroke="#eb953e" stroke-opacity="0.7" stroke-width="1.2" stroke-dasharray="3 2.2"/>
        <rect x="73.5" y="33.5" width="3" height="11" rx="1.2" fill="#f5efe6"/>
        <rect x="79.5" y="33.5" width="3" height="11" rx="1.2" fill="#f5efe6"/>
        <rect x="115" y="28" width="44" height="22" rx="11" fill="#2a241f" stroke="#f2c94c" stroke-opacity="0.65" stroke-width="1.3"/>
        <text x="137" y="42.5" text-anchor="middle" fill="#f2c94c" font-family="SF Pro Rounded, -apple-system, sans-serif" font-size="11" font-weight="700">${model.holdSec || "6"} с</text>`;
      return (
        _resetStepCardHtml(1, step1Svg, "Перезапусти питание", "Выдерни кабель питания, подожди пару секунд и снова включи колонку в розетку.") +
        _resetStepCardHtml(2, step2Svg, "Зажми сенсорную паузу", "Нажми на сенсорную кнопку паузы (⏸) сверху и держи 6 сек, пока подсветка не загорится жёлтым.") +
        _resetStepCardHtml(3, _resetWifiSvg(false, false, false), "Подключи к Wi-Fi", "Дождись приветствия Алисы и настрой Wi-Fi в «Доме с Алисой» — Жора поймает колонку сам.")
      );
    }

    if (kind === "hold_alice") {
      const step1Svg = `
        <rect x="38" y="13" width="32" height="53" rx="7" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
        <ellipse cx="54" cy="17" rx="13" ry="3.4" fill="#1b1815" stroke="#eb953e" stroke-opacity="0.55" stroke-width="1.4"/>
        <rect x="45" y="26" width="18" height="28" rx="3" fill="#1b1815" fill-opacity="0.5"/>
        <rect x="68" y="44" width="5" height="9" rx="1.5" fill="#13110f" stroke="#6c6054" stroke-width="1.2"/>
        <path d="M81 48.5H101M101 48.5L96.5 44.5M101 48.5L96.5 52.5" stroke="#eb953e" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="108" y="45.5" width="7" height="6" rx="1" fill="#b7ac9e"/>
        <rect x="115" y="42.5" width="17" height="12" rx="3" fill="#2a241f" stroke="#8a8074" stroke-width="1.5"/>
        <path d="M132 48.5H144C149 48.5 152 52 152 57V63" stroke="#8a8074" stroke-width="2.3" stroke-linecap="round"/>`;
      const step2Svg = `
        <circle cx="78" cy="39" r="30" fill="#f2c94c" fill-opacity="0.1"/>
        <circle cx="78" cy="39" r="25" fill="#2a241f" stroke="#f2c94c" stroke-width="2.5"/>
        <circle cx="78" cy="39" r="19" fill="#1b1815" stroke="#f2c94c" stroke-opacity="0.45" stroke-width="1.2"/>
        <circle cx="78" cy="39" r="13.5" fill="#eb953e" fill-opacity="0.16" stroke="#eb953e" stroke-opacity="0.65" stroke-width="1.2" stroke-dasharray="3 2.5"/>
        <path d="M78 30.5C82.4 36.2 86.2 40.3 85.4 43.3C84.6 46.2 81.6 47.4 78 47.4C74.4 47.4 71.4 46.2 70.6 43.3C69.8 40.3 73.6 36.2 78 30.5Z" fill="#f5efe6" fill-opacity="0.95"/>
        <circle cx="78" cy="40.5" r="2.6" fill="#2a241f"/>
        <rect x="115" y="28" width="44" height="22" rx="11" fill="#2a241f" stroke="#f2c94c" stroke-opacity="0.65" stroke-width="1.3"/>
        <text x="137" y="42.5" text-anchor="middle" fill="#f2c94c" font-family="SF Pro Rounded, -apple-system, sans-serif" font-size="11" font-weight="700">${model.holdSec || "5"} с</text>`;
      return (
        _resetStepCardHtml(1, step1Svg, "Отключи питание", "Выдерни кабель питания из колонки (или из розетки).") +
        _resetStepCardHtml(2, step2Svg, "Зажми кнопку Алисы и включи", "Зажми круглую кнопку активации Алисы сверху, воткни питание обратно и держи 5 сек до жёлтой подсветки.") +
        _resetStepCardHtml(3, _resetWifiSvg(true, false, false), "Подключи к Wi-Fi", "Отпусти кнопку, дождись приветствия Алисы и настрой Wi-Fi в «Доме с Алисой» — Жора поймает колонку сам.")
      );
    }

    if (kind === "duo_max_vol_up") {
      const step1Svg = `
        <path d="M35 28C39 17 50 13 61 16" stroke="#eb953e" stroke-width="1.8" stroke-linecap="round"/>
        <path d="M57 12L62.5 16.5L56 18.8" stroke="#eb953e" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="33" y="23" width="46" height="28" rx="5" fill="#1b1815" stroke="#5a4f44" stroke-width="1.6"/>
        <rect x="37" y="27" width="38" height="20" rx="2.5" fill="#2a241f"/>
        <path d="M44 51L39 62H73L68 51" fill="#2a241f" stroke="#5a4f44" stroke-width="1.4" stroke-linejoin="round"/>
        <path d="M87 48H105M105 48L100.5 44M105 48L100.5 52" stroke="#eb953e" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="111" y="45" width="7" height="6" rx="1" fill="#b7ac9e"/>
        <rect x="118" y="42" width="17" height="12" rx="3" fill="#2a241f" stroke="#8a8074" stroke-width="1.5"/>
        <path d="M135 48H146C151 48 154 51.5 154 56.5V62" stroke="#8a8074" stroke-width="2.3" stroke-linecap="round"/>`;
      const step2Svg = `
        <rect x="32" y="20" width="66" height="40" rx="6" fill="#1b1815" stroke="#5a4f44" stroke-width="1.5"/>
        <rect x="37" y="25" width="56" height="30" rx="3" fill="#2a241f"/>
        <rect x="44" y="33" width="28" height="3.2" rx="1.6" fill="#f2c94c" fill-opacity="0.85"/>
        <rect x="44" y="40" width="40" height="2.6" rx="1.3" fill="#b7ac9e" fill-opacity="0.55"/>
        <rect x="44" y="46" width="22" height="2.6" rx="1.3" fill="#b7ac9e" fill-opacity="0.4"/>
        <circle cx="131" cy="39" r="22" fill="#f2c94c" fill-opacity="0.1"/>
        <circle cx="131" cy="39" r="17" fill="#2a241f" stroke="#f2c94c" stroke-width="2.2"/>
        <circle cx="131" cy="39" r="12" fill="#eb953e" fill-opacity="0.14" stroke="#eb953e" stroke-opacity="0.65" stroke-width="1.2" stroke-dasharray="3 2.2"/>
        <path d="M131 33V45M125 39H137" stroke="#f5efe6" stroke-width="2.4" stroke-linecap="round"/>`;
      return (
        _resetStepCardHtml(1, step1Svg, "Поверни экран и отключи питание", "Поверни экран Станции горизонтально и выдерни кабель питания.") +
        _resetStepCardHtml(2, step2Svg, "Зажми «+» и включи питание", "Зажми кнопку увеличения громкости (+), воткни питание и держи до подсказок на экране.") +
        _resetStepCardHtml(3, _resetWifiSvg(false, true, false), "Подтверди и подключи Wi-Fi", "Заверши сброс по подсказкам на экране и подключи колонку к домашнему Wi-Fi.")
      );
    }

    if (kind === "street_combo") {
      const step1Svg = `
        <rect x="33" y="23" width="48" height="35" rx="12" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
        <circle cx="57" cy="40.5" r="11" fill="#1b1815" stroke="#eb953e" stroke-opacity="0.6" stroke-width="1.3"/>
        <path d="M57 34.5V39.5" stroke="#f5efe6" stroke-width="1.8" stroke-linecap="round"/>
        <path d="M52.8 36.8A5.8 5.8 0 1 0 61.2 36.8" stroke="#f5efe6" stroke-width="1.7" stroke-linecap="round"/>
        <path d="M88 40.5H105M105 40.5L100.5 36.5M105 40.5L100.5 44.5" stroke="#eb953e" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <rect x="112" y="29" width="44" height="22" rx="11" fill="#2a241f" stroke="#eb953e" stroke-opacity="0.65" stroke-width="1.3"/>
        <text x="134" y="43.5" text-anchor="middle" fill="#f2c38d" font-family="SF Pro Rounded, -apple-system, sans-serif" font-size="11" font-weight="700">3 с</text>`;
      const step2Svg = `
        <rect x="34" y="13" width="112" height="5" rx="2.5" fill="#f2c94c"/>
        <rect x="34" y="13" width="112" height="5" rx="2.5" stroke="#f2c94c" stroke-opacity="0.35" stroke-width="4"/>
        <circle cx="60" cy="46" r="19" fill="#2a241f" stroke="#f2c94c" stroke-width="2"/>
        <rect x="57" y="38.5" width="6" height="9.5" rx="3" fill="#f5efe6"/>
        <path d="M54 45.5C54 48.6 56.7 51 60 51C63.3 51 66 48.6 66 45.5M53 39L67 53" stroke="#f5efe6" stroke-width="1.6" stroke-linecap="round"/>
        <text x="90" y="51" text-anchor="middle" fill="#eb953e" font-family="SF Pro Rounded, -apple-system, sans-serif" font-size="16" font-weight="700">+</text>
        <circle cx="120" cy="46" r="19" fill="#2a241f" stroke="#f2c94c" stroke-width="2"/>
        <path d="M120 38.5V45" stroke="#f5efe6" stroke-width="2" stroke-linecap="round"/>
        <path d="M114.6 41.2A7 7 0 1 0 125.4 41.2" stroke="#f5efe6" stroke-width="1.9" stroke-linecap="round"/>`;
      return (
        _resetStepCardHtml(1, step1Svg, "Выключи колонку полностью", "Отключи кабель питания и выключи саму колонку — зажми кнопку питания (⏻) на 3 сек.") +
        _resetStepCardHtml(2, step2Svg, "Зажми микрофон и питание вместе", "Когда колонка выключится, одновременно зажми кнопку микрофона и кнопку питания до жёлтой подсветки сверху.") +
        _resetStepCardHtml(3, _resetWifiSvg(false, false, true), "Подключи к Wi-Fi", "Дождись сброса и подключи колонку к домашнему Wi-Fi в «Доме с Алисой» — Жора поймает её сам.")
      );
    }

    const whereHint = model.btnHint ? ` (${model.btnHint})` : "";
    const step1Svg = `
      <rect x="34" y="21" width="44" height="39" rx="11" fill="#2a241f" stroke="#5a4f44" stroke-width="1.5"/>
      <ellipse cx="56" cy="24" rx="19" ry="5" fill="#1b1815" stroke="#5a4f44" stroke-width="1.2"/>
      <ellipse cx="56" cy="24" rx="12" ry="2.6" fill="none" stroke="#eb953e" stroke-opacity="0.45" stroke-width="1.4"/>
      <rect x="76" y="42" width="5" height="9" rx="1.5" fill="#13110f" stroke="#6c6054" stroke-width="1.2"/>
      <path d="M87 46.5H105M105 46.5L100.5 42.5M105 46.5L100.5 50.5" stroke="#eb953e" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
      <rect x="111" y="43.5" width="7" height="6" rx="1" fill="#b7ac9e"/>
      <rect x="118" y="40.5" width="17" height="12" rx="3" fill="#2a241f" stroke="#8a8074" stroke-width="1.5"/>
      <path d="M135 46.5H146C151 46.5 154 50 154 55V62" stroke="#8a8074" stroke-width="2.4" stroke-linecap="round"/>
      <circle cx="154" cy="63" r="2.2" fill="#eb953e" fill-opacity="0.7"/>`;
    const step2Svg = `
      <circle cx="80" cy="39" r="30" fill="#f2c94c" fill-opacity="0.1"/>
      <circle cx="80" cy="39" r="25" fill="#2a241f" stroke="#f2c94c" stroke-width="2.5"/>
      <circle cx="80" cy="39" r="19" fill="#1b1815" stroke="#f2c94c" stroke-opacity="0.45" stroke-width="1.2"/>
      <circle cx="80" cy="39" r="14" fill="#eb953e" fill-opacity="0.14" stroke="#eb953e" stroke-opacity="0.6" stroke-width="1.2" stroke-dasharray="3 2.5"/>
      <rect x="76.5" y="31.5" width="7" height="11" rx="3.5" fill="#f5efe6"/>
      <path d="M73.5 39.5C73.5 43.1 76.4 46 80 46C83.6 46 86.5 43.1 86.5 39.5M80 46V49.2M76.5 49.2H83.5" stroke="#f5efe6" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
      <rect x="116" y="28" width="46" height="22" rx="11" fill="#2a241f" stroke="#f2c94c" stroke-opacity="0.65" stroke-width="1.3"/>
      <text x="139" y="42.5" text-anchor="middle" fill="#f2c94c" font-family="SF Pro Rounded, -apple-system, sans-serif" font-size="11" font-weight="700">${model.holdSec || "5"} с</text>`;
    return (
      _resetStepCardHtml(1, step1Svg, "Отключи питание", "Выдерни кабель питания из колонки (или из розетки).") +
      _resetStepCardHtml(2, step2Svg, "Зажми микрофон и включи", `Зажми кнопку отключения микрофонов${whereHint}, воткни питание обратно и держи ${model.holdSec || "5"} сек до жёлтой подсветки.`) +
      _resetStepCardHtml(3, _resetWifiSvg(false, false, false), "Подключи к Wi-Fi", "Отпусти кнопку, дождись приветствия Алисы и настрой Wi-Fi в «Доме с Алисой» — Жора поймает колонку сам.")
    );
  }

  window.ZHORA_STATION_MODELS = {
    STATION_RESET_MODELS,
    normalizeStationPlatform,
    getStationResetGuide,
    getFactoryResetStepsHtml,
  };
})();
