"""ATC Simulator desktop prototype entry point."""

import sys

from PySide6.QtWidgets import QApplication

from atc.ui import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ATC Simulator")
    app.setOrganizationName("ATC Simulator")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
