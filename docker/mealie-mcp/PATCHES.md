# mealie-mcp: what this image adds to Mealie

`ghcr.io/catduckgnaf/mealie-mcp` is the official [Mealie](https://github.com/mealie-recipes/mealie) image with one
opt-in add-on: the [rldiao/mealie-mcp-server](https://github.com/rldiao/mealie-mcp-server) MCP server (MIT, not
affiliated). With the add-on off, which is the default, the container is plain Mealie.

Tags follow the base image: `latest` is built on `ghcr.io/mealie-recipes/mealie:latest` and `nightly` on
`ghcr.io/mealie-recipes/mealie:nightly`. The Mealie template (`templates/mealie.xml`) installs this image.

## What is added

| Path | What |
| :--- | :--- |
| `/opt/mealie-mcp` | A separate Python 3.12 venv with the upstream server and its locked dependencies (`uv sync --frozen --no-dev` from the upstream `uv.lock`). |
| `/opt/mealie-mcp-python` | The uv-managed Python 3.12 that venv uses. Upstream needs 3.12 or newer and its lockfile is built for 3.12; Mealie's own interpreter is 3.14. |
| `/licenses/mealie-mcp-server-LICENSE` | Upstream's MIT license. |
| `/usr/local/bin/mealie-mcp-entrypoint` | The new `ENTRYPOINT` (`docker/mealie-mcp/entrypoint.sh`). |

Mealie's own `/opt/mealie` venv, `/app` and its entrypoint `/app/run.sh` are not changed, and Mealie stays the
process that receives signals.

## What the entrypoint does

- `MEALIE_MCP_ENABLE` is anything but the exact string `true`: it runs `/app/run.sh` with the original arguments.
  Nothing listens on 8765.
- `MEALIE_MCP_ENABLE=true`: it needs `MEALIE_MCP_API_KEY` (or `MEALIE_MCP_API_KEY_FILE`, a path to a file holding
  the token, as in Mealie's own secrets pattern). Without one it prints an error line and starts stock Mealie.
  Otherwise it starts the MCP server in the background as `PUID:PGID` (default `911:911`, never root) once
  `http://127.0.0.1:9000/api/app/about` answers, restarts it with a backoff (2 s, doubling to 60 s) if it exits, and
  then `exec`s `/app/run.sh`.
- The token is never printed. The MCP server gets a scrubbed environment, so it sees none of Mealie's database or
  SMTP settings.

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `MEALIE_MCP_ENABLE` | unset | `true` turns the add-on on. |
| `MEALIE_MCP_API_KEY` / `MEALIE_MCP_API_KEY_FILE` | none | Mealie API token the MCP acts as. Create it in Mealie under your user profile, API Tokens. |
| `MEALIE_MCP_PORT` | `8765` | Port the MCP server listens on inside the container. |
| `MEALIE_MCP_BASE_URL` | `http://127.0.0.1:9000` | Mealie URL the MCP server calls. In-container loopback is right here. |
| `MEALIE_MCP_ENABLE_AI_IMPORT` | `false` | Passed to upstream as `MEALIE_ENABLE_AI_IMPORT`. |

The endpoint is Streamable HTTP at `/mcp`. The upstream server has no login of its own: anyone who can reach the
port acts as the token's user. Keep it on the LAN or behind a reverse proxy with a secret path and an IP allowlist.

## Build inputs

`BASE_TAG` (default `latest`) picks the Mealie image. `MEALIE_MCP_REF` is an upstream commit SHA or tag; the
workflow resolves upstream `main` to a SHA. The image labels record the inputs
(`net.catduck.mealie-mcp.base-digest`, `.base-tag`, `.mcp-ref`); the daily run compares them with the current Mealie
digest and upstream commit and rebuilds only when one changed.

## Notes

- The image is `linux/amd64` only. The Mealie base also ships `arm64`, but building it needs emulation and the smoke
  test cannot run it on the CI runner, so it is not published.
- Upstream checks its token against Mealie when it starts and exits if Mealie rejects it. A wrong token therefore
  shows as repeated restarts in the log, and Mealie keeps running.
- The smoke test (`.github/scripts/smoke_mealie_mcp.py`) runs in the image workflow before any tag is pushed.
