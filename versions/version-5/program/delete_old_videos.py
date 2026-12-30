"""Clears everything from the videos you have finished: recording, finished video and helper files.

It asks once. A recording that has no finished video yet is always kept."""
import ctypes, os, re, sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
RAW, WORK, DONE = TOOL / "raw-videos", TOOL / "editor-files", TOOL / "finished-videos"
VIDEOS = {".mov", ".mp4", ".m4v", ".mkv", ".avi", ".webm", ".mts", ".3gp"}
HELPER = re.compile(r"(.+)_(?:words\.json|edit\.json|edit\.json\.part|cuts\.txt)$")
PREVIEW = re.compile(r"(.+)_\d+_(?:preview(?:\.part)?\.mp4|thumb\.jpg|words\.json|heard\.json|edit\.json(?:\.part)?)$")


def files(folder):
    return sorted(p for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []


def find():
    """(helper files, recordings that have a finished video, finished videos, names still waiting)"""
    finished = {p: m.group(1) for p in files(DONE) if (m := re.match(r"(.+)_clean(?:_v\d+)?\.mp4$", p.name))}
    made = set(finished.values())
    raw = [p for p in files(RAW) if p.suffix.lower() in VIDEOS]
    waiting = {p.stem for p in raw} - made              # not finished yet: keep their choices
    helpers = [p for p in files(RAW) if (m := HELPER.match(p.name)) and m.group(1) not in waiting]
    helpers += [p for p in files(WORK) if (m := PREVIEW.match(p.name)) and m.group(1) not in waiting]
    helpers += [p for p in files(DONE) if p.name.endswith(".unfinished.mp4")]
    return helpers, [p for p in raw if p.stem in made], list(finished), sorted(waiting)


class Op(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("func", ctypes.c_uint), ("src", ctypes.c_void_p), ("dst", ctypes.c_void_p),
                ("flags", ctypes.c_ushort), ("aborted", ctypes.c_int), ("maps", ctypes.c_void_p), ("title", ctypes.c_void_p)]


def recycle(path):
    """Windows Recycle Bin. Windows asks first if a file is too big for the bin."""
    src = ctypes.create_unicode_buffer(str(path) + "\0")
    op = Op(None, 3, ctypes.addressof(src), None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000, 0, None, None)
    ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))


def clear(paths, for_good):
    done, failed = 0, []
    for p in paths:
        try:
            p.unlink() if for_good else recycle(p)
        except OSError:
            pass
        if p.exists():
            failed.append(p.name)
        else:
            done += 1
    print(f"\n{done} files " + ("deleted for good." if for_good else "moved to the Recycle Bin."))
    if failed:
        print("Not removed: " + ", ".join(failed))
        print("Close the editor's black window and any video player, then run this again.")
    elif not for_good:
        print("To get the space back, empty the Recycle Bin.")


def size(paths):
    return f"{sum(p.stat().st_size for p in paths) / 1e6:.0f} MB"


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    if os.name != "nt":
        sys.exit("This works on Windows only.")
    helpers, raw, finished, waiting = find()
    print("DELETE OLD VIDEOS\n")
    if waiting:
        print("KEPT, because these have no finished video yet: " + ", ".join(waiting) + "\n")
    everything = helpers + raw + finished
    if not everything:
        print("Nothing to delete. You can start a new video.")
        return
    for title, group in (("Finished videos", finished), ("Raw recordings", raw), ("Helper files", helpers)):
        if group:
            print(f"{title} ({size(group)})")
            for p in group:
                print("   " + p.name)
    print("\nHave you saved or uploaded the finished videos you want? They will be removed too.\n")
    print("  Y       move everything above to the Recycle Bin (you can bring it back)")
    print("  DELETE  delete everything above for good (you cannot bring it back)")
    print("  Enter   cancel")
    answer = input("\nType your choice and press Enter: ").strip()
    if answer.lower() in ("y", "yes"):
        clear(everything, False)
    elif answer.upper() == "DELETE":
        clear(everything, True)
    else:
        print("\nCancelled. Nothing was removed.")


if __name__ == "__main__":
    main()
