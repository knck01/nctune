"""nctune: TUI player for YouTube Music and SoundCloud (mpv + curses)."""
import asyncio, curses, json, locale, os, random, shutil, sys, tempfile, time, tomllib
from dataclasses import dataclass
from pathlib import Path

WINDOWS = os.name == "nt"
CONFIG = Path(os.environ.get("APPDATA" if WINDOWS else "XDG_CONFIG_HOME") or Path.home() / ".config") / "nctune" / "config.toml"
AUTH = CONFIG.parent / "browser.json"
SOURCES = ["youtube", "soundcloud"]
DEFAULT_CONFIG = '''source = "youtube"   # youtube | soundcloud
volume = 70
search_limit = 25
accent = "red"       # black red green yellow blue magenta cyan white
mpv_args = []

[keys]
quit = "q"
search = "/"
play = "enter"
add = "a"
remove = "d"
pause = "space"
next = "n"
prev = "p"
up = "k"
down = "j"
seek_back = "h"
seek_fwd = "l"
vol_up = "+"
vol_down = "-"
shuffle = "s"
repeat = "r"
view = "tab"
source = "S"
liked = "L"
playlists = "P"
'''


@dataclass
class Track:
    url: str
    title: str
    artist: str = ""
    album: str = ""
    duration: float = 0
    art: str = ""


def load_config():
    if not CONFIG.exists():
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(DEFAULT_CONFIG, encoding="utf-8")
    cfg, user = tomllib.loads(DEFAULT_CONFIG), tomllib.loads(CONFIG.read_text(encoding="utf-8-sig"))
    keys = cfg["keys"] | user.pop("keys", {})
    return cfg | user | {"keys": keys}


FROM = CONFIG.parent / "from-browser.txt"  # browser the login is read from
BROWSERS = ("firefox", "chrome", "chromium", "brave", "edge")
refreshed = False


def import_cookies(browser, path):
    """Builds the login file from the browser's own cookies."""
    import ytmusicapi
    from yt_dlp.cookies import extract_cookies_from_browser
    jar = extract_cookies_from_browser(browser)
    cookies = {c.name: c.value for c in jar if c.domain.endswith("youtube.com")}
    if "__Secure-3PAPISID" not in cookies:
        raise RuntimeError(f"not signed in to YouTube Music in {browser}")
    cookie = "; ".join(f"{k}={v}" for k, v in cookies.items())
    # ytmusicapi computes the real authorization value from the cookie
    ytmusicapi.setup(filepath=str(path), headers_raw=(
        f"cookie: {cookie}\nx-goog-authuser: 0\nauthorization: SAPISIDHASH x"))
    os.chmod(path, 0o600)


def client():
    global refreshed
    from ytmusicapi import YTMusic
    if FROM.exists() and not refreshed:
        try:  # fresh cookies once per session
            import_cookies(FROM.read_text().strip(), AUTH)
            refreshed = True
        except Exception:
            pass  # keep the last saved login
    return YTMusic(str(AUTH)) if AUTH.exists() else YTMusic()


def to_tracks(items):
    out = []
    for r in items:
        if not r.get("videoId"):
            continue
        thumbs = r.get("thumbnails") or [{}]
        out.append(Track(
            f"https://music.youtube.com/watch?v={r['videoId']}", r.get("title", "?"),
            ", ".join(a["name"] for a in r.get("artists") or []),
            (r.get("album") or {}).get("name", ""),
            r.get("duration_seconds") or 0, thumbs[-1].get("url", "")))
    return out


def search_youtube(query, limit):
    return to_tracks(client().search(query, filter="songs", limit=limit)[:limit])


def liked_songs():
    return to_tracks(client().get_liked_songs(limit=200)["tracks"])


def library_playlists():
    return [Track(f"playlist:{p['playlistId']}", p["title"], "playlist")
            for p in client().get_library_playlists(limit=50)]


def playlist_tracks(playlist_id):
    return to_tracks(client().get_playlist(playlist_id, limit=200)["tracks"])


