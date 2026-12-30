"""Capture a local paper workspace, then verify it in isolated disposable containers.

No service stop or in-place restore. Retain both artifacts under .dev/backups.
Only a successfully restored pair may update the workspace verification receipt.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import re
import shutil
import sys
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
VOLUME = "/var/lib/afq"
DB_IMAGE = "postgres:16-bookworm"
INVENTORY = """
from pathlib import Path
import hashlib,json,sys
def inventory(root):
    files={}
    for p in root.rglob('*'):
        key=p.relative_to(root).as_posix()
        if key in ('worker.json','backup-status.json'):
            continue
        if (p.name.lower() in ('.env','credentials','credentials.json','secrets.json','.netrc')
                or p.suffix.lower() in ('.pem','.key','.pfx','.p12','.token')):
            raise ValueError('Sensitive file is not eligible for backup')
        if key.startswith('inbox/'):
            # Unverified incoming files are not part of the admitted research archive.
            continue
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            raise ValueError('Unexpected research file type')
        if p.is_file():
            with p.open('rb') as f:
                files[key]=hashlib.file_digest(f,'sha256').hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
"""
PACK = """
import tarfile,sys
from pathlib import Path
root=Path('/var/lib/afq')
# The root mtime changes on every atomic heartbeat rename. Archive its children
# individually. The before/after and restore hashes still cover all durable files.
with tarfile.open(fileobj=sys.stdout.buffer,mode='w|') as f:
    for p in root.rglob('*'):
        key=p.relative_to(root).as_posix()
        if key not in ('worker.json','backup-status.json') and not key.startswith('inbox/'):
            if p.is_symlink() or not (p.is_dir() or p.is_file()):
                raise ValueError('Unexpected research file type')
            f.add(p,arcname=key,recursive=False)
"""
CHECK = INVENTORY + """
import tarfile
from afq import data, evidence
args=json.load(sys.stdin)
root=Path('/restore')
with tarfile.open('/backup/research.tar') as archive:
    archive.extractall(root,filter='data')
if inventory(root)!=args['tree']:
    raise ValueError('Restored research files differ from the source')
snapshots=0
for path in (root/'snapshots').glob('*/manifest.json'):
    data.reopen(root,path.parent.name)
    snapshots+=1
for rid,seal in args['seals']:
    report=evidence.verify(root,rid,seal)
    if report['run_id']!=rid:
        raise ValueError('Restored experiment ID mismatch')
print(json.dumps(dict(snapshots=snapshots,runs=len(args['seals']))))
"""
REGISTER = """
from afq import data,jobs
import json,sys
receipt=json.load(sys.stdin)
path=jobs.ROOT/'backup-status.json'
if receipt.get('failure') and path.exists():
    receipt={**data.load(path),**receipt}
data.save(path, receipt)
with jobs.connect() as db:
    jobs.audit(db,receipt.get('backup_id','paper'),'backup-failed' if receipt.get('failure') else 'backup-verified',
               receipt.get('failure') or receipt['verified_at'])
