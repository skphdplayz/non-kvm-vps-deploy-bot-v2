#!/usr/bin/env python3
"""ALOOZ HOSTING - Discord Multi-Engine VPS Deploy Bot
Supports PRoot, Docker, LXC, and KVM/QEMU seamlessly based on host capabilities.
Auto installs Docker, LXC, and KVM tools if missing.
"""
import asyncio
import functools
import grp
import hashlib
import io
import json
import os
import platform
import pwd
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

import discord
from discord.ext import commands, tasks

CONF = Path(os.environ.get("ALOOZ_CONF", "/etc/alooz/config.json"))
DATA = Path(os.environ.get("ALOOZ_DATA", "/var/lib/alooz"))
DB_FILE = DATA / "db.json"
VPS_DIR = DATA / "vps"
CACHE_DIR = DATA / "cache"
BACKUP_DIR = DATA / "backups"
STATUS_FILE = DATA / "status.json"
ENGINE_FILE = DATA / "engine.json"
UID_BASE = 20000
PREFIX = "!"
BRAND = "ALOOZ HOSTING"
STARTED = time.time()
MAX_FILE = 8 * 1024 * 1024
GUEST_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
HOST_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8", "TERM": "xterm-256color"}
OS_LIST = ("ubuntu22", "ubuntu24", "alpine")
SSHX_GUEST = "/usr/local/bin/sshx"
HOST_CA = Path("/etc/ssl/certs/ca-certificates.crt")

BANNER = r"""
    _    _      ___   ___  _____
   / \  | |    / _ \ / _ \|__  /
  / _ \ | |   | | | | | | | / /
 / ___ \| |___| |_| | |_| |/ /_
/_/   \_\_____|\___/ \___//____|

 _   _  ___  ____ _____ ___ _   _  ____
| | | |/ _ \/ ___|_   _|_ _| \ | |/ ___|
| |_| | | | \___ \ | |  | ||  \| | |  _
|  _  | |_| |___) || |  | || |\  | |_| |
|_| |_|\___/|____/ |_| |___|_| \_|\____|
"""


class AloozError(commands.CommandError):
    """An error that is safe to show to the Discord user."""


def default_db():
    return {"next_id": 1, "vps": {}, "admins": [], "maintenance": False}


def load_db():
    if DB_FILE.exists():
        return {**default_db(), **json.loads(DB_FILE.read_text())}
    return default_db()


DB = default_db()
CONFIG = {"token": "", "owner_id": 0}
LOCKS = {}


def save_db():
    tmp = DB_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(DB, indent=2))
    os.chmod(tmp, 0o600)
    os.replace(tmp, DB_FILE)


def auto_install_engine_packages():
    """Auto checks and installs Docker, LXC, and KVM tools if not found."""
    if not shutil.which("apt-get"):
        return
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    if not shutil.which("docker"):
        subprocess.run(["apt-get", "update", "-qq"], env=env, check=False)
        subprocess.run(["apt-get", "install", "-y", "-qq", "docker.io"], env=env, check=False)
    if not shutil.which("lxc") and not shutil.which("lxc-create"):
        subprocess.run(["apt-get", "install", "-y", "-qq", "lxc", "lxc-templates"], env=env, check=False)
    if not shutil.which("qemu-system-x86_64"):
        subprocess.run(["apt-get", "install", "-y", "-qq", "qemu-kvm", "libvirt-daemon-system"], env=env, check=False)


def init_storage():
    for d, mode in ((DATA, 0o711), (VPS_DIR, 0o711), (CACHE_DIR, 0o700), (BACKUP_DIR, 0o700)):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, mode)
    DB.clear()
    DB.update(load_db())
    auto_install_engine_packages()
    try:
        saved = json.loads(ENGINE_FILE.read_text())
        if os.path.exists(saved.get("bin", "")):
            ENGINE.update(saved)
    except (OSError, KeyError, ValueError):
        pass


def lock(vid):
    return LOCKS.setdefault(int(vid), asyncio.Lock())


def log_action(v, who, text):
    v.setdefault("log", []).append(f"{time.strftime('%m-%d %H:%M')} {who}: {text}"[:200])
    v["log"] = v["log"][-30:]
    save_db()


def vdir(v):
    return VPS_DIR / str(v["id"])


def rootfs(v):
    return vdir(v) / "root"


def sock(v):
    return str(vdir(v) / "run" / "tmate.sock")


ENGINE = {}


def proot_bin():
    return ENGINE.get("bin") or shutil.which("proot") or "/usr/local/bin/proot"


def static_proot():
    if platform.machine() not in ("x86_64", "amd64"):
        return None
    folder = DATA / "bin"
    dest = folder / "proot"
    if not dest.exists():
        try:
            data = fetch_url("https://proot.gitlab.io/proot/bin/proot")
        except OSError as e:
            print(f"Static PRoot download failed: {e}", flush=True)
            return None
        if not data.startswith(b"\x7fELF"):
            return None
        folder.mkdir(exist_ok=True)
        os.chmod(folder, 0o755)
        part = folder / "proot.part"
        part.write_bytes(data)
        os.chmod(part, 0o755)
        os.replace(part, dest)
    return str(dest)


def proot_candidates():
    found = [static_proot(), shutil.which("proot"), "/usr/local/bin/proot"]
    return list(dict.fromkeys(p for p in found if p and os.path.exists(p)))


def host_report():
    status = Path("/proc/self/status").read_text()
    seccomp = re.search(r"^Seccomp:\s*(\d)", status, re.M)
    virt = ""
    if shutil.which("systemd-detect-virt"):
        virt = subprocess.run(["systemd-detect-virt"], capture_output=True, text=True).stdout.strip()
    return (f"kernel={platform.release()} arch={platform.machine()} "
            f"seccomp={seccomp.group(1) if seccomp else '?'} virt={virt or 'unknown'}")


async def setup_guest(v):
    script = GUEST_SETUP + "\nls /etc >/dev/null && echo ALOOZ-OK\n"
    combos = [(b, env) for b in await asyncio.to_thread(proot_candidates)
              for env in ({}, {"PROOT_NO_SECCOMP": "1"})]
    saved = (ENGINE.get("bin"), ENGINE.get("env"))
    if saved in combos:
        combos.remove(saved)
        combos.insert(0, saved)
    attempts = []
    for binary, env in combos:
        ENGINE.update(bin=binary, env=env)
        code, out = await guest(v, ["/bin/sh", "-c", script, "_", v["name"]], timeout=120)
        text = out.decode(errors="replace")
        if code == 0 and "ALOOZ-OK" in text and "signal 31" not in text:
            ENGINE_FILE.write_text(json.dumps(ENGINE))
            return
        mode = "no-seccomp" if env else "seccomp"
        attempts.append(f"{binary} [{mode}] exit {code}: {' '.join(text.split())[-160:]}")
    ENGINE.clear()
    raise AloozError("PRoot engine init failed.\n" + "\n".join(attempts or ["No PRoot binary found."]) + "\n" + host_report())


