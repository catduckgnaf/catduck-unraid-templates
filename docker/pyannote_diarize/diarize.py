#!/usr/bin/env python3
"""On-demand, offline pyannote.audio Community-1 diarization CLI.

One invocation = one input file = one JSON file. The process validates the
input, takes the shared GPU admission flock (non-blocking), checks free VRAM
under that lock, runs inference while still holding the lock, writes the JSON
atomically and exits. Heavy imports (torch, pyannote, av) happen lazily so
`--help` and the unit tests need only the standard library plus jsonschema.
"""
import argparse
import fcntl
import gc
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent

SCHEMA_VERSION = 1
SAMPLE_RATE = 16000
MIB = 1024 * 1024
DEFAULT_MAX_DURATION = 1800  # 30 minutes
HARD_MAX_DURATION = 3600  # raising past this needs a measured run, edit deliberately
DEFAULT_MIN_FREE_MIB = 5500  # admission floor, checked once under the lock; not an in-flight minimum
DEFAULT_VRAM_CAP_MIB = 4096  # in-process allocator cap; untuned until Homelab measures
DEFAULT_BATCH = 8  # pipeline default is 32; smaller keeps the peak down, untuned
DEFAULT_MAX_BYTES = 1024 * MIB
DEFAULT_LOCK = "/run/gpu-admission.lock"
DEFAULT_MODEL_DIR = "/models/pyannote-speaker-diarization-community-1"
DEFAULT_VRAM_COMMAND = ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"]
ALLOWED_SUFFIXES = {".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".aac", ".mp4", ".webm", ".mka"}
LABEL_RE = re.compile(r"^SPEAKER_\d{2,}$")

EXIT_OK = 0
EXIT_USAGE = 2  # argparse
EXIT_INPUT = 10
EXIT_LOCK = 11
EXIT_VRAM = 12
EXIT_MODEL = 13
EXIT_INFER = 14
EXIT_SCHEMA = 15
EXIT_OUTPUT = 16


class CliError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def log(message):
    print(f"diarize: {message}", file=sys.stderr, flush=True)


def build_parser():
    p = argparse.ArgumentParser(
        prog="diarize.py",
        description="Offline pyannote.audio Community-1 speaker diarization. Output uses anonymous "
        "labels (SPEAKER_00, SPEAKER_01, ...) in order of first appearance and start/end seconds. "
        "Holds the shared GPU admission flock for the whole inference.",
        epilog="Exit codes: 0 ok; 2 usage; 10 input rejected (missing, type, size, duration); "
        "11 GPU lock held; 12 free VRAM below the admission floor; 13 model cache missing or "
        "failed verification; 14 inference failed; 15 output failed schema validation; "
        "16 output could not be written.",
    )
    p.add_argument("--input", help="audio file; opened read-only, never modified (required except --self-check)")
    p.add_argument("--output", help="JSON file to create (must not exist unless --overwrite)")
    p.add_argument("--overwrite", action="store_true", help="replace an existing output file")
    p.add_argument("--max-duration-seconds", type=_duration, default=DEFAULT_MAX_DURATION,
                   help=f"reject inputs longer than this (default {DEFAULT_MAX_DURATION}, "
                   f"ceiling {HARD_MAX_DURATION})")
    p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="reject larger input files")
    p.add_argument("--model-dir", default=DEFAULT_MODEL_DIR,
                   help="verified offline model cache (see README)")
    p.add_argument("--manifest", default=str(HERE / "model-manifest.json"),
                   help="model manifest with pinned revision and sha256 per file")
    p.add_argument("--lock-file", default=DEFAULT_LOCK,
                   help="existing shared GPU admission lock file (never created here)")
    p.add_argument("--min-free-mib", type=int, default=DEFAULT_MIN_FREE_MIB,
                   help="admission floor: reject when free VRAM is below this before loading")
    p.add_argument("--vram-command", default=json.dumps(DEFAULT_VRAM_COMMAND),
                   help="JSON argv printing free MiB as one integer line")
    p.add_argument("--vram-cap-mib", type=int, default=DEFAULT_VRAM_CAP_MIB,
                   help="cap this process's CUDA allocator (0 disables)")
    p.add_argument("--segmentation-batch-size", type=int, default=DEFAULT_BATCH)
    p.add_argument("--embedding-batch-size", type=int, default=DEFAULT_BATCH)
    p.add_argument("--validate-only", action="store_true",
                   help="validate and decode the input on CPU only: no lock, no model, no GPU")
    p.add_argument("--self-check", action="store_true",
                   help="import the pinned stack and print versions; no GPU, no input")
    return p


def _duration(text):
    value = int(text)
    if not 1 <= value <= HARD_MAX_DURATION:
        raise argparse.ArgumentTypeError(f"must be 1..{HARD_MAX_DURATION} seconds")
    return value


