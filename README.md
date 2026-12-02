# Gallery Studio

A dark, queue-based desktop GUI for three download engines:

| Engine | Used for | Bundled in the exe? |
| --- | --- | --- |
| [gallery-dl](https://github.com/mikf/gallery-dl) | Most image and gallery sites | Yes |
| [instaloader](https://github.com/instaloader/instaloader) | Instagram profiles | Yes |
| [Cyberdrop-DL](https://github.com/Cyberdrop-DL/cyberdrop-dl) | File hosts (Cyberdrop, Bunkr, GoFile, ...) | No, install it separately |

## Features

- Download queue with retry, remove and clear finished
- Auto engine routing by URL, or pick an engine manually
- Live size tracker, transfer speed, and queue and current-file progress bars
- Activity log with save/clear
- Settings for each engine, including a gallery-dl "Update to dev" button and instaloader login, stories, highlights and tagged posts
- Built-in updater: checks this repo's GitHub releases and can install a new exe in one click

## Run from source

```
pip install -r requirements.txt
python app.py
```

## Build a Windows exe

Double-click `build.bat`. It creates a virtual environment, installs the requirements and runs PyInstaller. The result is `dist\GalleryStudio.exe`.

Put an `icon.ico` next to `build.bat` to give the exe a custom icon.

## Updates

Gallery Studio checks the latest release on this repo, on startup (can be turned off in Settings) and whenever you click **Check for updates** in the sidebar or in Settings › Updates.

- If the release has `GalleryStudio.exe` attached, the app downloads it, swaps it in and restarts.
- If there's no exe attached, or you're running from source, it opens the GitHub page instead.
- If the repo has no releases yet, it compares against `VERSION` in `app.py` on `main`.

### Publishing a new version

Releases are automatic. When `VERSION` in `app.py` changes to a version that has no release yet, the **Build and release** workflow (`.github/workflows/release.yml`) builds `GalleryStudio.exe` on a Windows runner and publishes it as release `v<version>`. The release notes come from that version's line under Version history below.

So to ship a version: bump `VERSION`, add a Version history line, and push to `main`. You can also run the workflow by hand from the repo's **Actions** tab.

## Notes

- Settings and the queue are saved to `~/.gallery_studio.json`.
- Cyberdrop-DL is found automatically if it's on your PATH or installed with uv, pipx or pip. Its version is detected so the right command (v9 or v10) is used. You can still pick a fixed syntax or edit the command in Settings.
- Cyberdrop-DL exits normally even when a site blocks it, so after each job Gallery Studio reads Cyberdrop-DL's own log (`%APPDATA%\cyberdrop-dl\Logs\downloader.log`) and marks blocked or empty runs as Failed or Needs attention, with the reason in the Activity log.
- Sites behind a login or anti-bot check (for example SimpCity, which uses DDoS-Guard) need a cookies file exported from your browser, plus that browser's user agent. Both are in Settings › Cyberdrop-DL.
- instaloader needs a login for private profiles, stories and highlights. Log in once in a terminal with `instaloader --login yourname`, then enter the same username in Settings.
- Single-file PyInstaller builds can trigger antivirus false positives. Changing `--onefile` to `--onedir` in `build.bat` usually helps.

## Version history

- **1.4**: Cyberdrop-DL auto-detection (install location and v9/v10 commands), cookies and user-agent settings, and real success/failure status from Cyberdrop-DL's log
- **1.3**: Check for updates from GitHub, with one-click install of the release exe
- **1.2**: instaloader engine for Instagram profiles
- **1.1**: gallery-dl "Update to dev" button and optional external gallery-dl executable
- **1.0**: Initial release: gallery-dl and Cyberdrop-DL queue GUI
