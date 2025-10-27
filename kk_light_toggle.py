#!/usr/bin/env python3
"""
Komplete Kontrol MK2 light guide controller (no NI software required).

When launched, the script opens an interactive prompt so you can try different
palette values without restarting. Type a number (decimal or 0x-prefixed hex),
see the lights change instantly, and press `d` when you are done. A few example
values are displayed to jump-start experimentation. The HID protocol is based
on community research documented in SynthesiaKontrol (MIT) and local probing of
the connected S49 MK2 (vendor 0x17cc / product 0x1610). The keyboard expects an
0xA0 00 00 handshake and then an 0x81 report followed by 249 bytes, one palette
index per key.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Iterable, Optional

try:
    import hid  # type: ignore[import-untyped]
except ImportError as exc:  # pragma: no cover - dependency error surfaced to CLI
    print("hidapi is required. Install with 'python3 -m pip install --user hidapi'.", file=sys.stderr)
    raise SystemExit(1) from exc


VENDOR_ID = 0x17CC
PRODUCT_IDS: tuple[int, ...] = (0x1610, 0x1620, 0x1630)  # S49, S61, S88 MK2
COMMAND_HANDSHAKE: list[int] = [0xA0, 0x00, 0x00]
COMMAND_WRITE = 0x81

# Empirically 249 bytes are required for the light-guide payload (see SynthesiaKontrol).
PAYLOAD_LENGTH = 249

STATE_FILE = Path.home() / ".local/state/bluelightkeyboard/light_state.json"

def find_keyboard() -> tuple[int, Optional[int]]:
    """Return the detected product id (or None) and interface number if available."""
    detected_pid: Optional[int] = None
    interface: Optional[int] = None
    for device in hid.enumerate():
        if device.get("vendor_id") != VENDOR_ID:
            continue
        pid = device.get("product_id")
        if pid in PRODUCT_IDS:
            detected_pid = pid
            interface = device.get("interface_number")
            break
    return detected_pid, interface


def open_keyboard(product_id: int) -> hid.device:
    device = hid.device()
    device.open(VENDOR_ID, product_id)
    return device


def build_payload(color: int) -> list[int]:
    """Create a payload for the entire light guide with a uniform color."""
    if not 0 <= color <= 0xFF:
        raise ValueError("Color value must be in 0-255")
    return [color] * PAYLOAD_LENGTH


def send_payload(device: hid.device, payload: Iterable[int]) -> None:
    buffer = list(payload)
    if len(buffer) != PAYLOAD_LENGTH:
        raise ValueError(f"Payload must be {PAYLOAD_LENGTH} bytes, got {len(buffer)}.")
    device.write(COMMAND_HANDSHAKE)
    sent = device.write([COMMAND_WRITE] + buffer)
    if sent != 1 + PAYLOAD_LENGTH:
        raise RuntimeError(f"Incomplete HID write (sent {sent} bytes)")


def ensure_state_dir() -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)


def read_last_color() -> Optional[int]:
    try:
        with STATE_FILE.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError:
        return None
    color = data.get("color")
    if isinstance(color, int) and 0 <= color <= 0xFF:
        return color
    return None


def persist_color(color: int) -> None:
    ensure_state_dir()
    with STATE_FILE.open("w", encoding="utf-8") as handle:
        json.dump({"color": color}, handle)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Control Komplete Kontrol MK2 key lights (requires hidapi)."
    )
    parser.add_argument(
        "--color",
        help="Set a palette entry directly (decimal or hex) and exit afterwards.",
    )
    parser.add_argument(
        "--pid",
        type=lambda value: int(value, 0),
        help="Override the detected product ID (hex or decimal).",
    )
    return parser.parse_args(argv)


def parse_color(raw: str) -> int:
    try:
        return int(raw, 0)
    except ValueError as exc:
        raise SystemExit(f"Invalid --color '{raw}'") from exc


def print_examples() -> None:
    print("Known palette examples (decimal -> hex -> description):")
    examples = [
        (0, 0x00, "off"),
        (4, 0x04, "deep red"),
        (7, 0x07, "bright red"),
        (12, 0x0C, "warm orange"),
        (16, 0x10, "amber / yellow"),
        (25, 0x19, "green (user confirmed)"),
        (29, 0x1D, "medium green"),
        (35, 0x23, "cyan-ish"),
        (45, 0x2D, "deep blue"),
        (50, 0x32, "purple (user reported)"),
        (63, 0x3F, "white"),
    ]
    for dec, hexa, desc in examples:
        print(f"  {dec:3d}  -> 0x{hexa:02X} : {desc}")
    print("Experiment with any other value between 0 and 255 to discover more colors.")


def interactive_loop(device: hid.device) -> None:
    last_color = read_last_color()
    if last_color is not None:
        print(f"Last color used: {last_color} (0x{last_color:02x})")
    print_examples()
    print("\nEnter a number (decimal or 0x-prefixed hex) and press Enter.")
    print("Type 'd' when you're satisfied.\n")

    while True:
        try:
            raw = input("Palette value (0-255) or 'd' to finish: ").strip()
        except EOFError:
            print("\nEOF received — exiting.")
            break

        if not raw:
            continue

        lowered = raw.lower()
        if lowered in {"d", "done", "q", "quit"}:
            print("Closing session.")
            break

        try:
            value = int(raw, 0)
        except ValueError:
            print("  Invalid number. Try again.")
            continue

        if not 0 <= value <= 0xFF:
            print("  Value must be between 0 and 255.")
            continue

        try:
            payload = build_payload(value)
            send_payload(device, payload)
            persist_color(value)
        except Exception as exc:  # pragma: no cover - hardware specific
            print(f"  Failed to send HID payload: {exc}")
            continue

        status = "off" if value == 0 else f"{value} (0x{value:02x})"
        print(f"  Updated light guide to {status}.")


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    color_arg: Optional[int] = None
    if args.color is not None:
        color_arg = parse_color(args.color)

    detected_pid, interface = find_keyboard()
    product_id = args.pid or detected_pid
    if product_id is None:
        print("Could not find a Komplete Kontrol MK2 keyboard on the USB bus.", file=sys.stderr)
        return 1

    if interface is not None:
        # Informative log for debugging multi-interface devices.
        print(f"Opening MK2 (pid=0x{product_id:04x}) on interface {interface}.")
    else:
        print(f"Opening MK2 (pid=0x{product_id:04x}).")

    try:
        device = open_keyboard(product_id)
    except OSError as exc:
        print(f"Failed to open HID device 0x{product_id:04x}: {exc}", file=sys.stderr)
        return 2

    try:
        if color_arg is not None:
            payload = build_payload(color_arg)
            send_payload(device, payload)
            persist_color(color_arg)
            status = "off" if color_arg == 0 else f"{color_arg} (0x{color_arg:02x})"
            print(f"Light guide updated to {status}.")
        else:
            interactive_loop(device)
    finally:
        device.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
