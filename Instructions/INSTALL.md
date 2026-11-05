# Building and Installing RDP-SSH-APP on Linux Mint

These steps build RDP-SSH-APP into a standalone desktop application, install it, and add it to the Cinnamon panel. They were written for Linux Mint (Cinnamon) but should work on most Ubuntu-based distributions.

> Do not use `sudo` for any step unless it is shown below. Running the app or the build as root causes display errors and leaves root-owned files in the project folder.

---

## 1. Install system dependencies

Qt 6.5 and newer needs `libxcb-cursor0` to open windows on X11. The `python3-venv` package is needed to create a virtual environment.

```bash
sudo apt install libxcb-cursor0 python3-venv
```

## 2. Set up the Python environment

From the project folder:

```bash
cd ~/Documents/RDP-SSH-APP
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pip install pyinstaller
```

Your prompt should start with `(venv)` after the `source` command. Every later step that uses `python` or `pip` must be run with the environment active.

To confirm the app runs from source:

```bash
./run.sh
```

## 3. Build the standalone app

```bash
python -m PyInstaller --windowed --name rdp-ssh-app main.py
```

The build output is placed in `dist/rdp-ssh-app/`. Test it before installing:

```bash
./dist/rdp-ssh-app/rdp-ssh-app
```

## 4. Install to /opt

```bash
sudo cp -r dist/rdp-ssh-app /opt/
```

## 5. Create the desktop launcher

First, find the app's window class. With the app open, run the command below and click the app window:

```bash
xprop WM_CLASS
```

The output looks like `WM_CLASS(STRING) = "rdp-ssh-app", "RdpSshApp"`. Use the second value for `StartupWMClass` below.

Create the launcher file:

```bash
nano ~/.local/share/applications/rdp-ssh-app.desktop
```

Paste the following, replacing `RdpSshApp` with your value from `xprop`:

```ini
[Desktop Entry]
Type=Application
Name=RDP-SSH App
Exec=/opt/rdp-ssh-app/rdp-ssh-app
Path=/opt/rdp-ssh-app
Icon=utilities-terminal
Terminal=false
Categories=Network;
StartupWMClass=RdpSshApp
```

Make it executable:

```bash
chmod +x ~/.local/share/applications/rdp-ssh-app.desktop
```

To use a custom icon, set `Icon=` to the full path of a `.png` or `.svg` file.

## 6. Pin to the panel

Open the Mint menu, search for **RDP-SSH App**, right-click it, and choose **Add to panel**. You can also drag it from the menu onto the panel.

---

## Updating the app

After changing the code, rebuild and reinstall:

```bash
cd ~/Documents/RDP-SSH-APP
source venv/bin/activate
rm -rf build dist
python -m PyInstaller --windowed --name rdp-ssh-app main.py
sudo rm -rf /opt/rdp-ssh-app
sudo cp -r dist/rdp-ssh-app /opt/
```

The panel launcher does not need to change.

## Recommended .gitignore entries

Build output and the virtual environment should not be committed:

```
venv/
build/
dist/
__pycache__/
```

The generated `rdp-ssh-app.spec` file can be committed if you want to keep build settings consistent.

---

## Troubleshooting

**`Could not load the Qt platform plugin "xcb"` / `xcb-cursor0 or libxcb-cursor0 is needed`**
Install the missing library with `sudo apt install libxcb-cursor0`. To see any other missing libraries, run the app with `QT_DEBUG_PLUGINS=1 ./run.sh`. Common additional packages are `libxkbcommon-x11-0`, `libxcb-icccm4`, `libxcb-keysyms1` and `libxcb-render-util0`.

**`pyinstaller: command not found` or `No module named PyInstaller`**
The virtual environment is not active, or PyInstaller is not installed in it. Run `source venv/bin/activate`, check that the prompt starts with `(venv)`, then run `pip install pyinstaller`. Do not use `sudo`, because root uses the system Python and cannot see the virtual environment.

**`error: externally-managed-environment` when running pip**
Newer Mint versions block `pip install` outside a virtual environment. Create and activate the virtual environment in step 2 first.

**`PermissionError: [Errno 13] Permission denied` during the build**
An earlier `sudo` run created root-owned files. Restore ownership and clean up, replacing `USERNAME` with your username:

```bash
sudo chown -R USERNAME:USERNAME ~/Documents/RDP-SSH-APP
rm -rf build dist
```

**The app cannot be pinned to the panel**
The panel can only pin apps that have a `.desktop` launcher. Complete step 5, then pin the app from the Mint menu.

**The pinned icon opens a second, separate icon when the app runs**
`StartupWMClass` in the launcher does not match the app's window class. Re-run `xprop WM_CLASS` and update the value.

**The app cannot save settings or files after installing to /opt**
`/opt` is owned by root, so the app cannot write inside its own install folder. The app should save user data to a location in the home folder, such as `~/.config/rdp-ssh-app/`.

**`ensurepip is not available` when creating the virtual environment**
Install the venv package with `sudo apt install python3-venv`, then try again.
