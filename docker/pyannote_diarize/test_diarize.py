"""Offline tests: no GPU, no network, no model weights, no torch.

Run: pip install jsonschema==4.26.0 && python3 -m unittest discover -s docker/pyannote_diarize -p 'test_*.py'
"""
import copy
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import diarize  # noqa: E402
import fetch_model  # noqa: E402


class FakeSamples:
    def __init__(self, seconds):
        self.n = int(seconds * diarize.SAMPLE_RATE)

    def __len__(self):
        return self.n


RAW = {
    "segments": [(0.5, 3.0, "speaker90"), (2.8, 6.0, "speaker91"), (6.0, 9.5, "speaker90")],
    "exclusive_segments": [(0.5, 2.8, "speaker90"), (2.8, 6.0, "speaker91"), (6.0, 9.5, "speaker90")],
    "pyannote_audio": "4.2.0",
    "peak_reserved_mib": 2100.0,
}


class Env:
    """A throwaway input, model cache, manifest, lock file and output directory."""

    def __init__(self, test):
        self.dir = Path(tempfile.mkdtemp(prefix="diarize-test-"))
        test.addCleanup(self._cleanup)
        self.input = self.dir / "in" / "clip.wav"
        self.input.parent.mkdir()
        self.input.write_bytes(b"RIFF fake audio bytes")
        self.input.chmod(0o444)
        self.out_dir = self.dir / "out"
        self.out_dir.mkdir()
        self.output = self.out_dir / "result.json"
        self.lock = self.dir / "gpu-admission.lock"
        self.lock.touch()
        self.model = self.dir / "model"
        files = {"config.yaml": b"pipeline: {}\n", "segmentation/pytorch_model.bin": b"seg-weights"}
        manifest_files = []
        for rel, data in files.items():
            (self.model / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.model / rel).write_bytes(data)
            manifest_files.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        self.manifest = self.dir / "manifest.json"
        self.manifest.write_text(json.dumps({"name": "pyannote/speaker-diarization-community-1",
                                             "revision": "a" * 40, "files": manifest_files}))

    def _cleanup(self):
        import shutil
        for p in self.dir.rglob("*"):
            if p.is_dir():
                p.chmod(0o755)
        shutil.rmtree(self.dir, ignore_errors=True)

    def argv(self, *extra):
        return ["--input", str(self.input), "--output", str(self.output), "--model-dir", str(self.model),
                "--manifest", str(self.manifest), "--lock-file", str(self.lock),
                "--vram-command", json.dumps(["probe"]), *extra]


class Recorder:
    """Fake runtime that records calls and what the lock looked like during inference."""

    def __init__(self, env, free=(6000, 5900), seconds=10.0):
        self.env, self.free, self.seconds = env, list(free), seconds
        self.infer_calls = 0
        self.lock_blocked_during_infer = None

    def vram(self, argv):
        return f"{self.free.pop(0)}\n"

    def infer(self, model_dir, samples, options):
        self.infer_calls += 1
        probe = os.open(self.env.lock, os.O_RDONLY)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.lock_blocked_during_infer = False
        except BlockingIOError:
            self.lock_blocked_during_infer = True
        finally:
            os.close(probe)
        return copy.deepcopy(RAW)

    def runtime(self):
        return diarize.Runtime(probe=lambda p: self.seconds, decode=lambda p, m: FakeSamples(self.seconds),
                               run_vram=self.vram, infer=self.infer)


def run_cli(test, env, rec, *extra):
    return diarize.main(env.argv(*extra), rec.runtime())


