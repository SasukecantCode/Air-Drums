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
    r"S(?P<sid>[12])(?P<cal>C)?\s*->\s*X:\s*(?P<x>-?\d+)\s*Y:\s*(?P<y>-?\d+)\s*Z:\s*(?P<z>-?\d+)",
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


def _is_center(label: Optional[str]) -> bool:
    return label is None or label == "CENTER"


def _mag3(x: int, y: int, z: int) -> int:
    return max(abs(x), abs(y), abs(z))


def _select_mapped_wav(
    mapping: Dict[str, str],
    *,
    sensor_id: str,
    zone: str,
    strike_number: int,
) -> Optional[str]:
    """Pick a WAV reference from mapping.

    New sequential keys:
    - S1:any (or S1:*) => always
    - S2:1 / S2:2 / S2:3 => strike sequence

    Back-compat (older orientation keys):
    - S<id>:<zone> (e.g. S1:+Z)
    """
    # Sensor-agnostic fallback
    any_key = f"S{sensor_id}:any"
    star_key = f"S{sensor_id}:*"

    if sensor_id == "2":
        seq_key = f"S2:{strike_number}"
        if seq_key in mapping:
            return mapping[seq_key]

    if any_key in mapping:
        return mapping[any_key]
    if star_key in mapping:
        return mapping[star_key]

    zone_key = f"S{sensor_id}:{zone}"
    if zone_key in mapping:
        return mapping[zone_key]

    # Last resort: any key for this sensor (stable deterministic order)
    prefix = f"S{sensor_id}:"
    for k in sorted(mapping.keys()):
        if k.startswith(prefix):
            return mapping[k]
    return None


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


def zone_label_z_only(cx: int, cy: int, cz: int, axis_thresh: int) -> str:
    """Trigger using only Z axis (best when playing upright)."""
    if abs(cz) < axis_thresh:
        return "CENTER"
    return "+Z" if cz >= 0 else "-Z"


def load_map(map_path: str) -> Dict[str, str]:
    with open(map_path, "r", encoding="utf-8") as f:
        mapping = json.load(f)
    if not isinstance(mapping, dict):
        raise ValueError("sound map must be a JSON object")
    return {str(k): str(v) for k, v in mapping.items()}


