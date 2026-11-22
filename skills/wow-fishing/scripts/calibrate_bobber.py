#!/usr/bin/env python3
"""Save the color feature around a bobber you point at in the game window."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import numpy as np

from bobber import Frame, camera, feature
from listen import DATA_DIR


def get_template(frame: Frame):
    if frame.cursor is None:
        raise RuntimeError("Keep World of Warcraft in front and point at the body of the bobber")
    x, y = frame.cursor
    radius = max(6, round(14 * frame.height / 1294))
    if not (radius <= x < frame.width - radius and radius <= y < frame.height - radius):
        raise RuntimeError("The pointer is too close to the edge of the game window")
    crop = frame.pixels[y - radius:y + radius, x - radius:x + radius]
    coordinates = np.rint(np.linspace(0, len(crop) - 1, 28)).astype(int)
    template = feature(crop[np.ix_(coordinates, coordinates)])
    if np.std(template) < 1.8:
        raise RuntimeError("The patch lacks contrast. Put the pointer over the bobber body and try again.")
    return template


def calibrate(delay: float, output: Path):
    with camera() as snapshot:
        print("Cast manually, hover over the middle of the bobber, and leave the pointer still.", flush=True)
        time.sleep(delay)
        frame = snapshot(read_cursor=True)
    template = get_template(frame)
    prior = np.load(output, allow_pickle=False) if output.is_file() else np.empty((0, 28, 28), dtype=np.float32)
    output.parent.mkdir(parents=True, exist_ok=True)
    templates = np.concatenate((prior[-5:], template[np.newaxis]))
    with TemporaryDirectory(dir=output.parent) as temporary:
        pending = Path(temporary) / output.name
        np.save(pending, templates, allow_pickle=False)
        pending.replace(output)
    print(f"Saved one bobber template from {frame.cursor} at {frame.width}×{frame.height} in {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delay", type=float, default=8, help="seconds to switch to the game, cast, and aim")
    args = parser.parse_args()
    if not np.isfinite(args.delay) or not 0 <= args.delay <= 30:
        parser.error("--delay must be between 0 and 30 seconds")
    try:
        calibrate(args.delay, DATA_DIR / "examples" / "bobber-features.npy")
    except (RuntimeError, OSError) as error:
        raise SystemExit(str(error))
