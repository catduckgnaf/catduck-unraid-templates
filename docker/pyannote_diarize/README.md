# pyannote Community-1 diarization (on demand)

A one-shot CLI that labels who spoke when. Each run is one `docker run --rm`: the container takes the shared GPU admission flock, checks free VRAM, runs pyannote.audio on one audio file, writes one JSON file, releases the lock and exits. Nothing stays resident. This is a build artifact only; it has not been deployed or run on a GPU.

- Model: `pyannote/speaker-diarization-community-1`, revision `3533c8cf8e369892e6b79ff1bf80f7b0286a54ee` (gated, CC-BY-4.0). Every file's size and sha256 is pinned in `model-manifest.json`.
- Stack: `pytorch/pytorch@sha256:dab81780…ed69` (2.8.0, CUDA 12.6, Python 3.11), `pyannote.audio==4.2.0`, PyAV `18.1.1`, plus a hash-locked transitive set in `requirements.lock.txt` (installed with `--require-hashes --no-deps`). `torchcodec` is deliberately not installed; PyAV decodes and the pipeline receives a waveform.
- Output labels are anonymous (`SPEAKER_00`, `SPEAKER_01`, in order of first appearance). No identities, embeddings or transcripts are produced.

## Files

| File | Purpose |
| --- | --- |
| `diarize.py` | The CLI (runs inside the container). `--help` lists every flag and exit code. |
| `run-diarize.sh` | Host launcher: prelaunch VRAM check, then `docker run --rm`. `--help` lists its environment. |
| `fetch_model.py` | One-time gated model download, token on stdin only. Standard library only. |
| `model-manifest.json` | Pinned revision, sizes and sha256 of the five model files. |
| `schema.json` | JSON Schema (2020-12) every result is validated against before it is written. |
| `fixtures/` | pyannote.audio 4.2.0's own `sample.wav` (30.0 s, 16 kHz mono) and `sample.rttm` (two speakers, `speaker90` and `speaker91`; MIT licensed upstream). |
| `test_diarize.py` | Offline tests: no GPU, network, torch or weights. |

## Safety properties

- **One invocation at a time.** The CLI takes a non-blocking exclusive `flock` on the existing shared lock file (`/mnt/user/appdata/gpu-admission.lock`, mounted at `/run/gpu-admission.lock`, the same file LightOnOCR uses). A held lock exits 11 immediately; it never waits and never creates the file. The lock is held from before the VRAM check until after the output is written, and is released on any exit including SIGTERM. The launcher also uses a fixed container name, so a second `docker run` fails fast.
- **VRAM.** The launcher checks free VRAM before starting Docker, and the CLI checks again under the lock. Below `MIN_FREE_MIB` (default 5500) it exits 12. 5500 is an admission floor, not an in-flight minimum: LightOnOCR used about 2,815 MiB beyond that at the same baseline, and this job's own peak is unmeasured. The CLI caps its CUDA allocator at 4096 MiB (`--vram-cap-mib`) and uses batch size 8 instead of the pipeline's 32. Both are untuned guesses for Homelab to measure.
- **Duration cap.** Default 1800 s (30 minutes), enforced three ways: the container-reported duration, the decoded sample count (limit plus 1 s), and a parser ceiling of 3600 s. Raising the cap needs `--max-duration-seconds`; do not run a file over 60 minutes unless a measured shorter run showed it fits.
- **Input read-only.** Mounted `:ro` in a separate directory from the output. The CLI opens it only for reading, rejects symlinks, empty files, unknown extensions and files over 1 GiB, and records its sha256. The output is written to a temp file in the output directory and renamed into place; an existing output is refused without `--overwrite`.
- **No network or token at run time.** `--network none`, `HF_HUB_OFFLINE=1`, token variables scrubbed. The model directory is verified file by file (size and sha256) before the lock is taken, because the weights are unpickled.
- Container: read-only root, `--cap-drop ALL`, `no-new-privileges`, non-root user, 256 PIDs, 12 GB RAM limit, 1 GB noexec tmpfs, 2400 s wall clock timeout. No Docker socket, no `--privileged`.

## Build and pin the image

CI (`.github/workflows/pyannote-diarize-image.yml`) builds the image on every PR touching this directory and runs `--help`, `--self-check` and a CPU decode of the fixture with the network off. To publish, run the workflow by hand with `publish` set; it pushes only `sha-<commit>` and prints `DIARIZE_IMAGE=ghcr.io/catduckgnaf/pyannote-diarize@sha256:…` in the job summary. Use that digest reference; never a tag.

Refresh the lock deliberately (needs `uv`; re-review the diff):

```sh
cd docker/pyannote_diarize
uv pip compile requirements.in -c torch-constraints.txt --python-version 3.11 \
  --python-platform x86_64-manylinux_2_28 --generate-hashes --no-build \
  --no-emit-package torch --no-emit-package torchaudio --no-emit-package torchcodec \
  --no-emit-package triton $(sed -n 's/^\(nvidia-[a-z0-9-]*\)==.*/--no-emit-package \1/p' requirements.lock.txt) \
  -o requirements.lock.txt
```

## Secure model cache setup (once, on the host)

