"""Go back or forward between saved versions of the Clean Video Tool.

Saved versions are never changed. Videos, Keep/Drop choices and previews are not touched.

    change_version.py                       show the list and ask
    change_version.py --save "what changed" save the tool as it is now, as the next version
    change_version.py --use 1               switch without asking"""
import hashlib, json, os, shutil, sys, time
from pathlib import Path

TOOL = Path(__file__).resolve().parent
STORE = TOOL / "versions"
CODE = TOOL / "program"                                   # versions 1 and 2 have their code in the main folder instead
OWN = {"change_version.py", "4_CHANGE_VERSION.bat"}      # these stay the same in every version


def now_files():
    places = [TOOL, CODE] if CODE.is_dir() else [TOOL]
    return {p.relative_to(TOOL).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for place in places for p in sorted(place.iterdir())
            if p.is_file() and p.suffix.lower() in {".py", ".html", ".bat", ".txt"} and p.name not in OWN}


def versions():
    found = {}
    for p in STORE.glob("version-*/about.json"):
        about = json.loads(p.read_text(encoding="utf-8"))
        found[about["number"]] = dict(about, folder=p.parent)
    return dict(sorted(found.items()))


def current():
    """The version in use, or None if the tool has changes that are not saved."""
    files, last = now_files(), STORE / "in-use.txt"
    same = [n for n, v in versions().items() if v["files"] == files]
    if last.exists() and last.read_text().strip().isdigit() and int(last.read_text()) in same:
        return int(last.read_text())
    return same[-1] if same else None


def save(note):
    n = max(versions(), default=0) + 1
    files, part, folder = now_files(), STORE / f"unfinished-{n}", STORE / f"version-{n}"
    if part.exists():
        shutil.rmtree(part)
    part.mkdir(parents=True)
    for name in files:
        (part / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(TOOL / name, part / name)
    about = {"number": n, "date": time.strftime("%d %b %Y"), "note": note, "files": files}
    (part / "about.json").write_text(json.dumps(about, ensure_ascii=False, indent=1), encoding="utf-8")
    part.rename(folder)
    (STORE / "in-use.txt").write_text(str(n))
    print(f"Saved as Version {n}: {note}")
    return n


def use(n):
    v = versions().get(n)
    if not v:
        sys.exit(f"There is no Version {n}. Nothing was changed.")
    for name, code in v["files"].items():
        p = v["folder"] / name
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != code:
            sys.exit(f"Version {n} is damaged ({name}). Nothing was changed.")
    if current() is None:
        print("The tool has changes that were not saved, so I am saving them first.")
        save("Changes saved before switching")
    old = now_files()
    for name in v["files"]:                         # copy everything first, then swap
        (TOOL / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(v["folder"] / name, TOOL / (name + ".new"))
    for name in v["files"]:
        os.replace(TOOL / (name + ".new"), TOOL / name)
    for name in set(old) - set(v["files"]):         # belongs to another version, where it is saved
        (TOOL / name).unlink()
    for place in (TOOL, CODE):
        shutil.rmtree(place / "__pycache__", ignore_errors=True)
    if CODE.is_dir() and not any(CODE.iterdir()):
        CODE.rmdir()
    (STORE / "in-use.txt").write_text(str(n))
    print(f"\nDone. You are now using Version {n}.")


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if args[:1] == ["--save"] and len(args) == 2:
        return save(args[1])
    if args[:1] == ["--use"] and len(args) == 2 and args[1].isdigit():
        return use(int(args[1]))
    if args:
        sys.exit(__doc__)
    all_versions, n = versions(), current()
    print("CHANGE VERSION\nClose the app or the editor first.\n")
    print(f"You are using: Version {n}\n" if n else "You are using: a tool with changes that are not saved yet\n")
    for k, v in all_versions.items():
        print(f"  {k:<3} {v['date']}   {v['note']}" + ("   (in use)" if k == n else ""))
    print("\n  S   save the tool as it is now, as a new version" if n is None else "")
    answer = input("\nType a number and press Enter (only Enter = cancel): ").strip()
    if answer.isdigit():
        if int(answer) == n:
            print(f"\nYou are already using Version {n}.")
        else:
            use(int(answer))
    elif answer.lower() == "s" and n is None:
        save(input("What changed, in a few words? ").strip() or "No note")
    else:
        print("\nCancelled. Nothing was changed.")


if __name__ == "__main__":
    main()
