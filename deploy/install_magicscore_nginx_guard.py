#!/usr/bin/env python3
"""Conservative, reversible origin rate/concurrency guard installer.

Default is read-only. --apply validates the running Nginx config, edits only
the identified Magicscore proxy server, tests and reloads. Refuses ambiguous
locations/includes or existing limits rather than overriding them.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent
HTTP_CONFIG = Path("/etc/nginx/conf.d/magicscore-heavy-guard.conf")
SERVER_CONFIG = Path("/etc/nginx/magicscore-heavy-server.inc")
INCLUDE = f"\n    include {SERVER_CONFIG};\n"


def run(*args):
    return subprocess.check_output(args, stderr=subprocess.STDOUT, text=True)


def source_blocks(dump):
    """nginx -T emits each loaded file with its absolute configuration path."""
    parts = re.split(r"^# configuration file (/.+?):\s*$", dump, flags=re.M)
    return list(zip(parts[1::2], parts[2::2]))


def masked(text):
    """Preserve offsets but remove comments and quoted strings for braces."""
    pattern = r"""\#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\\."""
    return re.sub(pattern, lambda m: "".join("\n" if c == "\n" else " " for c in m[0]), text)


def server_blocks(text):
    clean = masked(text)
    for match in re.finditer(r"(?m)(?:^|[;}])\s*server\s*\{", clean):
        start = clean.index("{", match.start())
        depth = 1
        for i in range(start + 1, len(clean)):
            if clean[i] == "{":
                depth += 1
            elif clean[i] == "}":
                depth -= 1
                if depth == 0:
                    yield start, i, clean[start + 1:i]
                    break


def find_target(dump):
    files = source_blocks(dump)
    if not files:
        raise ValueError("nginx -T did not expose loaded configuration files")
    if not any(re.search(r"\binclude\s+/etc/nginx/conf\.d/\*\.conf\s*;", masked(body))
               for _, body in files):
        raise ValueError("standard conf.d/*.conf include not found; inspect http context manually")

    matches = []
    existing_limits = []
    for name, body in files:
        clean = masked(body)
        # Refuse other active limit rules globally, including child scopes:
        # adding a limit in a child otherwise disables inherited limits.
        if re.search(r"\blimit_(?:req|conn)(?:_status|_dry_run)?\s+", clean):
            existing_limits.append(name)
        for begin, end, block in server_blocks(body):
            names = re.search(r"\bserver_name\s+([^;]+);", block)
            if not names or "magicscore.pro" not in names[1].split():
                continue
            if not re.search(r"\bproxy_pass\s+http://127\.0\.0\.1:8001(?:/)?\s*;", block):
                continue
            if not re.search(r"\blocation\s+/\s*\{", block):
                raise ValueError("Magicscore proxy layout is not the expected location /")
            matches.append((Path(name), begin, end))
    if len(matches) != 1:
        raise ValueError(f"Expected one Magicscore Gunicorn proxy server, found {len(matches)}")
    path, begin, end = matches[0]
    if existing_limits:
        raise ValueError("Existing request/connection rules need manual inheritance review: "
                         + ", ".join(sorted(set(existing_limits))))
    return path, begin, end


def atomic_write(path, data, source=None):
    """Write beside destination, preserve mode/ownership when replacing a file."""
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if source is not None:
            stat = source.stat()
            os.chown(tmp, stat.st_uid, stat.st_gid)
            os.chmod(tmp, stat.st_mode & 0o777)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install(apply):
    dump = run("nginx", "-T")
    # Idempotency; never overwrite an existing operator-edited installation.
    if HTTP_CONFIG.exists() or SERVER_CONFIG.exists():
        if (HTTP_CONFIG.is_file() and SERVER_CONFIG.is_file()
                and HTTP_CONFIG.read_bytes() == (ROOT / "nginx/magicscore-heavy-guard.conf").read_bytes()
                and SERVER_CONFIG.read_bytes() == (ROOT / "nginx/magicscore-heavy-server.inc").read_bytes()
                and str(SERVER_CONFIG) in dump and str(HTTP_CONFIG) in dump):
            print("GUARD=ALREADY_INSTALLED")
            return
        raise ValueError("Existing guard files differ or are incomplete; inspect before changing them")
    path, _, _ = find_target(dump)
    path = path.resolve()
    original = path.read_bytes()
    body = original.decode("utf-8")
    # Resolve offsets from the actual file, not from nginx -T's formatting.
    blocks = []
    for begin, end, block in server_blocks(body):
        names = re.search(r"\bserver_name\s+([^;]+);", block)
        if (names and "magicscore.pro" in names[1].split()
                and re.search(r"\bproxy_pass\s+http://127\.0\.0\.1:8001(?:/)?\s*;", block)):
            blocks.append(begin)
    if len(blocks) != 1:
        raise ValueError("Active source file changed or proxy configuration is ambiguous")
    pos = blocks[0] + 1
    planned = (body[:pos] + INCLUDE + body[pos:]).encode("utf-8")
    print(f"GUARD=PLAN SITE={path} RATE=2r/s BURST=4 INFLIGHT=2 STATUS=429")
    if not apply:
        print("No files changed. Re-run with --apply after reviewing the plan.")
        return
    if os.geteuid() != 0:
        raise ValueError("--apply requires root")
    backup = Path("/opt/magicscore/backups") / (
        "nginx-guard-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    )
    backup.mkdir(parents=True, mode=0o700)
    shutil.copy2(path, backup / "site.conf")
    (backup / "site-path.txt").write_text(str(path) + "\n")
    if path.read_bytes() != original:
        raise ValueError("Configuration changed after preflight; retry")
    try:
        atomic_write(HTTP_CONFIG, (ROOT / "nginx/magicscore-heavy-guard.conf").read_bytes())
        atomic_write(SERVER_CONFIG, (ROOT / "nginx/magicscore-heavy-server.inc").read_bytes())
        atomic_write(path, planned, source=path)
        print(run("nginx", "-t"))
        run("systemctl", "reload", "nginx")
    except (OSError, subprocess.CalledProcessError):
        atomic_write(path, original, source=path)
        SERVER_CONFIG.unlink(missing_ok=True)
        HTTP_CONFIG.unlink(missing_ok=True)
        print(run("nginx", "-t"))
        run("systemctl", "reload", "nginx")
        raise
    print(f"GUARD=APPLIED BACKUP={backup}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Backup, test and reload Nginx")
    args = parser.parse_args()
    try:
        install(args.apply)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"GUARD=FAILED {getattr(exc, 'output', None) or exc}\n")


if __name__ == "__main__":
    main()
