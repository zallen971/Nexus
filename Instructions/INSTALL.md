# Nexus install guide

Download the installer for your computer from the latest release:
https://github.com/zallen971/Nexus/releases/latest

| Computer | File |
|---|---|
| Windows PC (Intel / AMD) | `Nexus-<version>-Windows-x64-Setup.exe` |
| Windows on ARM (Surface with Snapdragon) | `Nexus-<version>-Windows-ARM64-Setup.exe` |
| Mac with Apple Silicon (M1 or newer) | `Nexus-<version>-macOS-AppleSilicon.dmg` |
| Linux Mint 22+ / Ubuntu 24.04+ (64-bit) | `Nexus-<version>-Linux-x64.deb` |

## Where the vault goes

The vault file is always named **`vault.rvault`**.

| OS | Folder | Quick way to open it |
|---|---|---|
| Windows | `%APPDATA%\Nexus\` | Press **Win+R**, type `%APPDATA%\Nexus`, press Enter |
| Mac | `~/Library/Application Support/Nexus/` | In Finder press **Cmd+Shift+G** and paste the path |
| Linux | `~/.config/Nexus/` | In the file manager, open your home folder and press **Ctrl+H** to show hidden folders |

Not sure which file Nexus is using? Open **Help > About** in Nexus.

## Install

**Windows**
1. Run the Setup file. You don't need admin rights.
2. If SmartScreen says "Windows protected your PC", click **More info**, then **Run anyway**. The installer isn't code-signed.
3. Nexus is in the Start Menu. To remove it, go to **Settings > Apps**.

**Mac**
1. Open the `.dmg` and drag **Nexus** onto **Applications**.
2. The first time, macOS refuses to open it because it isn't signed by Apple. Go to **System Settings > Privacy & Security**, scroll down, and click **Open Anyway**.

**Linux (Mint)**
1. Double-click the `.deb` and click **Install Package**. You can also run `sudo apt install ./Nexus-<version>-Linux-x64.deb` in the download folder.
2. Nexus is in the app menu. To remove it: `sudo apt remove nexus`.
3. For serial consoles, run `sudo usermod -aG dialout $USER` once, then log out and back in.

## Copy your vault to another computer

1. Close Nexus on both computers.
2. Copy `vault.rvault` from the old computer's vault folder (see the table above). The same file works on Windows, Mac and Linux.
3. Put it in the new computer's vault folder. Create the `Nexus` folder if it isn't there yet.
   - If a `vault.rvault` is already there, rename it first if it has anything you want to keep, because copying replaces it.
   - On Linux, you can do this step with one command from the folder where the copied file is: `mkdir -p ~/.config/Nexus && cp vault.rvault ~/.config/Nexus/ && chmod 600 ~/.config/Nexus/vault.rvault`
4. Open Nexus and unlock it with your usual master password.
5. "Stay signed in" doesn't carry over. Turn it on again in **Settings > Security** if you want it.

## Updating

When a new version is out, Nexus shows **Update available** at the bottom right. Click it to open the download page, then run the new installer over the old one. Updating or uninstalling never touches your vault.
