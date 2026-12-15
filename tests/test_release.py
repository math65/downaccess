"""Contrôles de publication sans réseau, sans commit et sans installation."""
import tomllib
from unittest.mock import Mock

import pytest

from app.core.app_updater import _parse_version
from app.version import __version__
from scripts import release


def test_versions_du_depot_synchronisees():
    for path, content in release._version_files(__version__).items():
        assert path.read_text(encoding="utf-8") == content, path


def test_passage_a_la_version_majeure():
    assert _parse_version("v1.0.0") > _parse_version("v0.2.12")
    assert _parse_version("v1.0.0") == _parse_version("1.0.0")
    assert _parse_version("v1.0.1") > _parse_version("1.0.0")
    files = release._version_files("1.0.0")
    assert '__version__ = "1.0.0"' in files[release.VERSION_PY]
    assert '#define DownAccessVersion "1.0.0"' in files[release.ISS_FILE]
    assert tomllib.loads(files[release.PROJECT])["project"]["version"] == "1.0.0"
    packages = tomllib.loads(files[release.LOCKFILE])["package"]
    assert [p["version"] for p in packages if p["name"] == "downaccess"] == ["1.0.0"]
    original = release.LOCKFILE.read_text(encoding="utf-8")
    assert files[release.LOCKFILE] == original.replace(
        f'name = "downaccess"\nversion = "{__version__}"', 'name = "downaccess"\nversion = "1.0.0"'
    )


@pytest.mark.parametrize("version", ["1.0", "1.0.0-rc1", "1.0.0.1", "1.0.01", "65536.0.0", "1.0.a"])
def test_version_invalide_refusee_avant_build(version):
    with pytest.raises(ValueError):
        release._version_files(version)


def test_notes_de_version_ambigues(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "_tag_exists", lambda tag: False)
    notes = tmp_path / "RELEASE_NOTES.md"
    notes.write_text("## DownAccess 1.0.10\n", encoding="utf-8")
    assert release.precheck("1.0.1") == 1
    assert release.precheck("1.0.10") == 0


def test_refuse_publication_si_installeur_modifie(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "precheck", lambda version: 0)
    monkeypatch.setattr(release, "INSTALLER", tmp_path / "setup.exe")
    monkeypatch.setattr(release, "SHA_FILE", tmp_path / "setup.exe.sha256")
    monkeypatch.setattr(release, "run", Mock())
    release.INSTALLER.write_bytes(b"modifie")
    release.SHA_FILE.write_text(f"{'0' * 64}  setup.exe\n", encoding="utf-8")
    assert release.publish(__version__) == 1
    release.run.assert_not_called()
