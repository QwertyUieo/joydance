"""JoyDance tray app for Windows. Put next to menu_nav.py and run with pythonw."""
import asyncio
import ctypes
import ipaddress
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

# In an exe, __file__ is in a temporary folder, so save files beside the exe instead
APP_DIR = os.path.dirname(os.path.abspath(
    sys.executable if getattr(sys, "frozen", False) else __file__))
if sys.stdout is None:  # pythonw has no console, so log to a file
    sys.stdout = sys.stderr = open(os.path.join(APP_DIR, "joydance.log"), "w",
                                   buffering=1, encoding="utf-8")

import hid
import pystray
from PIL import ImageTk

from icon import make_icon
from joydance import JoyDance
from menu_nav import MenuNav
from pycon.constants import JOYCON_PRODUCT_IDS, JOYCON_VENDOR_ID
from pycon.joycon import JoyCon

CONFIG_PATH = os.path.join(APP_DIR, "gui_config.json")
MAX_PLAYERS = 6
RETRY_SECONDS = 3
STALE_SECONDS = 3  # no input reports for this long means the Joy-Con is gone
COLORS = {"idle": "#8a8f98", "waiting": "#f2a900", "connected": "#1fa85a"}


class Player:
    def __init__(self, joycon):
        self.joycon = joycon
        self.side = "Left" if joycon.is_left() else "Right"
        self.connected = False
        self.last_seen = time.monotonic()
        self.task = None
        joycon.register_update_hook(self._seen)

    def _seen(self, _joycon):
        self.last_seen = time.monotonic()


class Engine(threading.Thread):
    """Finds Joy-Cons, keeps each one connected to the game, drives the menus."""

    def __init__(self, host, menu_nav):
        super().__init__(daemon=True)
        self.host = host
        self.menu_enabled = menu_nav
        self.players = {}  # serial -> Player
        self.stopping = threading.Event()

    def run(self):
        asyncio.run(self._main())

    async def _main(self):
        jobs = [asyncio.create_task(self._scan()), asyncio.create_task(self._navigate())]
        while not self.stopping.is_set():
            await asyncio.sleep(0.1)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for serial in list(self.players):
            await self._remove(serial)

    async def _scan(self):
        loop = asyncio.get_running_loop()
        while True:
            now = time.monotonic()
            for serial, player in list(self.players.items()):
                if now - player.last_seen > STALE_SECONDS:
                    await self._remove(serial)
            try:
                found = hid.enumerate(JOYCON_VENDOR_ID, 0)
            except Exception as e:
                print("Joy-Con scan failed:", e)
                found = []
            for info in found:
                serial, product = info.get("serial_number"), info["product_id"]
                if (product not in JOYCON_PRODUCT_IDS or serial in self.players
                        or len(self.players) >= MAX_PLAYERS):
                    continue
                try:  # opening reads calibration and can take a few seconds
                    joycon = await loop.run_in_executor(
                        None, JoyCon, JOYCON_VENDOR_ID, product, serial)
                except Exception as e:
                    print("Could not open Joy-Con:", e)
                    continue
                player = self.players[serial] = Player(joycon)
                player.task = asyncio.create_task(self._session(player))
            await asyncio.sleep(2)

    async def _session(self, player):
        while True:
            host = self.host
            game = JoyDance(player.joycon, host,
                            on_connected=lambda: setattr(player, "connected", True))
            run = asyncio.create_task(game.run())
            try:
                while not run.done() and host == self.host:
                    await asyncio.wait([run], timeout=0.5)
                if run.done():
                    run.result()
            except Exception as e:
                print("Waiting for the game:", e)
            finally:
                run.cancel()
                player.connected = False
            await asyncio.sleep(RETRY_SECONDS)

    async def _remove(self, serial):
        player = self.players.pop(serial)
        player.task.cancel()
        await asyncio.gather(player.task, return_exceptions=True)
        try:
            player.joycon._close()
        except Exception as e:
            print("Error closing Joy-Con:", e)

    async def _navigate(self):
        nav = MenuNav()
        try:
            while True:
                first = next(iter(self.players.values()), None)
                nav.update(first.joycon if first and self.menu_enabled else None)
                await asyncio.sleep(1 / 60)
        finally:
            nav.release_all()  # never leave a key stuck down

    def snapshot(self):
        return [(p.side, p.connected) for p in list(self.players.values())]


