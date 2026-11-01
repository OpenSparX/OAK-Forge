"""Absolute-script entry point, so detached runners need no ambient PYTHONPATH."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from oak_forge.runtime.cli import main

if __name__ == "__main__":
    main()