def login(path=None):
    browser = path if path in BROWSERS else None
    if not path and not WINDOWS:
        import readline  # allows pasting very long lines
    import requests, ytmusicapi
    from ytmusicapi import YTMusic
    os.umask(0o077)  # the file holds the account cookies
    AUTH.parent.mkdir(parents=True, exist_ok=True)
    tmp = AUTH.with_name("browser.new.json")  # keeps the current login if this one fails
    if browser:
        try:
            import_cookies(browser, tmp)
        except Exception as e:
            raise SystemExit(f"Could not read the login from {browser}: {e}")
    else:
        headers = Path(path).read_text(encoding="utf-8-sig") if path else None
        if not path:
            print("Paste the request headers, press Enter and then Ctrl+D.")
        ytmusicapi.setup(filepath=str(tmp), headers_raw=headers)
    codes = []
    session = requests.Session()
    session.hooks["response"].append(lambda r, **kw: codes.append(r.status_code))
    try:
        YTMusic(str(tmp), requests_session=session).get_library_playlists(limit=1)
    except Exception as e:
        tmp.unlink()
        raise SystemExit(f"Login failed (HTTP {codes[-1] if codes else 'no response'}). "
                         f"Copy fresh headers and try again: {e}")
    tmp.replace(AUTH)
    if browser:
        FROM.write_text(browser)
    else:
        FROM.unlink(missing_ok=True)
    print(f"Login saved to {AUTH}")


def search_soundcloud(query, limit):
    from yt_dlp import YoutubeDL
    with YoutubeDL({"quiet": True, "no_warnings": True, "ignoreerrors": True}) as ydl:
        info = ydl.extract_info(f"scsearch{min(limit, 10)}:{query}", download=False)
    return [Track(e["webpage_url"], e.get("title", "?"), e.get("uploader") or "",
                  duration=e.get("duration") or 0, art=e.get("thumbnail") or "")
            for e in (info or {}).get("entries", []) if e]


SEARCH = {"youtube": search_youtube, "soundcloud": search_soundcloud}


class Quiet:
    """Keeps yt-dlp messages from corrupting the screen."""
    def debug(self, msg): pass
    warning = error = debug


def extract_stream(url):
    from yt_dlp import YoutubeDL
    opts = {"format": "bestaudio/best", "noplaylist": True, "quiet": True, "logger": Quiet()}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return info["url"], (info.get("http_headers") or {}).get("User-Agent", "")


async def connect(path):
    """Opens mpv's IPC channel: a Unix socket, or a named pipe on Windows."""
    if not WINDOWS:
        return await asyncio.open_unix_connection(path, limit=2**20)
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=2**20)
    protocol = asyncio.StreamReaderProtocol(reader)
    transport, _ = await loop.create_pipe_connection(lambda: protocol, path)
    return reader, asyncio.StreamWriter(transport, protocol, reader, loop)


class Mpv:
    def __init__(self, extra):
        self.extra, self.proc, self.writer = extra, None, None

    async def start(self):
        exe = shutil.which("mpv")
        if not exe:
            raise SystemExit("mpv not found in PATH")
        self.dir = tempfile.mkdtemp(prefix="nctune-")
        sock = rf"\\.\pipe\nctune-{os.getpid()}" if WINDOWS else os.path.join(self.dir, "mpv.sock")
        # lets mpv find the yt-dlp installed alongside (pipx/venv)
        env = os.environ | {"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
        self.proc = await asyncio.create_subprocess_exec(
            exe, "--idle=yes", "--no-video", "--no-terminal", "--ytdl-format=bestaudio/best",
            f"--input-ipc-server={sock}", *self.extra, env=env)
        for _ in range(100):
            try:
                self.reader, self.writer = await connect(sock)
                break
            except OSError:
                await asyncio.sleep(0.05)
        else:
            raise SystemExit("could not connect to mpv (check mpv_args)")
        for i, prop in enumerate(("time-pos", "duration", "pause", "volume"), 1):
            self.cmd("observe_property", i, prop)

    def cmd(self, *args):
        if self.writer and not self.writer.is_closing():
            self.writer.write(json.dumps({"command": args}).encode() + b"\n")

    async def stop(self):
        self.cmd("quit")
        if self.proc:
            try:
                await asyncio.wait_for(self.proc.wait(), 2)
            except asyncio.TimeoutError:
                self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)


