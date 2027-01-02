import importlib.util
import os
from pathlib import Path
import plistlib
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("migrate_token", Path(__file__).resolve().parents[1] / "deploy/launchd/migrate-token.py")
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


class Control:
    def __init__(self, loaded=True, fail_start=0):
        self.loaded = loaded
        self.fail_start = fail_start
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "print":
            return self.loaded if args[1].endswith(m.LABEL) else True
        if args[0] == "bootout":
            self.loaded = False
            return True
        if args[0] == "bootstrap":
            if self.fail_start:
                self.fail_start -= 1
                return False
            self.loaded = True
            return True
        raise AssertionError(args)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.old = self.home / "Library/Application Support/telemetry/posthog-token"
        self.new = self.home / ".config/yororaji/telemetry/posthog-token"
        self.agent = self.home / "Library/LaunchAgents" / f"{m.LABEL}.plist"
        self.old.parent.mkdir(parents=True)
        self.agent.parent.mkdir(parents=True)
        self.old.write_bytes(b"synthetic-token\n")
        self.old.chmod(0o600)
        self.settings = {"Label": m.LABEL, "ProgramArguments": ["/example/collector", "--config", "/example/config", "--queue", "/example/queue", "--token-file", str(self.old), "--port", "17483"], "RunAtLoad": True}
        self.agent.write_bytes(plistlib.dumps(self.settings, fmt=plistlib.FMT_BINARY))

    def test_migration_keeps_other_arguments_and_reloads_only_running_service(self):
        control = Control()
        m.migrate(self.home, control)
        self.assertFalse(self.old.exists())
        self.assertEqual(self.new.read_bytes(), b"synthetic-token\n")
        self.assertEqual(self.new.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.new.parent.stat().st_mode & 0o777, 0o700)
        self.settings["ProgramArguments"][6] = str(self.new)
        self.assertEqual(plistlib.loads(self.agent.read_bytes()), self.settings)
        self.assertTrue(self.agent.read_bytes().startswith(b"bplist"))
        self.assertEqual([x[0] for x in control.calls], ["print", "print", "bootout", "bootstrap"])
        self.assertTrue(control.loaded)
        control.calls.clear()
        m.migrate(self.home, control)
        self.assertEqual([x[0] for x in control.calls], ["print", "print"])

    def test_stopped_service_stays_stopped(self):
        control = Control(loaded=False)
        m.migrate(self.home, control)
        self.assertFalse(control.loaded)
        self.assertFalse(any(x[0] in {"bootout", "bootstrap"} for x in control.calls))
        self.assertFalse(self.old.exists())

    def test_same_files_remove_only_old(self):
        self.new.parent.mkdir(parents=True)
        self.new.write_bytes(self.old.read_bytes())
        m.migrate(self.home, Control())
        self.assertFalse(self.old.exists())
        self.assertEqual(self.new.read_bytes(), b"synthetic-token\n")

    def test_different_files_are_untouched(self):
        self.new.parent.mkdir(parents=True)
        self.new.write_bytes(b"different-synthetic-token")
        original = self.agent.read_bytes()
        with self.assertRaises(m.MigrationError): m.migrate(self.home, Control())
        self.assertEqual(self.old.read_bytes(), b"synthetic-token\n")
        self.assertEqual(self.new.read_bytes(), b"different-synthetic-token")
        self.assertEqual(self.agent.read_bytes(), original)

    def test_failed_reload_restores_old_path_and_loaded_service(self):
        original = self.agent.read_bytes()
        control = Control(fail_start=1)
        with self.assertRaises(m.MigrationError): m.migrate(self.home, control)
        self.assertTrue(control.loaded)
        self.assertEqual(self.agent.read_bytes(), original)
        self.assertEqual(self.old.read_bytes(), b"synthetic-token\n")
        self.assertFalse(self.new.exists())
        m.migrate(self.home, control)
        self.assertFalse(self.old.exists())

    def test_failed_rollback_preserves_token_files(self):
        control = Control(fail_start=2)
        with self.assertRaisesRegex(m.MigrationError, "rollback could not finish"):
            m.migrate(self.home, control)
        self.assertEqual(self.old.read_bytes(), b"synthetic-token\n")
        self.assertEqual(self.new.read_bytes(), b"synthetic-token\n")

    def test_no_installed_agent_moves_token_without_start(self):
        self.agent.unlink()
        control = Control(loaded=False)
        m.migrate(self.home, control)
        self.assertFalse(self.old.exists())
        self.assertFalse(self.agent.exists())
        self.assertFalse(control.loaded)

    def test_custom_agent_path_stops(self):
        self.settings["ProgramArguments"][6] = "/example/other-token"
        self.agent.write_bytes(plistlib.dumps(self.settings))
        with self.assertRaisesRegex(m.MigrationError, "custom token path"):
            m.migrate(self.home, Control())
        self.assertTrue(self.old.exists())
        self.assertFalse(self.new.exists())

    def test_symlink_destination_and_git_checkout_rejected(self):
        self.new.parent.parent.mkdir(parents=True)
        target = self.home / "other"
        target.mkdir()
        self.new.parent.symlink_to(target, target_is_directory=True)
        with self.assertRaises(m.MigrationError): m.migrate(self.home, Control())
        self.assertFalse((target / "posthog-token").exists())
        self.new.parent.unlink()
        self.new.parent.mkdir()
        (self.new.parent / ".git").mkdir()
        with self.assertRaises(m.MigrationError): m.migrate(self.home, Control())
        self.assertFalse(self.new.exists())
        self.assertTrue(self.old.exists())

    def test_old_parent_alias_does_not_delete_new_token(self):
        self.new.parent.mkdir(parents=True)
        os.rename(self.old, self.new)
        self.old.parent.rmdir()
        self.old.parent.symlink_to(self.new.parent, target_is_directory=True)
        with self.assertRaisesRegex(m.MigrationError, "alias"):
            m.migrate(self.home, Control())
        self.assertEqual(self.new.read_bytes(), b"synthetic-token\n")

    def test_missing_both_tokens_stops(self):
        self.old.unlink()
        with self.assertRaisesRegex(m.MigrationError, "No existing token"):
            m.migrate(self.home, Control())
        self.assertFalse(self.new.exists())

    def test_missing_old_new_but_plist_still_old(self):
        self.new.parent.mkdir(parents=True)
        os.rename(self.old, self.new)
        m.migrate(self.home, Control())
        self.assertEqual(plistlib.loads(self.agent.read_bytes())["ProgramArguments"][6], str(self.new))


if __name__ == "__main__":
    unittest.main()
