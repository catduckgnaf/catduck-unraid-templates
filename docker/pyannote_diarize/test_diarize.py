import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import diarize


class DiarizeTests(unittest.TestCase):
    def test_preflight_accepts_floor_and_rejects_below(self):
        self.assertEqual(diarize.check_vram(5500, 5500), 5500)
        with self.assertRaisesRegex(diarize.DiarizeError, "5500 MiB"):
            diarize.check_vram(5499, 5500)

    def test_turns_are_anonymous_stably_ordered_json(self):
        result = diarize.format_turns([
            (1.2, 2.4, "SPEAKER_9"),
            (2.5, 3.0, "SPEAKER_4"),
            (3.1, 4.0, "SPEAKER_9"),
        ])
        self.assertEqual(result, {
            "turns": [
                {"start": 1.2, "end": 2.4, "speaker": "speaker_1"},
                {"start": 2.5, "end": 3.0, "speaker": "speaker_2"},
                {"start": 3.1, "end": 4.0, "speaker": "speaker_1"},
            ]
        })
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_lock_is_exclusive_between_contexts(self):
        with tempfile.NamedTemporaryFile() as lock:
            with diarize.admission_lock(lock.name):
                with open(lock.name, "a+") as competing:
                    with self.assertRaises(BlockingIOError):
                        diarize.acquire_lock(competing, blocking=False)

    def test_failure_does_not_echo_secret_like_exception(self):
        secret = "hf_test_secret_value"
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "audio.wav"
            audio.touch()
            lock = Path(directory) / "lock"
            lock.touch()
            deps = {
                "vram": lambda: 6000,
                "lock_path": str(lock),
                "duration": lambda _: 1.0,
                "runner": lambda *_: (_ for _ in ()).throw(RuntimeError(secret)),
            }
            with mock.patch.dict(os.environ, {"HF_TOKEN": secret}):
                with contextlib.redirect_stderr(output):
                    code = diarize.main([str(audio)], deps=deps)
        self.assertNotEqual(code, 0)
        self.assertNotIn(secret, output.getvalue())

    def test_long_audio_is_rejected_before_model_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "audio.wav"
            audio.touch()
            result = io.StringIO()
            with contextlib.redirect_stderr(result):
                code = diarize.main([str(audio)], deps={
                    "duration": lambda _: diarize.MAX_DURATION_SECONDS + 1,
                    "runner": lambda *_: self.fail("runner must not load"),
                })
        self.assertEqual(code, 2)
        self.assertIn("chunking and speaker-reconciliation", result.getvalue())


if __name__ == "__main__":
    unittest.main()
