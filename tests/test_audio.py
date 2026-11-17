"""Audio director logic (priority, queueing, de-duplication), speech phrasing and tone generation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

from atc.audio import CATEGORIES, TONES, AudioDirector, NullBackend, speech_text, tone_samples, write_tone_files
from atc.settings import DEFAULTS
import copy


class BusyBackend(NullBackend):
    """Fake output device whose tone/speech channels stay busy until released by the test."""

    def __init__(self):
        super().__init__()
        self.tone_is_busy = False
        self.speech_is_busy = False

    def tone_busy(self):
        return self.tone_is_busy

    def speech_busy(self):
        return self.speech_is_busy

    def speak(self, text, callsign, volume):
        super().speak(text, callsign, volume)
        self.speech_is_busy = True          # a transmission occupies the frequency until it ends


def make():
    backend = BusyBackend()
    settings = copy.deepcopy(DEFAULTS["audio"])
    return AudioDirector(backend, settings), backend, settings


def event(category, callsign="HVN1", text="HVN1, message", speak=False):
    return {"category": category, "callsign": callsign, "text": text, "speak": speak}


class AudioDirectorTests(unittest.TestCase):
    def test_every_category_maps_to_a_generated_tone(self):
        for category, (tone, group, priority, _cooldown, _toggle) in CATEGORIES.items():
            self.assertIn(tone, TONES, category)
            self.assertIn(group, ("alerts", "radio", "interface"))
        distinct = {CATEGORIES[name][0] for name in ("initial_contact", "request", "handoff_request", "conflict",
                                                     "loss", "emergency", "readback_error")}
        self.assertEqual(len(distinct), 7, "key alert classes must sound different")

    def test_high_priority_alerts_play_before_routine_sounds(self):
        director, backend, _ = make()
        director.submit(event("readback"), 0.0)
        director.submit(event("request"), 0.0)
        director.submit(event("loss", text="Separation lost A/B"), 0.0)
        director.submit(event("conflict", text="Conflict A/C"), 0.0)
        for step in range(6):
            director.update(0.1 * step)
        self.assertEqual([name for name, _ in backend.tones], ["loss", "conflict", "request", "radio"])

    def test_tones_wait_for_the_channel_and_are_not_lost(self):
        director, backend, _ = make()
        backend.tone_is_busy = True
        director.submit(event("emergency", text="MAYDAY"), 0.0)
        director.submit(event("handoff_request"), 0.0)
        director.update(0.1)
        self.assertEqual(backend.tones, [])
        backend.tone_is_busy = False
        director.update(0.2)
        director.update(0.3)
        self.assertEqual([name for name, _ in backend.tones], ["emergency", "handoff"])

    def test_important_alerts_survive_a_flood_of_routine_events(self):
        director, backend, _ = make()
        backend.tone_is_busy = True
        director.submit(event("loss", text="Separation lost A/B"), 0.0)
        for index in range(60):
            director.submit(event("readback", callsign=f"AC{index}"), 0.0)
            director.submit(event("system", text=f"note {index}"), 0.0)
        self.assertLessEqual(len(director.tone_queue), 12)
        self.assertEqual(director.tone_queue[0][2], "loss")

    def test_identical_alerts_are_not_repeated_within_their_cooldown(self):
        director, backend, _ = make()
        director.submit(event("conflict", text="Conflict A/B"), 0.0)
        director.update(0.0)
        director.submit(event("conflict", text="Conflict A/B"), 2.0)
        director.update(2.0)
        self.assertEqual(len(backend.tones), 1)
        director.submit(event("conflict", text="Conflict A/B"), 20.0)
        director.update(20.0)
        self.assertEqual(len(backend.tones), 2)

    def test_ongoing_separation_loss_realerts_at_a_calm_interval_then_stops(self):
        director, backend, _ = make()
        director.set_condition("loss", True, 0.0)
        for second in range(1, 12):
            director.set_condition("loss", True, float(second))
            director.update(float(second))
        self.assertEqual([name for name, _ in backend.tones], ["loss", "loss"])
        director.set_condition("loss", False, 12.0)
        director.set_condition("loss", True, 13.0)
        director.update(13.0)
        self.assertEqual(len(backend.tones), 2)

    def test_speech_is_queued_one_at_a_time_and_identifies_the_aircraft(self):
        director, backend, _ = make()
        director.submit(event("initial_contact", "HVN214", "VIETNAM AIRLINES 214, descending 8,000 feet.", True), 0.0)
        director.submit(event("request", "SIA12", "SINGAPORE 12, request higher.", True), 0.0)
        for step in range(4):
            director.update(0.1 * step)
        self.assertEqual(len(backend.spoken), 1)
        self.assertEqual(backend.spoken[0][0], "SIA12")      # the request outranks a routine check-in
        director.update(1.0)
        self.assertEqual(len(backend.spoken), 1)
        backend.speech_is_busy = False
        director.update(2.0)
        self.assertEqual([callsign for callsign, _ in backend.spoken], ["SIA12", "HVN214"])
        self.assertIn("Vietnam Airlines two one four", backend.spoken[1][1])

    def test_emergency_speech_jumps_the_queue_and_stale_routine_speech_is_skipped(self):
        director, backend, _ = make()
        backend.speech_is_busy = True
        director.submit(event("readback", "AAA1", "AAA 1, heading 210.", True), 0.0)
        director.submit(event("emergency", "BBB2", "MAYDAY MAYDAY MAYDAY, BBB 2, engine failure.", True), 1.0)
        for step in range(5):
            director.update(1.0 + step)
        backend.speech_is_busy = False
        director.update(40.0)
        self.assertEqual([callsign for callsign, _ in backend.spoken], ["BBB2"])
        backend.speech_is_busy = False
        director.update(41.0)
        self.assertEqual(len(backend.spoken), 1)
        self.assertEqual(director.skipped_speech, 1)

    def test_volume_groups_mute_and_toggles_are_respected(self):
        director, backend, settings = make()
        settings.update(master=50, alerts=40, radio=100)
        director.submit(event("conflict", text="x"), 0.0)
        director.update(0.0)
        self.assertAlmostEqual(backend.tones[-1][1], 0.2)
        settings["toggles"]["request"] = False
        director.submit(event("request", speak=True), 1.0)
        director.update(1.0)
        self.assertEqual(len(backend.tones), 1)
        self.assertEqual(backend.spoken, [])
        settings["muted"] = True
        director.submit(event("loss", text="y"), 2.0)
        director.update(2.0)
        self.assertEqual(len(backend.tones), 1)
        settings["muted"] = False
        settings["voice_enabled"] = False
        director.submit(event("initial_contact", speak=True), 3.0)
        director.update(3.0)
        director.update(3.1)
        self.assertEqual(backend.spoken, [])
        self.assertEqual(backend.tones[-1][0], "contact")

    def test_settings_test_button_plays_the_category_sound(self):
        director, backend, _ = make()
        director.test("handoff_request", 0.0)
        director.update(0.0)
        self.assertEqual(backend.tones[-1][0], "handoff")
        director.test("initial_contact", 1.0)
        director.update(1.0)
        director.update(1.1)
        self.assertEqual(len(backend.spoken), 1)


class SpeechAndToneTests(unittest.TestCase):
    def test_transcripts_are_rewritten_as_spoken_radio_phrases(self):
        spoken = speech_text("VIETNAM AIRLINES 214, turn left heading 210, descend and maintain 8,000 feet, "
                             "runway 25R, cleared ILS approach, flight level 350, passing 1,500 feet.")
        self.assertIn("Vietnam Airlines two one four", spoken)
        self.assertIn("heading two one zero", spoken)
        self.assertIn("eight thousand feet", spoken)
        self.assertIn("runway two five right", spoken)
        self.assertIn("ILS", spoken)
        self.assertIn("flight level three five zero", spoken)
        self.assertIn("one thousand five hundred feet", spoken)
        self.assertNotRegex(spoken, r"\d")

    def test_tone_signatures_are_distinct_short_and_within_range(self):
        durations = {}
        for name in TONES:
            samples = tone_samples(name)
            durations[name] = len(samples)
            self.assertLess(len(samples) / 22050, 1.2, name)
            self.assertLessEqual(max(abs(value) for value in samples), 1.0)
        self.assertGreater(durations["loss"], durations["radio"] * 5)
        self.assertNotEqual(tone_samples("conflict")[:2000], tone_samples("handoff")[:2000])

    def test_tone_files_are_valid_wave_files(self):
        with TemporaryDirectory() as directory:
            files = write_tone_files(Path(directory))
            self.assertEqual(set(files), set(TONES))
            for path in files.values():
                with wave.open(str(path), "rb") as stream:
                    self.assertEqual((stream.getnchannels(), stream.getsampwidth(), stream.getframerate()), (1, 2, 22050))
                    self.assertGreater(stream.getnframes(), 100)
            first = {name: path.stat().st_mtime_ns for name, path in files.items()}
            write_tone_files(Path(directory))      # second call reuses the existing files
            self.assertEqual(first, {name: path.stat().st_mtime_ns for name, path in files.items()})


if __name__ == "__main__":
    unittest.main()
