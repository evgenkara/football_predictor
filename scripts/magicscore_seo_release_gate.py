#!/usr/bin/env python3
"""Full product gate in a clean WORKSTATION worktree, never the live VPS.

Loads the existing local .env without copying or printing its contents.
Django uses a unique isolated disposable test database.
"""
import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True, type=Path)
    args = parser.parse_args()
    if Path.cwd().resolve() == Path("/data/projects/football_predictor").resolve():
        parser.error("run from the clean release worktree, not the collector checkout")
    if str(Path.cwd().resolve()).startswith("/opt/magicscore/"):
        parser.error("run on the workstation, not the production VPS")
    if not args.env_file.is_file():
        parser.error("local .env was not found")
    if subprocess.check_output(["git", "status", "--porcelain"], text=True).strip():
        parser.error("release worktree must be clean")
    from dotenv import load_dotenv
    load_dotenv(args.env_file, override=True)
    sys.path.insert(0, str(Path.cwd()))
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

    from django.conf import settings
    from django.core.management import call_command
    import django
    # Django creates, uses and drops this unique test DB, not the live DB.
    settings.DATABASES["default"]["TEST"] = {"NAME": f"test_magicscore_seo_{uuid.uuid4().hex[:12]}"}
    django.setup()
    call_command("check")
    call_command("test", "web", "api", interactive=False, verbosity=1)
    subprocess.run([sys.executable, "-m", "unittest", "deploy.test_nginx_guard"], check=True)
    for js in sorted(Path("web/static/web").glob("*.js")):
        subprocess.run(["node", "--check", str(js)], check=True)
    tests = sorted(str(path) for path in Path("web/js_tests").glob("*.test.js"))
    if tests:
        subprocess.run(["node", "--test", *tests], check=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    print(f"SEO_RELEASE_GATE=OK SHA={sha}")


if __name__ == "__main__":
    main()
