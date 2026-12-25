const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

function codesign(target, extraArgs = []) {
  execFileSync("codesign", ["--force", "--sign", "-", ...extraArgs, target], {
    stdio: "inherit",
  });
}

function walkFiles(dir) {
  const out = [];
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkFiles(full));
    } else if (entry.isFile()) {
      out.push(full);
    }
  }
  return out;
}

exports.default = async function afterPack(context) {
  if (context.electronPlatformName !== "darwin") return;
  if (process.env.CSC_LINK) return; // Real Developer ID signing will run in electron-builder

  const appName = `${context.packager.appInfo.productFilename}.app`;
  const appPath = path.join(context.appOutDir, appName);
  if (!fs.existsSync(appPath)) return;

  console.log(`[afterPack] ad-hoc signing ${appPath} with bound Info.plist & identifier...`);

  // 1. Sign nested binaries inside Python engine
  const engineDir = path.join(appPath, "Contents", "Resources", "engine");
  const engineExe = path.join(engineDir, "zhora-engine");
  for (const file of walkFiles(engineDir)) {
    if (file === engineExe) continue;
    const lower = file.toLowerCase();
    if (lower.endsWith(".dylib") || lower.endsWith(".so")) {
      try {
        codesign(file);
      } catch {
        // ignore non-Mach-O data files
      }
    }
  }
  if (fs.existsSync(engineExe)) {
    codesign(engineExe, ["--identifier", "app.stationzhora.desktop.engine"]);
  }

  // 2. Sign nested frameworks & Helper apps
  const fwDir = path.join(appPath, "Contents", "Frameworks");
  if (fs.existsSync(fwDir)) {
    const entries = fs.readdirSync(fwDir);
    for (const name of entries) {
      if (name.endsWith(".framework") || name.endsWith(".app")) {
        codesign(path.join(fwDir, name), ["--deep"]);
      }
    }
  }

  // 3. Sign main app bundle (binds Info.plist + NSLocalNetworkUsageDescription + NSBonjourServices)
  codesign(appPath, ["--identifier", "app.stationzhora.desktop"]);
};
