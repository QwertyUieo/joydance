"""One Joy-Con's session with Just Dance 2016-2019 (protocol V1)."""
import asyncio
import json
import time

import websockets

from .constants import (ACCEL_ACQUISITION_FREQ_HZ, ACCEL_ACQUISITION_LATENCY,
                        ACCEL_MAX_RANGE, FRAME_DURATION)

SUBPROTOCOL = 'v1.phonescoring.jd.ubisoft.com'


class JoyDance:
    def __init__(self, joycon, host, on_connected=None):
        self.joycon = joycon
        self.url = 'ws://{}:8080/smartphone'.format(host)
        self.on_connected = on_connected
        self.ws = None
        self.send_accels = False
        self.accel_data = []
        self.accels_sent = 0

    async def run(self):
        """Returns or raises when the game connection ends. Never closes the Joy-Con."""
        self.send_accels = False
        async with websockets.connect(self.url, subprotocols=[SUBPROTOCOL], ping_timeout=None) as ws:
            self.ws = ws
            await self._send('JD_PhoneDataCmdHandshakeHello', {
                'accelAcquisitionFreqHz': float(ACCEL_ACQUISITION_FREQ_HZ),
                'accelAcquisitionLatency': float(ACCEL_ACQUISITION_LATENCY),
                'accelMaxRange': float(ACCEL_MAX_RANGE),
            })
            tasks = [asyncio.create_task(self._receive()), asyncio.create_task(self._tick())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # surface errors
            finally:
                for task in tasks:
                    task.cancel()

    async def _send(self, cls, data=None):
        msg = {'root': {'__class': cls, **(data or {})}}
        await self.ws.send(json.dumps(msg, separators=(',', ':')))

    async def _receive(self):
        async for raw in self.ws:
            message = json.loads(raw)
            cls = message['__class']
            if cls == 'JD_PhoneDataCmdHandshakeContinue':
                await self._send('JD_PhoneDataCmdSync', {'phoneID': message['phoneID']})
            elif cls == 'JD_PhoneDataCmdSyncEnd':
                await self._send('JD_PhoneDataCmdSyncEnd', {'phoneID': message['phoneID']})
                if self.on_connected:
                    self.on_connected()
            elif cls == 'JD_EnableAccelValuesSending_ConsoleCommandData':
                self.accel_data = []
                self.accels_sent = 0
                self.send_accels = True
            elif cls == 'JD_DisableAccelValuesSending_ConsoleCommandData':
                self.send_accels = False
            elif cls == 'JD_OpenPhoneKeyboard_ConsoleCommandData':
                await asyncio.sleep(1)
                await self._send('JD_CancelKeyboard_PhoneCommandData')

    async def _sleep_approx(self, target):
        # Short repeated sleeps: more precise than one sleep on Windows
        start = time.time()
        step = target
        while True:
            step *= 0.3
            await asyncio.sleep(step)
            elapsed = time.time() - start
            if elapsed >= target:
                return
            step = target - elapsed

    async def _tick(self):
        duration = FRAME_DURATION
        frames = 0
        while True:
            if not self.send_accels:
                frames = 0
                await asyncio.sleep(FRAME_DURATION)
                continue

            start = time.time()
            frames = frames + 1 if frames < 3 else 1
            await self._sleep_approx(duration)
            self.accel_data += self.joycon.get_accels()

            if frames == 3:
                data, self.accel_data = self.accel_data, []
                for i in range(0, len(data), 10):
                    chunk = data[i:i + 10]
                    await self._send('JD_PhoneScoringData', {
                        'accelData': chunk,
                        'timeStamp': self.accels_sent,
                    })
                    self.accels_sent += len(chunk)

            duration = FRAME_DURATION - (time.time() - start - duration)
