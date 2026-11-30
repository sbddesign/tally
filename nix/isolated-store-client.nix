# Isolated-store client shared by the prebuilt-MCP install test and its boot validation.
# Never expose the build host's store: the adapter already exists there.
{ utils, ... }:
let
  roStoreMount = utils.escapeSystemdPath "/sysroot/nix/.ro-store" + ".mount";
in
{
  virtualisation.useNixStoreImage = true;
  virtualisation.mountHostNixStore = false;
  virtualisation.writableStore = true;
  virtualisation.writableStoreUseTmpfs = false;

  # #134: with writableStoreUseTmpfs = false there is no /nix/.rw-store mount unit, so the
  # overlayfs pre-mount service (nixpkgs tasks/filesystems/overlayfs.nix, `mkdir -p` of the
  # upper/work dirs) starts as soon as /sysroot is mounted and races PID 1, which creates
  # /sysroot/nix for the erofs .ro-store mount with O_EXCL (systemd chase, CHASE_MKDIR_0755).
  # On a fresh root disk the loser fails with EEXIST and the initrd panics. The overlay needs
  # its lowerdir mounted anyway, so order the directory creation after that mount.
  boot.initrd.systemd.services.rw-sysroot-nix-store = {
    after = [ roStoreMount ];
    requires = [ roStoreMount ];
  };
}
