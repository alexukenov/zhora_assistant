# Third-Party Notices

This project includes and integrates components from the following open-source projects.

## 1. lite-kit (eQuasar Server)
- Location: `provisioner/equasar/`
- Source: https://github.com/krevetkqqq/lite-kit
- Copyright: © 2026 krevetkqqq
- License: **MIT License**
- Notes: `equasar_server.py` was slightly adapted to support `EQUASAR_WORK_DIR` and `certs/` / `sync_template.json` lookup inside packaged builds and user data directories. TLS certificates (`fullchain.pem`, `quasar-all.key`) are **not** stored in this repository — they are downloaded on demand from `https://github.com/krevetkqqq/lite-kit` on the first activation stand launch and verified via SHA-256 checksum (just like Quasar Bridge and Dropbear).

## 2. Yandex Station Extended (hackalice)
- Locations: `provisioner/scripts/yandex-noupdate.sh`, `provisioner/soloist/build-kit.py`, `provisioner/soloist/device/`
- Copyright: © 2026 Марк Писаренко (hackalice), Yandex Station Extended
- License: **Creative Commons Attribution 4.0 International (CC BY 4.0)** — https://creativecommons.org/licenses/by/4.0/
- Notes: `build-kit.py` was slightly adapted to prefer a co-located `device/` directory when bundled inside the desktop engine. `yandex-noupdate.sh` and `station-lite-soloist/device/*` are included unchanged.

## 3. Quasar Bridge (downloaded on demand, not bundled)
- Source: https://github.com/skrashevich/quasar-bridge
- Notes: Downloaded from GitHub Releases at provision time and verified via SHA-256 checksum before installation on the speaker.

## 4. Dropbear SSH (downloaded on demand, not bundled)
- Source: https://github.com/Marker284/yandex-station-binaries
- Notes: ARMhf `dropbear` and `dropbearkey` binaries are fetched on demand (or reused from local cache / `bin/`) during SSH setup. Dropbear is distributed under its MIT-style license.

## 5. station-custom-wake-word (TFLite wake-word architecture & tooling)
- Source: https://github.com/megataganrogchatgpt-lgtm/station-custom-wake-word
- License: **Apache License 2.0**
- Notes: The streaming depthwise-separable CNN architecture, engine-compatible int8 TFLite export, metadata patcher (`right_context`, IO tensor ordering), and deployment procedure for Station Mini 2 are based on `station-custom-wake-word`. The bundled `provisioner/wakeword/model.tflite` («Жора») was trained from scratch using multi-voice synthetic speech (`Silero v4`, `Piper ONNX`, macOS `say`, plus offline pitch/formant-shifted voice profiles).

## 6. Bundled Fonts (Website & Desktop App)
- Locations: `website/assets/fonts/`, `desktop/renderer/fonts/`
- License: **SIL Open Font License 1.1 (OFL-1.1)** — free for personal and commercial use, embedding, and redistribution.
- **Wix Madefor Display** — designed by Dalton Maag for Wix (https://github.com/wix-incubator/wixmadefor).
- **Golos Text** — designed by Alexandra Korolkova & Vitaly Kuzmin, Paratype (https://github.com/googlefonts/golos-text).
- **JetBrains Mono** — designed by JetBrains s.r.o. (https://github.com/JetBrains/JetBrainsMono).

## 7. WinDivert 2.2.2 (downloaded on demand, not bundled)
- Source: https://github.com/basil00/WinDivert
- License: **GNU Lesser General Public License v3.0 (LGPLv3)**
- Notes: Unmodified official signed x64 binaries (`WinDivert.dll`, `WinDivert64.sys`) are **not** bundled in the repository or installer. On Windows they are downloaded on demand from `https://github.com/basil00/WinDivert/releases/tag/v2.2.2` when starting the hotspot activation stand and verified against hardcoded SHA-256 checksums.
