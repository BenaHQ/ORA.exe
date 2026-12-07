import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from lumen import config, mcp_client, plugins, skills


def make_plugin(root: Path, name="demo", server="pdf") -> Path:
    folder = root / name
    (folder / ".claude-plugin").mkdir(parents=True)
    (folder / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"name": name, "version": "1.0.0", "description": "Prova", "author": {"name": "Test"}}), "utf-8")
    (folder / "skills" / "riassumi").mkdir(parents=True)
    (folder / "skills" / "riassumi" / "SKILL.md").write_text("---\nname: riassumi\ndescription: Riassume\n---\n\nRiassumi.", "utf-8")
    (folder / "skills" / "riassumi" / "esempio.md").write_text("esempio", "utf-8")
    (folder / "commands").mkdir()
    (folder / "commands" / "apri.md").write_text("---\ndescription: Apre un file\nargument-hint: \"[percorso]\"\n---\n\nApri $ARGUMENTS.", "utf-8")
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": {server: {"command": "npx", "args": ["-y", "x"]}}}), "utf-8")
    return folder


class Plugins(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "SETTINGS_PATH", self.data / "settings.json"))
        self.enterContext(patch.object(skills, "SKILLS_DIR", self.data / "skills"))
        self.enterContext(patch.object(plugins, "PLUGINS_DIR", self.data / "plugins"))
        self.enterContext(patch.object(plugins, "HOME", self.data / "home"))
        self.enterContext(patch.object(mcp_client, "MCP_PATH", self.data / "mcp.json"))
        skills.SKILLS_DIR.mkdir()

    def test_install_toggle_and_uninstall(self):
        source = make_plugin(self.data / "src")
        info = plugins.public(plugins.inspect(source))
        self.assertEqual([s["name"] for s in info["skills"]], ["riassumi"])
        self.assertEqual(info["commands"][0]["argument_hint"], "[percorso]")

        record, servers = plugins.install_path(str(source))
        self.assertEqual(record["skill_slugs"], ["riassumi"])
        self.assertEqual(record["command_slugs"], ["apri"])
        self.assertEqual(servers, {"pdf": {"command": "npx", "args": ["-y", "x"], "disabled": True}})
        self.assertTrue((skills.SKILLS_DIR / "riassumi" / "esempio.md").is_file())
        command = skills.get_skill("apri")
        self.assertEqual(command["description"], "Apre un file")
        self.assertIn("$ARGUMENTS", command["body"])
        with self.assertRaises(FileExistsError):
            plugins.install_path(str(source))

        plugins.set_enabled("demo", False)
        self.assertEqual({s["slug"]: s["enabled"] for s in skills.list_skills()}, {"apri": False, "riassumi": False})
        plugins.set_enabled("demo", True)
        self.assertTrue(all(s["enabled"] for s in skills.list_skills()))

        self.assertEqual(plugins.uninstall("demo"), ["pdf"])
        self.assertEqual(skills.list_skills(), [])
        self.assertEqual(plugins.list_installed(), [])

    def test_name_conflicts_get_plugin_prefix(self):
        skills.save_skill("riassumi", "mia", "corpo")
        mcp_client.save_config({"mcpServers": {"pdf": {"command": "altro"}}})
        record, servers = plugins.install_path(str(make_plugin(self.data / "src")))
        self.assertEqual(record["skill_slugs"], ["demo-riassumi"])
        self.assertEqual(list(servers), ["demo-pdf"])
        self.assertEqual(skills.get_skill("riassumi")["description"], "mia")

    def test_zip_package_and_discovery(self):
        source = make_plugin(self.data / "src", name="zippato")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for file in source.rglob("*"):
                archive.write(file, f"zippato/{file.relative_to(source).as_posix()}")
        buffer.seek(0)
        record, _ = plugins.install_zip(buffer, "zippato.zip")
        self.assertEqual(record["name"], "zippato")
        self.assertEqual(record["origin"], "zip:zippato.zip")

        make_plugin(self.data / "home" / ".claude" / "plugins" / "synced" / "bucket", name="dal-pc")
        found = {p["name"]: p["installed"] for p in plugins.discoverable()}
        self.assertEqual(found, {"dal-pc": False})

    def test_bad_packages_are_rejected(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("../fuori.txt", "x")
        buffer.seek(0)
        with self.assertRaises(plugins.PluginError):
            plugins.install_zip(buffer, "male.zip")
        empty = self.data / "vuoto" / ".claude-plugin"
        empty.mkdir(parents=True)
        (empty / "plugin.json").write_text('{"name": "vuoto"}', "utf-8")
        with self.assertRaises(plugins.PluginError):
            plugins.install_path(str(empty.parent))
        with self.assertRaises(plugins.PluginError):
            plugins.install_path(str(self.data / "inesistente"))


if __name__ == "__main__":
    unittest.main()
