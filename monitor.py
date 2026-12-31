#!/usr/bin/env python3
"""Monitor internet reachability and log outage start and recovery times."""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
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
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_RECOVERY_THRESHOLD = 1
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_LOG_BACKUPS = 5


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

    def __init__(
        self,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        recovery_threshold: int = DEFAULT_RECOVERY_THRESHOLD,
        outage_started: datetime | None = None,
    ) -> None:
        """Initialize without a previous availability observation."""
        if failure_threshold < 1 or recovery_threshold < 1:
            raise ValueError("thresholds must be greater than zero")
        self._failure_threshold = failure_threshold
        self._recovery_threshold = recovery_threshold
        self._consecutive_failures = 0
        self._consecutive_recoveries = 0
        self._pending_outage_started: datetime | None = None
        self._is_available = False if outage_started is not None else None
        self._outage_started = outage_started

    def observe(self, is_available: bool, at: datetime) -> str | None:
        """Return an event message when availability changes."""
        if not is_available:
            self._consecutive_recoveries = 0
            self._consecutive_failures += 1
            if self._pending_outage_started is None:
                self._pending_outage_started = at

            if (
                self._is_available is not False
                and self._consecutive_failures >= self._failure_threshold
            ):
                self._is_available = False
                self._outage_started = self._pending_outage_started
                self._pending_outage_started = None
                return (
                    f"OUTAGE STARTED at "
                    f"{self._outage_started.isoformat(timespec='seconds')}"
                )
            return None

        self._consecutive_failures = 0
        self._pending_outage_started = None
        if self._is_available is None:
            self._is_available = True
            return None

        if self._is_available is True:
            self._consecutive_recoveries = 0
            return None

        self._consecutive_recoveries += 1
        if self._consecutive_recoveries >= self._recovery_threshold:
            self._is_available = True
            duration = int((at - self._outage_started).total_seconds())
            started = self._outage_started.isoformat(timespec="seconds")
            self._outage_started = None
            self._consecutive_recoveries = 0
            return (
                f"CONNECTION RESTORED at {at.isoformat(timespec='seconds')}; "
                f"outage_started={started}; duration={format_duration(duration)}"
            )
        return None

    @property
    def outage_started(self) -> datetime | None:
        """Return the start timestamp of the active outage, if any."""
        return self._outage_started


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


def positive_int(value: str) -> int:
    """Parse a positive integer for CLI thresholds and log settings."""
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer greater than zero") from exc
    if number <= 0:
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
        "--failure-threshold",
        type=positive_int,
        default=DEFAULT_FAILURE_THRESHOLD,
        help=(
            "consecutive failed checks before outage "
            f"(default: {DEFAULT_FAILURE_THRESHOLD})"
        ),
    )
    parser.add_argument(
        "--recovery-threshold",
        type=positive_int,
        default=DEFAULT_RECOVERY_THRESHOLD,
        help=(
            "consecutive successful checks before recovery "
            f"(default: {DEFAULT_RECOVERY_THRESHOLD})"
        ),
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("network-monitor.log"),
        help="log file path (default: ./network-monitor.log)",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        help="persist active outage state (default: LOG_FILE.log.state.json)",
    )
    parser.add_argument(
        "--log-max-bytes",
        type=positive_int,
        default=DEFAULT_LOG_MAX_BYTES,
        help=f"rotate log after this many bytes (default: {DEFAULT_LOG_MAX_BYTES})",
    )
    parser.add_argument(
        "--log-backups",
        type=positive_int,
        default=DEFAULT_LOG_BACKUPS,
        help=f"number of rotated log backups to keep (default: {DEFAULT_LOG_BACKUPS})",
    )
    return parser


def configure_logging(
    log_file: Path, max_bytes: int, backup_count: int
) -> None:
    """Configure append-only file logging and console output."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, console_handler])


def load_outage_state(state_file: Path) -> datetime | None:
    """Load an active outage timestamp from disk."""
    logger = logging.getLogger("network_monitor")
    if not state_file.exists():
        return None
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        outage_started = datetime.fromisoformat(state["outage_started"])
        if outage_started.tzinfo is None:
            raise ValueError("outage_started must include timezone information")
        logger.warning(
            "active outage state loaded from restart; outage_started=%s",
            outage_started.isoformat(timespec="seconds"),
        )
        return outage_started
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        logger.warning("could not load outage state %s: %s", state_file, exc)
        return None


def save_outage_state(state_file: Path, outage_started: datetime | None) -> None:
    """Persist the active outage timestamp atomically."""
    if outage_started is None:
        return
    logger = logging.getLogger("network_monitor")
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary_file = state_file.with_name(f".{state_file.name}.tmp")
        temporary_file.write_text(
            json.dumps(
                {"outage_started": outage_started.isoformat(timespec="seconds")},
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary_file.replace(state_file)
    except OSError as exc:
        logger.warning("could not save outage state %s: %s", state_file, exc)


def clear_outage_state(state_file: Path) -> None:
    """Remove the persisted active outage state."""
    logger = logging.getLogger("network_monitor")
    try:
        state_file.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("could not clear outage state %s: %s", state_file, exc)


def run_monitor(
    targets: list[tuple[str, int]],
    interval: float,
    timeout: float,
    gateway: str | None,
    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
    recovery_threshold: int = DEFAULT_RECOVERY_THRESHOLD,
    state_file: Path | None = None,
) -> None:
    """Run periodic gateway and internet checks until interrupted."""
    logger = logging.getLogger("network_monitor")
    outage_started = load_outage_state(state_file) if state_file else None
    tracker = OutageTracker(
        failure_threshold=failure_threshold,
        recovery_threshold=recovery_threshold,
        outage_started=outage_started,
    )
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
                    if state_file:
                        save_outage_state(state_file, tracker.outage_started)
                else:
                    logger.info(event)
                    if state_file:
                        clear_outage_state(state_file)

            remaining = interval - (time.monotonic() - cycle_started)
            if remaining > 0:
                time.sleep(remaining)
    except KeyboardInterrupt:
        logger.info("monitor stopped by user")


def main(argv: list[str] | None = None) -> None:
    """Parse command-line arguments and start the monitor."""
    args = make_parser().parse_args(argv)
    configure_logging(args.log_file, args.log_max_bytes, args.log_backups)
    targets = args.target if args.target else list(DEFAULT_TARGETS)
    state_file = args.state_file
    if state_file is None:
        state_file = Path(f"{args.log_file}.state.json")
    gateway = args.gateway
    if gateway is None:
        try:
            gateway = detect_default_gateway()
        except (OSError, subprocess.SubprocessError) as exc:
            logging.getLogger("network_monitor").warning(
                "could not detect default gateway: %s", exc
            )
    run_monitor(
        targets,
        args.interval,
        args.timeout,
        gateway,
        args.failure_threshold,
        args.recovery_threshold,
        state_file,
    )


if __name__ == "__main__":
    main()
