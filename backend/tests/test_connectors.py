import tempfile
import unittest
from pathlib import Path

from lumen import connectors


class Connectors(unittest.TestCase):
    def test_specs_use_claude_desktop_format(self):
        name, spec = connectors.build_spec("microsoft365", {"read_only": True})
        self.assertEqual(name, "microsoft-365")
        self.assertEqual(spec, {"command": "npx", "args": ["-y", "@softeria/ms-365-mcp-server", "--read-only"]})
        _, spec = connectors.build_spec("microsoft365", {"read_only": False, "org_mode": True})
        self.assertEqual(spec["args"][-1], "--org-mode")
        _, spec = connectors.build_spec("google", {"client_id": "id", "client_secret": "s", "email": "a@b.it"})
        self.assertEqual(spec["command"], "uvx")
        self.assertIn("--read-only", spec["args"])
        self.assertEqual(spec["env"], {"GOOGLE_OAUTH_CLIENT_ID": "id", "GOOGLE_OAUTH_CLIENT_SECRET": "s", "USER_GOOGLE_EMAIL": "a@b.it"})
        _, spec = connectors.build_spec("github", {"token": "abc"})
        self.assertEqual(spec["headers"], {"Authorization": "Bearer abc"})
        _, spec = connectors.build_spec("notion", {"token": "ntn_x"})
        self.assertEqual(spec["env"], {"NOTION_TOKEN": "ntn_x"})

    def test_validation(self):
        with self.assertRaisesRegex(connectors.ConnectorError, "Token"):
            connectors.build_spec("notion", {})
        with self.assertRaises(connectors.ConnectorError):
            connectors.build_spec("google", {"client_id": "id", "client_secret": "s", "email": "no"})
        with self.assertRaises(connectors.ConnectorError):
            connectors.build_spec("github", {"token": "a\nb"})
        with self.assertRaises(connectors.ConnectorError):
            connectors.build_spec("sconosciuto", {})
        with self.assertRaises(connectors.ConnectorError):
            connectors.build_spec("folders", {"folders": "relativa"})
        with self.assertRaisesRegex(connectors.ConnectorError, "disco"):
            connectors.build_spec("folders", {"folders": Path.cwd().anchor})
        with tempfile.TemporaryDirectory() as folder:
            _, spec = connectors.build_spec("folders", {"folders": f"{folder}\n\n"})
            self.assertEqual(spec["args"][-1], str(Path(folder).resolve()))

    def test_listing_marks_installed_connectors(self):
        config = {"mcpServers": {"posta": {"command": "npx", "args": ["-y", "@softeria/ms-365-mcp-server"], "disabled": True},
                                 "altro": {"command": "x"}}}
        items = {i["id"]: i for i in connectors.listing(config, {"posta": {"status": "disabled", "tools": []}})}
        self.assertTrue(items["microsoft365"]["installed"])
        self.assertEqual(items["microsoft365"]["server"], "posta")
        self.assertTrue(items["microsoft365"]["disabled"])
        self.assertFalse(items["notion"]["installed"])
        self.assertNotIn("env", items["google"])


if __name__ == "__main__":
    unittest.main()
