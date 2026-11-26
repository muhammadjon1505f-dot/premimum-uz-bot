"""Automated tests for BotCloner: parser, generator, compilation, and secret-free ZIP export."""

import asyncio
import os
import py_compile
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import bot as cloner_bot  # noqa: E402
import database as db
import exporter
import generator
import runner
import scanner
import verifier


class BotClonerTests(unittest.TestCase):
    def test_parse_target_input(self) -> None:
        self.assertEqual(scanner.parse_target_input("@MOONum_TGBot"), ("tg_bot", "MOONum_TGBot"))
        self.assertEqual(scanner.parse_target_input("https://t.me/ProYordamchi_bot"), ("tg_bot", "ProYordamchi_bot"))
        self.assertEqual(scanner.parse_target_input("https://moonum-tg.com/"), ("web_site", "https://moonum-tg.com/"))
        self.assertEqual(scanner.parse_target_input("invalid text"), (None, None))

    def test_generate_and_sanitized_zip_never_leaks_secrets(self) -> None:
        fake_token = "999999999:AAFakeSecretTokenValue1234567890123"
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "demo_clone"
            bp = {
                "target_type": "tg_bot",
                "source": "@DemoBot",
                "title": "Demo Bot",
                "description": "Test",
                "has_webapp": False,
                "commands": [{"command": "start", "description": "Start"}],
                "start": {
                    "html": "<b>Salom!</b>",
                    "markup_kind": "inline",
                    "buttons": [[{"text": "📦 Info"}]],
                    "media": None,
                },
                "menus": {
                    "m_0_0": {
                        "label": "📦 Info",
                        "alert": None,
                        "html": "ℹ️ Ma'lumot",
                        "buttons": [],
                    }
                },
            }
            generator.generate_project(bp, pdir, slug="demo_clone", web_port=0)

            # Verify generated Python files compile cleanly
            for py_file in pdir.glob("*.py"):
                py_compile.compile(str(py_file), doraise=True)

            # Simulate writing real .env, bot.db, session, and accidental token leak in a log
            runner.write_project_env(pdir, fake_token, "DemoCloneBot", admin_id=8191930658)
            (pdir / "bot.db").write_bytes(b"sqlite-data")
            (pdir / "leak.session").write_bytes(b"session-data")
            (pdir / "extra.txt").write_text(f"debug token={fake_token}\n", encoding="utf-8")

            zip_out = Path(tmp) / "exported.zip"
            exporter.build_sanitized_zip(pdir, zip_out)

            with zipfile.ZipFile(zip_out, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("demo_clone/bot.py", names)
                self.assertIn("demo_clone/.env.example", names)
                self.assertNotIn("demo_clone/.env", names)
                self.assertNotIn("demo_clone/bot.db", names)
                self.assertNotIn("demo_clone/leak.session", names)

                for name in names:
                    content = zf.read(name).decode("utf-8", errors="ignore")
                    self.assertNotIn(fake_token, content, f"Token leaked inside {name}!")
                    self.assertNotIn("8191930658", content, f"Admin ID leaked inside {name}!")

    def test_db_init_and_bot_import(self) -> None:
        with tempfile.NamedTemporaryFile(suffix=".db") as tf:
            asyncio.run(db.init_db(tf.name))
            cid = asyncio.run(
                db.create_clone_record(123, "@TestBot", "tg_bot", "testbot_1", "/tmp/testbot_1", db_path=tf.name)
            )
            rec = asyncio.run(db.get_clone(cid, owner_id=123, db_path=tf.name))
            self.assertIsNotNone(rec)
            self.assertEqual(rec["status"], "ready")

            cid2 = asyncio.run(
                db.create_clone_record(123, "@TestBot", "tg_bot", "testbot_2", "/tmp/testbot_2", db_path=tf.name)
            )
            asyncio.run(db.update_clone(cid, bot_username="MyDemoBot", status="running", db_path=tf.name))
            asyncio.run(db.update_clone(cid2, bot_username="MyDemoBot", status="running", db_path=tf.name))
            conflicts = asyncio.run(db.find_running_clones_by_username("mydemobot", exclude_id=cid2, db_path=tf.name))
            self.assertEqual([c["id"] for c in conflicts], [cid])
        self.assertTrue(callable(cloner_bot.main))

    def test_subprocess_env_isolation_and_dotenv_override(self) -> None:
        old_tok = os.environ.get("BOT_TOKEN")
        try:
            os.environ["BOT_TOKEN"] = "111111111:AAParentClonerTokenLeakTest1234567890"
            clean = runner.clean_subprocess_env()
            self.assertNotIn("BOT_TOKEN", clean)
            self.assertNotIn("TELETHON_API_HASH", clean)

            with tempfile.TemporaryDirectory() as tmp:
                pdir = Path(tmp) / "isolated_clone"
                bp = {
                    "target_type": "tg_bot",
                    "source": "@DemoBot",
                    "title": "Demo",
                    "description": "",
                    "has_webapp": False,
                    "commands": [],
                    "start": {"html": "Hi", "markup_kind": "inline", "buttons": [], "media": None},
                    "menus": {},
                }
                generator.generate_project(bp, pdir, slug="isolated_clone", web_port=0)
                child_token = "222222222:AAChildCloneTokenValue1234567890123"
                runner.write_project_env(pdir, child_token, "ChildDemoBot", admin_id=12345)

                # Even if parent env still had BOT_TOKEN, generated config.py must use its own .env
                out = subprocess.check_output(
                    [sys.executable, "-c", "import config; print(config.BOT_TOKEN)"],
                    cwd=str(pdir),
                    env=os.environ.copy(),
                    text=True,
                ).strip()
                self.assertEqual(out, child_token)
        finally:
            if old_tok is None:
                os.environ.pop("BOT_TOKEN", None)
            else:
                os.environ["BOT_TOKEN"] = old_tok

    def test_detect_log_error(self) -> None:
        self.assertIsNotNone(runner._detect_log_error("TelegramConflictError: terminated by other getUpdates"))
        self.assertIsNotNone(runner._detect_log_error("TelegramUnauthorizedError: Unauthorized"))
        self.assertIsNone(runner._detect_log_error("INFO - Run polling for bot @DemoBot"))

    def test_extract_buttons_inline_types_and_webapp_generation(self) -> None:
        class InlineButtonTypeWebView:
            def __init__(self, url: str) -> None:
                self.url = url

        class InlineButtonTypeUrl:
            def __init__(self, url: str) -> None:
                self.url = url

        class InlineButtonTypeCopy:
            def __init__(self, copy_text: str) -> None:
                self.copy_text = copy_text

        class Btn:
            def __init__(self, text: str, btype: object = None) -> None:
                self.text = text
                self.type = btype

        class Row:
            def __init__(self, buttons: list) -> None:
                self.buttons = buttons

        class Markup:
            def __init__(self, rows: list) -> None:
                self.rows = rows

        kind, rows = scanner._extract_buttons(
            Markup([
                Row([Btn("Open App", InlineButtonTypeWebView("https://cdn.example.com/app"))]),
                Row([
                    Btn("Channel", InlineButtonTypeUrl("https://t.me/example")),
                    Btn("Copy", InlineButtonTypeCopy("REF123")),
                ]),
            ])
        )
        self.assertEqual(kind, "inline")
        self.assertEqual(rows[0][0]["web_app"], "https://cdn.example.com/app")
        self.assertEqual(rows[1][0]["url"], "https://t.me/example")
        self.assertEqual(rows[1][1]["copy_text"], "REF123")

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "web_clone"
            (pdir / "assets").mkdir(parents=True)
            (pdir / "assets" / "index.html").write_text(
                "<html><head><title>Orig</title></head><body><div id='orig-root'>Hello</div></body></html>",
                encoding="utf-8",
            )
            bp = {
                "target_type": "tg_bot",
                "source": "@DemoWebBot",
                "title": "DemoWeb",
                "description": "",
                "has_webapp": True,
                "webapp_url": "https://cdn.example.com/app",
                "menu_button": {"text": "Open", "url": "https://cdn.example.com/app"},
                "commands": [],
                "start": {
                    "html": "Hi",
                    "markup_kind": "inline",
                    "buttons": [[{"text": "Open App", "web_app": "https://cdn.example.com/app"}]],
                    "media": None,
                },
                "menus": {},
            }
            generator.generate_project(bp, pdir, slug="web_clone", web_port=8899)
            for py_file in pdir.glob("*.py"):
                py_compile.compile(str(py_file), doraise=True)
            self.assertTrue((pdir / "web_server.py").exists())

            import hashlib
            import hmac
            import importlib.util
            import json as _json
            import urllib.parse

            tok = "555555555:AATestWebAppTokenValue1234567890123"
            runner.write_project_env(pdir, tok, "WebCloneBot", admin_id=1)
            saved_mods = {k: sys.modules.pop(k) for k in ("config", "database") if k in sys.modules}
            sys.path.insert(0, str(pdir))
            try:
                spec = importlib.util.spec_from_file_location("test_web_server", pdir / "web_server.py")
                ws = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(ws)

                fields = {"auth_date": "1700000000", "query_id": "AAHdF6IQ", "user": _json.dumps({"id": 42, "first_name": "Ali", "username": "ali_uz"})}
                check_str = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
                sec = hmac.new(b"WebAppData", tok.encode(), hashlib.sha256).digest()
                h = hmac.new(sec, check_str.encode(), hashlib.sha256).hexdigest()
                valid_init = urllib.parse.urlencode({**fields, "hash": h})

                async def exercise_webapp() -> None:
                    await ws._startup()
                    # 1. Root serves 1:1 original HTML + API bridge (not placeholder)
                    home_resp = await ws.index()
                    home_body = home_resp.body.decode("utf-8")
                    self.assertIn("orig-root", home_body)
                    self.assertIn("/_bridge", home_body)

                    # 2. Auth via _handle_local_api succeeds with cloned BOT_TOKEN and creates session in bot.db
                    from starlette.requests import Request as _Req

                    async def _recv_empty() -> dict:
                        return {"type": "http.request", "body": b"", "more_body": False}

                    req_auth = _Req({"type": "http", "method": "POST", "path": "/_bridge", "headers": []}, _recv_empty)
                    r_auth = await ws._handle_local_api(
                        req_auth,
                        "https://api.example.com/api/auth/sign-in/telegram-initdata",
                        _json.dumps({"initData": valid_init}).encode("utf-8"),
                    )
                    self.assertEqual(r_auth.status_code, 200)
                    auth_j = _json.loads(r_auth.body.decode("utf-8"))
                    self.assertTrue(auth_j["ok"])
                    self.assertEqual(auth_j["user"]["username"], "ali_uz")
                    sess_tok = auth_j["token"]

                    # 3. Deposit updates private bot.db balance
                    req_dep = _Req(
                        {"type": "http", "method": "POST", "path": "/_bridge", "headers": [(b"authorization", f"Bearer {sess_tok}".encode())]},
                        _recv_empty,
                    )
                    r_dep = await ws._handle_local_api(
                        req_dep,
                        "https://api.example.com/api/wallet/deposit",
                        _json.dumps({"amount": 250}).encode("utf-8"),
                    )
                    self.assertEqual(r_dep.status_code, 200)
                    dep_j = _json.loads(r_dep.body.decode("utf-8"))
                    self.assertEqual(dep_j["user"]["balance"], 250.0)

                asyncio.run(exercise_webapp())
            finally:
                sys.path.remove(str(pdir))
                for mod in ("config", "database"):
                    sys.modules.pop(mod, None)
                sys.modules.update(saved_mods)

    def test_verifier_button_signature_and_report(self) -> None:
        sig = verifier._button_signature([[{"text": "Open", "web_app": "https://x.com"}, {"text": "Info"}]])
        self.assertEqual(sig, [("Open", "web_app"), ("Info", "callback")])
        rep = verifier.format_parity_report({
            "target": "@orig",
            "clone": "@clone",
            "text_match": True,
            "text_ratio": 1.0,
            "media_match": True,
            "buttons_matched": 2,
            "buttons_total": 2,
            "button_mismatches": [],
            "menu_button_ok": True,
            "submenus_checked": 1,
            "submenus_ok": 1,
            "webapp": {"checked": True, "ok": True},
        })
        self.assertIn("2/2", rep)
        self.assertIn("200 OK", rep)


if __name__ == "__main__":
    unittest.main()
