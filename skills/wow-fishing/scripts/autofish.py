#!/usr/bin/env python3
"""Cast, listen for a bite, reel, and repeat using the WoW game-audio detector."""
import argparse
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
import os
import subprocess
import tempfile
import time

import numpy as np

from bobber import BobberDetector, camera
from listen import Detector, HOP, RATE, ROOT, game_audio, log


# Physical keys from the Apple HIToolbox virtual key table.
KEY_CODES = dict(zip("0123456789", (29, 18, 19, 20, 21, 23, 22, 26, 28, 25)))
KEY_CODES.update(f=3, f6=97, f7=98, f8=100, f9=101, f10=109, f11=103, f12=111)


class FishingSession:
    def __init__(self, casts, timeout, settle):
        self.limit = casts
        self.timeout = timeout
        self.settle = settle
        self.casts = 0
        self.reels = 0
        self.waiting = False
        self.last_cast = 0.0
        self.next_cast = 0.0
        self.finished = False

    def ready_for_cast(self, now):
        if self.waiting:
            return now - self.last_cast >= self.timeout
        return now >= self.next_cast

    def advance(self, now, bite):
        if self.waiting:
            if now - self.last_cast >= self.timeout:
                self.waiting = False
                self.next_cast = now
                log(f"Cast {self.casts} timed out")
            elif bite and now - self.last_cast >= 1.0:
                self.reels += 1
                self.waiting = False
                self.next_cast = now + self.settle
                self.finished = self.casts >= self.limit
                return "reel"
            else:
                return None
        if self.casts >= self.limit:
            self.finished = True
            return None
        if now < self.next_cast:
            return None
        self.casts += 1
        self.waiting = True
        self.last_cast = now
        return "cast"


def input_helper():
    source = ROOT / "FishingInput.m"
    directory = Path.home() / "Library/Caches/wow-fishing"
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "FishingInput"
    if not binary.exists() or binary.stat().st_mtime_ns < source.stat().st_mtime_ns:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            candidate = Path(tmp) / "FishingInput"
            subprocess.run(["xcrun", "clang", "-fobjc-arc", "-O2", "-framework", "Cocoa",
                            "-framework", "IOKit", str(source), "-o", str(candidate)], check=True)
            os.replace(candidate, binary)
    return binary


def ask(helper, command):
    helper.stdin.write(command + "\n")
    helper.stdin.flush()
    reply = helper.stdout.readline().strip()
    if not reply:
        raise RuntimeError("Input helper disconnected")
    return reply


def check_skill(helper, snapshot, previous):
    frame = snapshot(read_skill=True)
    opened = frame.skill is not None
    if not opened:
        reply = ask(helper, "skill-panel")
        if reply != "ok":
            raise RuntimeError(reply)
        opened = True
    try:
        readings = {}
        if frame.skill:
            readings[frame.skill] = 1
        for _ in range(6):
            time.sleep(0.15)
            observed = snapshot(read_skill=True).skill
            if observed is None:
                continue
            if previous and (observed[1] != previous[1] or not previous[0] <= observed[0] <= previous[0] + 10):
                continue
            readings[observed] = 1 + readings.get(observed, 0)
            if readings[observed] == 2:
                return observed
        raise RuntimeError("Could not confirm the fishing skill on the Professions panel")
    finally:
        if opened and ask(helper, "skill-panel") != "ok":
            raise RuntimeError("Could not close the Professions panel")


@contextmanager
def replay_audio(path):
    if path.suffix.lower() == ".f32":
        with path.open("rb") as stream:
            yield stream
        return
    with tempfile.TemporaryFile() as decoded:
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
                        "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
                       stdout=decoded, check=True)
        decoded.seek(0)
        yield decoded


def audio_chunks(replay, size, reconnect):
    if replay:
        with replay_audio(replay) as stream:
            for chunk in iter(lambda: stream.read(size), b""):
                if len(chunk) < size:
                    break
                yield chunk, False
        log("End of test audio")
        return
    attempts = 0
    while True:
        with game_audio(haptics=False) as audio:
            first = True
            for chunk in iter(lambda: audio.stdout.read(size), b""):
                if len(chunk) < size:
                    break
                attempts = 0
                yield chunk, first
                first = False
        if not reconnect or attempts == 12:
            raise RuntimeError("Game audio disconnected")
        attempts += 1
        log(f"Game audio disconnected. Reconnecting ({attempts}/12).")
        time.sleep(min(attempts, 4))


