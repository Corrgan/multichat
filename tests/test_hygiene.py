# SPDX-License-Identifier: GPL-3.0-or-later
"""The tests themselves: nothing leaks into later tests, no fixed ports, no way out to the network."""
import ast
import http.server
import re
import threading
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
QT_DIALOGS = {"QMenu", "QMessageBox", "QInputDialog", "QFileDialog", "QDialog"}


def trees():
    for path in sorted(TESTS.glob("*.py")):
        yield path.name, ast.parse(path.read_text(encoding="utf-8"))


def test_no_permanent_override_of_dialogs_or_the_browser():
    """`QMessageBox.question = …` stays for every later test; monkeypatch.setattr takes it back."""
    found = []
    for name, tree in trees():
        for node in ast.walk(tree):
            for target in node.targets if isinstance(node, ast.Assign) else []:
                if not isinstance(target, ast.Attribute):
                    continue
                owner = ast.unparse(target.value)
                if owner.split(".")[-1] in QT_DIALOGS or ast.unparse(target) == "oauth.webbrowser.open":
                    found.append(f"{name}:{node.lineno} {ast.unparse(target)}")
    assert not found, found


def test_no_fixed_server_ports():
    """Two test runs at once (or a running app) must not collide; see the free_port fixture."""
    found = []
    for name, tree in trees():
        constants = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                     for t in n.targets if isinstance(t, ast.Name) and t.id.endswith("PORT")}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, (ast.Name, ast.Attribute)):
                continue
            called = ast.unparse(node.func).split(".")[-1]
            index = {"TCPSite": 2, "start": 0}.get(called)
            if index is None or len(node.args) <= index:
                continue
            port = node.args[index]
            fixed = isinstance(port, ast.Constant) and isinstance(port.value, int) and port.value > 0
            if fixed or any(isinstance(n, ast.Name) and n.id in constants for n in ast.walk(port)):
                found.append(f"{name}:{node.lineno} {ast.unparse(node)}")
    assert not found, found


def test_login_tests_do_not_use_the_apps_port():
    from multichat.accounts import oauth

    assert oauth.REDIRECT_PORT != 17563 and oauth.REDIRECT_URI == f"http://localhost:{oauth.REDIRECT_PORT}/callback"


class _Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def test_curl_cffi_reaches_only_this_machine():
    from curl_cffi import requests as cf

    # 127.0.0.2 is not on the allow list but never leaves this machine, so a missing guard is harmless here
    for call in (lambda: cf.get("http://127.0.0.2:9/", timeout=2),
                 lambda: cf.post("http://127.0.0.2:9/", timeout=2),
                 lambda: cf.Session().get("http://127.0.0.2:9/", timeout=2),
                 lambda: cf.Session().ws_connect("ws://127.0.0.2:9/")):
        with pytest.raises(cf.exceptions.ConnectionError, match="disabled in tests"):
            call()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert cf.get(f"http://127.0.0.1:{server.server_port}/", timeout=5).content == b"ok"
    finally:
        server.shutdown()
        server.server_close()


def test_ci_runs_the_old_lxml_negative_control():
    workflow = (TESTS.parent / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    wanted = re.search(r'== "([0-9a-f]{64})"', (TESTS / "test_native_security.py").read_text(encoding="utf-8")).group(1)
    assert f"SHA256: {wanted}" in workflow and "MULTICHAT_OLD_LXML_WHEEL=$wheel" in workflow
