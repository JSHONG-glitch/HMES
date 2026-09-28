"""PyInstaller 용 진입점: 인자가 없으면 GUI, 있으면 CLI."""
import sys

if len(sys.argv) > 1:
    from pvf.cli import main
else:
    from pvf.gui import main

raise SystemExit(main())
