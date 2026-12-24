"""Keyboard and screen handling shared by every menu."""

import time

try:
    import msvcrt
except ImportError:
    msvcrt = None

from rich.live import Live
from rich.text import Text


# Windows sends these keys in two parts: a prefix and one of these letters.
SPECIAL_KEYS = {
    "H": "up", "P": "down", "K": "left", "M": "right",
    "G": "home", "O": "end", "I": "pgup", "Q": "pgdn",
}
CONTROL_KEYS = {"\r": "enter", "\n": "enter", "\x1b": "esc", "\b": "backspace"}
SELECTED_STYLE = "bold reverse"


class Keyboard:
    """Returns key presses as a character or as a name such as "up" or "enter"."""

    ENTER_AFTER_SHORTCUT_SECONDS = 0.6

    def __init__(self):
        self._shortcut_used = False
        self._ignore_enter_until = 0

    def shortcut_used(self):
        """Ignore an ENTER typed right after a number, a habit from the old menus.

        Otherwise it would choose something on the screen that the number opened.
        """
        self._shortcut_used = True

    def read(self):
        """Return the next key, or "" if there is none or it means nothing here."""
        if self._shortcut_used:
            # Counted from now, because opening a screen may have taken a while.
            self._shortcut_used = False
            self._ignore_enter_until = time.monotonic() + self.ENTER_AFTER_SHORTCUT_SECONDS
        if msvcrt is None or not msvcrt.kbhit():
            return ""
        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):
            key = SPECIAL_KEYS.get(msvcrt.getwch(), "")
        elif key == "\x03":
            raise KeyboardInterrupt
        else:
            key = CONTROL_KEYS.get(key, key)
        ignored = key == "enter" and time.monotonic() < self._ignore_enter_until
        self._ignore_enter_until = 0
        return "" if ignored else key


keyboard = Keyboard()


class Display:
    """One full-screen view shared by nested menus, so changing screen does not flicker."""

    def __init__(self, console):
        self.console = console
        self.interactive = msvcrt is not None and console.is_terminal
        self._live = None
        self._depth = 0

    def __enter__(self):
        if self._depth == 0 and self.interactive:
            self._live = Live(console=self.console, screen=True, auto_refresh=False)
            self._live.start()
        self._depth += 1
        return self

    def __exit__(self, *_exc):
        self._depth -= 1
        if self._depth == 0 and self._live:
            self._live.stop()
            self._live = None

    def show(self, renderable):
        if self._live:
            self._live.update(renderable, refresh=True)
        else:
            self.console.clear()
            self.console.print(renderable)

    def run(self, draw, handle, tick=None, interrupt=None):
        """Show a screen until ``handle(key)`` returns something other than None.

        ``tick`` runs all the time and returns True to redraw. ``interrupt`` may take
        over the display (see AutoLiveGame); this screen then continues as it was.
        """
        with self:
            size = None
            while True:
                if interrupt is not None and interrupt.pending():
                    interrupt.open()
                    size = None
                changed = tick() if tick else False
                if changed or size != self.console.size:
                    size = self.console.size
                    self.show(draw())
                if self.interactive:
                    keys = [keyboard.read()]
                else:
                    # Without a real terminal, a typed line stands for its keys.
                    keys = list(input()) or ["enter"]
                for key in keys:
                    if key:
                        size = None
                        result = handle(key)
                        if result is not None:
                            return result
                if self.interactive and not keys[0]:
                    time.sleep(0.03)


def move(index, key, count, page=10):
    """Return the selected row after a movement key. Up and down wrap around."""
    if not count:
        return 0
    if key == "up":
        return (index - 1) % count
    if key == "down":
        return (index + 1) % count
    target = {"home": 0, "end": count - 1, "pgup": index - page, "pgdn": index + page}
    return max(0, min(count - 1, target.get(key, index)))


def first_visible(index, count, rows):
    """Return the first row to show so that the selected one is on screen."""
    return max(0, min(index - rows // 2, count - rows))


def row(label, selected, style=""):
    """One list row. The marker shows the selection without relying on colour."""
    text = Text("> " if selected else "  ", no_wrap=True, overflow="ellipsis")
    text.append_text(label if isinstance(label, Text) else Text(label, style=style))
    if selected:
        text.stylize(SELECTED_STYLE)
    return text


def line(value, style=""):
    return Text(value, style=style, no_wrap=True, overflow="ellipsis")
