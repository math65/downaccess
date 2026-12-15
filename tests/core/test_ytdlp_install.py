"""Installation de la copie AppData de yt-dlp : robustesse aux coupures.

Regression vecue (novembre 2026, 0.2.8) : la personne accepte la mise a jour de
DownAccess au demarrage. L'app se ferme pour lancer l'installeur alors que la
mise a jour de yt-dlp tourne encore en arriere-plan, en plein effacement de
l'ancien yt_dlp/. Il reste un dossier a moitie vide, charge quand meme a chaque
demarrage : l'app plante avant sa fenetre avec
« cannot import name 'compat_ord' from 'yt_dlp.compat' (unknown location) »
(compat/ avait perdu son __init__.py), sans autre choix que « Close ».

Les tests utilisent un faux wheel minimal, construit en memoire (hors ligne).
"""

import io
import sys
import threading
import zipfile

import pytest

from app.core import updater

FAKE_VERSION = "2099.1.1.000000.dev0"  # toujours plus recent que l'embarque


def _zip_wheel(files, dist, metadata):
    files[f"{dist}/METADATA"] = metadata
    record = "".join(f"{path},sha256=x,1\n" for path in files) + f"{dist}/RECORD,,\n"
    files[f"{dist}/RECORD"] = record
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, body in files.items():
            zf.writestr(path, body)
    return buf.getvalue()


def make_wheel(version=FAKE_VERSION, init_body="__version__ = 'fake'\n", ejs=None):
    files = {
        "yt_dlp/__init__.py": init_body,
        "yt_dlp/compat/__init__.py": "def compat_ord(c):\n    return c\n",
        "yt_dlp/aes.py": "from .compat import compat_ord\n",
    }
    metadata = f"Metadata-Version: 2.1\nName: yt-dlp\nVersion: {version}\n"
    if ejs:
        # Forme exacte du METADATA des nightlies (decembre 2026).
        metadata += (f"Requires-Dist: yt-dlp-ejs=={ejs}; extra == 'default'\n"
                     f"Requires-Dist: yt-dlp-ejs=={ejs}; extra == 'pin'\n")
    return _zip_wheel(files, f"yt_dlp-{version}.dist-info", metadata)


def make_ejs_wheel(version):
    files = {
        "yt_dlp_ejs/__init__.py": f"version = {version!r}\n",
        "yt_dlp_ejs/yt/__init__.py": "",
    }
    metadata = f"Metadata-Version: 2.1\nName: yt-dlp-ejs\nVersion: {version}\n"
    return _zip_wheel(files, f"yt_dlp_ejs-{version}.dist-info", metadata)


@pytest.fixture
def ytdlp_dir(appdata):
    target = updater.get_ytdlp_dir()
    target.mkdir(parents=True)
    return target


@pytest.fixture
def clean_import_state(monkeypatch):
    """Rejoue activate_appdata_ytdlp() comme au demarrage : yt_dlp pas encore
    importe, aucun finder installe. Tout est restaure apres le test."""
    for name in [m for m in sys.modules if _managed(m)]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(updater, "_activated", False)
    yield
    for name in [m for m in sys.modules if _managed(m)]:
        del sys.modules[name]


def _managed(module_name):
    return module_name.split(".", 1)[0] in ("yt_dlp", "yt_dlp_ejs")


def _has_appdata_finder():
    return any(isinstance(f, updater._AppDataYtDlpFinder) for f in sys.meta_path)


class TestIntegrite:
    def test_installation_complete(self, ytdlp_dir):
        updater._install_wheel_payload(ytdlp_dir, make_wheel())
        assert updater.is_install_complete(ytdlp_dir)

    def test_compat_sans_init_est_detecte(self, ytdlp_dir):
        """L'etat exact laisse chez la personne : compat/ existe, vide."""
        updater._install_wheel_payload(ytdlp_dir, make_wheel())
        (ytdlp_dir / "yt_dlp" / "compat" / "__init__.py").unlink()
        assert not updater.is_install_complete(ytdlp_dir)

    def test_sans_dist_info_on_ne_s_y_fie_pas(self, ytdlp_dir):
        (ytdlp_dir / "yt_dlp").mkdir()
        (ytdlp_dir / "yt_dlp" / "__init__.py").write_text("")
        assert not updater.is_install_complete(ytdlp_dir)


