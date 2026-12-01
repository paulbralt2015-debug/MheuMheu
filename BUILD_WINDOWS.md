# Build MheuMheu for Windows

The GitHub Actions workflow at `.github/workflows/windows-exe.yml` builds a
64-bit Windows application using Python, PyInstaller and the PySide6 Qt runtime.
It does not use CMake, MSVC or Ninja.

## Automatic build

1. Push a commit to `main` or `windows-exe-build`, or run the workflow manually
   from the Actions tab.
2. Open the completed **Build MheuMheu for Windows** run.
3. Download the **MheuMheu-Windows-x64** artifact.
4. Extract `MheuMheu-Windows-x64.zip` and run `MheuMheu.exe`.

Keep the extracted folder intact: the executable uses the bundled Qt files,
FFmpeg, FFprobe and the `data` directory.

## Local build

On 64-bit Windows with Python 3.11 and FFmpeg/FFprobe on PATH:

```powershell
python -m pip install -r requirements.txt pyinstaller
python -m compileall -q mmtv_app.py mmtv_core.py MheuMheu.py
python mmtv_app.py selftest --res data
python -m PyInstaller --noconfirm --clean --onedir --windowed --name MheuMheu --collect-all PySide6 --add-data "data;data" MheuMheu.py
```

For the distributable package, copy `ffmpeg.exe`, `ffprobe.exe` and any
FFmpeg DLLs beside `dist/MheuMheu/MheuMheu.exe`, then zip the complete
`dist/MheuMheu` directory.

The package includes the repository's `data` folder. Only distribute those
data files if you have the rights to redistribute them.
