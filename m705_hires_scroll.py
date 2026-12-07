import argparse
import atexit
import ctypes
import ctypes.wintypes as wt
import logging
import signal
import threading
import time

import hid  # from: pip install --user hidapi

ENABLE_LOGGING = False

LOGITECH_VID = 0x046D
DEFAULT_PID = 0xC52B
HIDPP_USAGE_PAGE = 0xFF00
USAGE_SHORT = 0x0001  # Report ID 0x10 (7 bytes)
USAGE_LONG = 0x0002   # Report ID 0x11 (20 bytes)
SW_ID = 0x0A          # Non-zero software ID (1..15)

log = logging.getLogger("m705")

# --- Win32 SendInput + Console Close Handler ---
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t
INPUT_MOUSE = 0
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]


user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wt.UINT


def hex_bytes(data) -> str:
    return " ".join(f"{b:02X}" for b in data)


def send_wheel_delta(delta: int, log_scroll: bool) -> None:
    if delta == 0:
        return
    mi = MOUSEINPUT(0, 0, delta & 0xFFFFFFFF, MOUSEEVENTF_WHEEL, 0, 0)
    inp = INPUT(INPUT_MOUSE, _INPUT_UNION(mi=mi))
    ctypes.set_last_error(0)
    sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if sent != 1:
        err = ctypes.get_last_error()
        log.warning("SendInput(delta=%d) failed: sent=%d winerr=%d", delta, sent, err)
    elif log_scroll:
        log.info("  -> SendInput(MOUSEEVENTF_WHEEL, delta=%+d) OK", delta)


# --- HID++ Helpers ---
def open_receiver_channels(forced_pid=None):
    all_logi = hid.enumerate(LOGITECH_VID, 0)
    log.info("Found %d HID interface(s) for Logitech VID 0x%04X:", len(all_logi), LOGITECH_VID)

    candidates = {}
    for d in all_logi:
        pid = d.get("product_id", 0)
        up = d.get("usage_page", 0)
        usage = d.get("usage", 0)
        iface = d.get("interface_number", -1)
        prod = d.get("product_string") or ""
        log.info(
            "  PID=0x%04X iface=%s usage_page=0x%04X usage=0x%04X product=%r",
            pid, iface, up, usage, prod,
        )
        if forced_pid is not None and pid != forced_pid:
            continue
        if up == HIDPP_USAGE_PAGE and usage in (USAGE_SHORT, USAGE_LONG):
            candidates.setdefault(pid, {})[usage] = d["path"]

    if not candidates:
        raise RuntimeError(
            "No Logitech HID++ (usage_page=0xFF00) receiver interfaces found."
        )

    # Prefer 0xC52B if available, otherwise take first PID having both short & long
    chosen_pid = None
    if DEFAULT_PID in candidates and USAGE_SHORT in candidates[DEFAULT_PID] and USAGE_LONG in candidates[DEFAULT_PID]:
        chosen_pid = DEFAULT_PID
    else:
        for pid, usages in candidates.items():
            if USAGE_SHORT in usages and USAGE_LONG in usages:
                chosen_pid = pid
                break

    if chosen_pid is None:
        raise RuntimeError(f"Found 0xFF00 interfaces, but none have both 0x0001 and 0x0002: {candidates}")

    log.info("Opening receiver PID=0x%04X (short=0x0001, long=0x0002)...", chosen_pid)
    s_dev = hid.device()
    s_dev.open_path(candidates[chosen_pid][USAGE_SHORT])
    l_dev = hid.device()
    l_dev.open_path(candidates[chosen_pid][USAGE_LONG])
    log.info("Both HID++ channels opened successfully.")
    return s_dev, l_dev


def checked_write(dev, label: str, frame: list[int]) -> None:
    log.debug("TX [%s]: %s", label, hex_bytes(frame))
    res = dev.write(frame)
    if res < 0:
        raise OSError(f"hid_write failed on {label}: ret={res}, err={dev.error()!r}")


