# Clean Video Tool

Rahul's local video cutter. Reply to him in short, simple English.

## Versions: follow this for every change

- Saved versions are in `versions/version-N`. Never edit, rename or delete them.
- Before changing the tool, check that it is saved. If its files differ from every saved version, run `python3 change_version.py --save "what changed"` first.
- Make the change on the version in use (`versions/in-use.txt`) and test it. Then save it as a new version with `--save "short note in simple words"`.
- To go back or forward: `python3 change_version.py --use N`, or Rahul double-clicks `4_CHANGE_VERSION.bat`.
- Shared by all versions, not saved in them: `change_version.py`, `4_CHANGE_VERSION.bat`, `Clean Video.pyw`, `app.ico`, `README.md`, `.gitignore`, `.gitattributes` and this file.

## Locked versions

Rahul wants versions always locked. `program/requirements.txt` pins every package with `==`, and `LOCKED_MODEL` pins the speech model. Never loosen them. To update one, test the whole app, then save a new version.

## How it fits together

All code is in `program/`. The main folder has only what Rahul clicks or reads, his video folders, and the files shared by all versions. Versions 1 and 2 are older and keep their code in the main folder, so `Clean Video.pyw` and `change_version.py` must support both layouts, and `app.ico` must stay in the main folder.

The desktop icon runs `Clean Video.pyw`, which runs `program/app.py` (local server on 127.0.0.1, `home.html`). It opens a video with `clean_video.prepare` and serves `editor.html` through `editor.py`. Rahul plans to put this folder on GitHub: never add videos or `editor-files` to it.
