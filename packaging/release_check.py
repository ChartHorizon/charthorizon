#!/usr/bin/env python3
"""Refuses to build an installer that carries something private.

    python3 packaging/release_check.py source              # before PyInstaller
    python3 packaging/release_check.py bundle dist/ChartHorizon[.app]   # before packaging it

All three build scripts call both. Three things are looked for:

  identity  the build machine's home directory, account and host name, and the git name and
            email configured on it. Read from the machine, never written down here. Searched in
            EVERY file of the bundle, libraries included: pip's RECORD files carried the home
            directory into every macOS build up to 1.3.8.
  secrets   token and private-key shapes, in the app's own files.
  words     an optional private list (tools/private-words.txt, one regular expression per
            line), in the app's own files. tools/ is not published and not copied to the other
            build machines, so the list is checked where the release starts.

It also refuses files that have no business in a bundle (databases, .env, logs, tests).
Stdlib only, plus PyInstaller's own archive reader for the frozen modules. Output is ASCII:
a Windows console prints it.
"""
from __future__ import annotations

import getpass
import os
import re
import socket
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORDS_FILE = os.path.join("tools", "private-words.txt")

SKIP_DIRS = frozenset({"ff_data", "__pycache__", ".pytest_cache", ".wrangler", "icons", ".git"})
APP_SUFFIXES = (".py", ".html")
WEB_SUFFIXES = (".js", ".css", ".woff2", ".txt")
FORBIDDEN_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".env", ".log")
FORBIDDEN_NAMES = frozenset({"ff_data", "claude.md", ".mcp.json", "config.json"})

SECRETS = re.compile(
    rb"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}|\bsk[_-][A-Za-z0-9_-]{24,}|\bgh[pousr]_[A-Za-z0-9]{30,}"
    rb"|\bgithub_pat_[A-Za-z0-9_]{30,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----")


def _git(key):
    try:
        return subprocess.run(["git", "config", "--get", key], cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=10).stdout.decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return ""


