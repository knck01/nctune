"""nctune: player TUI de YouTube Music e SoundCloud (mpv + curses)."""
import asyncio, curses, json, locale, os, random, shutil, sys, tempfile, tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "nctune" / "config.toml"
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
        CONFIG.write_text(DEFAULT_CONFIG)
    cfg, user = tomllib.loads(DEFAULT_CONFIG), tomllib.loads(CONFIG.read_text())
    keys = cfg["keys"] | user.pop("keys", {})
    return cfg | user | {"keys": keys}


def client():
    from ytmusicapi import YTMusic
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


def login():
    import readline
    import ytmusicapi
    os.umask(0o077)  # o arquivo contém os cookies da conta
    AUTH.parent.mkdir(parents=True, exist_ok=True)
    print("Cole os cabeçalhos da requisição, aperte Enter e depois Ctrl+D.")
    ytmusicapi.setup(filepath=str(AUTH))
    AUTH.chmod(0o600)
    try:
        client().get_library_playlists(limit=1)
    except Exception as e:
        AUTH.unlink()
        raise SystemExit(f"Login falhou, copie os cabeçalhos de novo: {e}")
    print(f"Login salvo em {AUTH}")


def search_soundcloud(query, limit):
    from yt_dlp import YoutubeDL
    with YoutubeDL({"quiet": True, "no_warnings": True, "ignoreerrors": True}) as ydl:
        info = ydl.extract_info(f"scsearch{min(limit, 10)}:{query}", download=False)
    return [Track(e["webpage_url"], e.get("title", "?"), e.get("uploader") or "",
                  duration=e.get("duration") or 0, art=e.get("thumbnail") or "")
            for e in (info or {}).get("entries", []) if e]


SEARCH = {"youtube": search_youtube, "soundcloud": search_soundcloud}


class Mpv:
    def __init__(self, extra):
        self.extra, self.proc, self.writer = extra, None, None

    async def start(self):
        if not shutil.which("mpv"):
            raise SystemExit("mpv não encontrado no PATH")
        self.dir = tempfile.mkdtemp(prefix="nctune-")
        sock = os.path.join(self.dir, "mpv.sock")
        # garante que o mpv ache o yt-dlp instalado junto (pipx/venv)
        env = os.environ | {"PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
        self.proc = await asyncio.create_subprocess_exec(
            "mpv", "--idle=yes", "--no-video", "--no-terminal", "--ytdl-format=bestaudio/best",
            f"--input-ipc-server={sock}", *self.extra, env=env)
        for _ in range(100):
            try:
                self.reader, self.writer = await asyncio.open_unix_connection(sock, limit=2**20)
                break
            except OSError:
                await asyncio.sleep(0.05)
        else:
            raise SystemExit("não foi possível conectar ao mpv (confira mpv_args)")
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
        self.view, self.sel = "busca", 0
        self.current, self.idx = None, -1
        self.pos, self.duration, self.paused = 0, 0, False
        self.volume = cfg["volume"]
        self.shuffle, self.repeat = False, "off"
        self.typing = None  # texto da busca enquanto digita
        self.status = "Aperte / para buscar"
        self.running, self.mpris, self.task = True, None, None

    def items(self):
        return self.results if self.view == "busca" else self.queue

    def notify(self):
        if self.mpris:
            self.mpris.update()

    def play(self, i):
        self.idx, self.current = i, self.queue[i]
        self.pos, self.duration, self.paused = 0, self.current.duration, False
        self.mpv.cmd("loadfile", self.current.url)
        self.mpv.cmd("set_property", "pause", False)
        self.notify()

    def stop(self):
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
            elif msg.get("event") == "end-file":
                if msg.get("reason") == "eof":
                    self.next(auto=True)
                elif msg.get("reason") == "error":
                    self.status = "Erro ao tocar (atualize o yt-dlp e confira se o deno está instalado)"
                    self.stop()
        self.status = "O mpv foi encerrado"

    def load(self, fn, *args):
        if self.task:
            self.task.cancel()
        self.task = asyncio.create_task(self.fetch(fn, *args))

    async def fetch(self, fn, *args):
        self.status = "Carregando…"
        try:
            found = await asyncio.to_thread(fn, *args)
        except Exception as e:
            self.status = f"Falha ao carregar: {e}"
            return
        self.results, self.view, self.sel = found, "busca", 0
        self.status = f"{len(found)} resultado(s)"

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
        # setas sempre funcionam, além das teclas configuradas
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
                self.status = "Faça login antes: nctune login"
        elif action == "play" and items and items[self.sel].url.startswith("playlist:"):
            self.load(playlist_tracks, items[self.sel].url.removeprefix("playlist:"))
        elif action == "play" and items:
            if self.view == "busca":
                self.queue = list(items)
            self.play(self.sel)
        elif action == "add" and self.view == "busca" and items and not items[self.sel].url.startswith("playlist:"):
            self.queue.append(items[self.sel])
            self.status = f"Adicionada: {items[self.sel].title}"
        elif action == "remove" and self.view == "fila" and items:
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
            self.view, self.sel = ("fila" if self.view == "busca" else "busca"), 0
        elif action == "source":
            self.source = SOURCES[(SOURCES.index(self.source) + 1) % len(SOURCES)]
            self.status = f"Fonte: {self.source}"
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
        self.line(0, f" nctune  [{self.view.upper()}]  fonte: {self.source}", accent)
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
        self.line(h - 3, f"{'⏸' if self.paused else '▶'} {t.title} — {t.artist}" if t else "Nada tocando", accent)
        size = max(10, w - 18)
        done = int(size * min(1, self.pos / self.duration)) if self.duration else 0
        self.line(h - 2, f"{clock(self.pos)} {'━' * done}{'·' * (size - done)} {clock(self.duration)}")
        bottom = (f"Buscar: {self.typing}_" if self.typing is not None else
                  f"vol {self.volume}% | aleatório {'on' if self.shuffle else 'off'} | repetir {self.repeat} | {self.status}")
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
            name = special.get(key) if isinstance(key, int) else names.get(key, key)
            if name:
                self.handle(name)

    async def run(self):
        curses.curs_set(0)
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
            if sys.platform != "darwin":
                try:
                    from mpris import start_mpris
                    self.mpris = await start_mpris(self)
                except Exception as e:
                    self.status = f"MPRIS indisponível: {e}"
            while self.running:
                self.read_keys()
                self.draw()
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
    if sys.argv[1:] == ["login"]:
        return login()
    if sys.argv[1:] == ["logout"]:
        AUTH.unlink(missing_ok=True)
        return print("Login removido")
    cfg = load_config()
    try:
        curses.wrapper(lambda screen: asyncio.run(App(screen, cfg).run()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
