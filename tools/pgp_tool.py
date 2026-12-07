#!/usr/bin/env python3
"""PGP tool for the Agent OS (rules/PGP_RULE.md).

Subcommands: encrypt, decrypt, sign, verify (file in, file out), plus status,
import-public and lpass-store.

Secrets design:
- Encrypt and verify use public keys only.
- Decrypt and sign need the private key. The passphrase is read from LastPass
  (lpass show --notes) by a child process whose stdout is a pipe that goes
  straight to gpg's --passphrase-fd. It never passes through this process, argv,
  the environment, stdout, stderr or any log.
- --ephemeral imports the armored private key from LastPass into a throwaway
  GNUPGHOME (mode 700), uses it once, then wipes the directory. Again the key
  travels process to process and never touches this process or disk outside that dir.
- Output goes only to the destination file. The log (state/pgp_actions.log) holds
  time, action, base file names, key fingerprint, purpose, role and result.
  Never content or secrets.
- Decrypted output must land inside the restricted dir (state/pgp_decrypted, 700)
  and needs --purpose from the allowed list.
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

Q = Path(os.environ.get("PGP_TOOL_ROOT") or Path(__file__).resolve().parent.parent)
CONFIG = Path(os.environ.get("PGP_TOOL_CONFIG") or Q / "config" / "pgp" / "pgp.json")
LOG = Path(os.environ.get("PGP_TOOL_LOG") or Q / "state" / "pgp_actions.log")
GPG = os.environ.get("PGP_TOOL_GPG") or shutil.which("gpg") or "/opt/homebrew/bin/gpg"
LPASS = os.environ.get("PGP_TOOL_LPASS") or shutil.which("lpass") or "/opt/homebrew/bin/lpass"
FPR_RE = re.compile(r"^[0-9A-Fa-f]{40}$")


class Fail(Exception):
    pass


def load_config():
    cfg = json.loads(CONFIG.read_text())
    return cfg


def log(action, infile, outfile, fpr, purpose="", role="", result="ok"):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    fields = [time.strftime("%Y-%m-%dT%H:%M:%S%z"), action,
              os.path.basename(infile or "-"), os.path.basename(outfile or "-"),
              fpr or "-", purpose or "-", role or "-", result]
    fields = [re.sub(r"[\t\r\n]", " ", f) for f in fields]
    fd = os.open(str(LOG), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as fh:
        fh.write("\t".join(fields) + "\n")


def gpg_base(home=None):
    cmd = [GPG, "--batch", "--no-tty", "--yes"]
    if home:
        cmd += ["--homedir", str(home)]
    return cmd


def run_gpg(args, home=None, pass_fds=(), input_bytes=None, stdin=None):
    r = subprocess.run(gpg_base(home) + args, capture_output=True, input=input_bytes,
                       stdin=stdin, pass_fds=pass_fds)
    return r


def resolve_fpr(key, home=None, need_secret=False):
    """Return one exact 40 hex fingerprint for key (fingerprint or email)."""
    if FPR_RE.match(key or ""):
        fpr = key.upper()
        probe = ["--list-secret-keys" if need_secret else "--list-keys", "--with-colons", fpr]
    else:
        if not key:
            raise Fail("no key given and none configured (config/pgp/pgp.json key_fingerprint is null)")
        probe = ["--list-secret-keys" if need_secret else "--list-keys", "--with-colons", key]
    r = run_gpg(probe, home)
    if r.returncode != 0:
        raise Fail("key not found in keyring: %s" % ("secret" if need_secret else "public"))
    fprs, in_primary, usable = [], False, True
    for line in r.stdout.decode(errors="replace").splitlines():
        p = line.split(":")
        if p[0] in ("pub", "sec"):
            in_primary = True
            usable = p[1] not in ("r", "e", "i", "d")
        elif p[0] == "fpr" and in_primary:
            if usable:
                fprs.append(p[9])
            in_primary = False
    if len(fprs) != 1:
        raise Fail("key spec must resolve to exactly one usable key, got %d" % len(fprs))
    return fprs[0]


def lpass_logged_in():
    try:
        r = subprocess.run([LPASS, "status", "--quiet"], capture_output=True)
        return r.returncode == 0
    except FileNotFoundError:
        return False


def require_lpass():
    if not lpass_logged_in():
        raise Fail("BLOCKED: LastPass CLI is not logged in on this machine (lpass status). "
                   "A person with the Operator or Owner role must log it in first; this tool never prompts for a login.")


class PassphraseFeed:
    """lpass show --notes <name> writes into a pipe; gpg reads the other end as an fd.
    The passphrase never enters this process."""
    def __init__(self, note):
        self.note = note
        self.rfd = self.wfd = None
        self.proc = None

    def __enter__(self):
        self.rfd, self.wfd = os.pipe()
        self.proc = subprocess.Popen([LPASS, "show", "--notes", self.note],
                                     stdout=self.wfd, stderr=subprocess.DEVNULL)
        os.close(self.wfd)
        self.wfd = None
        return self.rfd

    def __exit__(self, *a):
        if self.wfd is not None:
            os.close(self.wfd)
        if self.rfd is not None:
            os.close(self.rfd)
        if self.proc:
            self.proc.wait()
        return False


def wipe_dir(d):
    d = Path(d)
    for p in d.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                n = p.stat().st_size
                with open(p, "r+b") as fh:
                    fh.write(b"\0" * n)
                    fh.flush()
                    os.fsync(fh.fileno())
        except OSError:
            pass
    shutil.rmtree(d, ignore_errors=True)


class Ephemeral:
    """Throwaway GNUPGHOME with the private key piped in from LastPass."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.dir = None

    def __enter__(self):
        require_lpass()
        self.dir = tempfile.mkdtemp(prefix="pgp", dir="/tmp")
        os.chmod(self.dir, 0o700)
        lp = subprocess.Popen([LPASS, "show", "--notes", self.cfg["lastpass_notes"]["private_key"]],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        g = subprocess.Popen(gpg_base(self.dir) + ["--import"], stdin=lp.stdout,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        lp.stdout.close()
        g.wait()
        lp.wait()
        if lp.returncode != 0 or g.returncode != 0:
            self.__exit__()
            raise Fail("could not import the private key from LastPass note (name/role access?)")
        return self.dir

    def __exit__(self, *a):
        if self.dir:
            subprocess.run(["gpgconf", "--homedir", self.dir, "--kill", "all"], capture_output=True)
            wipe_dir(self.dir)
        return False


def passphrase_args(cfg, use_passphrase):
    return use_passphrase and bool(cfg.get("lastpass_notes", {}).get("passphrase"))


def private_op(args, cfg, gpg_args, outfile):
    """Run a gpg command needing the private key. Returns CompletedProcess."""
    ephem = Ephemeral(cfg) if args.ephemeral else None
    home = None
    try:
        if ephem:
            home = ephem.__enter__()
        elif args.gnupghome:
            home = args.gnupghome
        need_pw = not args.no_passphrase
        if need_pw:
            require_lpass()
            with PassphraseFeed(cfg["lastpass_notes"]["passphrase"]) as rfd:
                return run_gpg(["--pinentry-mode", "loopback", "--passphrase-fd", str(rfd)] + gpg_args,
                               home, pass_fds=(rfd,))
        return run_gpg(["--pinentry-mode", "loopback"] + gpg_args, home)
    finally:
        if ephem:
            ephem.__exit__()


def check_in(path):
    p = Path(path)
    if not p.is_file():
        raise Fail("input file not found: %s" % p.name)
    return p


def prep_out(path, restricted=False, cfg=None):
    p = Path(path).expanduser()
    if restricted:
        d = (Q / cfg.get("decrypt_dir", "state/pgp_decrypted"))
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        real = Path(os.path.realpath(p.parent if p.parent.exists() else d))
        if not str(real / p.name).startswith(str(Path(os.path.realpath(d))) + os.sep):
            raise Fail("decrypted output must go inside the restricted dir %s" % cfg.get("decrypt_dir"))
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def cmd_encrypt(args, cfg):
    fpr = resolve_fpr(args.recipient or cfg.get("key_fingerprint"), args.gnupghome)
    src, out = check_in(args.infile), prep_out(args.outfile)
    old = os.umask(0o077)
    try:
        r = run_gpg(["--trust-model", "always", "--armor", "--encrypt", "--recipient", fpr,
                     "--output", str(out), str(src)], args.gnupghome)
    finally:
        os.umask(old)
    ok = r.returncode == 0
    log("encrypt", str(src), str(out), fpr, "", args.role, "ok" if ok else "fail")
    if not ok:
        raise Fail("encrypt failed")
    print("encrypted -> %s (recipient %s)" % (out.name, fpr))


def cmd_decrypt(args, cfg):
    if args.purpose not in cfg["allowed_purposes"]:
        raise Fail("--purpose is required and must be one of: %s" % ", ".join(cfg["allowed_purposes"]))
    if (args.role or "").lower() not in cfg["allowed_roles_decrypt"]:
        raise Fail("--role must be one of: %s" % ", ".join(cfg["allowed_roles_decrypt"]))
    src = check_in(args.infile)
    out = prep_out(args.outfile, restricted=True, cfg=cfg)
    fpr = cfg.get("key_fingerprint") or args.key or "-"
    old = os.umask(0o077)
    try:
        r = private_op(args, cfg, ["--decrypt", "--output", str(out), str(src)], out)
    finally:
        os.umask(old)
    ok = r.returncode == 0
    if ok:
        os.chmod(out, 0o600)
    elif out.exists():
        out.unlink()
    log("decrypt", str(src), str(out), fpr, args.purpose, args.role, "ok" if ok else "fail")
    if not ok:
        raise Fail("decrypt failed")
    print("decrypted -> %s (purpose %s)" % (out.name, args.purpose))


def cmd_sign(args, cfg):
    if (args.role or "").lower() not in cfg["allowed_roles_decrypt"]:
        raise Fail("--role must be one of: %s" % ", ".join(cfg["allowed_roles_decrypt"]))
    src = check_in(args.infile)
    out = prep_out(args.outfile)
    fpr = cfg.get("key_fingerprint") or args.key
    if not fpr:
        raise Fail("no signing key configured")
    old = os.umask(0o077)
    try:
        r = private_op(args, cfg, ["--armor", "--detach-sign", "--local-user", fpr,
                                   "--output", str(out), str(src)], out)
    finally:
        os.umask(old)
    ok = r.returncode == 0
    log("sign", str(src), str(out), fpr, "", args.role, "ok" if ok else "fail")
    if not ok:
        raise Fail("sign failed")
    print("signed -> %s" % out.name)


def cmd_verify(args, cfg):
    src, sig = check_in(args.infile), check_in(args.sig)
    out = prep_out(args.outfile)
    r = run_gpg(["--status-fd", "1", "--verify", str(sig), str(src)], args.gnupghome)
    status = r.stdout.decode(errors="replace")
    good = re.search(r"^\[GNUPG:\] VALIDSIG (\w{40})", status, re.M)
    fpr = good.group(1) if good else "-"
    want = args.key or cfg.get("key_fingerprint")
    ok = bool(good) and r.returncode == 0
    if ok and want and FPR_RE.match(want):
        ok = fpr.upper() == want.upper()
    report = "result: %s\nsigner_fingerprint: %s\nexpected: %s\n" % (
        "GOOD" if ok else "BAD", fpr, want or "-")
    old = os.umask(0o077)
    try:
        out.write_text(report)
    finally:
        os.umask(old)
    log("verify", str(src), str(out), fpr, "", args.role, "ok" if ok else "fail")
    print(report.strip().splitlines()[0])
    if not ok:
        raise Fail("verify failed")


def cmd_status(args, cfg):
    r = run_gpg(["--list-secret-keys", "--with-colons", "--keyid-format", "long"], args.gnupghome)
    secret = [l.split(":")[9] for l in r.stdout.decode(errors="replace").splitlines() if l.startswith("fpr")][:1]
    r = run_gpg(["--list-keys", "--with-colons"], args.gnupghome)
    pub = [l.split(":")[9] for l in r.stdout.decode(errors="replace").splitlines() if l.startswith("fpr")]
    print("configured_fingerprint: %s" % (cfg.get("key_fingerprint") or "none"))
    print("secret_keys_in_keyring: %s" % ("yes" if secret else "no"))
    print("public_keys_in_keyring: %d" % len(pub))
    print("lastpass_logged_in: %s" % ("yes" if lpass_logged_in() else "no"))
    print("lastpass_notes: %s" % ", ".join(cfg["lastpass_notes"].values()))


def cmd_import_public(args, cfg):
    src = check_in(args.infile)
    r = run_gpg(["--show-keys", "--with-colons", str(src)])
    if re.search(rb"^(sec|ssb):", r.stdout, re.M):
        raise Fail("refusing: that file contains private key material")
    r = run_gpg(["--import", str(src)], args.gnupghome)
    log("import-public", str(src), "-", "", "", args.role, "ok" if r.returncode == 0 else "fail")
    if r.returncode != 0:
        raise Fail("import failed")
    print("public key imported")


def cmd_lpass_store(args, cfg):
    """One-time: pipe the armored private key from the local keyring into a LastPass secure note.
    gpg stdout is connected directly to lpass stdin. Nothing is read or printed by this process.
    The passphrase note is added by Rodney in LastPass himself; bots never see it."""
    require_lpass()
    fpr = resolve_fpr(args.key or cfg.get("key_fingerprint"), args.gnupghome, need_secret=True)
    name = cfg["lastpass_notes"]["private_key"]
    pw_note = cfg["lastpass_notes"]["passphrase"]
    have_pw = subprocess.run([LPASS, "show", "--notes", pw_note], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL).returncode == 0
    export = ["--armor", "--export-secret-keys", fpr]
    feed = PassphraseFeed(pw_note) if have_pw else None
    rfd = feed.__enter__() if feed else None
    try:
        if rfd is not None:
            cmd = gpg_base(args.gnupghome) + ["--pinentry-mode", "loopback", "--passphrase-fd", str(rfd)] + export
            exp = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(rfd,))
        else:
            # no passphrase note yet: gpg-agent asks through pinentry (Rodney types it, never a bot)
            exp = subprocess.Popen(gpg_base(args.gnupghome) + export, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        add = subprocess.Popen([LPASS, "add", "--non-interactive", "--sync=now", "--notes", name],
                               stdin=exp.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        exp.stdout.close()
        add.wait()
        exp.wait()
    finally:
        if feed:
            feed.__exit__()
    ok = exp.returncode == 0 and add.returncode == 0
    log("lpass-store", "-", name, fpr, "", args.role, "ok" if ok else "fail")
    if not ok:
        raise Fail("store failed (export or lpass add)")
    print("stored private key note: %s" % name)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gnupghome", default=os.environ.get("PGP_TOOL_GNUPGHOME"))
    ap.add_argument("--role", default="", help="your role: owner, operator, ...")
    ap.add_argument("--key", help="fingerprint (or email for encrypt)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--role", default=argparse.SUPPRESS)
    common.add_argument("--key", default=argparse.SUPPRESS)
    common.add_argument("--gnupghome", default=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("encrypt", "decrypt", "sign"):
        s = sub.add_parser(name, parents=[common])
        s.add_argument("--in", dest="infile", required=True)
        s.add_argument("--out", dest="outfile", required=True)
        if name == "encrypt":
            s.add_argument("--recipient")
        else:
            s.add_argument("--ephemeral", action="store_true", help="import key from LastPass into a throwaway home")
            s.add_argument("--no-passphrase", action="store_true", help="key has no passphrase (tests only)")
        if name == "decrypt":
            s.add_argument("--purpose")
    s = sub.add_parser("verify", parents=[common])
    s.add_argument("--in", dest="infile", required=True)
    s.add_argument("--sig", required=True)
    s.add_argument("--out", dest="outfile", required=True)
    sub.add_parser("status", parents=[common])
    s = sub.add_parser("import-public", parents=[common])
    s.add_argument("--in", dest="infile", required=True)
    sub.add_parser("lpass-store", parents=[common])
    args = ap.parse_args(argv)
    try:
        cfg = load_config()
        {"encrypt": cmd_encrypt, "decrypt": cmd_decrypt, "sign": cmd_sign, "verify": cmd_verify,
         "status": cmd_status, "import-public": cmd_import_public, "lpass-store": cmd_lpass_store}[args.cmd](args, cfg)
    except Fail as e:
        print("pgp_tool: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
