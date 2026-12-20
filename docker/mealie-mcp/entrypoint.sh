#!/bin/bash
# Entrypoint for the opt-in Mealie MCP add-on image.
#
# MEALIE_MCP_ENABLE unset or anything other than the exact string "true": exec the stock Mealie entrypoint at
# once, so the container is plain Mealie and nothing listens on the MCP port.
#
# MEALIE_MCP_ENABLE=true: start the upstream MCP server in the background (as PUID:PGID, never root), then exec
# Mealie so Mealie stays the main process and receives the signals. Nothing here may stop Mealie from starting,
# so there is no `set -e` and every add-on problem prints one error line and falls back to stock Mealie.
#
# The API key is never printed and is not passed on a command line.

# The MCP variables are exported inside the launch subshell only, so the "modified in a subshell" notes are expected.
# shellcheck disable=SC2030,SC2031
RUN_SH=/app/run.sh
MCP_BIN=/opt/mealie-mcp/bin/mealie-mcp-server

log() { printf '[mealie-mcp] %s\n' "$*"; }
err() { printf '[mealie-mcp] ERROR: %s\n' "$*" >&2; }

is_uint() { case "$1" in '' | *[!0-9]*) return 1 ;; *) return 0 ;; esac; }

# Drop everything except the few variables the interpreter needs, so the MCP server cannot see Mealie's
# database or SMTP secrets or the raw key variable. Runs inside the launch subshell only.
scrub_env() {
    local v
    for v in $(compgen -e); do
        case "$v" in
            PATH | LANG | LANGUAGE | LC_* | TZ | SSL_CERT_FILE | SSL_CERT_DIR) ;;
            *) unset "$v" 2>/dev/null ;;
        esac
    done
}

# Background supervisor: wait for Mealie's API, run the MCP server, restart it with a growing delay if it exits.
supervise_mcp() {
    local uid="$1" gid="$2" base_url="$3" port="$4" ai_import="$5" key="$6"
    local delay=2 started rc
    # Optional server instructions, passed through to the upstream variables of the same name (see PATCHES.md).
    # Read them before scrub_env wipes the environment; the text may be multi-line.
    local instructions="${MEALIE_MCP_INSTRUCTIONS-}" instructions_file="${MEALIE_MCP_INSTRUCTIONS_FILE-}"
    unset MEALIE_MCP_API_KEY
    log "waiting for Mealie at ${base_url} before starting the MCP server"
    until curl -fsS -o /dev/null --max-time 5 "${base_url%/}/api/app/about" 2>/dev/null; do
        sleep 2
    done
    while true; do
        started=$SECONDS
        log "starting MCP server on port ${port} (Streamable HTTP at /mcp), AI import ${ai_import}"
        (
            scrub_env
            export MEALIE_BASE_URL="$base_url" MEALIE_API_KEY="$key" MCP_TRANSPORT=streamable-http \
                MCP_HOST=0.0.0.0 MCP_PORT="$port" MEALIE_ENABLE_AI_IMPORT="$ai_import" \
                HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
            if [ -n "$instructions" ]; then export MEALIE_MCP_INSTRUCTIONS="$instructions"; fi
            if [ -n "$instructions_file" ]; then export MEALIE_MCP_INSTRUCTIONS_FILE="$instructions_file"; fi
            cd /tmp || exit 1
            if [ "$(id -u)" = 0 ]; then
                exec gosu "${uid}:${gid}" "$MCP_BIN"
            fi
            exec "$MCP_BIN"
        )
        rc=$?
        if [ $((SECONDS - started)) -ge 120 ]; then delay=2; fi
        log "MCP server exited with status ${rc}; restarting in ${delay}s"
        sleep "$delay"
        delay=$((delay * 2))
        if [ "$delay" -gt 60 ]; then delay=60; fi
    done
}

# Returns non-zero (after printing why) when the MCP server will not be started. Never exits.
start_mcp() {
    local key="${MEALIE_MCP_API_KEY:-}" key_file="${MEALIE_MCP_API_KEY_FILE:-}"
    local uid="${PUID:-911}" gid="${PGID:-911}" port="${MEALIE_MCP_PORT:-8765}"
    local base_url="${MEALIE_MCP_BASE_URL:-http://127.0.0.1:${API_PORT:-9000}}"
    local ai_import
    ai_import="$(printf '%s' "${MEALIE_MCP_ENABLE_AI_IMPORT:-false}" | tr '[:upper:]' '[:lower:]')"

    if [ -n "$key_file" ]; then
        if [ ! -f "$key_file" ] || [ ! -r "$key_file" ]; then
            err "MEALIE_MCP_API_KEY_FILE must point to a readable file; starting Mealie without the MCP server."
            return 1
        fi
        if ! key="$(cat -- "$key_file" 2>/dev/null)"; then
            err "Unable to read the file named by MEALIE_MCP_API_KEY_FILE; starting Mealie without the MCP server."
            return 1
        fi
    fi
    key="$(printf '%s' "$key" | tr -d '[:space:]')"
    if [ -z "$key" ]; then
        err "MEALIE_MCP_ENABLE=true but MEALIE_MCP_API_KEY (or MEALIE_MCP_API_KEY_FILE) is not set; starting Mealie without the MCP server. Create an API token in Mealie (user profile, API Tokens), set it, and restart the container."
        return 1
    fi
    if ! is_uint "$uid" || ! is_uint "$gid"; then
        err "PUID and PGID must be numbers; starting Mealie without the MCP server."
        return 1
    fi
    if ! is_uint "$port" || [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
        err "MEALIE_MCP_PORT must be a number from 1 to 65535; starting Mealie without the MCP server."
        return 1
    fi
    if [ "$port" = "${API_PORT:-9000}" ]; then
        err "MEALIE_MCP_PORT must differ from Mealie's own port ${API_PORT:-9000}; starting Mealie without the MCP server."
        return 1
    fi
    case "$ai_import" in
        true | false) ;;
        *)
            err "MEALIE_MCP_ENABLE_AI_IMPORT must be true or false; using false."
            ai_import=false
            ;;
    esac
    if [ -n "${MEALIE_MCP_INSTRUCTIONS_FILE:-}" ] && [ ! -f "$MEALIE_MCP_INSTRUCTIONS_FILE" ]; then
        # Upstream refuses to start on an unreadable instructions file and the supervisor keeps retrying, so Mealie
        # stays up and the MCP port stays closed; say why here as well. (Readability by PUID is upstream's check.)
        err "MEALIE_MCP_INSTRUCTIONS_FILE does not name a file; the MCP server will not start until it does."
    fi
    if [ ! -x "$MCP_BIN" ] || ! command -v gosu >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1; then
        err "The MCP server, gosu or curl is missing from this image; starting Mealie without the MCP server."
        return 1
    fi

    supervise_mcp "$uid" "$gid" "$base_url" "$port" "$ai_import" "$key" </dev/null &
    # Mealie has no use for the token variable.
    unset MEALIE_MCP_API_KEY
    return 0
}

if [ "${MEALIE_MCP_ENABLE:-}" = "true" ]; then
    start_mcp
fi

exec "$RUN_SH" "$@"
