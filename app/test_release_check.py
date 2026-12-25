# ── test_release_check.py ── packaging/release_check.py must refuse what it exists to refuse.
#
# Every macOS installer up to 1.3.8 carried the build machine's home directory, in pip's
# RECORD files. The check runs in all three build scripts, before PyInstaller and again on the
# frozen bundle; here it runs on small trees built for the purpose. The frozen-module half
# needs a real bundle and is exercised by every build.
# Run from app/:  python3 -m unittest test_release_check -v

from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest

APP = os.path.dirname(os.path.abspath(__file__))
PACKAGING = os.path.join(os.path.dirname(APP), "packaging")
_spec = importlib.util.spec_from_file_location("release_check", os.path.join(PACKAGING, "release_check.py"))
rc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rc)

IDENTITY = {"home directory": "/Users/somebody", "account name": "somebody"}


def _read(*parts):
    with open(os.path.join(PACKAGING, *parts), encoding="utf-8") as f:
        return f.read()


class SourceCheckTests(unittest.TestCase):
    def _findings(self, files, words=("zebra",)):
        with tempfile.TemporaryDirectory() as root:
            for rel, text in dict({"app/start.py": "x = 1\n", "app/web/a.js": "let a;\n"}, **files).items():
                full = os.path.join(root, *rel.split("/"))
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as f:
                    f.write(text)
            check = rc.Check(IDENTITY, list(words))
            rc.check_source(root, check)
            return [(kind, where) for kind, where, _ in check.findings]

    def test_a_clean_tree_passes(self):
        self.assertEqual(self._findings({}), [])

    def test_the_build_machines_identity_is_found_in_any_case(self):
        self.assertEqual(self._findings({"app/web/b.js": "\n// /users/Somebody/x\n"}),
                         [("identity", "app/web/b.js:2")])

    def test_a_private_word_in_a_comment_is_found(self):
        self.assertEqual(self._findings({"app/web/b.js": "// for the Zebra\n"}),
                         [("private word", "app/web/b.js:1")])

    def test_a_token_is_found_and_not_printed(self):
        token = "123456789:AA" + "b" * 33
        check = rc.Check({}, [])
        check.scan("x.py", ("T = '%s'" % token).encode(), own=True)
        self.assertEqual([(k, t) for k, _, t in check.findings], [("secret", "")])

    def test_a_stray_file_is_refused(self):
        self.assertEqual(self._findings({"app/notes.json": "{}"}), [("file", "app/notes.json")])

    def test_market_data_on_disk_is_not_source(self):
        self.assertEqual(self._findings({"app/ff_data/charthorizon.db": "zebra"}), [])


class IdentityTests(unittest.TestCase):
    def test_a_windows_home_is_found_in_every_spelling(self):
        check = rc.Check({"home directory": "C:\\Users\\Somebody"}, [])
        for text in ("C:\\Users\\Somebody\\x", "C:/Users/Somebody/x", '"C:\\\\Users\\\\Somebody"'):
            check.findings = []
            check.scan("f", text.encode(), own=False)
            self.assertEqual(len(check.findings), 1, text)

    def test_a_rented_runner_has_no_identity(self):
        old = os.environ.get("GITHUB_ACTIONS")
        os.environ["GITHUB_ACTIONS"] = "true"
        try:
            self.assertEqual(rc.machine_identity(), {})
        finally:
            os.environ.pop("GITHUB_ACTIONS")
            if old is not None:
                os.environ["GITHUB_ACTIONS"] = old

    def test_a_missing_word_list_is_an_error_where_it_belongs(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(rc.load_words(root), [])
            os.mkdir(os.path.join(root, "tools"))
            with self.assertRaises(SystemExit):
                rc.load_words(root)


class BuildScriptTests(unittest.TestCase):
    def test_every_build_checks_the_source_and_then_the_bundle(self):
        for parts in (("macos", "build_dmg.sh"), ("linux", "build_appimage.sh"), ("windows", "build_win.ps1")):
            script = _read(*parts)
            source = script.index("release_check.py source\n")
            freeze = script.index("-m PyInstaller")
            bundle = script.index("release_check.py bundle")
            self.assertLess(source, freeze, parts)
            self.assertLess(freeze, bundle, parts)
            packed = min(script.index(s) for s in ("hdiutil create", "APPDIR=", "ISCC.exe") if s in script)
            self.assertLess(bundle, packed, parts)

    def test_the_windows_script_stays_ascii(self):
        self.assertTrue(_read("windows", "build_win.ps1").isascii())

    def test_the_spec_leaves_pips_bookkeeping_out(self):
        self.assertIn('"RECORD"', _read("charthorizon.spec"))


if __name__ == "__main__":
    unittest.main()