# --------------------------------------------------------------------------- validation

def validate_input(path, max_seconds, max_bytes, probe):
    p = Path(path)
    if p.suffix.lower() not in ALLOWED_SUFFIXES:
        raise CliError(EXIT_INPUT, f"unsupported input extension {p.suffix!r}")
    if p.is_symlink():
        raise CliError(EXIT_INPUT, "input must not be a symlink")
    if not p.exists():
        raise CliError(EXIT_INPUT, "input does not exist")
    if not p.is_file():
        raise CliError(EXIT_INPUT, "input is not a regular file")
    size = p.stat().st_size
    if size <= 0:
        raise CliError(EXIT_INPUT, "input is empty")
    if size > max_bytes:
        raise CliError(EXIT_INPUT, f"input is {size} bytes, over the {max_bytes} byte limit")
    try:
        seconds = float(probe(p))
    except CliError:
        raise
    except Exception as exc:  # decoder errors vary by backend
        raise CliError(EXIT_INPUT, f"cannot read audio duration: {type(exc).__name__}") from exc
    if not seconds > 0:
        raise CliError(EXIT_INPUT, "input has no audio")
    if seconds > max_seconds:
        raise CliError(EXIT_INPUT, f"input is {seconds:.1f}s, over the {max_seconds}s limit")
    return p.resolve(), size, seconds


def validate_output(path, input_path, overwrite):
    p = Path(path)
    if p.suffix.lower() != ".json":
        raise CliError(EXIT_OUTPUT, "output must end in .json")
    parent = p.parent if str(p.parent) else Path(".")
    if not parent.is_dir():
        raise CliError(EXIT_OUTPUT, "output directory does not exist")
    if not os.access(parent, os.W_OK):
        raise CliError(EXIT_OUTPUT, "output directory is not writable")
    if p.is_symlink() or (p.exists() and not p.is_file()):
        raise CliError(EXIT_OUTPUT, "output must be a regular file path")
    if p.resolve() == input_path:
        raise CliError(EXIT_OUTPUT, "output must differ from input")
    if p.exists() and not overwrite:
        raise CliError(EXIT_OUTPUT, "output exists; pass --overwrite to replace it")
    return p


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_manifest(path):
    try:
        manifest = json.loads(Path(path).read_text())
        assert re.fullmatch(r"[0-9a-f]{40}", manifest["revision"])
        assert manifest["files"]
        return manifest
    except Exception as exc:
        raise CliError(EXIT_MODEL, f"model manifest unreadable: {type(exc).__name__}") from exc


def verify_model_dir(model_dir, manifest):
    """Every pinned file must exist with the exact size and sha256: weights are unpickled."""
    root = Path(model_dir)
    if not root.is_dir():
        raise CliError(EXIT_MODEL, "model directory is missing; run the model fetch step")
    for entry in manifest["files"]:
        f = root / entry["path"]
        if f.is_symlink() or not f.is_file():
            raise CliError(EXIT_MODEL, f"model file missing: {entry['path']}")
        if f.stat().st_size != entry["size"] or sha256_file(f) != entry["sha256"]:
            raise CliError(EXIT_MODEL, f"model file failed verification: {entry['path']}")


# --------------------------------------------------------------------------- lock and VRAM

class GpuLock:
    """Non-blocking exclusive flock on the existing shared admission file."""

    def __init__(self, path):
        self.path = path
        self.fd = None

    def __enter__(self):
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except OSError as exc:
            raise CliError(EXIT_LOCK, f"cannot open GPU admission lock: {exc.strerror}") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise CliError(EXIT_LOCK, "GPU admission lock is held by another job") from None
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None
        return False


def parse_free_mib(output):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 1 or not re.fullmatch(r"\d+", lines[0]):
        raise CliError(EXIT_VRAM, "VRAM probe must print exactly one integer (one visible GPU)")
    return int(lines[0])


def run_vram_command(argv):
    try:
        result = subprocess.run(argv, check=True, capture_output=True, text=True, timeout=10)
    except Exception as exc:
        raise CliError(EXIT_VRAM, f"VRAM probe failed: {type(exc).__name__}") from exc
    return result.stdout


def load_vram_command(text):
    try:
        argv = json.loads(text)
        assert isinstance(argv, list) and argv and all(isinstance(x, str) for x in argv)
    except Exception:
        raise CliError(EXIT_USAGE, "--vram-command must be a non-empty JSON string array") from None
    return argv


# --------------------------------------------------------------------------- audio and inference

