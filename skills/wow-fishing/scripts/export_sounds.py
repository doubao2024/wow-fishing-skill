#!/usr/bin/env python3
"""Extract the four WoW Fishing Hooked templates from a local CASC installation."""
import argparse
import ctypes as ct
import hashlib
import os
from pathlib import Path

FILES = {
    569816: "fishbite",
    569285: "fishingbobber_ver2_1",
    568970: "fishingbobber_ver2_2",
    569044: "fishingbobber_ver2_3",
}
DATA_DIR = Path(os.environ.get("WOW_FISHING_DATA_DIR",
                              Path.home() / "Library/Application Support/wow-fishing")).expanduser()


def extract(library, game, output):
    lib = ct.CDLL(str(library.resolve()))
    handle, word = ct.c_void_p, ct.c_uint32

    def api(name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args
        return fn

    open_storage = api("CascOpenStorage", ct.c_bool, ct.c_char_p, word, ct.POINTER(handle))
    open_file = api("CascOpenFile", ct.c_bool, handle, handle, word, word, ct.POINTER(handle))
    get_size = api("CascGetFileSize", word, handle, ct.POINTER(word))
    get_info = api("CascGetFileInfo", ct.c_bool, handle, ct.c_int, handle, ct.c_size_t, ct.POINTER(ct.c_size_t))
    read = api("CascReadFile", ct.c_bool, handle, handle, word, ct.POINTER(word))
    close_file = api("CascCloseFile", ct.c_bool, handle)
    close_storage = api("CascCloseStorage", ct.c_bool, handle)
    storage = handle()
    if not open_storage(bytes(game), 0xffffffff, ct.byref(storage)):
        raise RuntimeError(f"Could not open CASC storage at {game}")
    try:
        output.mkdir(parents=True, exist_ok=True)
        for file_id, name in FILES.items():
            f = handle()
            # Open by FileDataID (3) and verify stored data during reads (0x10).
            if not open_file(storage, handle(file_id), 0xffffffff, 0x13, ct.byref(f)):
                raise RuntimeError(f"FileDataID {file_id} missing")
            try:
                length = get_size(f, None)
                if not 0 < length < 2_000_000:
                    raise RuntimeError(f"Unexpected file length for {name}")
                data, count = ct.create_string_buffer(length), word()
                key = ct.create_string_buffer(16)
                if not (read(f, data, length, ct.byref(count)) and count.value == length
                        and get_info(f, 0, key, len(key), None)):
                    raise RuntimeError(f"Could not read {name}")
                if not data.raw.startswith(b"OggS") or hashlib.md5(data.raw).digest() != key.raw:
                    raise RuntimeError(f"Content verification failed for {name}")
                path = output / (name + ".ogg")
                if path.exists() and path.read_bytes() != data.raw:
                    raise RuntimeError(f"{path} differs. Choose a new output directory to compare builds.")
                if not path.exists():
                    path.write_bytes(data.raw)
                print(file_id, path.name, length, key.raw.hex())
            finally:
                close_file(f)
    finally:
        close_storage(storage)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("library", type=Path, help="built CascLib framework binary or shared library")
    ap.add_argument("--game", type=Path, default=Path("/Applications/World of Warcraft"))
    ap.add_argument("--output", type=Path, default=DATA_DIR / "sounds")
    args = ap.parse_args()
    extract(args.library, args.game, args.output)
