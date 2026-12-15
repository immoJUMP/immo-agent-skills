"""Tests des Hermes-Plugins statuszeile: feste Taetigkeiten, nie Argumente, eine Zeile, Rueckfall auf aus.

Lauf: python3 -m unittest tests/agenten-doktor/test_statuszeile.py
Auf dem Server liegt der Plugin-Ordner unter installer/plugins/statuszeile (STATUSZEILE_PFAD setzen).
"""
import asyncio
import importlib.util
import os
import queue
import sys
import tempfile
import types
import unittest
from pathlib import Path

try:
    import yaml  # noqa: F401
    HAT_YAML = True
except ImportError:
    HAT_YAML = False

_HIER = Path(__file__).resolve()
REPO = _HIER.parents[2] if len(_HIER.parents) > 2 else _HIER.parent
PLUGIN = Path(os.environ.get("STATUSZEILE_PFAD")
              or REPO / "skills/agenten-doktor/installer/server/plugins/statuszeile") / "__init__.py"
DOKTOR = os.environ.get("DOKTOR_PFAD") or str(REPO / "skills/agenten-doktor/installer/server/bin/doktor")

GEHEIM = ["Musterfrau", "Hauptstr. 5", "1.234,56", "mieter@example.org", "DE89370400440532013000",
          "Wasserschaden", "Rechnung 4711", "/opt/data/arbeit/vertrag.pdf"]