def probe_duration_av(path):
    import av  # lazy: pinned PyAV ships its own FFmpeg

    with av.open(str(path)) as container:
        if container.duration:
            return container.duration / av.time_base
        for stream in container.streams.audio:
            if stream.duration and stream.time_base:
                return float(stream.duration * stream.time_base)
    raise CliError(EXIT_INPUT, "input duration is unknown")


def decode_mono_16k(path, max_seconds):
    """Decode to mono float32 at 16 kHz, refusing more than max_seconds (+1s slack) of audio."""
    import av
    import numpy as np

    limit = int((max_seconds + 1) * SAMPLE_RATE)
    chunks, total = [], 0
    try:
        with av.open(str(path)) as container:
            stream = next(iter(container.streams.audio), None)
            if stream is None:
                raise CliError(EXIT_INPUT, "input has no audio stream")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)

            def take(frames):
                nonlocal total
                for frame in frames:
                    arr = frame.to_ndarray().reshape(-1)
                    total += arr.size
                    if total > limit:
                        raise CliError(EXIT_INPUT, "decoded audio exceeds the duration limit")
                    chunks.append(arr.astype("float32", copy=False))

            for frame in container.decode(stream):
                take(resampler.resample(frame))
            take(resampler.resample(None))
    except CliError:
        raise
    except Exception as exc:
        raise CliError(EXIT_INPUT, f"audio decode failed: {type(exc).__name__}") from exc
    if not chunks:
        raise CliError(EXIT_INPUT, "input decoded to no audio")
    return np.concatenate(chunks)


def pyannote_infer(model_dir, samples, options):
    """Run the offline pipeline on the GPU. Called only while the admission lock is held."""
    import importlib.metadata as md

    import torch
    from pyannote.audio import Pipeline

    if not torch.cuda.is_available():
        raise CliError(EXIT_INFER, "CUDA is not available in this container")
    _, total = torch.cuda.mem_get_info()
    if options["vram_cap_mib"]:
        torch.cuda.set_per_process_memory_fraction(min(1.0, options["vram_cap_mib"] * MIB / total))
    pipeline = Pipeline.from_pretrained(str(model_dir))
    if pipeline is None:
        raise CliError(EXIT_INFER, "pipeline failed to load from the model directory")
    pipeline.segmentation_batch_size = options["segmentation_batch_size"]
    pipeline.embedding_batch_size = options["embedding_batch_size"]
    pipeline.to(torch.device("cuda"))
    waveform = torch.from_numpy(samples).unsqueeze(0)
    with torch.no_grad():
        output = pipeline({"waveform": waveform, "sample_rate": SAMPLE_RATE})
    result = {
        "segments": [(t.start, t.end, s) for t, _, s in output.speaker_diarization.itertracks(yield_label=True)],
        "exclusive_segments": [
            (t.start, t.end, s) for t, _, s in output.exclusive_speaker_diarization.itertracks(yield_label=True)
        ],
        "pyannote_audio": md.version("pyannote.audio"),
        "peak_reserved_mib": round(torch.cuda.max_memory_reserved() / MIB, 1),
    }
    del pipeline, output, waveform
    gc.collect()
    torch.cuda.empty_cache()
    return result


def self_check():
    import importlib.metadata as md

    import av
    import jsonschema
    import torch
    import pyannote.audio  # noqa: F401

    print(json.dumps({
        "python": sys.version.split()[0],
        "torch": torch.__version__,
        "pyannote.audio": md.version("pyannote.audio"),
        "av": av.__version__,
        "jsonschema": jsonschema.__version__ if hasattr(jsonschema, "__version__") else md.version("jsonschema"),
    }))


# --------------------------------------------------------------------------- result

def normalise(raw, duration):
    """Anonymous labels by first appearance; times clamped to the audio and rounded to ms."""
    mapping = {}

    def label(name):
        if name not in mapping:
            mapping[name] = f"SPEAKER_{len(mapping):02d}"
        return mapping[name]

    def clean(items):
        out = []
        for start, end, name in sorted(items, key=lambda t: (t[0], t[1], str(t[2]))):
            s, e = round(max(0.0, float(start)), 3), round(min(float(end), duration), 3)
            if e > s:
                out.append({"start": s, "end": e, "speaker": label(name)})
        return out

    segments = clean(raw["segments"])
    exclusive = clean(raw["exclusive_segments"])
    return segments, exclusive, sorted(mapping.values())


def load_schema():
    return json.loads((HERE / "schema.json").read_text())


def validate_result(result, schema=None):
    import jsonschema

    try:
        jsonschema.Draft202012Validator(schema or load_schema()).validate(result)
    except jsonschema.ValidationError as exc:
        raise CliError(EXIT_SCHEMA, f"output failed schema validation at {list(exc.absolute_path)}") from None
    duration = result["input"]["duration_seconds"]
    for key in ("segments", "exclusive_segments"):
        for seg in result[key]:
            if not (0 <= seg["start"] < seg["end"] <= duration + 0.001):
                raise CliError(EXIT_SCHEMA, f"{key} has an out of range or empty segment")
            if seg["speaker"] not in result["speakers"]:
                raise CliError(EXIT_SCHEMA, f"{key} uses an undeclared speaker")


