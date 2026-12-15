"""Telegram-Weiche: nur CONNECT zu erlaubten Zielen, alles andere 403."""
import asyncio
import importlib.util
import os
import unittest
from pathlib import Path

WEICHE = Path(__file__).resolve().parents[2] / "skills/agenten-doktor/installer/server/telegram/telegram-weiche.py"


def laden(ziele: str):
    os.environ["TELEGRAM_WEICHE_ZIELE"] = ziele
    spec = importlib.util.spec_from_file_location("weiche_t", WEICHE)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class TelegramWeiche(unittest.TestCase):
    def test_kopf_parsen(self):
        w = laden("api.telegram.org")
        self.assertEqual(w.ziel_aus_kopf(b"CONNECT api.telegram.org:443 HTTP/1.1\r\nHost: x\r\n\r\n"), ("api.telegram.org", 443))
        self.assertEqual(w.ziel_aus_kopf(b"CONNECT API.Telegram.org:443 HTTP/1.1\r\n\r\n"), ("api.telegram.org", 443))
        self.assertIsNone(w.ziel_aus_kopf(b"GET http://api.telegram.org/ HTTP/1.1\r\n\r\n"))
        self.assertIsNone(w.ziel_aus_kopf(b"CONNECT api.telegram.org HTTP/1.1\r\n\r\n"))
        self.assertNotIn(w.ziel_aus_kopf(b"CONNECT api.telegram.org:80 HTTP/1.1\r\n\r\n"), w.ERLAUBT)
        self.assertNotIn(w.ziel_aus_kopf(b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n"), w.ERLAUBT)
        self.assertNotIn(w.ziel_aus_kopf(b"CONNECT api.telegram.org.evil.example:443 HTTP/1.1\r\n\r\n"), w.ERLAUBT)

    def test_tunnel_nur_zum_erlaubten_ziel(self):
        async def lauf():
            # Fake-Ziel auf localhost; die Weiche darf nur dorthin (Port 443 ist im Test auf den Fake umgebogen).
            async def echo(r, wr):
                wr.write(b"pong:" + await r.read(4))
                await wr.drain()
                wr.close()
            ziel = await asyncio.start_server(echo, "127.0.0.1", 0)
            zport = ziel.sockets[0].getsockname()[1]
            w = laden("localhost")
            w.ERLAUBT = {("localhost", zport)}
            weiche = await asyncio.start_server(w.verbindung, "127.0.0.1", 0, limit=w.KOPF_MAX)
            wport = weiche.sockets[0].getsockname()[1]

            r, wr = await asyncio.open_connection("127.0.0.1", wport)
            wr.write(f"CONNECT localhost:{zport} HTTP/1.1\r\n\r\n".encode())
            await wr.drain()
            self.assertIn(b"200", await r.readuntil(b"\r\n\r\n"))
            wr.write(b"ping")
            await wr.drain()
            self.assertEqual(await r.read(100), b"pong:ping")
            wr.close()

            r, wr = await asyncio.open_connection("127.0.0.1", wport)
            wr.write(b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
            await wr.drain()
            self.assertIn(b"403", await r.read(100))
            wr.close()
            weiche.close()
            ziel.close()
        asyncio.run(asyncio.wait_for(lauf(), 20))


if __name__ == "__main__":
    unittest.main()
