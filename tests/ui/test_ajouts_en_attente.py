"""Reprise des demandes de téléchargement après la vérification de yt-dlp."""

from unittest.mock import Mock, call

import pytest

wx = pytest.importorskip("wx")

from app.core.history import HistoryEntry
from app.ui import main_window as mw

pytestmark = pytest.mark.gui


class FausseFenetre:
    _enqueue_url = mw.MainWindow._enqueue_url
    _format_label = staticmethod(mw.MainWindow._format_label)
    _show_ytdlp_update_result = mw.MainWindow._show_ytdlp_update_result
    on_ytdlp_update_done = mw.MainWindow.on_ytdlp_update_done

    def __init__(self):
        self._updater_running = True
        self._pending_downloads = []
        self._queue = Mock()
        self._queue.add.side_effect = ("un", "deux")
        self._dl_data = {}
        self.download_list = Mock()
        self.mi_update_ydl = Mock()
        self.set_status = Mock()
        self.set_count = Mock()


@pytest.fixture
def fenetre(monkeypatch):
    faux = FausseFenetre()
    faux.parole = Mock()
    monkeypatch.setattr(mw.speech, "speak", faux.parole)
    monkeypatch.setattr(wx, "MessageBox", Mock())
    monkeypatch.setattr(wx, "CallAfter", Mock())
    return faux


@pytest.mark.parametrize("titre", ["Le journal du matin", ""])
def test_retelecharger_depuis_historique(fenetre, titre):
    entree = HistoryEntry(url="https://exemple.test/abc123.mp3", title=titre,
                          format_spec="mp3", format_id="audio")
    mw.MainWindow._on_history_redownload(fenetre, entree)
    fenetre.on_ytdlp_update_done("up_to_date", "")
    ajout = fenetre._queue.add.call_args
    assert ajout.args == (entree.url,)
    assert ajout.kwargs["format_spec"] == "mp3"
    assert ajout.kwargs["format_id"] == "audio"
    assert ajout.kwargs["title_hint"] == (titre or None)


@pytest.mark.parametrize("statut", ["up_to_date", "installed", "updated", "error"])
def test_reprise_au_demarrage_sans_doublon(fenetre, statut):
    fenetre._enqueue_url("https://exemple.test/1", "mp4", section=(12.5, 42.0),
                         subtitles_override=False)
    fenetre._enqueue_url("https://exemple.test/2", "mp3", subtitles_override=True)
    fenetre._queue.add.assert_not_called()
    fenetre.on_ytdlp_update_done(statut, "")
    fenetre.on_ytdlp_update_done("up_to_date", "")
    wx.MessageBox.assert_not_called()
    assert not fenetre._pending_downloads
    premier, second = fenetre._queue.add.call_args_list
    assert premier.args == ("https://exemple.test/1",)
    assert premier.kwargs["section"] == (12.5, 42.0)
    assert premier.kwargs["subtitles_override"] is False
    assert second.args == ("https://exemple.test/2",)
    assert second.kwargs["section"] is None
    assert second.kwargs["subtitles_override"] is True


def test_ajout_differe_identique_a_un_ajout_direct(fenetre):
    options = {
        "format_spec": "manual", "format_id": "42", "audio_groups": [["fr", "en"]],
        "track_label": "Français", "prefetched_info": object(),
        "referer": "https://exemple.test", "cookies": "session=test", "skip_info": True,
        "playlist_title": "Série", "playlist_number": 3, "title_hint": "Le retour",
        "subtitles_override": False, "section": (0, 60), "announce": False,
    }
    url = "https://exemple.test/episode"
    fenetre._enqueue_url(url, **options)
    fenetre.on_ytdlp_update_done("updated", "")
    fenetre._enqueue_url(url, **options)
    differe, direct = fenetre._queue.add.call_args_list
    assert differe == direct
    assert fenetre._dl_data["un"] == fenetre._dl_data["deux"]
    assert fenetre.download_list.add_item.call_args_list == [
        call(ident, url, site="—", fmt="MANUAL — Français") for ident in ("un", "deux")
    ]


def test_lot_pendant_mise_a_jour_manuelle(fenetre, monkeypatch):
    fenetre._updater_running = False
    monkeypatch.setattr(mw.updater, "check_and_update", Mock())
    mw.MainWindow._on_update_ytdlp(fenetre, None)
    fenetre.parole.reset_mock()
    for numero in (1, 2):
        fenetre._enqueue_url(f"https://exemple.test/{numero}", announce=False)
    fenetre._queue.add.assert_not_called()
    fenetre.parole.assert_not_called()
    fenetre.on_ytdlp_update_done("error", "hors ligne", from_menu=True)
    wx.MessageBox.assert_called_once()
    assert fenetre._queue.add.call_count == 2
    fenetre.parole.assert_called_once_with("Démarrage de 2 téléchargements en attente.", interrupt=False)
