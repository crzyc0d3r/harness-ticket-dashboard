"""Command line entry points for offline demonstration and real UHP routing."""

import argparse
import json
import os
from pathlib import Path

from .uhp import Client, ProtocolError
from .workflow import run


def main():
    parser = argparse.ArgumentParser(description="Two-worker support ticket dashboard")
    parser.add_argument("mode", choices=["demo", "live"])
    parser.add_argument("--csv", type=Path, default=Path(__file__).resolve().parent.parent / "data" / "tickets.csv")
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts"))
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    try:
        if args.mode == "demo":
            result = run(args.csv, args.output_dir)
        else:
            names = ["HARNESSROUTER_BASE_URL", "HARNESSROUTER_API_KEY", "ANALYST_HARNESS_ID", "ANALYST_MODEL", "BUILDER_HARNESS_ID", "BUILDER_MODEL"]
            values = {name: os.environ.get(name, "") for name in names}
            missing = [name for name in names if not values[name]]
            if missing:
                raise ValueError("missing environment variables: " + ", ".join(missing))
            client = Client(values[names[0]], values[names[1]], args.timeout)
            result = run(args.csv, args.output_dir, client, (values[names[2]], values[names[3]]), (values[names[4]], values[names[5]]))
        print(json.dumps({"mode": result["mode"], "tickets_validated": True, "dashboard": str(args.output_dir / "dashboard.html")}, indent=2))
    except (ValueError, ProtocolError, OSError) as exc:
        parser.exit(1, "Error: " + str(exc) + "\n")


if __name__ == "__main__":
    main()
