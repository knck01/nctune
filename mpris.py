"""MPRIS2 interface (Linux/BSD with D-Bus)."""
from dbus_fast import PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method, signal

RO = PropertyAccess.READ


class Root(ServiceInterface):
    def __init__(self, app):
        super().__init__("org.mpris.MediaPlayer2")
        self.app = app

    @method()
    def Raise(self):
        pass

    @method()
    def Quit(self):
        self.app.running = False

    @dbus_property(access=RO)
    def CanQuit(self) -> "b":
        return True

    @dbus_property(access=RO)
    def CanRaise(self) -> "b":
        return False

    @dbus_property(access=RO)
    def HasTrackList(self) -> "b":
        return False

    @dbus_property(access=RO)
    def Identity(self) -> "s":
        return "nctune"

    @dbus_property(access=RO)
    def SupportedUriSchemes(self) -> "as":
        return []

    @dbus_property(access=RO)
    def SupportedMimeTypes(self) -> "as":
        return []


class Player(ServiceInterface):
    def __init__(self, app):
        super().__init__("org.mpris.MediaPlayer2.Player")
        self.app = app

    def track_id(self):
        return f"/org/nctune/track/{max(self.app.idx, 0)}"

    @method()
    def Next(self):
        self.app.next()

    @method()
    def Previous(self):
        self.app.prev()

    @method()
    def Pause(self):
        self.app.set_pause(True)

    @method()
    def Play(self):
        if self.app.current:
            self.app.set_pause(False)
        else:
            self.app.toggle()

    @method()
    def PlayPause(self):
        self.app.toggle()

    @method()
    def Stop(self):
        self.app.stop()

    @method()
    def Seek(self, offset: "x"):
        self.app.seek(offset / 1e6)

    @method()
    def SetPosition(self, track: "o", position: "x"):
        if track == self.track_id():
            self.app.seek(position / 1e6 - self.app.pos)

    @method()
    def OpenUri(self, uri: "s"):
        pass

    @signal()
    def Seeked(self) -> "x":
        return int(self.app.pos * 1e6)

    @dbus_property(access=RO)
    def PlaybackStatus(self) -> "s":
        if not self.app.current:
            return "Stopped"
        return "Paused" if self.app.paused else "Playing"

    @dbus_property(access=RO)
    def Metadata(self) -> "a{sv}":
        t = self.app.current
        if not t:
            return {}
        return {
            "mpris:trackid": Variant("o", self.track_id()),
            "mpris:length": Variant("x", int(self.app.duration * 1e6)),
            "mpris:artUrl": Variant("s", t.art),
            "xesam:title": Variant("s", t.title),
            "xesam:artist": Variant("as", [t.artist]),
            "xesam:album": Variant("s", t.album),
            "xesam:url": Variant("s", t.url),
        }

    @dbus_property()
    def Volume(self) -> "d":
        return self.app.volume / 100

    @Volume.setter
    def Volume(self, value: "d"):
        self.app.set_volume(round(value * 100))

    @dbus_property(access=RO)
    def Position(self) -> "x":
        return int(self.app.pos * 1e6)

    @dbus_property(access=RO)
    def Rate(self) -> "d":
        return 1.0

    @dbus_property(access=RO)
    def MinimumRate(self) -> "d":
        return 1.0

    @dbus_property(access=RO)
    def MaximumRate(self) -> "d":
        return 1.0

    @dbus_property(access=RO)
    def CanGoNext(self) -> "b":
        return True

    @dbus_property(access=RO)
    def CanGoPrevious(self) -> "b":
        return True

    @dbus_property(access=RO)
    def CanPlay(self) -> "b":
        return True

    @dbus_property(access=RO)
    def CanPause(self) -> "b":
        return True

    @dbus_property(access=RO)
    def CanSeek(self) -> "b":
        return True

    @dbus_property(access=RO)
    def CanControl(self) -> "b":
        return True

    def update(self):
        self.emit_properties_changed({
            "PlaybackStatus": self.PlaybackStatus,
            "Metadata": self.Metadata,
            "Volume": self.Volume,
        })

    def seeked(self):
        self.Seeked()


async def start_mpris(app):
    bus = await MessageBus().connect()
    player = Player(app)
    bus.export("/org/mpris/MediaPlayer2", Root(app))
    bus.export("/org/mpris/MediaPlayer2", player)
    await bus.request_name("org.mpris.MediaPlayer2.nctune")
    return player
