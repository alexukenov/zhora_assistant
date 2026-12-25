import * as THREE from "./vendor/three.module.js";

const canvas = document.getElementById("stage3d");
const reducedMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");

function createFallbackController() {
  document.documentElement.classList.add("no-webgl");
  window.ZhoraScene = {
    active: false,
    setKidsMode() {},
    triggerPulse() {},
    setMusicMood() {},
    setPaused() {},
    renderNow() {},
  };
}

if (!canvas) {
  createFallbackController();
} else {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: true,
      powerPreference: "high-performance",
    });
  } catch {
    renderer = null;
  }

  if (!renderer) {
    createFallbackController();
  } else {
    initScene(renderer);
  }
}

function initScene(renderer) {
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.16;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.setClearColor(0x000000, 0);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(34, 1, 0.1, 60);
  camera.position.set(0, 0.92, 5.15);

  // ------------------------------------------------------------
  // Procedural Studio Environment Map (PMREMGenerator)
  // ------------------------------------------------------------
  function buildStudioEnvironment() {
    const pmrem = new THREE.PMREMGenerator(renderer);
    pmrem.compileEquirectangularShader();

    const envScene = new THREE.Scene();
    envScene.background = new THREE.Color(0x0c0b0a);

    const panelGeo = new THREE.PlaneGeometry(1, 1);
    const disposables = [panelGeo];

    const addPanel = (color, intensity, pos, scale, rot) => {
      const mat = new THREE.MeshBasicMaterial({
        color: new THREE.Color(color).multiplyScalar(intensity),
        side: THREE.DoubleSide,
      });
      disposables.push(mat);
      const mesh = new THREE.Mesh(panelGeo, mat);
      mesh.position.set(pos[0], pos[1], pos[2]);
      mesh.scale.set(scale[0], scale[1], 1);
      mesh.rotation.set(rot[0], rot[1], rot[2]);
      envScene.add(mesh);
    };

    // Soft warm studio key softbox
    addPanel(0xffe1c2, 3.8, [6.2, 4.4, 3.4], [5.8, 3.8], [0.25, -1.0, 0]);
    // Cool slate-cyan rim softbox
    addPanel(0x9bd7ee, 3.2, [-6.4, 3.2, -2.8], [5.4, 3.6], [0.15, 0.92, 0]);
    // Overhead soft diffused ceiling strip
    addPanel(0xf5eee6, 2.4, [0, 7.2, 1.5], [7.2, 2.8], [Math.PI * 0.5, 0, 0]);
    // Subtle low warm desk bounce
    addPanel(0x885c38, 1.0, [0, -5.0, 2.5], [9.0, 5.0], [-Math.PI * 0.5, 0, 0]);

    const envRT = pmrem.fromScene(envScene, 0.045);
    scene.environment = envRT.texture;

    disposables.forEach((d) => d.dispose());
    pmrem.dispose();
  }
  buildStudioEnvironment();

  // ------------------------------------------------------------
  // Procedural Coarse Diamond-Knit Acoustic Fabric Texture
  // (authentic knitted mesh look like smart speakers)
  // ------------------------------------------------------------
  function createAcousticMeshTextures() {
    const size = 256;
    const albedoC = document.createElement("canvas");
    albedoC.width = size;
    albedoC.height = size;
    const aCtx = albedoC.getContext("2d");

    const bumpC = document.createElement("canvas");
    bumpC.width = size;
    bumpC.height = size;
    const bCtx = bumpC.getContext("2d");

    const roughC = document.createElement("canvas");
    roughC.width = size;
    roughC.height = size;
    const rCtx = roughC.getContext("2d");

    // Deep dark acoustic pores background
    aCtx.fillStyle = "#111013";
    aCtx.fillRect(0, 0, size, size);
    bCtx.fillStyle = "#1a1a1a";
    bCtx.fillRect(0, 0, size, size);
    rCtx.fillStyle = "#efefef";
    rCtx.fillRect(0, 0, size, size);

    const cell = 16;
    for (let y = -cell; y < size + cell; y += cell) {
      for (let x = -cell; x < size + cell; x += cell) {
        const offset = ((Math.floor(y / cell)) % 2 === 0) ? 0 : cell * 0.5;
        const cx = x + offset;
        const cy = y;
        const jit = ((Math.sin(cx * 12.9898 + cy * 78.233) * 43758.5453) % 1 + 1) % 1;

        // Knitted graphite diagonal strand A
        aCtx.strokeStyle = `rgb(${54 + Math.floor(jit * 16)},${52 + Math.floor(jit * 15)},${58 + Math.floor(jit * 17)})`;
        aCtx.lineWidth = 4.2;
        aCtx.lineCap = "round";
        aCtx.beginPath();
        aCtx.moveTo(cx - cell * 0.42, cy - cell * 0.36);
        aCtx.lineTo(cx + cell * 0.42, cy + cell * 0.36);
        aCtx.stroke();

        // Knitted graphite diagonal strand B (slightly darker for depth)
        aCtx.strokeStyle = `rgb(${44 + Math.floor(jit * 14)},${43 + Math.floor(jit * 14)},${48 + Math.floor(jit * 15)})`;
        aCtx.lineWidth = 3.6;
        aCtx.beginPath();
        aCtx.moveTo(cx + cell * 0.42, cy - cell * 0.36);
        aCtx.lineTo(cx - cell * 0.42, cy + cell * 0.36);
        aCtx.stroke();

        // Highlight yarn crown on bump
        bCtx.strokeStyle = "#d8d8d8";
        bCtx.lineWidth = 4.4;
        bCtx.lineCap = "round";
        bCtx.beginPath();
        bCtx.moveTo(cx - cell * 0.4, cy - cell * 0.35);
        bCtx.lineTo(cx + cell * 0.4, cy + cell * 0.35);
        bCtx.stroke();

        bCtx.strokeStyle = "#aeaeae";
        bCtx.lineWidth = 3.6;
        bCtx.beginPath();
        bCtx.moveTo(cx + cell * 0.4, cy - cell * 0.35);
        bCtx.lineTo(cx - cell * 0.4, cy + cell * 0.35);
        bCtx.stroke();

        // Pore indentation
        bCtx.fillStyle = "#080808";
        bCtx.beginPath();
        bCtx.arc(cx, cy + cell * 0.42, 3.0, 0, Math.PI * 2);
        bCtx.fill();

        // Slightly softer yarn sheen roughness
        rCtx.strokeStyle = "#bdbdbd";
        rCtx.lineWidth = 4.2;
        rCtx.beginPath();
        rCtx.moveTo(cx - cell * 0.4, cy - cell * 0.35);
        rCtx.lineTo(cx + cell * 0.4, cy + cell * 0.35);
        rCtx.stroke();
      }
    }

    const albedoTex = new THREE.CanvasTexture(albedoC);
    albedoTex.colorSpace = THREE.SRGBColorSpace;
    albedoTex.wrapS = THREE.RepeatWrapping;
    albedoTex.wrapT = THREE.RepeatWrapping;
    albedoTex.repeat.set(9.5, 2.5);
    albedoTex.anisotropy = 4;

    const bumpTex = new THREE.CanvasTexture(bumpC);
    bumpTex.wrapS = THREE.RepeatWrapping;
    bumpTex.wrapT = THREE.RepeatWrapping;
    bumpTex.repeat.set(9.5, 2.5);
    bumpTex.anisotropy = 4;

    const roughTex = new THREE.CanvasTexture(roughC);
    roughTex.wrapS = THREE.RepeatWrapping;
    roughTex.wrapT = THREE.RepeatWrapping;
    roughTex.repeat.set(9.5, 2.5);

    return { albedoTex, bumpTex, roughTex };
  }

  // ------------------------------------------------------------
  // Procedural Matte Soft-Touch Top Cap Texture (-, +, mic holes, vent slots)
  // ------------------------------------------------------------
  function createTopCapTextures() {
    const size = 512;
    const c = document.createElement("canvas");
    c.width = size;
    c.height = size;
    const ctx = c.getContext("2d");

    const b = document.createElement("canvas");
    b.width = size;
    b.height = size;
    const bCtx = b.getContext("2d");

    const mid = size * 0.5;

    ctx.fillStyle = "#242329";
    ctx.fillRect(0, 0, size, size);
    bCtx.fillStyle = "#a0a0a0";
    bCtx.fillRect(0, 0, size, size);

    // Subtle soft-touch matte radial variation
    const grad = ctx.createRadialGradient(mid, mid, 20, mid, mid, mid * 0.96);
    grad.addColorStop(0, "rgba(255,255,255,0.025)");
    grad.addColorStop(0.85, "rgba(0,0,0,0.04)");
    grad.addColorStop(1, "rgba(0,0,0,0.14)");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, size, size);

    // Outer acoustic micro-perforation ring (like classic smart speakers)
    const slots = 72;
    for (let i = 0; i < slots; i++) {
      const a = (i / slots) * Math.PI * 2;
      const r1 = mid * 0.855;
      const r2 = mid * 0.91;
      ctx.strokeStyle = "#0e0d10";
      ctx.lineWidth = 3.5;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(mid + Math.cos(a) * r1, mid + Math.sin(a) * r1);
      ctx.lineTo(mid + Math.cos(a) * r2, mid + Math.sin(a) * r2);
      ctx.stroke();

      bCtx.strokeStyle = "#181818";
      bCtx.lineWidth = 4;
      bCtx.lineCap = "round";
      bCtx.beginPath();
      bCtx.moveTo(mid + Math.cos(a) * r1, mid + Math.sin(a) * r1);
      bCtx.lineTo(mid + Math.cos(a) * r2, mid + Math.sin(a) * r2);
      bCtx.stroke();
    }

    // 4 tiny recessed microphone pinholes
    const micR = mid * 0.56;
    [0.25, 0.75, 1.25, 1.75].forEach((m) => {
      const a = m * Math.PI;
      const mx = mid + Math.cos(a) * micR;
      const my = mid + Math.sin(a) * micR;
      ctx.fillStyle = "#09090b";
      ctx.beginPath();
      ctx.arc(mx, my, 4.25, 0, Math.PI * 2);
      ctx.fill();

      bCtx.fillStyle = "#121212";
      bCtx.beginPath();
      bCtx.arc(mx, my, 5, 0, Math.PI * 2);
      bCtx.fill();
    });

    // Subtle debossed '-' (left) and '+' (right) volume touch icons
    ctx.strokeStyle = "rgba(235, 228, 220, 0.34)";
    ctx.lineWidth = 4.5;
    ctx.lineCap = "round";

    // Minus
    const leftX = mid - mid * 0.48;
    ctx.beginPath();
    ctx.moveTo(leftX - 15, mid);
    ctx.lineTo(leftX + 15, mid);
    ctx.stroke();

    // Plus
    const rightX = mid + mid * 0.48;
    ctx.beginPath();
    ctx.moveTo(rightX - 15, mid);
    ctx.lineTo(rightX + 15, mid);
    ctx.moveTo(rightX, mid - 15);
    ctx.lineTo(rightX, mid + 15);
    ctx.stroke();

    const topMap = new THREE.CanvasTexture(c);
    topMap.colorSpace = THREE.SRGBColorSpace;
    topMap.anisotropy = 4;

    const topBump = new THREE.CanvasTexture(b);
    topBump.anisotropy = 4;

    return { topMap, topBump };
  }

  const { albedoTex, bumpTex, roughTex } = createAcousticMeshTextures();
  const { topMap, topBump } = createTopCapTextures();

  // ------------------------------------------------------------
  // Lighting Rig (studio product shot lighting)
  // ------------------------------------------------------------
  const ambientLight = new THREE.AmbientLight(0x363230, 1.05);
  scene.add(ambientLight);

  const keyLight = new THREE.DirectionalLight(0xffe7cd, 2.5);
  keyLight.position.set(4.2, 5.2, 4.4);
  scene.add(keyLight);

  const frontFill = new THREE.DirectionalLight(0xd8e0e8, 0.85);
  frontFill.position.set(-2.5, 1.2, 5.0);
  scene.add(frontFill);

  const rimLight = new THREE.PointLight(0x88cceb, 4.4, 16, 1.4);
  rimLight.position.set(-3.8, 2.6, -2.8);
  scene.add(rimLight);

  const warmBounce = new THREE.PointLight(0xea8f38, 2.6, 12, 1.5);
  warmBounce.position.set(3.4, -1.2, 2.8);
  scene.add(warmBounce);

  const haloLight = new THREE.PointLight(0xff8e1a, 2.8, 6.8, 1.6);
  haloLight.position.set(0, 0.85, 0.25);

  // ------------------------------------------------------------
  // Compact Realistic Smart Speaker Assembly
  // (inspired by stout cylindrical smart speakers: r = 0.86, h = 1.22)
  // ------------------------------------------------------------
  const speakerGroup = new THREE.Group();
  scene.add(speakerGroup);
  speakerGroup.add(haloLight);

  // Grounded studio contact shadow & subtle ambient glow beneath speaker
  const floorUniforms = {
    uKidsMix: { value: 0 },
    uPulse: { value: 0 },
  };
  const floorGeo = new THREE.PlaneGeometry(5.2, 5.2);
  const floorMat = new THREE.ShaderMaterial({
    uniforms: floorUniforms,
    transparent: true,
    depthWrite: false,
    vertexShader: /* glsl */ `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uKidsMix;
      uniform float uPulse;
      varying vec2 vUv;
      void main() {
        float d = length(vUv - 0.5) * 2.0;
        float glow = exp(-d * d * 5.2);
        vec3 amber = vec3(0.88, 0.50, 0.18);
        vec3 cyan = vec3(0.24, 0.80, 0.96);
        vec3 tint = mix(amber, cyan, uKidsMix);
        float alpha = glow * (0.20 + uPulse * 0.12);
        gl_FragColor = vec4(tint, alpha * smoothstep(1.0, 0.45, d));
      }
    `,
  });
  const floorDisc = new THREE.Mesh(floorGeo, floorMat);
  floorDisc.rotation.x = -Math.PI * 0.5;
  floorDisc.position.y = -0.66;
  speakerGroup.add(floorDisc);

  // 1) Lower Matte Soft-Touch Polymer Base (like portable smart speaker dock)
  const basePoints = [
    new THREE.Vector2(0.0, -0.62),
    new THREE.Vector2(0.60, -0.62),
    new THREE.Vector2(0.73, -0.58),
    new THREE.Vector2(0.81, -0.50),
    new THREE.Vector2(0.855, -0.38),
    new THREE.Vector2(0.865, -0.27),
    new THREE.Vector2(0.83, -0.27),
    new THREE.Vector2(0.83, -0.24),
    new THREE.Vector2(0.0, -0.24),
  ];
  const baseGeo = new THREE.LatheGeometry(basePoints, 96);
  const polymerBaseMat = new THREE.MeshPhysicalMaterial({
    color: 0x26252a,
    roughness: 0.58,
    metalness: 0.10,
    clearcoat: 0.12,
    clearcoatRoughness: 0.55,
  });
  const baseMesh = new THREE.Mesh(baseGeo, polymerBaseMat);
  speakerGroup.add(baseMesh);

  // Subtle front base button + 4 tiny pin indicator dots (neutral, non-branded)
  const dotGeo = new THREE.SphereGeometry(0.013, 12, 12);
  const dotMat = new THREE.MeshBasicMaterial({ color: 0xeae4dc });
  [-0.12, -0.04, 0.04, 0.12].forEach((dx) => {
    const d = new THREE.Mesh(dotGeo, dotMat);
    const z = Math.sqrt(Math.max(0.01, 0.862 * 0.862 - dx * dx));
    d.position.set(dx, -0.38, z);
    speakerGroup.add(d);
  });

  const baseBtnRingGeo = new THREE.TorusGeometry(0.052, 0.0045, 10, 32);
  const baseBtnRingMat = new THREE.MeshStandardMaterial({
    color: 0x161518,
    roughness: 0.5,
    metalness: 0.25,
  });
  const baseBtnRing = new THREE.Mesh(baseBtnRingGeo, baseBtnRingMat);
  baseBtnRing.position.set(0, -0.49, 0.822);
  baseBtnRing.rotation.x = 0.22;
  speakerGroup.add(baseBtnRing);

  // 2) Hollow Bold Woven Acoustic Fabric Body (y = -0.27 to +0.49, r = 0.86)
  const fabricWallPoints = [
    new THREE.Vector2(0.75, -0.26),
    new THREE.Vector2(0.84, -0.26),
    new THREE.Vector2(0.86, -0.20),
    new THREE.Vector2(0.86, 0.44),
    new THREE.Vector2(0.848, 0.49),
    new THREE.Vector2(0.75, 0.49),
    new THREE.Vector2(0.74, -0.20),
    new THREE.Vector2(0.0, -0.20),
  ];
  const fabricGeo = new THREE.LatheGeometry(fabricWallPoints, 96);
  const fabricMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    map: albedoTex,
    bumpMap: bumpTex,
    bumpScale: 0.036,
    roughnessMap: roughTex,
    roughness: 0.92,
    metalness: 0.05,
    sheen: 0.35,
    sheenColor: new THREE.Color(0x6e6a70),
    sheenRoughness: 0.72,
  });
  const fabricMesh = new THREE.Mesh(fabricGeo, fabricMat);
  speakerGroup.add(fabricMesh);

  // Subtle recessed dark open neck collar right below the top glowing LED ring
  const neckGeo = new THREE.CylinderGeometry(0.818, 0.83, 0.08, 96, 1, true);
  const neckMat = new THREE.MeshStandardMaterial({
    color: 0x100f12,
    roughness: 0.52,
    metalness: 0.28,
    side: THREE.DoubleSide,
  });
  const neckMesh = new THREE.Mesh(neckGeo, neckMat);
  neckMesh.position.y = 0.51;
  speakerGroup.add(neckMesh);

  // Subtle dark machined inner rim bevel framing the open hardware chamber
  const chamberRimGeo = new THREE.TorusGeometry(0.75, 0.015, 12, 72);
  const chamberRimMat = new THREE.MeshStandardMaterial({
    color: 0x1d1b1f,
    roughness: 0.42,
    metalness: 0.58,
  });
  const chamberRim = new THREE.Mesh(chamberRimGeo, chamberRimMat);
  chamberRim.rotation.x = Math.PI * 0.5;
  chamberRim.position.y = 0.49;
  speakerGroup.add(chamberRim);

  // ------------------------------------------------------------
  // Signature Front LED Dot-Matrix Display Shining Through Fabric
  // ------------------------------------------------------------
  const ledCanvas = document.createElement("canvas");
  ledCanvas.width = 420;
  ledCanvas.height = 140;
  const ledCtx = ledCanvas.getContext("2d");

  const ledTex = new THREE.CanvasTexture(ledCanvas);
  ledTex.colorSpace = THREE.SRGBColorSpace;
  ledTex.minFilter = THREE.LinearFilter;
  ledTex.magFilter = THREE.LinearFilter;

  const ledGeo = new THREE.CylinderGeometry(0.870, 0.870, 0.36, 48, 1, true, -0.68, 1.36);
  const ledMat = new THREE.MeshBasicMaterial({
    map: ledTex,
    transparent: true,
    opacity: 0.96,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  const ledDisplayMesh = new THREE.Mesh(ledGeo, ledMat);
  ledDisplayMesh.position.y = 0.14;
  speakerGroup.add(ledDisplayMesh);

  // 5x7 crisp pixel font bitmaps for authentic round-LED matrix digits & symbols
  const PIX_FONT = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    ":": ["0", "0", "1", "0", "1", "0", "0"],
    " ": ["0", "0", "0", "0", "0", "0", "0"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
  };

  function drawLedDot(gx, gy, cols, rows, color, alpha = 1) {
    const padX = 24;
    const padY = 18;
    const usableW = ledCanvas.width - padX * 2;
    const usableH = ledCanvas.height - padY * 2;
    const stepX = usableW / cols;
    const stepY = usableH / rows;
    const x = padX + (gx + 0.5) * stepX;
    const y = padY + (gy + 0.5) * stepY;
    const r = Math.min(stepX, stepY) * 0.34;

    ledCtx.save();
    ledCtx.globalAlpha = alpha;
    // Soft bloom halo through fabric
    ledCtx.fillStyle = color;
    ledCtx.shadowColor = color;
    ledCtx.shadowBlur = 9;
    ledCtx.beginPath();
    ledCtx.arc(x, y, r, 0, Math.PI * 2);
    ledCtx.fill();
    ledCtx.restore();
  }

  function drawPixText(str, color, startCol, rows, cols, yOffset = 1) {
    let cx = startCol;
    for (const ch of str) {
      const glyph = PIX_FONT[ch];
      if (!glyph) {
        cx += 2;
        continue;
      }
      const w = glyph[0].length;
      for (let ry = 0; ry < glyph.length; ry++) {
        for (let rx = 0; rx < w; rx++) {
          if (glyph[ry][rx] === "1") {
            drawLedDot(cx + rx, ry + yOffset, cols, rows, color, 0.96);
          }
        }
      }
      cx += w + 2;
    }
  }

  let lastLedDraw = -1;
  function updateLedDisplay(t, mode, energy, tempo, isKids, pulse) {
    if (lastLedDraw >= 0 && t - lastLedDraw < 0.06) return;
    lastLedDraw = t;

    ledCtx.clearRect(0, 0, ledCanvas.width, ledCanvas.height);

    const whiteLED = "#f4f6fb";
    const amberLED = "#ffad4f";
    const cyanLED = "#6ce4ff";
    const mainColor = isKids ? cyanLED : whiteLED;

    const cols = 31;
    const rows = 9;

    if (mode === "clock") {
      const now = new Date();
      const hh = String(now.getHours()).padStart(2, "0");
      const mm = String(now.getMinutes()).padStart(2, "0");
      const colonOn = Math.floor(t * 1.2) % 2 === 0;
      const label = colonOn ? `${hh}:${mm}` : `${hh} ${mm}`;
      drawPixText(label, mainColor, 3, rows, cols, 1);
    } else if (mode === "dialogue") {
      const colAccent = isKids ? cyanLED : amberLED;
      for (let i = 0; i < 13; i++) {
        const x = 3 + i * 2;
        const centerWeight = 1.0 - Math.abs(i - 6) / 7.2;
        const wave = 0.5 + 0.5 * Math.sin(t * 7.5 + i * 0.95);
        const h = Math.max(1, Math.round((1 + (wave * 3.1 + pulse * 1.6) * centerWeight)));
        const cy = 4;
        for (let dy = -Math.floor(h / 2); dy <= Math.floor(h / 2); dy++) {
          drawLedDot(x, cy + dy, cols, rows, dy === 0 ? whiteLED : colAccent, 0.95);
        }
      }
    } else if (mode === "music") {
      const colAccent = isKids ? cyanLED : amberLED;
      for (let b = 0; b < 9; b++) {
        const x = 3 + b * 3;
        const osc = 0.5 + 0.5 * Math.sin(t * (4.0 + tempo * 3.2) + b * 1.15);
        const osc2 = 0.5 + 0.5 * Math.cos(t * (2.6 + tempo * 1.8) - b * 0.7);
        const level = Math.max(1, Math.min(7, Math.round(1.5 + (osc * 0.65 + osc2 * 0.35) * (3.2 + energy * 3.0))));
        for (let ry = 0; ry < level; ry++) {
          const y = 7 - ry;
          const isTop = ry >= level - 1;
          drawLedDot(x, y, cols, rows, isTop ? whiteLED : colAccent, 0.94);
          drawLedDot(x + 1, y, cols, rows, isTop ? whiteLED : colAccent, 0.94);
        }
      }
    } else if (mode === "kids") {
      // Friendly glowing smiling pixel eyes ^ ^
      const blink = (t % 4.5) > 4.35;
      if (blink) {
        for (let x = 6; x <= 10; x++) drawLedDot(x, 4, cols, rows, cyanLED, 0.95);
        for (let x = 20; x <= 24; x++) drawLedDot(x, 4, cols, rows, cyanLED, 0.95);
      } else {
        const eyePts = [
          [6, 5], [7, 4], [8, 3], [9, 4], [10, 5],
          [20, 5], [21, 4], [22, 3], [23, 4], [24, 5],
        ];
        eyePts.forEach(([ex, ey]) => drawLedDot(ex, ey, cols, rows, cyanLED, 0.98));
      }
      // Little warm smile arc
      [[13, 6], [14, 7], [15, 7], [16, 7], [17, 6]].forEach(([sx, sy]) =>
        drawLedDot(sx, sy, cols, rows, whiteLED, 0.85)
      );
    } else if (mode === "core") {
      drawPixText("24/7", isKids ? cyanLED : amberLED, 3, rows, cols, 1);
    }

    ledTex.needsUpdate = true;
  }

  // ------------------------------------------------------------
  // Internal Autonomous Brain Core (hidden inside cavity until Act 4!)
  // ------------------------------------------------------------
  const coreGroup = new THREE.Group();
  coreGroup.position.y = -0.16;
  coreGroup.visible = false;
  speakerGroup.add(coreGroup);

  const pcbMat = new THREE.MeshPhysicalMaterial({
    color: 0x101311,
    roughness: 0.42,
    metalness: 0.38,
    clearcoat: 0.5,
  });
  const pcbGeo = new THREE.CylinderGeometry(0.66, 0.68, 0.055, 48);
  const pcbMesh = new THREE.Mesh(pcbGeo, pcbMat);
  coreGroup.add(pcbMesh);

  const copperUniforms = {
    uKidsMix: { value: 0 },
    uTime: { value: 0 },
    uCoreGlow: { value: 0.25 },
  };
  const copperRingMat = new THREE.ShaderMaterial({
    uniforms: copperUniforms,
    transparent: true,
    vertexShader: /* glsl */ `
      varying vec3 vPos;
      void main() {
        vPos = position;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uKidsMix;
      uniform float uTime;
      uniform float uCoreGlow;
      varying vec3 vPos;
      void main() {
        float ang = atan(vPos.y, vPos.x);
        float trace = 0.55 + 0.45 * sin(ang * 6.0 - uTime * 2.2);
        vec3 amber = vec3(0.96, 0.52, 0.14);
        vec3 cyan = vec3(0.28, 0.84, 0.98);
        vec3 col = mix(amber, cyan, uKidsMix) * (0.65 + trace * 1.1) * (0.45 + uCoreGlow * 1.25);
        gl_FragColor = vec4(col, 0.9);
      }
    `,
  });

  [0.56, 0.42, 0.28].forEach((r, idx) => {
    const tGeo = new THREE.TorusGeometry(r, idx === 0 ? 0.01 : 0.007, 12, 72);
    const tMesh = new THREE.Mesh(tGeo, copperRingMat);
    tMesh.rotation.x = Math.PI * 0.5;
    tMesh.position.y = 0.032;
    coreGroup.add(tMesh);
  });

  const neuralCrystalGroup = new THREE.Group();
  neuralCrystalGroup.position.y = 0.34;
  coreGroup.add(neuralCrystalGroup);

  const outerCrystalGeo = new THREE.SphereGeometry(0.17, 64, 48);
  const outerCrystalMat = new THREE.MeshPhysicalMaterial({
    color: 0xffe6c8,
    metalness: 0.10,
    roughness: 0.05,
    clearcoat: 1.0,
    clearcoatRoughness: 0.04,
    envMapIntensity: 2.1,
    transparent: true,
    opacity: 0.56,
    depthWrite: false,
  });
  const outerCrystal = new THREE.Mesh(outerCrystalGeo, outerCrystalMat);
  neuralCrystalGroup.add(outerCrystal);

  const innerCoreGeo = new THREE.SphereGeometry(0.085, 32, 24);
  const innerCoreMat = new THREE.MeshBasicMaterial({ color: 0xff9a2e });
  const innerCoreMesh = new THREE.Mesh(innerCoreGeo, innerCoreMat);
  neuralCrystalGroup.add(innerCoreMesh);

  const gimbalGeoA = new THREE.TorusGeometry(0.26, 0.008, 12, 64);
  const gimbalMat = new THREE.MeshStandardMaterial({
    color: 0xe6c39a,
    metalness: 0.92,
    roughness: 0.2,
  });
  const gimbalA = new THREE.Mesh(gimbalGeoA, gimbalMat);
  gimbalA.rotation.x = 0.9;
  neuralCrystalGroup.add(gimbalA);

  const gimbalGeoB = new THREE.TorusGeometry(0.30, 0.006, 12, 64);
  const gimbalB = new THREE.Mesh(gimbalGeoB, copperRingMat);
  gimbalB.rotation.y = 0.7;
  gimbalB.rotation.x = 0.55;
  neuralCrystalGroup.add(gimbalB);

  // ------------------------------------------------------------
  // Slim Under-Lid Glowing LED Strip + Matte Soft-Touch Flat Top Deck
  // ------------------------------------------------------------
  const haloUniforms = {
    uTime: { value: 0 },
    uKidsMix: { value: 0 },
    uPulse: { value: 0 },
    uMusicEnergy: { value: 0.35 },
    uTempo: { value: 1.0 },
    uHueShift: { value: 0 },
  };
  const haloMat = new THREE.ShaderMaterial({
    uniforms: haloUniforms,
    transparent: true,
    vertexShader: /* glsl */ `
      varying vec3 vLocal;
      void main() {
        vLocal = position;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uTime;
      uniform float uKidsMix;
      uniform float uPulse;
      uniform float uMusicEnergy;
      uniform float uTempo;
      uniform float uHueShift;
      varying vec3 vLocal;

      void main() {
        float ang = atan(vLocal.y, vLocal.x);
        float t = uTime * (1.25 + uTempo * 0.65);
        float waveA = 0.5 + 0.5 * sin(ang * 2.0 + t);
        float waveB = 0.5 + 0.5 * cos(ang * 3.0 - t * 0.8);
        float breath = 0.78 + 0.22 * sin(uTime * 1.35);
        float plasma = 0.45 + 0.45 * waveA + 0.3 * waveB * (0.4 + uMusicEnergy);

        vec3 amberA = vec3(1.00, 0.38, 0.04);
        vec3 amberB = vec3(1.00, 0.66, 0.18);
        vec3 moodCool = vec3(0.28, 0.72, 0.96);
        vec3 kidsA = vec3(0.10, 0.72, 0.96);
        vec3 kidsB = vec3(0.46, 0.92, 1.00);

        vec3 warmCol = mix(amberA, amberB, waveA);
        warmCol = mix(warmCol, moodCool, clamp(uHueShift, 0.0, 1.0) * 0.55);
        vec3 kidsCol = mix(kidsA, kidsB, waveB);
        vec3 finalCol = mix(warmCol, kidsCol, uKidsMix);

        float intensity = (0.78 + plasma * 0.42 + uPulse * 0.9) * breath;
        gl_FragColor = vec4(finalCol * intensity, 0.98);
      }
    `,
  });

  // Under-lid slim recessed glowing ring (like Photo 3)
  const underLidHaloGeo = new THREE.TorusGeometry(0.838, 0.022, 20, 112);
  const underLidHalo = new THREE.Mesh(underLidHaloGeo, haloMat);
  underLidHalo.rotation.x = Math.PI * 0.5;
  underLidHalo.position.y = 0.502;
  speakerGroup.add(underLidHalo);

  // Separable Matte Soft-Touch Top Cap (levitates in Act 4!)
  const topCapGroup = new THREE.Group();
  topCapGroup.position.y = 0.545;
  speakerGroup.add(topCapGroup);

  const capSideMat = new THREE.MeshPhysicalMaterial({
    color: 0x222126,
    roughness: 0.54,
    metalness: 0.12,
    clearcoat: 0.08,
  });
  const capFaceMat = new THREE.MeshPhysicalMaterial({
    color: 0xffffff,
    map: topMap,
    bumpMap: topBump,
    bumpScale: 0.015,
    roughness: 0.60,
    metalness: 0.08,
    clearcoat: 0.08,
  });

  const capGeo = new THREE.CylinderGeometry(0.865, 0.870, 0.056, 96);
  const capMesh = new THREE.Mesh(capGeo, [capSideMat, capFaceMat, capSideMat]);
  topCapGroup.add(capMesh);

  // Minimalist original glowing center touch ring on top cap (NOT a triangle!)
  const centerTouchRingGeo = new THREE.TorusGeometry(0.115, 0.017, 16, 64);
  const centerTouchRing = new THREE.Mesh(centerTouchRingGeo, haloMat);
  centerTouchRing.rotation.x = Math.PI * 0.5;
  centerTouchRing.position.y = 0.030;
  topCapGroup.add(centerTouchRing);

  // ------------------------------------------------------------
  // Expanding Acoustic Pulse Ring (only fires on click!)
  // ------------------------------------------------------------
  const pulseRingUniforms = {
    uProgress: { value: 1.0 },
    uColor: { value: new THREE.Color(0xff9426) },
  };
  const pulseRingGeo = new THREE.TorusGeometry(0.88, 0.016, 12, 96);
  const pulseRingMat = new THREE.ShaderMaterial({
    uniforms: pulseRingUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      void main() {
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uProgress;
      uniform vec3 uColor;
      void main() {
        float fade = pow(max(1.0 - uProgress, 0.0), 1.8) * smoothstep(0.0, 0.08, uProgress);
        gl_FragColor = vec4(uColor * 1.6, fade * 0.82);
      }
    `,
  });
  const pulseRingMesh = new THREE.Mesh(pulseRingGeo, pulseRingMat);
  pulseRingMesh.rotation.x = Math.PI * 0.5;
  pulseRingMesh.position.y = 0.52;
  pulseRingMesh.visible = false;
  speakerGroup.add(pulseRingMesh);

  // ------------------------------------------------------------
  // Sculptural Acoustic Fresnel Ribbons (ONLY visible in Act 2: Music!)
  // ------------------------------------------------------------
  const musicGroup = new THREE.Group();
  musicGroup.visible = false;
  speakerGroup.add(musicGroup);

  const ribbonUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0.0 },
    uEnergy: { value: 0.45 },
    uTempo: { value: 1.0 },
    uHueShift: { value: 0.0 },
    uKidsMix: { value: 0.0 },
  };

  const ribbonMat = new THREE.ShaderMaterial({
    uniforms: ribbonUniforms,
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      uniform float uTime;
      uniform float uEnergy;
      uniform float uTempo;
      varying vec2 vUv;
      varying vec3 vNormalV;
      varying vec3 vViewPos;

      void main() {
        vUv = uv;
        vec3 p = position;
        float t = uTime * (0.9 + uTempo * 0.7);
        float amp = (0.045 + uEnergy * 0.075);
        p.y += sin(uv.x * 18.84 + t) * amp;
        p.x += cos(uv.x * 12.56 - t * 0.8) * (amp * 0.45);

        vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
        vViewPos = -mvPos.xyz;
        vNormalV = normalize(normalMatrix * normal);
        gl_Position = projectionMatrix * mvPos;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uTime;
      uniform float uPresence;
      uniform float uEnergy;
      uniform float uHueShift;
      uniform float uKidsMix;
      varying vec2 vUv;
      varying vec3 vNormalV;
      varying vec3 vViewPos;

      void main() {
        vec3 viewDir = normalize(vViewPos);
        float fresnel = pow(max(1.0 - abs(dot(normalize(vNormalV), viewDir)), 0.0), 1.6);
        float edgeFade = sin(vUv.x * 3.14159265);
        float pulse = 0.55 + 0.45 * sin(vUv.x * 24.0 - uTime * 2.6);

        vec3 amber = vec3(1.0, 0.52, 0.14);
        vec3 gold = vec3(1.0, 0.78, 0.42);
        vec3 indigoCyan = vec3(0.28, 0.76, 0.98);
        vec3 kidsPearl = vec3(0.56, 0.90, 1.0);

        vec3 base = mix(amber, gold, vUv.x);
        base = mix(base, indigoCyan, clamp(uHueShift + sin(vUv.x * 6.283 + uTime * 0.35) * 0.25, 0.0, 1.0) * 0.75);
        base = mix(base, kidsPearl, uKidsMix * 0.78);

        float alpha = (0.28 + fresnel * 0.92) * edgeFade * (0.45 + pulse * 0.55) * uPresence;
        gl_FragColor = vec4(base * (1.05 + uEnergy * 0.7), alpha * 0.8);
      }
    `,
  });

  const ribbonSpecs = [
    { radius: 1.32, turns: 1.25, yAmp: 0.40, tiltX: 0.28, tiltZ: -0.22, tube: 0.022, phase: 0.0 },
    { radius: 1.58, turns: 1.15, yAmp: 0.52, tiltX: -0.34, tiltZ: 0.32, tube: 0.016, phase: 2.1 },
    { radius: 1.82, turns: 1.05, yAmp: 0.62, tiltX: 0.44, tiltZ: 0.14, tube: 0.012, phase: 4.2 },
  ];

  const ribbonMeshes = ribbonSpecs.map((spec) => {
    const pts = [];
    const segs = 72;
    for (let i = 0; i <= segs; i++) {
      const u = i / segs;
      const a = u * Math.PI * 2 * spec.turns + spec.phase;
      const r = spec.radius + Math.sin(u * Math.PI * 4) * 0.12;
      const y = Math.sin(u * Math.PI * 2 + spec.phase) * spec.yAmp;
      pts.push(new THREE.Vector3(Math.cos(a) * r, y, Math.sin(a) * r));
    }
    const curve = new THREE.CatmullRomCurve3(pts, false);
    const geo = new THREE.TubeGeometry(curve, 128, spec.tube, 10, false);
    const mesh = new THREE.Mesh(geo, ribbonMat);
    mesh.rotation.set(spec.tiltX, 0, spec.tiltZ);
    musicGroup.add(mesh);
    return mesh;
  });

  // ------------------------------------------------------------
  // Act 2 Atmospheric Weather & Mood Scenes (world-aligned, zero leakage!)
  // ------------------------------------------------------------
  const weatherGroup = new THREE.Group();
  weatherGroup.visible = false;
  scene.add(weatherGroup);

  // 1) Morning Sunrise Glow (frameless radial backdrop behind speaker)
  const sunriseUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
  };
  const sunriseGeo = new THREE.PlaneGeometry(7.2, 5.2);
  const sunriseMat = new THREE.ShaderMaterial({
    uniforms: sunriseUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uTime;
      uniform float uPresence;
      varying vec2 vUv;

      void main() {
        vec2 ec = (vUv - 0.5) * 2.0;
        float edgeMask = smoothstep(1.0, 0.22, abs(ec.x)) * smoothstep(1.0, 0.22, abs(ec.y)) * smoothstep(1.05, 0.2, length(ec));

        vec2 sunPos = vec2(0.0, -0.08 + uPresence * 0.14);
        vec2 dVec = ec - sunPos;
        dVec.y *= 1.18;
        float dist = length(dVec);

        float orb = exp(-dist * dist * 16.0);
        float halo = exp(-dist * dist * 3.4);
        float horizon = exp(-pow(ec.y + 0.16, 2.0) * 14.0) * smoothstep(1.0, 0.15, abs(ec.x));

        float ang = atan(dVec.y, dVec.x);
        float rays = 0.5 + 0.5 * sin(ang * 9.0 + uTime * 0.18);
        float rayMask = pow(rays, 3.0) * smoothstep(0.06, 0.22, dist) * exp(-dist * 2.1);

        vec3 coreCol = vec3(1.0, 0.84, 0.52);
        vec3 warmGold = vec3(1.0, 0.58, 0.22);
        vec3 roseDawn = vec3(0.92, 0.36, 0.32);

        vec3 col = coreCol * orb * 0.85
          + mix(roseDawn, warmGold, smoothstep(0.55, 0.0, dist)) * halo * 0.42
          + roseDawn * horizon * 0.28
          + warmGold * rayMask * 0.22;

        gl_FragColor = vec4(col * uPresence, edgeMask * uPresence * 0.92);
      }
    `,
  });
  const sunriseMesh = new THREE.Mesh(sunriseGeo, sunriseMat);
  sunriseMesh.position.set(0, 0.24, -1.65);
  sunriseMesh.visible = false;
  weatherGroup.add(sunriseMesh);

  // 2) Rain: 220 GPU Falling 3D Streaks + Floor Water Ripples
  const rainGroup = new THREE.Group();
  rainGroup.visible = false;
  weatherGroup.add(rainGroup);

  const dropCount = 220;
  const rainPos = new Float32Array(dropCount * 2 * 3);
  const rainSeed = new Float32Array(dropCount * 2);
  const rainSpeed = new Float32Array(dropCount * 2);
  const rainLen = new Float32Array(dropCount * 2);
  const rainEnd = new Float32Array(dropCount * 2);

  for (let i = 0; i < dropCount; i++) {
    const r = 1.02 + Math.random() * 1.85;
    const a = Math.random() * Math.PI * 2;
    const x = Math.cos(a) * r;
    const z = Math.sin(a) * r * 0.82;
    const seed = Math.random();
    const speed = 1.15 + Math.random() * 0.95;
    const len = 0.24 + Math.random() * 0.28;

    for (let k = 0; k < 2; k++) {
      const idx = i * 2 + k;
      rainPos[idx * 3] = x;
      rainPos[idx * 3 + 1] = 0;
      rainPos[idx * 3 + 2] = z;
      rainSeed[idx] = seed;
      rainSpeed[idx] = speed;
      rainLen[idx] = len;
      rainEnd[idx] = k;
    }
  }
  const rainGeo = new THREE.BufferGeometry();
  rainGeo.setAttribute("position", new THREE.BufferAttribute(rainPos, 3));
  rainGeo.setAttribute("aSeed", new THREE.BufferAttribute(rainSeed, 1));
  rainGeo.setAttribute("aSpeed", new THREE.BufferAttribute(rainSpeed, 1));
  rainGeo.setAttribute("aLen", new THREE.BufferAttribute(rainLen, 1));
  rainGeo.setAttribute("aEnd", new THREE.BufferAttribute(rainEnd, 1));

  const rainUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
  };
  const rainMat = new THREE.ShaderMaterial({
    uniforms: rainUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      attribute float aSeed;
      attribute float aSpeed;
      attribute float aLen;
      attribute float aEnd;
      uniform float uTime;
      varying float vFade;
      varying float vEnd;
      void main() {
        float cycle = fract(aSeed + uTime * aSpeed * 0.55);
        float y = mix(2.35, -0.72, cycle) + aEnd * aLen;
        vec3 p = position;
        p.x += (aEnd * aLen) * 0.14 - cycle * 0.38;
        p.y = y;
        vEnd = aEnd;
        vFade = smoothstep(-0.72, -0.32, y) * smoothstep(2.35, 1.75, y);
        gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uPresence;
      varying float vFade;
      varying float vEnd;
      void main() {
        float streak = mix(0.9, 0.08, vEnd);
        vec3 col = vec3(0.56, 0.80, 0.98);
        gl_FragColor = vec4(col, vFade * streak * 0.48 * uPresence);
      }
    `,
  });
  const rainLines = new THREE.LineSegments(rainGeo, rainMat);
  rainGroup.add(rainLines);

  // Expanding water ripples on the floor around the speaker base
  const rippleUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
  };
  const rippleGeo = new THREE.PlaneGeometry(5.6, 5.6);
  const rippleMat = new THREE.ShaderMaterial({
    uniforms: rippleUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uTime;
      uniform float uPresence;
      varying vec2 vUv;

      float ringAt(vec2 p, vec2 center, float phase) {
        float t = fract(uTime * 0.68 + phase);
        float d = length(p - center);
        float rad = mix(0.02, 0.34, t);
        float ring = exp(-pow((d - rad) * 44.0, 2.0));
        float fade = pow(max(1.0 - t, 0.0), 1.5) * smoothstep(0.0, 0.08, t);
        return ring * fade;
      }

      void main() {
        vec2 p = (vUv - 0.5) * 2.0;
        float distC = length(p);
        float outerMask = smoothstep(0.98, 0.66, distC);
        float innerMask = smoothstep(0.28, 0.38, distC);

        float sum = 0.0;
        sum += ringAt(p, vec2(-0.50, 0.22), 0.00);
        sum += ringAt(p, vec2(0.46, 0.32), 0.17);
        sum += ringAt(p, vec2(-0.28, -0.44), 0.31);
        sum += ringAt(p, vec2(0.56, -0.26), 0.46);
        sum += ringAt(p, vec2(0.08, 0.58), 0.62);
        sum += ringAt(p, vec2(-0.62, -0.14), 0.78);
        sum += ringAt(p, vec2(0.22, -0.58), 0.91);

        vec3 col = vec3(0.52, 0.80, 0.98);
        gl_FragColor = vec4(col, min(1.0, sum) * outerMask * innerMask * 0.52 * uPresence);
      }
    `,
  });
  const rainRipplesMesh = new THREE.Mesh(rippleGeo, rippleMat);
  rainRipplesMesh.rotation.x = -Math.PI * 0.5;
  rainRipplesMesh.position.y = -0.652;
  rainGroup.add(rainRipplesMesh);

  // 3) Evening Sunset Horizon + Floating Bokeh Orbs
  const eveningGroup = new THREE.Group();
  eveningGroup.visible = false;
  weatherGroup.add(eveningGroup);

  const sunsetUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
  };
  const sunsetGeo = new THREE.PlaneGeometry(7.6, 5.2);
  const sunsetMat = new THREE.ShaderMaterial({
    uniforms: sunsetUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uTime;
      uniform float uPresence;
      varying vec2 vUv;

      void main() {
        vec2 ec = (vUv - 0.5) * 2.0;
        float edgeMask = smoothstep(1.0, 0.22, abs(ec.x)) * smoothstep(1.0, 0.22, abs(ec.y)) * smoothstep(1.05, 0.22, length(ec));

        vec2 sunPos = vec2(0.0, -0.26 + sin(uTime * 0.25) * 0.03);
        vec2 dVec = ec - sunPos;
        dVec.y *= 1.3;
        float dist = length(dVec);

        float sun = exp(-dist * dist * 13.0);
        float glow = exp(-dist * dist * 2.6);
        float horizon = exp(-pow(ec.y + 0.24, 2.0) * 16.0) * smoothstep(1.0, 0.12, abs(ec.x));

        vec3 coral = vec3(1.0, 0.36, 0.22);
        vec3 amber = vec3(1.0, 0.58, 0.20);
        vec3 plum = vec3(0.56, 0.20, 0.48);

        vec3 col = mix(coral, amber, smoothstep(0.32, 0.0, dist)) * sun * 0.85
          + mix(plum, coral, smoothstep(0.75, 0.08, dist)) * glow * 0.42
          + coral * horizon * 0.32;

        gl_FragColor = vec4(col * uPresence, edgeMask * uPresence * 0.92);
      }
    `,
  });
  const sunsetMesh = new THREE.Mesh(sunsetGeo, sunsetMat);
  sunsetMesh.position.set(0, 0.08, -1.72);
  eveningGroup.add(sunsetMesh);

  const bokehCount = 46;
  const bokehPos = new Float32Array(bokehCount * 3);
  const bokehSeed = new Float32Array(bokehCount);
  const bokehSize = new Float32Array(bokehCount);
  for (let i = 0; i < bokehCount; i++) {
    const r = 1.25 + Math.random() * 1.95;
    const a = Math.random() * Math.PI * 2;
    bokehPos[i * 3] = Math.cos(a) * r;
    bokehPos[i * 3 + 1] = -0.35 + Math.random() * 1.95;
    bokehPos[i * 3 + 2] = -1.6 + Math.random() * 2.1;
    bokehSeed[i] = Math.random() * 62.8;
    bokehSize[i] = 28.0 + Math.random() * 44.0;
  }
  const bokehGeo = new THREE.BufferGeometry();
  bokehGeo.setAttribute("position", new THREE.BufferAttribute(bokehPos, 3));
  bokehGeo.setAttribute("aSeed", new THREE.BufferAttribute(bokehSeed, 1));
  bokehGeo.setAttribute("aSize", new THREE.BufferAttribute(bokehSize, 1));
  const bokehUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
    uPixelRatio: { value: 1 },
  };
  const bokehMat = new THREE.ShaderMaterial({
    uniforms: bokehUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      attribute float aSeed;
      attribute float aSize;
      uniform float uTime;
      uniform float uPixelRatio;
      varying float vTone;
      varying float vAlpha;
      void main() {
        vec3 p = position;
        p.y += sin(uTime * 0.35 + aSeed) * 0.14;
        p.x += cos(uTime * 0.25 + aSeed * 0.8) * 0.12;
        vTone = fract(aSeed * 0.37);
        vAlpha = 0.45 + 0.55 * sin(uTime * 0.85 + aSeed);
        vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
        gl_PointSize = aSize * uPixelRatio / max(1.6, -mvPos.z);
        gl_Position = projectionMatrix * mvPos;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uPresence;
      varying float vTone;
      varying float vAlpha;
      void main() {
        float d = length(gl_PointCoord - 0.5);
        if (d > 0.5) discard;
        // Soft optical lens bokeh circle with gentle rim
        float disc = smoothstep(0.5, 0.34, d) * 0.24;
        float rim = exp(-pow((d - 0.39) * 20.0, 2.0)) * 0.32;
        vec3 amber = vec3(1.0, 0.64, 0.28);
        vec3 rose = vec3(0.96, 0.40, 0.42);
        vec3 violet = vec3(0.68, 0.38, 0.88);
        vec3 col = mix(amber, rose, smoothstep(0.0, 0.65, vTone));
        col = mix(col, violet, smoothstep(0.65, 1.0, vTone));
        gl_FragColor = vec4(col, (disc + rim) * vAlpha * uPresence * 0.62);
      }
    `,
  });
  const bokehPoints = new THREE.Points(bokehGeo, bokehMat);
  eveningGroup.add(bokehPoints);

  // ------------------------------------------------------------
  // Protective Crystal 0+ Sphere & Starlight Orbs (Act 3 or global 0+)
  // ------------------------------------------------------------
  const kidsGroup = new THREE.Group();
  kidsGroup.position.y = 0.0;
  kidsGroup.visible = false;
  speakerGroup.add(kidsGroup);

  const bubbleUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
  };
  const bubbleGeo = new THREE.SphereGeometry(1.56, 64, 48);
  const bubbleMat = new THREE.ShaderMaterial({
    uniforms: bubbleUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      varying vec3 vNormalV;
      varying vec3 vViewPos;
      varying vec3 vWorldPos;
      void main() {
        vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
        vViewPos = -mvPos.xyz;
        vNormalV = normalize(normalMatrix * normal);
        vWorldPos = position;
        gl_Position = projectionMatrix * mvPos;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uTime;
      uniform float uPresence;
      varying vec3 vNormalV;
      varying vec3 vViewPos;
      varying vec3 vWorldPos;

      void main() {
        vec3 n = normalize(vNormalV);
        vec3 v = normalize(vViewPos);
        float fres = pow(max(1.0 - abs(dot(n, v)), 0.0), 2.5);
        float irid = 0.5 + 0.5 * sin(vWorldPos.y * 2.8 + vWorldPos.x * 2.2 + uTime * 1.15);
        vec3 cyan = vec3(0.32, 0.84, 0.98);
        vec3 pearl = vec3(0.86, 0.96, 1.0);
        vec3 softGold = vec3(1.0, 0.88, 0.66);
        vec3 col = mix(cyan, pearl, irid * 0.65);
        col = mix(col, softGold, smoothstep(0.65, 1.0, irid) * 0.35);

        float alpha = (fres * 0.80 + 0.04) * uPresence;
        gl_FragColor = vec4(col * 1.2, alpha);
      }
    `,
  });
  const bubbleMesh = new THREE.Mesh(bubbleGeo, bubbleMat);
  kidsGroup.add(bubbleMesh);

  const orbCount = 40;
  const orbPositions = new Float32Array(orbCount * 3);
  const orbSeeds = new Float32Array(orbCount);
  for (let i = 0; i < orbCount; i++) {
    const r = 1.14 + Math.random() * 0.34;
    const theta = Math.random() * Math.PI * 2;
    const phi = Math.acos(2 * Math.random() - 1);
    orbPositions[i * 3] = r * Math.sin(phi) * Math.cos(theta);
    orbPositions[i * 3 + 1] = r * Math.cos(phi) * 0.88;
    orbPositions[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
    orbSeeds[i] = Math.random() * 100;
  }
  const orbGeo = new THREE.BufferGeometry();
  orbGeo.setAttribute("position", new THREE.BufferAttribute(orbPositions, 3));
  orbGeo.setAttribute("aSeed", new THREE.BufferAttribute(orbSeeds, 1));
  const orbUniforms = {
    uTime: { value: 0 },
    uPresence: { value: 0 },
    uPixelRatio: { value: 1 },
  };
  const orbMat = new THREE.ShaderMaterial({
    uniforms: orbUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      attribute float aSeed;
      uniform float uTime;
      uniform float uPixelRatio;
      varying float vTwinkle;
      void main() {
        vec3 p = position;
        p.y += sin(uTime * 0.9 + aSeed) * 0.09;
        p.x += cos(uTime * 0.65 + aSeed * 1.3) * 0.07;
        vTwinkle = 0.5 + 0.5 * sin(uTime * 2.2 + aSeed * 2.7);
        vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
        gl_PointSize = (18.0 + vTwinkle * 14.0) * uPixelRatio / max(1.0, -mvPos.z);
        gl_Position = projectionMatrix * mvPos;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uPresence;
      varying float vTwinkle;
      void main() {
        float d = length(gl_PointCoord - 0.5);
        if (d > 0.5) discard;
        float soft = exp(-d * d * 18.0);
        vec3 col = mix(vec3(0.76, 0.95, 1.0), vec3(1.0, 0.87, 0.56), vTwinkle);
        gl_FragColor = vec4(col * 1.25, soft * (0.45 + vTwinkle * 0.55) * uPresence);
      }
    `,
  });
  const orbPoints = new THREE.Points(orbGeo, orbMat);
  kidsGroup.add(orbPoints);

  // ------------------------------------------------------------
  // Subtle Atmospheric Dust Motes
  // ------------------------------------------------------------
  const dustCount = 460;
  const dustPos = new Float32Array(dustCount * 3);
  const dustSeed = new Float32Array(dustCount);
  for (let i = 0; i < dustCount; i++) {
    dustPos[i * 3] = (Math.random() - 0.5) * 14.0;
    dustPos[i * 3 + 1] = (Math.random() - 0.5) * 8.0;
    dustPos[i * 3 + 2] = (Math.random() - 0.5) * 10.0 - 1.5;
    dustSeed[i] = Math.random() * 62.8;
  }
  const dustGeo = new THREE.BufferGeometry();
  dustGeo.setAttribute("position", new THREE.BufferAttribute(dustPos, 3));
  dustGeo.setAttribute("aSeed", new THREE.BufferAttribute(dustSeed, 1));
  const dustUniforms = {
    uTime: { value: 0 },
    uKidsMix: { value: 0 },
    uPixelRatio: { value: 1 },
  };
  const dustMat = new THREE.ShaderMaterial({
    uniforms: dustUniforms,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    vertexShader: /* glsl */ `
      attribute float aSeed;
      uniform float uTime;
      uniform float uPixelRatio;
      varying float vAlpha;
      void main() {
        vec3 p = position;
        p.y += sin(uTime * 0.22 + aSeed) * 0.18;
        p.x += cos(uTime * 0.16 + aSeed * 0.7) * 0.14;
        vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
        float dist = max(1.5, -mvPos.z);
        vAlpha = smoothstep(13.0, 4.0, dist) * (0.24 + 0.30 * sin(uTime * 0.75 + aSeed));
        gl_PointSize = (8.0 + mod(aSeed, 8.0)) * uPixelRatio / dist;
        gl_Position = projectionMatrix * mvPos;
      }
    `,
    fragmentShader: /* glsl */ `
      uniform float uKidsMix;
      varying float vAlpha;
      void main() {
        float d = length(gl_PointCoord - 0.5);
        if (d > 0.5) discard;
        float glow = exp(-d * d * 18.0);
        vec3 warm = vec3(0.95, 0.72, 0.44);
        vec3 cool = vec3(0.46, 0.86, 0.98);
        vec3 col = mix(warm, cool, uKidsMix * 0.8);
        gl_FragColor = vec4(col, glow * vAlpha * 0.42);
      }
    `,
  });
  const dustPoints = new THREE.Points(dustGeo, dustMat);
  scene.add(dustPoints);

  // ------------------------------------------------------------
  // 6 Continuous Scroll Acts (clean product shots, ZERO UFO rings on Hero!)
  // ------------------------------------------------------------
  const acts = Array.from(document.querySelectorAll("section[data-act]"));
  const keyframes = [
    // Act 0: Hero — iconic 3/4 product shot showing front clock + flat matte top + glowing rim
    { sp: [1.34, -0.02, 0], rot: [0.02, -0.26, 0], cam: [0.0, 0.94, 5.15], look: [0.16, 0.04, 0], explode: 0, music: 0, kids: 0, led: "clock" },
    // Act 1: Dialogue — speaker slides left, front dot-matrix speaks live waveform
    { sp: [-1.42, 0.02, 0], rot: [0.03, 0.28, 0], cam: [-0.08, 0.92, 4.95], look: [-0.18, 0.04, 0], explode: 0, music: 0, kids: 0, led: "dialogue" },
    // Act 2: Music — front dot-matrix equalizer + translucent Fresnel sound ribbons bloom
    { sp: [1.38, -0.04, 0], rot: [0.01, -0.18, 0], cam: [0.14, 0.72, 5.55], look: [0.14, 0.06, 0], explode: 0, music: 1.0, kids: 0, led: "music" },
    // Act 3: Kids 0+ — friendly pixel eyes + crystal cyan sphere
    { sp: [-1.32, 0.02, 0], rot: [0.02, 0.20, 0], cam: [-0.08, 0.88, 5.45], look: [-0.12, 0.05, 0], explode: 0, music: 0, kids: 1.0, led: "kids" },
    // Act 4: Autonomous Core — exploded top cap + glowing core inside + 24/7 on front LED
    { sp: [1.46, -0.14, 0], rot: [0.04, -0.22, 0], cam: [0.22, 1.48, 5.05], look: [0.20, 0.30, 0], explode: 1.0, music: 0, kids: 0, led: "core" },
    // Act 5: Release & FAQ — calm centered silhouette with live clock
    { sp: [0.0, 0.62, -0.4], rot: [0.02, 0.0, 0], cam: [0.0, 0.98, 6.25], look: [0.0, 0.14, 0], explode: 0, music: 0, kids: 0, led: "clock" },
  ];

  const state = {
    paused: reducedMotionQuery.matches,
    tabHidden: document.hidden,
    kidsOverride: false,
    pulseEnergy: 0,
    pulseProgress: 1.0,
    pulseTone: "amber",
    moodTempo: 1.0,
    moodEnergy: 0.45,
    moodHue: 0.0,
    targetMoodTempo: 1.0,
    targetMoodEnergy: 0.45,
    targetMoodHue: 0.0,
    activeMood: "morning",
    wMorning: 1,
    wRain: 0,
    wEvening: 0,
    ptrX: 0,
    ptrY: 0,
    curPtrX: 0,
    curPtrY: 0,
    elapsed: 0,
    activeAct: 0,
  };

  const curSp = new THREE.Vector3(1.34, -0.02, 0);
  const curRot = new THREE.Vector3(0.02, -0.26, 0);
  const curCam = new THREE.Vector3(0.0, 0.94, 5.15);
  const curLook = new THREE.Vector3(0.16, 0.04, 0);
  const tmpTargetSp = new THREE.Vector3();
  const tmpTargetRot = new THREE.Vector3();
  const tmpTargetCam = new THREE.Vector3();
  const tmpTargetLook = new THREE.Vector3();
  const colorAmber = new THREE.Color(0xff9426);
  const colorCyan = new THREE.Color(0x5cd6f5);
  const colorMoodBlue = new THREE.Color(0x7cc8f5);
  const colorKeyDefault = new THREE.Color(0xffe7cd);
  const colorKeySunrise = new THREE.Color(0xffd09a);
  const colorKeyRain = new THREE.Color(0xbcd8f2);
  const colorKeyEvening = new THREE.Color(0xff9e82);
  const colorRimDefault = new THREE.Color(0x88cceb);
  const colorRimEvening = new THREE.Color(0xc47ad8);
  const tmpColor = new THREE.Color();
  const tmpKeyColor = new THREE.Color();
  const tmpRimColor = new THREE.Color();

  let curExplode = 0;
  let curMusic = 0;
  let curKidsBubble = 0;
  let curKidsMix = 0;

  let width = 1;
  let height = 1;
  let isMobile = false;

  function resize() {
    width = window.innerWidth;
    height = window.innerHeight;
    isMobile = width < 900;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderer.setPixelRatio(dpr);
    renderer.setSize(width, height, false);
    camera.aspect = width / Math.max(1, height);
    camera.updateProjectionMatrix();
    dustUniforms.uPixelRatio.value = dpr;
    orbUniforms.uPixelRatio.value = dpr;
    bokehUniforms.uPixelRatio.value = dpr;
  }

  function computeScrollTargets() {
    const vh = Math.max(1, window.innerHeight);
    const center = vh * 0.5;

    let centers = [];
    if (acts.length === keyframes.length) {
      centers = acts.map((el) => {
        const r = el.getBoundingClientRect();
        return r.top + Math.min(r.height, vh) * 0.5;
      });
    }

    let i0 = 0;
    let i1 = 0;
    let t = 0;

    if (centers.length === keyframes.length) {
      if (center <= centers[0]) {
        i0 = 0;
        i1 = 0;
        t = 0;
      } else if (center >= centers[centers.length - 1]) {
        i0 = centers.length - 1;
        i1 = i0;
        t = 0;
      } else {
        for (let i = 0; i < centers.length - 1; i++) {
          if (center >= centers[i] && center <= centers[i + 1]) {
            i0 = i;
            i1 = i + 1;
            const span = Math.max(1, centers[i + 1] - centers[i]);
            const raw = (center - centers[i]) / span;
            t = raw * raw * (3 - 2 * raw);
            break;
          }
        }
      }
    }

    const a = keyframes[i0];
    const b = keyframes[i1];
    const lerp = (x, y) => x + (y - x) * t;

    let sx = lerp(a.sp[0], b.sp[0]);
    let sy = lerp(a.sp[1], b.sp[1]);
    let sz = lerp(a.sp[2], b.sp[2]);
    let cx = lerp(a.cam[0], b.cam[0]);
    let cy = lerp(a.cam[1], b.cam[1]);
    let cz = lerp(a.cam[2], b.cam[2]);
    let lx = lerp(a.look[0], b.look[0]);
    let ly = lerp(a.look[1], b.look[1]);
    let lz = lerp(a.look[2], b.look[2]);

    if (isMobile) {
      sx = 0;
      sy = 0.82 + lerp(a.explode, b.explode) * -0.16;
      cx = 0;
      cy += 0.1;
      cz *= 1.32;
      lx = 0;
      ly = 0.18;
    }

    tmpTargetSp.set(sx, sy, sz);
    tmpTargetRot.set(lerp(a.rot[0], b.rot[0]), lerp(a.rot[1], b.rot[1]), lerp(a.rot[2], b.rot[2]));
    tmpTargetCam.set(cx, cy, cz);
    tmpTargetLook.set(lx, ly, lz);

    const activeIdx = t > 0.5 ? i1 : i0;
    return {
      explode: lerp(a.explode, b.explode),
      music: lerp(a.music, b.music),
      kids: lerp(a.kids, b.kids),
      activeIdx,
      ledMode: state.kidsOverride && activeIdx === 0 ? "kids" : keyframes[activeIdx].led,
    };
  }

  function stepSimulation(dt, instant = false) {
    const damp = instant ? 1 : 1 - Math.exp(-5.8 * dt);
    const fastDamp = instant ? 1 : 1 - Math.exp(-9.0 * dt);

    const scroll = computeScrollTargets();
    if (scroll.activeIdx !== state.activeAct) {
      state.activeAct = scroll.activeIdx;
      window.dispatchEvent(new CustomEvent("zhora:act", { detail: state.activeAct }));
    }

    state.curPtrX += (state.ptrX - state.curPtrX) * fastDamp;
    state.curPtrY += (state.ptrY - state.curPtrY) * fastDamp;

    curSp.lerp(tmpTargetSp, damp);
    curRot.lerp(tmpTargetRot, damp);
    curCam.lerp(tmpTargetCam, damp);
    curLook.lerp(tmpTargetLook, damp);

    curExplode += (scroll.explode - curExplode) * damp;
    curMusic += (scroll.music - curMusic) * damp;

    const targetBubble = state.kidsOverride ? Math.max(scroll.kids, 0.90) : scroll.kids;
    curKidsBubble += (targetBubble - curKidsBubble) * damp;

    const targetKidsMix = state.kidsOverride ? 1.0 : Math.min(1, scroll.kids * 0.92);
    curKidsMix += (targetKidsMix - curKidsMix) * damp;

    state.moodTempo += (state.targetMoodTempo - state.moodTempo) * damp;
    state.moodEnergy += (state.targetMoodEnergy - state.moodEnergy) * damp;
    state.moodHue += (state.targetMoodHue - state.moodHue) * damp;

    // Smooth atmospheric weather weights for Act 2
    state.wMorning += ((state.activeMood === "morning" ? 1 : 0) - state.wMorning) * damp;
    state.wRain += ((state.activeMood === "rain" ? 1 : 0) - state.wRain) * damp;
    state.wEvening += ((state.activeMood === "evening" ? 1 : 0) - state.wEvening) * damp;

    // Pulse wave (only visible on click)
    state.pulseEnergy = Math.max(0, state.pulseEnergy - dt * 1.65);
    if (state.pulseProgress < 1.0) {
      state.pulseProgress = Math.min(1.0, state.pulseProgress + dt * 1.15);
      pulseRingMesh.visible = true;
      const p = state.pulseProgress;
      const s = 1.0 + p * 1.95;
      pulseRingMesh.scale.set(s, s, 1);
      pulseRingMesh.position.y = 0.52 + curExplode * 0.88 + p * 0.12;
      pulseRingUniforms.uProgress.value = p;
      pulseRingUniforms.uColor.value.copy(state.pulseTone === "cyan" ? colorCyan : colorAmber);
    } else {
      pulseRingMesh.visible = false;
    }

    // Subtle grounded speaker breathing (gentle yaw sway so front clock stays readable!)
    const floatY = state.paused ? 0 : Math.sin(state.elapsed * 0.95) * 0.025;
    speakerGroup.position.set(curSp.x, curSp.y + floatY, curSp.z);
    speakerGroup.rotation.set(
      curRot.x + state.curPtrY * 0.06,
      curRot.y + Math.sin(state.elapsed * 0.35) * 0.045 + state.curPtrX * 0.16,
      curRot.z
    );

    // Exploded view top deck & internal core choreography (collision-free open chamber!)
    topCapGroup.position.y = 0.545 + curExplode * 0.94;
    topCapGroup.rotation.z = curExplode * 0.025 * Math.sin(state.elapsed * 0.8);

    const riseT = Math.max(0, Math.min(1, (curExplode - 0.15) / 0.80));
    const coreRise = riseT * riseT * (3 - 2 * riseT);
    const scaleT = Math.max(0, Math.min(1, (curExplode - 0.10) / 0.50));
    const crystalScale = scaleT * scaleT * (3 - 2 * scaleT);

    coreGroup.visible = curExplode > 0.08;
    coreGroup.position.y = -0.16 + coreRise * 0.66;
    neuralCrystalGroup.position.y = 0.34 + coreRise * 0.10 + Math.sin(state.elapsed * 1.6) * 0.018 * coreRise;
    neuralCrystalGroup.scale.setScalar(Math.max(0.001, crystalScale));
    neuralCrystalGroup.rotation.y = state.elapsed * (0.4 + curExplode * 0.45);
    gimbalA.rotation.z = state.elapsed * 0.85;
    gimbalB.rotation.z = -state.elapsed * 0.65;
    copperUniforms.uKidsMix.value = curKidsMix;
    copperUniforms.uTime.value = state.elapsed;
    copperUniforms.uCoreGlow.value = 0.25 + coreRise * 1.0 + state.pulseEnergy * 0.45;

    // Color sync for core & halo light
    tmpColor.copy(colorAmber).lerp(colorMoodBlue, state.moodHue * 0.5).lerp(colorCyan, curKidsMix);
    innerCoreMat.color.copy(tmpColor);
    haloLight.color.copy(tmpColor);
    haloLight.intensity = 2.6 + curExplode * 2.0 + state.pulseEnergy * 2.2 + curMusic * 1.0;
    haloLight.position.y = 0.78 + curExplode * 0.55;

    // Subtle weather lighting tint while in Act 2
    tmpKeyColor.copy(colorKeyDefault);
    tmpKeyColor.lerp(colorKeySunrise, state.wMorning * curMusic * 0.65);
    tmpKeyColor.lerp(colorKeyRain, state.wRain * curMusic * 0.78);
    tmpKeyColor.lerp(colorKeyEvening, state.wEvening * curMusic * 0.72);
    keyLight.color.copy(tmpKeyColor);

    tmpRimColor.copy(colorRimDefault);
    tmpRimColor.lerp(colorRimEvening, state.wEvening * curMusic * 0.8);
    rimLight.color.copy(tmpRimColor);

    // Act 2 Atmospheric Weather Scenes (strictly hidden outside Act 2)
    weatherGroup.visible = curMusic > 0.02;
    if (weatherGroup.visible) {
      weatherGroup.position.set(curSp.x, curSp.y, curSp.z);

      const mAmt = state.wMorning * curMusic;
      sunriseMesh.visible = mAmt > 0.015;
      if (sunriseMesh.visible) {
        sunriseUniforms.uTime.value = state.elapsed;
        sunriseUniforms.uPresence.value = mAmt;
      }

      const rAmt = state.wRain * curMusic;
      rainGroup.visible = rAmt > 0.015;
      if (rainGroup.visible) {
        rainUniforms.uTime.value = state.elapsed;
        rainUniforms.uPresence.value = rAmt;
        rippleUniforms.uTime.value = state.elapsed;
        rippleUniforms.uPresence.value = rAmt;
      }

      const eAmt = state.wEvening * curMusic;
      eveningGroup.visible = eAmt > 0.015;
      if (eveningGroup.visible) {
        sunsetUniforms.uTime.value = state.elapsed;
        sunsetUniforms.uPresence.value = eAmt;
        bokehUniforms.uTime.value = state.elapsed;
        bokehUniforms.uPresence.value = eAmt;
      }
    }

    // Music Fresnel ribbons — strictly hidden outside Act 2!
    musicGroup.visible = curMusic > 0.025;
    if (musicGroup.visible) {
      const ribbonScale = 0.74 + curMusic * 0.26;
      musicGroup.scale.set(ribbonScale, ribbonScale, ribbonScale);
      musicGroup.rotation.y = state.elapsed * (0.14 + state.moodTempo * 0.12);
      ribbonMeshes[0].rotation.y = state.elapsed * 0.18;
      ribbonMeshes[1].rotation.y = -state.elapsed * 0.14;
      ribbonMeshes[2].rotation.y = state.elapsed * 0.09;
      ribbonUniforms.uTime.value = state.elapsed;
      ribbonUniforms.uPresence.value = curMusic;
      ribbonUniforms.uEnergy.value = state.moodEnergy + state.pulseEnergy * 0.45;
      ribbonUniforms.uTempo.value = state.moodTempo;
      ribbonUniforms.uHueShift.value = state.moodHue;
      ribbonUniforms.uKidsMix.value = curKidsMix;
    }

    // Protective crystal 0+ bubble
    kidsGroup.visible = curKidsBubble > 0.02;
    if (kidsGroup.visible) {
      const bScale = 0.8 + curKidsBubble * 0.2;
      kidsGroup.scale.set(bScale, bScale, bScale);
      kidsGroup.rotation.y = state.elapsed * 0.08;
      bubbleUniforms.uTime.value = state.elapsed;
      bubbleUniforms.uPresence.value = curKidsBubble;
      orbUniforms.uTime.value = state.elapsed;
      orbUniforms.uPresence.value = curKidsBubble;
    }

    // Halo shader uniforms
    haloUniforms.uTime.value = state.elapsed;
    haloUniforms.uKidsMix.value = curKidsMix;
    haloUniforms.uPulse.value = state.pulseEnergy;
    haloUniforms.uMusicEnergy.value = state.moodEnergy * (0.35 + curMusic * 0.65);
    haloUniforms.uTempo.value = state.moodTempo;
    haloUniforms.uHueShift.value = state.moodHue;

    // Floor & dust uniforms
    floorUniforms.uKidsMix.value = curKidsMix;
    floorUniforms.uPulse.value = state.pulseEnergy;
    dustUniforms.uTime.value = state.elapsed;
    dustUniforms.uKidsMix.value = curKidsMix;
    dustPoints.rotation.y = state.elapsed * 0.01;

    // Live Front LED Dot-Matrix Canvas
    updateLedDisplay(
      state.elapsed,
      scroll.ledMode,
      state.moodEnergy,
      state.moodTempo,
      curKidsMix > 0.45,
      state.pulseEnergy
    );

    // Camera parallax
    camera.position.set(
      curCam.x + state.curPtrX * 0.22,
      curCam.y - state.curPtrY * 0.12,
      curCam.z
    );
    camera.lookAt(curLook);
  }

  let rafId = 0;
  let lastTime = performance.now();

  function renderFrame() {
    renderer.render(scene, camera);
  }

  function animate(now) {
    rafId = 0;
    if (state.paused || state.tabHidden) return;
    const dt = Math.min(0.05, Math.max(0.001, (now - lastTime) / 1000));
    lastTime = now;
    state.elapsed += dt;
    stepSimulation(dt, false);
    renderFrame();
    rafId = requestAnimationFrame(animate);
  }

  function startLoop() {
    if (rafId || state.paused || state.tabHidden) return;
    lastTime = performance.now();
    rafId = requestAnimationFrame(animate);
  }

  function stopLoop() {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
  }

  function renderInstantIfPaused() {
    if (state.paused || state.tabHidden) {
      lastLedDraw = -1;
      stepSimulation(0.016, true);
      renderFrame();
    }
  }

  window.addEventListener("resize", () => {
    resize();
    lastLedDraw = -1;
    stepSimulation(0.016, true);
    renderFrame();
  });

  window.addEventListener(
    "scroll",
    () => {
      if (state.paused) {
        lastLedDraw = -1;
        stepSimulation(0.016, true);
        renderFrame();
      }
    },
    { passive: true }
  );

  window.addEventListener(
    "pointermove",
    (e) => {
      if (state.paused) return;
      state.ptrX = (e.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
      state.ptrY = (e.clientY / Math.max(1, window.innerHeight)) * 2 - 1;
    },
    { passive: true }
  );

  document.addEventListener("visibilitychange", () => {
    state.tabHidden = document.hidden;
    if (state.tabHidden) stopLoop();
    else startLoop();
  });

  window.ZhoraScene = {
    active: true,
    setKidsMode(on) {
      state.kidsOverride = Boolean(on);
      lastLedDraw = -1;
      if (on) {
        state.pulseTone = "cyan";
        state.pulseEnergy = 1.0;
        state.pulseProgress = 0.0;
      }
      renderInstantIfPaused();
    },
    triggerPulse(tone = "amber") {
      state.pulseTone = tone === "cyan" ? "cyan" : "amber";
      state.pulseEnergy = 1.0;
      state.pulseProgress = 0.0;
      lastLedDraw = -1;
      renderInstantIfPaused();
    },
    setMusicMood({ mood, tempo = 1.0, energy = 0.45, hue = 0.0 } = {}) {
      if (mood === "morning" || mood === "rain" || mood === "evening") {
        state.activeMood = mood;
      }
      state.targetMoodTempo = tempo;
      state.targetMoodEnergy = energy;
      state.targetMoodHue = hue;
      state.pulseTone = state.kidsOverride ? "cyan" : "amber";
      state.pulseEnergy = 0.72;
      state.pulseProgress = 0.0;
      lastLedDraw = -1;
      renderInstantIfPaused();
    },
    setPaused(paused) {
      state.paused = Boolean(paused);
      if (state.paused) {
        stopLoop();
        renderFrame();
      } else {
        startLoop();
      }
    },
    renderNow() {
      lastLedDraw = -1;
      stepSimulation(0.016, true);
      renderFrame();
    },
  };

  function prewarmScene() {
    const lazyNodes = [
      coreGroup,
      pulseRingMesh,
      musicGroup,
      weatherGroup,
      sunriseMesh,
      rainGroup,
      eveningGroup,
      kidsGroup,
    ];
    const savedVis = lazyNodes.map((n) => n.visible);
    const savedCull = [];

    const setExpanded = (on) => {
      if (on) {
        savedCull.length = 0;
        lazyNodes.forEach((n) => {
          n.visible = true;
          n.traverse((obj) => {
            if (obj.isMesh || obj.isPoints || obj.isLine) {
              savedCull.push([obj, obj.frustumCulled]);
              obj.frustumCulled = false;
            }
          });
        });
      } else {
        savedCull.forEach(([obj, cull]) => {
          obj.frustumCulled = cull;
        });
        savedCull.length = 0;
        lazyNodes.forEach((n, i) => {
          n.visible = savedVis[i];
        });
      }
    };

    let compilePromise;
    setExpanded(true);
    try {
      compilePromise = typeof renderer.compileAsync === "function"
        ? renderer.compileAsync(scene, camera)
        : Promise.resolve(renderer.compile(scene, camera));
    } catch {
      compilePromise = Promise.resolve();
    } finally {
      setExpanded(false);
    }

    compilePromise.then(() => {
      if (state.tabHidden) return;
      const warmRT = new THREE.WebGLRenderTarget(1, 1);
      const prevVis = lazyNodes.map((n) => n.visible);
      const prevCull = [];
      const prevTarget = renderer.getRenderTarget();
      try {
        lazyNodes.forEach((n) => {
          n.visible = true;
          n.traverse((obj) => {
            if (obj.isMesh || obj.isPoints || obj.isLine) {
              prevCull.push([obj, obj.frustumCulled]);
              obj.frustumCulled = false;
            }
          });
        });
        renderer.setRenderTarget(warmRT);
        renderer.render(scene, camera);
      } catch {
        // Ignore warm-up errors on constrained WebGL contexts
      } finally {
        renderer.setRenderTarget(prevTarget);
        prevCull.forEach(([obj, cull]) => {
          obj.frustumCulled = cull;
        });
        lazyNodes.forEach((n, i) => {
          n.visible = prevVis[i];
        });
        warmRT.dispose();
      }
    });
  }

  resize();
  lastLedDraw = -1;
  stepSimulation(0.016, true);
  renderFrame();
  requestAnimationFrame(() => prewarmScene());
  if (!state.paused) startLoop();
}
