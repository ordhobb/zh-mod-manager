# C&C Generals: Zero Hour — Mod Manager

A cross-platform (Windows + Linux), crash-safe desktop mod manager for *Command & Conquer: Generals – Zero Hour*.

- **Zero deletion:** Original game files are only ever renamed (`.OFF`) and renamed back.
- **Hidden disabled archives:** Any disabled `.big` under `Mods/` or parked inside a swapped original folder automatically carries `.OFF` (case-sensitive) so Zero Hour never loads duplicate or inactive archives.
- **Crash-safe journal:** Every swap operation is written as `pending` to `Mods/_manager/state.json` before executing and flipped to `done` immediately after.
- **Portable relative paths:** Moving the entire game folder—or dual-booting Windows/Linux on the same folder—keeps working with no reconfiguration.

---

## 1. Place the manager in the game root

Copy the built portable executable directly into your Zero Hour installation folder (next to `generals.exe`, `Data/`, `Art/`, and `*.big`):

```text
Zero Hour/
  ModManager        (or ModManager.exe on Windows)
  generals.exe
  Data/
  Art/
  *.big
  Mods/             (created automatically on first launch)
    _manager/       (config.json, state.json, logs/)
    <ModName>/
```

On Linux, make sure the binary is executable (`chmod +x ModManager`).

## 2. Add a mod

1. Open `ModManager`.
2. Click **Add mod**, enter a valid folder name (no slashes or reserved names).
3. The manager creates `Mods/<ModName>/` and opens it in your file manager.
4. Extract your mod files into `Mods/<ModName>/`, mirroring the game root structure (e.g. `Mods/MyMod/Data/INI/GameData.ini` and `Mods/MyMod/MyMod.big`).
5. Click **Refresh** in the manager.

note: big files should be named as .big files. if your mod names it differently (.gib, .off) rename these manually first to .big

## 3. Prepare and Play

1. Click **Prepare** on the mod row.
   - For every top-level folder in the mod that matches a game folder (e.g. `Data/`), missing vanilla files are copied (`shutil.copy2`) into the mod folder so whole-folder swaps work cleanly inside Flatpak sandboxes.
   - The mod's own files are never overwritten.
   - Copied filler files are tracked in `Mods/<ModName>/.modmgr_prepared.json`.
   - After a game patch, click **Re-sync** to copy only newly missing vanilla files.
2. *(Optional)* Click **Choose files** to uncheck specific top-level entries you do not want swapped.
3. *(Optional)* Open **Settings** to review or test your per-OS launch command, optional process watcher (`psutil`), or **Dry run** mode.
4. Click **Play**.
   - If another mod is active, it is restored first.
   - Selected entries are swapped in, the game is launched without a shell, and the manager waits until the game exits.
   - **Keep the manager window open while playing.** When the game exits, vanilla files are restored automatically. Any new files the game created inside swapped folders are kept inside the mod folder and listed in the **Log** tab.

> **Linux case sensitivity:** Matching is exact and case-sensitive (`data` does not replace `Data`). If a near-match exists, the manager logs a non-blocking warning instead of renaming anything automatically.

## 4. Recover from a crash or interrupted session

If the manager was closed, killed, or lost power while a mod was activating, active, or restoring:

1. Reopen `ModManager`.
2. A blocking **Unfinished session detected** dialog appears and **Play** is locked.
3. Click **Restore everything**. The manager walks `Mods/_manager/state.json` in reverse order, checks what exists on disk for any `pending` operation, restores originals back to vanilla, and logs any files that need manual inspection without ever deleting or overwriting anything.

You can also click **Restore originals** on the Main tab at any time.

---

## Building from source

Install dependencies:

```bash
pip install -r requirements.txt
```

- **Linux:** `./build_linux.sh` → produces `dist/ModManager` (note: also requires system `python3-tk` / Tk libraries).
- **Windows:** `build_windows.bat` → produces `dist\ModManager.exe`.

## Running tests

```bash
pytest -v
```
