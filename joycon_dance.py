"""Finds Joy-Cons and connects them to Just Dance on this PC.

Usage: python joycon_dance.py [game_ip]
"""
import asyncio
import socket
import sys
import time

import hid

from joydance import JoyDance
from menu_nav import MenuNav
from pycon import JoyCon
from pycon.constants import JOYCON_PRODUCT_IDS, JOYCON_VENDOR_ID

SCAN_INTERVAL = 2.0
RETRY_DELAY = 3.0
SILENCE_TIMEOUT = 2.0  # no input reports for this long = controller lost
LED_REFRESH = 2.0  # resend lights this often, in case one write is missed
LED_MENU = 0b0001  # first LED: controls the keyboard
LED_OTHER = 0b0010  # second LED: everyone else


def candidate_hosts():
    if len(sys.argv) > 1:
        return [sys.argv[1]]
    hosts = ['127.0.0.1']
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip.startswith(('192.168.', '10.')):
                hosts.append(ip)
    except OSError:
        pass
    return hosts


class Controller:
    def __init__(self, joycon, name):
        self.joycon = joycon
        self.name = name
        self.last_report = time.monotonic()
        self.task = None
        self.retry_at = 0.0
        self.attempts = 0
        self.last_error = None
        self.led = None
        self.led_sent_at = 0.0
        joycon.register_update_hook(self._on_report)

    def _on_report(self, _):
        self.last_report = time.monotonic()

    def alive(self):
        return time.monotonic() - self.last_report < SILENCE_TIMEOUT

    def set_led(self, mask):
        now = time.monotonic()
        if mask == self.led and now - self.led_sent_at < LED_REFRESH:
            return
        self.led, self.led_sent_at = mask, now
        try:
            # Subcommand 0x30 sets the player lights
            self.joycon._write_output_report(b"\x01", b"\x30", bytes([mask]))
        except (OSError, ValueError) as e:
            print('{}: could not set LED: {}'.format(self.name, e))

    async def connect(self, hosts):
        host = hosts[self.attempts % len(hosts)]
        self.attempts += 1

        def connected():
            self.last_error = None
            self.attempts -= 1  # reuse this address next time
            print('{}: connected to the game at {}'.format(self.name, host))

        try:
            await JoyDance(self.joycon, host, on_connected=connected).run()
            print('{}: the game closed the connection'.format(self.name))
        except Exception as e:
            error = type(e).__name__
            if error != self.last_error:
                print('{}: waiting for the game ({})'.format(self.name, error))
                self.last_error = error
        finally:
            self.retry_at = time.monotonic() + RETRY_DELAY

    def close(self):
        if self.task:
            self.task.cancel()
        try:
            self.joycon._close()
        except Exception as e:
            print('{}: error while closing: {}'.format(self.name, e))


def find_joycons():
    found = {}
    for dev in hid.enumerate(JOYCON_VENDOR_ID, 0):
        serial = dev.get('serial_number') or dev.get('serial')
        if serial and dev['product_id'] in JOYCON_PRODUCT_IDS and dev.get('product_string'):
            found[serial] = dev
    return found


async def scan(controllers):
    for serial, dev in find_joycons().items():
        if serial in controllers:
            continue
        try:
            # Opening blocks while reading calibration, so do it off the event loop
            joycon = await asyncio.to_thread(JoyCon, JOYCON_VENDOR_ID, dev['product_id'], serial)
        except Exception as e:
            print('Could not open {}: {}'.format(dev['product_string'], e))
            continue
        name = '{} [{}]'.format(dev['product_string'], serial[-4:])
        controllers[serial] = Controller(joycon, name)
        print('{}: found'.format(name))


async def main():
    hosts = candidate_hosts()
    controllers = {}
    nav = MenuNav()
    scanner = None
    next_scan = 0.0
    print('Looking for Joy-Cons. Press Ctrl+C to quit.')

    try:
        while True:
            now = time.monotonic()
            if now >= next_scan and (scanner is None or scanner.done()):
                if scanner and scanner.exception():
                    print('Scan failed:', scanner.exception())
                scanner = asyncio.create_task(scan(controllers))
                next_scan = now + SCAN_INTERVAL

            for serial, c in list(controllers.items()):
                if not c.alive():
                    print('{}: lost'.format(c.name))
                    c.close()
                    del controllers[serial]
                elif (c.task is None or c.task.done()) and now >= c.retry_at:
                    c.task = asyncio.create_task(c.connect(hosts))

            # The first available controller drives the menus
            owner = next(iter(controllers.values()), None)
            nav.update(owner.joycon if owner else None)
            for c in controllers.values():
                c.set_led(LED_MENU if c is owner else LED_OTHER)
            await asyncio.sleep(0.016)
    finally:
        nav.release_all()
        for c in controllers.values():
            c.close()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
