"""Move the existing Collector token and update only its installed LaunchAgent."""

import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile

LABEL = "com.y-writings.telemetry"


class MigrationError(Exception):
    pass


def token_info(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not 0 < info.st_size <= 4096:
        raise MigrationError("Expected a nonempty, owner-owned regular token file.")
    return info


def private_directory(home, directory):
    # Never put a real token in a repository, including through a symlink.
    if (home / ".git").exists():
        raise MigrationError("The token destination is inside a Git checkout.")
    current = home
    for part in directory.relative_to(home).parts:
        current = current / part
        if current.is_symlink():
            raise MigrationError("The token destination must not traverse a symlink.")
        current.mkdir(mode=0o700, exist_ok=True)
        if (current / ".git").exists():
            raise MigrationError("The token destination is inside a Git checkout.")
    if directory.stat().st_uid != os.getuid():
        raise MigrationError("The token directory must be owned by the current user.")
    directory.chmod(0o700)


def launchctl(*args):
    return subprocess.run(["launchctl", *args], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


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


def agent_update(agent, old, new):
    try:
        info = agent.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise MigrationError("Expected an owner-owned regular LaunchAgent plist.")
    original = agent.read_bytes()
    settings = plistlib.loads(original)
    args = settings.get("ProgramArguments", [])
    if settings.get("Label") != LABEL or not isinstance(args, list) or args.count("--token-file") != 1:
        raise MigrationError("Installed LaunchAgent does not have the expected token argument.")
    index = args.index("--token-file") + 1
    if index >= len(args) or args[index] not in (str(old), str(new)):
        raise MigrationError("Installed LaunchAgent has a custom token path; no files changed.")
    if args[index] == str(new):
        return (original, original, stat.S_IMODE(info.st_mode))
    args[index] = str(new)
    fmt = plistlib.FMT_BINARY if original.startswith(b"bplist") else plistlib.FMT_XML
    return (original, plistlib.dumps(settings, fmt=fmt, sort_keys=False), stat.S_IMODE(info.st_mode))


def migrate(home, control=launchctl):
    home = Path(home).resolve()
    old = home / "Library/Application Support/telemetry/posthog-token"
    new = home / ".config/yororaji/telemetry/posthog-token"
    agent = home / "Library/LaunchAgents" / f"{LABEL}.plist"
    # Check the destination before reading or writing a token through it.
    for path in (new.parent, new.parent.parent, new.parent.parent.parent):
        if path.is_symlink():
            raise MigrationError("The token destination must not traverse a symlink.")
    old_info, new_info = token_info(old), token_info(new)
    if old_info is None and new_info is None:
        raise MigrationError("No existing token; follow the new installation procedure.")
    if old_info and new_info:
        if old.resolve() == new.resolve():
            raise MigrationError("Old and new paths alias the same directory entry; no files changed.")
        if old.read_bytes() != new.read_bytes():
            raise MigrationError("Both token files exist and differ; neither was changed.")
    update = agent_update(agent, old, new)
    private_directory(home, new.parent)
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    if not control("print", domain):
        raise MigrationError("Cannot inspect the current GUI launchd domain.")
    running = control("print", service)
    if running and update is None:
        raise MigrationError("The service is loaded but its expected LaunchAgent plist is missing.")

    if new_info:
        new.chmod(0o600)
    if not old_info and (update is None or update[0] == update[1]):
        return "Token already at the standard path."

    created = stopped = changed = False
    try:
        if not new_info:
            old.chmod(0o600)
            # A hard link is non-overwriting and keeps the original until the
            # LaunchAgent is ready. Both standard paths are on the user's home volume.
            os.link(old, new, follow_symlinks=False)
            created = True
        if running:
            if not control("bootout", service):
                raise MigrationError("Could not stop the loaded Collector.")
            stopped = True
        if update and update[0] != update[1]:
            replace_plist(agent, update[1], update[2])
            changed = True
        if stopped and not control("bootstrap", domain, str(agent)):
            raise MigrationError("Could not restart the Collector with the standard token path.")
    except (OSError, MigrationError):
        # The old file has not been unlinked. Restore the previous plist and
        # loaded/stopped state before discarding a link made by this attempt.
        try:
            if stopped and control("print", service) and not control("bootout", service):
                raise MigrationError("Could not unload the failed service.")
            if changed:
                replace_plist(agent, update[0], update[2])
            if stopped and not control("bootstrap", domain, str(agent)):
                raise MigrationError("Could not restore the previous service.")
            if created:
                new.unlink()
        except (OSError, MigrationError):
            raise MigrationError("Migration stopped and rollback could not finish; token files retained for recovery.") from None
        raise

    if old_info:
        try:
            old.unlink()
        except OSError:
            raise MigrationError("New path is ready, but the identical old file could not be removed; retry migration.") from None
    return "Token migrated; LaunchAgent updated where installed."


def main():
    if sys.platform != "darwin":
        print("Migration must run on the owner's Mac.", file=sys.stderr)
        return 1
    os.umask(0o077)
    try:
        print(migrate(Path.home()))
    except MigrationError as error:
        print(f"STOP: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, AttributeError, plistlib.InvalidFileException):
        print("STOP: could not complete local migration; check file ownership, paths and LaunchAgent.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
