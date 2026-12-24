"""Entry point: starts the MCP server, or hands over to a command."""

import argparse
from collections.abc import Sequence

from trains_mcp import __version__, server


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command is None:
        server.main()
        return 0

    # Imported here so that a normal server start doesn't load it.
    from trains_mcp import commands

    return commands.run()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trains-mcp",
        description="MCP server for Belgian trains, on top of the iRail API. "
        "Without a command, it starts the server over stdio.",
    )
    parser.add_argument("--version", action="version", version=f"trains-mcp {__version__}")
    commands = parser.add_subparsers(dest="command", title="commands")
    commands.add_parser("check", help="test every kind of iRail data with live requests")
    return parser
