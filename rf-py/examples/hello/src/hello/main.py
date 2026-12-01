from __future__ import annotations

import argparse
import os
import sys


def main() -> None:
    parser = argparse.ArgumentParser(prog="hello", description="Say hello.")
    parser.add_argument("--name", default="world")
    args = parser.parse_args()

    greeting = f"hello {args.name}"
    if os.environ.get("GREETING_STYLE") == "shout":
        greeting = greeting.upper() + "!"
    print(greeting)
    # Show what the process actually runs with.
    print(f"python {sys.version.split()[0]} | cwd {os.getcwd()} | GREETING_STYLE={os.environ.get('GREETING_STYLE')}")


if __name__ == "__main__":
    main()