def load_config():
    config = {"host": "127.0.0.1", "menu_nav": True}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            config.update(json.load(f))
    except (OSError, ValueError):
        pass
    return config


class App:
    def __init__(self):
        first_run = not os.path.exists(CONFIG_PATH)
        config = load_config()
        self.events = queue.Queue()  # tray thread -> Tk thread
        self.state = None
        self.connected_count = 0

        self.root = tk.Tk()
        self.root.title("JoyDance")
        self.window_icon = ImageTk.PhotoImage(make_icon(size=64))
        self.root.iconphoto(True, self.window_icon)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.root.withdraw)

        frame = ttk.Frame(self.root, padding=16)
        frame.grid()
        self.status = tk.Label(frame, font=("Segoe UI Semibold", 13))
        self.status.grid(columnspan=2, sticky="w")
        self.list = ttk.Label(frame, width=44, justify="left")
        self.list.grid(columnspan=2, sticky="w", pady=(6, 14))

        ttk.Label(frame, text="Game's IP address").grid(row=2, column=0, sticky="w")
        self.host = tk.StringVar(value=config["host"])
        entry = ttk.Entry(frame, textvariable=self.host, width=18)
        entry.grid(row=2, column=1, sticky="e")
        entry.bind("<Return>", lambda _e: self.save())

        self.menu_nav = tk.BooleanVar(value=config["menu_nav"])
        ttk.Checkbutton(frame, text="Use Joy-Con to move through game menus",
                        variable=self.menu_nav, command=self.save
                        ).grid(columnspan=2, sticky="w", pady=8)
        self.message = ttk.Label(frame)
        self.message.grid(row=4, column=0, sticky="w")
        ttk.Button(frame, text="Save", command=self.save).grid(row=4, column=1, sticky="e")

        self.engine = Engine(config["host"], config["menu_nav"])
        self.icon = pystray.Icon(
            "JoyDance", make_icon(COLORS["idle"], 64), "JoyDance",
            pystray.Menu(
                pystray.MenuItem("Open JoyDance",
                                 lambda: self.events.put("show"), default=True),
                pystray.MenuItem("Quit", lambda: self.events.put("quit"))))

        if not first_run:
            self.root.withdraw()

    def save(self):
        host = self.host.get().strip()
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            self.message.config(text="Enter an address like 192.168.1.20")
            return
        self.engine.host = host
        self.engine.menu_enabled = self.menu_nav.get()
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump({"host": host, "menu_nav": self.menu_nav.get()}, f)
            self.message.config(text="Saved")
        except OSError:
            self.message.config(text="Couldn't save settings")

    def refresh(self):
        while not self.events.empty():
            if self.events.get() == "quit":
                self.quit()
                return
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()

        players = self.engine.snapshot()
        count = sum(connected for _, connected in players)
        if count:
            state, text = "connected", f"Connected to the game ({count})"
        elif players:
            state, text = "waiting", "Waiting for the game"
        else:
            state, text = "idle", "Waiting for a Joy-Con"

        self.status.config(text="● " + text, fg=COLORS[state])
        self.list.config(text="\n".join(
            f"Player {n}: {side} Joy-Con, {'connected' if ok else 'waiting'}"
            for n, (side, ok) in enumerate(players, 1))
            or "Pair a Joy-Con in Windows Bluetooth settings.")

        if state != self.state:
            self.state = state
            self.icon.icon = make_icon(COLORS[state], 64)
            self.icon.title = "JoyDance: " + text
        if count > self.connected_count:
            self.icon.notify(text, "JoyDance")
        self.connected_count = count
        self.root.after(300, self.refresh)

    def quit(self):
        self.engine.stopping.set()
        self.engine.join(timeout=5)
        self.icon.stop()
        self.root.destroy()

    def run(self):
        self.engine.start()
        self.icon.run_detached()
        self.refresh()
        self.root.mainloop()


if __name__ == "__main__":
    # A second copy would fight the first one for the Joy-Cons
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, "JoyDanceTrayApp")
    if ctypes.get_last_error() == 183:  # already exists
        sys.exit()
    App().run()
