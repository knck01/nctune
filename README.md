# nctune

A terminal **YouTube Music** player inspired by [ncspot](https://github.com/hrkfdn/ncspot). It can also search **SoundCloud**. Runs on Linux, macOS and Windows.

- Search, queue, shuffle and repeat
- Volume control and seeking
- Account login for liked songs and playlists
- MPRIS on Linux (`playerctl`, Waybar, media keys). Not available on macOS or Windows.
- Configurable keybindings and accent color

> Unofficial project, not affiliated with Google, YouTube or SoundCloud.

## Installation

### NixOS / Nix (flakes)

Try it without installing:

```sh
nix run github:knck01/nctune
```

Install to your profile:

```sh
nix profile add github:knck01/nctune
```

Or declaratively, in your `flake.nix`:

```nix
inputs.nctune.url = "github:knck01/nctune";

# in a module that receives `inputs` (via specialArgs) and `pkgs`:
environment.systemPackages = [
  inputs.nctune.packages.${pkgs.stdenv.hostPlatform.system}.default
];
```

If flakes are not enabled, add `--extra-experimental-features "nix-command flakes"` to the commands.

### macOS (Homebrew)

```sh
brew install mpv deno pipx
pipx ensurepath
pipx install git+https://github.com/knck01/nctune
```

### Windows (PowerShell / Windows Terminal)

Install the dependencies with [Scoop](https://scoop.sh):

```powershell
scoop install git
scoop bucket add extras
scoop bucket add versions
scoop install versions/python314 pipx mpv deno
pipx ensurepath
```

Open a new terminal, then:

```powershell
pipx install --force --python "$(scoop prefix python314)\\python.exe" git+https://github.com/knck01/nctune
nctune
```

Use Python 3.14: `windows-curses`, which nctune needs on Windows, has no build for Python 3.15 yet.

The configuration lives in `%APPDATA%\nctune`. Media keys are not supported yet. To log in, save the request headers to a file and run `nctune login headers.txt`, then delete the file.

### Other Linux distributions

Install `mpv`, `pipx`, `git`, Python 3.11+ and [deno](https://deno.com) (yt-dlp needs it for YouTube).

```sh
# Arch:          sudo pacman -S mpv python-pipx git deno
# Debian/Ubuntu: sudo apt install mpv pipx git   (deno: see its website)
# Fedora:        sudo dnf install mpv pipx git   (deno: see its website)
pipx install git+https://github.com/knck01/nctune
```

## Usage

Run `nctune`, press `/`, type your search and hit `Enter`.

## Keybindings

| Key | Action | Config name |
|---|---|---|
| `/` | Search (`Esc` cancels) | `search` |
| `Enter` | Play the selected song or open the selected playlist | `play` |
| `Space` | Pause / resume | `pause` |
| `n` / `p` | Next / previous song | `next` / `prev` |
| `j` / `k` or `↓` / `↑` | Move down / up | `down` / `up` |
| `h` / `l` or `←` / `→` | Seek 5 s backward / forward | `seek_back` / `seek_fwd` |
| `+` / `-` | Volume up / down | `vol_up` / `vol_down` |
| `a` | Add to queue (search view) | `add` |
| `d` | Remove from queue (queue view) | `remove` |
| `Tab` | Switch between search and queue | `view` |
| `s` | Toggle shuffle | `shuffle` |
| `r` | Repeat: off, all, one | `repeat` |
| `S` | Switch source: YouTube Music / SoundCloud | `source` |
| `L` | Liked songs (requires login) | `liked` |
| `P` | Your playlists (requires login) | `playlists` |
| `q` | Quit | `quit` |

Keys are case-sensitive. When you play a song from the search view, the whole list becomes the queue. To remap a key, use its config name under `[keys]`.

## Login (optional)

You only need to log in to see your liked songs and playlists. nctune reuses your browser session, so it never asks for your Google password.

### Easiest: read it from Firefox

Sign in at <https://music.youtube.com> in Firefox, then run once:

```sh
nctune login firefox
```

nctune reads the cookies again on every start, so there is nothing to copy. It uses the first Google account of the default profile.

If that does not work, copy the headers by hand:

### 1. Copy the request headers (Firefox)

1. Open <https://music.youtube.com> while signed in.
2. Press `F12`, open the **Network** tab and filter by `browse`.
3. Click **Library** on the site so requests show up.
4. Pick a `POST` request with status `200` from `music.youtube.com`.
5. Right-click it → **Copy Value** → **Copy Request Headers**.

On Chrome or Edge, click the request and copy the **Request Headers** section, from `accept: */*` to the end.

### 2. Save them to a temporary file

```sh
(umask 077; nano /tmp/headers.txt)
```

Paste (`Ctrl+Shift+V` on Linux, `Cmd+V` on macOS), save with `Ctrl+O` and `Enter`, then exit with `Ctrl+X`. Check the file:

```sh
grep -ciE '^(cookie|x-goog-authuser):' /tmp/headers.txt
```

It should print `2`. If it does not, copy the headers from another request.

### 3. Log in

```sh
nctune login < /tmp/headers.txt
```

If you use `nix run` without installing:

```sh
nix run github:knck01/nctune -- login < /tmp/headers.txt
```

### 4. Delete the temporary file

```sh
rm /tmp/headers.txt
```

Your session is stored in `~/.config/nctune/browser.json`. Both files grant access to your account, so never commit or share them. To log out, run `nctune logout`.

### Premium and restricted tracks

The login above does not apply to audio playback. If needed, yt-dlp can use your Firefox cookies (note that YouTube may block accounts for automated use):

```toml
mpv_args = ["--ytdl-raw-options=cookies-from-browser=firefox"]
```

## Configuration

`~/.config/nctune/config.toml` is created on first run. Example:

```toml
source = "youtube"   # youtube | soundcloud
volume = 70
search_limit = 25
accent = "cyan"
mpv_args = ["--af=loudnorm"]

[keys]
quit = "Q"
```

## Troubleshooting

- **Songs do not play:** update yt-dlp (`pipx reinstall nctune`, or `nix flake update` in the flake that installs it) and make sure `deno` is installed.
- **MPRIS does not show up:** a D-Bus session is required. Test with `playerctl -p nctune metadata`.
