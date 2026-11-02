<p align="center">
  <img src="assets/readme-banner.png" alt="拾歌 · VTuber SongCut — blue-and-white anime catgirl banner" width="100%" />
</p>

<h1 align="center">拾歌 · VTuber SongCut</h1>

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p align="center">Turn a livestream into songs worth keeping.</p>

<p align="center">
  <a href="https://github.com/Sakuranda/VTuberSongCut/releases">Download</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="docs/FAQ.md">FAQ</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="LICENSE">MIT License</a>
</p>

## Introduction

VTuber SongCut is a workspace for turning VTuber recordings into individual song clips. Detect a target performer's singing, refine clip boundaries, add lyrics, and export video and audio. The app opens in the **clipping workspace**; a separate **model training workspace** lets you train a detector with your own recordings.

**Model training and singing detection are powered by [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2).** VTuber SongCut adds visual annotation, training management, editing, and export workflows, while maintaining a separate Apple Silicon compatibility patch.

> This page describes the current source tree. Available desktop downloads are the **v0.1.0 preview**, which predates updates such as server login and BREC settings described here. Use a source deployment or development setup for the latest features; consult each release’s notes for its packaged capabilities.

## Features

| Feature | What it does |
| --- | --- |
| Singing detection | Find singing segments using a model trained for the target performer |
| Dedicated training workspace | Upload training and validation recordings, annotate, review, train, and use the resulting model |
| Precise clip editing | Drag timeline boundaries, enter timestamps, and adjust with I/O and arrow-key shortcuts |
| Lyric layouts | Import LRC lyrics with single-line, classic two-line, or alternating KTV layouts |
| Flexible exports | MP4 / MP3, H.264 / HEVC, resolution, frame rate, quality, and bitrate controls |
| Bilibili recording | Connect BililiveRecorder (BREC), manage rooms and recording settings, and import completed segments automatically |
| Preview and resource budgets | Shared previews up to 320p, on-demand playback up to 1080p, chunked CPU inference, and bounded queues |
| Server accounts | HTTPS domain access, password plus TOTP login, admin/editor/viewer roles, and personal editing copies |
| Appearance | Catgirl companion or a minimal workspace, four palettes, and light/dark/system modes |
| Desktop or server | Use a personal desktop app or access a self-hosted workspace in a browser |

Supports MP4, FLV, MKV, MOV, WebM, and common audio formats. Recordings, models, and outputs stay on the machine running the application.

> Song titles and artists are currently edited manually, and lyrics are imported from local LRC files. Automatic song identification, online lyric lookup, and automatic word alignment are on the [roadmap](docs/ROADMAP.md). Word-level KTV highlighting requires existing word timestamps.

## Quick Start

### Desktop

