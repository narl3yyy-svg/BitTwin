import sys


def _run() -> int:
    from bittwin.cli import main as cli_main, wants_cli
    if wants_cli(sys.argv[1:]):
        return cli_main(sys.argv[1:])
    from bittwin.gui.app import main
    return main()


if __name__ == "__main__":
    sys.exit(_run())
