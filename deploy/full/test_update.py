"""Offline regression tests for the Full updater. No daemon or real site is used."""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import update

HERE = Path(__file__).resolve().parent


class FullUpdateTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        work = HERE.parents[1] / ".dev"
        work.mkdir(exist_ok=True)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=work)))
        stack.callback(os.chdir, Path.cwd())
        os.chdir(root)
        self.kit = root / "release"
        self.kit.mkdir()
        stack.enter_context(
            patch.multiple(update, ROOT=root, KIT=self.kit, POINTER=root / ".px-update")
        )
        for name in update.CONFIG:
            Path(name).write_text("original " + name)
        for name in (*update.PAYLOAD, "update.py"):
            (self.kit / name).write_text("new " + name)
        Path(".built").write_text("site.test files.site.test\n")
        Path("compose.override.yaml").write_text("admin ports\n")
        Path("compose.yaml").write_text(
            (HERE / "compose.yaml")
            .read_text()
            .replace("      - -c\n      - default_statistics_target=20\n", "")
            + "# local settings\n"
        )
        Path("px.sh").write_text(
            (HERE / "px.sh")
            .read_text()
            .replace(
                "if [[ -f compose.override.yaml ]]; then compose+=(-f compose.override.yaml); fi\n",
                "",
            )
        )
        self.before = update.hashes()
        self.config = {
            "name": "proofxivfull",
            "volumes": {k: {"name": "proofxivfull_" + k} for k in update.CODE + update.DATA},
            "services": {
                "postgres": {"command": ["postgres", "-c", "jit=off"]},
                "caddy": {
                    "environment": {
                        "PROOFXIV_DOMAIN": "site.test",
                        "PROOFXIV_FILES_DOMAIN": "files.site.test",
                    }
                },
            },
        }
        self.ids = dict.fromkeys(update.SERVICES, "abc")
        self.mock = {}
        for name in (
            "config",
            "run",
            "output",
            "check_sources",
            "inspect_stack",
            "check_space",
            "prepare_code",
            "start",
        ):
            self.mock[name] = stack.enter_context(patch.object(update, name))
        self.mock["config"].side_effect = self.expanded
        self.mock["inspect_stack"].return_value = self.ids
        self.mock["start"].return_value = self.ids
        self.mock["output"].side_effect = self.details
        stack.enter_context(patch.object(update.secrets, "token_hex", return_value="1234abcd"))

    def expanded(self, path="compose.yaml"):
        cfg = json.loads(json.dumps(self.config))
        if "default_statistics_target=20" in Path(path).read_text():
            cfg["services"]["postgres"]["command"] += ["-c", "default_statistics_target=20"]
            for name in update.CODE:
                volume = f"proofxivfull_110_1234abcd_{name}"
                self.assertIn(volume, Path(path).read_text())
                cfg["volumes"][name]["name"] = volume
        return cfg

    def details(self, *args):
        if args[-1] == "{{.Architecture}}":
            return "x86_64"
        if args[-1] == "show default_statistics_target":
            return "20"
        return "fixture"

    def test_check_does_not_stop_or_write(self):
        update.update(True)
        self.assertEqual(update.hashes(), self.before)
        self.assertFalse(update.POINTER.exists())
        self.mock["prepare_code"].assert_not_called()
        self.mock["run"].assert_not_called()

    def test_ports_must_match_before_stop(self):
        cfg = self.config
        cfg["services"] = dict.fromkeys(update.SERVICES, {"image": "example", "ports": []})
        actual = {
            "Config": {"Labels": {"com.docker.compose.project.working_dir": str(update.ROOT)}},
            "State": {},
            "Image": "sha",
            "HostConfig": {"PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}},
        }
        self.mock["output"].side_effect = ["cid", json.dumps([actual]), "sha"]
        with self.assertRaisesRegex(RuntimeError, "Порты"):
            self.inspect_real(cfg)
        self.mock["run"].assert_not_called()

    inspect_real = staticmethod(update.inspect_stack)

    def test_backup_failure_resumes_original_stack(self):
        def commands(*cmd):
            if cmd[0] == "bash":
                raise OSError("dump failed")

        self.mock["run"].side_effect = commands
        with self.assertRaisesRegex(OSError, "dump failed"):
            update.update(False)
        self.mock["prepare_code"].assert_not_called()
        self.mock["start"].assert_called_once_with(update.volume_names(self.config))
        self.assertEqual(update.hashes(), self.before)

    def test_failed_start_rolls_back_both_code_volumes(self):
        self.mock["start"].side_effect = [RuntimeError("start failed"), self.ids]
        with self.assertRaisesRegex(RuntimeError, "start failed"):
            update.update(False)
        self.assertFalse(update.POINTER.exists())
        self.assertEqual(update.hashes(), self.before)
        first, last = self.mock["start"].call_args_list
        old = update.volume_names(self.config)
        self.assertEqual(last.args[0], old)
        for key in update.DATA:
            self.assertEqual(first.args[0][key], old[key])
        for key in update.CODE:
            self.assertNotEqual(first.args[0][key], old[key])

    def test_apply_repeat_and_manual_rollback(self):
        update.update(False)
        self.assertIn("# local settings", Path("compose.yaml").read_text())
        self.assertIn("compose.override.yaml", Path("px.sh").read_text())
        self.assertTrue((update.POINTER / "complete").is_file())
        for name, checksum in self.before.items():
            self.assertEqual(update.digest(update.POINTER / name), checksum)
            if name not in update.MANAGED:
                self.assertEqual(update.hashes()[name], checksum)
        update.update(False)
        self.mock["prepare_code"].assert_called_once()
        update.rollback()
        self.assertEqual(update.hashes(), self.before)
        self.assertFalse(update.POINTER.exists())

    def test_changed_instance_after_start_restores_previous_code(self):
        with (
            patch.object(update, "identity", side_effect=["old", "different", "old"]),
            self.assertRaisesRegex(RuntimeError, "изменились база"),
        ):
            update.update(False)
        self.assertEqual(self.mock["start"].call_count, 2)
        self.assertEqual(update.hashes(), self.before)

    def test_rollback_rejects_configuration_drift(self):
        update.update(False)
        Path("compose.override.yaml").write_text("new admin ports")
        self.mock["run"].reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Настройки"):
            update.rollback()
        self.mock["run"].assert_not_called()
        self.assertEqual(Path("compose.override.yaml").read_text(), "new admin ports")


if __name__ == "__main__":
    unittest.main()
