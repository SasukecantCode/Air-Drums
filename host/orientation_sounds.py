#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import termios
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple


SENSOR_RE = re.compile(
    r"S(?P<sid>[12])\s*->\s*X:\s*(?P<x>-?\d+)\s*Y:\s*(?P<y>-?\d+)\s*Z:\s*(?P<z>-?\d+)",
    re.IGNORECASE,
)


def pick_player(explicit: Optional[str]) -> str:
    if explicit:
        return explicit
    if shutil.which("paplay"):
        return "paplay"
    if shutil.which("aplay"):
        return "aplay"
    raise RuntimeError("No audio player found. Install 'pulseaudio-utils' (paplay) or 'alsa-utils' (aplay).")


def play_wav(player: str, wav_path: str) -> None:
    # Fire-and-forget so serial reading stays responsive.
    if player == "paplay":
        subprocess.Popen([player, wav_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif player == "aplay":
        subprocess.Popen([player, "-q", wav_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        # Allow custom player commands like: "ffplay -nodisp -autoexit"
        # In that case, split on spaces (simple). If you need quoting, wrap with a small shell script.
        cmd = player.split() + [wav_path]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def log(msg: str) -> None:
    print(msg, flush=True)


def zone_label_plane(cx: int, cy: int, cz: int, axis_thresh: int, z_plane: int, z_vert: int) -> str:
    """Classify orientation relative to calibrated offsets.

    Logic (what you asked for):
    - If sensor is "vertical" (|cz| large): use +Z / -Z
    - Else if sensor is "horizontal" (close to XY plane): use +X/-X or +Y/-Y
    - Else: CENTER (dead-zone to avoid chattering)
    """
    if abs(cz) >= z_vert:
        return "+Z" if cz >= 0 else "-Z"

    if abs(cz) <= z_plane:
        ax, ay = abs(cx), abs(cy)
        if max(ax, ay) < axis_thresh:
            return "CENTER"
        if ax >= ay:
            return "+X" if cx >= 0 else "-X"
        return "+Y" if cy >= 0 else "-Y"

    return "CENTER"


def zone_label_drift(cx: int, cy: int, cz: int, axis_thresh: int) -> str:
    """Trigger purely on drift from calibrated origin.

    - Calibration offsets define origin (0,0,0)
    - Pick the dominant axis (X/Y/Z) when deviation exceeds axis_thresh
    """
    ax, ay, az = abs(cx), abs(cy), abs(cz)
    m = max(ax, ay, az)
    if m < axis_thresh:
        return "CENTER"
    if ax >= ay and ax >= az:
        return "+X" if cx >= 0 else "-X"
    if ay >= ax and ay >= az:
        return "+Y" if cy >= 0 else "-Y"
    return "+Z" if cz >= 0 else "-Z"


def load_map(map_path: str) -> Dict[str, str]:
    with open(map_path, "r", encoding="utf-8") as f:
        mapping = json.load(f)
    if not isinstance(mapping, dict):
        raise ValueError("sound map must be a JSON object")
    return {str(k): str(v) for k, v in mapping.items()}


def load_calibration(
    cal_path: str,
) -> Tuple[Tuple[float, float, float], Tuple[float, float, float], Optional[int], Optional[int], Optional[int]]:
    with open(cal_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    s1 = data.get("S1", {})
    s2 = data.get("S2", {})
    off1 = (float(s1.get("x", 0.0)), float(s1.get("y", 0.0)), float(s1.get("z", 0.0)))
    off2 = (float(s2.get("x", 0.0)), float(s2.get("y", 0.0)), float(s2.get("z", 0.0)))
    rec = data.get("recommended_threshold", None)
    rec_z_plane = data.get("recommended_z_plane", None)
    rec_z_vert = data.get("recommended_z_vert", None)
    try:
        rec_i = int(rec) if rec is not None else None
    except Exception:
        rec_i = None
    try:
        rec_plane_i = int(rec_z_plane) if rec_z_plane is not None else None
    except Exception:
        rec_plane_i = None
    try:
        rec_vert_i = int(rec_z_vert) if rec_z_vert is not None else None
    except Exception:
        rec_vert_i = None

    return off1, off2, rec_i, rec_plane_i, rec_vert_i


def resolve_wav(repo_root: str, wav_ref: str) -> str:
    # Allow map to reference either absolute paths or repo-relative paths.
    if os.path.isabs(wav_ref):
        return wav_ref
    return os.path.join(repo_root, wav_ref)


def configure_serial(fd: int, baud: int) -> None:
    attrs = termios.tcgetattr(fd)

    # Input flags
    attrs[0] = 0
    # Output flags
    attrs[1] = 0
    # Control flags: 8N1, enable receiver, ignore modem control lines
    attrs[2] = attrs[2] | termios.CREAD | termios.CLOCAL
    attrs[2] = attrs[2] & ~termios.PARENB
    attrs[2] = attrs[2] & ~termios.CSTOPB
    attrs[2] = attrs[2] & ~termios.CSIZE
    attrs[2] = attrs[2] | termios.CS8
    # Local flags
    attrs[3] = 0

    # VMIN/VTIME: return as soon as at least 1 byte is available, with a short timeout
    attrs[6][termios.VMIN] = 0
    attrs[6][termios.VTIME] = 1

    baud_map = {
        9600: termios.B9600,
        19200: termios.B19200,
        38400: termios.B38400,
        57600: termios.B57600,
        115200: termios.B115200,
    }
    if baud not in baud_map:
        raise ValueError(f"Unsupported baud {baud}. Add it to baud_map if needed.")

    # Portable way: set input/output speed slots directly.
    # attrs layout: [iflag, oflag, cflag, lflag, ispeed, ospeed, cc]
    attrs[4] = baud_map[baud]
    attrs[5] = baud_map[baud]
    termios.tcsetattr(fd, termios.TCSANOW, attrs)


@dataclass
class DebouncedOrientation:
    stable_count: int
    cooldown_ms: int

    _last_raw: Optional[str] = None
    _raw_run: int = 0
    _stable: Optional[str] = None
    _last_play_ts: float = 0.0

    def update(self, raw: str) -> Tuple[Optional[str], bool]:
        # returns (new_stable_label, changed)
        if raw == self._last_raw:
            self._raw_run += 1
        else:
            self._last_raw = raw
            self._raw_run = 1

        if self._raw_run < self.stable_count:
            return (None, False)

        if raw == self._stable:
            return (None, False)

        self._stable = raw
        return (raw, True)

    def can_play(self) -> bool:
        now = time.time()
        return (now - self._last_play_ts) * 1000.0 >= self.cooldown_ms

    def mark_played(self) -> None:
        self._last_play_ts = time.time()


def main() -> int:
    parser = argparse.ArgumentParser(description="Play WAVs on ADXL345 orientation changes (reads Arduino serial output).")
    parser.add_argument("--port", default="/dev/ttyUSB0", help="Serial port, e.g. /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate (must match Arduino Serial.begin)")
    parser.add_argument("--map", dest="map_path", default="sound_map.json", help="JSON mapping file")
    parser.add_argument("--calibration-file", default=None, help="JSON calibration file with S1/S2 offsets")
    parser.add_argument(
        "--require-calibration",
        action="store_true",
        help="Fail if --calibration-file is missing instead of auto-calibrating",
    )
    parser.add_argument("--player", default=None, help="Audio player: paplay, aplay, or custom command")
    parser.add_argument("--stable-count", type=int, default=1, help="Samples needed to accept an orientation")
    parser.add_argument("--cooldown-ms", type=int, default=250, help="Minimum time between plays per sensor")
    parser.add_argument(
        "--threshold",
        type=int,
        default=0,
        help="Min |axis| (after calibration offset) to consider a zone; 0 = auto from calibration",
    )
    parser.add_argument(
        "--mode",
        choices=["drift", "plane"],
        default="drift",
        help="Classification mode: drift=dominant-axis deviation from origin, plane=XY-plane vs ±Z",
    )
    parser.add_argument(
        "--z-plane",
        type=int,
        default=0,
        help="Max |cz| to be considered horizontal/XY plane; 0 = auto from threshold",
    )
    parser.add_argument(
        "--z-vert",
        type=int,
        default=0,
        help="Min |cz| to be considered vertical/Z; 0 = auto from threshold",
    )
    parser.add_argument(
        "--calibrate-seconds",
        type=float,
        default=3.0,
        help="Seconds to calibrate baseline offsets before playing sounds",
    )
    parser.add_argument("--print", dest="do_print", action="store_true", help="Print parsed values/orientations")
    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    map_path = args.map_path
    if not os.path.isabs(map_path):
        map_path = os.path.join(repo_root, map_path)

    mapping = load_map(map_path)
    player = pick_player(args.player)

    s1 = DebouncedOrientation(stable_count=args.stable_count, cooldown_ms=args.cooldown_ms)
    s2 = DebouncedOrientation(stable_count=args.stable_count, cooldown_ms=args.cooldown_ms)

    # Load saved calibration (if provided)
    recommended_threshold: Optional[int] = None
    recommended_z_plane: Optional[int] = None
    recommended_z_vert: Optional[int] = None
    if args.calibration_file:
        cal_path = args.calibration_file
        if not os.path.isabs(cal_path):
            cal_path = os.path.join(repo_root, cal_path)
        if os.path.exists(cal_path):
            c1, c2, recommended_threshold, recommended_z_plane, recommended_z_vert = load_calibration(cal_path)
            off1 = [c1[0], c1[1], c1[2]]
            off2 = [c2[0], c2[1], c2[2]]
            calibrated = True
            print(
                "Loaded calibration. Offsets: "
                f"S1({off1[0]:.1f},{off1[1]:.1f},{off1[2]:.1f}) "
                f"S2({off2[0]:.1f},{off2[1]:.1f},{off2[2]:.1f})"
            )
            if recommended_threshold is not None:
                print(f"Calibration recommends THRESH={recommended_threshold}")
            if recommended_z_plane is not None or recommended_z_vert is not None:
                print(f"Calibration recommends ZPLANE={recommended_z_plane} ZVERT={recommended_z_vert}")
        else:
            if args.require_calibration:
                raise SystemExit(f"Calibration file not found: {cal_path}. Run calibration first.")

    axis_thresh = args.threshold
    if axis_thresh <= 0:
        axis_thresh = recommended_threshold if recommended_threshold is not None else 80

    z_plane = args.z_plane
    if z_plane <= 0:
        z_plane = recommended_z_plane if recommended_z_plane is not None else axis_thresh

    z_vert = args.z_vert
    if z_vert <= 0:
        z_vert = recommended_z_vert if recommended_z_vert is not None else max(axis_thresh * 2, axis_thresh + 80)

    log(f"Using mode={args.mode} axis_thresh={axis_thresh} z_plane={z_plane} z_vert={z_vert}")

    # Calibration accumulators (simple mean offset)
    cal_end = time.time() + max(0.0, args.calibrate_seconds)
    cal_count_1 = 0
    cal_sum_1 = [0, 0, 0]
    cal_count_2 = 0
    cal_sum_2 = [0, 0, 0]

    off1 = locals().get("off1", [0.0, 0.0, 0.0])
    off2 = locals().get("off2", [0.0, 0.0, 0.0])
    calibrated = locals().get("calibrated", False) or (args.calibrate_seconds <= 0 and not args.require_calibration)

    if not calibrated:
        log(f"Calibrating for {args.calibrate_seconds:.1f}s... averaging samples")

    fd = os.open(args.port, os.O_RDWR | os.O_NOCTTY)
    try:
        configure_serial(fd, args.baud)

        buf = b""
        last_s1: Optional[Tuple[int, int, int]] = None
        last_s2: Optional[Tuple[int, int, int]] = None
        try:
            while True:
                chunk = os.read(fd, 256)
                if not chunk:
                    # No data this tick
                    continue
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        text = line.decode("utf-8", errors="ignore").strip()
                    except Exception:
                        continue

                    # Parse any S1/S2 readings that appear in this line.
                    saw_any = False
                    for m in SENSOR_RE.finditer(text):
                        saw_any = True
                        sid = m.group("sid")
                        x = int(m.group("x"))
                        y = int(m.group("y"))
                        z = int(m.group("z"))
                        if sid == "1":
                            last_s1 = (x, y, z)
                            if not calibrated and time.time() <= cal_end:
                                cal_count_1 += 1
                                cal_sum_1[0] += x
                                cal_sum_1[1] += y
                                cal_sum_1[2] += z
                        else:
                            last_s2 = (x, y, z)
                            if not calibrated and time.time() <= cal_end:
                                cal_count_2 += 1
                                cal_sum_2[0] += x
                                cal_sum_2[1] += y
                                cal_sum_2[2] += z

                    # If we're calibrating, end strictly by time (no stability requirement).
                    if not calibrated and time.time() > cal_end:
                        if cal_count_1 > 0:
                            off1 = [cal_sum_1[i] / cal_count_1 for i in range(3)]
                        if cal_count_2 > 0:
                            off2 = [cal_sum_2[i] / cal_count_2 for i in range(3)]
                        calibrated = True
                        log(
                            "Calibration done. Offsets: "
                            f"S1({off1[0]:.1f},{off1[1]:.1f},{off1[2]:.1f}) "
                            f"S2({off2[0]:.1f},{off2[1]:.1f},{off2[2]:.1f})"
                        )

                    # During calibration window, do not play sounds yet.
                    if not calibrated:
                        continue

                    if not saw_any:
                        continue

                    if last_s1 is None or last_s2 is None:
                        # Wait until we have at least one sample from each sensor.
                        continue

                    x1, y1, z1 = last_s1
                    x2, y2, z2 = last_s2

                    cx1 = int(round(x1 - off1[0]))
                    cy1 = int(round(y1 - off1[1]))
                    cz1 = int(round(z1 - off1[2]))
                    cx2 = int(round(x2 - off2[0]))
                    cy2 = int(round(y2 - off2[1]))
                    cz2 = int(round(z2 - off2[2]))

                    if args.mode == "plane":
                        o1 = zone_label_plane(cx1, cy1, cz1, axis_thresh=axis_thresh, z_plane=z_plane, z_vert=z_vert)
                        o2 = zone_label_plane(cx2, cy2, cz2, axis_thresh=axis_thresh, z_plane=z_plane, z_vert=z_vert)
                    else:
                        o1 = zone_label_drift(cx1, cy1, cz1, axis_thresh=axis_thresh)
                        o2 = zone_label_drift(cx2, cy2, cz2, axis_thresh=axis_thresh)

                    if args.do_print:
                        log(
                            f"S1 raw({x1:>6},{y1:>6},{z1:>6}) cal({cx1:>6},{cy1:>6},{cz1:>6}) -> {o1} | "
                            f"S2 raw({x2:>6},{y2:>6},{z2:>6}) cal({cx2:>6},{cy2:>6},{cz2:>6}) -> {o2}"
                        )

                    new1, changed1 = s1.update(o1)
                    if changed1 and new1 and s1.can_play():
                        key = f"S1:{new1}"
                        if key in mapping:
                            wav = resolve_wav(repo_root, mapping[key])
                            if os.path.exists(wav):
                                log(f"PLAY {key} -> {os.path.basename(wav)}")
                                play_wav(player, wav)
                                s1.mark_played()

                    new2, changed2 = s2.update(o2)
                    if changed2 and new2 and s2.can_play():
                        key = f"S2:{new2}"
                        if key in mapping:
                            wav = resolve_wav(repo_root, mapping[key])
                            if os.path.exists(wav):
                                log(f"PLAY {key} -> {os.path.basename(wav)}")
                                play_wav(player, wav)
                                s2.mark_played()

        except KeyboardInterrupt:
            log("Stopping (Ctrl+C)")
            return 0

    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
