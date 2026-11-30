# Build the driver, then invoke it with TALLY_MCP_BUNDLE pointing to downloaded/exported assets.
# Deliberately do not add tally-agent or its closure to the client VM configuration.
{ self }:
{ pkgs, ... }:
{
  name = "tally-mcp-install";
  nodes.server = {
    imports = [ self.nixosModules.tally ];
    services.tally = {
      enable = true;
      environmentFile = "/etc/tally-test.env";
      scheduler = "off";
      openFirewallOn = [ "eth1" ];
    };
    environment.etc."tally-test.env".text = "TALLY_API_TOKEN=vm-test-token\n";
    environment.systemPackages = [ pkgs.curl ];
    virtualisation.memorySize = 1024;
  };
  nodes.client = {
    # Python is only the stdlib test harness; the adapter must use its exported Python.
    environment.systemPackages = [ pkgs.python3 ];
    nix.settings = {
      substituters = [ ];
      max-jobs = 0;
    };
    users.users.recipient = {
      isNormalUser = true;
      extraGroups = [ "wheel" ];
    };
    security.sudo.wheelNeedsPassword = false;
    # Isolated store plus the #134 initrd ordering fix, shared with the boot validation test.
    imports = [ ./isolated-store-client.nix ];
    virtualisation.memorySize = 2048;
    virtualisation.diskSize = 8192;
  };
  testScript = ''
    import json
    import os
    import pathlib
    import re
    import shlex

    bundle = pathlib.Path(os.environ["TALLY_MCP_BUNDLE"]).resolve()
    metadata = json.loads((bundle / "mcp-release.json").read_text())
    expected_version = "${(builtins.fromTOML (builtins.readFile ../packages/tally-agent/pyproject.toml)).project.version}"
    assert metadata["tag"].removeprefix("v").replace("-alpha.", "a") == expected_version
    store = metadata["store_path"]
    assert re.fullmatch(r"/nix/store/[a-z0-9]{32}-tally-agent", store)
    start_all()
    client.wait_for_unit("multi-user.target")
    server.wait_for_unit("tally.service")
    server.wait_for_open_port(8420)
    # No preinstalled adapter, development toolchain, model, or source checkout on the target.
    client.fail(f"test -e {shlex.quote(store)}")
    for command in ["tally-agent", "uv", "cargo", "gcc", "ollama", "git"]:
        client.fail(f"command -v {command}")
    client.copy_from_host(str(bundle), "/tmp/mcp-bundle")
    client.succeed("chmod -R a+rX /tmp/mcp-bundle")
    # Run the actual downloaded installer as an ordinary user (sudo only imports).
    client.succeed("su - recipient -c 'sh /tmp/mcp-bundle/install-mcp-nix.sh /tmp/mcp-bundle'", timeout=180)
    installed = "/home/recipient/.local/share/tally/mcp/bin/tally-agent"
    client.succeed(f"su - recipient -c '{installed} --version'")
    # Idempotent reinstallation and GC-root registration are part of the supported path.
    client.succeed("su - recipient -c 'sh /tmp/mcp-bundle/install-mcp-nix.sh /tmp/mcp-bundle'", timeout=180)
    roots = client.succeed(f"nix-store --query --roots {shlex.quote(store)}")
    assert "/home/recipient/.local/share/tally/mcp/releases/" in roots, roots

    server.succeed("sudo -u tally env $(cat /etc/tally/env | xargs) TALLY_API_TOKEN=x tally-server accounts add assets:cash")
    server.succeed("curl -sf -c /tmp/cookies --data-urlencode token=vm-test-token http://127.0.0.1:8420/login -o /dev/null")
    page = server.succeed("curl -sf -b /tmp/cookies --data-urlencode name=Release-check --data-urlencode scope=selected --data-urlencode book_ids=default http://127.0.0.1:8420/b/default/settings/agents")
    credential = re.search(r"tally_agent_[A-Za-z0-9_-]+", page)
    assert credential is not None, "Agent creation did not return a dedicated credential"
    token = credential[0]
    # Only a dedicated scoped agent credential reaches the client.
    env = {"TALLY_URL": "http://server:8420", "TALLY_API_TOKEN": token, "TALLY_BOOK": "default", "TALLY_EXPECT_VERSION": expected_version}
    client.copy_from_host("${../deploy/check_mcp_live.py}", "/tmp/check_mcp_live.py")
    environment = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
    command = f"env {environment} timeout 60 python3 /tmp/check_mcp_live.py {installed}"
    client.succeed("su - recipient -c " + shlex.quote(command), timeout=90)
    # A damaged download fails before modifying the selected installation.
    client.succeed("printf corrupt >> /tmp/mcp-bundle/mcp-store-path")
    client.fail("su - recipient -c 'sh /tmp/mcp-bundle/install-mcp-nix.sh /tmp/mcp-bundle'")
    client.succeed(f"su - recipient -c '{installed} --version'")
  '';
}
