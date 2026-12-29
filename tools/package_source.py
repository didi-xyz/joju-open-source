"""Export the reviewed Git index as output/joju-source.zip without commit metadata.

Stage all intended additions, edits and deletions first. Run from a trusted
checkout. These checks catch common mistakes and do not replace manual review.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


PRIVATE = {
    ".git", ".svn", ".hg", ".ssh", ".aws", ".venv", ".vscode", ".idea", ".netrc",
    ".npmrc", ".pypirc", ".pytest_cache", ".coverage", "__pycache__", "node_modules",
    "instance", "uploads", "runtime", "logs", "tmp", "output", "backups", "test-results",
    "credentials", "secrets", "id_rsa", "id_ed25519", "id_dsa", "id_ecdsa",
    "public_operator.json", "secrets.json", ".ds_store", "thumbs.db",
}
BLOCKED = re.compile(
    r"(?:credentials.*|client_secret.*|service[-_]account.*)\.json$|"
    r"\.(?:key|pem|p12|pfx|jks|kdbx|py[cod]|log(?:\.\d+)?|sqlite.*|db(?:-.*)?|"
    r"dump|backup|bak|tar|zip|rar|7z|gz|tgz|xz|bz2)$"
)
# The sole reviewed nested archive. Recheck its contents before replacing it.
BRAND = "app/static/brand/joju-brand.zip"
BRAND_SHA256 = "53bc072678d5b4e511f7789b170bfba34f4dbeab2018d4ae95c23c799ef41b38"
SENSITIVE = re.compile(
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    rb"\b(?:sk-(?:proj-)?[\w-]{24,}|gh[pousr]_\w{24,}|github_pat_\w{30,}|"
    rb"joju_\w{10}_[\w-]{30,}|AKIA[A-Z0-9]{16}|re_[\w-]{28,})\b|"
    rb"(?i:[a-z]:[\\/]+users[\\/]+)|/(?:home|Users)/[\w.-]+/|"
    rb"(?i:(?:postgres(?:ql)?(?:\+\w+)?|rediss?)://[\w.-]+:[^@\s/{}$]+@)|"
    rb"(?i:https?://[\w.-]+:[^@\s/{}$]{12,}@)|"
    rb"""(?im:^[ \t]*(?:export +)?["']?(?:\w+_)?(?:secret_key|mailbox_key|password|"""
    rb"""client_secret|api_key|access_token)["']?[ \t]*[:=][ \t]*["']?[\w/+.-]{24,})"""
)
EXAMPLE_VALUE = re.compile(
    rb"(?im)^[ \t]*(?:export +)?(?:\w+_)?(?:password|secret|key|token|admin_email|"
    rb"operator_name|operator_address|operator_contact|smtp_username|smtp_from)[ \t]*=[ \t]*[^\s#]"
)


def _check_name(name):
    for item in name.split("/"):
        part = item.casefold()
        if (not item or item.endswith((" ", ".")) or re.search(r'[<>:"\\|?*\x00-\x1f\x7f]', item)
                or re.match(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", part)):
            raise ValueError("Unsafe archive path")
        if (part in PRIVATE or (part.startswith(".env") and name != ".env.example")
                or (name != BRAND and BLOCKED.search(part))):
            raise ValueError(f"Private or generated path in the index: {name}")


def _git(root, *args, data=None):
    return subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=root, input=data,
        stdout=subprocess.PIPE, check=True,
    ).stdout


def _entries(root):
    files = []
    seen = set()
    for line in _git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if not line:
            continue
        meta, raw = line.split(b"\t", 1)
        mode, oid, stage = meta.split()
        name = raw.decode("utf-8")
        _check_name(name)
        key = unicodedata.normalize("NFC", name).casefold()
        if key in seen or stage != b"0" or mode not in {b"100644", b"100755"}:
            raise ValueError(f"Ambiguous, unresolved or non-regular index entry: {name}")
        seen.add(key)
        files.append((name, oid, int(mode, 8)))
    if not files:
        raise ValueError("Empty Git index")
    return sorted(files)


def package(root):
    root = Path(root).resolve(strict=True)
    files = _entries(root)
    # Read objects by ID only. No checkout, clean/smudge filters or symlink traversal.
    objects = BytesIO(_git(root, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid, _ in files)))
    output = root / "output"
    output.mkdir(exist_ok=True)
    target = output / "joju-source.zip"
    if output.is_symlink() or output.resolve() != output or target.is_symlink():
        raise ValueError("Unsafe archive destination")
    temp = NamedTemporaryFile(dir=output, delete=False)
    try:
        with temp, ZipFile(temp, "w") as archive:
            for name, oid, mode in files:
                blob, kind, size = objects.readline().split()
                if blob != oid or kind != b"blob":
                    raise ValueError("Unexpected Git object")
                content = objects.read(int(size))
                if len(content) != int(size) or objects.read(1) != b"\n":
                    raise ValueError("Truncated Git blob")
                if name == BRAND and sha256(content).hexdigest() != BRAND_SHA256:
                    raise ValueError("Review the changed brand archive")
                if SENSITIVE.search(content) or (name == ".env.example" and EXAMPLE_VALUE.search(content)):
                    raise ValueError(f"Possible credentials or private path in {name}")
                info = ZipInfo(name)  # fixed ZIP epoch, no machine or author details
                info.create_system = 3
                info.external_attr = mode << 16
                archive.writestr(info, content, compress_type=ZIP_DEFLATED, compresslevel=9)
        Path(temp.name).replace(target)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    try:
        print(package(Path(__file__).resolve().parents[1]).name)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Source export failed: {exc}") from None
