#!/usr/bin/env python3
"""Monitor internet reachability and log outage start and recovery times."""

from __future__ import annotations

import argparse
import ipaddress
import logging
import math
import os
import platform
import shutil
import socket
import struct
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 443))
DEFAULT_INTERVAL = 30.0
DEFAULT_TIMEOUT = 5.0


@dataclass(frozen=True)
class TargetResult:
    """Represent the result of one internet endpoint check."""

    host: str
    port: int
    reachable: bool
    error: str | None = None


class OutageTracker:
    """Track availability transitions and the duration of outages."""

    # This state machine intentionally exposes one operation: observing status.
    # pylint: disable=too-few-public-methods

    def __init__(self) -> None:
        """Initialize without a previous availability observation."""
        self._is_available: bool | None = None
        self._outage_started: datetime | None = None

    def observe(self, is_available: bool, at: datetime) -> str | None:
        """Return an event message when availability changes."""
        if self._is_available == is_available:
            return None

        previous_status = self._is_available
        self._is_available = is_available

        if not is_available:
            self._outage_started = at
            return f"OUTAGE STARTED at {at.isoformat(timespec='seconds')}"

        if previous_status is False and self._outage_started is not None:
            duration = int((at - self._outage_started).total_seconds())
            started = self._outage_started.isoformat(timespec="seconds")
            self._outage_started = None
            return (
                f"CONNECTION RESTORED at {at.isoformat(timespec='seconds')}; "
                f"outage_started={started}; duration={format_duration(duration)}"
            )

        return None