def write_json_atomic(path, result):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(result, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception as exc:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise CliError(EXIT_OUTPUT, f"cannot write output: {type(exc).__name__}") from exc


# --------------------------------------------------------------------------- orchestration

@dataclass
class Runtime:
    probe: Callable[[Path], float] = probe_duration_av
    decode: Callable[[Path, int], Any] = decode_mono_16k
    run_vram: Callable[[list], str] = run_vram_command
    infer: Callable[[Path, Any, dict], dict] = pyannote_infer
    clock: Callable[[], float] = time.monotonic


def run(args, rt):
    input_path, size, probed = validate_input(args.input, args.max_duration_seconds, args.max_bytes, rt.probe)
    vram_argv = load_vram_command(args.vram_command)

    if args.validate_only:
        samples = rt.decode(input_path, args.max_duration_seconds)
        print(json.dumps({"valid": True, "probed_seconds": round(probed, 3),
                          "decoded_seconds": round(len(samples) / SAMPLE_RATE, 3),
                          "max_duration_seconds": args.max_duration_seconds}))
        return EXIT_OK

    if not args.output:
        raise CliError(EXIT_USAGE, "--output is required unless --validate-only")
    output_path = validate_output(args.output, input_path, args.overwrite)
    manifest = load_manifest(args.manifest)
    verify_model_dir(args.model_dir, manifest)
    input_sha = sha256_file(input_path)

    started = rt.clock()
    with GpuLock(args.lock_file):
        log("admission lock acquired")
        free_before = parse_free_mib(rt.run_vram(vram_argv))
        if free_before < args.min_free_mib:
            raise CliError(EXIT_VRAM, f"free VRAM {free_before} MiB is below the {args.min_free_mib} MiB admission floor")
        samples = rt.decode(input_path, args.max_duration_seconds)
        decoded = len(samples) / SAMPLE_RATE
        if decoded > args.max_duration_seconds + 1:
            raise CliError(EXIT_INPUT, "decoded audio exceeds the duration limit")
        log(f"free VRAM {free_before} MiB, audio {decoded:.1f}s; running inference")
        try:
            raw = rt.infer(Path(args.model_dir), samples, {
                "vram_cap_mib": args.vram_cap_mib,
                "segmentation_batch_size": args.segmentation_batch_size,
                "embedding_batch_size": args.embedding_batch_size,
            })
        except CliError:
            raise
        except Exception as exc:
            raise CliError(EXIT_INFER, f"inference failed: {type(exc).__name__}: {str(exc)[:200]}") from exc
        try:
            free_after = parse_free_mib(rt.run_vram(vram_argv))
        except CliError:
            free_after = None
        segments, exclusive, speakers = normalise(raw, decoded)
        result = {
            "schema_version": SCHEMA_VERSION,
            "model": {"name": manifest["name"], "revision": manifest["revision"],
                      "pyannote_audio": raw["pyannote_audio"]},
            "input": {"sha256": input_sha, "size_bytes": size, "duration_seconds": round(decoded, 3)},
            "limits": {"max_duration_seconds": args.max_duration_seconds, "min_free_mib": args.min_free_mib,
                       "vram_cap_mib": args.vram_cap_mib},
            "speakers": speakers,
            "segments": segments,
            "exclusive_segments": exclusive,
            "run": {"preflight_free_mib": free_before, "post_free_mib": free_after,
                    "peak_reserved_mib": raw.get("peak_reserved_mib"),
                    "wall_seconds": round(rt.clock() - started, 2)},
        }
        validate_result(result)
        write_json_atomic(output_path, result)
        log(f"wrote {output_path.name}: {len(speakers)} speakers, {len(segments)} segments")
    return EXIT_OK


def _term(signum, _frame):
    raise SystemExit(128 + signum)  # unwinds the with-block, releasing the lock


def main(argv=None, rt=None):
    os.environ.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                       "PYANNOTE_METRICS_ENABLED": "false"})
    for key in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HF_ENDPOINT"):
        os.environ.pop(key, None)  # inference never needs, and never inherits, a token
    args = build_parser().parse_args(argv)
    if args.self_check:
        self_check()
        return EXIT_OK
    signal.signal(signal.SIGTERM, _term)
    if not args.input:
        log("error: --input is required")
        return EXIT_USAGE
    try:
        return run(args, rt or Runtime())
    except CliError as exc:
        log(f"error: {exc.message}")
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
