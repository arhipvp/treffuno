"""Full S01 to S07-T03 verification. Isolated synthetic data and loopback services."""
import argparse
import os
import re
import subprocess
import sys
import urllib.request

from dev import ROOT, compose, up


def run(*args, cwd=ROOT, env=None):
    print("+", " ".join(str(v) for v in args), flush=True)
    subprocess.run([str(v) for v in args], cwd=cwd, env=env, check=True)


def backend(*args):
    compose(True, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync", *args)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--skip-browser", action="store_true")
    args = parser.parse_args()
    os.environ["ANALYTICS_ENABLED"] = "1"
    os.environ["ANALYTICS_ENDPOINT"] = ""
    os.environ["ANALYTICS_INGEST_KEY"] = ""
    run(sys.executable, ROOT / "ops/safeguards.py")
    if not args.skip_build:
        compose(True, "build", "backend")
        compose(True, "build", "frontend")
        run("docker", "build", "--target", "development", "-f", "frontend/Dockerfile",
            "-t", "treffuno-frontend:development", ".")
        run("docker", "build", "--target", "runtime", "-f", "backend/Dockerfile",
            "-t", "treffuno-backend:runtime", ".")
    compose(True, "up", "-d", "--wait", "db", "valkey", "mailpit")
    backend("ruff", "check", ".")
    backend("ruff", "format", "--check", ".")
    backend("python", "manage.py", "check")
    backend("python", "manage.py", "makemigrations", "--check", "--dry-run")
    backend("pytest", "-q")
    # Canonical contract describes the development cookie name. The test app has
    # an intentionally different cookie prefix to isolate browsers on localhost.
    compose(True, "run", "--rm", "--no-deps", "-e", "APP_ENV=development",
            "-v", f"{ROOT / 'docs/api'}:/contract:ro",
            "backend", "sh", "-c",
            "uv run --no-sync python manage.py spectacular --file /tmp/openapi.yaml --validate "
            "--fail-on-warn && cmp /tmp/openapi.yaml /contract/openapi.yaml")
    run("docker", "run", "--rm", "-v", f"{ROOT / 'docs/api'}:/contract:ro",
        "treffuno-frontend:development", "sh", "-c",
        "npm run lint && npm run typecheck && npm run test:unit && "
        "./node_modules/.bin/openapi-typescript /contract/openapi.yaml -o /tmp/api-schema.d.ts && "
        "cmp /tmp/api-schema.d.ts src/lib/api-schema.d.ts")
    run("docker", "run", "--rm", "--network", "none", "treffuno-backend:runtime", "python", "-c",
        "import os,importlib.util; assert not importlib.util.find_spec('pytest'); "
        "assert not os.path.exists('/app/tests'); "
        "assert importlib.util.find_spec('preparation'); "
        "assert importlib.util.find_spec('discussions'); assert importlib.util.find_spec('realtime'); "
        "assert importlib.util.find_spec('finances'); assert importlib.util.find_spec('materials'); assert importlib.util.find_spec('notifications'); assert importlib.util.find_spec('data_rights'); "
        "assert not any(n in {'.env','.local','AGENTS.md'} "
        "for _,ds,fs in os.walk('/app') for n in ds+fs)")
    run("docker", "run", "--rm", "--network", "none", "treffuno-frontend:local", "node", "-e",
        "const fs=require('fs'); for(const n of ['.local','.env','AGENTS.md','src','tests','e2e']) "
        "if(fs.existsSync('/app/'+n))process.exit(1)")
    run("docker", "run", "--rm", "--network", "none",
        "-v", f"{ROOT / 'ops/smoke_public.mjs'}:/smoke.mjs:ro",
        "treffuno-frontend:local", "node", "/smoke.mjs")
    up(True, build=False)
    backend("python", "manage.py", "smoke_services")
    backend("python", "manage.py", "smoke_events")
    backend("python", "manage.py", "smoke_preparation")
    backend("python", "manage.py", "smoke_realtime")
    compose(True, "stop", "realtime")
    try:
        backend("python", "manage.py", "smoke_realtime", "--prepare-restart")
    finally:
        compose(True, "start", "realtime")
    backend("python", "manage.py", "smoke_realtime", "--check-restart")
    backend("python", "manage.py", "smoke_media")
    compose(True, "stop", "media")
    try:
        backend("python", "manage.py", "smoke_media", "--prepare-restart")
    finally:
        compose(True, "start", "media")
    backend("python", "manage.py", "smoke_media", "--check-restart")
    if not args.skip_browser:
        npm = "npm.cmd" if os.name == "nt" else "npm"
        run(npm, "ci", "--no-audit", "--no-fund", cwd=ROOT / "frontend")
        run(npm, "run", "test:e2e", cwd=ROOT / "frontend",
            env={**os.environ, "BASE_URL": "http://localhost:18090"})
        logs = compose(True, "logs", "--no-color", "backend", "frontend", "worker", "scheduler", "realtime", "media", "notifications", "data_rights", "measurement", capture=True).stdout
        assert not re.search(
            r"#token=|River!Forest|New!Copper|[\w.+-]+@example\.invalid|S04 private body|Task comment|"
            r"Retained edit|Polling fallback text|Synthetic finance comment|Retained cost input|Concurrent cost edit|"
            r"Synthetic meeting notes|meeting-notes\.txt|garden\.heic",
            logs,
        ), "Private data in service logs"
    # Recreate the application and database container; named volumes must survive.
    with urllib.request.urlopen("http://localhost:18090/health/ready/", timeout=10) as response:
        assert response.status == 200
    compose(True, "down")
    up(True, build=False)
    with urllib.request.urlopen("http://localhost:18090/health/ready/", timeout=10) as response:
        assert response.status == 200
    # E2E has persisted a synthetic marker in the account table.
    if not args.skip_browser:
        backend("python", "manage.py", "shell", "-c",
                "from accounts.models import Account; "
                "assert Account.objects.filter(display_name='S01 persistence marker').exists()")
        backend("python", "manage.py", "shell", "-c",
                "from events.models import Event; "
                "assert Event.objects.filter(title__startswith='S02 ').exists()")
        backend("python", "manage.py", "shell", "-c",
                "from preparation.models import Task, BringClaim; "
                "assert Task.objects.filter(event__title__startswith='S03 ').exists(); "
                "assert BringClaim.objects.filter(item__event__title__startswith='S03 ',state='fulfilled').exists()")
        backend("python", "manage.py", "shell", "-c",
                "from discussions.models import Message, Comment; "
                "assert Message.objects.filter(channel__event__title__startswith='S04 ',deleted=False).exists(); "
                "assert Comment.objects.filter(event__title__startswith='S04 ',deleted=False).exists()")
        backend("python", "manage.py", "shell", "-c",
                "from finances.models import CostItem, Transfer; "
                "assert CostItem.objects.filter(event__title__startswith='S05 ',state='paid').exists(); "
                "assert Transfer.objects.filter(event__title__startswith='S05 ',state='confirmed').exists()")
        backend("python", "manage.py", "shell", "-c",
                "from notifications.models import Delivery; "
                "assert Delivery.objects.filter(kind='calendar_publish',state='sent').exists(); "
                "assert Delivery.objects.filter(kind='calendar_cancel',state='sent').exists()")
        backend("python", "manage.py", "smoke_media", "--persistence")
        run(sys.executable, ROOT / "ops/restore_media_test.py")
    print("S01 to S07-T03 checks passed. Test environment remains on loopback port 18090.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
