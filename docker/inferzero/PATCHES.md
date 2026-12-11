# inferzero: local patches on Uranium

The `inferzero` container on Uranium runs the upstream release in this image with a patched `serverz` mounted over
it. This file says what the patches are, how to tell whether a new upstream release already has them, and what to do
either way.

Last checked: 2026-12-06. Release `2026.12.07.02` and `main` have all three patches (both files of the
attention patch included), so the next image update can follow "All three present" below. `2026.11.27.04`,
which the current patched binary was built from, has none of them.

## The patches

All three live on one branch: [`catduckgnaf/inferzero@b50-speedups`](https://github.com/catduckgnaf/inferzero/tree/b50-speedups),
one commit each, on top of upstream `main`. Upstream pull request: [rizagp/inferzero#107](https://github.com/rizagp/inferzero/pull/107).

| Patch | Files | Switch | Marker to look for | Measured on 3 x Arc Pro B50, 35B-A3B Q4_K_M |
| :--- | :--- | :--- | :--- | :--- |
| Tool-call constraint memo | `tools/tool_constraint.h`, `tools/server_chat.h` | on by default; `ARC_TOOL_PREFIX=0` turns it off | `class Step` in `tools/tool_constraint.h` | schema-heavy tool call 23 to 65 tok/s, same tokens |
| GPU order | `zero/clrt.h` | `ARC_GPU_ORDER=1,2,0` | `ARC_GPU_ORDER` in `zero/clrt.h` | lets the two x8 cards be GPU 0 and 1, the x4 card last |
| Attention on the first GPUs | `zero/mgpu/engine_tp_shard.h`, `zero/engine.h` | `ARC_TP_ATT_KVSPLIT=1` | `ARC_TP_ATT_KVSPLIT` in `zero/mgpu/engine_tp_shard.h` and `tp_attn_idle` in `zero/engine.h` (both must be present) | 123K-deep generation 44 to 56 tok/s, prompt 1,064 to 1,262 tok/s |

`ARC_TP_P2P=0` (sums through host memory, 65 to 72 tok/s here) is an upstream switch, not a patch.

## What the container needs

In `my-inferzero.xml` on Uranium:

- Path, read-only: `/mnt/user/appdata/inferzero/patched/serverz.kvsplit` over `/opt/inferzero/bin/serverz`.
- Variables: `ARC_GPU_ORDER=1,2,0`, `ARC_TP_ATT_KVSPLIT=1`, `ARC_TP_P2P=0`.
- Repository pinned by digest, so the image cannot change under the mounted binary.

The mounted binary was built from release `2026.11.27.04`. It must not run on top of any other release: the kernels
and web UI in the image belong to the release.

## When upstream publishes a release

Run the check against the new release tag:

```sh
docker/inferzero/check-upstream-patches.sh 2026.12.01.01
```

It prints, per patch, `upstream has it` or `missing`.

### All three present

No patching any more.

1. In the template, set the Repository to the new image.
2. Remove the "Patched serverz" path.
3. Keep the three `ARC_` variables: they are upstream switches now.
4. Apply, then check the load lines: `GPU 2 of 3: ... (not used here: the attention runs on the first GPUs)` and the
   links line showing GPU 0 at about 6 GB/s.
5. Delete `/mnt/user/appdata/inferzero/patched` and the `b50-speedups` branch when you are sure.

### Some or all missing

Patch again, against the new release:

1. Put the branch on the release: `git fetch upstream --tags`, then
   `git rebase --onto <release tag> $(git merge-base upstream/main b50-speedups) b50-speedups`
   (or cherry-pick only the commits whose marker is missing). Drop commits upstream already has.
2. Build `serverz` from that tree with the same compiler as the release (Ubuntu 24.04, g++ 13):
   `docker run --rm -v "$PWD":/src -w /src izbuild:local ./build.sh serverz runz` (`izbuild:local` is
   `ubuntu:24.04` plus `g++`; the tree on Uranium is `/mnt/cache/izbuild`).
3. Run `bin/test_tool_constraint <model.gguf> 24` (no GPU needed): it must end with `0 mismatches`.
4. Copy `bin/serverz` to `/mnt/user/appdata/inferzero/patched/serverz.<release>`, point the "Patched serverz" path
   at it, set the Repository to the new image, apply.
5. Check as above, then a tool call and a long prompt.

A variable whose patch is missing does nothing on an unpatched `serverz`; it is not an error.

### Not updating

Nothing to do. The digest pin keeps the image and the binary together.

## Rollback

Template backups on Uranium, newest first, in `/boot/config/plugins/dockerMan/templates-user/`:

- `my-inferzero.xml.bak-20261128-2005-pre-kvsplit` (tool memo + GPU order, attention whole)
- `my-inferzero.xml.bak-20261128-1925-pre-gpu-order` (tool memo only)
- `my-inferzero.xml.bak-20261128-1845-pre-q4-slots2-patched` (stock release, Q8, one slot)

Copy one over `my-inferzero.xml` and run
`/usr/local/emhttp/plugins/dynamix.docker.manager/scripts/rebuild_container inferzero`.