class App:
    def __init__(self, screen, cfg):
        self.screen, self.cfg = screen, cfg
        self.keys = {v: k for k, v in cfg["keys"].items()}
        self.mpv = Mpv(cfg["mpv_args"])
        self.source = cfg["source"] if cfg["source"] in SOURCES else "youtube"
        self.results, self.queue = [], []
        self.view, self.sel = "search", 0
        self.current, self.idx = None, -1
        self.pos, self.duration, self.paused = 0, 0, False
        self.volume = cfg["volume"]
        self.shuffle, self.repeat = False, "off"
        self.typing = None  # search text while typing
        self.status = "Press / to search"
        self.running, self.mpris, self.task = True, None, None
        # custom yt-dlp options (e.g. cookies) only apply through mpv, so don't bypass it
        self.direct = not any("ytdl" in a for a in cfg["mpv_args"])
        self.cache, self.loading, self.used_direct = {}, None, False
        self.hover, self.hover_since = None, 0

    def items(self):
        return self.results if self.view == "search" else self.queue

    def notify(self):
        if self.mpris:
            self.mpris.update()

    def play(self, i):
        self.idx, self.current = i, self.queue[i]
        self.pos, self.duration, self.paused = 0, self.current.duration, False
        self.cancel_loading()
        self.mpv.cmd("stop")
        self.status = "Loading…"
        self.loading = asyncio.create_task(self.start_track(self.current.url))
        if not self.shuffle and i + 1 < len(self.queue):
            self.prefetch(self.queue[i + 1].url)
        self.notify()

    def cancel_loading(self):
        if self.loading:
            self.loading.cancel()

    def prefetch(self, url):
        """Resolves the audio link ahead of time; links are reused for one hour."""
        if not self.direct or url.startswith("playlist:"):
            return None
        entry = self.cache.get(url)
        if not entry or time.monotonic() - entry[0] > 3600:
            task = asyncio.create_task(asyncio.to_thread(extract_stream, url))
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            entry = self.cache[url] = (time.monotonic(), task)
        return entry[1]

    async def start_track(self, url):
        target, agent = url, ""
        if task := self.prefetch(url):
            try:
                target, agent = await asyncio.shield(task)
            except Exception:
                self.cache.pop(url, None)  # let mpv try on its own
        self.used_direct = target != url
        if agent:
            self.mpv.cmd("set_property", "user-agent", agent)
        self.mpv.cmd("loadfile", target)
        self.mpv.cmd("set_property", "pause", self.paused)

    def stop(self):
        self.cancel_loading()
        self.current, self.idx, self.pos = None, -1, 0
        self.mpv.cmd("stop")
        self.notify()

    def next(self, auto=False):
        n = len(self.queue)
        if auto and self.repeat == "one" and 0 <= self.idx < n:
            self.play(self.idx)
        elif self.shuffle and n > 1:
            self.play(random.choice([i for i in range(n) if i != self.idx]))
        elif self.idx + 1 < n:
            self.play(self.idx + 1)
        elif self.repeat == "all" and n:
            self.play(0)
        else:
            self.stop()

    def prev(self):
        if self.queue:
            self.play(max(self.idx - 1, 0))

    def set_pause(self, value):
        self.mpv.cmd("set_property", "pause", value)

    def toggle(self):
        if self.current:
            self.set_pause(not self.paused)
        elif self.queue:
            self.play(0)

    def set_volume(self, v):
        self.volume = max(0, min(100, int(v)))
        self.mpv.cmd("set_property", "volume", self.volume)
        self.notify()

    def seek(self, secs):
        if self.current:
            self.mpv.cmd("seek", secs, "relative")
            self.pos = max(0, self.pos + secs)
            if self.mpris:
                self.mpris.seeked()

    async def read_mpv(self):
        while line := await self.mpv.reader.readline():
            msg = json.loads(line)
            if msg.get("event") == "property-change":
                name, data = msg["name"], msg.get("data")
                if data is None:
                    continue
                if name == "time-pos":
                    self.pos = data
                elif name == "duration":
                    self.duration = data
                    self.notify()
                elif name == "pause":
                    self.paused = data
                    self.notify()
                else:
                    self.volume = round(data)
            elif msg.get("event") == "file-loaded":
                self.status = ""
            elif msg.get("event") == "end-file":
                if msg.get("reason") == "eof":
                    self.next(auto=True)
                elif msg.get("reason") == "error" and self.used_direct and self.current:
                    self.used_direct = False
                    self.cache.pop(self.current.url, None)
                    self.mpv.cmd("loadfile", self.current.url)
                elif msg.get("reason") == "error":
                    self.status = "Playback error (update yt-dlp and check that deno is installed)"
                    self.stop()
        self.status = "mpv exited"

    def load(self, fn, *args):
        if self.task:
            self.task.cancel()
        self.task = asyncio.create_task(self.fetch(fn, *args))

    async def fetch(self, fn, *args):
        self.status = "Loading…"
        try:
            found = await asyncio.to_thread(fn, *args)
        except Exception as e:
            self.status = f"Failed to load: {e}"
            return
        self.results, self.view, self.sel = found, "search", 0
        self.status = f"{len(found)} result(s)"

    def handle(self, key):
        if self.typing is not None:
            if key == "esc":
                self.typing = None
            elif key == "enter":
                query, self.typing = self.typing.strip(), None
                if query:
                    self.load(SEARCH[self.source], query, self.cfg["search_limit"])
            elif key == "backspace":
                self.typing = self.typing[:-1]
            elif key == "space":
                self.typing += " "
            elif len(key) == 1:
                self.typing += key
            return
        # arrow keys always work, besides the configured keys
        action = {"up": "up", "down": "down", "left": "seek_back", "right": "seek_fwd"}.get(key) or self.keys.get(key)
        items = self.items()
        if action == "quit":
            self.running = False
        elif action == "search":
            self.typing = ""
        elif action in ("up", "down"):
            self.sel += 1 if action == "down" else -1
        elif action in ("liked", "playlists"):
            if AUTH.exists():
                self.load(liked_songs if action == "liked" else library_playlists)
            else:
                self.status = "Log in first: nctune login"
        elif action == "play" and items and items[self.sel].url.startswith("playlist:"):
            self.load(playlist_tracks, items[self.sel].url.removeprefix("playlist:"))
        elif action == "play" and items:
            if self.view == "search":
                self.queue = list(items)
            self.play(self.sel)
        elif action == "add" and self.view == "search" and items and not items[self.sel].url.startswith("playlist:"):
            self.queue.append(items[self.sel])
            self.status = f"Added: {items[self.sel].title}"
        elif action == "remove" and self.view == "queue" and items:
            del self.queue[self.sel]
            if self.sel <= self.idx:
                self.idx -= 1
        elif action == "pause":
            self.toggle()
        elif action == "next":
            self.next()
        elif action == "prev":
            self.prev()
        elif action in ("seek_back", "seek_fwd"):
            self.seek(5 if action == "seek_fwd" else -5)
        elif action in ("vol_up", "vol_down"):
            self.set_volume(self.volume + (5 if action == "vol_up" else -5))
        elif action == "shuffle":
            self.shuffle = not self.shuffle
        elif action == "repeat":
            self.repeat = {"off": "all", "all": "one", "one": "off"}[self.repeat]
        elif action == "view":
            self.view, self.sel = ("queue" if self.view == "search" else "search"), 0
        elif action == "source":
            self.source = SOURCES[(SOURCES.index(self.source) + 1) % len(SOURCES)]
            self.status = f"Source: {self.source}"
        self.sel = max(0, min(self.sel, len(self.items()) - 1))

    def line(self, y, text, attr=0):
        h, w = self.screen.getmaxyx()
        if 0 <= y < h:
            try:
                self.screen.addnstr(y, 0, text, w - 1, attr)
            except curses.error:
                pass

    def draw(self):
        self.screen.erase()
        h, w = self.screen.getmaxyx()
        accent = curses.color_pair(1) | curses.A_BOLD
        self.line(0, f" nctune  [{self.view.upper()}]  source: {self.source}", accent)
        rows = max(1, h - 5)
        top = max(0, self.sel - rows + 1)
        for row, t in enumerate(self.items()[top:top + rows]):
            i = top + row
            mark = "▶" if t is self.current else " "
            text = f"{mark} {t.title} — {t.artist}"
            self.line(row + 1, f"{text[:w - 9]:<{max(0, w - 9)}} {clock(t.duration)}",
                      curses.A_REVERSE if i == self.sel else 0)
        t = self.current
        self.line(h - 4, "─" * w, accent)
        self.line(h - 3, f"{'⏸' if self.paused else '▶'} {t.title} — {t.artist}" if t else "Nothing playing", accent)
        size = max(10, w - 18)
        done = int(size * min(1, self.pos / self.duration)) if self.duration else 0
        self.line(h - 2, f"{clock(self.pos)} {'━' * done}{'·' * (size - done)} {clock(self.duration)}")
        bottom = (f"Search: {self.typing}_" if self.typing is not None else
                  f"vol {self.volume}% | shuffle {'on' if self.shuffle else 'off'} | repeat {self.repeat} | {self.status}")
        self.line(h - 1, bottom)
        self.screen.refresh()

    def read_keys(self):
        special = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_LEFT: "left",
                   curses.KEY_RIGHT: "right", curses.KEY_ENTER: "enter", curses.KEY_BACKSPACE: "backspace"}
        names = {"\n": "enter", "\r": "enter", "\t": "tab", " ": "space",
                 "\x7f": "backspace", "\b": "backspace", "\x1b": "esc"}
        while True:
            try:
                key = self.screen.get_wch()
            except curses.error:
                return
            if key == curses.KEY_RESIZE and WINDOWS:
                curses.resize_term(0, 0)
            name = special.get(key) if isinstance(key, int) else names.get(key, key)
            if name:
                self.handle(name)

    def prefetch_hovered(self):
        items = self.items()
        url = items[self.sel].url if items else None
        if url != self.hover:
            self.hover, self.hover_since = url, time.monotonic()
        elif url and time.monotonic() - self.hover_since > 0.7:
            self.prefetch(url)

    async def run(self):
        curses.curs_set(0)
        if hasattr(curses, "set_escdelay"):
            curses.set_escdelay(25)
        curses.use_default_colors()
        color = getattr(curses, f"COLOR_{self.cfg['accent'].upper()}", curses.COLOR_RED)
        curses.init_pair(1, color, -1)
        self.screen.nodelay(True)
        await self.mpv.start()
        reader = None
        try:
            self.set_volume(self.volume)
            reader = asyncio.create_task(self.read_mpv())
            if sys.platform not in ("darwin", "win32"):
                try:
                    from mpris import start_mpris
                    self.mpris = await start_mpris(self)
                except Exception as e:
                    self.status = f"MPRIS unavailable: {e}"
            while self.running:
                self.read_keys()
                self.draw()
                self.prefetch_hovered()
                await asyncio.sleep(0.05)
        finally:
            if reader:
                reader.cancel()
            await self.mpv.stop()


def clock(secs):
    m, s = divmod(int(secs or 0), 60)
    return f"{m:02}:{s:02}"


def main():
    locale.setlocale(locale.LC_ALL, "")
    if sys.argv[1:2] == ["login"]:
        return login(*sys.argv[2:3])
    if sys.argv[1:] == ["logout"]:
        AUTH.unlink(missing_ok=True)
        FROM.unlink(missing_ok=True)
        return print("Logged out")
    cfg = load_config()
    try:
        curses.wrapper(lambda screen: asyncio.run(App(screen, cfg).run()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
