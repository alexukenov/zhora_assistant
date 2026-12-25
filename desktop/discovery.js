"use strict";

const { spawn, execFile } = require("child_process");
const dgram = require("dgram");
const dns = require("dns");
const fs = require("fs");
const net = require("net");
const os = require("os");

const MDNS_HOST = "224.0.0.251";
const MDNS_PORT = 5353;
const MDNS_SERVICES = ["_yandexio._tcp.local", "_spotify-connect._tcp.local"];
const SCAN_PORTS = [1961, 2222, 5555];
const PROBE_PORTS = [1961, 2222, 5555, 22];

const PLATFORM_LABELS = {
  yandexmini_2: "Яндекс Станция Мини 2",
  yandexmini_3: "Яндекс Станция Мини 3",
  bergamot: "Яндекс Станция Мини 3",
  pickle: "Яндекс Станция Мини 3 Про",
  yandexmini: "Яндекс Станция Мини",
  yandexmicro_2: "Яндекс Станция Лайт 2",
  plum: "Яндекс Станция Лайт 2",
  yandexmicro: "Яндекс Станция Лайт",
  yandexmidi: "Яндекс Станция 2",
  cucumber: "Яндекс Станция Миди",
  orion: "Яндекс Станция 3",
  mango: "Яндекс Станция Стрит",
  chiron: "Яндекс Станция Дуо Макс",
  yandexstation_2: "Яндекс Станция Макс",
  yandexstation_max: "Яндекс Станция Макс",
  yandexmax: "Яндекс Станция Макс",
  yandexstation: "Яндекс Станция (1-е поколение)",
  yandexmodule_2: "Яндекс Модуль 2",
  yandexmodule: "Яндекс Модуль",
  quasar: "Яндекс Станция",
};