class HelpTests(unittest.TestCase):
    def test_diarize_help_exits_zero_and_documents_codes(self):
        out = subprocess.run([sys.executable, str(HERE / "diarize.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        for text in ("--max-duration-seconds", "--min-free-mib", "--lock-file", "Exit codes", "SPEAKER_00"):
            self.assertIn(text, out.stdout)

    def test_runner_help_exits_zero(self):
        out = subprocess.run(["sh", str(HERE / "run-diarize.sh"), "--help"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        self.assertIn("DIARIZE_IMAGE", out.stdout)

    def test_fetch_help_mentions_stdin_only(self):
        out = subprocess.run([sys.executable, str(HERE / "fetch_model.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        self.assertIn("--token-stdin", out.stdout)
        self.assertNotIn("--token ", out.stdout)

    def test_missing_input_is_usage_error(self):
        with patch("sys.stderr", io.StringIO()):
            self.assertEqual(diarize.main([]), diarize.EXIT_USAGE)

    def test_max_duration_ceiling_enforced_by_parser(self):
        for bad in ("0", "3601", "-5", "abc"):
            with self.assertRaises(SystemExit) as ctx, patch("sys.stderr", io.StringIO()):
                diarize.build_parser().parse_args(["--input", "x", "--max-duration-seconds", bad])
            self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(diarize.build_parser().parse_args(["--input", "x"]).max_duration_seconds, 1800)


class InputValidationTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def check(self, path=None, probe=lambda p: 5.0, max_seconds=1800, max_bytes=10**6):
        return diarize.validate_input(path or self.env.input, max_seconds, max_bytes, probe)

    def assertRejected(self, code=diarize.EXIT_INPUT, **kwargs):
        with self.assertRaises(diarize.CliError) as ctx:
            self.check(**kwargs)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception.message

    def test_valid(self):
        path, size, seconds = self.check()
        self.assertEqual((path, seconds), (self.env.input.resolve(), 5.0))

    def test_missing_wrong_type_empty_oversize_symlink(self):
        self.assertRejected(path=self.env.dir / "in" / "nope.wav")
        bad = self.env.dir / "in" / "clip.txt"
        bad.write_text("x")
        self.assertRejected(path=bad)
        self.assertRejected(path=self.env.input.parent)  # a directory without an audio suffix
        empty = self.env.dir / "in" / "empty.wav"
        empty.touch()
        self.assertRejected(path=empty)
        self.assertRejected(max_bytes=3)
        link = self.env.dir / "in" / "link.wav"
        link.symlink_to(self.env.input)
        self.assertRejected(path=link)

    def test_duration_cap_is_inclusive_and_exact(self):
        self.check(probe=lambda p: 1800.0)
        self.assertIn("over the 1800s limit", self.assertRejected(probe=lambda p: 1800.001))
        self.assertRejected(probe=lambda p: 3601.0)
        self.assertRejected(probe=lambda p: 0.0)

    def test_whole_hour_file_rejected_by_default(self):
        self.assertRejected(probe=lambda p: 3600.0 * 1.1)
        self.assertRejected(probe=lambda p: 3600.0)  # also over the 30 minute default

    def test_probe_failure_and_unknown_duration_rejected(self):
        def boom(p):
            raise ValueError("corrupt")
        self.assertRejected(probe=boom)
        self.assertRejected(probe=lambda p: float("nan"))


class OutputValidationTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def test_rules(self):
        ok = diarize.validate_output(self.env.output, self.env.input.resolve(), False)
        self.assertEqual(ok, self.env.output)
        for bad in (self.env.out_dir / "r.txt", self.env.dir / "missing" / "r.json", self.env.input):
            with self.assertRaises(diarize.CliError):
                diarize.validate_output(bad, self.env.input.resolve(), False)
        self.env.output.write_text("{}")
        with self.assertRaises(diarize.CliError):
            diarize.validate_output(self.env.output, self.env.input.resolve(), False)
        diarize.validate_output(self.env.output, self.env.input.resolve(), True)


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), 0)
        self.good = json.loads(self.env.output.read_text())

    def test_schema_is_valid_and_good_result_passes(self):
        import jsonschema
        jsonschema.Draft202012Validator.check_schema(diarize.load_schema())
        diarize.validate_result(self.good)

    def assertSchemaFails(self, mutate):
        bad = copy.deepcopy(self.good)
        mutate(bad)
        with self.assertRaises(diarize.CliError) as ctx:
            diarize.validate_result(bad)
        self.assertEqual(ctx.exception.code, diarize.EXIT_SCHEMA)

    def test_bad_results_rejected(self):
        self.assertSchemaFails(lambda r: r.pop("segments"))
        self.assertSchemaFails(lambda r: r.update(extra=1))
        self.assertSchemaFails(lambda r: r["segments"][0].update(speaker="speaker90"))  # not anonymous
        self.assertSchemaFails(lambda r: r["segments"][0].update(end=r["segments"][0]["start"]))
        self.assertSchemaFails(lambda r: r["segments"][0].update(start=-1))
        self.assertSchemaFails(lambda r: r["segments"][0].update(start="0.5"))
        self.assertSchemaFails(lambda r: r["segments"][0].update(end=r["input"]["duration_seconds"] + 5))
        self.assertSchemaFails(lambda r: r["segments"][0].update(speaker="SPEAKER_09"))  # undeclared
        self.assertSchemaFails(lambda r: r["model"].update(revision="main"))
        self.assertSchemaFails(lambda r: r["limits"].update(max_duration_seconds=7200))
        self.assertSchemaFails(lambda r: r.update(schema_version=2))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)

    def test_success_writes_anonymous_validated_json_and_leaves_input_untouched(self):
        before = (hashlib.sha256(self.env.input.read_bytes()).hexdigest(), self.env.input.stat().st_mtime_ns,
                  stat.S_IMODE(self.env.input.stat().st_mode))
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), 0)
        after = (hashlib.sha256(self.env.input.read_bytes()).hexdigest(), self.env.input.stat().st_mtime_ns,
                 stat.S_IMODE(self.env.input.stat().st_mode))
        self.assertEqual(before, after)
        result = json.loads(self.env.output.read_text())
        diarize.validate_result(result)
        self.assertEqual(result["speakers"], ["SPEAKER_00", "SPEAKER_01"])
        self.assertNotIn("speaker90", self.env.output.read_text())
        self.assertEqual(result["segments"][0], {"start": 0.5, "end": 3.0, "speaker": "SPEAKER_00"})
        self.assertEqual(result["input"]["sha256"], before[0])
        self.assertEqual(result["run"]["preflight_free_mib"], 6000)
        self.assertEqual(os.listdir(self.env.out_dir), ["result.json"])  # no temp files left behind

    def test_lock_is_held_throughout_inference_and_released_after(self):
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), 0)
        self.assertTrue(rec.lock_blocked_during_infer)
        fd = os.open(self.env.lock, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free again once the CLI returned

    def test_lock_released_when_inference_fails(self):
        rec = Recorder(self.env)
        rt = rec.runtime()
        rt.infer = lambda *a: (_ for _ in ()).throw(RuntimeError("CUDA out of memory"))
        self.assertEqual(diarize.main(self.env.argv(), rt), diarize.EXIT_INFER)
        self.assertFalse(self.env.output.exists())
        fd = os.open(self.env.lock, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lock_contention_rejects_without_probing_or_inferring(self):
        holder = os.open(self.env.lock, os.O_RDONLY)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rec = Recorder(self.env)
        probed = []
        rt = rec.runtime()
        rt.run_vram = lambda argv: probed.append(1) or "9000"
        self.assertEqual(diarize.main(self.env.argv(), rt), diarize.EXIT_LOCK)
        self.assertEqual((rec.infer_calls, probed), (0, []))
        self.assertFalse(self.env.output.exists())

    def test_second_process_contention_end_to_end(self):
        """A real second process holding the flock makes the CLI exit 11 without waiting."""
        holder = subprocess.Popen([sys.executable, "-c",
                                   "import fcntl,os,sys,time;fd=os.open(sys.argv[1],os.O_RDONLY);"
                                   "fcntl.flock(fd,fcntl.LOCK_EX);print('locked',flush=True);time.sleep(30)",
                                   str(self.env.lock)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_LOCK)
        self.assertEqual(rec.infer_calls, 0)

    def test_missing_lock_file_is_rejected_not_created(self):
        self.env.lock.unlink()
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_LOCK)
        self.assertFalse(self.env.lock.exists())

    def test_low_vram_rejected_below_floor_only(self):
        rec = Recorder(self.env, free=(5499,))
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_VRAM)
        self.assertEqual(rec.infer_calls, 0)
        self.assertFalse(self.env.output.exists())
        rec = Recorder(self.env, free=(5500, 5000))  # exactly the floor is admitted; low post-run VRAM is fine
        self.assertEqual(run_cli(self, self.env, rec), 0)
        self.assertEqual(json.loads(self.env.output.read_text())["run"]["post_free_mib"], 5000)

    def test_vram_floor_is_configurable_and_probe_garbage_rejected(self):
        self.assertEqual(run_cli(self, self.env, Recorder(self.env, free=(7000,)), "--min-free-mib", "8000"),
                         diarize.EXIT_VRAM)
        for bad in ("", "abc", "6000\n6000", "6000 MiB"):
            rec = Recorder(self.env)
            rt = rec.runtime()
            rt.run_vram = lambda argv, b=bad: b
            self.assertEqual(diarize.main(self.env.argv(), rt), diarize.EXIT_VRAM, bad)
            self.assertEqual(rec.infer_calls, 0)

    def test_duration_cap_blocks_before_lock_or_inference(self):
        rec = Recorder(self.env, seconds=1801.0)
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_INPUT)
        self.assertEqual(rec.infer_calls, 0)
        rec = Recorder(self.env, seconds=1800.0)
        self.assertEqual(run_cli(self, self.env, rec), 0)
        rec = Recorder(self.env, seconds=2400.0)
        self.assertEqual(run_cli(self, self.env, rec, "--overwrite", "--max-duration-seconds", "3000"), 0)

    def test_decoded_audio_longer_than_container_claims_is_rejected(self):
        rec = Recorder(self.env, seconds=10.0)
        rt = rec.runtime()
        rt.decode = lambda p, m: FakeSamples(2000.0)
        self.assertEqual(diarize.main(self.env.argv(), rt), diarize.EXIT_INPUT)
        self.assertEqual(rec.infer_calls, 0)

    def test_tampered_or_missing_model_rejected_before_lock(self):
        (self.env.model / "segmentation/pytorch_model.bin").write_bytes(b"tampered!!!")
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_MODEL)
        (self.env.model / "segmentation/pytorch_model.bin").unlink()
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_MODEL)
        self.assertEqual(rec.infer_calls, 0)

    def test_existing_output_is_not_replaced_without_overwrite(self):
        self.env.output.write_text("keep me")
        rec = Recorder(self.env)
        self.assertEqual(run_cli(self, self.env, rec), diarize.EXIT_OUTPUT)
        self.assertEqual(self.env.output.read_text(), "keep me")
        self.assertEqual(rec.infer_calls, 0)

    def test_validate_only_needs_no_lock_model_or_vram(self):
        self.env.lock.unlink()
        rec = Recorder(self.env)
        rt = rec.runtime()
        rt.run_vram = lambda argv: self.fail("must not probe VRAM")
        with patch("sys.stdout", io.StringIO()) as out:
            code = diarize.main(["--input", str(self.env.input), "--validate-only"], rt)
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["valid"])
        self.assertEqual(rec.infer_calls, 0)

    def test_hf_token_env_is_scrubbed_and_offline_forced(self):
        with patch.dict(os.environ, {"HF_TOKEN": "hf_" + "x" * 30, "HUGGING_FACE_HUB_TOKEN": "hf_" + "y" * 30}):
            diarize.main(self.env.argv(), Recorder(self.env).runtime())
            self.assertNotIn("HF_TOKEN", os.environ)
            self.assertNotIn("HUGGING_FACE_HUB_TOKEN", os.environ)
            self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")

    def test_stderr_log_carries_no_paths_of_secrets(self):
        with patch("sys.stderr", io.StringIO()) as err:
            run_cli(self, self.env, Recorder(self.env))
        self.assertNotIn("hf_", err.getvalue())


