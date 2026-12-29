"""Source release checks use disposable Git indexes without commits."""
import subprocess
from zipfile import ZipFile

import pytest

from tools.package_source import _check_name, package


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def _put(repo, name, value, mode="100644"):
    oid = subprocess.check_output(
        ["git", "hash-object", "-w", "--stdin"], cwd=repo, input=value,
    ).decode().strip()
    subprocess.run(["git", "update-index", "--add", "--cacheinfo", mode, oid, name],
                   cwd=repo, check=True)


def test_export_exact_index_is_repeatable(repo):
    _put(repo, ".gitignore", b".env\n")
    _put(repo, ".env.example", b"SECRET_KEY=\nPOSTGRES_PASSWORD=\n")
    _put(repo, "docs/guide.md", b"version one\n")
    _put(repo, "run.sh", b"#!/bin/sh\n", "100755")
    _put(repo, "deleted.txt", b"deleted")
    subprocess.run(["git", "update-index", "--force-remove", "deleted.txt"], cwd=repo, check=True)
    (repo / "docs").mkdir()
    (repo / "docs/guide.md").write_text("unstaged")
    (repo / ".env").write_text("local")
    path = package(repo)
    assert path == repo / "output" / "joju-source.zip"
    first = path.read_bytes()
    assert package(repo).read_bytes() == first
    with ZipFile(path) as archive:
        assert archive.namelist() == [".env.example", ".gitignore", "docs/guide.md", "run.sh"]
        assert archive.read("docs/guide.md") == b"version one\n"
        assert archive.getinfo("run.sh").external_attr >> 16 == 0o100755
        assert archive.comment == b""
        assert all(item.date_time == (1980, 1, 1, 0, 0, 0) for item in archive.infolist())


@pytest.mark.parametrize("name", [
    "../outside", "foo/../outside", "/absolute", "C:/path", "docs\\escape", "docs//file",
    "CON.exe", "file:stream", ".GiT/config", ".env", ".env.local", "demo/.env.example",
    "docs/tls.PEM", ".ssh/config", "app/credentials.json", "output/private.zip",
    "tools/instance/data", "runtime/app.db", "uploads/customer", "app/debug.log",
])
def test_unsafe_names(name):
    with pytest.raises(ValueError):
        _check_name(name)


@pytest.mark.parametrize(("name", "value"), [
    (".env.example", b"SECRET_KEY=short"),
    ("app.py", b'API_KEY="' + b"X" * 32 + b'"'),
    ("doc.txt", b"Bearer ghp_" + b"a" * 36),
    ("doc.txt", b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----"),
    ("doc.txt", b"/home" + b"/sample/project"),
    ("doc.txt", b"postgresql://user:" + b"fake@db"),
    ("app/static/brand/joju-brand.zip", b"replacement"),
])
def test_rejects_sensitive_data_without_writing_or_echoing_it(repo, name, value):
    _put(repo, name, value)
    with pytest.raises(ValueError) as error:
        package(repo)
    assert value.decode() not in str(error.value)
    assert not list((repo / "output").iterdir())


def test_rejects_index_symlinks(repo):
    _put(repo, "linked", b"../private", "120000")
    with pytest.raises(ValueError, match="non-regular"):
        package(repo)


def test_does_not_write_through_output_symlink(repo):
    _put(repo, "file", b"data")
    destination = repo / "outside"
    destination.mkdir()
    try:
        (repo / "output").symlink_to(destination, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Host prohibits symlinks: {exc}")
    with pytest.raises(ValueError, match="destination"):
        package(repo)
    assert not list(destination.iterdir())
