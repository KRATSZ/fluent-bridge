"""Run from the same interactive Windows session as the running FluentControl."""
import argparse
from pathlib import Path

from fluent_bridge.resident import host, read


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", type=Path,
                        help="Optional reviewed dry-run directory; when given, only this preview is accepted")
    parser.add_argument("--mode", choices=("auto", "sim", "real"), default="auto",
                        help="Expected instrument mode; auto binds the detected mode at startup")
    parser.add_argument("--no-auto-tips", action="store_false", dest="auto_answer_tips", default=True,
                        help="Disable automatic Yes for the exact VX_APPFR_011_003 stored-tips prompt")
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--failed-session-event", type=int,
                        help="Reviewed Windows application crash record for a different, failed method")
    policy.add_argument("--wait-for-manual-discard", nargs=2, metavar=("PREVIOUS_METHOD", "BEFORE_JSON"),
                        help="One simulation only. Requires explicit operator authorization and a new native "
                             "Discard Previous receipt. Never selects a button.")
    args = parser.parse_args()
    try:
        manual = args.wait_for_manual_discard
        host(args.preview, mode=args.mode, auto_answer_tips=args.auto_answer_tips,
             failed_session_event=args.failed_session_event,
             manual_previous={"method": manual[0], "before": read(Path(manual[1]))} if manual else None)
    except KeyboardInterrupt:
        pass