class NormaliseTests(unittest.TestCase):
    def test_labels_follow_first_appearance_and_times_are_clamped(self):
        raw = {"segments": [(5.0, 6.0, "B"), (0.0, 1.0, "A"), (9.5, 12.0, "B"), (-1.0, 0.5, "A"), (3.0, 3.0, "A")],
               "exclusive_segments": []}
        segments, exclusive, speakers = diarize.normalise(raw, 10.0)
        self.assertEqual([s["speaker"] for s in segments], ["SPEAKER_00", "SPEAKER_00", "SPEAKER_01", "SPEAKER_01"])
        self.assertEqual(segments[0], {"start": 0.0, "end": 0.5, "speaker": "SPEAKER_00"})
        self.assertEqual(segments[-1]["end"], 10.0)
        self.assertEqual((exclusive, speakers), ([], ["SPEAKER_00", "SPEAKER_01"]))


class FetchModelTests(unittest.TestCase):
    TOKEN = "hf_" + "A1b2C3d4E5" * 3

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()

    def manifest(self, files):
        return {"repo_id": "pyannote/x", "revision": "b" * 40,
                "files": [{"path": p, "size": len(d), "sha256": hashlib.sha256(d).hexdigest()} for p, d in files.items()]}

    def opener(self, files, seen):
        outer = self

        class Opener:
            def open(self, request, timeout=None):
                seen.append((request.full_url, request.get_header("Authorization")))
                name = request.full_url.split("/resolve/" + "b" * 40 + "/")[-1]
                return outer.Resp(files[name]) if name in files else outer.Resp(b"")
        return Opener()

    def test_token_extraction_and_rejection(self):
        self.assertEqual(fetch_model.extract_token(f"read-only token: {self.TOKEN}\n"), self.TOKEN)
        with self.assertRaises(fetch_model.FetchError):
            fetch_model.extract_token("no token here")

    def test_no_token_argument_exists(self):
        src = (HERE / "fetch_model.py").read_text()
        self.assertNotIn('"--token"', src)
        self.assertNotIn("os.environ", src)  # never reads the token from the environment

    def test_download_verifies_and_makes_cache_read_only(self):
        files = {"config.yaml": b"abc", "sub/model.bin": b"weights"}
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "model"
            self.addCleanup(lambda: [p.chmod(0o755) for p in [dest, *dest.rglob("*")] if p.exists()])
            status = fetch_model.fetch(self.manifest(files), dest, self.TOKEN, self.opener(files, seen))
            self.assertEqual(status, "downloaded")
            self.assertEqual((dest / "sub/model.bin").read_bytes(), b"weights")
            self.assertEqual(stat.S_IMODE((dest / "config.yaml").stat().st_mode), 0o444)
            self.assertEqual(fetch_model.fetch(self.manifest(files), dest, self.TOKEN, self.opener(files, seen)),
                             "already-verified")
            self.assertEqual(len(seen), 2)  # second call downloaded nothing
            self.assertTrue(all(auth == f"Bearer {self.TOKEN}" for _, auth in seen))
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["model"])  # no staging leftovers

    def test_hash_mismatch_fails_and_leaves_nothing(self):
        files = {"config.yaml": b"abc"}
        manifest = self.manifest(files)
        manifest["files"][0]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(fetch_model.FetchError):
                fetch_model.fetch(manifest, Path(tmp) / "model", self.TOKEN, self.opener(files, []))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_oversize_download_stops(self):
        files = {"config.yaml": b"abcdef"}
        manifest = self.manifest({"config.yaml": b"abc"})
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(fetch_model.FetchError):
            fetch_model.fetch(manifest, Path(tmp) / "model", self.TOKEN, self.opener(files, []))

    def test_existing_unverified_directory_is_not_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "model"
            dest.mkdir()
            (dest / "stray").write_text("x")
            with self.assertRaises(fetch_model.FetchError):
                fetch_model.fetch(self.manifest({"a": b"1"}), dest, self.TOKEN, self.opener({"a": b"1"}, []))
            self.assertEqual((dest / "stray").read_text(), "x")

    def test_authorization_is_not_sent_to_cdn_redirect(self):
        calls = []
        headers = Message()
        headers["Location"] = "https://cdn-lfs.example.net/blob?sig=1"

        class Opener:
            def open(self, request, timeout=None):
                calls.append((request.full_url, request.get_header("Authorization")))
                if len(calls) == 1:
                    raise urllib.error.HTTPError(request.full_url, 302, "Found", headers, None)
                return FetchModelTests.Resp(b"ok")

        fetch_model.open_with_auth("https://huggingface.co/pyannote/x/resolve/r/f", self.TOKEN, Opener())
        self.assertEqual(calls[0][1], f"Bearer {self.TOKEN}")
        self.assertIsNone(calls[1][1])
        self.assertEqual(calls[1][0], "https://cdn-lfs.example.net/blob?sig=1")

    def test_non_https_redirect_refused_and_errors_do_not_leak_token(self):
        headers = Message()
        headers["Location"] = "http://evil.example/x"

        class Opener:
            def open(self, request, timeout=None):
                raise urllib.error.HTTPError(request.full_url, 302, "Found", headers, None)

        with self.assertRaises(fetch_model.FetchError):
            fetch_model.open_with_auth("https://huggingface.co/a", self.TOKEN, Opener())

        class Denied:
            def open(self, request, timeout=None):
                raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", Message(), None)

        with self.assertRaises(fetch_model.FetchError) as ctx:
            fetch_model.open_with_auth("https://huggingface.co/a", self.TOKEN, Denied())
        self.assertNotIn(self.TOKEN, str(ctx.exception))

    def test_main_reads_stdin_and_redacts_token_in_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "m.json"
            manifest.write_text(json.dumps(self.manifest({"a": b"1"})))
            dest = Path(tmp) / "model"
            dest.mkdir()
            with patch("sys.stdin", io.StringIO(f"token: {self.TOKEN}")), \
                    patch("sys.stderr", io.StringIO()) as err, patch("sys.stdout", io.StringIO()):
                code = fetch_model.main(["--token-stdin", "--dest", str(dest), "--manifest", str(manifest)])
            self.assertEqual(code, 1)
            self.assertNotIn(self.TOKEN, err.getvalue())
            with patch("sys.stdin", io.StringIO("")), patch("sys.stderr", io.StringIO()):
                self.assertEqual(fetch_model.main(["--token-stdin", "--dest", str(dest), "--manifest", str(manifest)]), 1)


