"""Run with python3 panel/test_api.py. Requires PHP 8.2 CLI. Uses loopback only."""
import http.client
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

API = Path(__file__).with_name("fm-exchange-v1.php")
FM, PANEL = "https://fm.floorstock.by", "https://panel.floorstock.by"
LIST = {"action": "list"}
ITEM = dict(sku="00012", name="Дуб светлый", warehouse="СРП", qty=1.234567, unit="м²")
ORDER = dict(id="ФС-2413", shop="p-101", createdAt="2026-03-19T10:35:01.234Z",
             items=[ITEM, dict(ITEM, warehouse="Матусевича"), dict(ITEM, sku="KL-02", qty=2)])
CREATE = dict(action="create", order=ORDER)
ACCEPT = dict(action="advance", id=ORDER["id"], status="accepted")
READY = dict(ACCEPT, status="ready")
CANCEL = dict(action="cancel", id=ORDER["id"])


class Exchange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(["php", "-l", str(API)], check=True)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        web = Path(tmp.name) / "web"
        web.mkdir()
        shutil.copy(API, web)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.address = sock.getsockname()
        server = subprocess.Popen(
            ["php", "-d", "session.save_path=" + tmp.name, "-S", "%s:%d" % cls.address, "-t", str(web)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(server.wait, timeout=5)
        cls.addClassCleanup(server.terminate)
        for _ in range(100):
            try:
                with socket.create_connection(cls.address, timeout=0.1):
                    return
            except OSError:
                time.sleep(0.03)
        raise RuntimeError("PHP fixture did not start")

    def setUp(self):
        self.cookie = ""

    def call(self, origin, payload, expected=200, method="POST", mime="application/json"):
        headers = {"Content-Type": mime}
        if origin:
            headers["Origin"] = origin
        if self.cookie:
            headers["Cookie"] = self.cookie  # Explicitly replay Secure cookie on the HTTP test fixture.
        if method == "OPTIONS":
            headers.update({"Access-Control-Request-Method": "POST",
                            "Access-Control-Request-Headers": "content-type"})
        conn = http.client.HTTPConnection(*self.address, timeout=4)
        try:
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            conn.request(method, "/" + API.name, body, headers)
            res = conn.getresponse()
            raw = res.read()
        finally:
            conn.close()
        self.assertEqual(res.status, expected, raw[:200])
        self.assertIn("no-store", res.getheader("Cache-Control", ""))
        if origin in (FM, PANEL):
            self.assertEqual(res.getheader("Access-Control-Allow-Origin"), origin)
            self.assertEqual(res.getheader("Access-Control-Allow-Credentials"), "true")
        else:
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
        if expected == 204:
            self.assertIn("POST", res.getheader("Access-Control-Allow-Methods"))
            self.assertIn("content-type", res.getheader("Access-Control-Allow-Headers").lower())
            self.assertIsNone(res.getheader("Set-Cookie"))
            return
        result = json.loads(raw)
        self.assertIs(result["ok"], expected == 200)
        if expected != 200:
            self.assertRegex(result["error"], "[а-яА-Я]")
            return
        if not self.cookie:
            cookie = res.getheader("Set-Cookie")
            self.assertTrue(cookie.startswith("__Host-"))
            flags = [el.strip().lower() for el in cookie.split(";")[1:]]
            self.assertTrue({"httponly", "secure", "samesite=strict", "path=/"}.issubset(flags))
            self.assertNotIn("domain=", cookie.lower())
            self.cookie = cookie.split(";")[0]
        self.assertIs(result["oneCEnabled"], False)
        self.assertNotIn(b"ONE_C_", raw)
        self.assertNotIn(b"phone", raw)
        self.assertNotIn(b"comment", raw)
        return result["orders"]

    def test_origins_and_methods(self):
        self.call(FM, b"", 204, "OPTIONS")
        for bad in (None, "null", "http://fm.floorstock.by", FM + ".invalid", PANEL + "/"):
            self.call(bad, LIST, 403)
        self.call("null", b"", 403, "OPTIONS")
        self.call(PANEL, b"", 405, "GET")
        self.call(FM, LIST, 415, mime="text/plain")
        self.call(PANEL, CREATE, 403)
        self.call(PANEL, CANCEL, 403)
        self.call(FM, ACCEPT, 403)
        self.assertEqual(self.call(PANEL, LIST), [])

    def test_flow_and_retries(self):
        expected = [dict(ORDER, status="new", warehousePackets=2)]
        self.assertEqual(self.call(FM, CREATE), expected)
        self.assertEqual(self.call(PANEL, LIST), expected)
        self.call(PANEL, READY, 409)
        self.call(PANEL, dict(ACCEPT, status="shipped"), 422)
        self.call(FM, dict(CREATE, order=dict(ORDER, shop="p-102")), 409)
        for update in (ACCEPT, READY):
            expected[0]["status"] = update["status"]
            self.assertEqual(self.call(PANEL, update), expected)
            self.assertEqual(self.call(PANEL, update), expected)
            self.assertEqual(self.call(FM, CREATE), expected)
        self.call(PANEL, ACCEPT, 409)
        for _ in range(2):
            self.assertEqual(self.call(FM, CANCEL)[0]["status"], "cancelled")
        self.call(PANEL, READY, 409)
        self.assertEqual(self.call(FM, CREATE)[0]["status"], "cancelled")

    def test_isolation_and_sort(self):
        self.call(FM, CREATE)
        earlier = dict(ORDER, id="B", createdAt="2026-03-19T11:00:00+03:00")
        self.assertEqual([o["id"] for o in self.call(FM, dict(CREATE, order=earlier))], [ORDER["id"], "B"])
        original, self.cookie = self.cookie, ""
        self.assertEqual(self.call(PANEL, LIST), [])
        self.assertNotEqual(original, self.cookie)
        self.call(FM, CANCEL, 404)
        self.call(PANEL, ACCEPT, 404)
        self.cookie = original
        self.assertEqual(self.call(PANEL, LIST)[0]["status"], "new")

    def test_invalid_data(self):
        self.call(FM, b"{", 400)
        self.call(FM, b" " * 65537, 413)
        self.call(FM, {"action": "send"}, 400)
        for qty in (0, -3, 0.0000001, True, None, "1", [], 10**12):
            self.call(FM, dict(CREATE, order=dict(ORDER, items=[dict(ITEM, qty=qty)])), 422)
        for changes in (dict(phone="demo"), dict(comment="demo"), dict(items=[]),
                        dict(items=[dict(ITEM, warehouse="")]), dict(createdAt="2026-02-30")):
            self.call(FM, dict(CREATE, order=dict(ORDER, **changes)), 422)
        self.assertEqual(self.call(PANEL, LIST), [])

    def test_server_only_packets(self):
        script = ('require $argv[1]; echo json_encode(warehousePackets('
                  'json_decode(stream_get_contents(STDIN), true)));')
        packets = json.loads(subprocess.check_output(
            ["php", "-r", script, str(API)], input=json.dumps(ORDER["items"]).encode()))
        first = dict(code="00012", count=ITEM["qty"])
        self.assertEqual(packets, [
            dict(method="POST", route="ONE_C_ORDER_URL",
                 body=dict(warehouse_name=name, phone="", comment="", items=items))
            for name, items in [("СРП", [first, dict(code="KL-02", count=2)]), ("Матусевича", [first])]
        ])


if __name__ == "__main__":
    unittest.main()