def plugin_laden(name="statuszeile_test"):
    spec = importlib.util.spec_from_file_location(name, PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TaetigkeitTest(unittest.TestCase):
    def setUp(self):
        self.p = plugin_laden()

    def test_feste_zeilen(self):
        t = self.p.taetigkeit
        self.assertEqual(t("terminal", {"command": "gmail suche 'from:Musterfrau Wasserschaden'"}), "📬 Lese im Postfach …")
        self.assertEqual(t("terminal", {"command": "cd /opt/data/arbeit && gmail pdf-text 18c3 a1"}), "📄 Lese einen Anhang …")
        self.assertEqual(t("terminal", {"command": "/usr/local/bin/kalender vorschlagen --titel 'Besichtigung Hauptstr. 5'"}),
                         "📅 Bereite einen Terminvorschlag vor …")
        self.assertEqual(t("terminal", {"command": "python3 -c 'print(1.234)'"}), "🗂️ Werte Unterlagen aus …")
        self.assertEqual(t("terminal", {"command": "unbekannt --x Musterfrau"}), self.p.STANDARD)
        self.assertEqual(t("terminal", {"command": "gmail 'unclosed"}), "📬 Lese im Postfach …")
        self.assertEqual(t("mcp__nahaus__nahaus_get_api_v2_tenants", {"name": "Musterfrau"}), "🏠 Sehe in Nahaus nach …")
        self.assertEqual(t("mcp__nahaus__nahaus_post_api_v2_tasks", {}), "🏠 Bereite eine Nahaus-Freigabe vor …")
        self.assertEqual(t("mcp__nahaus__nahaus_freigabe_status", {}), "🏠 Prüfe eine Nahaus-Freigabe …")
        self.assertEqual(t("mcp__nahaus_browser__seite_lesen", {"url": "https://app.nahaus.de/x"}), "🌐 Öffne Nahaus im Browser …")
        self.assertEqual(t("tool_call", {"calls": [{"name": "mcp__nahaus__nahaus_get_api_v2_contacts",
                                                     "arguments": {"q": "Musterfrau"}}]}), "🏠 Sehe in Nahaus nach …")
        self.assertEqual(t("read_file", {"path": "/opt/data/arbeit/vertrag.pdf"}), "🗂️ Lese Unterlagen …")
        self.assertIsNone(t("tool_search", {"query": "Musterfrau"}), "interne Schritte bekommen keine Zeile")
        self.assertIsNone(t(None, None))
        self.assertEqual(t("irgendwas_neues", {"x": "Musterfrau"}), self.p.STANDARD)

    def test_nie_daten(self):
        werkzeuge = ["terminal", "tool_call", "read_file", "search_files", "write_file", "memory", "skill_view",
                     "mcp__nahaus__nahaus_get_api_v2_tenants", "mcp__nahaus_browser__x", "rocketchat_post", "neu"]
        for w in werkzeuge:
            for g in GEHEIM:
                args = {"command": f"gmail suche '{g}'", "path": g, "query": g, "text": g,
                        "calls": [{"name": "terminal", "arguments": {"command": f"echo {g}"}}]}
                zeile = self.p.taetigkeit(w, args) or ""
                self.assertNotIn(g, zeile, f"{w} gibt Daten aus")
        erlaubt = set(self.p.BEFEHLE.values()) | set(self.p.UNTERBEFEHLE.values()) | set(self.p.WERKZEUGE.values()) | {
            self.p.STANDARD, "🗂️ Werte Unterlagen aus …", "🌐 Bereite einen Browser-Auftrag vor …", "🌐 Öffne Nahaus im Browser …",
            "🏠 Prüfe eine Nahaus-Freigabe …", "🏠 Bereite eine Nahaus-Freigabe vor …", "🏠 Sehe in Nahaus nach …"}
        for w in werkzeuge:
            z = self.p.taetigkeit(w, {"command": "gmail x", "calls": []})
            self.assertIn(z, erlaubt | {None})


class _Ctx:
    def __init__(self):
        self.progress_queue = queue.Queue()
        self.tool_progress_enabled = True
        self.last_progress_msg = [None]
        self.repeat_count = [0]
        self.source = types.SimpleNamespace(chat_id="raum")

    def _run_still_current(self):
        return True


class _St:
    def __init__(self):
        self.progress_lines = []


def _gateway_fake(mit_methoden=True):
    gw = types.ModuleType("gateway")
    rtr = types.ModuleType("gateway.run_turn_runner")
    dc = types.ModuleType("gateway.display_config")
    dc.resolve_tool_progress = lambda *a, **k: ("all", True)

    class TurnRunner:
        def __init__(self, ctx, adapter):
            self._ctx, self._adapter = ctx, adapter
            self._runner = types.SimpleNamespace(_delivery_adapter_for=lambda src: adapter)

        def _agent_interrupted(self):
            return False

    if mit_methoden:
        def _progress_build_message(self, tool_name, preview, args):
            return f"⚙️ {tool_name}: {preview}"  # Hermes-Original: mit Argument-Vorschau

        def _progress_absorb(self, st, raw):
            st.progress_lines.append(raw)
            return raw

        def progress_callback(self, event_type, tool_name=None, preview=None, args=None, **kw):
            if event_type == "tool.started":
                m = self._progress_build_message(tool_name, preview, args)
                if m is not None:
                    self._ctx.progress_queue.put(m)

        async def send_progress_messages(self):
            return "gesendet"

        TurnRunner._progress_build_message = _progress_build_message
        TurnRunner._progress_absorb = _progress_absorb
        TurnRunner.progress_callback = progress_callback
        TurnRunner.send_progress_messages = send_progress_messages
    rtr.TurnRunner = TurnRunner
    gw.run_turn_runner, gw.display_config = rtr, dc
    return {"gateway": gw, "gateway.run_turn_runner": rtr, "gateway.display_config": dc}, TurnRunner, dc


class RocketchatAdapter:
    def __init__(self):
        self.geloescht = []

    async def _api_post(self, pfad, daten):
        self.geloescht.append((pfad, daten))
        return {"success": True}


class PatchTest(unittest.TestCase):
    def _mit_fake(self, mit_methoden=True):
        mods, tr, dc = _gateway_fake(mit_methoden)
        alt = {k: sys.modules.get(k) for k in mods}
        sys.modules.update(mods)
        self.addCleanup(lambda: [sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)
                                 for k, v in alt.items()])
        p = plugin_laden(f"statuszeile_{id(mods)}")
        p.register(None)
        return p, tr, dc

    def test_eine_zeile_ohne_daten_und_loeschen(self):
        p, TurnRunner, _ = self._mit_fake()
        ctx, adapter = _Ctx(), RocketchatAdapter()
        r = TurnRunner(ctx, adapter)
        self.assertEqual(asyncio.run(r.send_progress_messages()), "gesendet")
        self.assertEqual(ctx.progress_queue.get_nowait(), p.START, "Quittung sofort")
        r.progress_callback("tool.started", "terminal", "gmail suche Musterfrau", {"command": "gmail suche Musterfrau"})
        r.progress_callback("tool.completed", "terminal", None, None)
        zeilen = [ctx.progress_queue.get_nowait() for _ in range(ctx.progress_queue.qsize())]
        self.assertEqual(zeilen, ["📬 Lese im Postfach …", p.UEBERLEGE])
        st = _St()
        for z in zeilen + [("__dedup__", "📬 Lese im Postfach …", 2)]:
            r._progress_absorb(st, z)
        self.assertEqual(st.progress_lines, ["📬 Lese im Postfach …"], "nur die aktuelle Zeile, ohne (x3)")
        self.assertTrue(asyncio.run(adapter.delete_message("raum", "m1")))
        self.assertEqual(adapter.geloescht, [("chat.delete", {"roomId": "raum", "msgId": "m1"})])

    def test_loeschen_schon_beim_laden(self):
        # Hermes prueft delete_message vor dem ersten Fortschritt: das Plugin muss es beim Laden setzen.
        rc_mod = types.ModuleType("hermes_plugins.rocketchat_platform.adapter")

        class RocketchatAdapter:
            async def _api_post(self, pfad, daten):
                return {"success": True}

        rc_mod.RocketchatAdapter = RocketchatAdapter
        sys.modules[rc_mod.__name__] = rc_mod
        self.addCleanup(sys.modules.pop, rc_mod.__name__, None)
        self._mit_fake()
        self.assertEqual(RocketchatAdapter.delete_message.__name__, "_rc_delete_message")

    def test_ohne_fortschritt_keine_zeilen(self):
        p, TurnRunner, _ = self._mit_fake()
        ctx = _Ctx()
        ctx.tool_progress_enabled = False
        r = TurnRunner(ctx, RocketchatAdapter())
        asyncio.run(r.send_progress_messages())
        r.progress_callback("tool.completed", "terminal", None, None)
        self.assertTrue(ctx.progress_queue.empty())

    def test_falsches_hermes_schaltet_ab(self):
        p, TurnRunner, dc = self._mit_fake(mit_methoden=False)
        self.assertEqual(dc.resolve_tool_progress({}, "rocketchat"), ("off", True))


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class KonfigTest(unittest.TestCase):
    def test_rocketchat_statuszeile_an(self):
        os.environ["AGENTEN_BASIS"] = tempfile.mkdtemp()
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("doktor_statuszeile", DOKTOR)
        spec = importlib.util.spec_from_loader("doktor_statuszeile", loader)
        d = importlib.util.module_from_spec(spec)
        loader.exec_module(d)
        cfg = d.hermes_config("anna", {"werkzeuge": []}, {"MODELL_ANBIETER": "meridian"}, {})
        rc = cfg["display"]["platforms"]["rocketchat"]
        self.assertEqual(rc["tool_progress"], "all")
        self.assertFalse(rc["long_running_notifications"], "Hermes-Hinweis nennt das Werkzeug samt Detail")
        self.assertTrue(rc["cleanup_progress"])
        self.assertEqual(cfg["display"]["platforms"]["telegram"]["tool_progress"], "off")
        self.assertIn("statuszeile", cfg["plugins"]["enabled"])


if __name__ == "__main__":
    unittest.main()
