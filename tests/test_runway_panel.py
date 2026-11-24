"""Runway configuration panel (Qt offscreen): DEP and ARR lists, automatic/manual, reasons, closures."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ATC_SIMULATOR_HOME", tempfile.mkdtemp(prefix="atc-runway-panel-"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from atc.config import SessionConfig  # noqa: E402
from atc.session import PositionSession  # noqa: E402
from atc.ui.runway_panel import RunwayPanel  # noqa: E402

APP = QApplication.instance() or QApplication([])


class RunwayPanelTests(unittest.TestCase):
    def setUp(self):
        self.sim = PositionSession(SessionConfig(position="tower", airport="EGLL", seed=5))
        self.panel = RunwayPanel(self.sim)

    def test_lists_every_end_under_both_roles_with_status(self):
        for role in ("departure", "arrival"):
            self.assertEqual(set(self.panel.boxes[role]), set(self.sim.usable_ends))
            self.assertTrue(self.panel.automatic[role].isChecked())
            for end, box in self.panel.boxes[role].items():
                self.assertEqual(box.isChecked(), end in getattr(self.sim, f"{role}_runways"))
                self.assertFalse(box.isEnabled())                       # automatic: nothing to tick
                status = self.panel.status[role][end].text()
                self.assertTrue(status.startswith("Active" if box.isChecked() else "Inactive"))
        self.assertIn("DEP", self.panel.summary.text())

    def test_manual_apply_and_refusal(self):
        dep, arr = self.sim.departure_runways[0], self.sim.arrival_runways[0]
        self.panel.automatic["departure"].setChecked(False)
        self.panel.automatic["arrival"].setChecked(False)
        for role, end in (("departure", arr), ("arrival", dep)):
            for other, box in self.panel.boxes[role].items():
                box.setChecked(other == end)
        self.panel.apply()
        self.assertEqual((self.sim.departure_runways, self.sim.arrival_runways), ([arr], [dep]))
        self.assertEqual(self.sim.runway_mode("departure"), "manual")
        # Opposite directions on the two runways: refused, the panel says why, nothing changes.
        opposite = self.sim.opposite_end(dep)
        self.panel.boxes["arrival"][dep].setChecked(False)
        self.panel.boxes["arrival"][opposite].setChecked(True)
        self.panel.apply()
        self.assertIn("opposite directions", self.panel.message.text())
        self.assertEqual(self.sim.arrival_runways, [dep])

    def test_mixed_runway_is_shown_as_serving_both(self):
        end = self.sim.arrival_runways[0]
        self.sim.set_runway(end)
        self.panel.refresh()
        self.assertIn("DEP + ARR", self.panel.status["departure"][end].text())

    def test_close_and_reopen_buttons(self):
        runway = self.sim.runway_id(self.sim.arrival_runways[0])
        self.panel.close_buttons[runway].click()
        self.assertIn(runway, self.sim.closed_runways)
        self.assertEqual(self.panel.close_buttons[runway].text(), "Reopen")
        closed_ends = [end for end in self.sim.usable_ends if self.sim.runway_id(end) == runway]
        for end in closed_ends:
            self.assertEqual(self.panel.status["arrival"][end].text(), "Closed")
        self.panel.close_buttons[runway].click()
        self.assertNotIn(runway, self.sim.closed_runways)


if __name__ == "__main__":
    unittest.main()
