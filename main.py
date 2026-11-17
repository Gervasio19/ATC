"""ATC Simulator desktop entry point."""

import sys


def main() -> int:
    if "--self-test" in sys.argv:
        from atc.selftest import run

        index = sys.argv.index("--self-test")
        target = sys.argv[index + 1] if index + 1 < len(sys.argv) else "atc-self-test.json"
        return run(target)

    from PySide6.QtWidgets import QApplication

    from atc.ui import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("ATC Simulator")
    app.setOrganizationName("ATC Simulator")
    window = MainWindow()
    if window.settings["window"]["maximized"]:
        window.showMaximized()
    else:
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
