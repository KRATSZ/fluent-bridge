"""Run from the same interactive Windows session as the already simulated FluentControl."""
import argparse
from pathlib import Path

from fluent_bridge.resident import host


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", type=Path, required=True, help="Reviewed dry-run directory")
    try:
        host(parser.parse_args().preview)
    except KeyboardInterrupt:
        pass
