{
  description = "tally — self-hosted accounting engine (hledger + connectors + local agent)";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      pyproject-nix,
      uv2nix,
      pyproject-build-systems,
      ...
    }:
    let
      inherit (nixpkgs) lib;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
        "x86_64-darwin"
      ];
      forAllSystems = lib.genAttrs systems;

      # The uv workspace, built exactly as locked in uv.lock.
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };

      pythonSetFor =
        pkgs:
        (pkgs.callPackage pyproject-nix.build.packages { python = pkgs.python312; }).overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.wheel
            overlay
          ]
        );

      # Runtime tools the server shells out to.
      runtimeDeps = pkgs: [
        pkgs.hledger
        pkgs.git
      ];

      mkPackages =
        pkgs:
        let
          pythonSet = pythonSetFor pkgs;
          serverEnv = pythonSet.mkVirtualEnv "tally-server-env" { tally-server = [ ]; };
          agentEnv = pythonSet.mkVirtualEnv "tally-agent-env" { tally-agent = [ ]; };
          wrap =
            name: env: extra:
            pkgs.runCommand name
              {
                nativeBuildInputs = [ pkgs.makeWrapper ];
                meta.mainProgram = name;
                passthru = {
                  inherit env;
                };
              }
              ''
                mkdir -p $out/bin
                makeWrapper ${env}/bin/${name} $out/bin/${name} \
                  --prefix PATH : ${lib.makeBinPath extra}
              '';
        in
        rec {
          tally-server = wrap "tally-server" serverEnv (runtimeDeps pkgs);
          tally-agent = wrap "tally-agent" agentEnv [ ];
          tally-server-env = serverEnv;
          default = tally-server;
        };
    in
    {
      packages = forAllSystems (system: mkPackages nixpkgs.legacyPackages.${system});

      apps = forAllSystems (
        system:
        let
          p = self.packages.${system};
        in
        {
          default = {
            type = "app";
            program = lib.getExe p.tally-server;
          };
          tally-agent = {
            type = "app";
            program = lib.getExe p.tally-agent;
          };
        }
      );

      nixosModules.tally = import ./nix/module.nix { inherit self; };
      nixosModules.default = self.nixosModules.tally;

      overlays.default = final: _prev: mkPackages final;

      checks = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          pythonSet = pythonSetFor pkgs;
          testEnv = pythonSet.mkVirtualEnv "tally-test-env" {
            tally-server = [ ];
            tally-agent = [ "eval" ];
            pytest = [ ];
            pytest-httpx = [ ];
          };
        in
        {
          # The offline Python test suites (need hledger + git on PATH).
          pytest =
            pkgs.runCommand "tally-pytest"
              {
                nativeBuildInputs = [ testEnv ] ++ runtimeDeps pkgs;
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./pyproject.toml
                    ./deploy/install.sh
                    ./deploy/write_manifest.py
                    ./packages
                  ];
                };
              }
              ''
                cp -r $src/. work && chmod -R u+w work && cd work
                export HOME=$TMPDIR
                # stdenv points SSL_CERT_FILE at a non-existent file to keep builds offline; httpx honours it.
                export SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt
                pytest -q -p no:cacheprovider packages
                touch $out
              '';
        }
        // lib.optionalAttrs (lib.hasSuffix "-linux" system) {
          # Boots a NixOS VM with services.tally and exercises the API and the journal on disk.
          nixos = pkgs.testers.runNixOSTest (import ./nix/test.nix { inherit self; });
        }
        // lib.optionalAttrs (system == "x86_64-linux") {
          # Invoke this driver with TALLY_MCP_BUNDLE; a driver build alone is not installation evidence.
          mcp-install-driver = (pkgs.testers.runNixOSTest (import ./nix/mcp-install-test.nix { inherit self; })).driver;
          # Fresh isolated-store client boot with initrd mount ordering checks (#134); CI runs it ten times.
          mcp-client-boot-driver = (pkgs.testers.runNixOSTest (import ./nix/mcp-client-boot-test.nix)).driver;
        }
      );

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.uv
              pkgs.python312
              pkgs.hledger
              pkgs.git
              pkgs.cargo
              pkgs.rustc
            ];
            env = {
              UV_PYTHON_DOWNLOADS = "never";
              UV_PYTHON = lib.getExe pkgs.python312;
            };
          };
        }
      );

      formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.nixfmt-rfc-style);
    };
}