"""


def docker(*args, **options):
    options.setdefault("stdout", subprocess.PIPE)
    return subprocess.run(["docker", *args], cwd=ROOT, check=True,
                          timeout=900, **options).stdout


def service(name, *args, **options):
    return docker("compose", "exec", "-T", name, *args, **options)


def research_hash():
    code = INVENTORY + f"print(inventory(Path('{VOLUME}')))"
    return service("api", "python", "-c", code).decode().strip()


def checksum(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def restored_seals(folder):
    # No published ports, network or persistent database mount. Never restore to Compose.
    cid = docker("run", "--pull", "never", "--rm", "-d", "--network", "none",
                 "--tmpfs", "/var/lib/postgresql/data:rw,size=1g", "-e", "POSTGRES_PASSWORD",
                 DB_IMAGE, env=dict(os.environ, POSTGRES_PASSWORD=secrets.token_hex(24))).decode().strip()
    try:
        for _ in range(60):
            # Wait for the final server, not the temporary initdb socket.
            ready = docker("exec", cid, "sh", "-c", "cat /proc/1/comm").strip()
            if ready == b"postgres":
                time.sleep(1)
                docker("exec", cid, "pg_isready", "-U", "postgres")
                break
            time.sleep(1)
        else:
            raise RuntimeError("Isolated PostgreSQL did not start")
        with (folder / "ledger.dump").open("rb") as f:
            docker("exec", "-i", cid, "pg_restore", "-U", "postgres", "-d", "postgres",
                   "--no-owner", "--no-acl", "--single-transaction", stdin=f)
        sql = ("SELECT coalesce(json_agg(json_build_array(j.run_id,s.sha256)), '[]') "
               "FROM jobs j LEFT JOIN run_seals s ON j.run_id=s.run_id WHERE j.state='done'")
        return json.loads(docker("exec", cid, "psql", "-XAt", "-U", "postgres",
                                 "-v", "ON_ERROR_STOP=1", "-c", sql))
    finally:
        docker("stop", cid)


def source():
    cid = docker("compose", "ps", "-q", "api").decode().strip()
    health = json.loads(service("api", "python", "-c",
        "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready',timeout=8).read().decode())"))
    if not health["ready"] or health["environment"] != "paper" or health["live_trading"] is not False:
        raise RuntimeError("Only a healthy paper workspace can be backed up")
    tag = docker("inspect", "-f", "{{.Config.Image}}", cid).decode().strip()
    image_id = docker("image", "inspect", "-f", "{{.Id}}", tag).decode().strip()
    return cid, tag, image_id


def capture(folder, current):
    before = research_hash()
    with (folder / "ledger.dump").open("xb") as f:
        # No service credentials or usable account permissions in a restored database.
        service("db", "pg_dump", "-U", "afq", "-Fc", "--no-owner", "--no-acl",
                "--exclude-table-data=public.ai_services", "--exclude-table-data=public.runtime_trade",
                "afq", stdout=f)
    with (folder / "research.tar").open("xb") as f:
        service("api", "python", "-c", PACK, stdout=f)
    if before != research_hash() or current != source():
        raise RuntimeError("Research content or deployment changed during backup. No receipt issued.")
    hashes = {name: checksum(folder / name) for name in ("ledger.dump", "research.tar")}
    print("Checking isolated database restore", flush=True)
    seals = restored_seals(folder)
    print("Checking restored files and", len(seals), "experiments", flush=True)
    result = json.loads(docker(
        "run", "--pull", "never", "--rm", "-i", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--tmpfs", "/tmp:rw,size=256m",
        "--tmpfs", "/restore:rw,size=2g,mode=1777",
        "--mount", f"type=bind,source={folder},target=/backup,readonly",
        "--entrypoint", "python", current[1], "-c", CHECK,
        input=json.dumps(dict(tree=before, seals=seals)).encode()))
    if current != source() or any(checksum(folder / name) != sha for name, sha in hashes.items()):
        raise RuntimeError("Backup or deployment changed during verification")
    return result, hashes, before


def retain(folder, limit=14):
    """Only remove old, complete, scheduled snapshots created by this script."""
    parent = folder.parent
    if parent.resolve() != ROOT.resolve() / ".dev" / "backups" / "scheduled":
        raise ValueError("Invalid scheduled backup destination")
    managed = []
    for item in parent.iterdir():
        if (not re.fullmatch(r"paper-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}", item.name)
                or not item.is_dir() or item.resolve() != parent.resolve() / item.name):
            continue
        paths = list(item.iterdir())
        if ({p.name for p in paths} != {"ledger.dump", "research.tar", "verification.json"}
                or not all(p.is_file() and not p.is_symlink() for p in paths)):
            continue
        info = json.loads((item/"verification.json").read_text(encoding="utf8"))
        if info.get("scheduled") is True and info.get("backup_id") == item.name:
            managed.append(item)
    for old in sorted(managed,reverse=True)[limit:]:
        if old != folder:
            for name in ("ledger.dump", "research.tar", "verification.json"):
                (old / name).unlink()
            old.rmdir()


def main(scheduled=False):
    current = source()
    if shutil.disk_usage(ROOT).free < 5 * 1024**3:
        raise RuntimeError("Backup disk reserve below 5 GiB")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = ROOT / ".dev" / "backups"
    if scheduled:
        base = base / "scheduled"
    folder = base / ("paper-" + stamp + "-" + uuid4().hex[:8])
    folder.parent.mkdir(parents=True, exist_ok=True)
    print("Backup directory", folder, flush=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".staging-") as stage:
        work = Path(stage) / "artifacts"
        work.mkdir()
        result, hashes, before = capture(work, current)
        work.rename(folder)
    receipt = dict(result, backup_id=folder.name, scheduled=scheduled,
                   verified_at=datetime.now(timezone.utc).isoformat())
    with (folder / "verification.json").open("x", encoding="utf8") as out:
        json.dump(dict(receipt, checksums=hashes, tree=before, image=current[2]), out, indent=2)
    service("api", "python", "-c", REGISTER, input=json.dumps(receipt).encode())
    if scheduled:
        retain(folder)
    print("Verified", receipt)


if __name__ == "__main__":
    try:
        main("--scheduled" in sys.argv)
    except Exception as exc:
        failure = dict(failed_at=datetime.now(timezone.utc).isoformat(), failure=type(exc).__name__)
        try:
            service("api", "python", "-c", REGISTER, input=json.dumps(failure).encode())
        except (OSError, subprocess.SubprocessError):
            pass
        raise
