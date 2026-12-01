{
  description = "reproflow: reproducible runs of compiled projects (language-agnostic core)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.05";
  };

  outputs = { self, nixpkgs, ... }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: lib.genAttrs systems (system: f (import nixpkgs { inherit system; }));

      # Go sources only: README or flake edits don't rebuild the binary.
      src = lib.fileset.toSource {
        root = ./.;
        fileset = lib.fileset.unions [ ./go.mod ./go.sum ./cmd ./internal ./internal_tests ];
      };

      # Go writes $HOME/.config/go/telemetry. Without a sandbox (nix-user-chroot)
      # that creates /homeless-shelter, and Nix then refuses every later build.
      ownHome = "export HOME=$TMPDIR";

      reproflow = pkgs: pkgs.buildGoModule {
        pname = "reproflow";
        version = "0.0.1";
        inherit src;
        # copy instead of unpack: the default unpack preserves permissions, which fails in a nix-user-chroot
        sourceRoot = "source";
        unpackPhase = ''
          runHook preUnpack
          cp -r --no-preserve=mode,ownership "$src" source
          chmod -R u+w source
          runHook postUnpack
        '';
        vendorHash = null;
        proxyVendor = true;
        preBuild = ownHome;
        overrideModAttrs = _: { preBuild = ownHome; };
      };
    in
    {
      packages = forAllSystems (pkgs: rec {
        reproflow-core = reproflow pkgs;
        default = reproflow-core;
      });

      apps = forAllSystems (pkgs: rec {
        reproflow = { type = "app"; program = "${self.packages.${pkgs.system}.default}/bin/reproflow"; };
        default = reproflow;
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell { packages = [ pkgs.go pkgs.gopls pkgs.gotools ]; };
      });
    };
}