def run(args):
    binary = args.broker_helper if args.input == "broker" or args.input == "mock" else None
    if binary is None:
        binary = input_helper()
    if args.probe or args.request_access:
        return subprocess.run([str(binary), "probe" if args.probe else "request-access"]).returncode
    detector = Detector()
    session = FishingSession(args.casts, args.timeout, args.settle)
    size = HOP * 2 * np.dtype("<f4").itemsize
    command = [str(binary), args.input]
    if args.input in ("keys", "mouse"):
        command.extend((str(KEY_CODES[args.cast_key]), str(KEY_CODES[args.reel_key])))
    with ExitStack() as stack:
        helper = stack.enter_context(subprocess.Popen(command, stdin=subprocess.PIPE,
                                                      stdout=subprocess.PIPE, text=True, bufsize=1))
        # Close the command pipe before Popen.__exit__ waits for the worker.
        stack.callback(helper.stdin.close)
        if helper.stdout.readline().strip() != "ready":
            raise RuntimeError(f"The {args.input} input backend could not start")
        bobber = BobberDetector() if args.input == "mouse" else None
        snapshot = stack.enter_context(camera()) if bobber else None
        limit = f"check progress toward fishing skill {args.skill_target} every 10 casts" if args.skill_target else f"up to {args.casts} casts"
        log(f"Input={args.input} | {limit}")
        if args.input != "mock":
            log("Switch to World of Warcraft within 60 seconds. "
                + ("Switching away pauses the run." if args.skill_target else "Switching away ends the run."))
        focused = False
        paused = False
        next_focus_check = 0
        started = time.monotonic()
        audio_time = 0.0
        next_sighting = float("inf")
        checked_casts = -1
        skill = None
        chunks = stack.enter_context(closing(audio_chunks(args.replay, size, bool(args.skill_target))))
        for chunk, new_capture in chunks:
            if session.finished:
                break
            if new_capture and audio_time:
                log("Game audio connected again")
                focused = False
                paused = True
                next_focus_check = 0
                detector = Detector()
                if bobber:
                    bobber.before_cast = None
                    bobber.position = None
                next_sighting = float("inf")
            audio_time += HOP / RATE
            now = audio_time if args.replay else time.monotonic()
            if now >= next_focus_check:
                next_focus_check = now + 0.5
                if ask(helper, "focus") != "yes":
                    if focused:
                        if not args.skill_target:
                            log("Game lost focus. Fishing stopped.")
                            break
                        log("Game lost focus. Fishing paused.")
                        focused = False
                        paused = True
                        # The old float may disappear before the game returns.
                        detector.next_allowed = detector.frame + int(args.timeout * RATE)
                        if bobber:
                            bobber.before_cast = None
                            bobber.position = None
                        next_sighting = float("inf")
                    if not paused and time.monotonic() - started > 60:
                        raise RuntimeError("World of Warcraft did not become the foreground app")
                    continue
                if paused:
                    log("Game is foreground. Fishing resumed.")
                    paused = False
                focused = True
            if not focused:
                continue
            if (args.skill_target and session.casts != checked_casts and session.casts % 10 == 0
                    and session.ready_for_cast(now)):
                skill = check_skill(helper, snapshot, skill)
                checked_casts = session.casts
                log(f"Fishing skill {skill[0]}/{skill[1]} after {checked_casts} casts")
                if skill[0] >= args.skill_target:
                    log(f"Target reached: {skill[0]} >= {args.skill_target}")
                    break
                if skill[1] < args.skill_target:
                    raise RuntimeError(f"Fishing skill cap {skill[1]} is below target {args.skill_target}")
                now = time.monotonic()
            match = detector.process(np.frombuffer(chunk, dtype="<f4"))
            click = None
            if bobber and session.waiting:
                if match and 1.0 <= now - session.last_cast < session.timeout:
                    for attempt in range(3):
                        frame = snapshot()
                        target = bobber.locate(frame, local_only=attempt < 2)
                        if target:
                            x, y, score = target
                            click = f"click {frame.window_id} {frame.width} {frame.height} {x} {y}"
                            log(f"Bobber at {x},{y}, match={score:.2f}")
                            break
                        if attempt < 2:
                            time.sleep(0.12)
                    if click is None:
                        log("Heard a bite, but could not localize one bobber")
                        match = None
                elif bobber.position is None and now >= next_sighting:
                    frame = snapshot()
                    target = bobber.locate(frame)
                    if target:
                        bobber.position = target[:2]
                        x, y = bobber.position
                        reply = ask(helper, f"aim {frame.window_id} {frame.width} {frame.height} {x} {y}")
                        log(f"Bobber aim at {x},{y}: {reply}")
                    next_sighting = now + 0.8
            action = session.advance(now, match)
            if action:
                if bobber and action == "cast":
                    bobber.start_cast(snapshot())
                    next_sighting = now + 1.9
                    detector.next_allowed = detector.frame
                result = ask(helper, click or action)
                if result.split()[0] != "ok":
                    raise RuntimeError(result)
                detail = f" ({match[0]})" if action == "reel" else ""
                log(f"audio {audio_time:.2f}s  #{session.casts} {action}{detail}  {result}")
        log(f"Finished: {session.casts} casts sent, {session.reels} reels sent")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", choices=["hid", "broker", "mock", "keys", "mouse"],
                        help="native virtual HID (default), Xbox broker, simulated output, keyboard, or keyboard cast with bobber right-click")
    parser.add_argument("--cast-key", type=str.lower, choices=KEY_CODES,
                        help="key bound to fishing (default 1 in mouse mode, F9 in keyboard mode)")
    parser.add_argument("--reel-key", type=str.lower, choices=KEY_CODES, default="f10",
                        help="keyboard key already bound to Interact (default F10)")
    parser.add_argument("--broker-helper", type=lambda path: Path(path).resolve(),
                        help="path to FishingBroker; with --input mock, use its in-memory backend")
    parser.add_argument("--casts", type=int, help="maximum casts (default 3 without a skill target)")
    parser.add_argument("--skill-target", type=int,
                        help="mouse mode only: check the Professions panel every 10 casts, stop at this skill")
    parser.add_argument("--timeout", type=float, default=32, help="seconds until an unanswered cast is retried")
    parser.add_argument("--settle", type=float, default=1.6, help="seconds between reeling and the next cast")
    parser.add_argument("--replay", type=Path, help="audio file (or 16 kHz mono .f32); always uses mock output")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--probe", action="store_true", help="show HID and keyboard input availability")
    options.add_argument("--request-access", action="store_true", help="request normal macOS keyboard-posting access")
    args = parser.parse_args()
    if not args.input:
        args.input = "mock" if args.replay else "hid"
    if args.cast_key is None:
        args.cast_key = "1" if args.input == "mouse" else "f9"
    if args.skill_target is not None and (args.input != "mouse" or not 1 <= args.skill_target <= 450):
        parser.error("--skill-target requires mouse mode and a skill from 1 to 450")
    if args.casts is None:
        args.casts = float("inf") if args.skill_target else 3
    if args.input == "keys" and args.cast_key == args.reel_key:
        parser.error("use different keyboard keys for casting and reeling")
    if args.input == "broker" and not args.broker_helper:
        parser.error("--input broker requires --broker-helper")
    if args.broker_helper and (args.input not in ("broker", "mock") or args.request_access):
        parser.error("--broker-helper requires --input broker or --input mock")
    if args.replay and not args.replay.is_file():
        parser.error("replay audio file not found")
    if args.replay and args.input != "mock":
        parser.error("--replay is only available with --input mock")
    if (args.casts < 1 or not np.isfinite(args.timeout) or args.timeout <= 1.0 or
            not np.isfinite(args.settle) or args.settle < 0):
        parser.error("casts must be positive, timeout > 1 second, and settle >= 0")
    try:
        raise SystemExit(run(args))
    except KeyboardInterrupt:
        print("Stopped.", flush=True)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
