"""Cas limites sans accès réseau, envoi de rapport ou lancement d'installeur."""

import hashlib
import io
import json
import threading
from pathlib import Path
from unittest.mock import Mock

import psutil
import pytest
import yt_dlp

from app.core import app_updater, error_reporter
from app.core.downloader import Downloader, DownloadError


def test_annulation_limitee_au_dossier_de_travail(tmp_path, monkeypatch):
    def processus(nom, argument, dossier=tmp_path):
        enfant = Mock()
        enfant.name.return_value = nom
        enfant.cmdline.return_value = [nom, argument]
        enfant.cwd.return_value = str(dossier)
        return enfant

    dossier = tmp_path / "abc"
    propre = processus("ffmpeg.exe", "file:" + str(dossier / "audio.m4a"))
    relatif = processus("ffmpeg.exe", "fichier.mp4", dossier)
    voisin = processus("ffmpeg.exe", str(tmp_path / "abcdef" / "autre.mp4"))
    autre = processus("chrome.exe", str(dossier / "fichier"))
    parent = Mock()
    parent.children.return_value = [propre, relatif, voisin, autre]
    monkeypatch.setattr(psutil, "Process", lambda: parent)
    stop = threading.Event()
    stop.set()
    fin = Mock()
    fin.wait.side_effect = [False, True]
    moniteur = Downloader({})._make_disk_monitor("abc", Mock(), str(dossier), 0, {}, stop, fin)
    moniteur.run()
    propre.kill.assert_called_once()
    relatif.kill.assert_called_once()
    voisin.kill.assert_not_called()
    autre.kill.assert_not_called()


@pytest.mark.parametrize("disponible", [True, False])
def test_sous_titres_seuls_exigent_un_fichier(tmp_path, monkeypatch, disponible):
    def download(ydl, urls):
        sous_titres = {"fr": [{"ext": "srt", "data": "1\n00:00:00,000 --> 00:00:01,000\nBonjour\n"}]}
        ydl.process_ie_result({
            "id": "test", "url": "https://exemple.test/video.mp4", "ext": "mp4",
            "webpage_url": urls[0], "title": "Film", "extractor": "test", "extractor_key": "Test",
            "subtitles": sous_titres if disponible else {},
        }, download=True)
        return 0

    monkeypatch.setattr(yt_dlp.YoutubeDL, "download", download)
    dl = Downloader({"download_folder": str(tmp_path), "subtitle_langs": ["fr"]})
    progres = []
    args = ("test", "https://exemple.test/video", progres.append, threading.Event())
    if not disponible:
        with pytest.raises(DownloadError, match="sous-titres"):
            dl.download(*args, format_spec="subtitles_only")
    else:
        dl.download(*args, format_spec="subtitles_only")
        assert progres[-1].status == "located"
        assert "Bonjour" in Path(progres[-1].filepath).read_text(encoding="utf-8")


@pytest.mark.parametrize("annuler", [True, False])
def test_annulation_pendant_controle_sha256(tmp_path, monkeypatch, annuler):
    data = b"x" * 70000
    flux = io.BytesIO(data)
    flux.headers = {"Content-Length": str(len(data))}
    verification, continuer, fini = threading.Event(), threading.Event(), threading.Event()

    def somme():
        verification.set()
        assert continuer.wait(5)
        return hashlib.sha256(data).hexdigest()

    monkeypatch.setattr(app_updater.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(app_updater.urllib.request, "urlopen", lambda *a, **kw: flux)
    monkeypatch.setattr(app_updater, "_fetch_expected_sha256", somme)
    lancement = Mock()
    lancement.return_value.poll.return_value = None
    monkeypatch.setattr(app_updater.subprocess, "Popen", lancement)
    annule, quitte, erreur = Mock(side_effect=fini.set), Mock(side_effect=fini.set), Mock()
    cancel = app_updater.download_and_install("test", Mock(), erreur, annule, quitte)
    assert verification.wait(5)
    if annuler:
        assert cancel()
    continuer.set()
    assert fini.wait(5)
    erreur.assert_not_called()
    if annuler:
        annule.assert_called_once()
        lancement.assert_not_called()
        quitte.assert_not_called()
        assert not list(tmp_path.iterdir())
    else:
        lancement.assert_called_once()
        quitte.assert_called_once()
        annule.assert_not_called()
        assert not cancel()


def test_rapport_sans_autres_adresses_ni_journal(monkeypatch):
    url = "https://login:prive@exemple.test/prive?auth=prive"
    rapport = error_reporter.build_report(
        url, "Test", "mp3", f"Erreur {url}\nCookie: prive\nC:\\prive\\audio",
        "HTTP Error 403\n--cookies prive", "commentaire", preferences={"dossier": "prive"},
        queue_state={"active": [{"url": "https://autre.test/prive"}]},
        extra_sections={"Échecs regroupés": url})
    assert "prive" not in json.dumps(rapport)
    assert "autre.test" not in json.dumps(rapport)
    assert rapport["sections"]["Codes HTTP du diagnostic"] == "403"
    requetes = []

    def recevoir(req, **kw):
        requetes.append(req.data)
        return io.BytesIO(b'{"ok":true}')

    monkeypatch.setattr(error_reporter.urllib.request, "urlopen", recevoir)
    fin = threading.Event()
    error_reporter.send_report(rapport, lambda ok, msg: fin.set())
    assert fin.wait(5)
    assert b"downaccess.log" not in requetes[0]
    assert b"commentaire" in requetes[0]


def test_conversion_annoncee_une_fois_apres_la_preparation():
    progres = []
    hook = Downloader({})._make_pp_hook("item", progres.append, {})
    hook({"status": "started", "info_dict": {"title": "Titre du flux"}})
    assert not progres
    for _i in range(2):
        hook({"status": "started", "info_dict": {"filepath": "audio.wav"}})
    assert [p.status for p in progres] == ["processing"]