def drain(dev, label: str, size: int) -> None:
    count = 0
    while count < 32:
        # IMPORTANT: timeout_ms MUST be > 0 in cython-hidapi (0 = blocking hid_read!)
        pkt = dev.read(size, timeout_ms=2)
        if not pkt:
            break
        log.debug("DRAIN [%s]: %s", label, hex_bytes(pkt))
        count += 1


def enable_receiver_notifications(s_dev) -> None:
    drain(s_dev, "short", 7)
    checked_write(s_dev, "short-read-reg0", [0x10, 0xFF, 0x81, 0x00, 0x00, 0x00, 0x00])
    r0, r1, r2 = 0x00, 0x00, 0x00
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        pkt = s_dev.read(7, timeout_ms=50)
        if pkt:
            log.debug("RX [short]: %s", hex_bytes(pkt))
        if len(pkt) >= 7 and pkt[0] == 0x10 and pkt[1] == 0xFF and pkt[2] == 0x81 and pkt[3] == 0x00:
            r0, r1, r2 = pkt[4], pkt[5], pkt[6]
            break
    else:
        log.warning("Timed out reading receiver register 0x00 (continuing anyway).")

    new_r1 = r1 | 0x09  # bit 0 = Wireless notifications, bit 3 = Software Present
    checked_write(s_dev, "short-write-reg0", [0x10, 0xFF, 0x80, 0x00, r0, new_r1, r2])
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        pkt = s_dev.read(7, timeout_ms=50)
        if pkt:
            log.debug("RX [short]: %s", hex_bytes(pkt))
        if len(pkt) >= 7 and pkt[0] == 0x10 and pkt[1] == 0xFF and pkt[2] == 0x80:
            break


def hidpp20_call(l_dev, s_dev, slot: int, feat_idx: int, fn: int, params=(), check_short_err=False, timeout=0.5):
    b3 = ((fn & 0x0F) << 4) | SW_ID
    req = [0x11, slot, feat_idx, b3] + list(params)
    req += [0x00] * (20 - len(req))
    checked_write(l_dev, f"long slot={slot} feat=0x{feat_idx:02X} fn={fn}", req[:20])

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pkt = l_dev.read(20, timeout_ms=30)
        if pkt:
            log.debug("RX [long]: %s", hex_bytes(pkt))
            if len(pkt) >= 20 and pkt[0] == 0x11 and pkt[1] == slot:
                if pkt[2] == feat_idx and pkt[3] == b3:
                    return pkt
                if pkt[2] == 0xFF and pkt[3] == feat_idx:
                    err_code = pkt[5] if len(pkt) > 5 else -1
                    log.warning("HID++ 2.0 error on slot=%d feat=0x%02X fn=%d: err=0x%02X", slot, feat_idx, fn, err_code)
                    return None
        if check_short_err and s_dev is not None:
            spkt = s_dev.read(7, timeout_ms=2)
            if spkt:
                log.debug("RX [short]: %s", hex_bytes(spkt))
                if len(spkt) >= 7 and spkt[0] == 0x10 and spkt[1] == slot and spkt[2] in (0x8F, 0xFF):
                    log.debug("Slot %d short error: code=0x%02X", slot, spkt[5])
                    return None
    log.debug("Timeout waiting for slot=%d feat=0x%02X fn=%d", slot, feat_idx, fn)
    return None


def find_hires_mouse_slot(l_dev, s_dev, forced_slot=None):
    slots = [forced_slot] if forced_slot is not None else range(1, 7)
    for slot in slots:
        drain(s_dev, "short", 7)
        drain(l_dev, "long", 20)
        rsp = hidpp20_call(l_dev, s_dev, slot, 0x00, 0, [0x21, 0x21], check_short_err=True, timeout=0.35)
        if rsp and rsp[4] != 0:
            log.info("Slot %d supports 0x2121 (HiResWheel) at feature index 0x%02X (type=0x%02X)", slot, rsp[4], rsp[5])
            return slot, rsp[4]
        elif rsp:
            log.info("Slot %d responded to IRoot, but 0x2121 is unsupported (idx=0).", slot)
    return None, None


