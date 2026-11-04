# RemoteVault

A personal SSH + RDP connection manager for Windows with an encrypted credential vault.

- **SSH** opens in tabs inside the app (xterm-256color terminal, scrollback, copy/paste, full-screen apps like vim/htop/less).
- **RDP** also opens in tabs, using Windows' own Remote Desktop engine, so the sessions behave like normal Remote Desktop. Each host can be set to open in a separate Remote Desktop window instead.
- **Vault**: all hosts, passwords, and SSH keys are stored in one encrypted file, unlocked with a master password.

## Setup (one time)

1. Install Python 3.11+ from python.org (tick **Add python.exe to PATH**).
2. Double-click `setup.bat`.
3. Double-click `run.bat` to start. On first launch you'll create your master password.

Optional: `build.bat` builds `RemoteVault.exe`, installs it to `%LOCALAPPDATA%\Programs\RemoteVault`, and adds a Start Menu shortcut. To pin it, search RemoteVault in Start, right-click it and choose **Pin to taskbar**. Your vault is stored separately (in `%APPDATA%`), so rebuilding never touches your saved hosts.

## Using it

- **New host** (Ctrl+Shift+N): name, group, SSH or RDP, address, port, and a saved credential.
- **Credentials** (Ctrl+Shift+K): username, password, optional domain (RDP), optional SSH private key + passphrase. One credential can be shared by many hosts, so a password change only needs updating once.
- Double-click a host to connect. Type in the search box and press Enter to connect to the first match.
- **Quick SSH** (Ctrl+Shift+T): `user@host:port` without saving a host.
- If a host has no credential, you're asked at connect time and can save it.

### Terminal keys
| Keys | Action |
|---|---|
| Ctrl+Shift+C / Ctrl+Shift+V | Copy / paste (also right-click menu, middle-click paste) |
| Shift+PgUp / PgDn, mouse wheel | Scrollback |
| Ctrl+mouse wheel | Font size |
| Ctrl+Shift+R / D / W | Reconnect / duplicate / close tab |
| Enter (after disconnect) | Reconnect |

All app shortcuts use Ctrl+Shift so normal shell keys (Ctrl+C, Ctrl+L, Ctrl+R...) go to the server.

## Security design

- **Vault file**: `%APPDATA%\RemoteVault\vault.rvault` (plus one `.bak` of the previous save). Use `run.bat --vault D:\path\file.rvault` to use another location.
- **Encryption**: AES-256-GCM. Key derived from the master password with scrypt (N=2^17, r=8, p=1, random salt). KDF settings are authenticated, so tampering is detected. A new random nonce is used on every save.
- **Auto-lock**: after 15 minutes idle by default (Settings). Lock now with Ctrl+Shift+L. Open SSH sessions stay connected while locked; the window is hidden until you unlock.
- **SSH host keys** are verified. The first connection shows the fingerprint for you to confirm. If a key ever changes you get a prominent warning, and it defaults to Abort.
- **RDP passwords**: in a tab, the password goes straight to the Remote Desktop control in memory, so nothing is written to disk. For hosts set to open in a separate window, the password goes to Windows Credential Manager (`TERMSRV/<host>`) for your logon session only. It's removed when that window closes or the app exits. In both cases it never appears on a command line or in an `.rdp` file.
- Multi-line pastes ask for confirmation, so you can't run a block of commands by accident.

**Limits to know about:**
- While the vault is unlocked, decrypted secrets are held in the app's memory. Python can't reliably wipe that memory.
- Whoever knows your master password can open the vault, and a forgotten master password **can't be recovered**. Back up the vault file (it's encrypted, so a copy on OneDrive or a USB drive is fine).
- This is a personal tool. It has not had a professional security review. If you plan to store company admin credentials in it, check with IT/security that this is allowed under company policy.

## RDP tabs

- The remote desktop resizes to fit the tab. On high-DPI screens like a Surface, it starts scaled and switches to sharp, native resolution a moment after you log in. That needs Windows 8.1 / Server 2012 R2 or newer on the remote side; older servers stay scaled.
- **Full screen** button: the normal Remote Desktop bar appears at the top of the screen so you can return to the tab.
- When you click inside a session, the keyboard goes to the remote PC. Use the mouse to switch tabs. Ctrl+Alt+End sends Ctrl+Alt+Del to the remote PC.
- To use the classic separate window for a host, Edit the host and set **RDP options > Open in > Separate Remote Desktop window**.
- If the embedded control can't load, RemoteVault opens a separate Remote Desktop window automatically.

## Supported SSH keys

OpenSSH or PEM private keys: Ed25519, ECDSA, RSA. PuTTY `.ppk` keys first need converting: open them in PuTTYgen and use **Conversions → Export OpenSSH key**.

## Project layout

```
main.py                      entry point, dark theme
remotevault/vault.py         encrypted vault (hosts, credentials, known host keys, settings)
remotevault/ssh_session.py   paramiko session on a background thread
remotevault/terminal_widget.py  pyte-based terminal emulator widget
remotevault/rdp.py           separate-window RDP: .rdp file + Credential Manager handoff to mstsc
remotevault/rdp_tab.py       embedded RDP tab (Microsoft RDP ActiveX control)
remotevault/dialogs.py       unlock, host editor, credentials, settings
remotevault/main_window.py   host tree, tabs, auto-lock
```

## Ideas for later

SFTP file browser, jump hosts / bastion, SSH port forwarding, import from PuTTY or `~/.ssh/config`, split panes, and a session log to file.
