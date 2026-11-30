# Boot-only validation for #134: a fresh isolated-store client must reach multi-user.target with
# the overlay directory creation ordered after the read-only store mount. CI runs this driver
# repeatedly; the install test in mcp-install-test.nix stays the installation evidence.
{
  name = "tally-mcp-client-boot";
  nodes.client = {
    imports = [ ./isolated-store-client.nix ];
    virtualisation.memorySize = 2048;
    virtualisation.diskSize = 8192;
  };
  testScript = ''
    import re

    start_all()
    client.wait_for_unit("multi-user.target")
    # The initrd journal is carried into the booted system; wait until it is flushed to disk.
    client.wait_for_unit("systemd-journal-flush.service")

    # A reused disk would defeat the test: the race needs a root without /nix.
    boots = client.succeed("journalctl --list-boots --no-pager")
    boot_ids = re.findall(r"\b[0-9a-f]{32}\b", boots)
    assert len(boot_ids) == 1, boots

    # `log` is the driver's logger; keep the journal text under its own name.
    journal = client.succeed("journalctl -b -o short-monotonic --no-pager")
    assert "Failed to resolve parent of mount point" not in journal, "initrd mount parent race"
    assert "Failed to mount /sysroot/nix" not in journal

    def first_start(text):
        """Earliest monotonic time of a journal line; the daemon-reload requested by
        systemd-sysroot-fstab-check re-queues initrd-fs units, so the oneshot
        directory service legitimately starts a second time later."""
        stamps = []
        for line in journal.splitlines():
            if text in line:
                print(line)
                stamp = re.match(r"\[\s*([0-9.]+)\]", line)
                assert stamp is not None, line
                stamps.append(float(stamp[1]))
        assert stamps, text
        return min(stamps)

    ro_store = first_start("Mounted /sysroot/nix/.ro-store.")
    rw_dirs = first_start("Starting rw-sysroot-nix-store.service")
    overlay = first_start("Mounted /sysroot/nix/store.")
    assert ro_store < rw_dirs < overlay, (ro_store, rw_dirs, overlay)

    assert "overlay" in client.succeed("findmnt -no FSTYPE /nix/store")
    client.succeed("test -d /nix/.rw-store/upper && test -d /nix/.rw-store/work")
  '';
}
