"""Statuszeile: eine einzige, datenfreie Fortschrittszeile im Team-Chat.

Hermes kann den Werkzeug-Fortschritt als eine Nachricht zeigen, die laufend bearbeitet wird
(display.platforms.<plattform>.tool_progress, tool_progress_grouping "accumulate"). Der eingebaute
Text haengt aber Argumente an (Befehle, Suchbegriffe, Pfade), und das darf in einem Team-Chat mit
Mieterdaten nicht stehen. Dieses Plugin ersetzt nur den TEXT:

* jede Zeile ist eine feste Taetigkeit aus der Tabelle unten, nie ein Argument;
* die Nachricht zeigt immer nur die aktuelle Taetigkeit (eine Zeile statt einer Liste);
* sofort nach dem Start steht "Bin dran", zwischen zwei Werkzeugen "Ueberlege";
* nach der Antwort loescht Hermes die Zeile (cleanup_progress), dafuer bekommt der
  Rocket.Chat-Adapter delete_message (chat.delete, eigene Nachricht).

Gepatcht werden Methoden von gateway.run_turn_runner.TurnRunner (Hermes v0.22.2). Fehlt eine davon
(anderes Hermes), schaltet das Plugin den Fortschritt ganz ab, statt Hermes' eigenen Text mit
Argumenten durchzulassen. Fehlt das Plugin im Profil, meldet `doktor check` Rot.
"""

from __future__ import annotations

import logging
import re
import shlex
from typing import Any, Optional

logger = logging.getLogger(__name__)

START = "⏳ Bin dran …"
UEBERLEGE = "💭 Überlege …"
STANDARD = "⚙️ Arbeite daran …"

# Befehle im Terminal: nur der Befehlsname (und feste Unterbefehle) entscheidet, nie der Rest.
BEFEHLE = {
    "gmail": "📬 Lese im Postfach …",
    "kalender": "📅 Sehe im Kalender nach …",
    "drive": "📁 Sehe in der Ablage nach …",
    "vorschlag": "📝 Schreibe einen Vorschlag …",
    "veroeffentlichen": "📊 Stelle ein Dashboard bereit …",
    "vorgang": "🗂️ Lese Unterlagen …",
    "sleep": "⏳ Warte kurz …",
}
UNTERBEFEHLE = {
    ("gmail", "pdf-text"): "📄 Lese einen Anhang …",
    ("gmail", "anhang"): "📄 Lese einen Anhang …",
    ("gmail", "label"): "🏷️ Sortiere im Postfach …",
    ("gmail", "labels"): "🏷️ Sortiere im Postfach …",
    ("kalender", "vorschlagen"): "📅 Bereite einen Terminvorschlag vor …",
}
# Hilfsbefehle beim Auswerten von Dateien: alle gleich benannt.
AUSWERTEN = {"python3", "python", "cat", "grep", "rg", "sed", "awk", "head", "tail", "ls", "wc", "jq",
             "sort", "uniq", "cut", "find", "mkdir", "cp", "mv", "echo", "printf", "tr", "date"}
STEUERWOERTER = {"cd", "for", "do", "done", "while", "if", "then", "else", "fi", "in", "export",
                 "env", "time", "timeout", "nice", "set", "true", "false"}

WERKZEUGE = {
    "read_file": "🗂️ Lese Unterlagen …",
    "search_files": "🗂️ Suche in den Unterlagen …",
    "write_file": "📝 Notiere etwas …",
    "patch": "📝 Notiere etwas …",
    "skill_view": "📖 Lese eine Arbeitsanweisung …",
    "skills_list": "📖 Lese eine Arbeitsanweisung …",
    "vision_analyze": "🖼️ Sehe mir ein Bild an …",
    "memory": "🧠 Merke mir etwas …",
    "session_search": "🔎 Suche in früheren Gesprächen …",
    "send_message": "💬 Schreibe …",
    "rocketchat_get_history": "💬 Lese im Team-Chat nach …",
    "rocketchat_get_thread": "💬 Lese im Team-Chat nach …",
    "rocketchat_search_messages": "💬 Lese im Team-Chat nach …",
    "rocketchat_list_channels": "💬 Lese im Team-Chat nach …",
    "rocketchat_get_permalink": "💬 Lese im Team-Chat nach …",
    "rocketchat_post": "💬 Schreibe in den Team-Chat …",
    "rocketchat_dm": "💬 Schreibe in den Team-Chat …",
    "rocketchat_send_file": "💬 Schreibe in den Team-Chat …",
    "rocketchat_delegate": "🤝 Frage im Team nach …",
}
# Interne Schritte ohne eigene Zeile (die letzte Zeile bleibt stehen).
STILL = {"tool_search", "tool_describe", "todo", "clarify", "_thinking"}

