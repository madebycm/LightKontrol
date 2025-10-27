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
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Union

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


@dataclass(frozen=True)
class KeyboardLayout:
    product_id: int
    key_count: int
    lowest_midi_note: int
    name: str


KEYBOARD_LAYOUTS: dict[int, KeyboardLayout] = {
    0x1610: KeyboardLayout(product_id=0x1610, key_count=49, lowest_midi_note=36, name="Komplete Kontrol S49 MK2"),
    0x1620: KeyboardLayout(product_id=0x1620, key_count=61, lowest_midi_note=36, name="Komplete Kontrol S61 MK2"),
    0x1630: KeyboardLayout(product_id=0x1630, key_count=88, lowest_midi_note=21, name="Komplete Kontrol S88 MK2"),
}


@dataclass(frozen=True)
class DetectedKeyboard:
    product_id: int
    interface: Optional[int]
    path: Optional[bytes]


NOTE_NAME_TO_SEMITONE: dict[str, int] = {
    "c": 0,
    "c#": 1,
    "db": 1,
    "d": 2,
    "d#": 3,
    "eb": 3,
    "e": 4,
    "fb": 4,
    "e#": 5,
    "f": 5,
    "f#": 6,
    "gb": 6,
    "g": 7,
    "g#": 8,
    "ab": 8,
    "a": 9,
    "a#": 10,
    "bb": 10,
    "b": 11,
    "cb": 11,
    "b#": 0,
}

SEMITONE_TO_DISPLAY: dict[int, str] = {
    0: "C",
    1: "C#",
    2: "D",
    3: "Eb",
    4: "E",
    5: "F",
    6: "F#",
    7: "G",
    8: "Ab",
    9: "A",
    10: "Bb",
    11: "B",
}


@dataclass(frozen=True)
class ScaleDefinition:
    name: str
    intervals: tuple[int, ...]


SCALE_DEFINITIONS: tuple[ScaleDefinition, ...] = (
    ScaleDefinition("Major (Ionian)", (0, 2, 4, 5, 7, 9, 11)),
    ScaleDefinition("Natural Minor (Aeolian)", (0, 2, 3, 5, 7, 8, 10)),
    ScaleDefinition("Harmonic Minor", (0, 2, 3, 5, 7, 8, 11)),
    ScaleDefinition("Melodic Minor (Ascending)", (0, 2, 3, 5, 7, 9, 11)),
    ScaleDefinition("Dorian", (0, 2, 3, 5, 7, 9, 10)),
    ScaleDefinition("Phrygian", (0, 1, 3, 5, 7, 8, 10)),
    ScaleDefinition("Lydian", (0, 2, 4, 6, 7, 9, 11)),
    ScaleDefinition("Mixolydian", (0, 2, 4, 5, 7, 9, 10)),
    ScaleDefinition("Locrian", (0, 1, 3, 5, 6, 8, 10)),
    ScaleDefinition("Major Pentatonic", (0, 2, 4, 7, 9)),
    ScaleDefinition("Minor Pentatonic", (0, 3, 5, 7, 10)),
    ScaleDefinition("Blues", (0, 3, 5, 6, 7, 10)),
    ScaleDefinition("Whole Tone", (0, 2, 4, 6, 8, 10)),
    ScaleDefinition("Augmented", (0, 3, 4, 7, 8, 11)),
    ScaleDefinition("Diminished (Whole-Half)", (0, 2, 3, 5, 6, 8, 9, 11)),
    ScaleDefinition("Diminished (Half-Whole)", (0, 1, 3, 4, 6, 7, 9, 10)),
    ScaleDefinition("Acoustic (Lydian Dominant)", (0, 2, 4, 6, 7, 9, 10)),
    ScaleDefinition("Hungarian Minor", (0, 2, 3, 6, 7, 8, 11)),
    ScaleDefinition("Neapolitan Minor", (0, 1, 3, 5, 7, 8, 11)),
    ScaleDefinition("Neapolitan Major", (0, 1, 3, 5, 7, 9, 11)),
)

def _as_bytes_path(path_value: Union[str, bytes, bytearray, None]) -> Optional[bytes]:
    if isinstance(path_value, bytes):
        return path_value
    if isinstance(path_value, bytearray):
        return bytes(path_value)
    if isinstance(path_value, str):
        return path_value.encode("utf-8")
    return None


