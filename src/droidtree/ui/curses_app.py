"""Minimal curses front-end for the menuconfig state machine."""

from __future__ import annotations

import curses

from droidtree.ui.menuconfig import MenuConfigState, render_screen


def map_key(ch: int) -> str | None:
    """Map a curses key code to a state-machine key token."""
    if ch in (curses.KEY_UP, ord("k")):
        return "UP"
    if ch in (curses.KEY_DOWN, ord("j")):
        return "DOWN"
    if ch == curses.KEY_LEFT:
        return "LEFT"
    if ch == curses.KEY_RIGHT:
        return "RIGHT"
    if ch in (curses.KEY_ENTER, 10, 13):
        return "ENTER"
    if ch in (curses.KEY_BACKSPACE, 127, 8):
        return "BACKSPACE"
    if ch == 27:
        return "ESC"
    if ch == ord(" "):
        return "SPACE"
    if ch in (ord("?"), ord("h")):
        return "HELP"
    if ch == ord("s"):
        return "SAVE"
    if ch == ord("q"):
        return "QUIT"
    return None


def run_curses_ui(state: MenuConfigState) -> None:
    """Run the interactive menuconfig loop until the user exits."""

    def _main(stdscr) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)
        while not state.exit_requested:
            try:
                height, width = stdscr.getmaxyx()
            except curses.error:
                height, width = 24, 80
            rendered = render_screen(state, width=width, height=height)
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
            ch = stdscr.getch()
            if ch == curses.KEY_RESIZE:
                continue
            token = map_key(ch)
            if token is not None:
                state.handle_key(token)

    curses.wrapper(_main)