NAHAUS_SCHREIBEN = re.compile(r"_(post|put|patch|delete)_|schreiben|freigabe_anlegen|vorlegen")


def _mcp(name: str) -> Optional[str]:
    """mcp__<server>__<werkzeug> -> Taetigkeit; nur Server- und Werkzeugname zaehlen."""
    teile = name.split("__")
    if len(teile) < 3:
        return None
    server, werkzeug = teile[1], "__".join(teile[2:])
    if server == "nahaus_browser":
        if re.search(r"auftrag|schreib|vorlegen", werkzeug):
            return "🌐 Bereite einen Browser-Auftrag vor …"
        return "🌐 Öffne Nahaus im Browser …"
    if server == "nahaus":
        if "freigabe_status" in werkzeug:
            return "🏠 Prüfe eine Nahaus-Freigabe …"
        if NAHAUS_SCHREIBEN.search(werkzeug):
            return "🏠 Bereite eine Nahaus-Freigabe vor …"
        return "🏠 Sehe in Nahaus nach …"
    return STANDARD


def _terminal(befehl: Any) -> str:
    if not isinstance(befehl, str) or not befehl.strip():
        return STANDARD
    try:
        woerter = shlex.split(befehl, comments=False, posix=True)
    except ValueError:
        woerter = befehl.split()
    auswerten = False
    for i, w in enumerate(woerter):
        w = w.rsplit("/", 1)[-1]
        if w in BEFEHLE:
            folge = woerter[i + 1].rsplit("/", 1)[-1] if i + 1 < len(woerter) else ""
            return UNTERBEFEHLE.get((w, folge), BEFEHLE[w])
        if w in AUSWERTEN:
            auswerten = True
    return "🗂️ Werte Unterlagen aus …" if auswerten else STANDARD


def taetigkeit(werkzeug: Optional[str], args: Any = None) -> Optional[str]:
    """Feste Statuszeile fuer einen Werkzeugaufruf. None = keine neue Zeile.

    Gibt nie etwas aus `args` zurueck. Aus `args` wird nur gelesen, WELCHES Werkzeug laeuft
    (Befehlsname im Terminal, Werkzeugname in einem tool_call-Buendel)."""
    if not werkzeug or werkzeug in STILL:
        return None
    if werkzeug == "terminal":
        return _terminal(args.get("command") if isinstance(args, dict) else None)
    if werkzeug == "tool_call":
        aufrufe = args.get("calls") if isinstance(args, dict) else None
        for a in aufrufe if isinstance(aufrufe, list) else []:
            if isinstance(a, dict) and isinstance(a.get("name"), str):
                t = taetigkeit(a["name"], a.get("arguments") if isinstance(a.get("arguments"), dict) else None)
                if t:
                    return t
        return STANDARD
    if werkzeug.startswith("mcp__") or werkzeug.startswith("mcp_"):
        return _mcp(werkzeug.replace("mcp_", "mcp__", 1) if not werkzeug.startswith("mcp__") else werkzeug)
    return WERKZEUGE.get(werkzeug, STANDARD)


# --------------------------------------------------------------------------- Hermes-Anbindung

async def _rc_delete_message(self, chat_id: str, message_id: str) -> bool:
    """Eigene Nachricht loeschen (Rocket.Chat chat.delete). Fuer cleanup_progress."""
    try:
        data = await self._api_post("chat.delete", {"roomId": chat_id, "msgId": message_id})
    except Exception:
        return False
    return isinstance(data, dict) and data.get("success") is True


