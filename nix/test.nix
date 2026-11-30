# NixOS VM test: boots a machine with services.tally, drives the API, and checks the journal on disk.
{ self }:
{
  name = "tally";

  nodes.server =
    { pkgs, ... }:
    {
      imports = [ self.nixosModules.tally ];
      services.tally = {
        enable = true;
        environmentFile = "/etc/tally-test.env";
        # default scheduler (daily@06:30) on purpose: the scheduler start path must work under systemd
        openFirewallOn = [ "eth1" ];
      };
      environment.etc."tally-test.env".text = "TALLY_API_TOKEN=vm-test-token\n";
      environment.systemPackages = [
        pkgs.curl
        pkgs.jq
        pkgs.hledger
      ];
      virtualisation.memorySize = 1024;
    };

  testScript = ''
    import json

    server.wait_for_unit("tally.service")
    server.wait_for_open_port(8420)

    # health + auth
    server.succeed("curl -sf http://127.0.0.1:8420/healthz")
    server.fail("curl -sf http://127.0.0.1:8420/v1/today")
    out = server.succeed("curl -sf -H 'Authorization: Bearer vm-test-token' http://127.0.0.1:8420/v1/today")
    assert "today" in json.loads(out)

    # the data directory has the multi-file layout, owned by the service user
    server.succeed("test -f /var/lib/tally/journal/main.journal")
    server.succeed("test -f /var/lib/tally/journal/accounts.journal")
    server.succeed("stat -c %U /var/lib/tally/journal/main.journal | grep -qx tally")

    # declare accounts through the CLI (same env the service uses), then write through the API
    server.succeed("sudo -u tally env $(cat /etc/tally/env | xargs) TALLY_API_TOKEN=x tally-server accounts add assets:cash expenses:coffee")
    body = json.dumps({"date": "2026-08-24", "description": "Coffee", "postings": [{"account": "expenses:coffee", "amount": "$4.00"}, {"account": "assets:cash"}]})
    server.succeed(f"curl -sf -H 'Authorization: Bearer vm-test-token' -H 'Content-Type: application/json' -X POST http://127.0.0.1:8420/v1/transactions -d '{body}'")
    bal = server.succeed("hledger -f /var/lib/tally/journal/main.journal bal expenses -N")
    assert "4.00" in bal, bal

    # the tool endpoint agrees
    out = server.succeed("curl -sf -H 'Authorization: Bearer vm-test-token' -H 'Content-Type: application/json' -X POST http://127.0.0.1:8420/v1/tools/net_worth -d '{}'")
    assert "NET WORTH" in json.loads(out)["result"]

    # Form login via curl with a cookie jar, then a book-scoped HTML page.
    server.succeed("curl -sf http://127.0.0.1:8420/login | grep -q token")
    status = server.succeed("curl -s -o /dev/null -w '%{http_code}' -c /tmp/cookies --data-urlencode token=vm-test-token http://127.0.0.1:8420/login")
    assert status == "303", status
    page = server.succeed("curl -sfL -b /tmp/cookies http://127.0.0.1:8420/b/default/balances")
    assert "assets:cash" in page and "4.00" in page, page
    assert 'name="token"' not in page

    # Software/service restart keeps the same journal and authenticated API behavior.
    server.succeed("systemctl restart tally")
    server.wait_for_unit("tally.service")
    server.wait_for_open_port(8420)
    out = server.succeed("curl -sf -H 'Authorization: Bearer vm-test-token' http://127.0.0.1:8420/v1/books/default/balances")
    cash = next(row for row in json.loads(out)["rows"] if row["account"] == "assets:cash")
    assert len(cash["amounts"]) == 1 and cash["amounts"][0]["quantity"] == -4, cash
    assert cash["amounts"][0]["commodity"] == "$", cash
    server.succeed("hledger -f /var/lib/tally/journal/main.journal check")

    # the firewall opens 8420 only on the configured interface
    server.succeed("iptables -S nixos-fw | grep -- '-i eth1' | grep -q 8420")
    server.fail("iptables -S nixos-fw | grep 8420 | grep -v -- '-i eth1' | grep -q .")
  '';
}
