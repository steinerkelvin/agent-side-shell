{
  description = "side: a watched shell beside a coding agent's terminal";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Only what the package and its checks read, so an edit elsewhere (the plugin,
      # the README) does not rebuild them.
      src =
        pkgs:
        pkgs.lib.fileset.toSource {
          root = ./.;
          fileset = pkgs.lib.fileset.unions [
            ./pyproject.toml
            ./README.md
            ./LICENSE
            ./src
            ./tests
          ];
        };

      # What `side` runs besides Python. Appended to PATH, so a user's own copies win.
      # hc and herdr-app (Herdr) are not in nixpkgs: they stay the user's own.
      runtimeTools = pkgs: with pkgs; [
        zsh
        direnv
        jq
      ];

      side =
        pkgs:
        pkgs.python3Packages.buildPythonApplication {
          pname = "agent-side-shell";
          version = "0.1.0";
          pyproject = true;
          src = src pkgs;
          build-system = [ pkgs.python3Packages.hatchling ];
          makeWrapperArgs = [
            "--suffix"
            "PATH"
            ":"
            (pkgs.lib.makeBinPath (runtimeTools pkgs))
          ];
          nativeCheckInputs = runtimeTools pkgs;
          # The unit tests need no socket; the integration ones run outside Nix.
          checkPhase = ''
            runHook preCheck
            python -m unittest discover -s tests/unit -t .
            runHook postCheck
          '';
          pythonImportsCheck = [ "side_shell.cli" ];
          meta = {
            description = "A watched shell beside a coding agent's terminal";
            homepage = "https://github.com/steinerkelvin/agent-side-shell";
            license = pkgs.lib.licenses.mit;
            mainProgram = "side";
            platforms = pkgs.lib.platforms.linux;
          };
        };
    in
    {
      packages = forAll (pkgs: {
        default = side pkgs;
      });

      apps = forAll (pkgs: {
        default = {
          type = "app";
          program = "${side pkgs}/bin/side";
          meta.description = "Open a watched shell beside this agent's terminal";
        };
      });

      checks = forAll (pkgs: {
        # Building the package runs the unit tests.
        unit = side pkgs;
        ruff =
          pkgs.runCommand "agent-side-shell-ruff"
            {
              nativeBuildInputs = [ pkgs.ruff ];
              src = src pkgs;
            }
            ''
              cd "$src"
              ruff check --no-cache .
              ruff format --no-cache --check .
              touch "$out"
            '';
      });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = with pkgs; [
            # What `side` runs with.
            python3
            zsh
            direnv
            jq
            # What the tests drive: each backend, and a display for kitty.
            tmux
            kitty
            xvfb-run
            ruff
          ];
        };
      });

      formatter = forAll (pkgs: pkgs.nixfmt-rfc-style);
    };
}
