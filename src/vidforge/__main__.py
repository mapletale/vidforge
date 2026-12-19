"""Allows running the package as `python -m vidforge`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
