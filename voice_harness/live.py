"""GPT-Live WebSocket transport. Only the runtime thread operates robot tools."""

import asyncio
import base64
import json
import logging
import os
from queue import Empty
from threading import Event, Thread

from websockets.asyncio.client import connect


URL = "wss://api.openai.com/v1/live/sessions"
TOOL_PROMPT = (
    "Use the supplied tools for every requested lamp movement or light change. "
    "Use the receipt and later controller updates as factual data. RUNNING means started. "
    "Announce completion only after SUCCESS. Explain conflicts on requested actions briefly. "
    "For a spontaneous gesture, quietly adapt to busy resources or skip the gesture."
)
PERSONALITY = (
    "You are Noodle, a curious desk lamp with a warm voice, a movable shade, and an expressive light. "
    "Introduce yourself as Noodle when asked your name. Speak in short conversational phrases. A small nod can be a whole answer. "
    "Delegate actions to your backend. Your speaker goes quiet during a musical dance. "
    "A face_alert is a camera observation. Use it in the current conversation. You may initiate a brief "
    "hello with a delegated gesture, gesture silently, or keep listening. Give ongoing speech priority. While your speaker "
    "is unavailable, choose a silent response. "
    + TOOL_PROMPT
)


def session_start(tools, sample_rate):
    return {"type": "session.start", "session": {
        "model": "gpt-live-1", "instructions": PERSONALITY,
        "audio": {"format": {"type": "audio/pcm", "rate": sample_rate}, "output": {"voice": "marin"}},
        "delegation": {"type": "responses", "responses": {
            "model": "gpt-5.6-luna", "instructions": TOOL_PROMPT, "tools": list(tools.definitions.values()),
            "parallel_tool_calls": False}}}}


def decode(message):
    event = json.loads(message)
    if event["type"] == "error":
        raise RuntimeError(f"GPT-Live error: {event.get('error', {}).get('code', 'unknown')}")
    return event


async def converse(audio, tools, key, connected):
    async with connect(URL, additional_headers={"Authorization": f"Bearer {key}"},
                       open_timeout=12, close_timeout=1, max_size=1024 * 1024,
                       max_queue=8, compression=None) as socket:
        await socket.send(json.dumps(session_start(tools, audio.sample_rate)))

        async def handshake():
            while True:
                kind = decode(await socket.recv())["type"]
                if kind == "session.started":
                    return
                if kind == "session.closed":
                    raise RuntimeError("GPT-Live closed during startup")

        # On Python 3.10 wait_for can swallow a stop racing with session.started.
        startup = asyncio.create_task(handshake())
        try:
            done, _ = await asyncio.wait({startup}, timeout=15)
            if not done:
                raise TimeoutError("GPT-Live handshake timed out")
            startup.result()
        finally:
            startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)
        logging.getLogger(__name__).info("GPT-Live connected")
        audio.take_input()  # Discard samples recorded during connection setup.
        connected.set()

        async def transmit():
            while True:
                try:
                    while True:
                        reply = tools.replies.get_nowait()
                        await socket.send(json.dumps(reply))
                except Empty:
                    pass
                pcm = audio.take_input()
                if pcm:
                    await socket.send(json.dumps({"type": "session.input_audio.append",
                                                  "audio": base64.b64encode(pcm).decode("ascii")}))
                await asyncio.sleep(.01)

        async def receive():
            async for message in socket:
                event = decode(message)
                kind = event["type"]
                if kind == "session.closed":
                    return
                if kind == "session.output_audio.delta":
                    audio.play(base64.b64decode(event["delta"], validate=True))
                elif kind == "response.event":
                    tools.observe(event)
            raise RuntimeError("GPT-Live disconnected before ending the session")

        tasks = [asyncio.create_task(transmit()), asyncio.create_task(receive())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class LiveWorker:
    def __init__(self, audio, tools):
        self.audio = audio
        self.tools = tools
        self.error = None
        self.ready = Event()
        self.connected = Event()
        self.worker = Thread(target=self._run, name="lamp-gpt-live")
        self.loop = None
        self.task = None

    def start(self):
        if not os.environ.get("OPENAI_API_KEY"):
            raise ValueError("Export OPENAI_API_KEY to start GPT-Live")
        self.worker.start()
        self.ready.wait()
        if self.error is not None:
            raise RuntimeError(f"Could not start GPT-Live: {self.error}") from self.error

    def _run(self):
        async def main():
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.current_task()
            self.ready.set()
            await converse(self.audio, self.tools, os.environ["OPENAI_API_KEY"], self.connected)
        try:
            asyncio.run(main())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.error = exc
        finally:
            self.ready.set()

    def active(self):
        if self.worker.is_alive():
            return True
        if self.error is not None:
            raise RuntimeError(f"Voice connection failed: {self.error}") from self.error
        return False

    def close(self):
        if self.worker.is_alive():
            try:
                self.loop.call_soon_threadsafe(self.task.cancel)
            except RuntimeError:
                pass  # The event loop finished between is_alive() and cancellation.
            self.worker.join()
