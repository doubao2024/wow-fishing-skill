#!/usr/bin/env python3
"""Listen for WoW fishing sounds and pulse the Xbox controller on a match (macOS)."""
import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime
import os
from pathlib import Path
import subprocess
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("WOW_FISHING_DATA_DIR",
                              Path.home() / "Library/Application Support/wow-fishing")).expanduser()
RATE = 8000
HOP = 640                    # Check the newest 80 ms.
ANCHOR = 800                 # Compare two separate 100 ms waveform fragments.
FFT_SIZE = 2048
PITCHES = np.arange(0.84, 1.165, 0.005)
FIRST = 0.28
SECOND = 0.44


def log(message):
    print(f"{datetime.now():%H:%M:%S.%f}"[:-3] + " " + message, flush=True)


def filter_audio(samples, previous):
    """Downmix adjacent 16 kHz samples and attenuate low-frequency background."""
    mono = samples.reshape(-1, 2).mean(axis=1)
    return mono - 0.75 * np.r_[previous, mono[:-1]], mono[-1]


class Detector:
    def __init__(self):
        self.names = []
        self.pitches = []
        self.offsets = []
        early, late = [], []
        for path in sorted((DATA_DIR / "sounds").glob("*.ogg")):
            pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                                           "-ar", "16000", "-ac", "1", "-f", "f32le", "-"])
            raw = np.frombuffer(pcm, dtype="<f4")
            index = np.arange(raw.size)
            for pitch in PITCHES:
                # Predict how the engine's playback pitch changes both timing and waveform.
                for offset, bank in ((FIRST, early), (SECOND, late)):
                    positions = offset * 16000 + np.arange(-2, 2 * ANCHOR) * pitch
                    wave = np.interp(positions, index, raw)
                    window = filter_audio(wave[2:], wave[:2].mean())[0]
                    bank.append(window / np.linalg.norm(window))
                self.names.append(path.stem)
                self.pitches.append(pitch)
                self.offsets.append(round((SECOND - FIRST) * RATE / pitch))
        if not late:
            raise RuntimeError(f"No OGG files in {DATA_DIR / 'sounds'}; run export_sounds.py first")
        self.early = np.asarray(early)
        self.late_fft = np.fft.rfft(np.asarray(late)[:, ::-1], FFT_SIZE)
        self.history = np.zeros(ANCHOR + HOP - 1 + max(self.offsets) + 8)
        self.previous = 0.0
        self.frame = 0
        self.next_allowed = 0

    def process(self, samples):
        filtered, self.previous = filter_audio(samples, self.previous)
        self.history[:-HOP] = self.history[HOP:]
        self.history[-HOP:] = filtered
        self.frame += HOP
        if self.frame < self.next_allowed:
            return None
        segment = self.history[-(ANCHOR + HOP - 1):]
        energy = np.r_[0., np.cumsum(segment * segment)]
        norm = np.sqrt(np.maximum(energy[ANCHOR:] - energy[:-ANCHOR], 1e-14))
        if norm.max() < 1e-5:
            return None
        product = self.late_fft * np.fft.rfft(segment, FFT_SIZE)
        corr = np.fft.irfft(product, FFT_SIZE)[:, ANCHOR - 1:ANCHOR - 1 + HOP]
        scores = np.abs(corr) / norm
        row, col = np.unravel_index(scores.argmax(), scores.shape)
        recent = float(scores[row, col])
        if recent < 0.25:
            return None
        # A second match at the expected delay rejects isolated similar splashes.
        start = len(self.history) - len(segment) + col - self.offsets[row]
        vicinity = self.history[start - 6:start + ANCHOR + 6]
        windows = np.lib.stride_tricks.sliding_window_view(vicinity, ANCHOR)
        earlier = float(np.max(np.abs(windows @ self.early[row]) /
                               np.maximum(np.linalg.norm(windows, axis=1), 1e-7)))
        if earlier < 0.17:
            return None
        self.next_allowed = self.frame + int(2.0 * RATE)
        return self.names[row], self.pitches[row], recent, earlier


@contextmanager
def game_audio(*, haptics=True):
    with tempfile.TemporaryDirectory(prefix="wow-audio-") as tmp:
        binary = Path(tmp) / "GameAudio"
        subprocess.run(["xcrun", "swiftc", "-O", "-parse-as-library", str(ROOT / "GameAudio.swift"),
                        "-o", str(binary)], check=True)
        command = [str(binary)] if haptics else [str(binary), "--audio-only"]
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            yield proc
        finally:
            proc.stdin.close()
            proc.stdout.close()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait()


def listen(minutes, diagnostic):
    detector = Detector()
    with game_audio() as proc, ExitStack() as stack:
        recording = stack.enter_context(diagnostic.open("wb")) if diagnostic else None
        started = time.monotonic()
        received_audio = False
        chunk_size = HOP * 2 * 4
        while time.monotonic() - started < minutes * 60:
            chunk = proc.stdout.read(chunk_size)
            if len(chunk) < chunk_size:
                raise RuntimeError("Game audio stream ended")
            if recording and time.monotonic() - started < 120:
                recording.write(chunk)
            samples = np.frombuffer(chunk, dtype="<f4")
            if not received_audio and np.max(np.abs(samples)) > 1e-5:
                log("READY – receiving game sound")
                received_audio = True
            match = detector.process(samples)
            if match:
                name, pitch, recent, earlier = match
                proc.stdin.write(b"pulse\n")
                proc.stdin.flush()
                log(f"BITE {name} pitch={pitch:.3f} match={recent:.2f}/{earlier:.2f}")
        log("Listener stopped")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--minutes", type=float, default=10, help="duration of the trial (default 10)")
    ap.add_argument("--diagnostic", type=Path, help="save the first two minutes of game audio (16 kHz mono float PCM)")
    args = ap.parse_args()
    if not np.isfinite(args.minutes) or args.minutes <= 0:
        ap.error("--minutes must be positive and finite")
    try:
        listen(args.minutes, args.diagnostic)
    except KeyboardInterrupt:
        pass
