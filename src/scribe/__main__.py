import sys

from scribe.server.run import serve


def main() -> int:
    return serve()


if __name__ == "__main__":
    sys.exit(main())