class TestMiseEnPlace:
    def test_repare_une_installation_cassee(self, ytdlp_dir):
        updater._install_wheel_payload(ytdlp_dir, make_wheel("2099.1.1"))
        (ytdlp_dir / "yt_dlp" / "compat" / "__init__.py").unlink()

        updater._install_wheel_payload(ytdlp_dir, make_wheel(FAKE_VERSION))

        assert updater.is_install_complete(ytdlp_dir)
        assert not (ytdlp_dir / "yt_dlp" / "yt_dlp").exists()  # pas d'imbrication
        assert not list(ytdlp_dir.glob(".staging-*"))
        assert not list(ytdlp_dir.glob(".old-*"))

    def test_echec_du_renommage_remet_l_ancien(self, ytdlp_dir, monkeypatch):
        updater._install_wheel_payload(ytdlp_dir, make_wheel("2099.1.1"))
        real_rename = updater._rename

        def flaky(src, dst, attempts=5):
            if ".staging-" in str(src):
                raise OSError("disque plein")
            real_rename(src, dst, attempts)

        monkeypatch.setattr(updater, "_rename", flaky)
        with pytest.raises(OSError):
            updater._install_wheel_payload(ytdlp_dir, make_wheel(FAKE_VERSION))

        assert updater.is_install_complete(ytdlp_dir)
        assert updater.get_installed_version() == "2099.1.1"

    def test_coupure_entre_deux_renommages(self, ytdlp_dir, monkeypatch):
        """Le pire cas restant : l'ancien yt_dlp/ ecarte, l'app tuee avant que
        le nouveau soit en place. yt_dlp/ est absent -> copie embarquee, et la
        verification suivante reinstalle."""
        updater._install_wheel_payload(ytdlp_dir, make_wheel("2099.1.1"))
        calls = []
        real_rename = updater._rename

        def killed(src, dst, attempts=5):
            calls.append(src)
            if len(calls) == 2:
                raise SystemExit  # simule la fermeture brutale
            real_rename(src, dst, attempts)

        monkeypatch.setattr(updater, "_rename", killed)
        with pytest.raises(SystemExit):
            updater._install_wheel_payload(ytdlp_dir, make_wheel(FAKE_VERSION))

        assert not (ytdlp_dir / "yt_dlp").exists()
        assert not updater.is_install_complete(ytdlp_dir)


class TestActivation:
    def test_copie_cassee_ignoree_au_demarrage(self, ytdlp_dir, clean_import_state):
        """Le coeur du bug : la copie cassee ne doit plus etre chargee."""
        updater._install_wheel_payload(ytdlp_dir, make_wheel())
        (ytdlp_dir / "yt_dlp" / "compat" / "__init__.py").unlink()

        assert updater.activate_appdata_ytdlp() is None
        assert not _has_appdata_finder()

    def test_copie_qui_ne_s_importe_pas(self, ytdlp_dir, clean_import_state):
        """Fichiers complets mais import en echec : repli sur l'embarquee."""
        updater._install_wheel_payload(
            ytdlp_dir, make_wheel(init_body="from .compat import absent\n"))

        assert updater.activate_appdata_ytdlp() is None
        assert not _has_appdata_finder()
        assert "yt_dlp" not in sys.modules

    def test_copie_saine_activee(self, ytdlp_dir, clean_import_state):
        updater._install_wheel_payload(ytdlp_dir, make_wheel())

        assert updater.activate_appdata_ytdlp() == FAKE_VERSION
        assert _has_appdata_finder()
        assert sys.modules["yt_dlp"].__version__ == "fake"


