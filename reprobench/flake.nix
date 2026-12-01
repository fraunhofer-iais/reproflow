{
  description = "Reprobench";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.05";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = import nixpkgs { inherit system; };
        lib = pkgs.lib;

        nodeName = "reprobench";
        nodeVersion = "0.1.0";

        projectSrc = lib.fileset.toSource {
          root = ./.;
          fileset = lib.fileset.unions [
            ./src
            ./examples
          ];
        };

        pythonEnv = pkgs.python3.withPackages (ps: [
          ps.psutil
          ps.pynvml
        ]);

        runtimePkgs = [
          pkgs.bash
          pkgs.coreutils
          pkgs.git
          pkgs.nix
          pkgs.uv
          pkgs.findutils
          pythonEnv
        ];

        runtimeEnv = {
          LANG = "C.UTF-8";
          LC_ALL = "C.UTF-8";
          TZ = "UTC";
          NIX_CONFIG = ''
            experimental-features = nix-command flakes
            eval-cache = false
          '';
          PYTHONNOUSERSITE = "1";
          HOME = "/tmp/reprobench-home";
          XDG_CONFIG_HOME = "/tmp/reprobench-config";
          XDG_CACHE_HOME = "/tmp/reprobench-cache";
          PATH = "${pkgs.bash}/bin:${pkgs.coreutils}/bin:${pkgs.findutils}/bin:${pkgs.git}/bin:${pkgs.nix}/bin:${pkgs.uv}/bin";
          REPROBENCH_EXECUTION_MODE = "flake-app";
        };

        envArgs = builtins.concatStringsSep " \\\n  "
          (lib.mapAttrsToList (k: v: "${k}=${lib.escapeShellArg v}") runtimeEnv);

        entryCmd = ''${pythonEnv}/bin/python "$out/lib/${nodeName}/src/reprobench/main.py"'';

        node = pkgs.stdenvNoCC.mkDerivation {
          pname = nodeName;
          version = nodeVersion;

          dontUnpack = true;
          dontConfigure = true;
          dontBuild = true;

          installPhase = ''
            mkdir -p "$out/bin"
            mkdir -p "$out/lib/${nodeName}"
            cp -r ${projectSrc}/src "$out/lib/${nodeName}/"
            cp -r ${projectSrc}/examples "$out/lib/${nodeName}/"

            cat > "$out/bin/reprobench" <<EOF
#!${pkgs.bash}/bin/bash
set -euo pipefail
tmpdir=''${TMPDIR:-/tmp}
mkdir -p "\$tmpdir" /tmp/reprobench-home /tmp/reprobench-config /tmp/reprobench-cache
exec ${pkgs.coreutils}/bin/env -i \
  TMPDIR="\$tmpdir" \
  ${envArgs} \
  ${entryCmd} "\$@"
EOF
            chmod +x "$out/bin/reprobench"
          '';

          buildInputs = runtimePkgs;
        };
      in {
        packages.default = node;
        packages.node = node;

        apps.reprobench = {
          type = "app";
          program = "${self.packages.${system}.node}/bin/reprobench";
        };
        apps.default = self.apps.${system}.reprobench;

        devShells.default = pkgs.mkShell {
          packages = runtimePkgs ++ [ self.packages.${system}.node ];
          shellHook = ''echo "Reprobench dev shell ready (system=${system})"'';
        };
      });
}