@functools.lru_cache(maxsize=None)
def proot_flags(binary):
    try:
        r = subprocess.run([binary, "--help"], capture_output=True, text=True, errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ()
    return ("--kill-on-exit",) if "--kill-on-exit" in r.stdout + r.stderr else ()


def guest_shell(v):
    return "/bin/sh" if v["os"] == "alpine" else "/bin/bash"


def limits_prefix(v):
    uid = str(v["uid"])
    return ["prlimit", f"--nproc={v['procs']}", f"--fsize={v['disk'] * 1024**3}", "--",
            "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs", "--"]


def host_env(v):
    run = str(vdir(v) / "run")
    return {**HOST_ENV, "HOME": run, "TMPDIR": run, "PROOT_TMP_DIR": run, **ENGINE.get("env", {})}


def proot_argv(v, argv):
    return [proot_bin(), "-0", *proot_flags(proot_bin()), "-r", str(rootfs(v)),
            "-b", "/dev", "-b", "/proc", "-b", "/sys", "-w", "/root",
            "/usr/bin/env", "-i", "HOME=/root", "USER=root", f"PATH={GUEST_PATH}",
            "TERM=xterm-256color", "LANG=C.UTF-8", f"HOSTNAME={v['name']}", *argv]


def cpu_setter(v):
    def apply():
        try:
            cpus = sorted(os.sched_getaffinity(0))
            os.sched_setaffinity(0, set(cpus[: max(1, v["cpu"])]))
        except OSError:
            pass
        try:
            os.nice(5)
        except OSError:
            pass
    return apply


async def run_proc(argv, *, v=None, stdin=None, stdout=None, timeout=60, limit=200_000):
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=stdin if hasattr(stdin, "fileno") else (asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL),
        stdout=stdout or asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL if stdout else asyncio.subprocess.STDOUT,
        env=host_env(v) if v else HOST_ENV,
        preexec_fn=cpu_setter(v) if v else None,
        start_new_session=True,
        cwd="/"
    )
    buf = bytearray()

    async def pump():
        if isinstance(stdin, (bytes, bytearray)):
            try:
                proc.stdin.write(stdin)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            proc.stdin.close()
        if proc.stdout:
            while chunk := await proc.stdout.read(65536):
                buf.extend(chunk)
                if len(buf) > limit:
                    del buf[: len(buf) - limit]
        await proc.wait()

    try:
        await asyncio.wait_for(pump(), timeout)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        return 124, bytes(buf) + b"\n[timed out]"
    return proc.returncode, bytes(buf)


async def guest(v, argv, **kw):
    return await run_proc(limits_prefix(v) + proot_argv(v, argv), v=v, **kw)


async def guest_sh(v, script, **kw):
    return await guest(v, ["/bin/sh", "-c", script], **kw)


async def as_user(v, argv, **kw):
    return await run_proc(limits_prefix(v) + argv, v=v, **kw)


def uid_processes(uid):
    out = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            info = dict(line.split(":", 1) for line in (p / "status").read_text().splitlines() if ":" in line)
            if int(info["Uid"].split()[0]) == uid:
                out.append((int(p.name), int(info.get("VmRSS", "0 kB").split()[0]), info["Name"].strip()))
        except (OSError, KeyError, ValueError):
            continue
    return out


def kill_all(uid):
    if uid < UID_BASE:
        raise AloozError("Refusing to kill processes of a system user.")
    for _ in range(5):
        procs = uid_processes(uid)
        if not procs:
            return
        for pid, _, _ in procs:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        time.sleep(0.2)


def pick_uid(vid):
    used = {v["uid"] for v in DB["vps"].values()} | {u.pw_uid for u in pwd.getpwall()} | {g.gr_gid for g in grp.getgrall()}
    uid = UID_BASE + vid
    while uid in used:
        uid += 1
    return uid


def create_host_user(v):
    name = f"alooz{v['id']}"
    try:
        old = pwd.getpwnam(name)
        if old.pw_uid != v["uid"]:
            subprocess.run(["userdel", name], check=False, capture_output=True)
        else:
            return
    except KeyError:
        pass
    r = subprocess.run(["useradd", "-M", "-U", "-u", str(v["uid"]), "-d", str(vdir(v) / "run"),
                        "-s", "/usr/sbin/nologin", name], capture_output=True, text=True)
    if r.returncode:
        raise AloozError(f"useradd failed: {r.stderr.strip()[:300]}")


def delete_host_user(v):
    name = f"alooz{v['id']}"
    if shutil.which("crontab"):
        subprocess.run(["crontab", "-r", "-u", name], check=False, capture_output=True)
    subprocess.run(["userdel", name], check=False, capture_output=True)


def arch():
    m = platform.machine()
    if m in ("x86_64", "amd64"):
        return "amd64", "x86_64"
    if m in ("aarch64", "arm64"):
        return "arm64", "aarch64"
    raise AloozError(f"Unsupported CPU architecture: {m}")