def load_profile(profile_path: str) -> Optional[dict]:
    if not os.path.exists(profile_path):
        return None
    try:
        with open(profile_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_profile(profile_path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(profile_path) or ".", exist_ok=True)
    with open(profile_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")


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

    def stable_label(self) -> Optional[str]:
        return self._stable


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Play WAVs on ADXL345 strike events (reads Arduino serial output). "
            "A strike is detected when a sensor transitions from CENTER to any non-CENTER zone."
        )
    )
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
    parser.add_argument(
        "--no-play",
        action="store_true",
        help="Do not play audio (useful as a calibrated serial monitor).",
    )
    parser.add_argument("--stable-count", type=int, default=1, help="Samples needed to accept an orientation")
    parser.add_argument("--cooldown-ms", type=int, default=250, help="Minimum time between plays per sensor")
    parser.add_argument(
        "--hit-threshold",
        type=int,
        default=0,
        help=(
            "Minimum max(|x|,|y|,|z|) (after calibration) required to trigger a sound on an orientation change; "
            "0 = use --threshold"
        ),
    )
    parser.add_argument(
        "--rearm-threshold",
        type=int,
        default=0,
        help=(
            "Max max(|x|,|y|,|z|) (after calibration) needed to re-arm after a trigger; "
            "0 = half of hit threshold"
        ),
    )
    parser.add_argument(
        "--guide",
        action="store_true",
        help=(
            "Interactive mode: prompts you to hold/swing the sticks and prints which orientation labels are observed. "
            "No audio is played."
        ),
    )
    parser.add_argument(
        "--swing-calibrate",
        action="store_true",
        help=(
            "Run the same swing orientation calibration (neutral/up/down) at startup, then continue into sound mode. "
            "This is meant to be used with down-swing-only triggering."
        ),
    )
    parser.add_argument(
        "--profile-file",
        default="orientation_profile.json",
        help=(
            "Path to orientation profile JSON (repo-relative by default). Used to trigger sounds only on learned down-swing."
        ),
    )
    parser.add_argument(
        "--ignore-profile",
        action="store_true",
        help="Ignore any existing orientation profile and trigger on any non-CENTER orientation change.",
    )
    parser.add_argument(
        "--no-write-profile",
        action="store_true",
        help="In --guide mode, do not write the learned profile file.",
    )
    parser.add_argument(
        "--guide-step-seconds",
        type=float,
        default=3.0,
        help="Seconds to sample each guided movement step (only with --guide)",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=0,
        help="Min |axis| (after calibration offset) to consider a zone; 0 = auto from calibration",
    )
    parser.add_argument(
        "--mode",
        choices=["drift", "plane", "z"],
        default="drift",
        help="Classification mode: drift=dominant-axis deviation from origin, plane=XY-plane vs ±Z, z=Z-only",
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
    player = None if args.no_play else pick_player(args.player)

    profile_path = args.profile_file
    if not os.path.isabs(profile_path):
        profile_path = os.path.join(repo_root, profile_path)
    # If we're doing a swing calibration now, ignore any previous profile and overwrite.
    profile = None if (args.ignore_profile or args.swing_calibrate or args.guide) else load_profile(profile_path)
    down_s1 = None
    down_s2 = None
    if profile:
        down_s1 = (profile.get("S1", {}) or {}).get("down")
        down_s2 = (profile.get("S2", {}) or {}).get("down")
        if down_s1 or down_s2:
            log(f"Loaded orientation profile: {os.path.relpath(profile_path, repo_root)}")
            if down_s1:
                log(f"  S1 down={down_s1}")
            if down_s2:
                log(f"  S2 down={down_s2}")
        else:
            profile = None

    s1 = DebouncedOrientation(stable_count=args.stable_count, cooldown_ms=args.cooldown_ms)
    s2 = DebouncedOrientation(stable_count=args.stable_count, cooldown_ms=args.cooldown_ms)

    s1_strikes = 0
    s2_strikes = 0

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

    hit_thresh = args.hit_threshold
    if hit_thresh <= 0:
        hit_thresh = axis_thresh

    rearm_thresh = args.rearm_threshold
    if rearm_thresh <= 0:
        rearm_thresh = max(1, hit_thresh // 2)

    z_plane = args.z_plane
    if z_plane <= 0:
        z_plane = recommended_z_plane if recommended_z_plane is not None else axis_thresh

    z_vert = args.z_vert
    if z_vert <= 0:
        z_vert = recommended_z_vert if recommended_z_vert is not None else max(axis_thresh * 2, axis_thresh + 80)

    log(
        f"Using mode={args.mode} axis_thresh={axis_thresh} hit_thresh={hit_thresh} rearm_thresh={rearm_thresh} "
        f"z_plane={z_plane} z_vert={z_vert}"
    )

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
        last_s1_cal: bool = False
        last_s2_cal: bool = False
        try:
            # Trigger gating to improve playability (reduces jitter-trigger spam)
            s1_armed = True
            s2_armed = True

            # Guided orientation learning (optional)
            guide_steps = [
                "Hold sticks straight/neutral (still)",
                "Swing UP and hold briefly",
                "Swing DOWN and hold briefly",
            ]
            guide_active = bool(args.guide or args.swing_calibrate)
            guide_only = bool(args.guide) and not bool(args.swing_calibrate)
            guide_idx = 0
            guide_end_ts = 0.0
            guide_counts_1: Dict[str, int] = {}
            guide_counts_2: Dict[str, int] = {}

            def guide_reset_window() -> None:
                nonlocal guide_counts_1, guide_counts_2
                guide_counts_1 = {}
                guide_counts_2 = {}

            def guide_add(counts: Dict[str, int], label: str) -> None:
                counts[label] = counts.get(label, 0) + 1

            def guide_summarize(name: str, counts: Dict[str, int]) -> str:
                if not counts:
                    return f"{name}: (no samples)"
                best_label = max(counts.items(), key=lambda kv: kv[1])[0]
                total = sum(counts.values())
                top = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:4]
                top_s = ", ".join([f"{k}:{v}" for k, v in top])
                return f"{name}: dominant={best_label} ({counts[best_label]}/{total}) [{top_s}]"

            def guide_best_non_center(counts: Dict[str, int]) -> Optional[str]:
                # Return the most frequent non-CENTER label, or None.
                for label, _n in sorted(counts.items(), key=lambda kv: kv[1], reverse=True):
                    if label != "CENTER":
                        return label
                return None

            guide_results: Dict[str, Dict[str, Optional[str]]] = {"S1": {}, "S2": {}}

            if guide_active:
                if guide_only:
                    log("GUIDE MODE: follow prompts; sampling orientations (no audio). Press Ctrl+C to exit.")
                else:
                    log("SWING CALIBRATION: follow prompts; then sound mode starts (down-swing only). Press Ctrl+C to exit.")
                log(f"Step 1/{len(guide_steps)}: {guide_steps[0]} ({args.guide_step_seconds:.1f}s)")
                guide_reset_window()
                guide_end_ts = time.time() + max(0.5, args.guide_step_seconds)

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
                        is_cal = m.group("cal") is not None
                        x = int(m.group("x"))
                        y = int(m.group("y"))
                        z = int(m.group("z"))
                        if sid == "1":
                            last_s1 = (x, y, z)
                            last_s1_cal = is_cal
                            if not calibrated and time.time() <= cal_end:
                                cal_count_1 += 1
                                cal_sum_1[0] += x
                                cal_sum_1[1] += y
                                cal_sum_1[2] += z
                        else:
                            last_s2 = (x, y, z)
                            last_s2_cal = is_cal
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

                    # If Arduino is already printing calibrated values (S1C/S2C),
                    # do NOT subtract host-side offsets again.
                    if last_s1_cal:
                        cx1, cy1, cz1 = x1, y1, z1
                    else:
                        cx1 = int(round(x1 - off1[0]))
                        cy1 = int(round(y1 - off1[1]))
                        cz1 = int(round(z1 - off1[2]))

                    if last_s2_cal:
                        cx2, cy2, cz2 = x2, y2, z2
                    else:
                        cx2 = int(round(x2 - off2[0]))
                        cy2 = int(round(y2 - off2[1]))
                        cz2 = int(round(z2 - off2[2]))

                    if args.mode == "plane":
                        o1 = zone_label_plane(cx1, cy1, cz1, axis_thresh=axis_thresh, z_plane=z_plane, z_vert=z_vert)
                        o2 = zone_label_plane(cx2, cy2, cz2, axis_thresh=axis_thresh, z_plane=z_plane, z_vert=z_vert)
                    elif args.mode == "z":
                        o1 = zone_label_z_only(cx1, cy1, cz1, axis_thresh=axis_thresh)
                        o2 = zone_label_z_only(cx2, cy2, cz2, axis_thresh=axis_thresh)
                    else:
                        o1 = zone_label_drift(cx1, cy1, cz1, axis_thresh=axis_thresh)
                        o2 = zone_label_drift(cx2, cy2, cz2, axis_thresh=axis_thresh)

                    m1 = _mag3(cx1, cy1, cz1)
                    m2 = _mag3(cx2, cy2, cz2)

                    # Rearm once movement settles back down.
                    if (not s1_armed) and (m1 <= rearm_thresh or _is_center(o1)):
                        s1_armed = True
                    if (not s2_armed) and (m2 <= rearm_thresh or _is_center(o2)):
                        s2_armed = True

                    if args.do_print:
                        log(
                            f"S1{'C' if last_s1_cal else ''} raw({x1:>6},{y1:>6},{z1:>6}) cal({cx1:>6},{cy1:>6},{cz1:>6}) -> {o1} | "
                            f"S2{'C' if last_s2_cal else ''} raw({x2:>6},{y2:>6},{z2:>6}) cal({cx2:>6},{cy2:>6},{cz2:>6}) -> {o2}"
                        )

                    if guide_active:
                        # Sample current labels during this guide window.
                        guide_add(guide_counts_1, o1)
                        guide_add(guide_counts_2, o2)
                        if time.time() >= guide_end_ts:
                            log(f"Guide result for: {guide_steps[guide_idx]}")
                            log("  " + guide_summarize("S1", guide_counts_1))
                            log("  " + guide_summarize("S2", guide_counts_2))

                            # Store dominant label per step.
                            step_key = "neutral" if guide_idx == 0 else ("up" if guide_idx == 1 else "down")
                            guide_results["S1"][step_key] = guide_best_non_center(guide_counts_1)
                            guide_results["S2"][step_key] = guide_best_non_center(guide_counts_2)

                            guide_idx += 1
                            if guide_idx >= len(guide_steps):
                                if not args.no_write_profile:
                                    save_profile(
                                        profile_path,
                                        {
                                            "S1": guide_results.get("S1", {}),
                                            "S2": guide_results.get("S2", {}),
                                            "meta": {
                                                "mode": args.mode,
                                                "axis_thresh": axis_thresh,
                                                "hit_thresh": hit_thresh,
                                                "rearm_thresh": rearm_thresh,
                                                "timestamp": int(time.time()),
                                            },
                                        },
                                    )
                                    log(f"Wrote profile: {os.path.relpath(profile_path, repo_root)}")
                                    if guide_only:
                                        log("Now run sound mode; it will only trigger on the learned DOWN label.")

                                # Apply learned down labels immediately.
                                down_s1 = (guide_results.get("S1", {}) or {}).get("down")
                                down_s2 = (guide_results.get("S2", {}) or {}).get("down")
                                if down_s1 or down_s2:
                                    log("Learned DOWN labels:")
                                    if down_s1:
                                        log(f"  S1 down={down_s1}")
                                    if down_s2:
                                        log(f"  S2 down={down_s2}")

                                if guide_only:
                                    log("GUIDE DONE. Re-run with --print for live values if needed.")
                                    return 0

                                log("Swing calibration done. Starting sound mode now...")
                                guide_active = False
                                # Rearm both sensors after calibration.
                                s1_armed = True
                                s2_armed = True
                                continue
                            log(f"Step {guide_idx + 1}/{len(guide_steps)}: {guide_steps[guide_idx]} ({args.guide_step_seconds:.1f}s)")
                            guide_reset_window()
                            guide_end_ts = time.time() + max(0.5, args.guide_step_seconds)
                        continue

                    prev1 = s1.stable_label()
                    new1, changed1 = s1.update(o1)
                    # Play on any stable orientation change (ignore CENTER)
                    if (
                        changed1
                        and new1 is not None
                        and not _is_center(new1)
                        and prev1 != new1
                        and m1 >= hit_thresh
                        and s1_armed
                    ):
                        if down_s1 and new1 != down_s1:
                            continue
                        s1_strikes += 1
                        if (not args.no_play) and s1.can_play():
                            wav_ref = _select_mapped_wav(mapping, sensor_id="1", zone=new1, strike_number=1)
                            if wav_ref is not None:
                                wav = resolve_wav(repo_root, wav_ref)
                                if os.path.exists(wav):
                                    log(f"TRIGGER S1 #{s1_strikes} ({new1}, mag={m1}) -> {os.path.basename(wav)}")
                                    play_wav(player, wav)
                                    s1.mark_played()
                                    s1_armed = False

                    prev2 = s2.stable_label()
                    new2, changed2 = s2.update(o2)
                    # Play on any stable orientation change (ignore CENTER) and advance sequence.
                    if (
                        changed2
                        and new2 is not None
                        and not _is_center(new2)
                        and prev2 != new2
                        and m2 >= hit_thresh
                        and s2_armed
                    ):
                        if down_s2 and new2 != down_s2:
                            continue
                        s2_strikes += 1
                        seq = ((s2_strikes - 1) % 3) + 1
                        if (not args.no_play) and s2.can_play():
                            wav_ref = _select_mapped_wav(mapping, sensor_id="2", zone=new2, strike_number=seq)
                            if wav_ref is not None:
                                wav = resolve_wav(repo_root, wav_ref)
                                if os.path.exists(wav):
                                    log(
                                        f"TRIGGER S2 #{s2_strikes} ({new2}, mag={m2}) (seq {seq}/3) -> {os.path.basename(wav)}"
                                    )
                                    play_wav(player, wav)
                                    s2.mark_played()
                                    s2_armed = False

        except KeyboardInterrupt:
            log("Stopping (Ctrl+C)")
            return 0

    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
