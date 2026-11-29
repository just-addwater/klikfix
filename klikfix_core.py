# KlikFix is free software: you may redistribute and/or modify it under
# the GNU General Public License, version 3 or later, as published by the
# Free Software Foundation. There is NO WARRANTY. See the LICENSE file.
"""Read and change the startup window options of old Clickteam games.

Supports Multimedia Fusion 1.0 / 1.5 standalone EXEs and the 1996 line
(The Games Factory, Click & Create, MMF Express), whose game data sits in a
.gam / .cca file beside the EXE.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass

# Bits of the application flags word. The 1996 format stores the low 16 bits
# of the same word, with the same numbering.
BIT_NO_TITLE_BAR = 1
BIT_STRETCH = 4
BIT_MENU_HIDDEN_AT_START = 7
BIT_MENU_BAR = 8
BIT_MAXIMIZED = 9
BIT_FULL_SCREEN = 11          # the editor calls it "change resolution mode"
BIT_ALLOW_SWITCH = 12

MMF_HEADER_CHUNK = 0x2223
MMF_PRODUCTS = {0: "Multimedia Fusion 1.0", 1: "Multimedia Fusion 1.5"}

KLIK96_OPTIONS = 0x100        # u16 at this offset of the .gam / .cca
KLIK96_WINDOW_SIZE = 0xF8     # u16 width, u16 height, just before it
MMF_WINDOW_SIZE = 0x08        # u16 width, u16 height in the unpacked header
KLIK96_VERSION = 0x0207
KLIK96_PRODUCTS = {b"GAME": "Click & Create / MMF Express",
                   b"PAME": "Click & Create / MMF Express",
                   b"GAPP": "The Games Factory", b"PAPP": "The Games Factory"}
KLIK96_EXTENSIONS = (".gam", ".cca")

KLIK96_NAME = 0x06            # char[78], NUL-terminated
KLIK96_NAME_SIZE = 78
MMF_NAME_CHUNK = 0x2224       # the application's name

MAX_HEADER = 0x10000          # the real header is under 100 bytes


class NotAGame(ValueError):
    """The file is not a game this tool can read."""


# -- Clickteam decompression ------------------------------------------------
# DEFLATE with renumbered block types (5 fixed, 6 dynamic, 7 stored), a 4-bit
# block header, and the code-length alphabet in the order 18, 17, 16, 0-15.

_ORDER = (18, 17, 16, *range(16))
_LEN_BASE = (3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43,
             51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258)
_LEN_EXTRA = (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3,
              4, 4, 4, 4, 5, 5, 5, 5, 0)
_DIST_BASE = (1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257,
              385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289,
              16385, 24577)
_DIST_EXTRA = (0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8,
               9, 9, 10, 10, 11, 11, 12, 12, 13, 13)


class _Bits:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read(self, count: int) -> int:
        value = 0
        for index in range(count):
            byte = self.pos >> 3
            if byte >= len(self.data):
                raise NotAGame("The game's header is cut short.")
            value |= (self.data[byte] >> (self.pos & 7) & 1) << index
            self.pos += 1
        return value


def _huffman(lengths) -> dict:
    table, code = {}, 0
    for length in range(1, 16):
        for symbol, symbol_length in enumerate(lengths):
            if symbol_length == length:
                table[(length, code)] = symbol
                code += 1
        code <<= 1
    return table


def _symbol(bits: _Bits, table: dict) -> int:
    code = 0
    for length in range(1, 16):
        code = code << 1 | bits.read(1)
        symbol = table.get((length, code))
        if symbol is not None:
            return symbol
    raise NotAGame("The game's header is damaged.")


_FIXED_LIT = _huffman((8,) * 144 + (9,) * 112 + (7,) * 24 + (8,) * 8)
_FIXED_DIST = _huffman((5,) * 30)


def inflate(stream: bytes, limit: int = MAX_HEADER) -> bytes:
    bits = _Bits(stream)
    out = bytearray()
    while True:
        block_type, final = bits.read(3), bits.read(1)
        if block_type == 7:
            bits.pos = (bits.pos + 7) & ~7
            length = bits.read(16)
            start = bits.pos >> 3
            out += stream[start:start + length]
            bits.pos += length * 8
        elif block_type in (5, 6):
            if block_type == 5:
                lit, dist = _FIXED_LIT, _FIXED_DIST
            else:
                lit_count = bits.read(5) + 257
                dist_count = bits.read(5) + 1
                cl_lengths = [0] * 19
                for index in range(bits.read(4) + 4):
                    cl_lengths[_ORDER[index]] = bits.read(3)
                cl_table = _huffman(cl_lengths)
                lengths: list[int] = []
                while len(lengths) < lit_count + dist_count:
                    symbol = _symbol(bits, cl_table)
                    if symbol < 16:
                        lengths.append(symbol)
                    elif symbol == 16 and lengths:
                        lengths += [lengths[-1]] * (bits.read(2) + 3)
                    elif symbol == 17:
                        lengths += [0] * (bits.read(3) + 3)
                    elif symbol == 18:
                        lengths += [0] * (bits.read(7) + 11)
                    else:
                        raise NotAGame("The game's header is damaged.")
                lit = _huffman(lengths[:lit_count])
                dist = _huffman(lengths[lit_count:lit_count + dist_count])
            while True:
                symbol = _symbol(bits, lit)
                if symbol < 256:
                    out.append(symbol)
                elif symbol == 256:
                    break
                else:
                    index = symbol - 257
                    code = None
                    if index < len(_LEN_BASE):
                        length = _LEN_BASE[index] + bits.read(_LEN_EXTRA[index])
                        code = _symbol(bits, dist)
                    if code is None or code >= len(_DIST_BASE):
                        raise NotAGame("The game's header is damaged.")
                    distance = _DIST_BASE[code] + bits.read(_DIST_EXTRA[code])
                    if distance > len(out):
                        raise NotAGame("The game's header is damaged.")
                    for _ in range(length):
                        out.append(out[-distance])
        else:
            raise NotAGame("The game's header uses an unknown packing.")
        if len(out) > limit:
            raise NotAGame("The game's header is too large.")
        if final:
            return bytes(out)


def stored(data: bytes) -> bytes:
    """``data`` as one final stored block: no compressor needed to write."""
    return bytes([7 | 1 << 3]) + struct.pack("<H", len(data)) + data


# -- Game files -----------------------------------------------------------

@dataclass
class Game:
    kind: str                 # "mmf" or "klik96"
    path: str                 # the file holding the options (gets patched)
    exe: str | None           # what to run
    data: bytes
    product_name: str
    chunk: int = 0            # MMF: offset of the header chunk
    chunk_flags: int = 0
    chunk_size: int = 0
    header: bytes = b""       # MMF: unpacked header

    @property
    def flags(self) -> int:
        if self.kind == "klik96":
            return struct.unpack_from("<H", self.data, KLIK96_OPTIONS)[0]
        return struct.unpack_from("<I", self.header, 0)[0]

    @property
    def size(self) -> tuple[int, int] | None:
        """The game window's width and height, or None if unreadable."""
        if self.kind == "klik96":
            source, at = self.data, KLIK96_WINDOW_SIZE
        else:
            source, at = self.header, MMF_WINDOW_SIZE
        if len(source) < at + 4:
            return None
        width, height = struct.unpack_from("<HH", source, at)
        if not (16 <= width <= 4096 and 16 <= height <= 4096):
            return None
        return width, height

    @property
    def title(self) -> str:
        """The game's own name, as its window shows it ("" if unknown)."""
        if self.kind == "klik96":
            raw = self.data[KLIK96_NAME:KLIK96_NAME + KLIK96_NAME_SIZE]
        else:
            raw = self._mmf_chunk(MMF_NAME_CHUNK) or b""
        return raw.split(b"\0")[0].decode("cp1252", "replace").strip()

    def _mmf_chunk(self, wanted: int) -> bytes | None:
        """An MMF chunk after the header, unpacked, or None."""
        at = self.chunk
        for _ in range(64):
            if at + 8 > len(self.data):
                return None
            ident, flags, size = struct.unpack_from("<HHI", self.data, at)
            if ident == 0x7F7F:
                return None
            if ident == wanted:
                payload = self.data[at + 8:at + 8 + size]
                if flags == 0:
                    return payload
                if flags == 1 and len(payload) >= 4:
                    try:
                        return inflate(payload[4:])
                    except (NotAGame, IndexError, KeyError):
                        return None
                return None
            at += 8 + size
        return None


