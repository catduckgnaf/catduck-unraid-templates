#!/usr/bin/env bash
# Does an upstream inferzero release already contain the local patches (PATCHES.md)?
#   check-upstream-patches.sh <release tag or git ref>      e.g. 2026.12.01.01, or main
# Reads the files straight from github.com/rizagp/inferzero; needs curl. Exit 0: every patch is upstream.
set -euo pipefail
ref="${1:?usage: check-upstream-patches.sh <release tag or git ref>}"
base="https://raw.githubusercontent.com/rizagp/inferzero/${ref}"
missing=0
check() {  # name, file, marker
  local body
  if ! body="$(curl -fsSL "${base}/$2")"; then
    echo "cannot read $2 at ${ref} (wrong tag, or the file moved: check by hand)"; missing=1; return
  fi
  if grep -q -- "$3" <<<"$body"; then echo "upstream has it : $1"; else echo "missing         : $1   ($3 not in $2)"; missing=1; fi
}
check "tool-call constraint memo"   tools/tool_constraint.h        "class Step"
check "GPU order (ARC_GPU_ORDER)"   zero/clrt.h                    "ARC_GPU_ORDER"
check "attention on the first GPUs" zero/mgpu/engine_tp_shard.h    "ARC_TP_ATT_KVSPLIT"
if [ "$missing" -eq 0 ]; then
  echo "All three are upstream at ${ref}: drop the patched serverz path (PATCHES.md, 'All three present')."
else
  echo "Not all upstream at ${ref}: keep the current image and binary, or patch again (PATCHES.md, 'Some or all missing')."
fi
exit "$missing"
