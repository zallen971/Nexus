# Nexus

A personal SSH, RDP, VNC and serial-console connection manager for Windows, macOS and Linux, with local terminals and an encrypted credential vault.

- **SSH** opens in tabs inside the app (xterm-256color terminal, scrollback, copy/paste, full-screen apps like vim/htop/less).
- **RDP** also opens in tabs. On Windows it uses Windows' own Remote Desktop engine; on macOS and Linux it uses **FreeRDP** (see below). Each host can be set to open in a separate window instead.
- **VNC** (Screen Sharing) opens in tabs too, on every OS: Mac desktops, and Linux or Windows machines running a VNC server. No extra software needed.
- **Console** connections to switches, routers and firewalls over a COM port / USB console cable, in tabs.
- **Local terminal** tabs: Command Prompt, Windows PowerShell or PowerShell 7 on Windows; zsh, bash, fish or PowerShell on macOS and Linux. Flip a tab between shells with its **Shell** picker.
- **Vault**: all hosts, passwords, and SSH keys are stored in one encrypted file, unlocked with a master password. The same vault file works on every OS.

## Setup on Windows (one time)

1. Install Python 3.11+ from python.org (tick **Add python.exe to PATH**).
2. Double-click `setup.bat`.
3. Double-click `run.bat` to start. On first launch you'll create your master password.

Windows on ARM (Surface Pro X, Surface Laptop/Pro with Snapdragon): use the **ARM64** installer from python.org. Every pinned package has a ready-made ARM64 build, so setup needs no compilers. If `setup.bat` ever stops with "Preparing metadata ... error" on a package, that version has no ARM64 build for your Python version: try the previous Python release, or tell whoever maintains `requirements.txt` which package failed.

Optional: `build.bat` builds `Nexus.exe`, installs it to `%LOCALAPPDATA%\Programs\Nexus`, and adds a Start Menu shortcut. To pin it, search Nexus in Start, right-click it and choose **Pin to taskbar**. Your vault is stored separately (in `%APPDATA%`), so rebuilding never touches your saved hosts.

## Setup on a Mac (one time)