def _is_16_bit(path: str | None) -> bool:
    """A 16-bit (NE) program, which 64-bit Windows can't run."""
    if not path:
        return False
    try:
        with open(path, "rb") as handle:
            head = handle.read(0x40)
            if head[:2] != b"MZ" or len(head) < 0x40:
                return False
            handle.seek(struct.unpack_from("<I", head, 0x3C)[0])
            return handle.read(2) == b"NE"
    except (OSError, struct.error):
        return False


def _windows_is_64_bit() -> bool:
    return os.environ.get("PROCESSOR_ARCHITECTURE", "").endswith("64") or \
        "PROCESSOR_ARCHITEW6432" in os.environ


def _find_package(data: bytes) -> int:
    """Offset of the MMF package: a PAME/PAMU tag followed by the header."""
    for tag in (b"PAME", b"PAMU"):
        at = data.find(tag)
        while at != -1:
            if data[at + 16:at + 18] == b"\x23\x22":
                return at
            at = data.find(tag, at + 1)
    return -1


def _sibling(path: str, extensions) -> str | None:
    stem = os.path.splitext(path)[0]
    for extension in extensions:
        if os.path.isfile(stem + extension):
            return stem + extension
    return None


def load(path: str) -> Game:
    """Open a game EXE, or a 1996 .gam / .cca data file."""
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:4] in KLIK96_PRODUCTS:
        return parse_klik96(data, path, _sibling(path, (".exe",)))
    if _find_package(data) >= 0:
        exe = path if path.lower().endswith(".exe") else None
        return parse(data, path, exe)
    if path.lower().endswith(".exe"):
        # A 1996 runtime: its game is the data file with the same name.
        companion = _sibling(path, KLIK96_EXTENSIONS)
        if companion:
            with open(companion, "rb") as handle:
                companion_data = handle.read()
            if companion_data[:4] in KLIK96_PRODUCTS:
                return parse_klik96(companion_data, companion, path)
    raise NotAGame("This doesn't look like a Multimedia Fusion, Click & "
                   "Create or Games Factory game.\n(It may be an installer, "
                   "or packed with another tool.)")


