"""Support python -m call_my_agent and existing callers of main()."""

from .cli import cli, main

__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(cli())
