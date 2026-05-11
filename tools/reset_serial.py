#!/usr/bin/env python3
import argparse
import fcntl
import os
import struct
import termios
import time


def _get_modem_bits(fd: int) -> int:
    buf = struct.pack("I", 0)
    res = fcntl.ioctl(fd, termios.TIOCMGET, buf)
    return struct.unpack("I", res)[0]


def _set_modem_bits(fd: int, bits: int) -> None:
    fcntl.ioctl(fd, termios.TIOCMSET, struct.pack("I", bits))


def pulse_dtr(port: str, low_ms: int = 100) -> None:
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        bits = _get_modem_bits(fd)
        bits_low = bits & ~termios.TIOCM_DTR
        _set_modem_bits(fd, bits_low)
        time.sleep(max(0.0, low_ms / 1000.0))
        bits_high = bits_low | termios.TIOCM_DTR
        _set_modem_bits(fd, bits_high)
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset Arduino by pulsing DTR on a serial port")
    parser.add_argument("--port", required=True, help="Serial port device, e.g. /dev/ttyUSB0")
    parser.add_argument("--low-ms", type=int, default=100, help="Time to hold DTR low (ms)")
    args = parser.parse_args()

    pulse_dtr(args.port, args.low_ms)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