def _klasse_nachruesten(cls: Any) -> None:
    if getattr(cls, "_statuszeile_loeschen", False):
        return
    if isinstance(cls, type) and cls.__name__.lower().startswith("rocketchat") and hasattr(cls, "_api_post"):
        cls.delete_message = _rc_delete_message
        cls._statuszeile_loeschen = True


def _loeschen_nachruesten(adapter: Any) -> None:
    _klasse_nachruesten(type(adapter))


def _rc_adapter_suchen() -> None:
    """Hermes prueft zu Beginn jeder Runde, ob der Adapter loeschen kann. Deshalb schon beim Laden
    nachruesten (das Rocket.Chat-Plugin ist dann bereits geladen); sonst beim ersten Fortschritt."""
    import sys
    for name, mod in list(sys.modules.items()):
        if "rocketchat" in name and mod is not None:
            _klasse_nachruesten(getattr(mod, "RocketchatAdapter", None))


def _abschalten() -> None:
    """Hermes passt nicht: Fortschritt ganz aus, statt den eingebauten Text mit Argumenten zu zeigen."""
    try:
        import gateway.display_config as dc
        dc.resolve_tool_progress = lambda *a, **k: ("off", True)
        logger.warning("statuszeile: Hermes-Version passt nicht, Fortschritt abgeschaltet")
    except Exception:
        logger.warning("statuszeile: Hermes-Version passt nicht", exc_info=True)


def _patchen() -> bool:
    try:
        from gateway.run_turn_runner import TurnRunner
    except Exception:
        return False  # kein Gateway (z. B. hermes chat): nichts zu tun
    noetig = ("_progress_build_message", "_progress_absorb", "progress_callback", "send_progress_messages")
    if getattr(TurnRunner, "_statuszeile", False):
        return True
    if not all(hasattr(TurnRunner, n) for n in noetig):
        _abschalten()
        return False

    orig_callback = TurnRunner.progress_callback
    orig_senden = TurnRunner.send_progress_messages

    def _progress_build_message(self, tool_name, preview, args):
        return taetigkeit(tool_name, args)

    def _progress_absorb(self, st, raw):
        # Nur die aktuelle Taetigkeit zeigen, keine Liste und kein "(x2)".
        if isinstance(raw, tuple) and len(raw) == 3 and raw[0] == "__dedup__":
            raw = raw[1]
        st.progress_lines[:] = [raw]
        return raw

    def progress_callback(self, event_type, tool_name=None, preview=None, args=None, **kwargs):
        orig_callback(self, event_type, tool_name, preview, args, **kwargs)
        ctx = self._ctx
        try:
            if (event_type == "tool.completed" and ctx.tool_progress_enabled and ctx.progress_queue is not None
                    and ctx._run_still_current() and not self._agent_interrupted()):
                ctx.last_progress_msg[0], ctx.repeat_count[0] = None, 0
                ctx.progress_queue.put(UEBERLEGE)
        except Exception:
            logger.debug("statuszeile: Ueberlege-Zeile fehlgeschlagen", exc_info=True)

    async def send_progress_messages(self):
        ctx = self._ctx
        try:
            adapter = self._runner._delivery_adapter_for(ctx.source) if ctx.progress_queue else None
            if adapter is not None:
                _loeschen_nachruesten(adapter)
                if ctx.tool_progress_enabled:
                    ctx.progress_queue.put(START)
        except Exception:
            logger.debug("statuszeile: Start-Zeile fehlgeschlagen", exc_info=True)
        return await orig_senden(self)

    TurnRunner._progress_build_message = _progress_build_message
    TurnRunner._progress_absorb = _progress_absorb
    TurnRunner.progress_callback = progress_callback
    TurnRunner.send_progress_messages = send_progress_messages
    TurnRunner._statuszeile = True
    return True


def register(ctx) -> None:
    _rc_adapter_suchen()
    if _patchen():
        logger.info("statuszeile: aktiv")
