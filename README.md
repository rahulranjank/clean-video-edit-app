# Clean Video

Turns a raw talking video into a clean one, on your own Windows laptop. It writes down what you say, keeps the last complete take of each line, removes repeats and long pauses, and joins the cuts smoothly. You check every line in a simple editor before the video is made.

Your videos never leave the laptop. After the first setup it also works without the internet.

## Install on any Windows laptop

1. Install [Python](https://www.python.org/downloads/) 3.14, 64-bit (3.12 and 3.13 also work) and [Git](https://git-scm.com/downloads/).
2. Get this folder: `git clone <this repository>`, or on GitHub press **Code**, then **Download ZIP**, and unzip it.
3. Put the folder where it can stay, then double-click `1_INSTALL_App.bat`.
4. Double-click the **Clean Video** icon on your desktop.

The first video also downloads the speech model (about 1.6 GB). This happens once on each laptop. 8 GB of memory is enough if other big apps are closed. If you move the folder later, run `1_INSTALL_App.bat` again to fix the icon.

## Put this folder on GitHub

1. Go to [github.com/new](https://github.com/new), create a repository, and choose **Private** if you do not want others to see it. Leave **Add a README** unchecked because this folder already has one.
2. Open this folder in File Explorer, click the address bar, type `cmd`, and press **Enter**.
3. Run these commands one at a time. Replace the URL with your repository's URL:

   ```text
   git add .
   git commit -m "Clean Video version 1"
   git remote add origin https://github.com/YOUR-NAME/clean-video.git
   git push -u origin clean-video-edit-app
   ```

   If a browser opens, sign in to GitHub and allow access. If Git asks who you are, set your name and email, then run the commit and push commands again:

   ```text
   git config --global user.name "Your Name"
   git config --global user.email "your-email"
   ```

Every package and the speech model are locked to exact versions (`requirements.txt`, and `LOCKED_MODEL` in `clean_video.py`), so each laptop gets the same tested app.

## Use

Choose a video, check the lines, press **Make my video**, then **Download**. More help is in `HOW_TO_USE.txt`.

It is set for Hindi and Hinglish. For English, change `LANGUAGE` at the top of `clean_video.py`.

## What is not on GitHub

Your recordings, finished videos and choices (`raw-videos`, `finished-videos`, `editor-files`) stay on the laptop. `.gitignore` keeps them out.

## Files

| File | What it does |
| --- | --- |
| `Clean Video.pyw` | What the icon starts |
| `app.py`, `home.html` | The app window and the list of videos |
| `editor.py`, `editor.html` | The editor page |
| `clean_video.py` | Listening, choosing takes, cutting and joining. Settings are at the top |
| `takes.py` | The rules for choosing the first cut |
| `change_version.py`, `versions/` | Go back to an older version of the tool |

The page font is Mukta by Ek Type (SIL Open Font License 1.1).