class PinningAndSecretsTests(unittest.TestCase):
    def test_no_hugging_face_token_in_any_file(self):
        pattern = re.compile(r"hf_[A-Za-z0-9]{20,}")
        for path in HERE.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.name != "test_diarize.py":
                self.assertIsNone(pattern.search(path.read_text(errors="ignore")), path.name)

    def test_manifest_is_fully_pinned(self):
        manifest = json.loads((HERE / "model-manifest.json").read_text())
        self.assertRegex(manifest["revision"], r"^[0-9a-f]{40}$")
        self.assertGreaterEqual(len(manifest["files"]), 5)
        for entry in manifest["files"]:
            self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(entry["size"], 0)

    def test_dockerfile_base_pinned_and_dependencies_hashed(self):
        dockerfile = (HERE / "Dockerfile").read_text()
        self.assertRegex(dockerfile, r"(?m)^FROM \S+@sha256:[0-9a-f]{64}$")
        self.assertIn("--require-hashes", dockerfile)
        self.assertNotRegex(dockerfile, r"(?m)^ENV .*(HF_TOKEN|HUGGING_FACE_HUB_TOKEN)")
        lock = (HERE / "requirements.lock.txt").read_text()
        requirements = [line for line in lock.splitlines() if re.match(r"^[A-Za-z0-9_.-]+==", line)]
        self.assertGreater(len(requirements), 50)
        self.assertEqual(lock.count("--hash=sha256:") > len(requirements), True)
        self.assertIn("pyannote-audio==4.2.0", lock)
        self.assertNotRegex(lock, r"(?m)^[A-Za-z0-9_.-]+(>=|~=|<=|$)")
        self.assertEqual((HERE / "torch-constraints.txt").read_text().split(), ["torch==2.8.0", "torchaudio==2.8.0"])

    def test_fixture_matches_rttm_speaker_count(self):
        rttm = (HERE / "fixtures" / "sample.rttm").read_text().splitlines()
        self.assertEqual(len({line.split()[7] for line in rttm}), 2)
        self.assertEqual(hashlib.sha256((HERE / "fixtures" / "sample.wav").read_bytes()).hexdigest(),
                         "c319b4abca767b124e41432d364fd7df006cb26bb79d09326c487d606a134e6e")


