#!/bin/sh
# tally client installer: puts `tally-agent` and `tally-tui` on this machine and points them at your tally server.
#
#   curl -fsSL http://<your-tally-server>:8420/install.sh | sh
#
# Environment (all optional):
#   TALLY_URL          server base URL; defaults to the one you are prompted for
#   TALLY_API_TOKEN    your personal token (web UI: Settings → API tokens) or the shared key; prompted for if unset
#   TALLY_AGENT_MODEL  Ollama model (default gemma4:e4b-it-qat)
#   TALLY_INSTALL_BIN  where tally-tui goes (default ~/.local/bin)
#   TALLY_MCP_ONLY     1 installs only the adapter; no token prompt, TUI, model or local config changes
set -eu

say()  { printf '%s\n' "$*" >&2; }
die()  { say "error: $*"; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------- where is the server?
if [ -z "${TALLY_URL:-}" ]; then
  if [ -t 0 ] || [ -r /dev/tty ]; then
    printf 'tally server URL (e.g. http://myserver:8420): ' >&2
    read -r TALLY_URL < /dev/tty
  else
    die "set TALLY_URL=http://<server>:8420 and re-run"
  fi
fi
TALLY_URL=$(printf '%s' "$TALLY_URL" | sed 's:/*$::')
say "server: $TALLY_URL"
curl -fsS "$TALLY_URL/healthz" >/dev/null || die "cannot reach $TALLY_URL/healthz — are you on the tailnet?"

# ---------------------------------------------------------------- platform
os=$(uname -s); arch=$(uname -m)
case "$os" in
  Darwin) ost=apple-darwin ;;
  Linux)  ost=unknown-linux-gnu ;;
  *) die "unsupported OS: $os" ;;
esac
case "$arch" in
  arm64|aarch64) archt=aarch64 ;;
  x86_64|amd64)  archt=x86_64 ;;
  *) die "unsupported architecture: $arch" ;;
esac
target="$archt-$ost"

# ---------------------------------------------------------------- manifest
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
curl -fsS "$TALLY_URL/dist/manifest.json" -o "$tmp/manifest.json" || die "no client release is published on this server (ask the admin to run 'make publish')"
# One key/value per line regardless of how the JSON was formatted.
tr ',{}' '\n\n\n' < "$tmp/manifest.json" > "$tmp/manifest.lines"
version=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$tmp/manifest.lines" | head -1)
wheel=$(grep -o '"tally_agent-[^"]*\.whl"' "$tmp/manifest.lines" | head -1 | tr -d '"')
tui=$(grep -o "\"tally-tui-[^\"]*-$target\"" "$tmp/manifest.lines" | head -1 | tr -d '"')
[ -n "$wheel" ] || die "manifest has no tally-agent wheel"
[ -n "$tui" ] || say "note: no tally-tui build for $target on the server; installing the agent only"
say "release: $version"

sha_of() {
  if have sha256sum; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi
}
expected_sha() {  # manifest entry for a file name -> sha256 (entries are sequential: name line, then its sha256 line)
  awk -v f="\"$1\"" 'index($0, f) {found=1; next} found && /"sha256"/ {sub(/.*"sha256": *"/, ""); sub(/".*/, ""); print; exit}' "$tmp/manifest.lines"
}
fetch() {
  curl -fsS "$TALLY_URL/dist/$1" -o "$tmp/$1" || die "download failed: $1"
  want=$(expected_sha "$1"); got=$(sha_of "$tmp/$1")
  [ "$want" = "$got" ] || die "checksum mismatch for $1 (expected $want, got $got)"
}

# ---------------------------------------------------------------- uv + agent
if ! have uv; then
  say "installing uv (https://astral.sh/uv) ..."
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
  export PATH="$HOME/.local/bin:$PATH"
  have uv || die "uv was installed but is not on PATH; open a new shell and re-run"
fi
fetch "$wheel"
say "installing tally-agent ..."
uv tool install --force --quiet "$tmp/$wheel"
toolbin=$(uv tool dir --bin 2>/dev/null || printf '%s' "$HOME/.local/bin")
export PATH="$toolbin:$PATH"
have tally-agent || die "tally-agent installed to $toolbin but not found on PATH"

if [ "${TALLY_MCP_ONLY:-0}" = 1 ]; then
  tally-agent mcp --help >/dev/null 2>&1 || die "this published client has no MCP adapter; ask the operator to run make publish from the current checkout, then re-run this installer"
  say "MCP adapter installed. Create a connection in Settings → Agent connections and copy its MCP configuration."
  exit 0
fi

# ---------------------------------------------------------------- tui
bin="${TALLY_INSTALL_BIN:-$HOME/.local/bin}"
if [ -n "$tui" ]; then
  fetch "$tui"
  mkdir -p "$bin"
  install -m 755 "$tmp/$tui" "$bin/tally-tui"
  say "installed $bin/tally-tui"
fi

# ---------------------------------------------------------------- config
cfgdir="${XDG_CONFIG_HOME:-$HOME/.config}/tally"
mkdir -p "$cfgdir"
if [ -z "${TALLY_API_TOKEN:-}" ]; then
  if [ -f "$cfgdir/env" ] && grep -q '^TALLY_API_TOKEN=' "$cfgdir/env"; then
    TALLY_API_TOKEN=$(sed -n 's/^TALLY_API_TOKEN=//p' "$cfgdir/env" | head -1)
  elif [ -t 0 ] || [ -r /dev/tty ]; then
    printf 'tally API token (Settings → API tokens in the web UI, or the shared key): ' >&2
    stty -echo < /dev/tty 2>/dev/null || true
    read -r TALLY_API_TOKEN < /dev/tty
    stty echo < /dev/tty 2>/dev/null || true
    printf '\n' >&2
  else
    die "set TALLY_API_TOKEN and re-run"
  fi
fi
umask 077
cat > "$cfgdir/env" <<CFG
# written by the tally installer ($(date -u +%Y-%m-%dT%H:%MZ)); edit freely
TALLY_URL=$TALLY_URL
TALLY_API_TOKEN=$TALLY_API_TOKEN
TALLY_AGENT_MODEL=${TALLY_AGENT_MODEL:-gemma4:e4b-it-qat}
CFG
say "wrote $cfgdir/env"

# ---------------------------------------------------------------- ollama
model=${TALLY_AGENT_MODEL:-gemma4:e4b-it-qat}
if have ollama; then
  if ollama list 2>/dev/null | grep -q "^$model"; then
    say "ollama: $model already pulled"
  else
    say "ollama: pulling $model (a few GB, one time) ..."
    ollama pull "$model" || say "warning: could not pull $model; run 'ollama pull $model' later"
  fi
else
  say "note: Ollama is not installed. Get it from https://ollama.com, then run: ollama pull $model"
fi

# ---------------------------------------------------------------- verify
say ""
say "tally-agent $(tally-agent --version 2>/dev/null | awk '{print $2}') installed; checking the server ..."
if out=$(tally-agent tool current_date 2>&1); then
  say "connected: server date is $out"
else
  say "warning: could not talk to the server: $out"
fi
say ""
say "Done. Run 'tally-tui' to chat, or 'tally-agent ask \"what is my net worth?\"'."
for d in "$toolbin" "$bin"; do
  case ":$PATH:" in *":$d:"*) ;; *) say "note: add $d to your PATH (e.g. in ~/.zshrc: export PATH=\"$d:\$PATH\")" ;; esac
done
