{
  description = "nctune - TUI player for YouTube Music";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];
      forAll = f: nixpkgs.lib.genAttrs systems (s: f nixpkgs.legacyPackages.${s});
    in {
      packages = forAll (pkgs: {
        default = pkgs.python3Packages.buildPythonApplication {
          pname = "nctune";
          version = "0.1.0";
          src = self;
          pyproject = true;
          build-system = [ pkgs.python3Packages.setuptools ];
          dependencies = with pkgs.python3Packages;
            [ ytmusicapi yt-dlp ]
            ++ pkgs.lib.optional pkgs.stdenv.hostPlatform.isLinux dbus-fast;
          dontCheckRuntimeDeps = true;
          makeWrapperArgs = [
            "--prefix" "PATH" ":" "${pkgs.lib.makeBinPath [ pkgs.mpv pkgs.yt-dlp pkgs.deno ]}"
          ];
          meta.mainProgram = "nctune";
        };
      });
    };
}
