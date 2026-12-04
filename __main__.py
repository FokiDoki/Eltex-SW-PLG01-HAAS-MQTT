"""Command-line entry point for the ELTEX device manager."""

from __future__ import annotations

import argparse
import logging
import signal

from . import __version__
from .config import ConfigError, load_config
from .server import Manager


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Manage supported ELTEX devices through MQTT"
    )
    parser.add_argument(
        "--config",
        default="/etc/eltex-device-manager/config.toml",
        help="path to the TOML configuration file",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="validate configuration and exit",
    )
    parser.add_argument("--version", action="version", version=__version__)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        config = load_config(args.config)
    except ConfigError as error:
        raise SystemExit(f"Configuration error: {error}") from error
    if args.check_config:
        print(f"Configuration is valid: {len(config.devices)} device(s)")
        return 0

    logging.basicConfig(
        level=getattr(logging, config.manager.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        manager = Manager(config)
    except OSError as error:
        raise SystemExit(f"Server error: {error}") from error

    def request_stop(_signum: int, _frame: object) -> None:
        manager.stop()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    manager.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
