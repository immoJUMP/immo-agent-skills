"""Telegram-Weiche: einziger Weg der Agenten zu Telegram.

Die Agenten haengen in einem internen Netz ohne Internet. Diese Weiche ist ein HTTP-CONNECT-Proxy,
der nur Tunnel zu api.telegram.org:443 aufbaut. Alles andere bekommt 403. Die Verbindung bleibt
Ende zu Ende TLS: die Weiche sieht weder Bot-Token noch Nachrichten, nur Ziel und Datenmenge.
"""
import asyncio
import os
import sys
import time

ERLAUBT = {(h.strip().lower(), 443) for h in os.environ.get("TELEGRAM_WEICHE_ZIELE", "api.telegram.org").split(",") if h.strip()}
PORT = int(os.environ.get("TELEGRAM_WEICHE_PORT", "8080"))
KOPF_MAX = 8192
LEERLAUF = 900  # Sekunden; Long-Polling von getUpdates dauert bis zu ~60 s


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def ziel_aus_kopf(kopf: bytes):
    zeile = kopf.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    teile = zeile.split()
    if len(teile) != 3 or teile[0].upper() != "CONNECT" or not teile[2].startswith("HTTP/1."):
        return None
    host, _, port = teile[1].rpartition(":")
    if not host or not port.isdigit():
        return None
    return host.strip("[]").lower(), int(port)


async def pumpen(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while True:
            daten = await asyncio.wait_for(r.read(65536), LEERLAUF)
            if not daten:
                break
            w.write(daten)
            await w.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        try:
            w.close()
        except Exception:
            pass


async def verbindung(cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
    quelle = (cw.get_extra_info("peername") or ("?",))[0]
    try:
        kopf = await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 10)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        cw.close()
        return
    ziel = ziel_aus_kopf(kopf)
    if ziel not in ERLAUBT:
        log(f"abgelehnt {quelle} -> {ziel}")
        cw.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await cw.drain()
        cw.close()
        return
    try:
        sr, sw = await asyncio.wait_for(asyncio.open_connection(ziel[0], ziel[1]), 15)
    except (asyncio.TimeoutError, OSError) as e:
        log(f"nicht erreichbar {ziel[0]}: {type(e).__name__}")
        cw.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await cw.drain()
        cw.close()
        return
    cw.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await cw.drain()
    await asyncio.gather(pumpen(cr, sw), pumpen(sr, cw))


async def main() -> None:
    server = await asyncio.start_server(verbindung, "0.0.0.0", PORT, limit=KOPF_MAX)
    log(f"Telegram-Weiche lauscht auf :{PORT}, erlaubt: {sorted(h for h, _ in ERLAUBT)}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