function normalizeMac(text) {
  const m = String(text || "").match(/\b([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\b/);
  if (!m) return "";
  const parts = m[1].split(/[:-]/);
  if (parts.length !== 6) return "";
  const vals = parts.map((p) => parseInt(p, 16));
  if (vals.some((v) => !Number.isInteger(v) || v < 0 || v > 255)) return "";
  return vals.map((v) => v.toString(16).padStart(2, "0")).join(":");
}

const BLOCKED_CODES = new Set(["EPERM", "EACCES", "EHOSTUNREACH", "ENETUNREACH"]);

function isUsableLanIp(ip, ownIp = "") {
  if (!ip || typeof ip !== "string") return false;
  const parts = ip.split(".").map((x) => Number(x));
  if (parts.length !== 4 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return false;
  const [a, b, , d] = parts;
  if (a === 127 || a === 0 || a >= 224 || d === 0 || d === 255) return false;
  const isPrivate = a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31);
  if (!isPrivate) return false;
  if (ownIp && ip === ownIp) return false;
  return true;
}

function detectLanIp() {
  const ifaces = os.networkInterfaces();
  const candidates = [];
  const isWin = process.platform === "win32";
  const skipRe = isWin
    ? /(utun|tun|tap|wg|wireguard|happ|xray|sing-?box|clash|mihomo|nekoray|nekobox|amnezia|awg|wintun|v2ray|tailscale|zerotier|radmin|openvpn|nordlynx|docker|br-|veth|vethernet|hyper-v|vmware|virtualbox|vbox|wsl|bluetooth|loopback|^lo\d*$)/i
    : /^(utun|tun|tap|wg|docker|br-|veth|lo)/i;
  const prefRe = isWin
    ? /^(en|eth|wl|wi-fi|wifi|беспровод|локальн)/i
    : /^(en|eth|wl)/i;
  for (const [name, list] of Object.entries(ifaces)) {
    if (skipRe.test(name)) continue;
    for (const info of list || []) {
      if (info.family === "IPv4" && !info.internal && isUsableLanIp(info.address)) {
        candidates.push({ name, ip: info.address });
      }
    }
  }
  const preferred = candidates.find((c) => prefRe.test(c.name));
  return (preferred || candidates[0] || {}).ip || "";
}

function runBriefCmd(cmd, args, waitMs, stopWhen) {
  return new Promise((resolve) => {
    let settled = false;
    let out = "";
    let child = null;
    let timer = null;

    const finish = () => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      if (child) {
        try { child.kill("SIGINT"); } catch { /* ignore */ }
      }
      resolve(out.replace(/\r/g, ""));
    };

    try {
      child = spawn(cmd, args, { stdio: ["ignore", "pipe", "ignore"], windowsHide: true });
    } catch {
      return finish();
    }

    child.stdout.on("data", (buf) => {
      out += buf.toString("utf8");
      if (stopWhen && stopWhen(out)) finish();
    });
    child.on("error", finish);
    child.on("exit", finish);
    timer = setTimeout(finish, waitMs);
  });
}

function parseDnssdLookup(text) {
  const info = { hostname: "", port: null, txt: {} };
  for (const raw of (text || "").split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const m = line.match(/can be reached at\s+([^\s:]+):(\d+)/);
    if (m) {
      info.hostname = m[1].replace(/\.$/, "");
      info.port = Number(m[2]);
      continue;
    }
    if (line.includes("=") && !/^(Lookup |DATE:|Timestamp)/.test(line)) {
      for (const tok of line.split(/\s+/)) {
        const idx = tok.indexOf("=");
        if (idx > 0) {
          info.txt[tok.slice(0, idx).toLowerCase()] = tok.slice(idx + 1);
        }
      }
    }
  }
  return info;
}

function resolveHostnameIpv4(hostname) {
  if (!hostname) return Promise.resolve("");
  return new Promise((resolve) => {
    dns.lookup(hostname, { family: 4 }, (err, addr) => {
      if (!err && isUsableLanIp(addr)) return resolve(addr);
      if (process.platform !== "darwin") return resolve("");
      runBriefCmd("/usr/bin/script", ["-qF", "/dev/null", "/usr/bin/dns-sd", "-G", "v4", hostname], 1500, (t) =>
        /\b\d{1,3}(?:\.\d{1,3}){3}\b/.test(t)
      ).then((out) => {
        const m = out.match(/\b(\d{1,3}(?:\.\d{1,3}){3})\b/);
        resolve(m && isUsableLanIp(m[1]) ? m[1] : "");
      });
    });
  });
}

async function discoverMacosDnssd() {
  if (process.platform !== "darwin" || !fs.existsSync("/usr/bin/dns-sd") || !fs.existsSync("/usr/bin/script")) {
    return {};
  }
  const browseResults = await Promise.all(
    MDNS_SERVICES.map((svc) =>
      runBriefCmd("/usr/bin/script", ["-qF", "/dev/null", "/usr/bin/dns-sd", "-B", svc.replace(/\.local$/, ""), "local."], 900)
    )
  );
  const instances = [];
  const seen = new Set();
  for (const out of browseResults) {
    for (const line of out.split("\n")) {
      const m = line.match(/\bAdd\s+\d+\s+\d+\s+\S+\s+(\S+)\s+(.+)$/);
      if (!m) continue;
      const svcType = m[1].replace(/\.$/, "");
      const instName = m[2].trim();
      const key = `${svcType}|${instName}`;
      if (!seen.has(key)) {
        seen.add(key);
        instances.push({ svcType, instName });
      }
    }
  }

  const found = {};
  await Promise.all(
    instances.slice(0, 12).map(async ({ svcType, instName }) => {
      const lk = await runBriefCmd(
        "/usr/bin/script",
        ["-qF", "/dev/null", "/usr/bin/dns-sd", "-L", instName, svcType, "local."],
        2200,
        (t) => t.includes("can be reached at") && t.split("can be reached at")[1].includes("=")
      );
      const info = parseDnssdLookup(lk);
      const ip = await resolveHostnameIpv4(info.hostname);
      if (!ip) return;
      const entry = found[ip] || {
        ip,
        platform: "",
        services: new Set(),
        sources: new Set(),
        hintPorts: new Set(),
      };
      entry.sources.add("dns-sd");
      let svcNorm = svcType.toLowerCase().replace(/\.$/, "");
      if (!svcNorm.endsWith(".local")) svcNorm += ".local";
      entry.services.add(svcNorm);
      if (info.port) entry.hintPorts.add(info.port);
      if (info.txt.platform && !entry.platform) entry.platform = info.txt.platform.toLowerCase();
      found[ip] = entry;
    })
  );
  return found;
}

function encodeDnsName(name) {
  const bufs = [];
  for (const part of name.replace(/\.+$/, "").split(".")) {
    if (!part) continue;
    const b = Buffer.from(part, "utf8");
    bufs.push(Buffer.from([b.length]), b);
  }
  bufs.push(Buffer.from([0]));
  return Buffer.concat(bufs);
}

function buildPtrQuery(service, unicast = true) {
  const hdr = Buffer.alloc(12);
  hdr.writeUInt16BE(1, 4);
  const tail = Buffer.alloc(4);
  tail.writeUInt16BE(12, 0);
  tail.writeUInt16BE(unicast ? 0x8001 : 0x0001, 2);
  return Buffer.concat([hdr, encodeDnsName(service), tail]);
}

function discoverMdnsUdp(timeoutMs = 1100, lanIp = "") {
  return new Promise((resolve) => {
    const found = {};
    const sock = dgram.createSocket({ type: "udp4", reuseAddr: true });
    let closed = false;
    const done = () => {
      if (closed) return;
      closed = true;
      try { sock.close(); } catch { /* ignore */ }
      resolve(found);
    };
    sock.on("error", done);
    sock.on("message", (msg, rinfo) => {
      if (!isUsableLanIp(rinfo.address)) return;
      const low = msg.toString("latin1").toLowerCase();
      const matched = MDNS_SERVICES.filter((s) => low.includes(s.split(".")[0]));
      if (!matched.length) return;
      const entry = found[rinfo.address] || {
        ip: rinfo.address,
        platform: "",
        services: new Set(),
        sources: new Set(),
        hintPorts: new Set(),
      };
      entry.sources.add("mdns");
      matched.forEach((s) => entry.services.add(s));
      const pm = low.match(/platform=([a-z0-9_]+)/);
      if (pm && !entry.platform) entry.platform = pm[1];
      found[rinfo.address] = entry;
    });
    const onBound = () => {
      if (process.platform === "win32" && lanIp) {
        try { sock.setMulticastInterface(lanIp); } catch { /* ignore */ }
      }
      for (const svc of MDNS_SERVICES) {
        try { sock.send(buildPtrQuery(svc, true), MDNS_PORT, MDNS_HOST); } catch { /* ignore */ }
        try { sock.send(buildPtrQuery(svc, false), MDNS_PORT, MDNS_HOST); } catch { /* ignore */ }
      }
      setTimeout(done, timeoutMs);
    };
    if (process.platform === "win32" && lanIp) {
      try {
        sock.bind(0, lanIp, onBound);
      } catch {
        sock.bind(0, onBound);
      }
    } else {
      sock.bind(0, onBound);
    }
  });
}

function checkPort(ip, port, timeoutMs = 260, localAddress = "") {
  return new Promise((resolve) => {
    const sock = new net.Socket();
    let settled = false;
    const finish = (res) => {
      if (settled) return;
      settled = true;
      sock.destroy();
      resolve(res);
    };
    sock.setTimeout(timeoutMs);
    sock.once("connect", () => finish({ open: true, code: "" }));
    sock.once("timeout", () => finish({ open: false, code: "ETIMEDOUT" }));
    sock.once("error", (err) => finish({ open: false, code: err.code || "" }));
    if (process.platform === "win32" && localAddress) {
      sock.connect({ host: ip, port, localAddress });
    } else {
      sock.connect(port, ip);
    }
  });
}

async function scanSubnet(lanIp, ownIp) {
  if (!lanIp) return { hits: {}, blocked: 0, total: 0 };
  const prefix = lanIp.split(".").slice(0, 3).join(".");
  const targets = [];
  for (let i = 1; i <= 254; i++) {
    const ip = `${prefix}.${i}`;
    if (ip !== ownIp) targets.push(ip);
  }
  const hits = {};
  let blocked = 0;
  let total = 0;
  let idx = 0;

  async function worker() {
    while (idx < targets.length) {
      const ip = targets[idx++];
      const open = [];
      for (const p of SCAN_PORTS) {
        total++;
        const r = await checkPort(ip, p, 240, lanIp);
        if (r.open) open.push(p);
        else if (BLOCKED_CODES.has(r.code)) blocked++;
      }
      if (open.length) hits[ip] = open;
    }
  }

  const workers = Array.from({ length: 48 }, () => worker());
  await Promise.all(workers);
  return { hits, blocked, total };
}

function readArpTable(ownIp) {
  return new Promise((resolve) => {
    const arpBin = process.platform === "win32" ? "arp" : (fs.existsSync("/usr/sbin/arp") ? "/usr/sbin/arp" : "arp");
    execFile(arpBin, ["-a"], { timeout: 2500, windowsHide: true }, (err, stdout) => {
      if (err || !stdout) return resolve({});
      const hosts = {};
      let currentIface = "";
      for (const raw of String(stdout).split("\n")) {
        const line = raw.trim();
        if (!line) continue;
        if (process.platform === "win32") {
          const mIface = line.match(/^(?:interface|интерфейс)\s*:\s*(\d{1,3}(?:\.\d{1,3}){3})/i);
          if (mIface) {
            currentIface = mIface[1];
            continue;
          }
          if (currentIface && ownIp && currentIface !== ownIp) continue;
        }
        const low = line.toLowerCase();
        if (low.includes("incomplete") || low.includes("00-00-00-00-00-00") || low.includes("ff-ff-ff-ff-ff-ff") || low.includes("ff:ff:ff:ff:ff:ff")) {
          continue;
        }
        const mac = normalizeMac(line);
        if (process.platform === "win32" && currentIface && !mac) continue;
        const mh = line.match(/^([^\s(]+)\s+\((\d{1,3}(?:\.\d{1,3}){3})\)/);
        if (mh) {
          const [, host, ip] = mh;
          if (isUsableLanIp(ip, ownIp)) {
            hosts[ip] = { hostname: host === "?" ? "" : host.replace(/\.local\.?$/, "").replace(/\.$/, ""), mac };
          }
          continue;
        }
        const mi = line.match(/\b(\d{1,3}(?:\.\d{1,3}){3})\b/);
        if (mi && isUsableLanIp(mi[1], ownIp) && !(mi[1] in hosts)) {
          hosts[mi[1]] = { hostname: "", mac };
        } else if (mi && isUsableLanIp(mi[1], ownIp) && mac && !hosts[mi[1]].mac) {
          hosts[mi[1]].mac = mac;
        }
      }
      resolve(hosts);
    });
  });
}

function stationName(platform, hostname) {
  const p = (platform || "").toLowerCase();
  if (PLATFORM_LABELS[p]) return PLATFORM_LABELS[p];
  for (const [k, label] of Object.entries(PLATFORM_LABELS)) {
    if (p.includes(k)) return label;
  }
  const h = (hostname || "").toLowerCase();
  if (h.includes("yandex") || h.includes("quasar") || h.includes("station")) return "Яндекс Станция";
  return hostname || "Яндекс Станция";
}

function buildHint(isStation, sshReady, adbOpen, yandexApi, ssh22) {
  if (isStation && sshReady) return "Готова к подключению (SSH :2222 открыт)";
  if (isStation && ssh22) return "Колонка найдена (SSH :22 открыт — проверь порт)";
  if (isStation && adbOpen) return "Колонка найдена, открыт ADB (:5555) — SSH (:2222) ещё не настроен";
  if (isStation && yandexApi) return "Колонка найдена, но SSH (:2222) пока не включён";
  if (sshReady) return "Открыт SSH :2222 (возможно, это колонка)";
  return "Устройство в локальной сети";
}

function ipSortKey(ip) {
  return ip.split(".").reduce((acc, part) => acc * 256 + Number(part || 0), 0);
}

async function discoverDevices() {
  const t0 = Date.now();
  const lanIp = detectLanIp();
  const subnet = lanIp ? `${lanIp.split(".").slice(0, 3).join(".")}.0/24` : "";

  const [dnssdHits, mdnsHits, scanRes] = await Promise.all([
    discoverMacosDnssd(),
    discoverMdnsUdp(1100, lanIp),
    scanSubnet(lanIp, lanIp),
  ]);
  const arpHosts = await readArpTable(lanIp);

  const merged = {};
  const ensure = (ip) => {
    if (!merged[ip]) {
      const arp = arpHosts[ip] || {};
      merged[ip] = {
        ip,
        platform: "",
        services: new Set(),
        hostname: arp.hostname || "",
        mac: arp.mac || "",
        ports: new Set(),
        sources: new Set(),
      };
    }
    return merged[ip];
  };

  for (const map of [mdnsHits, dnssdHits]) {
    for (const [ip, d] of Object.entries(map)) {
      if (!isUsableLanIp(ip, lanIp)) continue;
      const e = ensure(ip);
      d.services.forEach((s) => e.services.add(s));
      d.sources.forEach((s) => e.sources.add(s));
      d.hintPorts.forEach((p) => e.ports.add(p));
      if (!e.platform && d.platform) e.platform = d.platform;
    }
  }
  const scanFlood = process.platform === "win32" && Object.keys(scanRes.hits).length > 30;
  for (const [ip, ports] of Object.entries(scanRes.hits)) {
    if (!isUsableLanIp(ip, lanIp)) continue;
    if (scanFlood && !(ip in mdnsHits) && !(ip in dnssdHits) && !(arpHosts[ip] && arpHosts[ip].mac)) {
      continue;
    }
    const e = ensure(ip);
    e.sources.add("port_scan");
    ports.forEach((p) => e.ports.add(p));
  }
  for (const [ip, arp] of Object.entries(arpHosts)) {
    if (!isUsableLanIp(ip, lanIp)) continue;
    const e = ensure(ip);
    e.sources.add("arp");
    if (!e.hostname && arp.hostname) e.hostname = arp.hostname;
    if (!e.mac && arp.mac) e.mac = arp.mac;
  }

  // Probe full port set on discovered station candidates
  const candidates = Object.values(merged).filter((e) => e.services.size > 0 || e.ports.size > 0);
  await Promise.all(
    candidates.map(async (e) => {
      for (const p of PROBE_PORTS) {
        if (e.ports.has(p)) continue;
        const r = await checkPort(e.ip, p, 260, lanIp);
        if (r.open) e.ports.add(p);
      }
    })
  );

  const stations = [];
  const others = [];
  for (const e of Object.values(merged)) {
    const ports = Array.from(e.ports).sort((a, b) => a - b);
    const hasYio = e.services.has("_yandexio._tcp.local");
    const hasSpotify = e.services.has("_spotify-connect._tcp.local");
    const yandexApi = e.ports.has(1961);
    const ssh2222 = e.ports.has(2222);
    const ssh22 = e.ports.has(22);
    const adbOpen = e.ports.has(5555);
    const isStation = Boolean(hasYio || yandexApi || e.platform);

    const rec = {
      ip: e.ip,
      mac: e.mac || "",
      name: isStation ? stationName(e.platform, e.hostname) : (e.hostname || "Устройство в сети"),
      platform: e.platform,
      is_station: isStation,
      ports,
      ssh_port: ssh2222 ? 2222 : (ssh22 ? 22 : 2222),
      ssh_ready: ssh2222,
      adb_open: adbOpen,
      yandex_api: yandexApi,
      spotify_connect: hasSpotify,
      sources: Array.from(e.sources).sort(),
      hint: buildHint(isStation, ssh2222, adbOpen, yandexApi, ssh22),
    };
    if (isStation) stations.push(rec);
    else others.push(rec);
  }

  stations.sort((a, b) => (a.ssh_ready === b.ssh_ready ? (a.yandex_api === b.yandex_api ? ipSortKey(a.ip) - ipSortKey(b.ip) : (a.yandex_api ? -1 : 1)) : (a.ssh_ready ? -1 : 1)));
  others.sort((a, b) => (a.ssh_ready === b.ssh_ready ? ipSortKey(a.ip) - ipSortKey(b.ip) : (a.ssh_ready ? -1 : 1)));

  const permissionBlocked = Boolean(
    !stations.length && !others.length && lanIp && scanRes.total >= 20 && scanRes.blocked / scanRes.total >= 0.8
  );
  let permissionHint = "";
  if (permissionBlocked) {
    if (process.platform === "darwin") {
      permissionHint =
        "macOS заблокировала доступ приложения к локальной сети. " +
        "Перейди в «Системные настройки → Конфиденциальность и безопасность → Локальная сеть», " +
        "перещёлкни переключатель «Станция Жора» (выключи и включи заново) и повтори поиск.";
    } else if (process.platform === "win32") {
      permissionHint =
        "Брандмауэр Windows может блокировать поиск устройств. " +
        "Разреши «Станция Жора» доступ к частным сетям и повтори поиск.";
    }
  }

  return {
    ok: true,
    lan_ip: lanIp,
    subnet,
    elapsed_ms: Date.now() - t0,
    stations,
    others,
    permission_blocked: permissionBlocked,
    permission_hint: permissionHint,
  };
}

module.exports = { discoverDevices, parseDnssdLookup };
