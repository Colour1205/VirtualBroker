import re
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from backend.app.data_access.in_memory_document_store import InMemoryDocumentStore
from backend.server import FRONTEND, Terminal, make_server


class FrontendAssetTests(unittest.TestCase):
    def setUp(self):
        self.server = make_server(0, Terminal(InMemoryDocumentStore()))
        Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request("GET", path)
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, body

    def test_every_frontend_file_is_served(self):
        files = [p for p in FRONTEND.iterdir() if p.suffix in {".js", ".css", ".html", ".svg"}]
        self.assertTrue(files)
        for path in files:
            name = "/" if path.name == "index.html" else "/" + path.name
            self.assertEqual(self.get(name)[0], 200, f"{path.name} is not served")

    def test_every_module_a_page_script_imports_exists_and_is_served(self):
        for path in FRONTEND.glob("*.js"):
            for target in re.findall(r'from\s+"\./([^"]+)"|import\s+"\./([^"]+)"', path.read_text(encoding="utf-8")):
                name = next(part for part in target if part)
                self.assertTrue((FRONTEND / name).exists(), f"{path.name} imports missing {name}")
                self.assertEqual(self.get("/" + name)[0], 200, f"{path.name} imports {name}, which the server does not serve")


if __name__ == "__main__":
    unittest.main()
