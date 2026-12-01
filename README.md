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

## Run from source

```
pip install -r requirements.txt
python app.py
```

## Build a Windows exe

Double-click `build.bat`. It creates a virtual environment, installs the requirements and runs PyInstaller. The result is `dist\GalleryStudio.exe`.

Put an `icon.ico` next to `build.bat` to give the exe a custom icon.

## Notes

- Settings and the queue are saved to `~/.gallery_studio.json`.
- Cyberdrop-DL's command line changed between v9 and v10. Check `cyberdrop-dl --help` and adjust the command template in Settings if needed.
- instaloader needs a login for private profiles, stories and highlights. Log in once in a terminal with `instaloader --login yourname`, then enter the same username in Settings.
- Single-file PyInstaller builds can trigger antivirus false positives. Changing `--onefile` to `--onedir` in `build.bat` usually helps.

## Version history

- **1.2**: instaloader engine for Instagram profiles
- **1.1**: gallery-dl "Update to dev" button and optional external gallery-dl executable
- **1.0**: Initial release: gallery-dl and Cyberdrop-DL queue GUI
