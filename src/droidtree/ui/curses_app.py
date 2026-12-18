"""Minimal curses front-end for the menuconfig state machine."""

from __future__ import annotations

import curses
import threading
from typing import Callable, TypeVar

from droidtree.ui.menuconfig import (
    MenuConfigState,
    RenderedScreen,
    WelcomeState,
    handle_mouse,
    render_loading_screen,
    render_screen,
)

T = TypeVar("T")


def map_key(ch: int, *, text_input: bool = False) -> str | None:
    """Map a curses key code to a state-machine key token.

    When ``text_input`` is true (the codename dialog is open), printable
    characters become ``CHAR:<c>`` tokens so letters like ``q``, ``s`` or ``h``
    can be typed instead of triggering shortcuts.
    """
    if ch in (curses.KEY_BACKSPACE, 127, 8):
        return "BACKSPACE"
    if ch in (curses.KEY_ENTER, 10, 13):
        return "ENTER"
    if ch == 27:
        return "ESC"
    if text_input:
        if 32 <= ch < 127:
            return f"CHAR:{chr(ch)}"
        return None
    if ch in (curses.KEY_UP, ord("k")):
        return "UP"
    if ch in (curses.KEY_DOWN, ord("j")):
        return "DOWN"
    if ch == curses.KEY_LEFT:
        return "LEFT"
    if ch == curses.KEY_RIGHT:
        return "RIGHT"
    if ch == ord(" "):
        return "SPACE"
    if ch in (ord("?"), ord("h")):
        return "HELP"
    if ch == ord("s"):
        return "SAVE"
    if ch == ord("q"):
        return "QUIT"
    if 32 <= ch < 127:
        return f"CHAR:{chr(ch)}"
    return None


def map_mouse(bstate: int, x: int, y: int) -> tuple[str, int, int] | None:
    """Map a curses mouse state to ``(token, x, y)``."""
    wheel_up = curse_const("BUTTON4_PRESSED") | curse_const("BUTTON4_CLICKED")
    wheel_down = curse_const("BUTTON5_PRESSED") | curse_const("BUTTON5_CLICKED")
    if bstate & wheel_up:
        return ("WHEEL_UP", x, y)
    if bstate & wheel_down:
        return ("WHEEL_DOWN", x, y)
    left = curse_const("BUTTON1_CLICKED") | curse_const("BUTTON1_PRESSED")
    if bstate & left:
        return ("CLICK", x, y)
    return None


def curse_const(name: str) -> int:
    value = getattr(curses, name, 0)
    return value if isinstance(value, int) else 0


def _enable_mouse(stdscr) -> None:
    try:
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
    except (curses.error, AttributeError):
        pass


def _screen_size(stdscr) -> tuple[int, int]:
    try:
        return stdscr.getmaxyx()
    except curses.error:
        return 24, 80


def _draw(stdscr, rendered: RenderedScreen, height: int, width: int) -> None:
    stdscr.erase()
    for row, line in enumerate(rendered.lines[:height]):
        attr = curses.A_REVERSE if rendered.highlight == row else curses.A_NORMAL
        if row == 0:
            attr |= curses.A_BOLD
        try:
            stdscr.addstr(row, 0, line[: max(0, width - 1)], attr)
        except curses.error:
            pass
    stdscr.refresh()


def _draw_loading(
    stdscr, codename: str, message: str, frame: int
) -> None:
    height, width = _screen_size(stdscr)
    rendered = render_loading_screen(
        codename, message, frame=frame, width=width, height=height
    )
    _draw(stdscr, rendered, height, width)


def run_loading_screen(codename: str, message: str, task: Callable[[], T]) -> T:
    """Run ``task`` in a worker thread while showing an animated loading screen.

    Curses stays active so the terminal does not blank out between the start
    screen and the configuration screen (or while GitHub data is fetched).
    """

    result: dict[str, object] = {}

    def runner() -> None:
        try:
            result["value"] = task()
        except BaseException as exc:  # noqa: BLE001 - re-raised on the main thread
            result["error"] = exc

    worker = threading.Thread(target=runner, daemon=True)
    worker.start()

    def _main(stdscr) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.timeout(100)
        frame = 0
        while True:
            alive = worker.is_alive()
            if alive:
                _draw_loading(stdscr, codename, message, frame)
                frame += 1
            height, width = _screen_size(stdscr)
            if not alive:
                break
            stdscr.getch()  # drains input/resize during a 100ms wait

    if worker.is_alive():
        curses.wrapper(_main)
    worker.join()
    if "error" in result:
        raise result["error"]  # type: ignore[misc]
    return result.get("value")  # type: ignore[return-value]


def run_curses_ui(state: MenuConfigState | WelcomeState) -> None:
    """Run the interactive menuconfig loop until the user exits."""

    def _dispatch(stdscr, action) -> None:
        """Run a key/mouse action in a worker thread, showing a spinner if it blocks."""
        result: dict[str, object] = {}

        def runner() -> None:
            try:
                action()
            except BaseException as exc:  # noqa: BLE001 - re-raised on main thread
                result["error"] = exc

        worker = threading.Thread(target=runner, daemon=True)
        worker.start()
        frame = 0
        while worker.is_alive():
            worker.join(timeout=0.08)
            if not worker.is_alive():
                break
            message = getattr(state, "loading_message", None) or "Working…"
            _draw_loading(stdscr, state.codename, message, frame)
            frame += 1
        if "error" in result:
            raise result["error"]  # type: ignore[misc]

    def _main(stdscr) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)
        _enable_mouse(stdscr)
        while not state.exit_requested:
            height, width = _screen_size(stdscr)
            rendered = render_screen(state, width=width, height=height)
            _draw(stdscr, rendered, height, width)
            ch = stdscr.getch()
            if ch == curses.KEY_RESIZE:
                continue
            if ch == curses.KEY_MOUSE:
                try:
                    _, mouse_x, mouse_y, _, bstate = curses.getmouse()
                except (curses.error, AttributeError):
                    continue
                mouse = map_mouse(bstate, mouse_x, mouse_y)
                if mouse is not None:
                    mouse_token, mouse_x, mouse_y = mouse
                    _dispatch(
                        stdscr,
                        lambda t=mouse_token, mx=mouse_x, my=mouse_y, r=rendered: handle_mouse(
                            state, r, t, mx, my
                        ),
                    )
                continue
            dialog = getattr(state, "dialog", None)
            text_input = dialog is not None and getattr(dialog, "kind", "") == "input"
            token = map_key(ch, text_input=text_input)
            if token is not None:
                _dispatch(stdscr, lambda t=token: state.handle_key(t))

    curses.wrapper(_main)