Visit **[Releases](https://github.com/Sakuranda/VTuberSongCut/releases)** and download the package for your platform:

| Platform | Package |
| --- | --- |
| macOS 15+ · Apple Silicon | [Download DMG](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_aarch64.dmg) |
| Windows · x64 | [Download EXE](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_x64-setup.exe) |
| Linux · x64 | [Download AppImage](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_amd64.AppImage) / [Download DEB](https://github.com/Sakuranda/VTuberSongCut/releases/download/v0.1.0/VTuber.SongCut_0.1.0_amd64.deb) |

Check the release notes for available platforms, checksums, and signing status. Verify your download against `SHA256SUMS`. Desktop packages are built by GitHub Actions.

#### First installation

- **macOS**: Drag the app into Applications. Preview packages are not notarized. After checking the source and checksum, use System Settings → Privacy & Security → Open Anyway, or remove quarantine only from SongCut:

  ```sh
  xattr -dr com.apple.quarantine "/Applications/VTuber SongCut.app"
  ```

- **Windows**: Run the EXE. If SmartScreen warns about the unsigned preview, verify the download source before selecting More info → Run anyway. Contact your administrator if organizational policy blocks it; do not disable system-wide protections.
- **Linux**: Make the AppImage executable and open it, or install the DEB with your package manager.

#### Start using SongCut

Install the app, import a recording, and select the performer's model. On first use, open **Model Training** to train your own detector or import a compatible model. Performer weights are not included in the installers; see the [model guide](docs/MODELS.md).

### Self-hosted server

With Docker, Docker Compose, and Git installed, run:

```sh
git clone https://github.com/Sakuranda/VTuberSongCut.git && cd VTuberSongCut
./scripts/deploy.sh
```

The script builds and starts the service, generates an initial account, and configures persistent storage. It binds to the server’s loopback address by default; see the [deployment guide](docs/DEPLOYMENT.md) for remote access, password management, and authenticator setup. To use a domain, point its DNS record at the server, then run:

```sh
./scripts/deploy.sh --domain songs.example.com
```

Domain mode uses Caddy for HTTPS. Default login requires a password and a six-digit TOTP code from an authenticator. See the [deployment guide](docs/DEPLOYMENT.md) for accounts, authenticator enrollment, backups, and upgrades. The server provides a shared workspace for an individual or trusted team.

### Bilibili recording and low-resource servers

```sh
./scripts/deploy.sh --recorder
```

Add a room in the recording library to record with the separate **BililiveRecorder (BREC)** service. Closed recording segments are imported automatically. Administrators can adjust recording quality, file splitting, saved danmaku, and connection settings, and update the Bilibili Cookie from SongCut. The Cookie is passed to BREC by the server; existing values are never returned to the interface.

The player defaults to a shared preview up to **320p**, with on-demand playback up to **1080p**. Previews do not replace original recordings; precise exports use the source media. Available recording quality depends on the stream and account permissions.

Server defaults include chunked CPU inference, bounded compute queues and export settings, with training disabled. Train locally, then have an administrator import the compatible model. Editors can create personal editing copies of shared recordings. See the [recording guide](docs/RECORDING.md) and [resource and account configuration](docs/LOW-RESOURCE-SERVER.md). Long-recording speed, memory use, and concurrent capacity still require validation on the target server.

### Development from source

See the [development guide](docs/DEVELOPMENT.md) for setup, desktop debugging, and test commands.

## Module Map

| Path | Responsibility |
| --- | --- |
| [`apps/web`](apps/web) | React / Vite UI: recording library, clipping, separate training workspace, login, and appearance |
| [`apps/desktop`](apps/desktop) | Tauri desktop shell and local service lifecycle |
| [`services/studio`](services/studio) | FastAPI, SQLite projects, task queues, accounts, recording, and training services |
| [`services/studio/studio/adapters`](services/studio/studio/adapters) | AutoSlicer, FFmpeg, and lyric adapters |
| [`packages/contracts`](packages/contracts) · [`patches`](patches) | Model source manifest and reviewable Apple Silicon patches |
| [`scripts`](scripts) · [`deploy`](deploy) · [`packaging`](packaging) | Development, deployment, Docker / Caddy configuration, and desktop packaging |
| [`docs`](docs) | User, development, deployment, and design guides |

## Documentation

- [FAQ](docs/FAQ.md) — choosing models, annotation, and training basics
- [Model guide](docs/MODELS.md) — model sources, formats, and AutoSlicer usage
- [Server deployment](docs/DEPLOYMENT.md) — Docker, HTTPS, accounts, and persistent data
- [Recording guide](docs/RECORDING.md) · [Resource and account configuration](docs/LOW-RESOURCE-SERVER.md)
- [Appearance](docs/APPEARANCE.md) · [Runtime cache](docs/RUNTIME-CACHE.md)
- [Development guide](docs/DEVELOPMENT.md) — source setup, desktop debugging, and validation
- [Release maintenance](docs/RELEASING.md) — automated builds and publishing
- [Architecture](docs/ARCHITECTURE.md) · [Interactive code atlas](docs/architecture/README.md) · [Roadmap](docs/ROADMAP.md)

The detailed guides are currently written in Chinese. Documentation translations are welcome.

## Contributing

Contributions to the interface, model integrations, documentation, and bug fixes are welcome. Read the [Contributing Guide](CONTRIBUTING.md) before opening a pull request, and keep each change focused.

For bug reports, include your operating system, reproduction steps, and relevant logs in [Issues](https://github.com/Sakuranda/VTuberSongCut/issues).

## License

The project code is licensed under the [MIT License](LICENSE).

Thanks to [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2) for the training and singing-detection foundation. Third-party projects retain their copyrights and licenses; model weights, fonts, and recordings remain subject to their respective terms. See [Third-party Notices](THIRD_PARTY_NOTICES.md).
