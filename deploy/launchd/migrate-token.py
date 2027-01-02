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
    pass


def inspect_path(path, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise MigrationError("Paths must not contain symlink aliases.")
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise MigrationError("Check ownership and group/other write permissions.")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise MigrationError("Expected a directory without symlink aliases.")
        if os.path.lexists(path / ".git"):
            raise MigrationError("Do not migrate files inside a Git checkout.")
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


def plan(old, new, name):
    source, target = inspect_path(old), inspect_path(new)
    if not source and not target:
        raise MigrationError(f"No existing {name}; follow the new installation procedure.")
    # Allow a link pair left by an interrupted migration, but no unrelated aliases.
    shared = source and target and os.path.samestat(source, target)
    for info in (source, target):
        if info and info.st_nlink != (2 if shared else 1):
            raise MigrationError(f"Unexpected hard link to the {name}.")
        if info and name == "token" and info.st_size > 4096:
            raise MigrationError("Token exceeds the Collector size limit.")
    if source and target and not shared and old.read_bytes() != new.read_bytes():
        raise MigrationError(f"Both {name} files exist and differ; neither was changed.")
    return Move(old, new, source, target)


def launchctl(*args):
    code = subprocess.run(["/bin/launchctl", *args], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if args[0] == "print" and code not in (0, 113):
        raise MigrationError("Cannot determine the launchd service state.")
    return code == 0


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
    if info.st_nlink != 1:
        raise MigrationError("Unexpected hard link to the LaunchAgent.")
    original = agent.read_bytes()
    settings = plistlib.loads(original)
    args = settings.get("ProgramArguments", [])
    if settings.get("Label") != LABEL or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise MigrationError("Unexpected LaunchAgent settings.")
    changed = False
    for flag, name, move in zip(("--token-file", "--config"), ("token", "config"), moves):
        flags = [a for a in args if a.split("=", 1)[0].lstrip("-") == flag[2:]]
        if flags != [flag]:
            raise MigrationError(f"Expected one {flag} argument.")
        index = args.index(flag) + 1
        if index >= len(args) or args[index] not in (str(move.old), str(move.new)):
            raise MigrationError(f"Installed LaunchAgent has a custom {name} path; no files changed.")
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
    inspect_path(home, directory=True)
    for parent in (old, new, agent.parent):
        current = home
        for part in parent.relative_to(home).parts:
            current /= part
            inspect_path(current, directory=True)
    if old.exists() and new.exists() and old.samefile(new):
        raise MigrationError("The source and destination directories are aliases.")
    moves = [plan(old / filename, new / filename, name)
             for filename, name in (("posthog-token", "token"), ("collector.json", "config"))]
    update = agent_update(agent, moves)
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if not control("print", domain):
        raise MigrationError("Cannot inspect the current GUI launchd domain.")
    loaded = control("print", service)
    if loaded and not update:
        raise MigrationError("The service is loaded but its expected LaunchAgent plist is missing.")

    stopped = changed = False
    directory = inspect_path(new, directory=True)
    try:
        new.mkdir(mode=0o700, parents=True, exist_ok=True)
        new.chmod(0o700)
        for move in moves:
            move.stage()
        if not any(move.source for move in moves) and (not update or update[0] == update[1]):
            return "Token and config already at the standard paths."
        if loaded:
            if not control("bootout", service):
                raise MigrationError("Could not stop the loaded Collector.")
            stopped = True
        if update and update[0] != update[1]:
            replace_plist(agent, update[1], update[2])
            changed = True
        if stopped and not control("bootstrap", domain, str(agent)):
            raise MigrationError("Could not reload the Collector.")
        for move in moves:
            if move.source:
                if (not os.path.samestat(move.source, move.old.lstat())
                        or not os.path.samestat(move.target or move.source, move.new.lstat())
                        or move.old.read_bytes() != move.new.read_bytes()):
                    raise MigrationError("Files changed during migration; check both locations.")
                move.old.unlink()
                move.removed = True
    except (OSError, MigrationError, KeyboardInterrupt):
        try:
            if stopped and control("print", service) and not control("bootout", service):
                raise MigrationError("Could not unload the failed service.")
            for move in moves:
                move.restore_source()
            if changed:
                replace_plist(agent, update[0], update[2])
            if stopped and not control("bootstrap", domain, str(agent)):
                raise MigrationError("Could not restore the previous service.")
            for move in moves:
                if move.created and os.path.samestat(move.source, move.new.lstat()):
                    move.new.unlink()
            if directory:
                new.chmod(stat.S_IMODE(directory.st_mode))
        except (OSError, MigrationError):
            raise MigrationError("Migration stopped and rollback could not finish; retain files for recovery.") from None
        raise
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
        return 1
    except (Exception, KeyboardInterrupt):  # Parser and OS errors can include private input.
        print("STOP: could not complete local migration; check file ownership, paths and LaunchAgent.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
