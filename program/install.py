"""Installs what the app needs and puts its icon on the desktop and in the Start menu."""
import os, subprocess, sys
from pathlib import Path

PROGRAM = Path(__file__).resolve().parent
TOOL = PROGRAM.parent
SHORTCUT = r"""
$shell = New-Object -ComObject WScript.Shell
foreach ($place in 'Desktop', 'Programs') {
  $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath($place)) 'Clean Video.lnk'))
  $link.TargetPath = $env:CV_PYTHON
  $link.Arguments = '"' + $env:CV_START + '"'
  $link.WorkingDirectory = $env:CV_FOLDER
  $link.IconLocation = $env:CV_ICON
  $link.Description = 'Clean Video'
  $link.Save()
}
"""


def main():
    if not (3, 12) <= sys.version_info[:2] <= (3, 14) or sys.maxsize < 2 ** 32:
        sys.exit(f"This laptop has Python {sys.version_info[0]}.{sys.version_info[1]}. The app needs Python 3.14 (64-bit).\n"
                 "Get it from https://www.python.org/downloads/ and run this file again.")
    print("Installing what the app needs. This can take a few minutes...\n")
    if subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(PROGRAM / "requirements.txt")]).returncode:
        sys.exit("\nSetup did NOT finish. Check your internet and read the error above.")
    if os.name != "nt":
        print("\nReady. Start the app with: python3 program/app.py")
        return
    windowed = Path(sys.executable).with_name("pythonw.exe")
    env = dict(os.environ, CV_PYTHON=str(windowed if windowed.exists() else sys.executable), CV_FOLDER=str(TOOL),
               CV_START=str(TOOL / "Clean Video.pyw"), CV_ICON=str(TOOL / "app.ico"))
    if subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", SHORTCUT], env=env).returncode:
        sys.exit("\nThe app is installed, but the icon could not be made. Double-click 'Clean Video.pyw' to start it.")
    print("\nSetup finished. Double-click the 'Clean Video' icon on your desktop.")


if __name__ == "__main__":
    main()
