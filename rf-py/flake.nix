{
  description = "rf-py - reproflow's Python plugin (the rfpy command) and its runtime SDK (rf-py-sdk)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.05";
  };

  outputs = { self, nixpkgs, ... }:
  let
    lib = nixpkgs.lib;
    systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
    forAllSystems = f: lib.genAttrs systems (system: f (import nixpkgs { inherit system; }));

    perSystem = pkgs:
      let
        py = pkgs.python3Packages;

        # What node code imports (`import reproflow as rf`); the modules `rfpy addon add` copies.
        # Copy the source instead of unpacking it: the default unpack preserves
        # permissions, which fails in a nix-user-chroot; the scaffolds also share
        # partials through symlinks.
        copySource = {
          sourceRoot = "source";
          unpackPhase = ''
            runHook preUnpack
            cp -r --no-preserve=mode,ownership "$src" source
            chmod -R u+w source
            runHook postUnpack
          '';
        };

        # Local build leftovers (setuptools build/, dist/, egg-info, bytecode) never enter a
        # package: a stale build/lib would be installed next to the fresh sources.
        cleanSrc = src: lib.cleanSourceWith {
          inherit src;
          filter = path: type:
            let base = baseNameOf path; in
            !(builtins.elem base [ "build" "dist" "__pycache__" ".venv" ] || lib.hasSuffix ".egg-info" base);
        };

        rf-py-sdk = py.buildPythonPackage (copySource // {
          pname = "rf-py-sdk";
          version = "0.4.0";
          src = cleanSrc ./sdk;
          pyproject = true;
          build-system = [ py.setuptools py.wheel ];
        });

        rf-py = py.buildPythonPackage (copySource // {
          pname = "rf-py";
          version = "0.0.5";
          src = cleanSrc ./.;
          pyproject = true;
          build-system = [ py.setuptools py.wheel ];
          dependencies = [ rf-py-sdk ];
          postInstall = ''
            mkdir -p $out/share/rfpy/templates
            cp -r $src/templates/python $out/share/rfpy/templates/
          '';
        });

        # Renders a scaffold's mustache templates with the template data rfpy assembles.
        rf-render = pkgs.writeShellApplication {
          name = "rf-render";
          runtimeInputs = [ pkgs.mustache-go ];
          text = builtins.readFile ./scripts/rf-render.sh;
        };

        pythonEnv = pkgs.python3.withPackages (_: [ rf-py ]);

        rfpyApp = pkgs.writeShellApplication {
          name = "rfpy";
          runtimeInputs = [ pythonEnv rf-render pkgs.uv ];  # uv: `rfpy addon add reproflow` locks
          text = ''
            export RFPY_TEMPLATE_DIR="${rf-py}/share/rfpy/templates/python"
            export RF_RENDER_BIN="${rf-render}/bin/rf-render"
            exec ${pythonEnv}/bin/python -m rfpy "$@"
          '';
        };

        # rfpy, also as reproflow-plugin-python: the name the core looks for on PATH.
        rfpy = pkgs.runCommand "rfpy" { } ''
          mkdir -p $out/bin
          ln -s ${rfpyApp}/bin/rfpy $out/bin/rfpy
          ln -s ${rfpyApp}/bin/rfpy $out/bin/reproflow-plugin-python
        '';
      in { inherit rf-py-sdk rf-py rf-render pythonEnv rfpy; };
  in
  {
    packages = forAllSystems (pkgs:
      let p = perSystem pkgs; in {
        default = p.rfpy;
        inherit (p) rfpy rf-render rf-py-sdk;
        python-lib = p.rf-py;
        python-env = p.pythonEnv;
      });

    apps = forAllSystems (pkgs:
      let p = perSystem pkgs; in rec {
        rfpy = { type = "app"; program = "${p.rfpy}/bin/rfpy"; };
        default = rfpy;
      });

    devShells = forAllSystems (pkgs:
      let p = perSystem pkgs; in {
        default = pkgs.mkShell { packages = [ p.pythonEnv p.rf-render pkgs.uv ]; };
      });
  };
}