The model is gated. Accept its conditions once with the Hugging Face account that owns the token: https://huggingface.co/pyannote/speaker-diarization-community-1. The token lives only in Vaultwarden (item `huggingface.co`, read-only token, stored in the item notes). It travels over a pipe on stdin: never argv, environment, a file, a Docker layer or a log.

On the host that has the unlocked `bw` CLI and Python 3 (the fetch needs no third-party packages):

```sh
cd docker/pyannote_diarize          # a checkout of the commit you are deploying
bw-secret huggingface.co notes | python3 fetch_model.py --token-stdin \
  --dest /mnt/user/appdata/pyannote/models/pyannote-speaker-diarization-community-1
```

If the token is in the item's password field instead, use `bw-secret huggingface.co password`. Do not run with `set -x`, and do not use `bw get` into a variable that is echoed.

What the script does:

1. Reads the token from stdin and checks its shape. It takes no `--token` flag and never reads the environment.
2. Downloads the five manifest files at the pinned commit to a private staging directory beside the destination. The token goes only to `huggingface.co`; a redirect to a CDN host is followed without the `Authorization` header, and non-https redirects are refused.
3. Verifies size and sha256 of every file against `model-manifest.json`. Any mismatch deletes the staging directory and leaves nothing behind.
4. Marks the files read-only (`0444`) and renames the directory into place, so the cache is either complete and verified or absent. Rerunning on a verified directory downloads nothing. A directory that exists but does not verify is never overwritten; move it aside first.

Activation is the mount in `run-diarize.sh`: `DIARIZE_MODEL_DIR` is mounted read-only at `/models/pyannote-speaker-diarization-community-1`. The CLI re-verifies it on every run. To change the model revision, edit `model-manifest.json` in a reviewed commit, rebuild the image, and fetch to a new directory.

Rollback: delete the model directory (only data under `/mnt/user/appdata/pyannote/`); revoke the token in Hugging Face if it was ever exposed. No Unraid template, service or existing container is touched.

## Running it

```sh
export DIARIZE_IMAGE=ghcr.io/catduckgnaf/pyannote-diarize@sha256:<from CI summary>
export DIARIZE_MODEL_DIR=/mnt/user/appdata/pyannote/models/pyannote-speaker-diarization-community-1
export GPU_LOCK_FILE=/mnt/user/appdata/gpu-admission.lock
export NVIDIA_GPU_UUID=GPU-…          # nvidia-smi -L; the same GPU L2, Kokoro and LightOnOCR use
sh run-diarize.sh --input /path/to/clip.wav --output /path/to/results/clip.json
```

Put the output in a directory that does not contain the input. Pass extra CLI flags after `--`, for example `-- --max-duration-seconds 600`. `--validate-only` decodes the input on CPU with no lock, model or GPU, which is a safe first check of a candidate file.

Exit codes: 0 ok; 2 usage or config; 10 input rejected; 11 lock held; 12 free VRAM below the floor; 13 model cache missing or failed verification; 14 inference failed; 15 output failed schema validation; 16 output could not be written; 124 wall-clock timeout.

## Output

```json
{
  "schema_version": 1,
  "model": {"name": "pyannote/speaker-diarization-community-1", "revision": "3533c8cf…", "pyannote_audio": "4.2.0"},
  "input": {"sha256": "…", "size_bytes": 960104, "duration_seconds": 30.0},
  "limits": {"max_duration_seconds": 1800, "min_free_mib": 5500, "vram_cap_mib": 4096},
  "speakers": ["SPEAKER_00", "SPEAKER_01"],
  "segments": [{"start": 6.69, "end": 7.12, "speaker": "SPEAKER_00"}],
  "exclusive_segments": [{"start": 6.69, "end": 7.12, "speaker": "SPEAKER_00"}],
  "run": {"preflight_free_mib": 5514, "post_free_mib": 5520, "peak_reserved_mib": 2100.0, "wall_seconds": 41.2}
}
```

`segments` may overlap between speakers; `exclusive_segments` never do (use them to line up with transcript timestamps). Times are seconds, rounded to milliseconds, clamped to the audio. `run` carries the numbers Homelab needs to size the job.

## Suggested first measurement (Homelab)

1. `--validate-only` on the fixture, then a candidate file, to confirm decode and duration.
2. Run `fixtures/sample.wav` (30 s, ground truth two speakers in `sample.rttm`). Expect two speakers, with turn boundaries near the RTTM. Record `peak_reserved_mib`, `post_free_mib` and `wall_seconds`, and watch `nvidia-smi` from outside while it runs.
3. Choose a real fixture of a few minutes, then step up the duration. Do not run a file over 60 minutes unless the earlier runs show a safe peak.
4. Confirm the lock: while a run is going, start a second `run-diarize.sh`; it must exit 11 (or fail on the container name) and L2, Kokoro and LightOnOCR must be untouched.

## Tests

```sh
python3 -m pip install jsonschema==4.26.0
python3 -m unittest discover -s docker/pyannote_diarize -p 'test_*.py'
```

They cover `--help`, input and output validation, the duration cap boundary, the schema (valid and invalid results), lock contention (in process and against a real second process), lock held during inference and released after failure, low VRAM rejection at 5499 versus 5500, model tamper detection, token handling and redirects in `fetch_model.py`, pinning of the Dockerfile and lock files, and the launcher's `docker run` arguments with a fake `docker`. GPU inference itself is not covered here.
