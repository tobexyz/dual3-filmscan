"""`filmscan-gui`: Qt (PySide6) if installed, otherwise the Tk fallback.

    filmscan-gui            # Qt when available, else Tk
    filmscan-gui --tk       # force Tk
    filmscan-gui --qt       # force Qt (error if PySide6 is missing)
"""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    want = "tk" if "--tk" in argv else "qt" if "--qt" in argv else None
    if want != "tk":
        try:
            from .gui_qt import main as qt_main
        except ImportError as exc:
            if want == "qt":
                print(f"error: PySide6 is not available ({exc}); "
                      "install it with: pip install 'dual3-filmscan[qt]'",
                      file=sys.stderr)
                return 2
        else:
            return qt_main(argv)
    try:
        from .gui_tk import main as tk_main
    except ImportError as exc:
        print(f"error: no GUI toolkit available ({exc}). Install PySide6 "
              "(pip install 'dual3-filmscan[qt]') or python3-tk.", file=sys.stderr)
        return 2
    return tk_main(argv)


if __name__ == "__main__":
    sys.exit(main())