class RunnerScriptTests(unittest.TestCase):
    DIGEST = "ghcr.io/catduckgnaf/pyannote-diarize@sha256:" + "c" * 64

    def setUp(self):
        self.env = Env(self)
        self.bin = self.env.dir / "bin"
        self.bin.mkdir()
        self.log = self.env.dir / "docker.log"
        fake = self.bin / "docker"
        fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{self.log}"\nexit 0\n')
        fake.chmod(0o755)
        (self.env.dir / "in2").mkdir()

    def run_script(self, free="6000", **overrides):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "DIARIZE_IMAGE": self.DIGEST,
               "DIARIZE_MODEL_DIR": str(self.env.model), "GPU_LOCK_FILE": str(self.env.lock),
               "NVIDIA_GPU_UUID": "GPU-test", "VRAM_COMMAND": f"echo {free}", "HOME": str(self.env.dir)}
        env.update(overrides)
        env = {k: v for k, v in env.items() if v is not None}
        return subprocess.run(["sh", str(HERE / "run-diarize.sh"), "--input", str(self.env.input),
                               "--output", str(self.env.output)], env=env, capture_output=True, text=True)

    def test_launch_command_is_ephemeral_isolated_and_read_only_input(self):
        out = self.run_script()
        self.assertEqual(out.returncode, 0, out.stderr)
        line = self.log.read_text()
        for expected in ("run --rm", "--network none", "--read-only", "--cap-drop ALL", "--runtime=nvidia",
                         "NVIDIA_VISIBLE_DEVICES=GPU-test", f"{self.env.input.resolve()}:/input/clip.wav:ro",
                         f"{self.env.model}:/models/pyannote-speaker-diarization-community-1:ro",
                         f"{self.env.lock}:/run/gpu-admission.lock", "--output /output/result.json", self.DIGEST):
            self.assertIn(expected, line)
        self.assertNotIn("--privileged", line)
        self.assertNotIn("docker.sock", line)
        self.assertNotIn("HF_TOKEN", line)

    def test_prelaunch_low_vram_blocks_docker(self):
        out = self.run_script(free="5499")
        self.assertEqual(out.returncode, 12)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.run_script(free="5500").returncode, 0)
        self.assertEqual(self.run_script(free="not-a-number").returncode, 12)

    def test_unpinned_or_tag_image_rejected(self):
        for image in ("ghcr.io/catduckgnaf/pyannote-diarize:latest", "repo@sha256:abc", "repo@sha256:" + "g" * 64):
            self.assertEqual(self.run_script(DIARIZE_IMAGE=image).returncode, 2, image)
        self.assertFalse(self.log.exists())

    def test_missing_config_and_lock_are_rejected_without_creating_lock(self):
        self.assertEqual(self.run_script(NVIDIA_GPU_UUID=None).returncode, 2)
        self.env.lock.unlink()
        self.assertEqual(self.run_script().returncode, 2)
        self.assertFalse(self.env.lock.exists())
        self.assertFalse(self.log.exists())

    def test_output_in_input_directory_rejected(self):
        env = os.environ | {"PATH": f"{self.bin}:{os.environ['PATH']}", "DIARIZE_IMAGE": self.DIGEST,
                            "DIARIZE_MODEL_DIR": str(self.env.model), "GPU_LOCK_FILE": str(self.env.lock),
                            "NVIDIA_GPU_UUID": "GPU-test", "VRAM_COMMAND": "echo 6000"}
        out = subprocess.run(["sh", str(HERE / "run-diarize.sh"), "--input", str(self.env.input),
                              "--output", str(self.env.input.parent / "r.json")], env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 2)
        self.assertFalse(self.log.exists())

    def test_script_does_not_take_the_lock_itself(self):
        holder = os.open(self.env.lock, os.O_RDONLY)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # The container owns the flock; the launcher must not fail or hang on a held lock.
        self.assertEqual(self.run_script().returncode, 0)


if __name__ == "__main__":
    unittest.main()
