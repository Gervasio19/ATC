"""Audio for the controller position: alert tones, radio speech, priorities and queueing.

`AudioDirector` holds the event logic and has no Qt dependency so it can be unit tested with a
fake backend. `QtAudioBackend` plays generated tone files through QtMultimedia and speaks pilot
transmissions with the operating system's text-to-speech voices (synthetic speech, not recorded
ATC audio). When no voice is installed the director still plays a distinct tone per event and the
transcript remains in the communications panel.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import re
import struct
import wave

# category -> (tone, volume group, priority, repeat cooldown seconds, settings toggle)
CATEGORIES = {
    "loss": ("loss", "alerts", 100, 5.0, "loss"),
    "emergency": ("emergency", "alerts", 95, 0.0, "emergency"),
    "conflict": ("conflict", "alerts", 80, 8.0, "conflict"),
    "go_around": ("attention", "alerts", 70, 0.0, "request"),
    "readback_error": ("attention", "alerts", 65, 0.0, "readback"),
    "handoff_request": ("handoff", "alerts", 50, 0.0, "handoff_request"),
    "request": ("request", "radio", 45, 0.0, "request"),
    "initial_contact": ("contact", "radio", 40, 0.0, "initial_contact"),
    "penalty": ("system", "alerts", 30, 3.0, "system"),
    "system": ("system", "alerts", 20, 3.0, "system"),
    "readback": ("radio", "radio", 10, 0.0, "readback"),
    "radio": ("radio", "radio", 10, 0.0, "readback"),
    "ui": ("click", "interface", 0, 0.0, None),
}
TONES = ("loss", "emergency", "conflict", "attention", "handoff", "request", "contact", "system", "radio", "click")
NEVER_DROP_PRIORITY = 60      # alert tones at or above this priority are always played
SPEECH_STALE_SECONDS = 25.0   # routine speech older than this is skipped (the transcript keeps it)
MAX_TONE_QUEUE = 12
CONDITION_REPEAT = {"loss": 5.0, "conflict": 20.0, "emergency": 30.0}

_DIGITS = "zero one two three four five six seven eight nine".split()
_RUNWAY_SIDE = {"L": "left", "R": "right", "C": "center"}
_INITIALISMS = {"ILS", "KLM", "UPS", "FIR", "ATC"}


def _spell_digits(text: str) -> str:
    return " ".join(_DIGITS[int(char)] for char in text)


def speech_text(text: str) -> str:
    """Rewrite a transcript line the way it is spoken on frequency (digits, runways, levels)."""
    def runway(match: re.Match) -> str:
        side = _RUNWAY_SIDE.get(match.group(2) or "", "")
        return f"runway {_spell_digits(match.group(1))} {side}".rstrip()

    def thousands(match: re.Match) -> str:
        value = int(match.group(0).replace(",", ""))
        parts = []
        if value >= 1000:
            parts.append(f"{_spell_digits(str(value // 1000))} thousand")
        if value % 1000:
            hundreds = value % 1000
            parts.append(f"{_DIGITS[hundreds // 100]} hundred" if hundreds % 100 == 0 else _spell_digits(str(hundreds)))
        return " ".join(parts)

    def word(match: re.Match) -> str:
        token = match.group(0)
        return token if token in _INITIALISMS else token.capitalize()

    text = re.sub(r"\b[Rr]unway (\d{2})([LRC])?\b", runway, text)
    text = re.sub(r"\b\d{1,2},\d{3}\b", thousands, text)
    text = re.sub(r"\b\d+\b", lambda match: _spell_digits(match.group(0)), text)
    text = re.sub(r"\b[A-Z]{3,}\b", word, text)
    return text.replace(" · ", ", ")


@dataclass(order=True)
class _Speech:
    sort_key: tuple
    text: str = field(compare=False)
    callsign: str = field(compare=False)
    priority: int = field(compare=False)
    created: float = field(compare=False)


class AudioDirector:
    """Turns simulation events into tones and speech with priority, de-duplication and queueing."""

    def __init__(self, backend, settings: dict) -> None:
        self.backend = backend
        self.settings = settings          # the "audio" settings dictionary (shared, live)
        self.tone_queue: list[tuple[int, int, str, str]] = []   # (-priority, sequence, tone, group)
        self.speech_queue: list[_Speech] = []
        self._sequence = 0
        self._last_played: dict[tuple, float] = {}
        self._conditions: dict[str, float] = {}
        self.played: list[tuple[str, str]] = []                 # history for the UI/tests: (kind, name)
        self.skipped_speech = 0

    # ------------------------------------------------------------------ configuration
    def volume(self, group: str) -> float:
        if self.settings.get("muted"):
            return 0.0
        return (self.settings.get("master", 80) / 100.0) * (self.settings.get(group, 80) / 100.0)

    def enabled(self, category: str) -> bool:
        toggle = CATEGORIES[category][4]
        return toggle is None or bool(self.settings.get("toggles", {}).get(toggle, True))

    # ------------------------------------------------------------------ input
    def submit(self, event: dict, now: float) -> None:
        """Accept one simulation event: {'category', 'text', 'callsign', 'speak'}."""
        category = event.get("category", "radio")
        if category not in CATEGORIES:
            category = "system"
        tone, group, priority, cooldown, _ = CATEGORIES[category]
        if not self.enabled(category):
            return
        key = (category, event.get("callsign", ""), event.get("text", "") if cooldown else "")
        last = self._last_played.get(key)
        if cooldown and last is not None and now - last < cooldown:
            return                                              # identical alert repeated too quickly
        self._last_played[key] = now
        self._queue_tone(tone, group, priority)
        if event.get("speak") and self.settings.get("voice_enabled", True) and event.get("text"):
            self._sequence += 1
            self.speech_queue.append(_Speech((-priority, self._sequence), event["text"], event.get("callsign", ""),
                                             priority, now))
            self.speech_queue.sort()

    def interface(self, now: float) -> None:
        self.submit({"category": "ui"}, now)

    def set_condition(self, name: str, active: bool, now: float) -> None:
        """Persistent conditions (an ongoing loss of separation) re-alert at a calm interval."""
        if not active:
            self._conditions.pop(name, None)
            return
        last = self._conditions.get(name)
        if last is None:
            self._conditions[name] = now       # the triggering event already played its tone
        elif now - last >= CONDITION_REPEAT[name]:
            self._conditions[name] = now
            tone, group, priority, _, _ = CATEGORIES[name]
            if self.enabled(name):
                self._queue_tone(tone, group, priority)

    def _queue_tone(self, tone: str, group: str, priority: int) -> None:
        if any(item[2] == tone for item in self.tone_queue):
            return                                              # already waiting: one is enough
        self._sequence += 1
        self.tone_queue.append((-priority, self._sequence, tone, group))
        self.tone_queue.sort()
        while len(self.tone_queue) > MAX_TONE_QUEUE:
            droppable = [item for item in self.tone_queue if -item[0] < NEVER_DROP_PRIORITY]
            if not droppable:
                break
            self.tone_queue.remove(droppable[-1])

    # ------------------------------------------------------------------ output pump
    def update(self, now: float) -> None:
        """Call several times a second: starts the next tone and the next transmission when free."""
        if self.tone_queue and not self.backend.tone_busy():
            _, _, tone, group = self.tone_queue.pop(0)
            volume = self.volume(group)
            if volume > 0:
                self.backend.play_tone(tone, volume)
                self.played.append(("tone", tone))
        if self.speech_queue and not self.backend.speech_busy() and not self.tone_queue:
            item = self.speech_queue.pop(0)
            if item.priority < NEVER_DROP_PRIORITY and now - item.created > SPEECH_STALE_SECONDS:
                self.skipped_speech += 1
                return
            volume = self.volume("radio")
            if volume > 0 and self.backend.voice_available():
                self.backend.speak(speech_text(item.text), item.callsign, volume)
                self.played.append(("speech", item.callsign))
        del self.played[:-200]

    def clear(self) -> None:
        self.tone_queue.clear()
        self.speech_queue.clear()
        self._conditions.clear()
        self.backend.stop()

    def test(self, category: str, now: float) -> None:
        """Settings screen: play the sound for a category immediately."""
        tone, group, priority, _, _ = CATEGORIES[category]
        self._queue_tone(tone, group, priority)
        if category in ("initial_contact", "request"):
            self._sequence += 1
            self.speech_queue.append(_Speech((-priority, self._sequence),
                                             "Approach, SPEEDBIRD 215, descending 8,000 feet, runway 25R.",
                                             "BAW215", priority, now))


# --------------------------------------------------------------------------- tone synthesis
SAMPLE_RATE = 22050


def _tone(frequency: float, seconds: float, amplitude: float = 0.5, harmonics: float = 0.0,
          sweep_to: float | None = None) -> list[float]:
    count = int(SAMPLE_RATE * seconds)
    samples = []
    phase = 0.0
    for index in range(count):
        position = index / max(1, count - 1)
        current = frequency + (sweep_to - frequency) * position if sweep_to else frequency
        phase += 2 * math.pi * current / SAMPLE_RATE
        value = math.sin(phase) + harmonics * math.sin(3 * phase) / 3
        envelope = min(1.0, index / (SAMPLE_RATE * 0.006), (count - index) / (SAMPLE_RATE * 0.012))
        samples.append(value * amplitude * max(0.0, envelope))
    return samples


def _silence(seconds: float) -> list[float]:
    return [0.0] * int(SAMPLE_RATE * seconds)


def tone_samples(name: str) -> list[float]:
    """Distinct, short signatures so each alert class is recognisable without looking."""
    if name == "loss":          # urgent fast triple, repeated
        burst = (_tone(1400, 0.07, 0.6, 0.6) + _silence(0.05)) * 3
        return burst + _silence(0.12) + burst
    if name == "emergency":     # rising and falling warble
        return _tone(600, 0.4, 0.55, 0.3, sweep_to=1200) + _tone(1200, 0.4, 0.55, 0.3, sweep_to=600)
    if name == "conflict":      # two-tone alternation
        return (_tone(1000, 0.14, 0.5, 0.3) + _tone(800, 0.14, 0.5, 0.3)) * 2
    if name == "attention":     # two long low notes
        return _tone(520, 0.18, 0.5) + _silence(0.08) + _tone(520, 0.18, 0.5)
    if name == "handoff":       # descending chime
        return _tone(880, 0.1, 0.45) + _tone(740, 0.1, 0.45) + _tone(620, 0.14, 0.45)
    if name == "request":       # double mid beep
        return _tone(740, 0.08, 0.45) + _silence(0.06) + _tone(740, 0.08, 0.45)
    if name == "contact":       # rising pair
        return _tone(660, 0.09, 0.45) + _silence(0.03) + _tone(880, 0.11, 0.45)
    if name == "system":        # single soft note
        return _tone(440, 0.12, 0.35)
    if name == "radio":         # short squelch click
        return _tone(1200, 0.035, 0.25, 0.5)
    if name == "click":
        return _tone(1800, 0.015, 0.2)
    raise KeyError(name)


def write_tone_files(directory: Path) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in TONES:
        path = directory / f"{name}.wav"
        samples = tone_samples(name) + _silence(0.02)
        data = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, sample)) * 32767)) for sample in samples)
        if not path.exists() or path.stat().st_size != len(data) + 44:
            with wave.open(str(path), "wb") as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(SAMPLE_RATE)
                stream.writeframes(data)
        files[name] = path
    return files


class NullBackend:
    """Silent fallback used in tests and when no audio device or module is available."""

    def __init__(self, reason: str = "Audio disabled") -> None:
        self.reason = reason
        self.tones: list[tuple[str, float]] = []
        self.spoken: list[tuple[str, str]] = []

    def play_tone(self, name: str, volume: float) -> None:
        self.tones.append((name, volume))

    def speak(self, text: str, callsign: str, volume: float) -> None:
        self.spoken.append((callsign, text))

    def tone_busy(self) -> bool:
        return False

    def speech_busy(self) -> bool:
        return False

    def voice_available(self) -> bool:
        return True

    def stop(self) -> None:
        return

    def status(self) -> dict:
        return {"tones": False, "voice": False, "detail": self.reason, "voices": [], "device": ""}


class QtAudioBackend:
    """QtMultimedia sound effects for tones and QtTextToSpeech for pilot voices."""

    def __init__(self, cache_directory: Path, parent=None) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtMultimedia import QMediaDevices, QSoundEffect

        self.detail = []
        self.effects = {}
        self.device = ""
        self.tts = None
        self.voices = []
        output = QMediaDevices.defaultAudioOutput()
        if output.isNull():
            self.detail.append("No audio output device found.")
        else:
            self.device = output.description()
            try:
                for name, path in write_tone_files(cache_directory).items():
                    effect = QSoundEffect(parent)
                    effect.setSource(QUrl.fromLocalFile(str(path)))
                    self.effects[name] = effect
            except OSError as error:
                self.detail.append(f"Could not prepare tone files: {error}")
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech

            engines = [engine for engine in QTextToSpeech.availableEngines() if engine != "mock"]
            if engines and not output.isNull():
                self.tts = QTextToSpeech(engines[0], parent)
                self._speech_states = (QTextToSpeech.State.Speaking, QTextToSpeech.State.Synthesizing)
                voices = [voice for voice in self.tts.availableVoices() if voice.locale().name().startswith("en")]
                self.voices = voices or list(self.tts.availableVoices())
                if not self.voices:
                    self.tts = None
                    self.detail.append("No text-to-speech voice is installed.")
            else:
                self.detail.append("No text-to-speech engine is available.")
        except ImportError as error:
            self.detail.append(f"Text-to-speech module unavailable: {error}")

    def play_tone(self, name: str, volume: float) -> None:
        effect = self.effects.get(name)
        if effect is not None:
            effect.setVolume(max(0.0, min(1.0, volume)))
            effect.play()

    def tone_busy(self) -> bool:
        return any(effect.isPlaying() for effect in self.effects.values())

    def speak(self, text: str, callsign: str, volume: float) -> None:
        if self.tts is None:
            return
        seed = sum(ord(char) * (index + 1) for index, char in enumerate(callsign))
        self.tts.setVoice(self.voices[seed % len(self.voices)])
        self.tts.setRate(0.1 + (seed % 5) * 0.04)          # brisk radio delivery, varied per aircraft
        self.tts.setPitch(-0.3 + (seed % 7) * 0.1)
        self.tts.setVolume(max(0.0, min(1.0, volume)))
        self.tts.say(text)

    def speech_busy(self) -> bool:
        return self.tts is not None and self.tts.state() in self._speech_states

    def voice_available(self) -> bool:
        return self.tts is not None

    def stop(self) -> None:
        if self.tts is not None:
            self.tts.stop()
        for effect in self.effects.values():
            effect.stop()

    def status(self) -> dict:
        return {"tones": bool(self.effects), "voice": self.tts is not None, "device": self.device,
                "voices": [voice.name() for voice in self.voices], "detail": " ".join(self.detail)}


def create_backend(cache_directory: Path, parent=None):
    """Best available backend; never raises so a missing audio stack cannot stop the game."""
    try:
        return QtAudioBackend(cache_directory, parent)
    except Exception as error:  # noqa: BLE001 - any multimedia failure degrades to silence with a reason
        return NullBackend(f"Audio unavailable: {error}")
