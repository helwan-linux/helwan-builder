# -*- coding: utf-8 -*-
"""Double-click / `python run_gui.py` to open the Hel-Builder window (needs PyQt5: pip install PyQt5)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hel_builder.gui.app import main   # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
