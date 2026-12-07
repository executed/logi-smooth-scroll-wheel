
# Logitech Hi-Res Scroll Bridge for Windows

A lightweight, user-space Python script that enables smooth, high-resolution mouse wheel scrolling on Windows 10 and Windows 11 for compatible Logitech mice (such as the M705 / M-R0073) connected through a Logitech USB receiver, without installing Logitech's proprietary software or granting administrator privileges.

> **Disclaimer:** This is an AI-assisted project. Built partially with help from Gemini 4 Hydrogen (December 2026).

## Why This Exists

On Windows, Logitech mice that support high-resolution scrolling default to coarse, notch-by-notch scroll reporting unless software instructs the mouse to switch into high-resolution mode.
It is like that both in 'ratchet' as well as 'smooth' modes controlled via physical button near the wheel.

Logitech's official software (Logi Options+) handles this, but requires administrator privileges to install and run background services on Windows 11. If you are on a locked-down machine or simply do not want to grant elevated permissions to vendor software, this script solves the problem using a single standalone script running strictly under your normal user account.

## How It Works

1. **User-Space Receiver Access:** Opens the vendor-defined HID++ communication channels (`usage_page = 0xFF00`, short and long reports) on the Logitech USB receiver via `hidapi`. Windows allows standard users to access these vendor channels without elevation.
2. **Feature Discovery:** Enables wireless status notifications on the receiver and scans slots `1..6` for a mouse supporting the HID++ 2.0 HiResWheel feature (`0x2121`).
3. **High-Resolution Mode:** Switches the mouse wheel into Diverted + High-Resolution mode while reading its native multiplier capability.
4. **Native Windows Scroll Injection:** Converts incoming high-resolution vertical scroll reports into fractional Windows `WHEEL_DELTA` units (using a remainder accumulator so small movements are never lost) and injects them via standard Win32 `SendInput` (`MOUSEEVENTF_WHEEL`).
5. **Sleep/Wake Recovery:** Listens in the background for receiver link events (`0x41`) and automatically re-applies High-Resolution mode whenever the mouse wakes from sleep.
6. **Clean Restoration on Exit:** Captures `Ctrl+C`, termination signals, and console window close events to switch the mouse back to Native mode before exiting, ensuring standard scrolling continues to work immediately afterward.

## Requirements and Hardware Compatibility

- Windows 10 or Windows 11
- Python 3.9 or newer
- `hidapi` Python package (installed in a local virtual environment)
- A Logitech mouse supporting HID++ 2.0 feature `0x2121` connected via a Logitech USB receiver (default PID `0xC52B`)

**Hardware Revision Note:** This script was built and tested against the Logitech M705 `M-R0073`, which is one of the newer hardware revisions of the M705 series. You can double-check your mouse's exact model/revision label (`M/N: M-R0073`) inside the battery compartment under the batteries.

## Setup (Local Virtual Environment)

Python `.venv` directories are generally not portable across different machines or Windows user accounts. Always create a fresh virtual environment locally in the same folder as the script and install dependencies into it directly (do not copy or commit a `.venv` folder).

Open PowerShell or Command Prompt in the folder containing the script, initialize `.venv`, and install `hidapi`:

```powershell
cd C:\path\to\your\project-folder
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install hidapi
```

## Manual Usage (Testing)

Before setting up automatic startup, you can test the script directly from a normal terminal:

```powershell
.\.venv\Scripts\python.exe m705_hires.py
```

If the mouse is asleep when the script starts, move or click the mouse to wake it up. Leave the window open while testing. Press `Ctrl+C` or close the terminal window to stop the script and restore native hardware scrolling mode.

### Command-Line Options

- `--slot <1..6>`: Force a specific receiver pairing slot instead of scanning slots 1 through 6.
- `--pid <hex_or_int>`: Force a specific Logitech receiver USB Product ID (for example, `--pid 0xC52B`). By default, `0xC52B` is preferred if found, otherwise the first compatible receiver is used.
- `--quiet`: Suppress per-scroll-event log lines (relevant when logging is enabled).

### Enabling Logs

By default, `ENABLE_LOGGING = False` is set at the top of the script so it runs silently. If you want to inspect HID++ discovery, receiver slots, or raw scroll packets during testing, change it to:

```python
ENABLE_LOGGING = True
```

You can combine `ENABLE_LOGGING = True` with `--quiet` to see connection and mode-change messages without flooding the console during scrolling.

## Recommended: Run Automatically at Logon (Task Scheduler)

For everyday use, it is recommended to configure the script to start automatically at user logon via Windows Task Scheduler (running via `.venv\Scripts\pythonw.exe` so no console window stays open).

An example Task Scheduler XML file is included in the project root (win_task_scheduler_import.xml). 
https://github.com/executed/logi-smooth-scroll-wheel/blob/master/win_task_scheduler_import.xml


You must adapt it for your own Windows user account and local folder path before importing.

### 1. Find Your Username and SID

Run these commands in PowerShell or Command Prompt:

```powershell
whoami
whoami /user
```

### 2. Edit the Example XML Before Importing

Open the XML file in a text editor and replace the placeholder values:

- `DOMAIN\username` -> your actual `whoami` output, e.g. `MYPC\alice`
- `S-1-5-21-0000000000-0000000000-0000000000-1001` -> your actual SID from `whoami /user`
- `C:\Users\username\...` -> your actual path, in all three action fields
- If any path contains spaces, quote the `<Command>` value, e.g. `<Command>"C:\Users\First Last\...\pythonw.exe"</Command>`

### 3. Import Into Task Scheduler

1. Open **Task Scheduler** (`taskschd.msc`).
2. Select **Action > Import Task...** and choose your edited XML file.
3. Confirm the settings and save the task. It will start automatically the next time you log on (or you can right-click it and select **Run** to start it immediately).

## Security Recommendation (Controlled Folder Access)

As a hardening precaution, it is recommended to include the folder containing the script and its `.venv` in **Windows Defender Controlled Folder Access** (under Protected Folders in Windows Security). This helps prevent untrusted or malicious processes from modifying or injecting code into the script or its virtual environment binaries.

## Limitations and Notes

- **Vertical Scrolling Only:** This script bridges vertical high-resolution wheel events. Tilt-wheel horizontal scrolling (`delta_h`) is not injected.
- **USB Receiver Only:** Communication targets Logitech HID++ USB receivers (`VID 0x046D`, `usage_page 0xFF00`), not direct Bluetooth connections.
- **Elevated Windows (UIPI):** Because this script intentionally runs without administrator privileges, Windows User Interface Privilege Isolation (UIPI) prevents `SendInput` from scrolling inside applications that are themselves running as Administrator (such as an elevated Task Manager or admin terminal). Normal user-level applications will scroll as expected.

## 💎 Donation
Hopefully I managed to help you out!

[![Crypto donation button by NOWPayments](https://nowpayments.io/images/embeds/donation-button-black.svg)](https://nowpayments.io/donation?api_key=11ab7c41-d1f1-4309-8167-30b2a7aa0ddd)