def find_keyboard() -> Optional[DetectedKeyboard]:
    """Return the detected keyboard with the most promising interface for lighting."""
    best: Optional[DetectedKeyboard] = None
    best_score = -1
    for entry in hid.enumerate():
        if entry.get("vendor_id") != VENDOR_ID:
            continue
        pid = entry.get("product_id")
        if pid not in PRODUCT_IDS:
            continue

        interface = entry.get("interface_number")
        path = _as_bytes_path(entry.get("path"))
        usage_page = entry.get("usage_page")

        # Heuristics: prefer the LED control interface where interface number is 2.
        score = 0
        if interface == 2:
            score += 5
        elif interface is not None:
            score += 2
        if path is not None:
            score += 2
        if usage_page in {0xFFA0, 0xFF00}:
            score += 1

        if score > best_score:
            best_score = score
            best = DetectedKeyboard(product_id=pid, interface=interface, path=path)

    return best


def open_keyboard(product_id: int, path: Optional[bytes]) -> hid.device:
    device = hid.device()
    if path is not None:
        try:
            device.open_path(path)
            return device
        except OSError:
            # Fall back to vendor/product open if the specific path fails.
            device.close()
            device = hid.device()
    device.open(VENDOR_ID, product_id)
    return device


def build_payload(color: int) -> list[int]:
    """Create a payload for the entire light guide with a uniform color."""
    if not 0 <= color <= 0xFF:
        raise ValueError("Color value must be in 0-255")
    return [color] * PAYLOAD_LENGTH


def resolve_layout(product_id: Optional[int]) -> KeyboardLayout:
    if product_id is not None:
        if product_id in KEYBOARD_LAYOUTS:
            return KEYBOARD_LAYOUTS[product_id]
        assumed_name = f"Komplete Kontrol MK2 (pid=0x{product_id:04x}, assumed 61-key layout)"
        return KeyboardLayout(product_id=product_id, key_count=61, lowest_midi_note=36, name=assumed_name)
    # Fallback assumes a 61-key MK2 layout if detection fails.
    return KeyboardLayout(product_id=0, key_count=61, lowest_midi_note=36, name="Komplete Kontrol MK2 (assumed 61-key layout)")


def build_scale_payload(
    layout: KeyboardLayout,
    root_semitone: int,
    scale: ScaleDefinition,
    highlight_color: int,
    background_color: int,
) -> list[int]:
    for value in (highlight_color, background_color):
        if not 0 <= value <= 0xFF:
            raise ValueError("Palette values must be between 0 and 255.")

    scale_pitch_classes = {(root_semitone + interval) % 12 for interval in scale.intervals}
    payload = [background_color] * PAYLOAD_LENGTH
    for key_index in range(min(layout.key_count, PAYLOAD_LENGTH)):
        midi_note = layout.lowest_midi_note + key_index
        if midi_note % 12 in scale_pitch_classes:
            payload[key_index] = highlight_color
    return payload


def parse_note_name(raw: str) -> Optional[int]:
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    return NOTE_NAME_TO_SEMITONE.get(cleaned)


def prompt_root_note(default: str = "C") -> Optional[tuple[int, str]]:
    default_value = NOTE_NAME_TO_SEMITONE[default.lower()]
    default_display = SEMITONE_TO_DISPLAY[default_value]
    while True:
        raw = input(f"Root note (e.g. C, F#, Bb) [default {default_display}]: ").strip()
        if not raw:
            return default_value, default_display
        lowered = raw.lower()
        if lowered in {"cancel", "c", "quit", "q"}:
            return None
        semitone = parse_note_name(raw)
        if semitone is None:
            print("  Unrecognized note name. Try formats like C, C#, Db, or Bb.")
            continue
        display = SEMITONE_TO_DISPLAY.get(semitone, raw.upper())
        return semitone, display


