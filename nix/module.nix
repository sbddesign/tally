# NixOS module: services.tally
#
#   imports = [ inputs.tally.nixosModules.tally ];
#   services.tally = {
#     enable = true;
#     environmentFile = "/var/lib/tally/tally.env";   # TALLY_API_TOKEN=...
#     scheduler = "daily@06:30";
#   };
#
# The service listens on `bind` (default 0.0.0.0:8420) but the firewall only opens the
# port on `openFirewallOn` interfaces (default: tailscale0), so it is tailnet-only.
{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.tally;
  pkg = cfg.package;
in
{
  options.services.tally = {
    enable = lib.mkEnableOption "tally accounting server";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.tally-server;
      defaultText = lib.literalExpression "tally.packages.\${system}.tally-server";
      description = "The tally-server package to run.";
    };

    bind = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0:8420";
      description = "host:port to listen on. Keep the firewall closed except on tailscale0 (see openFirewallOn).";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8420;
      description = "Port opened on the interfaces in openFirewallOn. Must match `bind`.";
    };

    openFirewallOn = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "tailscale0" ];
      description = "Interfaces on which the port is opened. Empty list = do not touch the firewall.";
    };

    dataDir = lib.mkOption {
      type = lib.types.path;
      default = "/var/lib/tally";
      description = "State directory: journal/ (the books, git-tracked), tally.db, secrets/.";
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      example = "/var/lib/tally/tally.env";
      description = "systemd EnvironmentFile with at least TALLY_API_TOKEN=... (root-only; not in the Nix store).";
    };

    publicUrl = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "https://homeserver.tail1234.ts.net";
      description = ''
        TALLY_PUBLIC_URL: the address people open in a browser. Enables passkey sign-in; must be https (or
        localhost) with a host name, e.g. the machine's MagicDNS name behind `tailscale serve`. null = shared key only.
      '';
    };

    scheduler = lib.mkOption {
      type = lib.types.str;
      default = "daily@06:30";
      description = "TALLY_SCHEDULER: `off` or `daily@HH:MM` (UTC) for automatic connector syncs and daily BTC/USD price refreshes.";
    };

    gitCommit = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Commit every journal write when dataDir/journal is a git repository.";
    };

    logLevel = lib.mkOption {
      type = lib.types.str;
      default = "info";
      description = "uvicorn log level.";
    };

    extraEnvironment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Additional TALLY_* environment variables.";
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "tally";
      description = "User the service runs as.";
    };

    group = lib.mkOption {
      type = lib.types.str;
      default = "tally";
      description = "Group the service runs as.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.users.${cfg.user} = {
      isSystemUser = true;
      group = cfg.group;
      home = cfg.dataDir;
      description = "tally accounting server";
    };
    users.groups.${cfg.group} = { };

    # Operators (and the agent's CLI) need the same environment to run `tally-server` commands.
    environment.systemPackages = [ pkg ];
    environment.etc."tally/env".text = lib.concatStringsSep "\n" (
      lib.mapAttrsToList (k: v: "${k}=${v}") (
        {
          TALLY_JOURNAL_DIR = "${cfg.dataDir}/journal";
          TALLY_DB = "${cfg.dataDir}/tally.db";
          TALLY_SECRETS_DIR = "${cfg.dataDir}/secrets";
          TALLY_INBOX_DIR = "${cfg.dataDir}/inbox";
          TALLY_DIST_DIR = "${cfg.dataDir}/dist";
        }
        // lib.optionalAttrs (cfg.publicUrl != null) { TALLY_PUBLIC_URL = cfg.publicUrl; }
        // cfg.extraEnvironment
      )
    );

    systemd.services.tally = {
      description = "tally accounting server";
      wantedBy = [ "multi-user.target" ];
      after = [
        "network-online.target"
        "tailscaled.service"
      ];
      wants = [ "network-online.target" ];

      environment = {
        TALLY_BIND = cfg.bind;
        TALLY_JOURNAL_DIR = "${cfg.dataDir}/journal";
        TALLY_DB = "${cfg.dataDir}/tally.db";
        TALLY_SECRETS_DIR = "${cfg.dataDir}/secrets";
        TALLY_INBOX_DIR = "${cfg.dataDir}/inbox";
        TALLY_DIST_DIR = "${cfg.dataDir}/dist";
        TALLY_SCHEDULER = cfg.scheduler;
        TALLY_GIT_COMMIT = if cfg.gitCommit then "1" else "0";
        TALLY_LOG_LEVEL = cfg.logLevel;
        HOME = cfg.dataDir;
      }
      // lib.optionalAttrs (cfg.publicUrl != null) { TALLY_PUBLIC_URL = cfg.publicUrl; }
      // cfg.extraEnvironment;

      serviceConfig = {
        ExecStartPre = "${lib.getExe pkg} init";
        ExecStart = "${lib.getExe pkg} serve";
        Restart = "on-failure";
        RestartSec = 5;
        User = cfg.user;
        Group = cfg.group;
        StateDirectory = lib.mkIf (cfg.dataDir == "/var/lib/tally") "tally";
        StateDirectoryMode = "0750";
        WorkingDirectory = cfg.dataDir;
        EnvironmentFile = lib.mkIf (cfg.environmentFile != null) cfg.environmentFile;
        UMask = "0027";

        # Hardening — the service needs only its state directory and the network.
        NoNewPrivileges = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ReadWritePaths = [ cfg.dataDir ];
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        RestrictSUIDSGID = true;
        RestrictRealtime = true;
        RestrictNamespaces = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = false; # CPython needs W+X for ctypes/ffi in some deps
        SystemCallArchitectures = "native";
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
        CapabilityBoundingSet = "";
      };
    };

    networking.firewall.interfaces = lib.listToAttrs (
      map (iface: lib.nameValuePair iface { allowedTCPPorts = [ cfg.port ]; }) cfg.openFirewallOn
    );
  };
}
