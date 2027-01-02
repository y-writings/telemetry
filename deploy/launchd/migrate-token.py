"""Move the Collector token and config and update only its installed LaunchAgent."""

from dataclasses import dataclass
import os
from pathlib import Path
import plistlib
import pwd
import stat
import subprocess
import sys
import tempfile
from typing import Optional

LABEL = "com.y-writings.telemetry"


class MigrationError(Exception):
    def __init__(self, message, status=1):
        super().__init__(message)
        self.status = status


def present(path):
    # A dangling link is a conflict. Only a missing path means no work.
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def inspect_path(path, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise MigrationError("Replace symlink aliases with direct paths before migrating.")
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise MigrationError("Check ownership and group/other write permissions.")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise MigrationError("Expected a directory without symlink aliases.")
    elif not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise MigrationError("Expected a nonempty regular file without symlinks.")
    return info


@dataclass
class Move:
    old: Path
    new: Path
    source: Optional[os.stat_result]
    target: Optional[os.stat_result]
    created: bool = False
    removed: bool = False

    def stage(self):
        if self.target:
            self.new.chmod(0o600)
        else:
            self.old.chmod(0o600)
            # Both paths are on the home volume. Never overwrite a destination.
            os.link(self.old, self.new, follow_symlinks=False)
            self.created = True

    def restore_source(self):
        if self.removed:
            if not os.path.samestat(self.target or self.source, self.new.lstat()):
                raise MigrationError("Destination changed during rollback.")
            if self.target and not os.path.samestat(self.source, self.target):
                with self.old.open("xb") as stream:
                    stream.write(self.new.read_bytes())
                    os.fchmod(stream.fileno(), stat.S_IMODE(self.source.st_mode))
            else:
                os.link(self.new, self.old, follow_symlinks=False)
        if self.source and os.path.samestat(self.source, self.old.lstat()):
            self.old.chmod(stat.S_IMODE(self.source.st_mode))
        if self.target and os.path.samestat(self.target, self.new.lstat()):
            self.new.chmod(stat.S_IMODE(self.target.st_mode))


def plan(old, new, name, has_source):
    source = inspect_path(old) if has_source else None
    target = inspect_path(new)
    if not source and not target:
        raise MigrationError(f"No existing {name}; restore it from backup or finish installation.")
    # Allow a link pair left by an interrupted migration, but no unrelated aliases.
    shared = source and target and os.path.samestat(source, target)
    for info in (source, target):
        if info and info.st_nlink != (2 if shared else 1):
            raise MigrationError(f"Restore a private copy of the {name} without unrelated hard links.")
        if info and name == "token" and info.st_size > 4096:
            raise MigrationError("Restore a valid token within the Collector limit of 4096 bytes.")
    if source and target and not shared and old.read_bytes() != new.read_bytes():
        raise MigrationError(f"Both {name} files exist and differ; compare backups and keep the correct version.")
    return Move(old, new, source, target)


def launchctl(operation, target, *args):
    # print can dump service arguments and environment. Keep only diagnostics.
    try:
        result = subprocess.run(["/bin/launchctl", operation, target, *args],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError as error:
        raise MigrationError(f"Cannot run launchctl {operation}: {error}. Check access to /bin/launchctl.") from None
    code = result.returncode
    if code == 0:
        return True
    service_probe = operation == "print" and target.endswith("/" + LABEL)
    if service_probe and code == 113:
        return False

    if operation == "print" and not service_probe:
        action = "Sign in to the owner's GUI session before retrying."
    elif operation == "bootstrap":
        action = "Check the Collector plist with plutil and verify the service state."
    else:
        action = "Check the Collector state with launchctl print before retrying."
    detail = result.stderr.decode(errors="replace").rstrip()
    message = f"launchctl {operation} failed (status {code}). {action}"
    if detail:
        message += "\n" + detail
    raise MigrationError(message, code if code > 0 else 128 - code)


def replace_plist(path, contents, mode):
    fd, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            os.fchmod(stream.fileno(), mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def agent_update(agent, moves):
    info = inspect_path(agent)
    if not info:
        return None
    original = agent.read_bytes()
    try:
        settings = plistlib.loads(original)
    except Exception:
        raise MigrationError("Repair the installed LaunchAgent with plutil before retrying.") from None
    if not isinstance(settings, dict):
        raise MigrationError("Restore the installed Collector LaunchAgent plist.")
    args = settings.get("ProgramArguments", [])
    if settings.get("Label") != LABEL or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise MigrationError("Restore the Collector label and ProgramArguments in the LaunchAgent.")
    changed = False
    for flag, name, move in zip(("--token-file", "--config"), ("token", "config"), moves):
        flags = [a for a in args if a.split("=", 1)[0].lstrip("-") == flag[2:]]
        if flags != [flag]:
            raise MigrationError(f"Set exactly one {flag} argument in the LaunchAgent.")
        index = args.index(flag) + 1
        if index >= len(args) or args[index] not in (str(move.old), str(move.new)):
            raise MigrationError(f"Installed LaunchAgent has a custom {name} path; restore the standard argument.")
        if args[index] == str(move.old):
            changed = True
            args[index] = str(move.new)
    fmt = plistlib.FMT_BINARY if original.startswith(b"bplist") else plistlib.FMT_XML
    revised = plistlib.dumps(settings, fmt=fmt, sort_keys=False) if changed else original
    return original, revised, stat.S_IMODE(info.st_mode)


def migrate(home, control=launchctl):
    home = Path(home)
    if not home.is_absolute() or home.resolve() != home:
        raise MigrationError("Expected the owner's absolute home directory without aliases.")
    old = home / "Library/Application Support/telemetry"
    new = home / ".config/yororaji/telemetry"
    agent = home / "Library/LaunchAgents" / f"{LABEL}.plist"
    files = (("posthog-token", "token"), ("collector.json", "config"))
    has_source = any(present(old / filename) for filename, _ in files)
    if not has_source and not any(present(new / filename) for filename, _ in files):
        return "SKIP: no token or config to migrate."

    def check_parents(parent, *, destination=False):
        current = home
        for part in ("", *parent.relative_to(home).parts):
            current /= part
            info = inspect_path(current, directory=True)
            if destination and present(current / ".git"):
                raise MigrationError("Move the destination outside the Git checkout before migrating.")
        return info

    if has_source:
        check_parents(old)
    directory = check_parents(new, destination=has_source)
    if has_source and directory and old.samefile(new):
        raise MigrationError("Separate the aliased source and destination directories.")
    moves = [plan(old / filename, new / filename, name, has_source) for filename, name in files]
    update = None
    if present(agent):
        check_parents(agent.parent)
        update = agent_update(agent, moves)
    rewrite = update and update[0] != update[1]
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    loaded = False
    if has_source or rewrite:
        control("print", domain)
        loaded = control("print", service)
        if loaded and not update:
            raise MigrationError("Collector is loaded; restore its missing LaunchAgent plist first.")
    elif (stat.S_IMODE(directory.st_mode) == 0o700
          and all(stat.S_IMODE(move.target.st_mode) == 0o600 for move in moves)):
        return "SKIP: token and config already migrated."

    stopped = changed = False
    try:
        new.mkdir(mode=0o700, parents=True, exist_ok=True)
        new.chmod(0o700)
        for move in moves:
            move.stage()
        if loaded:
            control("bootout", service)
            stopped = True
        if rewrite:
            replace_plist(agent, update[1], update[2])
            changed = True
        if stopped:
            control("bootstrap", domain, str(agent))
        for move in moves:
            if move.source:
                if (not os.path.samestat(move.source, move.old.lstat())
                        or not os.path.samestat(move.target or move.source, move.new.lstat())
                        or move.old.read_bytes() != move.new.read_bytes()):
                    raise MigrationError("Files changed during migration; check both locations.")
                move.old.unlink()
                move.removed = True
    except (OSError, MigrationError, KeyboardInterrupt) as failure:
        try:
            if stopped and control("print", service):
                control("bootout", service)
            for move in moves:
                move.restore_source()
            if changed:
                replace_plist(agent, update[0], update[2])
            if stopped:
                control("bootstrap", domain, str(agent))
            for move in moves:
                if move.created and os.path.samestat(move.source, move.new.lstat()):
                    move.new.unlink()
            if directory:
                new.chmod(stat.S_IMODE(directory.st_mode))
        except (OSError, MigrationError) as rollback:
            message = "Migration stopped and rollback could not finish; keep both copies and restore the plist and service state."
            status = 1
            if isinstance(failure, MigrationError):
                message += f"\nMigration: {failure}"
                status = failure.status
            if isinstance(rollback, MigrationError):
                message += f"\nRollback: {rollback}"
            raise MigrationError(message, status) from None
        raise
    if not has_source and not rewrite:
        return "PASS: restored private permissions for the token and config."
    return "Token and config migrated; LaunchAgent updated where installed."


def main():
    if sys.platform != "darwin":
        print("Migration must run on the owner's Mac.", file=sys.stderr)
        return 1
    os.umask(0o077)
    try:
        home = Path.home()
        if home != Path(pwd.getpwuid(os.getuid()).pw_dir):
            raise MigrationError("Run as the owner with the standard home directory.")
        print(migrate(home))
    except MigrationError as error:
        print(f"STOP: {error}", file=sys.stderr)
        return error.status
    except (Exception, KeyboardInterrupt):  # Parser and OS errors can include private input.
        print("STOP: could not complete local migration; check file ownership, paths and LaunchAgent.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
