#!/usr/bin/env python3
"""Offline, on-demand speaker diarization CLI."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

MIN_FREE_MIB = 5500
MAX_DURATION_SECONDS = 60
MODEL_DIR = "/models/community-1"
LOCK_PATH = "/run/gpu-admission.lock"


class DiarizeError(RuntimeError):
    """Expected safe-to-report failure."""


def acquire_lock(handle, blocking=True):
    flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
    fcntl.flock(handle.fileno(), flags)


@contextlib.contextmanager
def admission_lock(path):
    # The caller must bind the existing host lock; do not create a private lock.
    try:
        handle = open(path, "r+", encoding="utf-8")
    except OSError as exc:
        raise DiarizeError("cannot open the mounted GPU admission lock") from exc
    try:
        acquire_lock(handle)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def check_vram(free_mib, minimum=MIN_FREE_MIB):
    if free_mib < minimum:
        raise DiarizeError(
            f"insufficient free VRAM: {free_mib} MiB available; "
            f"need at least {minimum} MiB"
        )
    return free_mib


def query_free_vram():
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            check=True, capture_output=True, text=True, timeout=10,
        )
        values = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if len(values) != 1:
            raise ValueError
        return int(values[0])
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise DiarizeError("could not read free VRAM for the selected GPU") from exc


def audio_duration(path):
    try:
        import soundfile
        return float(soundfile.info(path).duration)
    except (OSError, RuntimeError, ValueError) as exc:
        raise DiarizeError("could not inspect the input audio") from exc


def format_turns(turns):
    names = {}
    formatted = []
    for start, end, label in turns:
        if label not in names:
            names[label] = f"speaker_{len(names) + 1}"
        formatted.append({"start": round(float(start), 3),
                          "end": round(float(end), 3),
                          "speaker": names[label]})
    return {"turns": formatted}


def run_pipeline(audio, model_dir=MODEL_DIR):
    import torch
    from pyannote.audio import Pipeline

    pipeline = Pipeline.from_pretrained(model_dir)
    if pipeline is None:
        raise DiarizeError("the local Community-1 model cache is incomplete")
    try:
        pipeline.to(torch.device("cuda"))
        output = pipeline(audio)
        return format_turns(
            (turn.start, turn.end, speaker)
            for turn, _, speaker in output.speaker_diarization.itertracks(yield_label=True)
        )
    finally:
        if "output" in locals():
            del output
        del pipeline
        import gc
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.empty_cache()


def main(argv=None, deps=None):
    parser = argparse.ArgumentParser(prog="diarize", description="Offline pyannote Community-1 speaker turns")
    parser.add_argument("audio", help="audio file mounted into the container")
    args = parser.parse_args(argv)
    dependencies = deps or {}
    lock_path = dependencies.get("lock_path", os.environ.get("GPU_ADMISSION_LOCK", LOCK_PATH))
    vram_probe = dependencies.get("vram", query_free_vram)
    runner = dependencies.get("runner", run_pipeline)
    duration_probe = dependencies.get("duration", audio_duration)

    try:
        if not Path(args.audio).is_file():
            raise DiarizeError("input audio file does not exist")
        duration = duration_probe(args.audio)
        if duration > MAX_DURATION_SECONDS:
            raise DiarizeError(
                f"audio is {duration:.1f}s; limit is {MAX_DURATION_SECONDS}s "
                "until a tested chunking and speaker-reconciliation plan exists"
            )
        with admission_lock(lock_path):
            check_vram(vram_probe())
            result = runner(args.audio, MODEL_DIR)
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except DiarizeError as exc:
        print(f"diarize: {exc}", file=sys.stderr)
        return 2
    except Exception:
        # Never echo arbitrary exception text to stdout/stderr: it can contain secrets.
        print("diarize: inference failed; details suppressed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