class TestReinstallation:
    def test_dossier_impossible_a_creer_signale_la_fin(self, appdata, monkeypatch):
        # Un fichier à la place du dossier fait échouer mkdir avant l'installation.
        target = updater.get_ytdlp_dir()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        monkeypatch.setattr(updater, "get_latest_version", lambda: FAKE_VERSION)
        done = threading.Event()
        results = []

        def on_done(status, info):
            results.append(status)
            done.set()

        updater.check_and_update(on_done=on_done)
        assert done.wait(5)
        assert results == ["error"]

    def test_copie_incomplete_reinstallee_meme_a_jour(self, ytdlp_dir, monkeypatch):
        """Meme version que PyPI, mais incomplete : on reinstalle (avant, l'app
        la declarait « a jour » et restait cassee indefiniment)."""
        updater._install_wheel_payload(ytdlp_dir, make_wheel())
        (ytdlp_dir / "yt_dlp" / "compat" / "__init__.py").unlink()

        installed = []
        monkeypatch.setattr(updater, "get_latest_version", lambda: FAKE_VERSION)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(updater, "_install_wheel",
                            lambda target, v: updater._install_wheel_payload(target, make_wheel(v)))
        monkeypatch.setattr(updater, "_inject_path", lambda d: installed.append(d))

        results = []
        done = threading.Event()

        def on_done(status, info):
            results.append((status, info))
            done.set()

        updater.check_and_update(on_done=on_done)
        assert done.wait(5)
        assert results == [("updated", FAKE_VERSION)]
        assert updater.is_install_complete(ytdlp_dir)