def prompt_scale_choice() -> Optional[ScaleDefinition]:
    print("\nAvailable scales:")
    for index, scale in enumerate(SCALE_DEFINITIONS, start=1):
        print(f"  {index:2d}. {scale.name}")
    while True:
        raw = input("Select a scale by number (or type 'cancel'): ").strip()
        lowered = raw.lower()
        if not raw:
            continue
        if lowered in {"cancel", "c", "quit", "q"}:
            return None
        try:
            choice = int(raw, 10)
        except ValueError:
            print("  Please enter a number from the list.")
            continue
        if not 1 <= choice <= len(SCALE_DEFINITIONS):
            print("  Selection out of range.")
            continue
        return SCALE_DEFINITIONS[choice - 1]


def prompt_palette_value(message: str, default: Optional[int] = None) -> Optional[int]:
    suffix = f" [default {default}]" if default is not None else ""
    while True:
        raw = input(f"{message}{suffix}: ").strip()
        if not raw:
            if default is not None:
                return default
            print("  Please enter a decimal or 0x-prefixed value, or type 'cancel'.")
            continue
        lowered = raw.lower()
        if lowered in {"cancel", "c", "quit", "q"}:
            return None
        try:
            value = int(raw, 0)
        except ValueError:
            print("  Invalid number. Use decimal (e.g. 31) or hex (e.g. 0x1f).")
            continue
        if not 0 <= value <= 0xFF:
            print("  Value must be between 0 and 255.")
            continue
        return value


def interactive_scale_mode(device: hid.device, layout: KeyboardLayout) -> None:
    print("\nScale mode activated. Type 'cancel' at any prompt to return to the palette input.\n")
    root_choice = prompt_root_note()
    if root_choice is None:
        print("  Scale selection cancelled.")
        return
    root_semitone, root_display = root_choice

    scale = prompt_scale_choice()
    if scale is None:
        print("  Scale selection cancelled.")
        return

    highlight_color = prompt_palette_value("Palette value for scale notes", default=63)
    if highlight_color is None:
        print("  Scale selection cancelled.")
        return
    background_color = prompt_palette_value("Palette value for other keys", default=0)
    if background_color is None:
        print("  Scale selection cancelled.")
        return

    try:
        payload = build_scale_payload(layout, root_semitone, scale, highlight_color, background_color)
        send_payload(device, payload)
    except Exception as exc:  # pragma: no cover - hardware specific
        print(f"  Failed to apply scale highlighting: {exc}")
        return

    highlight_status = f"{highlight_color} (0x{highlight_color:02x})"
    background_status = f"{background_color} (0x{background_color:02x})"
    print(f"  Highlighting {root_display} {scale.name} scale — scale notes {highlight_status}, others {background_status}.")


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


def interactive_loop(device: hid.device, layout: KeyboardLayout) -> None:
    last_color = read_last_color()
    if last_color is not None:
        print(f"Last color used: {last_color} (0x{last_color:02x})")
    print_examples()
    print("\nEnter a number (decimal or 0x-prefixed hex) and press Enter.")
    print("Type 's' to enter scale mode, or 'd' when you're satisfied.\n")

    while True:
        try:
            raw = input("Palette value (0-255) or 'd' to finish: ").strip()
        except EOFError:
            print("\nEOF received — exiting.")
            break

        if not raw:
            continue

        lowered = raw.lower()
        if lowered in {"s", "scale"}:
            interactive_scale_mode(device, layout)
            continue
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

    detected = find_keyboard()
    detected_pid = detected.product_id if detected else None

    product_id = args.pid or detected_pid
    if product_id is None:
        print("Could not find a Komplete Kontrol MK2 keyboard on the USB bus.", file=sys.stderr)
        return 1
    layout = resolve_layout(product_id)

    interface = None
    path: Optional[bytes] = None
    if detected and detected.product_id == product_id:
        interface = detected.interface
        path = detected.path

    if interface is not None:
        print(f"Opening MK2 (pid=0x{product_id:04x}) on interface {interface}.")
    elif path is not None:
        print(f"Opening MK2 (pid=0x{product_id:04x}) using detected HID path.")
    else:
        print(f"Opening MK2 (pid=0x{product_id:04x}).")

    try:
        device = open_keyboard(product_id, path)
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
            print(f"Detected layout: {layout.name} ({layout.key_count} keys, lowest MIDI note {layout.lowest_midi_note}).")
            interactive_loop(device, layout)
    finally:
        device.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
