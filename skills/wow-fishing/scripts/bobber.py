"""Locate a fishing bobber in a captured WoW window."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import subprocess
import tempfile

import numpy as np

from listen import DATA_DIR, ROOT

MIN_SCORE = 0.67


def feature(pixels):
    # Yellow cork and red feathers stand out against blue water and stone.
    pixels = np.asarray(pixels, dtype=np.float32)
    return pixels[:, :, 0] - pixels[:, :, 2]


@dataclass(frozen=True)
class Frame:
    window_id: int
    width: int
    height: int
    pixels: np.ndarray
    skill: tuple[int, int] | None = None
    cursor: tuple[int, int] | None = None

    @property
    def dimensions(self):
        return self.window_id, self.width, self.height


@contextmanager
def camera():
    with tempfile.TemporaryDirectory(prefix="wow-vision-") as directory:
        binary = Path(directory) / "FishingVision"
        subprocess.run(["xcrun", "swiftc", "-O", "-parse-as-library", str(ROOT / "FishingVision.swift"),
                        "-o", str(binary)], check=True)
        with subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            def snapshot(*, read_skill=False, read_cursor=False):
                command = b"snapshot skill\n" if read_skill else b"snapshot cursor\n" if read_cursor else b"snapshot\n"
                process.stdin.write(command)
                process.stdin.flush()
                header = process.stdout.readline().decode().split()
                if len(header) != 8 or header[0] != "frame":
                    raise RuntimeError("Game snapshot failed: " + " ".join(header))
                window_id, width, height, skill, cap, x, y = map(int, header[1:])
                data = process.stdout.read(width * height * 4)
                if len(data) != width * height * 4:
                    raise RuntimeError("Game snapshot ended early")
                return Frame(window_id, width, height, np.frombuffer(data, np.uint8).reshape(height, width, 4),
                             (skill, cap) if cap else None, (x, y) if x >= 0 and y >= 0 else None)
            try:
                yield snapshot
            finally:
                process.stdin.close()


def integral_image(values):
    summed = np.cumsum(np.cumsum(values, axis=0, dtype=np.float64), axis=1)
    return np.pad(summed, ((1, 0), (1, 0)))


def moving_sum(integral, height, width):
    return integral[height:, width:] - integral[:-height, width:] - integral[height:, :-width] + integral[:-height, :-width]


class BobberDetector:
    def __init__(self):
        path = DATA_DIR / "examples" / "bobber-features.npy"
        if not path.is_file():
            raise RuntimeError(f"No bobber templates at {path}; run calibrate_bobber.py first")
        self.templates = np.load(path, allow_pickle=False)
        self.kernels = {}
        self.before_cast = None
        self.position = None

    def start_cast(self, frame):
        self.before_cast = frame
        self.position = None

    def locate(self, frame, local_only=False):
        height, width = frame.height, frame.width
        if self.before_cast is None or frame.dimensions != self.before_cast.dimensions:
            return None
        x0, x1 = round(width * 0.31), round(width * 0.69)
        y0, y1 = round(height * 0.27), round(height * 0.56)
        scale = height / 1294
        if self.position is not None and local_only:
            x, y = self.position
            radius = round(46 * scale)
            x0, x1 = max(x0, x-radius), min(x1, x+radius)
            y0, y1 = max(y0, y-radius), min(y1, y+radius)
        current = feature(frame.pixels[y0:y1, x0:x1])
        before = feature(self.before_cast.pixels[y0:y1, x0:x1])
        if min(current.shape) < 32:
            return None
        largest_template = round(self.templates.shape[1] * scale * 1.45)
        fft_shape = tuple(1 << (length + largest_template - 1).bit_length() for length in current.shape)
        spectrum = np.fft.rfft2(current, s=fft_shape, axes=(0, 1))
        sums = integral_image(current)
        squares = integral_image(current * current)
        changes = integral_image(np.abs(current - before))
        locations = []
        for i, original in enumerate(self.templates):
            for distance in (0.82, 1.0, 1.2, 1.45):
                size = max(13, round(original.shape[0] * scale * distance))
                if size > min(current.shape):
                    continue
                key = i, size, fft_shape
                if key not in self.kernels:
                    coordinates = np.rint(np.linspace(0, original.shape[0]-1, size)).astype(int)
                    kernel = original[np.ix_(coordinates, coordinates)].copy()
                    kernel -= kernel.mean()
                    kernel /= np.linalg.norm(kernel)
                    self.kernels[key] = np.fft.rfft2(kernel[::-1, ::-1], s=fft_shape, axes=(0, 1))
                convolved = np.fft.irfft2(spectrum * self.kernels[key], s=fft_shape, axes=(0, 1))
                valid = convolved[size-1:current.shape[0], size-1:current.shape[1]]
                energy = moving_sum(squares, size, size) - moving_sum(sums, size, size)**2 / (size*size)
                score = valid / np.sqrt(np.maximum(energy, 1))
                score[(energy < size * size) |
                      (moving_sum(changes, size, size) < 1.8 * size * size)] = 0
                # Keep the top two peaks separated by at least one bobber width.
                for _ in range(2):
                    y, x = np.unravel_index(np.argmax(score), score.shape)
                    confidence = float(score[y, x])
                    if confidence < MIN_SCORE:
                        break
                    locations.append((confidence, x0+x+size//2, y0+y+size//2))
                    score[max(0, y-size):y+size+1, max(0, x-size):x+size+1] = -1
        if not locations:
            return None
        best = max(locations)
        if any(score >= best[0]-0.08 and np.hypot(x-best[1], y-best[2]) > 28*scale
               for score, x, y in locations):
            return None
        return int(best[1]), int(best[2]), best[0]