def format_duration(total_seconds: int) -> str:
    """Format a number of seconds as HH:MM:SS."""
    hours, remainder = divmod(max(total_seconds, 0), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def parse_target(value: str) -> tuple[str, int]:
    """Parse and validate a HOST:PORT endpoint."""
    try:
        host, port_text = value.rsplit(":", 1)
        port = int(port_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "target must use HOST:PORT format, for example 1.1.1.1:443"
        ) from exc

    if not host or not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("target host and port must be valid")
    return host, port


def check_target(host: str, port: int, timeout: float) -> TargetResult:
    """Check whether a TCP connection to one endpoint can be established."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return TargetResult(host, port, True)
    except OSError as exc:
        return TargetResult(host, port, False, str(exc))


def describe_results(results: list[TargetResult]) -> str:
    """Build a readable summary of all endpoint check results."""
    reachable = sum(result.reachable for result in results)
    details = []
    for result in results:
        status = "ok" if result.reachable else f"failed: {result.error}"
        details.append(f"{result.host}:{result.port}={status}")
    return (
        f"internet={'up' if reachable else 'down'} "
        f"reachable={reachable}/{len(results)} details=[{'; '.join(details)}]"
    )


def positive_float(value: str) -> float:
    """Parse a finite positive number for CLI time settings."""
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number greater than zero") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def parse_windows_gateway(output: str) -> str | None:
    """Select the IPv4 default gateway with the lowest route metric."""
    routes: list[tuple[int, str]] = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[:2] != ["0.0.0.0", "0.0.0.0"]:
            continue
        try:
            gateway = str(ipaddress.IPv4Address(fields[2]))
            metric = int(fields[4])
        except ValueError:
            continue
        routes.append((metric, gateway))
    return min(routes)[1] if routes else None


def detect_default_gateway() -> str | None:
    """Detect the default IPv4 gateway on Windows or Linux."""
    system_name = platform.system()
    if system_name == "Windows":
        result = subprocess.run(
            ["route.exe", "print", "-4"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return parse_windows_gateway(result.stdout) if result.returncode == 0 else None

    if system_name == "Linux":
        with Path("/proc/net/route").open(encoding="ascii") as route_file:
            next(route_file, None)
            for line in route_file:
                fields = line.split()
                if len(fields) < 4 or fields[1] != "00000000":
                    continue
                try:
                    flags = int(fields[3], 16)
                    gateway_value = int(fields[2], 16)
                except ValueError:
                    continue
                if flags & 0x2 and gateway_value:
                    return socket.inet_ntoa(struct.pack("<L", gateway_value))
    return None


def check_gateway(host: str, timeout: float) -> bool:
    """Ping the local gateway, returning whether it responds."""
    ping_executable = shutil.which("ping.exe" if os.name == "nt" else "ping")
    if ping_executable is None:
        raise FileNotFoundError("ping command was not found")

    system_name = platform.system()
    if system_name == "Windows":
        command = [
            ping_executable,
            "-n",
            "1",
            "-w",
            str(max(1, math.ceil(timeout * 1000))),
            host,
        ]
    elif system_name == "Linux":
        command = [
            ping_executable,
            "-c",
            "1",
            "-W",
            str(max(1, math.ceil(timeout))),
            host,
        ]
    else:
        raise OSError(f"gateway ping is not supported on {system_name}")

    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout + 2,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def make_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Periodically check internet reachability and log outages."
    )
    parser.add_argument(
        "--interval",
        type=positive_float,
        default=DEFAULT_INTERVAL,
        help=f"seconds between checks (default: {DEFAULT_INTERVAL:g})",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=DEFAULT_TIMEOUT,
        help=f"timeout per target in seconds (default: {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--target",
        action="append",
        type=parse_target,
        metavar="HOST:PORT",
        help=(
            "TCP endpoint to check; may be repeated. If omitted, checks "
            "1.1.1.1:443 and 8.8.8.8:443"
        ),
    )
    parser.add_argument(
        "--gateway",
        help="default gateway IPv4 address to ping (detected automatically if omitted)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("network-monitor.log"),
        help="log file path (default: ./network-monitor.log)",
    )
    return parser


def configure_logging(log_file: Path) -> None:
    """Configure append-only file logging and console output."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, console_handler])


def run_monitor(
    targets: list[tuple[str, int]],
    interval: float,
    timeout: float,
    gateway: str | None,
) -> None:
    """Run periodic gateway and internet checks until interrupted."""
    logger = logging.getLogger("network_monitor")
    tracker = OutageTracker()
    logger.info(
        "monitor started interval=%.1fs timeout=%.1fs targets=%s",
        interval,
        timeout,
        ", ".join(f"{host}:{port}" for host, port in targets),
    )
    if gateway:
        logger.info("gateway check enabled gateway=%s", gateway)
    else:
        logger.info("gateway check unavailable; only internet endpoints will be checked")

    try:
        while True:
            cycle_started = time.monotonic()
            if gateway:
                try:
                    gateway_up = check_gateway(gateway, timeout)
                    logger.info(
                        "gateway=%s address=%s",
                        "up" if gateway_up else "down",
                        gateway,
                    )
                except OSError as exc:
                    logger.warning("gateway check disabled: %s", exc)
                    gateway = None

            results = [
                check_target(host, port, timeout) for host, port in targets
            ]
            available = any(result.reachable for result in results)
            logger.info(describe_results(results))

            event = tracker.observe(available, datetime.now().astimezone())
            if event:
                if not available:
                    logger.warning(event)
                else:
                    logger.info(event)

            remaining = interval - (time.monotonic() - cycle_started)
            if remaining > 0:
                time.sleep(remaining)
    except KeyboardInterrupt:
        logger.info("monitor stopped by user")


def main(argv: list[str] | None = None) -> None:
    """Parse command-line arguments and start the monitor."""
    args = make_parser().parse_args(argv)
    configure_logging(args.log_file)
    targets = args.target if args.target else list(DEFAULT_TARGETS)
    gateway = args.gateway
    if gateway is None:
        try:
            gateway = detect_default_gateway()
        except (OSError, subprocess.SubprocessError) as exc:
            logging.getLogger("network_monitor").warning(
                "could not detect default gateway: %s", exc
            )
    run_monitor(targets, args.interval, args.timeout, gateway)


if __name__ == "__main__":
    main()
