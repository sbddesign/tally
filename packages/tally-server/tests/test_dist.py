import json


def test_dist_404_when_nothing_published(anon):
    r = anon.get("/install.sh")
    assert r.status_code == 404 and "make publish" in r.json()["error"]["message"]
    assert anon.get("/dist/manifest.json").status_code == 404


def test_dist_serves_published_files_without_auth(anon, settings):
    d = settings.dist_dir
    d.mkdir(parents=True)
    (d / "install.sh").write_text("#!/bin/sh\necho hi\n")
    (d / "manifest.json").write_text(json.dumps({"version": "0.1.0", "files": {}}))
    (d / "tally-tui-0.1.0-aarch64-apple-darwin").write_bytes(b"\x7fELF-ish")
    (d / "secret.txt").write_text("not linked, but still in dist")
    assert anon.get("/install.sh").text.startswith("#!/bin/sh")
    assert anon.get("/install.sh").headers["content-type"].startswith("text/x-shellscript")
    assert anon.get("/dist/manifest.json").json()["version"] == "0.1.0"
    assert anon.get("/dist/tally-tui-0.1.0-aarch64-apple-darwin").content == b"\x7fELF-ish"
    # no traversal outside the dist dir
    assert anon.get("/dist/..%2Fjournal%2Fmain.journal").status_code == 404
    assert anon.get("/dist/.hidden").status_code == 404
    assert anon.get("/healthz").json()["version"]


def test_mcp_install_refuses_stale_client_artifacts(anon, settings):
    d = settings.dist_dir
    d.mkdir(parents=True)
    (d / "install.sh").write_text("#!/bin/sh\necho legacy\n")
    (d / "manifest.json").write_text(json.dumps({"version": "old", "files": {}}))
    response = anon.get("/install.sh?mcp=1")
    assert response.status_code == 409
    assert "make publish" in response.json()["error"]["message"]
    assert "echo legacy" not in response.text
    assert anon.get("/install.sh").status_code == 200
    (d / "manifest.json").write_text(json.dumps({"capabilities": ["mcp-stdio-v1"]}))
    response = anon.get("/install.sh?mcp=1")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