def machine_identity():
    """What must not leave this machine, as {label: text}. Empty on a rented runner: that one
    belongs to nobody, and half the wheels on PyPI carry its home directory."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return {}
    found = {"home directory": os.path.expanduser("~"), "git name": _git("user.name"),
             "git email": _git("user.email")}
    try:
        found["account name"] = getpass.getuser()
    except Exception:
        pass
    found["host name"] = socket.gethostname().split(".")[0]
    # Short names ("tom") sit inside ordinary words; the home directory still catches those.
    return {k: v for k, v in found.items() if len(v) >= 6}


def _identity_pattern(identity):
    parts = []
    for text in identity.values():
        for form in {text, text.replace("\\", "/"), text.replace("\\", "\\\\")}:
            parts.append(re.escape(form.encode("utf-8")))
    return re.compile(b"|".join(sorted(parts, key=len, reverse=True)), re.I) if parts else None


def load_words(root=ROOT):
    path = os.path.join(root, WORDS_FILE)
    if not os.path.exists(path):
        # In the monorepo a missing list would switch a third of this check off in silence.
        if os.path.isdir(os.path.join(root, "tools")):
            raise SystemExit("release_check: %s is missing" % WORDS_FILE)
        return []
    with open(path, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]


class Check:
    def __init__(self, identity, words):
        self.identity = _identity_pattern(identity)
        self.words = re.compile("|".join(words).encode("utf-8"), re.I) if words else None
        self.findings = []

    def scan(self, name, data, own):
        wanted = [("identity", self.identity)]
        if own:
            wanted += [("secret", SECRETS), ("private word", self.words)]
        for kind, pattern in wanted:
            for m in (pattern.finditer(data) if pattern else ()):
                line = data.count(b"\n", 0, m.start()) + 1
                near = data[max(0, m.start() - 40):m.end() + 40]
                text = "".join(chr(c) if 32 <= c < 127 else " " for c in near)
                # A secret is reported by place only, not printed into a build log.
                self.findings.append((kind, "%s:%d" % (name, line), "" if kind == "secret" else text))
                break                                       # one line per file and kind

    def refuse(self, name, why):
        self.findings.append(("file", name, why))


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def check_source(root, check):
    trees = [os.path.join(root, "app"), os.path.join(root, "packaging")]
    count = 0
    # Published beside the app but not bundled: the identity only.
    for rel in ("LICENSE", ".gitignore", ".github/workflows/linux-build.yml",
                "START_CHARTHORIZON.command", "START_CHARTHORIZON_WINDOWS.bat"):
        full = os.path.join(root, *rel.split("/"))
        if os.path.isfile(full):
            check.scan(rel, _read(full), own=False)
            count += 1
    for tree in trees:
        for folder, dirs, names in os.walk(tree):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in sorted(names):
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if name == ".DS_Store":
                    continue
                if rel.startswith("app/"):
                    allowed = WEB_SUFFIXES if rel.startswith("app/web/") else APP_SUFFIXES
                    if not name.endswith(allowed):
                        check.refuse(rel, "not a file the app ships")
                # The public README names the website's series on purpose; it is not bundled.
                check.scan(rel, _read(full), own=not rel.endswith(".md"))
                count += 1
    return count


def _own_modules(root):
    app = os.path.join(root, "app")
    return {os.path.splitext(n)[0] for n in os.listdir(app) if n.endswith(".py")}


def _is_own_file(rel):
    parts = rel.split("/")
    return "web" in parts[:-1] and "dist-info" not in rel or parts[-1] in (
        "index.html", "loading.html", "RISK-NOTICE.txt", "packaging_fingerprint.txt", "Info.plist")


def check_bundle(bundle, root, check):
    own = _own_modules(root)
    exe, count = None, 0
    for folder, dirs, names in os.walk(bundle):
        for name in dirs + names:
            low = name.lower()
            if low in FORBIDDEN_NAMES or low.endswith(FORBIDDEN_SUFFIXES):
                check.refuse(os.path.relpath(os.path.join(folder, name), bundle), "must not ship")
        for name in sorted(names):
            full = os.path.join(folder, name)
            if os.path.islink(full):
                continue
            rel = os.path.relpath(full, bundle).replace(os.sep, "/")
            if name in ("ChartHorizon", "ChartHorizon.exe"):
                exe = full
            check.scan(rel, _read(full), own=_is_own_file(rel))
            count += 1
            if name == "base_library.zip":
                with zipfile.ZipFile(full) as z:
                    for n in z.namelist():
                        check.scan(rel + "!" + n, z.read(n), own=False)
    if exe is None:
        raise SystemExit("release_check: no ChartHorizon executable in %s" % bundle)

    # The Python code is compressed inside the executable, so a plain search misses it.
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(exe)
    check.scan("start.py (frozen)", archive.extract("start"), own=True)
    modules = 0
    for entry in archive.toc:
        if not entry.lower().endswith(".pyz"):
            continue
        pyz = archive.open_embedded_archive(entry)
        for name in pyz.toc:
            if name.startswith("test_") and name in own:
                check.refuse(name + " (frozen)", "a test")
            data = pyz.extract(name, raw=True)
            if data:
                check.scan(name + " (frozen)", data, own=name in own)
                modules += 1
    if not modules:
        raise SystemExit("release_check: found no frozen modules in %s" % exe)
    return count + modules


def main(argv):
    if len(argv) < 2 or argv[1] not in ("source", "bundle") or (argv[1] == "bundle") != (len(argv) == 3):
        raise SystemExit(__doc__.split("\n\n")[1])
    identity, words = machine_identity(), load_words()
    check = Check(identity, words)
    if argv[1] == "source":
        count = check_source(ROOT, check)
    else:
        count = check_bundle(argv[2], ROOT, check)
    if check.findings:
        print("release_check %s: %d finding(s), NOT building an installer" % (argv[1], len(check.findings)))
        for kind, where, text in check.findings:
            print("  [%s] %s  %s" % (kind, where.encode("ascii", "replace").decode(), text))
        return 1
    print("release_check %s: clean -- %d files and modules; identity: %s; private words: %s" % (
        argv[1], count, ", ".join(sorted(identity)) or "none (rented runner)",
        "%d patterns" % len(words) if words else "no list on this machine"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