def parse_klik96(data: bytes, path: str, exe: str | None) -> Game:
    if len(data) < KLIK96_OPTIONS + 2:
        raise NotAGame("This game file is too short.")
    version = struct.unpack_from("<H", data, 4)[0]
    if version == 0x0126:
        raise NotAGame("Klik & Play games aren't supported yet.")
    if version != KLIK96_VERSION:
        raise NotAGame("This game file is a version KlikFix doesn't know.")
    if _is_16_bit(exe) and _windows_is_64_bit():
        raise NotAGame("This game uses an old 16-bit runtime, which 64-bit "
                       "Windows can't run at all, so KlikFix can't help "
                       "with it.  It may run in an emulator such as DOSBox "
                       "with Windows 3.1, or in a 32-bit Windows.")
    return Game("klik96", path, exe, data, KLIK96_PRODUCTS[data[:4]])


def parse(data: bytes, path: str = "", exe: str | None = None) -> Game:
    package = _find_package(data)
    if package < 0:
        raise NotAGame("This doesn't look like a Multimedia Fusion game.")
    product, major = data[package + 4], data[package + 5]
    if major == 3 and product == 2:
        raise NotAGame("Multimedia Fusion 2 games aren't supported yet.")
    if major != 3 or product not in MMF_PRODUCTS:
        raise NotAGame("This Clickteam format isn't supported yet.")
    chunk = package + 16
    if len(data) < chunk + 8:
        raise NotAGame("This game file is cut short.")
    _, chunk_flags, chunk_size = struct.unpack_from("<HHI", data, chunk)
    payload = data[chunk + 8:chunk + 8 + chunk_size]
    if chunk_flags == 0:
        header = payload
    elif chunk_flags == 1 and len(payload) >= 4:
        size = struct.unpack_from("<I", payload, 0)[0]
        header = inflate(payload[4:])
        if len(header) != size:
            raise NotAGame("The game's header did not unpack cleanly.")
    else:
        raise NotAGame("The game's header uses an unknown packing.")
    if not 4 <= len(header) <= MAX_HEADER:
        raise NotAGame("The game's header is the wrong size.")
    return Game("mmf", path, exe, data, MMF_PRODUCTS[product], chunk,
                chunk_flags, chunk_size, header)