1. Install Python 3.11+ (python.org installer, or `brew install python`).
2. For RDP in tabs, install [Homebrew](https://brew.sh) and Apple's command line tools (`xcode-select --install`), then `brew install freerdp`. (Without FreeRDP, RDP opens in Microsoft's free **Windows App** from the Mac App Store instead.)
3. In Terminal, `cd` into the project folder and run `./build.sh`. This sets everything up the first time, builds the RDP tab helper and installs **Nexus.app** into Applications. To run from source instead: `./setup.sh` once, then `./run.sh`.
4. Open Nexus from Launchpad or Spotlight. The first launch may need right-click > **Open** because the app isn't code-signed. To keep it in the Dock: right-click its Dock icon > Options > Keep in Dock.

The installed app carries its own copy of FreeRDP, so it keeps working if Homebrew's changes. After `brew upgrade freerdp`, run `./build.sh` again (or `./build_native.sh` when running from source).

## Setup on Linux (one time)

1. Install Python 3.11+ with venv support (Debian/Ubuntu: `sudo apt install python3 python3-venv build-essential pkg-config`).
2. Install FreeRDP 3: `sudo apt install freerdp3-x11 freerdp3-dev` (Fedora: `sudo dnf install freerdp freerdp-devel`). The `-x11` package gives the separate-window client; the `-dev` package lets `build_native.sh` build the RDP tab helper. Either one is optional.
3. `./build.sh` builds and installs Nexus for your user (`~/.local/opt/Nexus`, a `nexus` command in `~/.local/bin`, and an entry in the app menu). To run from source instead: `./setup.sh` once, then `./run.sh`.
4. For serial consoles, your user needs access to the port: `sudo usermod -aG dialout $USER` (log out and in again).

Linux support was written against FreeRDP's documented interfaces but has had less testing than Windows and macOS; please report anything odd.

### Updates

Nexus checks the **main** branch on GitHub shortly after it starts and twice a day while it's open. When there's a newer version, an **Update available** button appears at the bottom right. Click it to see what's new; **Update now** closes Nexus, then a window (Command Prompt on Windows, Terminal on a Mac) runs `git pull` and the build script in the folder Nexus was built from, and opens Nexus again when it's done (a few minutes). Your vault isn't touched. **Help > Check for updates** checks straight away, and **Settings > Updates** turns the automatic check off.

The check uses that source folder and your normal git sign-in (a private repository works), so keep the folder where it is. If it's moved or deleted, clone the repository again and run the build script once. You can also update by hand at any time: `git pull`, then `build.bat` / `./build.sh`. A copy built before update checks were added needs one update by hand.

### Download a ready-made build (GitHub Releases)

Instead of setting up Python and building, you can download an installer from the repository's **Releases** page:

- **Windows** (x64, or ARM64 for Surface and other Snapdragon PCs): a Setup file that installs Nexus for your user (no admin needed) in `%LOCALAPPDATA%\Programs\Nexus`, the same place `build.bat` uses, with a Start Menu shortcut. Remove it in **Settings > Apps**. Running a newer Setup updates it in place.
- **Mac** (Apple Silicon): a `.dmg`; open it and drag Nexus onto Applications.
- **Linux** (Linux Mint 22 or newer, Ubuntu 24.04 or newer, 64-bit Intel / AMD): a `.deb`. Double-click it and choose **Install Package**, or run `sudo apt install ./Nexus-<version>-Linux-x64.deb`. It installs to `/opt/Nexus`, with an app-menu entry and a `nexus` command, and FreeRDP for RDP tabs is included. Installing a newer `.deb` updates it in place; `sudo apt remove nexus` removes it. If you used `./build.sh` before, delete that copy so the menu opens the installed one: `rm -rf ~/.local/opt/Nexus ~/.local/bin/nexus ~/.local/share/applications/nexus.desktop`.

The installers aren't code-signed, so Windows SmartScreen and macOS ask you to confirm the first time (the release notes say how). Installed copies check for new releases instead of the main branch, and **Update available** opens the download page. Installing or uninstalling never touches your vault.

On a work computer, your organization's security policy (for example Windows Device Guard / App Control) may block unsigned programs, including a downloaded or self-built Nexus.exe and the build tools. That's set by IT: ask them whether Nexus is allowed, and to approve it if so.

To publish a release, push a version tag: `git tag v1.0.0` then `git push origin v1.0.0`. The **Release** workflow (`.github/workflows/release.yml`) builds the installers on GitHub (Windows from `installer/Nexus.iss`, Linux from `installer/build-deb.sh`), tests each one (install, check, uninstall; the `.deb` on clean Linux Mint 22.3 and Ubuntu 26.04) and attaches them to a new release, usually within 20 minutes. Pushes to `claude/` branches and **Run workflow** on the Actions tab build and test them without publishing.

### Using the same vault on more than one computer

Copy `vault.rvault` from one computer to the other (see **Vault file** below for the locations) and unlock it with the same master password. Hosts, credentials, SSH keys and notes all come across. The copies don't sync, so pick one as the main copy, or keep it in a synced folder and start the app with `--vault <path>`. Don't edit it on two machines at the same time. Terminal fonts that only exist on one OS fall back to a similar one on the other.

### What's different on a Mac

- Shortcuts use **Cmd** instead of Ctrl (Cmd+Shift+N new host, Cmd+Shift+L lock, and so on). Next/previous tab is Cmd+Shift+] / [.
- In the terminal, **Cmd+C / Cmd+V** copy and paste, and the **Control** key goes to the shell (Control+C, Control+R...). Option+Left/Right jump by word.
- In an RDP tab, **Cmd+C / V / X / A / Z...** are sent as **Ctrl+C / V / X...**, so copy and paste work the Mac way. Option is Alt. Use **Send keys** in the tab's toolbar for Ctrl+Alt+Del, the Windows key, Windows+R and Task Manager.

## Using it

- **New host** (Ctrl+Shift+N): name, group, SSH or RDP, address, port, and a saved credential.
- **Credentials** (Ctrl+Shift+K): username, password, optional domain (RDP), optional SSH private key + passphrase. One credential can be shared by many hosts, so a password change only needs updating once.
- **Notes** (Ctrl+Shift+J for a new note): the **Notes** tab in the left sidebar keeps a searchable list of notes with an editor underneath, so you can jot commands, IPs and steps while you work in SSH or RDP tabs. Notes save automatically as you type and are stored encrypted in the vault. The sidebar reopens on whichever tab you used last.
- Double-click a host to connect. Type in the search box and press Enter to connect to the first match.
- **Quick SSH** (Ctrl+Shift+T): `user@host:port` without saving a host. If you're asked for a password, you can tick **Save in Credentials for later** to keep it as a credential (for a new host, say) without saving the host.
- **Console** (Ctrl+Shift+S): connect to a serial port without saving a host (or tick *Save as a console host*).
- **Terminal** (Ctrl+Shift+E): opens your default shell. Use the arrow next to the toolbar button to pick a specific shell.
- If a host has no credential, you're asked at connect time and can save it.

### Terminal keys
| Keys | Action |
|---|---|
| Ctrl+Shift+C / Ctrl+Shift+V | Copy / paste (also right-click menu, middle-click paste) |
| Shift+PgUp / PgDn, mouse wheel, trackpad | Scrollback |
| Ctrl+mouse wheel | Font size |
| Ctrl+Shift+B | Show / hide the sidebar (also the toolbar's first button and **View > Show sidebar**) |
| Ctrl+Shift+R / D / W | Reconnect / duplicate / close tab |
| Enter (after disconnect) | Reconnect |

All app shortcuts use Ctrl+Shift (Cmd+Shift on a Mac) so normal shell keys (Ctrl+C, Ctrl+L, Ctrl+R...) go to the server.

Each tab keeps 5,000 lines of scrollback, stored compactly (a few MB even for wide windows). While you're scrolled back, new output doesn't move what you're reading, and a selection stays on the same text. Window titles sent by the server are capped at 4 KB, so a program that starts one and never finishes it can't swallow the rest of the output.

## Security design

- **Vault file**: `%APPDATA%\Nexus\vault.rvault` on Windows, `~/Library/Application Support/Nexus/vault.rvault` on a Mac, `~/.config/Nexus/vault.rvault` on Linux (plus one `.bak` of the previous save). Nexus was called RemoteVault before: if your vault is still in a `RemoteVault` folder in the same place, it keeps opening from there, and nothing needs moving. Help > About shows the vault file in use. Use `run.bat --vault D:\path\file.rvault` (or `./run.sh --vault /path/file.rvault`) to use another location. Saves never leave the vault file missing, even after a crash part-way through. If a save fails (disk full, no permission, file locked by a sync tool), Nexus says so and the change is undone, so what you see always matches the file and trying again can't create duplicates. If the vault file is ever missing but the `.bak` exists, Nexus offers to restore it.
- **Data folder** (macOS / Linux): Nexus's own folder, the RDP log (`rdp.log`, which names hosts and users) and the lock file are readable only by you, and a folder Nexus creates for `--vault` is too. A folder you made yourself (for example a synced one) is left as it is; the vault file in it is still only readable by you. On Windows these live in your own `%APPDATA%`.
- **One copy at a time**: only one copy of the app can open a given vault, so two copies can't overwrite each other's changes.
- **Encryption**: AES-256-GCM. Key derived from the master password with scrypt (N=2^17, r=8, p=1, random salt). KDF settings are authenticated, so tampering is detected, and a vault whose KDF settings are outside the expected range is refused. A new random nonce is used on every save.
- **Master password**: at least 12 characters, with a strength meter when you create or change it. If your current one is shorter, you'll get a reminder after unlocking. Changing it also re-encrypts the `.bak` copy, so the old password can't open either file. If the new vault can't be saved, the old password stays in use.
- **Auto-lock**: after 15 minutes idle by default. Typing and mouse use in RDP tabs counts as activity (on Windows too, where the Remote Desktop control takes the input directly). Change the time or turn it off in **Settings > Security**. Lock now with Ctrl+Shift+L. Locking closes any open dialogs (so no password stays on screen; unsaved edits in them are discarded), clears a password Nexus copied to the clipboard, takes RDP tabs out of full screen, and clears saved passwords from open tabs. Open sessions stay connected while locked. On the lock screen Esc does nothing, and Quit asks first if sessions are open. Reconnecting a tab afterwards fetches its credential from the vault again, or asks you if the host has none saved. The same happens after an RDP server rejects the password, so a mistyped or out-of-date password isn't tried again.
- **Stay signed in on this computer** (Settings > Security, off by default): Nexus opens without asking for the master password. Only the vault key is saved (never the master password), in the OS's per-user secret store: Windows DPAPI (encrypted to your Windows account), the macOS Keychain, or the Linux desktop keyring (needs `secret-tool`). Anyone who can use the computer as you can then open the vault, so only turn this on for a computer that's yours and protected by its own sign-in. Locking still asks for the master password. If the master password is changed on another computer, the saved key stops fitting; it's discarded and you're asked for the password.
- **SSH host keys** are verified. The first connection shows the fingerprint for you to confirm. If a key ever changes you get a prominent warning, and it defaults to Abort.
- **SSH algorithms**: weak options (CBC ciphers, 3DES, SHA-1/MD5 MACs, SHA-1 key exchange, `ssh-rsa` signatures) are turned off. For old switches or appliances that can't connect without them, edit the host and tick **Allow legacy SSH algorithms**.
- **SSH passwords** are dropped from memory once login finishes. The saved password is only sent automatically to a plain login prompt (`Password:`). Anything else, like one-time codes or "New password", is shown to you.
- **RDP passwords**: in a tab, the password goes straight to the Remote Desktop control (Windows) or to FreeRDP (macOS, Linux) in memory, so nothing is written to disk. For hosts set to open in a separate window: on Windows the password goes to Windows Credential Manager (`TERMSRV/<host>`) for your logon session only, is removed when that window closes or the app exits, and any credential you had already saved for that host is put back; the Remote Desktop client is always started from `C:\Windows\System32`. On macOS and Linux the password is written to the FreeRDP client's standard input (`/from-stdin`), so it never appears on a command line, in an `.rdp` file or in the process list. Microsoft's Windows App on a Mac can't receive a password at all; Nexus offers to copy it to the clipboard and clears the clipboard after 30 seconds, when you lock, or when you quit (unless you've copied something else since). The copy is marked so Windows leaves it out of clipboard history and cloud sync, and RDP tabs don't send it to remote computers.
- **RDP server certificates**: in a tab on macOS and Linux, the first connection to a server shows its certificate and asks whether to trust it; a changed certificate, or one issued to a different name than the one you connected to (common when connecting by IP address), gets a warning that defaults to Cancel. The fingerprint shown is always SHA-256, so you can compare it with the one on the server. Accepted certificates are remembered under `~/.config/RemoteVault/RemoteVault/` (the folder kept its old name so certificates you already accepted aren't lost). Separate FreeRDP windows trust a server's certificate on first use and refuse to connect if it later changes (FreeRDP keeps them in `~/.config/freerdp/known_hosts2`). On macOS and Linux, both tabs and separate windows only use TLS or NLA, which check the certificate. The old "standard RDP security" mode can't verify the server, so someone on the network could force it and capture the password; it's off unless a host has **RDP options > Allow legacy RDP security** ticked (only for very old servers). On Windows, Remote Desktop warns about unverified servers itself.
- **Pasting**: control characters are stripped from pasted text, so the clipboard can't smuggle in hidden key sequences. Any paste that would run straight away (multiple lines, or a line ending in Enter) asks for confirmation. Reconnecting a terminal tab resets its terminal modes, so a setting left on by the previous session (such as bracketed paste) can't skip that confirmation.
- **Builds**: dependency versions are pinned in `requirements.txt`, including the packages those pull in. `build.bat` and `build.sh` reinstall them before each build, so a build after `git pull` uses the tested versions. Executables are built without UPX compression, which often trips antivirus. To code-sign the Windows exe, set `SIGN_CERT_THUMBPRINT` before running `build.bat`. The Mac and Linux builds are not signed.

**Limits to know about:**
- While the vault is unlocked, decrypted secrets are held in the app's memory. Python can't reliably wipe that memory.
- Whoever knows your master password can open the vault, and a forgotten master password **can't be recovered**. Back up the vault file (it's encrypted, so a copy on OneDrive or a USB drive is fine).
- This is a personal tool. It has not had a professional security review. If you plan to store company admin credentials in it, check with IT/security that this is allowed under company policy.

## Local terminals

- Windows uses the built-in pseudo console (ConPTY, Windows 10 1809 or newer). macOS and Linux use a normal pseudo-terminal; on a Mac the shell is a login shell, like Terminal.app, so your usual PATH and profile apply. No extra software is needed on any OS.
- The **Shell** picker at the top of the tab switches between the shells found on the computer: Command Prompt, Windows PowerShell and PowerShell 7 on Windows; your login shell, then zsh, bash, fish and PowerShell if installed, elsewhere. Switching closes the current shell in that tab. The last shell you picked becomes the default.
- Shells start in your user folder. If a shell exits, press Enter (or **Restart**) for a new one.
- On Windows, a shell gets your normal environment without the settings the Nexus exe uses internally, so Python and other programs you run there behave as they do in a normal Command Prompt.
- Shells run as you, with your normal permissions. Locking the vault hides the window but doesn't stop running shells.

## Console connections

- Add a saved console with **New host** and protocol **Console (serial / COM port)**: pick the port, speed and line settings (most network gear uses **9600 8N1**, no flow control). Console hosts go in a **Console** group by default. Ports are `COM3` and so on on Windows, `/dev/cu.usbserial-...` on a Mac and `/dev/ttyUSB0` on Linux.
- USB console cables often get a different port name when plugged into another USB port. If the saved port isn't there, Nexus asks which port to use and remembers it.
- In the tab: change **Baud** on the fly, **Send break** for ROMMON / password recovery, and, if the host has a saved credential, **Type username** / **Type password** to send it to the login prompt.
- A serial port can only be open in one place at a time. If PuTTY, screen or a vendor tool has the port, close it first. On macOS and Linux Nexus also locks the port while it's open, so a second Nexus tab or another program that respects the lock (screen, minicom, pyserial tools) gets a clear "in use" message instead of both reading the same port.

## RDP tabs

On Windows, tabs host Microsoft's own Remote Desktop control. On macOS and Linux they are drawn by FreeRDP through a small helper library (`remotevault/native/rvrdp.c`, built by `build_native.sh`); if the helper isn't built, RDP opens in a separate window and the status bar says why. The notes below apply to both unless stated.

- The remote desktop resizes to fit the tab. For more room, hide the sidebar with the toolbar's first button (or Ctrl+Shift+B, Cmd+Shift+B on a Mac); Nexus remembers it. On Windows, while you're typing in a session the keyboard goes to the remote PC, so use the button there. On high-DPI screens like a Surface, it starts scaled and switches to sharp, native resolution a moment after you log in. That needs Windows 8.1 / Server 2012 R2 or newer on the remote side; older servers stay scaled. Moving the window to a screen with different scaling (for example from a laptop to an external monitor), or changing the scale in your OS settings, updates the remote desktop's resolution and text size to match.
- **Full screen** button (on macOS and Linux also Ctrl+Shift+Enter, Cmd+Shift+Enter on a Mac): the remote desktop fills the screen. On Windows the normal Remote Desktop bar appears at the top of the screen so you can return to the tab. On macOS and Linux the sidebar, toolbar, tabs and status bar are hidden too; move the mouse to the top edge for a bar with **Send keys**, **Exit full screen** and **Disconnect**, or press the shortcut again. Switching tabs, disconnecting or locking also leaves full screen, and the window goes back to the size it was.
- When you click inside a session, the keyboard goes to the remote PC. Use the mouse to switch tabs. On Windows, Ctrl+Alt+End sends Ctrl+Alt+Del to the remote PC; on macOS and Linux use the tab's **Send keys** menu.
- To use a separate window for a host, Edit the host and set **RDP options > Open in** to the separate-window option. On Windows that is the classic Remote Desktop window; on macOS and Linux it is the FreeRDP client (`sdl-freerdp` on a Mac, `xfreerdp` on Linux, found on your PATH), or Microsoft's Windows App on a Mac without FreeRDP. Set `NEXUS_FREERDP=/path/to/client` to use a specific client.
- Tabs always open inside the app. **Display**, **Use all monitors** and **Smart sizing** only apply to separate windows. In a tab, use the **Full screen** button: the session switches to your monitor's resolution, and fits the tab again when you return.
- FreeRDP tabs: **Share clipboard** copies text both ways (not files or images). **Share local drives** shares your home folder as a drive named "Home". Printer sharing isn't available in FreeRDP tabs. The RDP log (Help menu) records connection events for troubleshooting; it never contains passwords.
- If the embedded control can't load, Nexus opens a separate window automatically.

## VNC tabs (Screen Sharing)

For seeing another computer's screen when it doesn't run Remote Desktop, most often a Mac. The VNC client is built into Nexus (`remotevault/vnc.py`), so it works the same on Windows, macOS and Linux with nothing to install.

- **On a Mac you want to reach**, turn on **System Settings > General > Sharing > Screen Sharing**. In Nexus, add a host with protocol **VNC**, port 5900, and a credential with your Mac account name and password.
- **Other VNC servers** (TigerVNC, x11vnc, TightVNC, UltraVNC, RealVNC with VNC password sign-in): leave the username empty and use the VNC password.
- The tab works like an RDP tab: **Full screen** (Ctrl+Shift+Enter, Cmd+Shift+Enter on a Mac), the collapsible sidebar, **Send keys**, Disconnect / Reconnect, and text copy and paste both ways. Characters outside Latin-1 (e.g. emoji) are pasted as `?`, a limit of the VNC clipboard.
- VNC can't change the remote screen's resolution, so the screen is scaled to fit the tab.
- On a Mac keyboard, Command is sent as Command, Option as Option. From Windows or Linux, the Windows key is sent as Command.
- **Security:** VNC encrypts the sign-in (Apple's method uses Diffie-Hellman and AES; the classic VNC password uses DES), but not the screen or what you type. Use it on your own network, or through a VPN. The password stays in memory only, like RDP.
- Apple's Screen Sharing sign-in is implemented from its documented behaviour but needs testing against your own Mac; the classic VNC parts are tested against TigerVNC and x11vnc.

## Developing on another OS

The code is one package for all three platforms. Windows-only parts (ConPTY, the ActiveX control, Credential Manager) are guarded by platform checks, and their counterparts live in `pty_process.py`, `rdp_native.py` and the FreeRDP functions in `rdp.py`. `platform_utils.py` holds the small differences: data folder, default fonts, shortcut labels.

## Supported SSH keys

OpenSSH or PEM private keys: Ed25519, ECDSA, RSA. PuTTY `.ppk` keys first need converting: open them in PuTTYgen and use **Conversions → Export OpenSSH key**.

## Project layout

```
main.py                      entry point
remotevault/platform_utils.py  OS differences: data folder, fonts, shortcut labels
remotevault/vault.py         encrypted vault (hosts, credentials, known host keys, settings)
remotevault/ssh_session.py   paramiko session on a background thread
remotevault/terminal_widget.py  pyte-based terminal emulator widget
remotevault/flow.py          terminal I/O off the UI thread: background writer, output backpressure
remotevault/secure_clipboard.py  copied passwords: auto-clear, kept out of clipboard history and RDP
remotevault/updates.py       update check (git fetch of main in the source folder) and update.bat / update.sh launcher
remotevault/conpty.py        Windows pseudo console for local terminals
remotevault/pty_process.py   macOS / Linux pseudo-terminal for local terminals
remotevault/local_shell.py   local terminal tab and shell discovery
remotevault/serial_console.py  serial console tab and settings
remotevault/rdp.py           separate-window RDP: mstsc + Credential Manager (Windows), FreeRDP client or Windows App (macOS, Linux)
remotevault/rdp_tab.py       embedded RDP tab on Windows (Microsoft RDP ActiveX control)
remotevault/rdp_native.py    embedded RDP tab on macOS / Linux (FreeRDP via remotevault/native/rvrdp.c)
remotevault/vnc.py           VNC tab on all OSes (RFB client: Apple and VNC password sign-in, ZRLE)
remotevault/dialogs.py       unlock, host editor, credentials, settings
remotevault/notes_panel.py   notes sidebar
remotevault/theme.py         shared dark theme and icons
remotevault/assets/          app logo shown in the app (icon.ico / icon.icns / icon.png are the OS icons)
remotevault/main_window.py   host tree, tabs, auto-lock
setup.bat / run.bat / build.bat   Windows scripts;  setup.sh / run.sh / build.sh / build_native.sh  macOS and Linux
Nexus.spec                   PyInstaller build for all three OSes
```

## Ideas for later

SFTP file browser, jump hosts / bastion, SSH port forwarding, import from PuTTY or `~/.ssh/config`, split panes, and a session log to file.