def get_wheel_capability(l_dev, slot: int, feat_idx: int) -> int:
    rsp = hidpp20_call(l_dev, None, slot, feat_idx, 0)
    if not rsp or rsp[4] == 0:
        raise RuntimeError("Failed to read 0x2121 wheel capability/multiplier.")
    log.info(
        "0x2121 Capabilities: multiplier=%d flags=0x%02X ratchets_per_rot=%d diameter=%dmm",
        rsp[4], rsp[5], rsp[6], rsp[7],
    )
    return rsp[4]


def get_wheel_mode(l_dev, slot: int, feat_idx: int):
    rsp = hidpp20_call(l_dev, None, slot, feat_idx, 1)
    if not rsp:
        raise RuntimeError("Failed to read 0x2121 wheel mode.")
    return rsp[4], rsp[5], rsp[6]


def set_wheel_mode(l_dev, slot: int, feat_idx: int, b0: int, b1: int, b2: int):
    rsp = hidpp20_call(l_dev, None, slot, feat_idx, 2, [b0, b1, b2])
    if not rsp:
        return None
    return rsp[4], rsp[5], rsp[6]


def main():
    parser = argparse.ArgumentParser(description="Logitech M705 (M-R0073) 0x2121 Windows hi-res scroll bridge")
    parser.add_argument("--slot", type=int, help="Force receiver slot 1..6")
    parser.add_argument("--pid", type=lambda x: int(x, 0), help="Force Logitech receiver PID (e.g. 0xC52B)")
    parser.add_argument("--quiet", action="store_true", help="Disable per-scroll-event logs")
    args = parser.parse_args()

    if ENABLE_LOGGING:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s",
            datefmt="%H:%M:%S",
        )
    else:
        logging.disable(logging.CRITICAL)   # silences CRITICAL and below (i.e. everything)

    s_dev, l_dev = open_receiver_channels(forced_pid=args.pid)
    enable_receiver_notifications(s_dev)

    slot, feat_idx = find_hires_mouse_slot(l_dev, s_dev, forced_slot=args.slot)
    if slot is None:
        log.warning("No awake 0x2121 mouse found yet. Move or click your M705 to wake it...")
        while slot is None:
            time.sleep(0.6)
            slot, feat_idx = find_hires_mouse_slot(l_dev, s_dev, forced_slot=args.slot)

    multiplier = get_wheel_capability(l_dev, slot, feat_idx)
    orig_b0, orig_b1, orig_b2 = get_wheel_mode(l_dev, slot, feat_idx)
    log.info("Original 0x2121 mode: [0x%02X, 0x%02X, 0x%02X] (target=%d, hires=%d, invert=%d)",
             orig_b0, orig_b1, orig_b2, orig_b0 & 1, (orig_b0 >> 1) & 1, (orig_b0 >> 2) & 1)

    restore_mode = (orig_b0 & 0xFE, orig_b1, orig_b2)
    diverted_b0 = (orig_b0 & 0xFC) | 0x03  # bit 0 = Diverted, bit 1 = High-res

    echo = set_wheel_mode(l_dev, slot, feat_idx, diverted_b0, orig_b1, orig_b2)
    if echo is None:
        raise RuntimeError("set_wheel_mode(Diverted+High) failed or timed out.")
    readback = get_wheel_mode(l_dev, slot, feat_idx)
    log.info("setWheelMode echo=%s | readback=%s", [hex(x) for x in echo], [hex(x) for x in readback])

    if (readback[0] & 0x03) != 0x03:
        raise RuntimeError(
            f"Mouse did not latch Diverted+High mode! Expected low 2 bits = 0b11, got 0x{readback[0]:02X}"
        )

    log.info(
        "ACTIVE on slot %d | multiplier=%d (%.1f units/hi-res tick). Scroll the wheel to verify logs; Ctrl+C to restore Native & exit.",
        slot, multiplier, WHEEL_DELTA / multiplier,
                          )

    stop_event = threading.Event()
    rearm_event = threading.Event()
    restore_lock = threading.Lock()
    restored = False

    def restore_native():
        nonlocal restored
        with restore_lock:
            if restored:
                return
            restored = True
            try:
                res = set_wheel_mode(l_dev, slot, feat_idx, *restore_mode)
                log.info("Restored wheel to Native mode (reply=%s).", res)
            except Exception as exc:
                log.warning("Error restoring Native mode: %s", exc)
            finally:
                for d in (s_dev, l_dev):
                    try:
                        d.close()
                    except Exception:
                        pass

    def request_stop(*_args):
        stop_event.set()

    atexit.register(restore_native)
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    PHANDLER = ctypes.WINFUNCTYPE(wt.BOOL, wt.DWORD)

    def _console_ctrl(_ctrl_type):
        stop_event.set()
        time.sleep(0.25)
        return True

    _ctrl_ref = PHANDLER(_console_ctrl)
    kernel32.SetConsoleCtrlHandler(_ctrl_ref, True)

    def short_watcher():
        while not stop_event.is_set():
            try:
                pkt = s_dev.read(7, timeout_ms=100)
            except Exception as exc:
                log.debug("short_watcher stopped: %s", exc)
                break
            if len(pkt) >= 7 and pkt[0] == 0x10 and pkt[1] == slot and pkt[2] == 0x41:
                link_offline = (pkt[4] & 0x40) != 0
                log.info("0x41 Device Connection: slot=%d offline=%s raw=%s", slot, link_offline, hex_bytes(pkt))
                if not link_offline:
                    rearm_event.set()

    threading.Thread(target=short_watcher, daemon=True).start()

    accum = 0.0
    log_scroll = not args.quiet
    try:
        while not stop_event.is_set():
            if rearm_event.is_set():
                rearm_event.clear()
                time.sleep(0.03)
                for attempt in range(1, 4):
                    rb = set_wheel_mode(l_dev, slot, feat_idx, diverted_b0, orig_b1, orig_b2)
                    if rb is not None and (rb[0] & 0x03) == 0x03:
                        accum = 0.0
                        log.info("Re-armed Diverted+High mode after wake (attempt %d).", attempt)
                        break
                    time.sleep(0.05)

            pkt = l_dev.read(20, timeout_ms=50)
            if not pkt:
                continue

            if len(pkt) >= 9 and pkt[0] == 0x11 and pkt[1] == slot and pkt[2] == feat_idx and pkt[3] == 0x00:
                hi_res = (pkt[4] >> 4) & 1
                periods = pkt[4] & 0x0F
                delta_v = int.from_bytes(bytes(pkt[5:7]), "big", signed=True)
                delta_h = int.from_bytes(bytes(pkt[7:9]), "big", signed=True)
                if log_scroll:
                    log.info(
                        "[SCROLL] hi_res=%d periods=%d dv=%+d dh=%+d | raw=%s",
                        hi_res, periods, delta_v, delta_h, hex_bytes(pkt[:9]),
                    )
                if delta_v != 0:
                    if hi_res:
                        accum += (delta_v * WHEEL_DELTA) / multiplier
                        send_val = int(accum)
                        accum -= send_val
                    else:
                        send_val = delta_v * WHEEL_DELTA
                    send_wheel_delta(send_val, log_scroll)
            else:
                log.debug("RX [other-long]: %s", hex_bytes(pkt))
    finally:
        stop_event.set()
        restore_native()


if __name__ == "__main__":
    main()