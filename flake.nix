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
    in
    {
      # The package (`nix profile add`) arrives with the code.
      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = with pkgs; [
            # What `side` runs with.
            python3
            zsh
            direnv
            # What the tests drive: each backend, and a display for kitty.
            tmux
            kitty
            xvfb-run
            jq
            ruff
          ];
        };
      });

      formatter = forAll (pkgs: pkgs.nixfmt-rfc-style);
    };
}
