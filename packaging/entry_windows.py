"""Ponto de entrada do executável (PyInstaller): equivale a ``python -m softphone``."""
import sys

from softphone.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
