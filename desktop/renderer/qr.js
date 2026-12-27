/* Offline pure-JS QR Code SVG generator (ISO/IEC 18004, Byte mode, ECC Level M, Versions 1–10). */
(function (root) {
  "use strict";

  // [dataCodewords, ecPerBlock, g1Blocks, g1DataCw, g2Blocks, g2DataCw, alignCoords, remainderBits]
  const VERSION_M = [
    null,
    [16, 10, 1, 16, 0, 0, [], 0],
    [28, 16, 1, 28, 0, 0, [6, 18], 7],
    [44, 26, 1, 44, 0, 0, [6, 22], 7],
    [64, 18, 2, 32, 0, 0, [6, 26], 7],
    [86, 24, 2, 43, 0, 0, [6, 30], 7],
    [108, 16, 4, 27, 0, 0, [6, 34], 7],
    [124, 18, 4, 31, 0, 0, [6, 22, 38], 0],
    [154, 22, 2, 38, 2, 39, [6, 24, 42], 0],
    [182, 22, 3, 36, 2, 37, [6, 26, 46], 0],
    [216, 26, 4, 43, 1, 44, [6, 28, 50], 0],
  ];

  // GF(256) with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11d)
  const GF_EXP = new Uint8Array(512);
  const GF_LOG = new Uint8Array(256);
  (() => {
    let x = 1;
    for (let i = 0; i < 255; i++) {
      GF_EXP[i] = x;
      GF_LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i++) {
      GF_EXP[i] = GF_EXP[i - 255];
    }
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  function rsGenerator(degree) {
    let poly = [1];
    for (let i = 0; i < degree; i++) {
      const next = new Array(poly.length + 1).fill(0);
      const factor = GF_EXP[i];
      for (let j = 0; j < poly.length; j++) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], factor);
      }
      poly = next;
    }
    return poly;
  }

  function rsEncode(data, ecLen) {
    const gen = rsGenerator(ecLen);
    const rem = new Uint8Array(ecLen);
    for (let i = 0; i < data.length; i++) {
      const factor = data[i] ^ rem[0];
      rem.copyWithin(0, 1);
      rem[ecLen - 1] = 0;
      if (factor !== 0) {
        for (let j = 0; j < ecLen; j++) {
          rem[j] ^= gfMul(gen[j + 1], factor);
        }
      }
    }
    return Array.from(rem);
  }

  function utf8Bytes(str) {
    if (typeof TextEncoder !== "undefined") {
      return Array.from(new TextEncoder().encode(String(str)));
    }
    const out = [];
    const s = String(str);
    for (let i = 0; i < s.length; i++) {
      const c = s.charCodeAt(i);
      if (c < 0x80) out.push(c);
      else if (c < 0x800) {
        out.push(0xc0 | (c >> 6), 0x80 | (c & 0x3f));
      } else {
        out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
      }
    }
    return out;
  }

  function chooseVersion(byteLen) {
    for (let v = 1; v <= 10; v++) {
      const countBits = v <= 9 ? 8 : 16;
      const capBytes = Math.floor((VERSION_M[v][0] * 8 - 4 - countBits) / 8);
      if (byteLen <= capBytes) return v;
    }
    throw new Error("QR payload too long (max 213 UTF-8 bytes)");
  }

  function pushBits(bits, val, len) {
    for (let i = len - 1; i >= 0; i--) {
      bits.push((val >>> i) & 1);
    }
  }

  function buildCodewords(bytes, version) {
    const spec = VERSION_M[version];
    const dataCw = spec[0];
    const ecPerBlock = spec[1];
    const g1Blocks = spec[2];
    const g1Data = spec[3];
    const g2Blocks = spec[4];
    const g2Data = spec[5];

    const bits = [];
    pushBits(bits, 0b0100, 4); // Byte mode
    pushBits(bits, bytes.length, version <= 9 ? 8 : 16);
    for (const b of bytes) pushBits(bits, b, 8);

    const maxBits = dataCw * 8;
    const termLen = Math.min(4, maxBits - bits.length);
    pushBits(bits, 0, termLen);
    while (bits.length % 8 !== 0) bits.push(0);

    const data = [];
    for (let i = 0; i < bits.length; i += 8) {
      let byte = 0;
      for (let j = 0; j < 8; j++) byte = (byte << 1) | bits[i + j];
      data.push(byte);
    }
    const pads = [0xec, 0x11];
    let p = 0;
    while (data.length < dataCw) {
      data.push(pads[p & 1]);
      p++;
    }

    const dataBlocks = [];
    const ecBlocks = [];
    let offset = 0;
    for (let i = 0; i < g1Blocks; i++) {
      const blk = data.slice(offset, offset + g1Data);
      offset += g1Data;
      dataBlocks.push(blk);
      ecBlocks.push(rsEncode(blk, ecPerBlock));
    }
    for (let i = 0; i < g2Blocks; i++) {
      const blk = data.slice(offset, offset + g2Data);
      offset += g2Data;
      dataBlocks.push(blk);
      ecBlocks.push(rsEncode(blk, ecPerBlock));
    }

    const interleaved = [];
    const maxDataLen = Math.max(...dataBlocks.map((b) => b.length));
    for (let i = 0; i < maxDataLen; i++) {
      for (const blk of dataBlocks) {
        if (i < blk.length) interleaved.push(blk[i]);
      }
    }
    for (let i = 0; i < ecPerBlock; i++) {
      for (const blk of ecBlocks) {
        if (i < blk.length) interleaved.push(blk[i]);
      }
    }

    return { interleaved, dataBlocks, ecBlocks };
  }

  function makeMatrix(size) {
    const mod = Array.from({ length: size }, () => new Uint8Array(size));
    const isFunc = Array.from({ length: size }, () => new Uint8Array(size));
    return { size, mod, isFunc };
  }

  function setFunc(m, r, c, val) {
    m.mod[r][c] = val ? 1 : 0;
    m.isFunc[r][c] = 1;
  }

  function placeFinder(m, top, left) {
    for (let r = -1; r <= 7; r++) {
      for (let c = -1; c <= 7; c++) {
        const rr = top + r;
        const cc = left + c;
        if (rr < 0 || rr >= m.size || cc < 0 || cc >= m.size) continue;
        const inOuter = r >= 0 && r <= 6 && c >= 0 && c <= 6;
        const onBorder = r === 0 || r === 6 || c === 0 || c === 6;
        const inCenter = r >= 2 && r <= 4 && c >= 2 && c <= 4;
        setFunc(m, rr, cc, inOuter && (onBorder || inCenter));
      }
    }
  }

  function placeAlignment(m, centerR, centerC) {
    for (let r = -2; r <= 2; r++) {
      for (let c = -2; c <= 2; c++) {
        const dark = Math.max(Math.abs(r), Math.abs(c)) !== 1;
        setFunc(m, centerR + r, centerC + c, dark);
      }
    }
  }

  function bchFormatBits(mask) {
    // ECC Level M = 00
    const data = (0b00 << 3) | (mask & 7);
    let rem = data << 10;
    const poly = 0x537;
    for (let i = 14; i >= 10; i--) {
      if ((rem >>> i) & 1) rem ^= poly << (i - 10);
    }
    return ((data << 10) | rem) ^ 0x5412;
  }

  function bchVersionBits(version) {
    let rem = version << 12;
    const poly = 0x1f25;
    for (let i = 17; i >= 12; i--) {
      if ((rem >>> i) & 1) rem ^= poly << (i - 12);
    }
    return (version << 12) | rem;
  }

  function reserveFormatAndVersion(m, version) {
    const s = m.size;
    for (let i = 0; i <= 8; i++) {
      if (i !== 6) {
        m.isFunc[8][i] = 1;
        m.isFunc[i][8] = 1;
      }
    }
    for (let i = 0; i < 8; i++) m.isFunc[8][s - 1 - i] = 1;
    for (let i = 0; i < 7; i++) m.isFunc[s - 1 - i][8] = 1;
    setFunc(m, s - 8, 8, true); // dark module

    if (version >= 7) {
      const bits = bchVersionBits(version);
      for (let i = 0; i < 18; i++) {
        const dark = ((bits >>> i) & 1) === 1;
        const a = Math.floor(i / 3);
        const b = i % 3;
        setFunc(m, s - 11 + b, a, dark);
        setFunc(m, a, s - 11 + b, dark);
      }
    }
  }

  function writeFormatBits(m, mask) {
    const s = m.size;
    const bits = bchFormatBits(mask);
    // Standard ISO/IEC 18004 placement (bits 0..14 LSB..MSB)
    for (let i = 0; i <= 5; i++) m.mod[i][8] = (bits >>> i) & 1;
    m.mod[7][8] = (bits >>> 6) & 1;
    m.mod[8][8] = (bits >>> 7) & 1;
    m.mod[8][7] = (bits >>> 8) & 1;
    for (let i = 9; i < 15; i++) m.mod[8][14 - i] = (bits >>> i) & 1;

    for (let i = 0; i < 8; i++) m.mod[8][s - 1 - i] = (bits >>> i) & 1;
    for (let i = 8; i < 15; i++) m.mod[s - 15 + i][8] = (bits >>> i) & 1;
    m.mod[s - 8][8] = 1;
  }

  function maskBit(mask, r, c) {
    switch (mask) {
      case 0: return (r + c) % 2 === 0;
      case 1: return r % 2 === 0;
      case 2: return c % 3 === 0;
      case 3: return (r + c) % 3 === 0;
      case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
      case 5: return ((r * c) % 2) + ((r * c) % 3) === 0;
      case 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
      case 7: return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
      default: return false;
    }
  }

  function placeData(m, codewords, remainderBits) {
    const s = m.size;
    const totalBits = codewords.length * 8 + remainderBits;
    let bitIdx = 0;
    let up = true;
    for (let right = s - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < s; vert++) {
        const r = up ? s - 1 - vert : vert;
        for (let j = 0; j < 2; j++) {
          const c = right - j;
          if (m.isFunc[r][c]) continue;
          let dark = 0;
          if (bitIdx < codewords.length * 8) {
            const cw = codewords[bitIdx >>> 3];
            dark = (cw >>> (7 - (bitIdx & 7))) & 1;
          } else if (bitIdx >= totalBits) {
            dark = 0;
          }
          m.mod[r][c] = dark;
          bitIdx++;
        }
      }
      up = !up;
    }
  }

  function applyMaskClone(base, mask) {
    const s = base.size;
    const out = makeMatrix(s);
    for (let r = 0; r < s; r++) {
      for (let c = 0; c < s; c++) {
        out.isFunc[r][c] = base.isFunc[r][c];
        const bit = base.mod[r][c];
        out.mod[r][c] = base.isFunc[r][c] ? bit : (bit ^ (maskBit(mask, r, c) ? 1 : 0));
      }
    }
    writeFormatBits(out, mask);
    return out;
  }

  function penaltyScore(m) {
    const s = m.size;
    let score = 0;

    // Rule 1: runs of 5+ same-color modules
    for (let r = 0; r < s; r++) {
      let run = 1;
      for (let c = 1; c < s; c++) {
        if (m.mod[r][c] === m.mod[r][c - 1]) {
          run++;
        } else {
          if (run >= 5) score += 3 + (run - 5);
          run = 1;
        }
      }
      if (run >= 5) score += 3 + (run - 5);
    }
    for (let c = 0; c < s; c++) {
      let run = 1;
      for (let r = 1; r < s; r++) {
        if (m.mod[r][c] === m.mod[r - 1][c]) {
          run++;
        } else {
          if (run >= 5) score += 3 + (run - 5);
          run = 1;
        }
      }
      if (run >= 5) score += 3 + (run - 5);
    }

    // Rule 2: 2x2 blocks
    for (let r = 0; r < s - 1; r++) {
      for (let c = 0; c < s - 1; c++) {
        const v = m.mod[r][c];
        if (v === m.mod[r][c + 1] && v === m.mod[r + 1][c] && v === m.mod[r + 1][c + 1]) {
          score += 3;
        }
      }
    }

    // Rule 3: finder-like patterns 1:1:3:1:1 with 4 light modules on either side
    const checkLine = (arr) => {
      for (let i = 0; i <= arr.length - 11; i++) {
        const a = arr;
        if (
          (a[i] === 1 && a[i + 1] === 0 && a[i + 2] === 1 && a[i + 3] === 1 && a[i + 4] === 1 && a[i + 5] === 0 && a[i + 6] === 1 &&
           a[i + 7] === 0 && a[i + 8] === 0 && a[i + 9] === 0 && a[i + 10] === 0) ||
          (a[i] === 0 && a[i + 1] === 0 && a[i + 2] === 0 && a[i + 3] === 0 &&
           a[i + 4] === 1 && a[i + 5] === 0 && a[i + 6] === 1 && a[i + 7] === 1 && a[i + 8] === 1 && a[i + 9] === 0 && a[i + 10] === 1)
        ) {
          score += 40;
        }
      }
    };
    const colBuf = new Uint8Array(s);
    for (let r = 0; r < s; r++) checkLine(m.mod[r]);
    for (let c = 0; c < s; c++) {
      for (let r = 0; r < s; r++) colBuf[r] = m.mod[r][c];
      checkLine(colBuf);
    }

    // Rule 4: dark module balance
    let dark = 0;
    for (let r = 0; r < s; r++) {
      for (let c = 0; c < s; c++) dark += m.mod[r][c];
    }
    const pct = (dark * 100) / (s * s);
    const k = Math.floor(Math.abs(pct - 50) / 5);
    score += k * 10;
    return score;
  }

  function encode(text) {
    const bytes = utf8Bytes(text);
    const version = chooseVersion(bytes.length);
    const spec = VERSION_M[version];
    const size = version * 4 + 17;
    const { interleaved, dataBlocks, ecBlocks } = buildCodewords(bytes, version);

    const base = makeMatrix(size);
    placeFinder(base, 0, 0);
    placeFinder(base, 0, size - 7);
    placeFinder(base, size - 7, 0);

    // Timing patterns
    for (let i = 8; i < size - 8; i++) {
      const dark = i % 2 === 0;
      setFunc(base, 6, i, dark);
      setFunc(base, i, 6, dark);
    }

    // Alignment patterns
    const coords = spec[6];
    for (const r of coords) {
      for (const c of coords) {
        if ((r === 6 && c === 6) || (r === 6 && c === size - 7) || (r === size - 7 && c === 6)) {
          continue;
        }
        placeAlignment(base, r, c);
      }
    }

    reserveFormatAndVersion(base, version);
    placeData(base, interleaved, spec[7]);

    let best = null;
    let bestScore = Infinity;
    let bestMask = 0;
    for (let mask = 0; mask < 8; mask++) {
      const cand = applyMaskClone(base, mask);
      const sc = penaltyScore(cand);
      if (sc < bestScore) {
        bestScore = sc;
        best = cand;
        bestMask = mask;
      }
    }

    return {
      version,
      size,
      mask: bestMask,
      modules: best.mod,
      dataBlocks,
      ecBlocks,
    };
  }

  function toSvg(text, opts = {}) {
    const margin = Number.isFinite(opts.margin) ? Math.max(0, Math.floor(opts.margin)) : 4;
    const fg = typeof opts.fg === "string" ? opts.fg : "#181512";
    const bg = typeof opts.bg === "string" ? opts.bg : "#ffffff";
    const label = typeof opts.label === "string" ? opts.label : "QR-код для оплаты";
    const safeLabel = label.replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));

    const qr = encode(text);
    const total = qr.size + margin * 2;
    let pathD = "";
    for (let r = 0; r < qr.size; r++) {
      const row = qr.modules[r];
      let c = 0;
      while (c < qr.size) {
        if (row[c]) {
          let run = 1;
          while (c + run < qr.size && row[c + run]) run++;
          pathD += `M${c + margin},${r + margin}h${run}v1h-${run}z`;
          c += run;
        } else {
          c++;
        }
      }
    }
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" shape-rendering="crispEdges" role="img" aria-label="${safeLabel}"><rect width="${total}" height="${total}" fill="${bg}"/><path d="${pathD}" fill="${fg}"/></svg>`;
  }

  const api = { toSvg, _encode: encode, _gfMul: gfMul, _GF_EXP: GF_EXP };
  if (root) root.ZHORA_QR = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
