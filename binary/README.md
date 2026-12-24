# Vendored downloader binary

`N_m3u8DL-RE` — a cross-platform HLS/DASH/MSS downloader used by the anime
engine ladder. The Docker image installs this vendored copy when present
and only falls back to fetching the latest release from the GitHub API
when it is missing, so builds are deterministic and never silently lose
the engine.

- **Version:** 0.5.1 (`0.5.1+c1f6db5639397dde362c31b31eebd88c796c90da`)
- **SHA-256:** `d2fa5b4b79f243320c509a85835327a520d8c160c600d99921e764bfc519fec7`
- **Upstream:** https://github.com/nilaoda/N_m3u8DL-RE (GPL-3.0; source there)
- **Provenance:** verbatim upstream linux-x64 release binary, as vendored by
  abhinai2244/AniwatchTvdl; verified locally (`--version` / `--help`).

## Updating

1. Download `N_m3u8DL-RE_<version>_linux-x64_<date>.tar.gz` from the
   [latest release](https://github.com/nilaoda/N_m3u8DL-RE/releases/latest)
   (the direct asset URL is in
   `https://api.github.com/repos/nilaoda/N_m3u8DL-RE/releases/latest`).
2. Extract it and replace `binary/N_m3u8DL-RE` with the `N_m3u8DL-RE` file
   inside (keep the name exactly `N_m3u8DL-RE`).
3. `chmod +x binary/N_m3u8DL-RE`, update the version/SHA-256 above, commit.

Deleting the file is also fine: the image build then fetches the latest
release from the GitHub API instead (and prints a warning at build time
if that ever fails, instead of silently losing the engine).