def with_flags(game: Game, flags: int,
               size: tuple[int, int] | None = None) -> bytes:
    """The options file's bytes with new flags (and, for MMF, window size)."""
    if game.kind == "klik96":
        data = bytearray(game.data)
        struct.pack_into("<H", data, KLIK96_OPTIONS, flags & 0xFFFF)
        if size is not None:
            struct.pack_into("<HH", data, KLIK96_WINDOW_SIZE, *size)
        return bytes(data)
    # MMF: rewrite the header chunk as a stored block. Later chunks shift by
    # a few bytes, which the runtime accepts.
    header = struct.pack("<I", flags) + game.header[4:]
    if size is not None:
        at = MMF_WINDOW_SIZE
        header = header[:at] + struct.pack("<HH", *size) + header[at + 4:]
    if game.chunk_flags == 0:
        payload = header
    else:
        payload = struct.pack("<I", len(header)) + stored(header)
    chunk = struct.pack("<HHI", MMF_HEADER_CHUNK, game.chunk_flags,
                        len(payload))
    end = game.chunk + 8 + game.chunk_size
    patched = game.data[:game.chunk] + chunk + payload + game.data[end:]
    if parse(patched, game.path).header != header:
        raise RuntimeError("The change did not read back correctly.")
    return patched


# -- Friendly options -----------------------------------------------------

# (option, bit, inverted): inverted means the bit is set when the option is off.
SIMPLE_OPTIONS = (
    ("switch", BIT_ALLOW_SWITCH, False),
    ("titlebar", BIT_NO_TITLE_BAR, True),
    ("menubar", BIT_MENU_BAR, False),
    ("stretch", BIT_STRETCH, False),
)
_FULL_SCREEN_BITS = 1 << BIT_MAXIMIZED | 1 << BIT_FULL_SCREEN


def read_options(flags: int) -> dict:
    # Either bit starts the game full screen, so either counts.
    result = {"fullscreen": bool(flags & _FULL_SCREEN_BITS),
              "resolution": bool(flags >> BIT_FULL_SCREEN & 1)}
    for key, bit, inverted in SIMPLE_OPTIONS:
        result[key] = bool(flags >> bit & 1) != inverted
    return result


def apply_options(flags: int, options: dict) -> int:
    """Apply only the options given; every other bit is left alone."""
    for key, bit, inverted in SIMPLE_OPTIONS:
        if key in options:
            if bool(options[key]) != inverted:
                flags |= 1 << bit
            else:
                flags &= ~(1 << bit)
    if "menubar" in options:
        # Show a menu bar at start when there is one.
        if options["menubar"]:
            flags &= ~(1 << BIT_MENU_HIDDEN_AT_START)
        else:
            flags |= 1 << BIT_MENU_HIDDEN_AT_START
    if "fullscreen" in options or "resolution" in options:
        current = read_options(flags)
        fullscreen = options.get("fullscreen", current["fullscreen"])
        resolution = options.get("resolution", current["resolution"])
        flags &= ~_FULL_SCREEN_BITS
        if fullscreen:
            flags |= 1 << BIT_MAXIMIZED
            if resolution:
                flags |= 1 << BIT_FULL_SCREEN
    return flags


# -- Scaling -------------------------------------------------------------
# The runtime's own "resize display to fill the window" option stretches the
# game with plain Windows drawing, which copies whole pixels exactly when the
# window is a whole multiple of the game's size. KlikFix keeps the game in a
# window, turns that option on and sizes the window; nothing else is needed.

def scaled_flags(flags: int) -> int:
    """Windowed, stretched, and no switching to full screen."""
    return apply_options(flags, {"fullscreen": False, "resolution": False,
                                 "stretch": True, "switch": False})


