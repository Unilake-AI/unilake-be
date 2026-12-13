from __future__ import annotations

import sys

sys.stdout.reconfigure(encoding="utf-8")

from .export import main  # noqa: E402
from .generate import build  # noqa: E402

main(build)
