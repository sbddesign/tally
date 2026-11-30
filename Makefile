.PHONY: sync test test-py test-rs lint fmt icons serve agent tui eval docker-build release publish

sync:
	uv sync --all-packages --all-extras

test: test-py test-rs

test-py:
	uv run pytest -q

test-rs:
	cd tui && cargo test --quiet

lint:
	uv run ruff check packages
	uv run ruff format --check packages

fmt:
	uv run ruff check --fix packages
	uv run ruff format packages

# Redraws the favicon set (SVG, ICO, touch and manifest icons) from packages/tally-server/scripts/favicons.py.
# Needs rsvg-convert (librsvg) and magick (ImageMagick 7); the outputs are committed, so this only runs when the mark changes.
icons:
	uv run python packages/tally-server/scripts/favicons.py

serve:
	uv run tally-server serve

agent:
	uv run tally-agent chat

tui:
	cd tui && cargo run --release

eval:
	uv run tally-agent eval

docker-build:
	docker build -f deploy/Dockerfile -t tally-server .

# ---------------------------------------------------------------- client releases
# `make release` builds dist/ (agent wheel, tally-tui for this machine, installer, manifest).
# `make publish` copies dist/ to your server's data directory so it can serve
#   curl -fsSL http://<server>:8420/install.sh | sh
# Your server's name is NOT in this file: export TALLY_HOST (e.g. in a gitignored .envrc).
#   TALLY_HOST        ssh destination, e.g. user@myserver  (required for publish)
#   TALLY_DATA_DIR    the server's tally data directory     (default /var/lib/tally)
VERSION      ?= $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)
RUST_TARGET  ?= $(shell rustc -vV 2>/dev/null | sed -n 's/^host: //p')
TALLY_DATA_DIR ?= /var/lib/tally

release:
	rm -rf dist && mkdir -p dist
	uv build --wheel --package tally-agent --out-dir dist
	uv run --isolated --no-project --with ./dist/tally_agent-*.whl python deploy/check_mcp.py
	cd tui && cargo build --release --quiet
	cp tui/target/release/tally-tui dist/tally-tui-$(VERSION)-$(RUST_TARGET)
	cp deploy/install.sh dist/install.sh
	uv run python deploy/write_manifest.py dist $(VERSION)
	@ls -la dist

publish: release
	@test -n "$(TALLY_HOST)" || { echo "TALLY_HOST is not set (export TALLY_HOST=user@your-server, e.g. in .envrc)"; exit 1; }
	rsync -a --delete dist/ $(TALLY_HOST):tally-dist/
	ssh -t $(TALLY_HOST) 'sudo rsync -a --delete ~/tally-dist/ $(TALLY_DATA_DIR)/dist/ && sudo chown -R tally:tally $(TALLY_DATA_DIR)/dist && rm -rf ~/tally-dist'
	@echo "published $(VERSION): curl -fsSL http://<your-server>:8420/install.sh | sh"