def max_scale(size: tuple[int, int], area: tuple[int, int]) -> int:
    """The largest whole scale whose window fits ``area`` (with borders)."""
    width, height = size
    return max(1, min((area[0] - 16) // width, (area[1] - 60) // height))


# -- The 1996 runtime's checks --------------------------------------------
# A Games Factory / Click & Create runtime can carry two checks, both the
# same 16-bit sum (add each byte, then rotate left one bit), read from a
# TGF runtime's routines at 0x413f60, 0x413e50 and 0x41437c:
#
# - DATA: the word after DATA_MARKER sums the data file's first bytes. A
#   mismatch: "This game has been modified since it was saved..."
# - RUNTIME: the word after RUNTIME_MARKER sums the .exe itself (that word
#   zeroed) up to a stored length. A mismatch shows the freeware notice and
#   quits. Rewriting the first check changes the .exe, so this follows it.
#
# Over the corpus the first matches 209 of 209 games and the second 77 of 84
# 32-bit runtimes by the stored length; the others sum the whole file or are
# 16-bit. KlikFix only rewrites a check it has just reproduced.

DATA_MARKER = bytes((0x77, 0x77, 0x78, 0x89, 0x45, 0x56))
RUNTIME_MARKER = bytes((0x77, 0x77, 0x16, 0x52, 0x49, 0x58))
RUNTIME_LENGTH_AT = 0xE6   # from DATA_MARKER: the summed length (a u32)


def _rotsum(data) -> int:
    total = 0
    for byte in data:
        total = (total + byte) & 0xFFFF
        total = ((total << 1) | (total >> 15)) & 0xFFFF
    return total


def klik96_checksum(data: bytes) -> int:
    """The data file check."""
    levels = min(struct.unpack_from("<H", data, 0x15C)[0], 32)
    block = bytearray(data[:0x166 + 4 * levels])
    block[0xF4:0xF6] = bytes(2)              # the save counter isn't covered
    options = struct.unpack_from("<H", block, KLIK96_OPTIONS)[0] & 0x1FFF
    struct.pack_into("<H", block, KLIK96_OPTIONS, options)
    return _rotsum(block[2:])


def _runtime_length(runtime: bytes) -> int | None:
    """How much of the .exe its own check covers: the length it stores, or
    the whole file, whichever reproduces the stored sum."""
    at = runtime.find(RUNTIME_MARKER) + len(RUNTIME_MARKER)
    stored = struct.unpack_from("<H", runtime, at)[0]
    blank = bytearray(runtime)
    blank[at:at + 2] = bytes(2)
    candidates = [len(runtime)]
    data_at = runtime.find(DATA_MARKER)
    if data_at >= 0 and data_at + RUNTIME_LENGTH_AT + 4 <= len(runtime):
        candidates.insert(0, struct.unpack_from(
            "<I", runtime, data_at + RUNTIME_LENGTH_AT)[0])
    for length in candidates:
        if 0 < length <= len(runtime) and _rotsum(blank[:length]) == stored:
            return length
    return None


def _runtime(game: Game) -> bytes | None:
    if game.kind != "klik96" or not game.exe:
        return None
    try:
        with open(game.exe, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def locked(game: Game) -> bool:
    """True when KlikFix can't change the game without it refusing to run."""
    runtime = _runtime(game)
    if runtime is None or DATA_MARKER not in runtime:
        return False
    at = runtime.find(DATA_MARKER) + len(DATA_MARKER)
    if struct.unpack_from("<H", runtime, at)[0] != klik96_checksum(game.data):
        return True
    return RUNTIME_MARKER in runtime and _runtime_length(runtime) is None


def runtime_for(game: Game, data: bytes) -> bytes | None:
    """The game's .exe with its checks updated for ``data``, or None when
    the runtime has no check (and needs no change)."""
    runtime = _runtime(game)
    if runtime is None or DATA_MARKER not in runtime:
        return None
    if locked(game):
        raise ValueError("This game's checks can't be updated.")
    length = _runtime_length(runtime) if RUNTIME_MARKER in runtime else None
    patched = bytearray(runtime)
    at = runtime.find(DATA_MARKER) + len(DATA_MARKER)
    struct.pack_into("<H", patched, at, klik96_checksum(data))
    if length is not None:
        at = runtime.find(RUNTIME_MARKER) + len(RUNTIME_MARKER)
        patched[at:at + 2] = bytes(2)
        struct.pack_into("<H", patched, at, _rotsum(patched[:length]))
    return bytes(patched)


if __name__ == "__main__":
    import sys
    for name in sys.argv[1:]:
        try:
            game = load(name)
        except (OSError, NotAGame) as error:
            print(f"{name}: {error}")
            continue
        width, height = game.size or (0, 0)
        print(f"{os.path.basename(name)}: {game.title or '(no name)'} -- "
              f"{game.product_name}, {width} x {height}"
              f"{', locked' if locked(game) else ''}\n"
              f"  {read_options(game.flags)}")
