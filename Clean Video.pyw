"""What the desktop icon starts. It stays the same in every version of the tool."""
import os, subprocess, sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent
CODE = TOOL / "program" if (TOOL / "program" / "app.py").exists() else TOOL     # versions 1 and 2 have no program folder
sys.path.insert(0, str(CODE))
os.chdir(TOOL)


def tell(text):
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Clean Video", 0x40)
    else:
        print(text)


class Quiet(subprocess.Popen):
    """Helper programs run without flashing black windows."""
    def __init__(self, *a, **k):
        if os.name == "nt":
            k["creationflags"] = k.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        if k.get("stdin") is None and len(a) < 4:
            k["stdin"] = subprocess.DEVNULL
        super().__init__(*a, **k)


if not (CODE / "app.py").exists():
    tell("The version you are using has no app window.\n\nDrag your video onto 2_DROP_VIDEO_HERE.bat, "
         "or choose a newer version with 4_CHANGE_VERSION.bat.")
else:
    (TOOL / "editor-files").mkdir(exist_ok=True)
    log = TOOL / "editor-files" / "app-log.txt"
    try:
        out = open(log, "a" if log.exists() and log.stat().st_size < 300_000 else "w", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stderr = out
        subprocess.Popen = Quiet
        import app
        app.main()
    except ModuleNotFoundError as exc:
        tell(f"Something is not installed yet ({exc.name}).\n\nDouble-click 1_INSTALL_App.bat in the clean-video-tool folder, then try again.")
    except Exception as exc:
        import traceback
        traceback.print_exc()
        tell(f"The app could not start.\n\n{exc}\n\nDetails are in editor-files\\app-log.txt")