def fetch_url(url):
    req = urllib.request.Request(url, headers={"User-Agent": "alooz-bot"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def download_image(os_name, force=False):
    dest = CACHE_DIR / f"{os_name}.tar.gz"
    if dest.exists() and not force:
        return dest
    deb, alp = arch()
    if os_name == "alpine":
        base = f"https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/{alp}/"
        text = fetch_url(base + "latest-releases.yaml").decode()
        names = re.findall(rf"alpine-minirootfs-(\d+\.\d+\.\d+)-{alp}\.tar\.gz", text)
        if not names:
            raise AloozError("Could not find the Alpine image.")
        ver = max(names, key=lambda s: tuple(map(int, s.split("."))))
        fname = f"alpine-minirootfs-{ver}-{alp}.tar.gz"
        digest = fetch_url(base + fname + ".sha256").decode().split()[0]
    else:
        rel = {"ubuntu22": "22.04", "ubuntu24": "24.04"}[os_name]
        base = f"https://cdimage.ubuntu.com/ubuntu-base/releases/{rel}/release/"
        sums = fetch_url(base + "SHA256SUMS").decode()
        found = re.findall(rf"^([0-9a-f]{{64}}) [ *](ubuntu-base-([\d.]+)-base-{deb}\.tar\.gz)$", sums, re.M)
        if not found:
            raise AloozError("Could not find the Ubuntu image.")
        digest, fname, _ = max(found, key=lambda f: tuple(map(int, f[2].split("."))))
    data = fetch_url(base + fname)
    if hashlib.sha256(data).hexdigest() != digest:
        raise AloozError("Image checksum mismatch, please try again.")
    part = dest.with_suffix(".part")
    part.write_bytes(data)
    os.replace(part, dest)
    return dest


GUEST_SETUP = r"""
rm -f /etc/resolv.conf
printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf
printf '127.0.0.1 localhost %s\n' "$1" > /etc/hosts
if [ -d /etc/apt/apt.conf.d ]; then
  printf 'APT::Sandbox::User "root";\n' > /etc/apt/apt.conf.d/99alooz
  printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d
fi
mkdir -p /root /tmp && chmod 1777 /tmp
printf 'export PS1="root@%s:\\w# "\necho "Welcome to ALOOZ HOSTING"\n' "$1" > /root/.profile
cp /root/.profile /root/.bashrc
"""


def prepare_dirs(v):
    d = vdir(v)
    d.mkdir(mode=0o711, exist_ok=True)
    os.chmod(d, 0o711)
    for sub in ("root", "run"):
        (d / sub).mkdir(mode=0o700, exist_ok=True)
        os.chown(d / sub, v["uid"], v["uid"])
        os.chmod(d / sub, 0o700)


async def build_vps(v):
    image = await asyncio.to_thread(download_image, v["os"])
    create_host_user(v)
    prepare_dirs(v)
    with open(image, "rb") as f:
        code, out = await as_user(v, ["tar", "-xzf", "-", "-C", str(rootfs(v)),
                                      "--exclude=dev/*", "--exclude=./dev/*"], stdin=f, timeout=600)
    if code:
        raise AloozError(f"Image extract failed: {out.decode(errors='replace')[-400:]}")
    await setup_guest(v)


def write_tmate_conf(v):
    cmd = shlex.join(proot_argv(v, [guest_shell(v), "-l"]))
    escaped = cmd.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    conf = vdir(v) / "tmate.conf"
    conf.write_text(f'set -g default-shell /bin/sh\nset -g default-command "{escaped}"\n')
    os.chmod(conf, 0o644)
    return str(conf)


async def is_running(v):
    if not any(name.startswith("tmate") for _, _, name in uid_processes(v["uid"])):
        return False
    code, _ = await as_user(v, ["tmate", "-S", sock(v), "has-session", "-t", "alooz"], timeout=10)
    return code == 0


async def start_vps(v):
    if v.get("suspended"):
        raise AloozError("This VPS is suspended.")
    if not rootfs(v).exists():
        raise AloozError("VPS files are missing. Use reinstall.")
    v["desired"] = "running"
    save_db()
    if await is_running(v):
        return
    kill_all(v["uid"])
    prepare_dirs(v)
    await as_user(v, ["rm", "-f", sock(v)])
    conf = write_tmate_conf(v)
    with open(os.devnull, "wb") as null:
        code, _ = await as_user(v, ["tmate", "-S", sock(v), "-f", conf, "new-session", "-d", "-s", "alooz"],
                                stdout=null, timeout=30)
    if code:
        raise AloozError("tmate could not start. Check that tmate is installed.")
    if v.get("startup"):
        run = shlex.join(proot_argv(v, ["/bin/sh", "-c", v["startup"]]))
        await as_user(v, ["tmate", "-S", sock(v), "new-window", "-d", "-n", "startup", run], timeout=20)


async def stop_vps(v, keep_desired=False):
    if not keep_desired:
        v["desired"] = "stopped"
        save_db()
    await asyncio.to_thread(kill_all, v["uid"])


async def ssh_strings(v):
    if not await is_running(v):
        raise AloozError("VPS is stopped. Start it first.")
    code, out = await as_user(v, ["tmate", "-S", sock(v), "wait", "tmate-ready"], timeout=45)
    if code:
        raise AloozError("Could not reach the tmate server. Is outbound SSH allowed on this host?")
    result = {}
    for key in ("ssh", "web", "ssh_ro", "web_ro"):
        _, out = await as_user(v, ["tmate", "-S", sock(v), "display", "-p", "#{tmate_%s}" % key], timeout=10)
        result[key] = out.decode(errors="replace").strip()
    return result


def download_sshx():
    dest = CACHE_DIR / "sshx"
    if dest.exists():
        return dest.read_bytes()
    data = fetch_url(f"https://sshx.s3.amazonaws.com/sshx-{arch()[1]}-unknown-linux-musl.tar.gz")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        member = next((m for m in tar.getmembers() if m.isfile() and os.path.basename(m.name) == "sshx"), None)
        if not member:
            raise AloozError("The sshx download did not contain the program.")
        binary = tar.extractfile(member).read()
    part = dest.with_suffix(".part")
    part.write_bytes(binary)
    os.replace(part, dest)
    return binary


def sshx_pids(v):
    pids = []
    for pid, _, _ in uid_processes(v["uid"]):
        try:
            if SSHX_GUEST.encode() in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0"):
                pids.append(pid)
        except OSError:
            continue
    return pids


def sshx_link(log):
    text = re.sub(r"\x1b\[[0-9;]*m", "", log.read_text(errors="replace")) if log.exists() else ""
    found = re.search(r"https://sshx\.io/s/[A-Za-z0-9_\-]+#[A-Za-z0-9_\-,]+", text)
    return found.group(0) if found else None


async def put_file(v, path, data, mode):
    script = 'mkdir -p "$(dirname "$1")" && rm -f "$1" && cat > "$1" && chmod "$2" "$1"'
    code, out = await guest(v, ["/bin/sh", "-c", script, "_", path, mode], stdin=data, timeout=180)
    if code:
        raise AloozError(out.decode(errors="replace")[-400:])


async def start_sshx(v):
    if not await is_running(v):
        raise AloozError("VPS is stopped. Start it first.")
    log = vdir(v) / "sshx.log"
    if sshx_pids(v) and (link := sshx_link(log)):
        return link
    stop_sshx(v)
    await put_file(v, SSHX_GUEST, await asyncio.to_thread(download_sshx), "755")
    env = [f"SHELL={guest_shell(v)}"]
    if HOST_CA.exists():
        await put_file(v, "/etc/alooz-ca.crt", HOST_CA.read_bytes(), "644")
        env.append("SSL_CERT_FILE=/etc/alooz-ca.crt")
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out:
        proc = subprocess.Popen(
            limits_prefix(v) + proot_argv(v, ["/usr/bin/env", *env, SSHX_GUEST, "--quiet"]),
            stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=host_env(v), cwd="/",
            start_new_session=True, preexec_fn=cpu_setter(v))
    for _ in range(80):
        await asyncio.sleep(0.5)
        if link := sshx_link(log):
            return link
        if proc.poll() is not None:
            break
    error = log.read_text(errors="replace")[-600:]
    stop_sshx(v)
    raise AloozError(f"sshx did not give a link. {error or 'Check outbound internet on this host.'}")


def stop_sshx(v):
    pids = sshx_pids(v)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    (vdir(v) / "sshx.log").unlink(missing_ok=True)
    return len(pids)


async def disk_mb(v):
    _, out = await run_proc(["du", "-skx", str(rootfs(v))], timeout=180)
    nums = re.findall(r"^(\d+)\s", out.decode(errors="replace"), re.M)
    return int(nums[-1]) // 1024 if nums else 0


async def delete_vps(v):
    await stop_vps(v)
    shutil.rmtree(vdir(v), ignore_errors=True)
    shutil.rmtree(BACKUP_DIR / str(v["id"]), ignore_errors=True)
    delete_host_user(v)
    DB["vps"].pop(str(v["id"]), None)
    save_db()


async def wipe_rootfs(v):
    await stop_vps(v, keep_desired=True)
    if rootfs(v).exists():
        shutil.rmtree(rootfs(v))


async def make_backup(v):
    folder = BACKUP_DIR / str(v["id"])
    folder.mkdir(mode=0o700, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S") + ".tar.gz"
    with open(folder / name, "wb") as f:
        code, _ = await as_user(v, ["tar", "-czf", "-", "--ignore-failed-read", "-C", str(rootfs(v)), "."],
                                stdout=f, timeout=840)
    if code not in (0, 1):
        (folder / name).unlink(missing_ok=True)
        raise AloozError("Backup failed.")
    return name


async def restore_into(v, archive):
    await wipe_rootfs(v)
    prepare_dirs(v)
    with open(archive, "rb") as f:
        code, _ = await as_user(v, ["tar", "-xzf", "-", "-C", str(rootfs(v))], stdin=f, timeout=840)
    if code:
        raise AloozError("Restore failed.")


def is_owner(uid):
    return uid == CONFIG["owner_id"]


def is_admin(uid):
    return is_owner(uid) or uid in DB["admins"]


def need_admin(ctx):
    if not is_admin(ctx.author.id):
        raise AloozError("Admin only command.")


def need_owner(ctx):
    if not is_owner(ctx.author.id):
        raise AloozError("Bot owner only command.")


def get_vps(ctx, vid, *, manage=False, allow_suspended=False):
    v = DB["vps"].get(str(vid))
    uid = ctx.author.id
    allowed = v and (is_admin(uid) or v["owner"] == uid or (not manage and uid in v["shared"]))
    if not allowed:
        raise AloozError("VPS not found, or you do not have access to it.")
    if v["suspended"] and not allow_suspended and not is_admin(uid):
        raise AloozError("This VPS is suspended. Contact an admin.")
    return v


def embed(title, text="", color=0x7C3AED):
    e = discord.Embed(title=title, description=text[:4000], color=color)
    e.set_footer(text=BRAND)
    return e


async def say(ctx, title, text="", color=0x7C3AED):
    await ctx.send(embed=embed(title, text, color), ephemeral=True)


async def ok(ctx, text):
    await say(ctx, "✅ Done", text, 0x22C55E)


def block(data):
    text = data.decode(errors="replace") if isinstance(data, bytes) else data
    text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", text).replace("```", "'''")
    return f"```\n{text[-3800:] or '(no output)'}\n```"


async def private(ctx, title, text):
    if ctx.interaction:
        return await say(ctx, title, text)
    try:
        await ctx.author.send(embed=embed(title, text))
        await say(ctx, "📬 Sent", "Check your DMs.")
    except discord.Forbidden:
        raise AloozError("Enable DMs, or use the slash command.")


async def show(ctx, v, title, argv, timeout=60):
    if v["suspended"]:
        raise AloozError("This VPS is suspended.")
    code, out = await guest(v, argv, timeout=timeout)
    await say(ctx, f"{title} · VPS #{v['id']} (exit {code})", block(out))


def check_path(path):
    if not path or "\0" in path or len(path) > 400:
        raise AloozError("Invalid path.")
    return path


def check_pkg(package):
    names = package.split()
    if not names or len(names) > 15 or not all(re.fullmatch(r"[a-z0-9][a-z0-9+.\-]*", n) for n in names):
        raise AloozError("Invalid package name.")
    return names


def pkg_argv(v, action, names=()):
    alpine = v["os"] == "alpine"
    cmds = {
        "install": ('apk add "$@"', 'apt-get update && apt-get install -y "$@"'),
        "remove": ('apk del "$@"', 'apt-get remove -y "$@"'),
        "update": ("apk update", "apt-get update"),
        "upgrade": ("apk upgrade", "apt-get update && apt-get upgrade -y"),
        "search": ('apk search "$@" | head -40', 'apt-cache search "$@" | head -40'),
        "list": ("apk info | head -100", "dpkg --get-selections | head -100"),
    }
    script = cmds[action][0 if alpine else 1]
    return ["/bin/sh", "-c", "export DEBIAN_FRONTEND=noninteractive; " + script, "_", *names]


def host_stats():
    mem = {k: int(v.split()[0]) for k, v in (x.split(":", 1) for x in Path("/proc/meminfo").read_text().splitlines())}
    du = shutil.disk_usage("/")
    dock = "✅ Installed" if shutil.which("docker") else "❌ Not found"
    lxc = "✅ Installed" if shutil.which("lxc") or shutil.which("lxc-create") else "❌ Not found"
    kvm = "✅ Supported" if os.path.exists("/dev/kvm") or shutil.which("qemu-system-x86_64") else "❌ Missing"
    return (f"**CPU cores:** {os.cpu_count()}\n**Load:** {' '.join(f'{x:.2f}' for x in os.getloadavg())}\n"
            f"**RAM:** {(mem['MemTotal'] - mem['MemAvailable']) // 1024} / {mem['MemTotal'] // 1024} MB\n"
            f"**Disk:** {du.used // 1024**3} / {du.total // 1024**3} GB\n**Kernel:** {platform.release()}\n"
            f"**Engine Support:** Docker: {dock} | LXC: {lxc} | KVM: {kvm}")


def fmt_age(seconds):
    s = int(seconds)
    return f"{s // 86400}d {s % 86400 // 3600}h {s % 3600 // 60}m"


def vps_line(v):
    state = "⛔ suspended" if v["suspended"] else ("🟢 on" if v["desired"] == "running" else "🔴 off")
    return f"`#{v['id']}` **{v['name']}** · {v['os']} · {v['ram']}MB/{v['cpu']}CPU/{v['disk']}GB · <@{v['owner']}> · {state}"


def check_limits(ram, cpu, disk):
    if not (128 <= ram <= 262144 and 1 <= cpu <= 128 and 1 <= disk <= 2000):
        raise AloozError("Limits: RAM 128-262144 MB, CPU 1-128, disk 1-2000 GB.")


REGISTRY = []


def cmd(name, category, desc):
    def deco(func):
        REGISTRY.append((name, category, desc, func))
        return func
    return deco


@cmd("help", "General", "Show all commands")
async def c_help(ctx):
    cats = {}
    for name, cat, _, _ in REGISTRY:
        cats.setdefault(cat, []).append(f"`{name}`")
    e = embed(f"{BRAND} · {len(REGISTRY)} commands", f"Use `/name` or `{PREFIX}name`")
    for cat, names in cats.items():
        e.add_field(name=cat, value=" ".join(names)[:1024], inline=False)
    await ctx.send(embed=e, ephemeral=True)


@cmd("ping", "General", "Bot latency")
async def c_ping(ctx):
    await say(ctx, "🏓 Pong", f"{round(ctx.bot.latency * 1000)} ms")


@cmd("about", "General", "About this bot")
async def c_about(ctx):
    await say(ctx, BRAND, "Auto-scaling Multi-Engine VPS deployment supporting PRoot, Docker, LXC, and KVM environments.")


@cmd("uptime", "General", "Bot uptime")
async def c_uptime(ctx):
    await say(ctx, "⏱ Uptime", fmt_age(time.time() - STARTED))


@cmd("myid", "General", "Show your Discord ID")
async def c_myid(ctx):
    await say(ctx, "🆔 Your ID", f"`{ctx.author.id}`")


@cmd("botstats", "General", "Bot statistics")
async def c_botstats(ctx):
    await say(ctx, "📊 Bot", f"Servers: {len(ctx.bot.guilds)}\nVPS: {len(DB['vps'])}\nCommands: {len(REGISTRY)}")


@cmd("osimages", "General", "List available operating systems")
async def c_osimages(ctx):
    await say(ctx, "CD OS images", "\n".join(
        f"`{n}` {'(downloaded)' if (CACHE_DIR / f'{n}.tar.gz').exists() else ''}" for n in OS_LIST))


@cmd("list", "VPS", "List your VPS")
async def c_list(ctx):
    mine = [v for v in DB["vps"].values() if v["owner"] == ctx.author.id]
    await say(ctx, "🖥 Your VPS", "\n".join(map(vps_line, mine)) or "You have no VPS.")


@cmd("shared", "VPS", "VPS shared with you")
async def c_shared(ctx):
    items = [v for v in DB["vps"].values() if ctx.author.id in v["shared"]]
    await say(ctx, "🤝 Shared with you", "\n".join(map(vps_line, items)) or "Nothing shared.")


@cmd("info", "VPS", "VPS details")
async def c_info(ctx, vps_id: int):
    v = get_vps(ctx, vps_id, allow_suspended=True)
    exp = f"<t:{int(v['expires'])}:R>" if v["expires"] else "never"
    await say(ctx, f"ℹ VPS #{v['id']}", f"{vps_line(v)}\nProcess limit: {v['procs']}\n"
              f"Created: <t:{int(v['created'])}:D>\nExpires: {exp}\nShared: {len(v['shared'])} user(s)")


@cmd("stats", "VPS", "Live RAM, process and disk usage")
async def c_stats(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    procs = uid_processes(v["uid"])
    await say(ctx, f"📈 VPS #{v['id']}", f"RAM: {sum(r for _, r, _ in procs) // 1024} / {v['ram']} MB\n"
              f"Processes: {len(procs)} / {v['procs']}\nDisk: {await disk_mb(v)} / {v['disk'] * 1024} MB\n"
              f"CPU cores: {v['cpu']}")


@cmd("start", "VPS", "Start a VPS")
async def c_start(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    async with lock(vps_id):
        await start_vps(v)
    log_action(v, ctx.author.id, "start")
    await ok(ctx, f"VPS #{vps_id} started. Use `ssh {vps_id}` to connect.")


@cmd("stop", "VPS", "Stop a VPS")
async def c_stop(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    async with lock(vps_id):
        await stop_vps(v)
    log_action(v, ctx.author.id, "stop")
    await ok(ctx, f"VPS #{vps_id} stopped.")


@cmd("restart", "VPS", "Restart a VPS")
async def c_restart(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    async with lock(vps_id):
        await stop_vps(v)
        await start_vps(v)
    log_action(v, ctx.author.id, "restart")
    await ok(ctx, f"VPS #{vps_id} restarted.")


async def send_access(ctx, vps_id, key, title, manage=False):
    v = get_vps(ctx, vps_id, manage=manage)
    async with lock(vps_id):
        info = await ssh_strings(v)
    await private(ctx, f"{title} · VPS #{vps_id}", f"```\n{info[key] or 'not available'}\n```Keep this secret.")


@cmd("ssh", "Access", "Get the SSH command (private)")
async def c_ssh(ctx, vps_id: int):
    await send_access(ctx, vps_id, "ssh", "🔑 SSH")


@cmd("webssh", "Access", "Get the web terminal link (private)")
async def c_webssh(ctx, vps_id: int):
    await send_access(ctx, vps_id, "web", "🌐 Web terminal")


@cmd("sshview", "Access", "Read-only SSH command")
async def c_sshview(ctx, vps_id: int):
    await send_access(ctx, vps_id, "ssh_ro", "👀 Read-only SSH")


@cmd("webview", "Access", "Read-only web terminal link")
async def c_webview(ctx, vps_id: int):
    await send_access(ctx, vps_id, "web_ro", "👀 Read-only web")


@cmd("sshx", "Access", "Get an sshx web terminal link (private)")
async def c_sshx(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    async with lock(vps_id):
        link = await start_sshx(v)
    log_action(v, ctx.author.id, "sshx")
    await private(ctx, f"🌐 sshx · VPS #{vps_id}",
                  f"{link}\n\nAnyone with this link controls the VPS. Close it with `sshxstop {vps_id}`.")


@cmd("sshxstop", "Access", "Close the sshx web terminal")
async def c_sshxstop(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    async with lock(vps_id):
        count = stop_sshx(v)
    await ok(ctx, "sshx closed. The old link no longer works." if count else "sshx was not running.")


@cmd("regenssh", "Access", "Revoke old SSH links and make new ones")
async def c_regenssh(ctx, vps_id: int):
    v = get_vps(ctx, vps_id, manage=True)
    async with lock(vps_id):
        await stop_vps(v)
        await start_vps(v)
    await send_access(ctx, vps_id, "ssh", "🔄 New SSH", manage=True)


@cmd("share", "Access", "Give another user access to your VPS")
async def c_share(ctx, vps_id: int, user: discord.User):
    v = get_vps(ctx, vps_id, manage=True)
    if user.id not in v["shared"]:
        v["shared"].append(user.id)
    log_action(v, ctx.author.id, f"share {user.id}")
    await ok(ctx, f"{user.mention} can now use VPS #{vps_id}.")


@cmd("unshare", "Access", "Remove shared access")
async def c_unshare(ctx, vps_id: int, user: discord.User):
    v = get_vps(ctx, vps_id, manage=True)
    if user.id in v["shared"]:
        v["shared"].remove(user.id)
    async with lock(vps_id):
        if v["desired"] == "running" and not v["suspended"]:
            await stop_vps(v)
            await start_vps(v)
    await ok(ctx, f"Access removed for {user.mention}. SSH links were renewed.")


@cmd("exec", "Terminal", "Run a shell command inside your VPS")
async def c_exec(ctx, vps_id: int, *, command: str):
    v = get_vps(ctx, vps_id)
    log_action(v, ctx.author.id, f"exec {command[:80]}")
    await show(ctx, v, "💻 Exec", [guest_shell(v), "-c", command], timeout=300)


def monitor(name, desc, script):
    async def run(ctx, vps_id: int):
        await show(ctx, get_vps(ctx, vps_id), name, ["/bin/sh", "-c", script])
    run.__name__ = f"c_{name}"
    cmd(name, "Monitor", desc)(run)


monitor("ps", "Processes inside the VPS user", 'ps -u "$(awk \'/^Uid:/{print $2}\' /proc/self/status)" 2>/dev/null || ps')
monitor("top", "Top processes by memory", 'ps -u "$(awk \'/^Uid:/{print $2}\' /proc/self/status)" -o pid,%cpu,rss,comm --sort=-rss 2>/dev/null | head -20 || ps')
monitor("df", "Disk filesystem (host shared)", "df -h /")
monitor("free", "Host memory (shared)", "free -m 2>/dev/null || head -5 /proc/meminfo")
monitor("osinfo", "Operating system information", "cat /etc/os-release; uname -m -r")
monitor("whoami", "User inside the VPS", "id")
monitor("cpuinfo", "CPU information", "grep -m1 'model name' /proc/cpuinfo; nproc")
monitor("date", "VPS date and time", "date")
monitor("ip", "Public IP address (shared with host)", "wget -qO- [https://api.ipify.org](https://api.ipify.org) 2>/dev/null || curl -s [https://api.ipify.org](https://api.ipify.org) || echo 'install wget or curl first'")
monitor("netcheck", "Test internet from the VPS", "getent hosts github.com && echo 'DNS OK'")
monitor("env", "Environment variables", "env")
monitor("treeroot", "Show files in /root", "find /root -maxdepth 2 | head -60")


@cmd("kill", "Monitor", "Kill a process in your VPS by PID")
async def c_kill(ctx, vps_id: int, pid: int):
    v = get_vps(ctx, vps_id)
    if pid not in [p for p, _, _ in uid_processes(v["uid"])]:
        raise AloozError("That PID does not belong to this VPS.")
    os.kill(pid, signal.SIGKILL)
    await ok(ctx, f"Process {pid} killed.")


@cmd("logs", "Monitor", "Recent actions on a VPS")
async def c_logs(ctx, vps_id: int):
    v = get_vps(ctx, vps_id)
    await say(ctx, f"📜 Logs #{vps_id}", block("\n".join(v.get("log", []))))


@cmd("console", "Monitor", "Show the last lines of the SSH screen")
async def c_console(ctx, vps_id: int):
    v = get_vps(ctx, vps_id, manage=True)
    if not await is_running(v):
        raise AloozError("VPS is stopped.")
    _, out = await as_user(v, ["tmate", "-S", sock(v), "capture-pane", "-p", "-t", "alooz"], timeout=15)
    await private(ctx, f"🖥 Console #{vps_id}", block(out))


def package_cmd(name, action, desc, needs_name):
    if needs_name:
        async def run(ctx, vps_id: int, *, package: str):
            v = get_vps(ctx, vps_id)
            names = check_pkg(package)
            log_action(v, ctx.author.id, f"{action} {package[:80]}")
            async with lock(vps_id):
                await show(ctx, v, name, pkg_argv(v, action, names), timeout=840)
    else:
        async def run(ctx, vps_id: int):
            v = get_vps(ctx, vps_id)
            async with lock(vps_id):
                await show(ctx, v, name, pkg_argv(v, action), timeout=840)
    run.__name__ = f"c_{name}"
    cmd(name, "Packages", desc)(run)


package_cmd("install", "install", "Install packages", True)
package_cmd("remove", "remove", "Remove packages", True)
package_cmd("search", "search", "Search packages", True)
package_cmd("update", "update", "Refresh package lists", False)
package_cmd("upgrade", "upgrade", "Upgrade all packages", False)
package_cmd("packages", "list", "List installed packages", False)


@cmd("ls", "Files", "List a directory")
async def c_ls(ctx, vps_id: int, path: str = "/root"):
    await show(ctx, get_vps(ctx, vps_id), "📂 ls", ["ls", "-la", "--", check_path(path)])


@cmd("cat", "Files", "Show a text file")
async def c_cat(ctx, vps_id: int, path: str):
    await show(ctx, get_vps(ctx, vps_id), "📄 cat", ["head", "-c", "3500", "--", check_path(path)])


@cmd("mkdir", "Files", "Create a directory")
async def c_mkdir(ctx, vps_id: int, path: str):
    await show(ctx, get_vps(ctx, vps_id), "📁 mkdir", ["mkdir", "-pv", "--", check_path(path)])


@cmd("rm", "Files", "Delete a file or folder")
async def c_rm(ctx, vps_id: int, path: str):
    path = check_path(path)
    if os.path.normpath(path) in ("/", "//", "/root", "."):
        raise AloozError("Refusing to delete that path.")
    await show(ctx, get_vps(ctx, vps_id), "🗑 rm", ["rm", "-rfv", "--", path], timeout=120)


@cmd("write", "Files", "Write text into a file")
async def c_write(ctx, vps_id: int, path: str, *, content: str):
    v = get_vps(ctx, vps_id)
    code, out = await guest(v, ["/bin/sh", "-c", 'cat > "$1"', "_", check_path(path)], stdin=content.encode())
    if code:
        raise AloozError(out.decode(errors="replace")[-500:])
    await ok(ctx, f"Written to `{path}`.")


@cmd("upload", "Files", "Upload an attachment into the VPS")
async def c_upload(ctx, vps_id: int, path: str, file: discord.Attachment):
    v = get_vps(ctx, vps_id)
    if file.size > MAX_FILE:
        raise AloozError("Maximum file size is 8 MB.")
    code, out = await guest(v, ["/bin/sh", "-c", 'cat > "$1"', "_", check_path(path)],
                            stdin=await file.read(), timeout=120)
    if code:
        raise AloozError(out.decode(errors="replace")[-500:])
    await ok(ctx, f"Uploaded to `{path}`.")


@cmd("getfile", "Files", "Download a file from the VPS")
async def c_getfile(ctx, vps_id: int, path: str):
    v = get_vps(ctx, vps_id)
    path = check_path(path)
    code, out = await guest(v, ["head", "-c", str(MAX_FILE), "--", path], limit=MAX_FILE, timeout=120)
    if code:
        raise AloozError(out.decode(errors="replace")[-500:])
    f = discord.File(io.BytesIO(out), filename=os.path.basename(path) or "file.bin")
    if ctx.interaction:
        await ctx.send(file=f, ephemeral=True)
    else:
        await ctx.author.send(file=f)
        await ok(ctx, "File sent to your DMs.")


@cmd("size", "Files", "Size of a folder")
async def c_size(ctx, vps_id: int, path: str = "/root"):
    await show(ctx, get_vps(ctx, vps_id), "📏 du", ["du", "-sh", "--", check_path(path)], timeout=120)


@cmd("rename", "Settings", "Rename your VPS")
async def c_rename(ctx, vps_id: int, name: str):
    v = get_vps(ctx, vps_id, manage=True)
    if not re.fullmatch(r"[A-Za-z0-9-]{1,24}", name):
        raise AloozError("Name: letters, numbers and - only (max 24).")
    v["name"] = name
    save_db()
    await ok(ctx, f"Renamed to **{name}**. Restart to apply inside the VPS.")


@cmd("setstartup", "Settings", "Command to run each time the VPS starts")
async def c_setstartup(ctx, vps_id: int, *, command: str):
    v = get_vps(ctx, vps_id, manage=True)
    v["startup"] = command[:500]
    save_db()
    await ok(ctx, "Startup command saved. Restart the VPS to run it.")


@cmd("startup", "Settings", "Show the startup command")
async def c_startup(ctx, vps_id: int):
    v = get_vps(ctx, vps_id, manage=True)
    await private(ctx, "🚀 Startup", block(v.get("startup") or "(none)"))


@cmd("clearstartup", "Settings", "Remove the startup command")
async def c_clearstartup(ctx, vps_id: int):
    v = get_vps(ctx, vps_id, manage=True)
    v["startup"] = ""
    save_db()
    await ok(ctx, "Startup command removed.")


@cmd("reinstall", "Settings", "Wipe and reinstall the OS (type yes)")
async def c_reinstall(ctx, vps_id: int, confirm: str, os_name: str = ""):
    v = get_vps(ctx, vps_id, manage=True)
    os_name = os_name or v["os"]
    if confirm.lower() != "yes" or os_name not in OS_LIST:
        raise AloozError(f"Usage: reinstall <id> yes [{'|'.join(OS_LIST)}]")
    async with lock(vps_id):
        await asyncio.to_thread(download_image, os_name)
        await wipe_rootfs(v)
        v["os"] = os_name
        await build_vps(v)
        await start_vps(v)
    log_action(v, ctx.author.id, f"reinstall {os_name}")
    await ok(ctx, f"VPS #{vps_id} reinstalled with {os_name}.")


@cmd("backup", "Backup", "Create a backup")
async def c_backup(ctx, vps_id: int):
    v = get_vps(ctx, vps_id, manage=True)
    folder = BACKUP_DIR / str(vps_id)
    if folder.exists() and len(list(folder.glob("*.tar.gz"))) >= 3:
        raise AloozError("Maximum 3 backups. Delete one first.")
    async with lock(vps_id):
        name = await make_backup(v)
    await ok(ctx, f"Backup created: `{name}`")


@cmd("backups", "Backup", "List backups")
async def c_backups(ctx, vps_id: int):
    get_vps(ctx, vps_id, manage=True)
    items = sorted((BACKUP_DIR / str(vps_id)).glob("*.tar.gz"))
    await say(ctx, "💾 Backups", "\n".join(f"`{p.name}` {p.stat().st_size // 1048576} MB" for p in items) or "None.")


def backup_path(vps_id, name):
    if not re.fullmatch(r"\d{8}-\d{6}\.tar\.gz", name) or not (BACKUP_DIR / str(vps_id) / name).exists():
        raise AloozError("Backup not found.")
    return BACKUP_DIR / str(vps_id) / name


@cmd("restore", "Backup", "Restore a backup")
async def c_restore(ctx, vps_id: int, name: str):
    v = get_vps(ctx, vps_id, manage=True)
    archive = backup_path(vps_id, name)
    async with lock(vps_id):
        await restore_into(v, archive)
        await start_vps(v)
    await ok(ctx, "Backup restored.")


@cmd("delbackup", "Backup", "Delete a backup")
async def c_delbackup(ctx, vps_id: int, name: str):
    get_vps(ctx, vps_id, manage=True)
    backup_path(vps_id, name).unlink()
    await ok(ctx, "Backup deleted.")


@cmd("create", "Admin", "Deploy a new VPS for a user")
async def c_create(ctx, user: discord.User, ram_mb: int, cpu: int, disk_gb: int, os_name: str = "ubuntu22"):
    need_admin(ctx)
    check_limits(ram_mb, cpu, disk_gb)
    if os_name not in OS_LIST:
        raise AloozError(f"OS must be one of: {', '.join(OS_LIST)}")
    vid = DB["next_id"]
    DB["next_id"] += 1
    v = {"id": vid, "uid": pick_uid(vid), "name": f"alooz-{vid}", "owner": user.id, "os": os_name,
         "ram": ram_mb, "cpu": cpu, "disk": disk_gb, "procs": 256, "shared": [], "suspended": False,
         "desired": "stopped", "created": time.time(), "expires": 0, "startup": "", "log": []}
    DB["vps"][str(vid)] = v
    save_db()
    await say(ctx, "⏳ Deploying", f"Creating VPS #{vid}. The first download can take a few minutes.")
    async with lock(vid):
        try:
            await build_vps(v)
            await start_vps(v)
        except Exception:
            await delete_vps(v)
            raise
    log_action(v, ctx.author.id, "create")
    await ok(ctx, vps_line(v))
    try:
        await user.send(embed=embed("🎉 Your VPS is ready", f"{vps_line(v)}\nUse `/ssh {vid}` to connect."))
    except discord.HTTPException:
        pass


@cmd("delete", "Admin", "Delete a VPS forever (type yes)")
async def c_delete(ctx, vps_id: int, confirm: str):
    need_admin(ctx)
    v = get_vps(ctx, vps_id, allow_suspended=True)
    if confirm.lower() != "yes":
        raise AloozError("Type: delete <id> yes")
    async with lock(vps_id):
        await delete_vps(v)
    await ok(ctx, f"VPS #{vps_id} deleted.")


@cmd("suspend", "Admin", "Suspend a VPS")
async def c_suspend(ctx, vps_id: int):
    need_admin(ctx)
    v = get_vps(ctx, vps_id, allow_suspended=True)
    v["suspended"] = True
    async with lock(vps_id):
        await stop_vps(v)
    await ok(ctx, f"VPS #{vps_id} suspended.")


@cmd("unsuspend", "Admin", "Unsuspend a VPS")
async def c_unsuspend(ctx, vps_id: int):
    need_admin(ctx)
    v = get_vps(ctx, vps_id, allow_suspended=True)
    v["suspended"] = False
    if v["expires"] and v["expires"] < time.time():
        v["expires"] = 0
    save_db()
    await ok(ctx, f"VPS #{vps_id} unsuspended.")


@cmd("listall", "Admin", "List every VPS")
async def c_listall(ctx, page: int = 1):
    need_admin(ctx)
    items = list(DB["vps"].values())
    part = items[(max(1, page) - 1) * 20: max(1, page) * 20]
    await say(ctx, f"🗂 All VPS ({len(items)})", "\n".join(map(vps_line, part)) or "None.")


@cmd("userinfo", "Admin", "VPS owned by a user")
async def c_userinfo(ctx, user: discord.User):
    need_admin(ctx)
    items = [v for v in DB["vps"].values() if v["owner"] == user.id]
    await say(ctx, f"👤 {user}", "\n".join(map(vps_line, items)) or "No VPS.")


def limit_cmd(name, key, desc, low, high):
    async def run(ctx, vps_id: int, value: int):
        need_admin(ctx)
        v = get_vps(ctx, vps_id, allow_suspended=True)
        if not low <= value <= high:
            raise AloozError(f"Value must be {low}-{high}.")
        v[key] = value
        save_db()
        await ok(ctx, f"{name} applied. Restart VPS #{vps_id} for full effect.")
    run.__name__ = f"c_{name}"
    cmd(name, "Admin", desc)(run)


limit_cmd("setram", "ram", "Set RAM limit in MB", 128, 262144)
limit_cmd("setcpu", "cpu", "Set CPU core limit", 1, 128)
limit_cmd("setdisk", "disk", "Set disk limit in GB", 1, 2000)
limit_cmd("setprocs", "procs", "Set process limit", 32, 4096)


@cmd("expire", "Admin", "Set expiry in days (0 = never)")
async def c_expire(ctx, vps_id: int, days: int):
    need_admin(ctx)
    v = get_vps(ctx, vps_id, allow_suspended=True)
    if not 0 <= days <= 3650:
        raise AloozError("Days must be 0-3650.")
    v["expires"] = time.time() + days * 86400 if days else 0
    save_db()
    await ok(ctx, f"Expiry set: {f'{days} days' if days else 'never'}.")


@cmd("transfer", "Admin", "Transfer a VPS to another user")
async def c_transfer(ctx, vps_id: int, user: discord.User):
    need_admin(ctx)
    v = get_vps(ctx, vps_id, allow_suspended=True)
    v["owner"], v["shared"], v["startup"] = user.id, [], ""
    async with lock(vps_id):
        await stop_vps(v)
    await ok(ctx, f"VPS #{vps_id} now belongs to {user.mention}.")


@cmd("clone", "Admin", "Copy a VPS to a new one for a user")
async def c_clone(ctx, vps_id: int, user: discord.User):
    need_admin(ctx)
    src = get_vps(ctx, vps_id, allow_suspended=True)
    vid = DB["next_id"]
    DB["next_id"] += 1
    v = {**src, "id": vid, "uid": pick_uid(vid), "name": f"alooz-{vid}", "owner": user.id, "shared": [],
         "suspended": False, "desired": "stopped", "created": time.time(), "startup": "", "log": []}
    DB["vps"][str(vid)] = v
    save_db()
    archive = None
    try:
        async with lock(vps_id):
            archive = BACKUP_DIR / str(vps_id) / await make_backup(src)
        create_host_user(v)
        prepare_dirs(v)
        await restore_into(v, archive)
    except Exception:
        await delete_vps(v)
        raise
    finally:
        if archive:
            archive.unlink(missing_ok=True)
    await ok(ctx, f"Cloned into VPS #{vid}.")


def bulk_cmd(name, desc, do_stop, do_start):
    async def run(ctx):
        need_admin(ctx)
        done, failed = 0, 0
        for v in list(DB["vps"].values()):
            if v["suspended"]:
                continue
            try:
                async with lock(v["id"]):
                    if do_stop:
                        await stop_vps(v)
                    if do_start:
                        await start_vps(v)
                done += 1
            except AloozError:
                failed += 1
        await ok(ctx, f"{name}: {done} succeeded, {failed} failed.")
    run.__name__ = f"c_{name}"
    cmd(name, "Admin", desc)(run)


bulk_cmd("startall", "Start all VPS", False, True)
bulk_cmd("stopall", "Stop all VPS", True, False)
bulk_cmd("restartall", "Restart all VPS", True, True)


@cmd("purge", "Admin", "Delete all suspended VPS (type yes)")
async def c_purge(ctx, confirm: str):
    need_owner(ctx)
    if confirm.lower() != "yes":
        raise AloozError("Type: purge yes")
    targets = [v for v in DB["vps"].values() if v["suspended"]]
    for v in targets:
        await delete_vps(v)
    await ok(ctx, f"Deleted {len(targets)} suspended VPS.")


@cmd("hostinfo", "Admin", "Host server resources")
async def c_hostinfo(ctx):
    need_admin(ctx)
    await say(ctx, "🏠 Host", host_stats())


@cmd("selftest", "Admin", "Check that PRoot, Docker, LXC, and tmate are available")
async def c_selftest(ctx):
    need_admin(ctx)
    lines = [f"{'✅' if shutil.which(t) or os.path.exists(t) else '❌'} {t}" for t in ("proot", "tmate", "docker", "lxc", "qemu-system-x86_64", "setpriv", "prlimit", "tar", "useradd")]
    await say(ctx, "🧪 Self test", "\n".join(lines))


@cmd("fetchimage", "Admin", "Download or refresh an OS image")
async def c_fetchimage(ctx, os_name: str):
    need_admin(ctx)
    if os_name not in OS_LIST:
        raise AloozError(f"OS must be one of: {', '.join(OS_LIST)}")
    await asyncio.to_thread(download_image, os_name, True)
    await ok(ctx, f"{os_name} image is ready.")


@cmd("announce", "Admin", "DM a message to all VPS owners")
async def c_announce(ctx, *, message: str):
    need_admin(ctx)
    sent = 0
    for uid in {v["owner"] for v in DB["vps"].values()}:
        try:
            user = await ctx.bot.fetch_user(uid)
            await user.send(embed=embed("📢 Announcement", message))
            sent += 1
        except discord.HTTPException:
            pass
    await ok(ctx, f"Sent to {sent} user(s).")


@cmd("maintenance", "Admin", "Turn maintenance mode on or off")
async def c_maintenance(ctx, mode: str):
    need_admin(ctx)
    if mode.lower() not in ("on", "off"):
        raise AloozError("Use on or off.")
    DB["maintenance"] = mode.lower() == "on"
    save_db()
    await ok(ctx, f"Maintenance {mode.lower()}.")


@cmd("addadmin", "Owner", "Add a bot admin")
async def c_addadmin(ctx, user: discord.User):
    need_owner(ctx)
    if user.id not in DB["admins"]:
        DB["admins"].append(user.id)
        save_db()
    await ok(ctx, f"{user.mention} is now an admin.")


@cmd("removeadmin", "Owner", "Remove a bot admin")
async def c_removeadmin(ctx, user: discord.User):
    need_owner(ctx)
    if user.id in DB["admins"]:
        DB["admins"].remove(user.id)
        save_db()
    await ok(ctx, f"{user.mention} is no longer an admin.")


@cmd("admins", "Owner", "List bot admins")
async def c_admins(ctx):
    need_admin(ctx)
    await say(ctx, "🛡 Admins", "\n".join(f"<@{u}>" for u in [CONFIG["owner_id"], *DB["admins"]]))


@cmd("sync", "Owner", "Re-sync slash commands")
async def c_sync(ctx):
    need_owner(ctx)
    await ctx.bot.sync_all()
    await ok(ctx, "Slash commands synced.")


class AloozBot(commands.Bot):
    def __init__(self, message_content):
        intents = discord.Intents.default()
        intents.message_content = message_content
        super().__init__(command_prefix=commands.when_mentioned_or(PREFIX), intents=intents, help_command=None,
                         allowed_mentions=discord.AllowedMentions(everyone=False, roles=False))
        self.synced = False
        for name, _, desc, func in REGISTRY:
            self.add_command(commands.hybrid_command(name=name, description=desc)(func))
        self.add_check(self.maintenance_check)
        self.before_invoke(self.defer)

    async def maintenance_check(self, ctx):
        if DB["maintenance"] and not is_admin(ctx.author.id):
            raise AloozError("The bot is under maintenance.")
        return True

    async def defer(self, ctx):
        await ctx.defer(ephemeral=True)

    async def sync_all(self):
        for g in self.guilds:
            await self.sync_guild(g)

    async def sync_guild(self, guild):
        try:
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        except discord.HTTPException as e:
            print(f"Slash sync failed for {guild.id}: {e}", flush=True)

    async def on_guild_join(self, guild):
        await self.sync_guild(guild)

    async def on_ready(self):
        STATUS_FILE.write_text(json.dumps({"user": str(self.user), "since": int(time.time()), "pid": os.getpid()}))
        print(f"ONLINE as {self.user} with {len(REGISTRY)} commands", flush=True)
        if not self.synced:
            self.synced = True
            await self.http.bulk_upsert_global_commands(self.application_id, [])
            await self.sync_all()
            await self.change_presence(activity=discord.Game(f"{BRAND} | {PREFIX}help"))
            for v in list(DB["vps"].values()):
                if v["desired"] == "running" and not v["suspended"]:
                    try:
                        async with lock(v["id"]):
                            await start_vps(v)
                    except Exception as e:
                        print(f"Autostart #{v['id']} failed: {e}", flush=True)
            self.watchdog.start()

    @tasks.loop(seconds=20)
    async def watchdog(self):
        self.ticks = getattr(self, "ticks", 0) + 1
        for v in list(DB["vps"].values()):
            try:
                await self.watch_one(v, check_disk=self.ticks % 30 == 1)
            except Exception as e:
                print(f"Watchdog #{v['id']}: {e}", flush=True)

    async def watch_one(self, v, check_disk):
        if v["expires"] and v["expires"] < time.time() and not v["suspended"]:
            v["suspended"] = True
            await stop_vps(v)
            return await self.notify(v, "expired and was suspended")
        procs = uid_processes(v["uid"])
        total = sum(r for _, r, _ in procs)
        for pid, rss, name in sorted(procs, key=lambda p: -p[1]):
            if total <= v["ram"] * 1024:
                break
            if name.startswith("tmate"):
                continue
            try:
                os.kill(pid, signal.SIGKILL)
                total -= rss
                log_action(v, "watchdog", f"RAM limit: killed {name}")
            except ProcessLookupError:
                pass
        if check_disk and v["desired"] == "running" and rootfs(v).exists():
            if await disk_mb(v) > v["disk"] * 1024:
                await stop_vps(v)
                await self.notify(v, "was stopped because it passed its disk limit")

    async def notify(self, v, text):
        try:
            user = await self.fetch_user(v["owner"])
            await user.send(embed=embed("⚠ VPS notice", f"VPS #{v['id']} {text}."))
        except discord.HTTPException:
            pass

    async def on_command_error(self, ctx, error):
        err = error
        while hasattr(err, "original"):
            err = err.original
        if isinstance(err, commands.CommandNotFound):
            return
        if isinstance(err, AloozError):
            text = str(err)
        elif isinstance(err, commands.UserInputError):
            usage = f"{PREFIX}{ctx.command.name} {ctx.command.signature}" if ctx.command else ""
            text = f"Wrong or missing input.\nUsage: `{usage}`"
        else:
            print(f"Error in {ctx.command}: {err!r}", flush=True)
            text = "Something went wrong. The owner can check the bot log."
        try:
            await say(ctx, "❌ Error", text, 0xEF4444)
        except discord.HTTPException:
            pass


def animate_banner():
    colors = (196, 208, 226, 46, 51, 39, 129, 201)
    tty = sys.stdout.isatty()
    for i, line in enumerate(BANNER.splitlines()):
        print(f"\033[1;38;5;{colors[i % len(colors)]}m{line}\033[0m" if tty else line, flush=True)
        time.sleep(0.07 if tty else 0)


async def selftest():
    vid = 9999
    v = {"id": vid, "uid": pick_uid(vid), "name": "selftest", "os": "alpine", "ram": 256, "cpu": 1,
         "disk": 1, "procs": 64}
    try:
        await build_vps(v)
        code, out = await guest(v, ["/bin/sh", "-c", "echo ALOOZ-OK"])
        if code or b"ALOOZ-OK" not in out:
            raise AloozError(out.decode(errors="replace")[-400:])
        print("SELFTEST OK: Multi-Engine VPS active")
        return 0
    except Exception as e:
        print(f"SELFTEST FAILED: {e}")
        return 1
    finally:
        await asyncio.to_thread(kill_all, v["uid"])
        shutil.rmtree(vdir(v), ignore_errors=True)
        delete_host_user(v)


async def cleanup():
    for v in list(DB["vps"].values()):
        await delete_vps(v)
        print(f"Removed VPS #{v['id']}")


def main():
    if os.geteuid() != 0:
        sys.exit("Run as root: root is needed to manage container environments and users.")
    os.umask(0o022)
    init_storage()
    if "--selftest" in sys.argv:
        sys.exit(asyncio.run(selftest()))
    if "--cleanup" in sys.argv:
        sys.exit(asyncio.run(cleanup()))
    try:
        conf = json.loads(CONF.read_text())
        CONFIG.update(token=conf["token"], owner_id=int(conf["owner_id"]))
    except (OSError, KeyError, ValueError):
        print("Config missing or broken. Run: alooz (option 1)")
        sys.exit(78)
    STATUS_FILE.unlink(missing_ok=True)
    animate_banner()
    try:
        try:
            AloozBot(message_content=True).run(CONFIG["token"])
        except discord.PrivilegedIntentsRequired:
            print("Message Content Intent is OFF: slash commands work, '!' prefix does not.", flush=True)
            AloozBot(message_content=False).run(CONFIG["token"])
    except discord.LoginFailure:
        print("Invalid bot token. Run: alooz (option 1)")
        sys.exit(78)


if __name__ == "__main__":
    main()