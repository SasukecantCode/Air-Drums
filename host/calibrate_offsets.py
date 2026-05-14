#!/usr/bin/env python3
import argparse
import json
import os
import re
import termios
import time
from typing import Optional, Tuple


SENSOR_RE = re.compile(
    r"S(?P<sid>[12])(?P<cal>C)?\s*->\s*X:\s*(?P<x>-?\d+)\s*Y:\s*(?P<y>-?\d+)\s*Z:\s*(?P<z>-?\d+)",
    re.IGNORECASE,
)


def configure_serial(fd: int, baud: int) -> None:
    attrs = termios.tcgetattr(fd)

    attrs[0] = 0  # iflag
    attrs[1] = 0  # oflag

    # 8N1
    attrs[2] = attrs[2] | termios.CREAD | termios.CLOCAL
    attrs[2] = attrs[2] & ~termios.PARENB
    attrs[2] = attrs[2] & ~termios.CSTOPB
    attrs[2] = attrs[2] & ~termios.CSIZE
    attrs[2] = attrs[2] | termios.CS8

    attrs[3] = 0  # lflag

    # non-blocking-ish reads with short timeout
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

    attrs[4] = baud_map[baud]  # ispeed
    attrs[5] = baud_map[baud]  # ospeed
    termios.tcsetattr(fd, termios.TCSANOW, attrs)


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate ADXL345 offsets by averaging serial samples.")
    parser.add_argument("--port", default="/dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--seconds", type=float, default=3.0)
    parser.add_argument("--out", default="calibration.json")
    args = parser.parse_args()

    end_ts = time.time() + max(0.0, args.seconds)

    sums_1 = [0, 0, 0]
    sums2_1 = [0.0, 0.0, 0.0]
    n1 = 0
    sums_2 = [0, 0, 0]
    sums2_2 = [0.0, 0.0, 0.0]
    n2 = 0

    last_s1: Optional[Tuple[int, int, int]] = None
    last_s2: Optional[Tuple[int, int, int]] = None

    print(f"Calibrating for {args.seconds:.1f}s on {args.port} @ {args.baud}... keep sensors still")

    fd = os.open(args.port, os.O_RDWR | os.O_NOCTTY)
    try:
        configure_serial(fd, args.baud)
        text_buf = ""
        while time.time() < end_ts:
            chunk = os.read(fd, 256)
            if not chunk:
                continue

            text_buf += chunk.decode("utf-8", errors="ignore")
            # Keep buffer bounded while still allowing patterns that might span reads.
            if len(text_buf) > 2000:
                text_buf = text_buf[-2000:]

            for m in SENSOR_RE.finditer(text_buf):
                sid = m.group("sid")
                x = int(m.group("x"))
                y = int(m.group("y"))
                z = int(m.group("z"))
                if sid == "1":
                    last_s1 = (x, y, z)
                    sums_1[0] += x
                    sums_1[1] += y
                    sums_1[2] += z
                    sums2_1[0] += float(x) * float(x)
                    sums2_1[1] += float(y) * float(y)
                    sums2_1[2] += float(z) * float(z)
                    n1 += 1
                else:
                    last_s2 = (x, y, z)
                    sums_2[0] += x
                    sums_2[1] += y
                    sums_2[2] += z
                    sums2_2[0] += float(x) * float(x)
                    sums2_2[1] += float(y) * float(y)
                    sums2_2[2] += float(z) * float(z)
                    n2 += 1

            # Avoid re-counting old matches forever: keep only tail.
            if len(text_buf) > 400:
                text_buf = text_buf[-400:]

        off1 = [0.0, 0.0, 0.0]
        off2 = [0.0, 0.0, 0.0]
        std1 = [0.0, 0.0, 0.0]
        std2 = [0.0, 0.0, 0.0]
        if n1:
            off1 = [sums_1[i] / n1 for i in range(3)]
            for i in range(3):
                mean = off1[i]
                var = max(0.0, (sums2_1[i] / n1) - (mean * mean))
                std1[i] = var ** 0.5
        if n2:
            off2 = [sums_2[i] / n2 for i in range(3)]
            for i in range(3):
                mean = off2[i]
                var = max(0.0, (sums2_2[i] / n2) - (mean * mean))
                std2[i] = var ** 0.5

        # Auto thresholds.
        # If calibration was shaky (too few samples), fall back to sane defaults for ADXL345.
        min_samples = min(n1, n2) if (n1 and n2) else max(n1, n2)
        if min_samples < 30:
            recommended_threshold = 140
        else:
            max_std = max(std1 + std2) if (n1 or n2) else 0.0
            recommended_threshold = int(round(max(60.0, min(250.0, max_std * 4.0))))

        recommended_z_plane = recommended_threshold
        recommended_z_vert = max(recommended_threshold * 2, recommended_threshold + 80)

        out = {
            "created_at": time.time(),
            "port": args.port,
            "baud": args.baud,
            "seconds": args.seconds,
            "recommended_threshold": recommended_threshold,
            "recommended_z_plane": recommended_z_plane,
            "recommended_z_vert": recommended_z_vert,
            "S1": {"x": off1[0], "y": off1[1], "z": off1[2], "n": n1},
            "S2": {"x": off2[0], "y": off2[1], "z": off2[2], "n": n2},
            "noise_std": {
                "S1": {"x": std1[0], "y": std1[1], "z": std1[2]},
                "S2": {"x": std2[0], "y": std2[1], "z": std2[2]},
            },
        }

        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2)
            f.write("\n")

        print(
            "Calibration saved to "
            f"{args.out}: S1({off1[0]:.1f},{off1[1]:.1f},{off1[2]:.1f}) n={n1} "
            f"S2({off2[0]:.1f},{off2[1]:.1f},{off2[2]:.1f}) n={n2} "
            f"recommended THRESH={recommended_threshold} ZPLANE={recommended_z_plane} ZVERT={recommended_z_vert}"
        )

        if n1 == 0 or n2 == 0:
            print("Warning: got 0 samples for a sensor; check serial output format/connection.")

    finally:
        os.close(fd)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