class TestSolveurEjs:
    """Regression du 6 decembre 2026 : le nightly exige yt-dlp-ejs 0.9.0, l'app
    n'avait que la 0.8.0 embarquee (« Challenge solver lib script version
    0.8.0 is not supported ») et toutes les videos YouTube echouaient en
    « Requested format is not available »."""

    @pytest.fixture
    def pypi(self, monkeypatch):
        """Faux PyPI : enregistre les wheels demandes, sans reseau."""
        demandes = []

        def download(project, version):
            demandes.append((project, version))
            assert project == "yt-dlp-ejs"
            return make_ejs_wheel(version)

        monkeypatch.setattr(updater, "_download_wheel", download)
        return demandes

    def test_version_exigee_lue_dans_le_metadata(self, ytdlp_dir):
        updater._install_wheel_payload(ytdlp_dir, make_wheel(ejs="0.9.0"))
        assert updater.get_required_ejs_version(ytdlp_dir) == "0.9.0"

    def test_sans_exigence_rien_a_faire(self, ytdlp_dir, pypi):
        updater._install_wheel_payload(ytdlp_dir, make_wheel())
        assert updater.ensure_ejs(ytdlp_dir) is None
        assert pypi == []

    def test_installe_la_version_exigee(self, ytdlp_dir, pypi):
        updater._install_wheel_payload(ytdlp_dir, make_wheel(ejs="0.9.0"))

        assert updater.ensure_ejs(ytdlp_dir) == "0.9.0"
        assert pypi == [("yt-dlp-ejs", "0.9.0")]
        assert updater.get_installed_ejs_version(ytdlp_dir) == "0.9.0"
        assert updater.is_install_complete(ytdlp_dir, "yt_dlp_ejs")
        # yt-dlp lui-meme n'est pas confondu avec yt-dlp-ejs
        assert updater.get_installed_version() == FAKE_VERSION
        assert updater.is_install_complete(ytdlp_dir)

    def test_deja_a_la_bonne_version(self, ytdlp_dir, pypi):
        updater._install_wheel_payload(ytdlp_dir, make_wheel(ejs="0.9.0"))
        updater.ensure_ejs(ytdlp_dir)
        pypi.clear()

        assert updater.ensure_ejs(ytdlp_dir) is None
        assert pypi == []

    def test_remplace_l_ancienne_version(self, ytdlp_dir, pypi):
        updater._install_wheel_payload(ytdlp_dir, make_wheel("2099.1.1", ejs="0.8.0"))
        updater.ensure_ejs(ytdlp_dir)
        updater._install_wheel_payload(ytdlp_dir, make_wheel(ejs="0.9.0"))

        assert updater.ensure_ejs(ytdlp_dir) == "0.9.0"
        assert [d.name for d in ytdlp_dir.glob("yt_dlp_ejs-*.dist-info")] == [
            "yt_dlp_ejs-0.9.0.dist-info"]

    def test_yt_dlp_a_jour_mais_solveur_absent(self, ytdlp_dir, pypi, monkeypatch):
        """Le cas des personnes deja passees au nightly du 6 decembre : yt-dlp
        est « a jour », seul le solveur manque. Il doit etre installe quand
        meme, sans declarer de mise a jour de yt-dlp."""
        updater._install_wheel_payload(ytdlp_dir, make_wheel(ejs="0.9.0"))
        monkeypatch.setattr(updater, "get_latest_version", lambda: FAKE_VERSION)

        results = []
        done = threading.Event()

        def on_done(status, info):
            results.append((status, info))
            done.set()

        updater.check_and_update(on_done=on_done)
        assert done.wait(5)
        assert results == [("up_to_date", FAKE_VERSION)]
        assert updater.get_installed_ejs_version(ytdlp_dir) == "0.9.0"

    def test_echec_du_solveur_ne_fait_pas_echouer_yt_dlp(self, ytdlp_dir, monkeypatch):
        """Hors ligne pour PyPI : yt-dlp reste utilisable, le solveur viendra
        de GitHub (remote_components)."""
        updater._install_wheel_payload(ytdlp_dir, make_wheel("2099.1.1", ejs="0.9.0"))
        monkeypatch.setattr(updater, "get_latest_version", lambda: FAKE_VERSION)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(updater, "_install_wheel",
                            lambda target, v: updater._install_wheel_payload(
                                target, make_wheel(v, ejs="0.9.0")))
        monkeypatch.setattr(updater, "_inject_path", lambda d: None)

        def hors_ligne(project, version):
            raise OSError("pas de reseau")

        monkeypatch.setattr(updater, "_download_wheel", hors_ligne)

        results = []
        done = threading.Event()

        def on_done(status, info):
            results.append((status, info))
            done.set()

        updater.check_and_update(on_done=on_done)
        assert done.wait(5)
        assert results == [("updated", FAKE_VERSION)]

    def test_solveur_appdata_charge_avec_yt_dlp(self, ytdlp_dir, pypi, clean_import_state):
        updater._install_wheel_payload(
            ytdlp_dir, make_wheel(ejs="0.9.0",
                                  init_body="import yt_dlp_ejs\n__version__ = 'fake'\n"))
        updater.ensure_ejs(ytdlp_dir)

        assert updater.activate_appdata_ytdlp() == FAKE_VERSION
        assert sys.modules["yt_dlp_ejs"].version == "0.9.0"
        assert str(ytdlp_dir) in sys.modules["yt_dlp_ejs"].__file__

    def test_solveur_incomplet_pas_charge(self, ytdlp_dir, pypi, clean_import_state):
        updater._install_wheel_payload(ytdlp_dir, make_wheel(ejs="0.9.0"))
        updater.ensure_ejs(ytdlp_dir)
        (ytdlp_dir / "yt_dlp_ejs" / "yt" / "__init__.py").unlink()

        assert updater.activate_appdata_ytdlp() == FAKE_VERSION
        finder = next(f for f in sys.meta_path
                      if isinstance(f, updater._AppDataYtDlpFinder))
        assert finder.find_spec("yt_dlp_ejs") is None


class TestRepliGithub:
    def test_options_autorisent_le_solveur_github(self):
        from app.core.jsruntime_utils import get_remote_components_opt
        assert "ejs:github" in get_remote_components_opt()

    def test_composant_reconnu_par_yt_dlp(self):
        """Un nom inconnu serait ignore en silence par yt-dlp."""
        import yt_dlp  # noqa: F401  (remplit la liste des composants)
        from yt_dlp.globals import supported_remote_components

        from app.core.jsruntime_utils import get_remote_components_opt
        assert set(get_remote_components_opt()) <= set(supported_remote_components.value)
