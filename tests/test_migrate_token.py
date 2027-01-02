import contextlib
import importlib.util
import io
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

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
                raise m.MigrationError("bootstrap failed")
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
        self.config = self.old.with_name("collector.json")
        self.target = self.new.with_name("collector.json")
        self.config.write_bytes(b'{"device_id":"synthetic-private"}')
        self.config.chmod(0o644)
        self.old.chmod(0o600)
        self.settings = {"Label": m.LABEL, "ProgramArguments": ["/example/collector", "--config", str(self.config), "--queue", "/example/queue", "--token-file", str(self.old), "--port", "17483"], "RunAtLoad": True}
        self.agent.write_bytes(plistlib.dumps(self.settings, fmt=plistlib.FMT_BINARY))

    def test_migration_keeps_other_arguments_and_reloads_only_running_service(self):
        control = Control()
        m.migrate(self.home, control)
        self.assertFalse(self.old.exists())
        self.assertEqual(self.new.read_bytes(), b"synthetic-token\n")
        self.assertEqual(self.new.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.new.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.target.read_bytes(), b'{"device_id":"synthetic-private"}')
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.settings["ProgramArguments"][2] = str(self.target)
        self.settings["ProgramArguments"][6] = str(self.new)
        self.assertEqual(plistlib.loads(self.agent.read_bytes()), self.settings)
        self.assertTrue(self.agent.read_bytes().startswith(b"bplist"))
        self.assertEqual([x[0] for x in control.calls], ["print", "print", "bootout", "bootstrap"])
        self.assertTrue(control.loaded)
        control.calls.clear()
        self.old.parent.chmod(0o777)
        with patch.object(Path, "chmod", side_effect=AssertionError):
            self.assertIn("SKIP:", m.migrate(self.home, control))
        self.assertFalse(control.calls)

    def test_empty_install_ignores_unrelated_paths(self):
        self.old.unlink()
        self.config.unlink()
        self.agent.write_bytes(b"unrelated")
        (self.home / ".config").symlink_to(self.home / "missing")
        control = Control()
        self.assertIn("SKIP:", m.migrate(self.home, control))
        self.assertFalse(control.calls)
        self.assertFalse(self.new.parent.exists())

    def test_completed_files_still_repair_stale_agent(self):
        self.new.parent.mkdir(parents=True)
        self.old.rename(self.new)
        self.config.rename(self.target)
        control = Control()
        m.migrate(self.home, control)
        args = plistlib.loads(self.agent.read_bytes())["ProgramArguments"]
        self.assertEqual((args[2], args[6]), (str(self.target), str(self.new)))
        self.assertTrue(control.loaded)
        self.assertEqual([x[0] for x in control.calls], ["print", "print", "bootout", "bootstrap"])

    def test_missing_plist_blocks_removal_for_loaded_service(self):
        self.agent.unlink()
        with self.assertRaisesRegex(m.MigrationError, "loaded"):
            m.migrate(self.home, Control())
        self.assertTrue(self.old.exists())
        self.assertFalse(self.new.exists())

    def test_token_over_collector_limit_stops_before_reload(self):
        self.old.write_bytes(b"x" * 4097)
        control = Control()
        with self.assertRaisesRegex(m.MigrationError, "4096"):
            m.migrate(self.home, control)
        self.assertFalse(control.calls)

    def test_files_at_destination_can_be_secured_without_launchctl(self):
        self.agent.unlink()
        self.new.parent.mkdir(parents=True)
        self.old.rename(self.new)
        self.config.rename(self.target)
        control = Control(loaded=False)
        m.migrate(self.home, control)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertFalse(control.calls)

    def test_source_checkout_and_linked_plist_backup_are_preserved(self):
        (self.old.parent / ".git").mkdir()
        backup = self.home / "backup.plist"
        os.link(self.agent, backup)
        original = backup.read_bytes()
        m.migrate(self.home, Control())
        self.assertEqual(backup.read_bytes(), original)
        self.assertNotEqual(self.agent.read_bytes(), original)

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
        self.assertTrue(self.config.exists())
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o644)
        self.assertFalse(self.target.exists())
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
        os.rename(self.config, self.target)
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

    def test_interrupted_hard_link_pair_can_finish(self):
        self.new.parent.mkdir(parents=True)
        os.link(self.config, self.target)
        m.migrate(self.home, Control())
        self.assertEqual(self.target.stat().st_nlink, 1)
        self.assertFalse(self.config.exists())

    def test_config_stage_failure_keeps_token_and_service(self):
        link = os.link

        def fail_config(source, destination, **kwargs):
            if source == self.config:
                raise OSError()
            return link(source, destination, **kwargs)

        control = Control()
        with patch.object(os, "link", fail_config), self.assertRaises(OSError):
            m.migrate(self.home, control)
        self.assertEqual([call[0] for call in control.calls], ["print", "print"])
        self.assertTrue(self.old.exists() and self.config.exists())
        self.assertFalse(self.new.exists() or self.target.exists())

    def test_config_conflict_precedes_any_change(self):
        self.new.parent.mkdir(parents=True)
        self.target.write_bytes(b"different")
        control = Control()
        with self.assertRaises(m.MigrationError):
            m.migrate(self.home, control)
        self.assertFalse(self.new.exists())
        self.assertEqual(self.target.read_bytes(), b"different")
        self.assertTrue(self.config.exists())
        self.assertFalse(control.calls)

    def test_identical_config_and_token_already_migrated(self):
        self.new.parent.mkdir(parents=True)
        self.old.rename(self.new)
        self.settings["ProgramArguments"][6] = str(self.new)
        self.agent.write_bytes(plistlib.dumps(self.settings))
        self.target.write_bytes(self.config.read_bytes())
        inode = self.target.stat().st_ino
        m.migrate(self.home, Control())
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertFalse(self.config.exists())
        self.assertEqual(plistlib.loads(self.agent.read_bytes())["ProgramArguments"][2], str(self.target))

    def test_missing_config_and_dangling_link_stop(self):
        self.config.unlink()
        for path in (None, self.config, self.target):
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(self.home / "missing")
            with self.assertRaises(m.MigrationError):
                m.migrate(self.home, Control())
            self.assertFalse(self.new.exists())
            if path:
                path.unlink()

    def test_custom_and_duplicate_config_flags_stop(self):
        args = self.settings["ProgramArguments"]
        for candidate in (args[:2] + ["custom"] + args[3:], args + ["-config=custom"], args + ["--config", "custom"]):
            self.settings["ProgramArguments"] = candidate
            self.agent.write_bytes(plistlib.dumps(self.settings))
            with self.assertRaises(m.MigrationError):
                m.migrate(self.home, Control())
            self.assertFalse(self.new.exists())

    def test_failure_removing_second_file_restores_both(self):
        original = self.agent.read_bytes()
        unlink = Path.unlink

        def fail_config(path, *args, **kwargs):
            if path == self.config:
                raise OSError()
            return unlink(path, *args, **kwargs)

        control = Control()
        with patch.object(Path, "unlink", fail_config), self.assertRaises((m.MigrationError, OSError)):
            m.migrate(self.home, control)
        self.assertTrue(control.loaded)
        self.assertEqual(self.agent.read_bytes(), original)
        self.assertTrue(self.old.exists() and self.config.exists())
        self.assertFalse(self.new.exists() or self.target.exists())

    def test_untrusted_links_and_permissions_stop(self):
        other = self.home / "other"
        os.link(self.config, other)
        with self.assertRaises(m.MigrationError):
            m.migrate(self.home, Control())
        other.unlink()
        self.agent.parent.chmod(0o777)
        with self.assertRaises(m.MigrationError):
            m.migrate(self.home, Control())
        self.assertFalse(self.new.exists())

    def test_foreign_config_owner_stops(self):
        lstat = Path.lstat

        def foreign(path):
            info = lstat(path)
            if path == self.config:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=os.getuid() + 1)
            return info

        with patch.object(Path, "lstat", foreign), self.assertRaises(m.MigrationError):
            m.migrate(self.home, Control())
        self.assertFalse(self.new.exists())

    def test_launchctl_failures_keep_diagnostics_and_status(self):
        for operation, args in (("print", ("gui/1",)), ("bootout", ("service",)),
                                ("bootstrap", ("gui/1", "agent"))):
            with self.subTest(operation=operation):
                result = SimpleNamespace(returncode=5, stderr=b"Input/output error: check service settings\n")
                with patch.object(m.subprocess, "run", return_value=result) as run, self.assertRaises(m.MigrationError) as caught:
                    m.launchctl(operation, *args)
                self.assertEqual(run.call_args.kwargs["stdout"], m.subprocess.DEVNULL)
                self.assertEqual(run.call_args.kwargs["stderr"], m.subprocess.PIPE)
                self.assertIn("Input/output error: check service settings", str(caught.exception))
                self.assertIn(operation, str(caught.exception))
                self.assertEqual(caught.exception.status, 5)

    def test_launchctl_start_failure_reports_os_error(self):
        with patch.object(m.subprocess, "run", side_effect=PermissionError("Permission denied")):
            with self.assertRaisesRegex(m.MigrationError, "launchctl print: Permission denied"):
                m.migrate(self.home)
        self.assertFalse(self.new.exists())

    def test_only_missing_service_is_quiet(self):
        result = SimpleNamespace(returncode=113, stderr=b"Could not find service")
        with patch.object(m.subprocess, "run", return_value=result):
            self.assertFalse(m.launchctl("print", "gui/1/" + m.LABEL))
            with self.assertRaisesRegex(m.MigrationError, "113"):
                m.launchctl("print", "gui/1")

    def test_rollback_preserves_both_launchctl_failures(self):
        results = [SimpleNamespace(returncode=code, stderr=message) for code, message in (
            (0, b""), (0, b""), (0, b""), (5, b"Bootstrap failed: 5: Input/output error"),
            (113, b"Could not find service"), (13, b"Permission denied"))]
        with patch.object(m.subprocess, "run", side_effect=results), self.assertRaises(m.MigrationError) as caught:
            m.migrate(self.home)
        self.assertEqual(caught.exception.status, 5)
        self.assertIn("Input/output error", str(caught.exception))
        self.assertIn("Permission denied", str(caught.exception))
        self.assertIn("rollback could not finish", str(caught.exception))
        self.assertTrue(self.old.exists() and self.new.exists())

    def test_uncertain_launchctl_state_stops_before_staging(self):
        results = [SimpleNamespace(returncode=0), SimpleNamespace(returncode=1, stderr=b"")]
        with patch.object(m.subprocess, "run", side_effect=results), self.assertRaises(m.MigrationError):
            m.migrate(self.home)
        self.assertFalse(self.new.exists())

    def test_entry_point_redacts_invalid_plist(self):
        self.agent.write_bytes(b"<plist><dict><synthetic-private></dict>")
        output = io.StringIO()
        with patch.object(m.sys, "platform", "darwin"), patch.object(Path, "home", return_value=self.home), \
                patch.object(m.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(self.home))), \
                patch.object(m.os, "umask"), patch.object(m.subprocess, "run", side_effect=AssertionError), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.assertEqual(m.main(), 1)
        self.assertNotIn("synthetic", output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())


if __name__ == "__main__":
    unittest.main()
