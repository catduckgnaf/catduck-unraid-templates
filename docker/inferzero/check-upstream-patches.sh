#!/usr/bin/env bash
# Does an upstream inferzero release already contain the local patches (PATCHES.md)?
#   check-upstream-patches.sh <release tag or git ref>      e.g. 2026.12.01.01, or main
# Reads the files straight from github.com/rizagp/inferzero; needs curl. Exit 0: every patch is upstream.
set -euo pipefail
ref="${1:?usage: check-upstream-patches.sh <release tag or git ref>}"
base="https://raw.githubusercontent.com/rizagp/inferzero/${ref}"
missing=0
check() {  # name, then file marker pairs: upstream has the patch only when every file has its marker
  local name="$1" body gaps=()
  shift
  while [ "$#" -ge 2 ]; do
    if ! body="$(curl -fsSL "${base}/$1")"; then
      gaps+=("cannot read $1 (wrong tag, or the file moved: check by hand)")
    elif ! grep -q -- "$2" <<<"$body"; then
      gaps+=("$2 not in $1")
    fi
    shift 2
  done
  if [ "${#gaps[@]}" -eq 0 ]; then
    echo "upstream has it : ${name}"
  else
    local IFS=';'
    echo "missing         : ${name}   (${gaps[*]})"
    missing=1
  fi
}
check "tool-call constraint memo"   tools/tool_constraint.h        "class Step"
check "GPU order (ARC_GPU_ORDER)"   zero/clrt.h                    "ARC_GPU_ORDER"
check "attention on the first GPUs" zero/mgpu/engine_tp_shard.h    "ARC_TP_ATT_KVSPLIT" \
                                    zero/engine.h                  "tp_attn_idle"
if [ "$missing" -eq 0 ]; then
  echo "All three are upstream at ${ref}: drop the patched serverz path (PATCHES.md, 'All three present')."
else
  echo "Not all upstream at ${ref}: keep the current image and binary, or patch again (PATCHES.md, 'Some or all missing')."
fi
exit "$missing"
