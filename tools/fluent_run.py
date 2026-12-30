"""本机工作单预览与 API V2 仿真入口。"""
from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from fluent_bridge.cli import main  # noqa: E402

if __name__ == '__main__':
    raise SystemExit(main())
