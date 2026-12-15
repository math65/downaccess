"""Reprise des demandes de téléchargement après la vérification de yt-dlp."""

from unittest.mock import Mock, call

import pytest

wx = pytest.importorskip("wx")

from app.core.history import HistoryEntry
from app.ui import main_window as mw

pytestmark = pytest.mark.gui


class FausseFenetre:
    _enqueue_url = mw.MainWindow._enqueue_url
    _announce_download = mw.MainWindow._announce_download
    _default_format = mw.MainWindow._default_format
    _forget_items = mw.MainWindow._forget_items
    _retry_one = mw.MainWindow._retry_one
    _show_playlist_dialog = mw.MainWindow._show_playlist_dialog
    _enqueue_playlist_entries = mw.MainWindow._enqueue_playlist_entries
    _format_label = staticmethod(mw.MainWindow._format_label)
    _show_ytdlp_update_result = mw.MainWindow._show_ytdlp_update_result
    on_ytdlp_update_done = mw.MainWindow.on_ytdlp_update_done

    def __init__(self):
        self._updater_running = True
        self.settings = {"playlist_download_all": True}
        self._search_snapshot = None
        self._progress = {}
        self._gauge_dl_id = None
        self._queue = Mock()
        self._queue.set_updating.return_value = 2
        self._queue.add.side_effect = ("un", "deux")
        self._dl_data = {}
        self.download_list = Mock()
        self._focus_queue = Mock()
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
    assert fenetre._queue.add.call_count == 2
    fenetre.on_ytdlp_update_done(statut, "")
    fenetre.on_ytdlp_update_done("up_to_date", "")
    wx.MessageBox.assert_not_called()
    fenetre._queue.set_updating.assert_called_with(False)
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
        call(ident, url, site="—", fmt="MANUAL — Français", select=False) for ident in ("un", "deux")
    ]


def test_lot_pendant_mise_a_jour_manuelle(fenetre, monkeypatch):
    fenetre._updater_running = False
    monkeypatch.setattr(mw.updater, "check_and_update", Mock())
    mw.MainWindow._on_update_ytdlp(fenetre, None)
    fenetre._queue.set_updating.assert_called_once_with(True)
    fenetre.parole.reset_mock()
    for numero in (1, 2):
        fenetre._enqueue_url(f"https://exemple.test/{numero}", announce=False)
    assert fenetre._queue.add.call_count == 2
    fenetre.parole.assert_not_called()
    fenetre.on_ytdlp_update_done("error", "hors ligne", from_menu=True)
    wx.MessageBox.assert_called_once()
    assert fenetre._queue.add.call_count == 2
    fenetre.parole.assert_called_once_with("Démarrage de 2 téléchargements en attente.", interrupt=False)


def test_playlist_conserve_son_propre_format(fenetre):
    fenetre._enqueue_url("https://exemple.test/liste", "mp3", subtitles_override=False)
    fenetre._enqueue_url("https://exemple.test/autre", "mp4", subtitles_override=True)
    fenetre._queue.add.side_effect = ("trois",)
    info = mw.DownloadInfo("un", "https://exemple.test/liste", title="Émissions",
                           is_playlist=True, playlist_count=1,
                           playlist_entries=[{"url": "https://exemple.test/1", "title": "Titre"}])
    mw.MainWindow._on_dl_playlist(fenetre, info)
    options = fenetre._queue.add.call_args.kwargs
    assert options["format_spec"] == "mp3"
    assert options["subtitles_override"] is False
    assert options["title_hint"] == "Titre"
    assert options["playlist_title"] == "Émissions"


@pytest.mark.parametrize("relance", ["_retry_one", "_retry_with_cookies", "_redownload_as_audio"])
def test_relances_conservent_extrait_et_sous_titres(fenetre, relance):
    fenetre._enqueue_url("https://exemple.test/video", "mp4", section=(10, 20),
                         subtitles_override=False, skip_info=True, title_hint="Titre")
    getattr(mw.MainWindow, relance)(fenetre, "un")
    options = fenetre._queue.add.call_args.kwargs
    assert options["section"] == (10, 20)
    assert options["skip_info"] is True
    assert options["title_hint"] == "Titre"
    assert options["subtitles_override"] is False
    assert options["use_cookies"] == (relance == "_retry_with_cookies")
    assert options["format_spec"] == ("mp3" if relance == "_redownload_as_audio" else "mp4")


def test_diagnostic_garde_les_options_et_le_chemin_final(fenetre, monkeypatch):
    def telecharger(**kw):
        assert kw["section"] == (12, 72)
        assert kw["subtitles_override"] is False
        for statut, chemin in [("finished", "temp.webm"), ("located", "final.mp3")]:
            kw["on_progress"](mw.DownloadProgress("id", status=statut, filepath=chemin))

    dl = Mock()
    dl.download.side_effect = telecharger
    monkeypatch.setattr(mw, "Downloader", lambda *a: dl)
    _, chemin = mw.MainWindow._diagnostic_rerun(
        fenetre, "https://exemple.test/audio", "mp3", None, None, None, "timeout",
        Mock(), Mock(), {"section": (12, 72), "subtitles_override": False})
    assert chemin == "final.mp3"


def test_extrait_manuel_passe_par_le_choix_de_format(fenetre, monkeypatch):
    from unittest.mock import MagicMock
    ajouter, formats = MagicMock(), MagicMock()
    for dialogue in (ajouter, formats):
        dialogue.return_value.__enter__.return_value.ShowModal.return_value = wx.ID_OK
    dlg = ajouter.return_value.__enter__.return_value
    dlg.get_urls.return_value = ["https://exemple.test/video"]
    dlg.get_format_choice.return_value = "manual"
    dlg.get_section.return_value = (30, 60)
    dlg.get_subtitles.return_value = False
    formats.return_value.__enter__.return_value.get_format_id.return_value = "42"
    monkeypatch.setattr(mw, "AddUrlDialog", ajouter)
    monkeypatch.setattr(mw, "FormatDialog", formats)
    fenetre._enqueue_with_format_selection = Mock()
    mw.MainWindow._on_add_section(fenetre, None)
    fenetre._enqueue_with_format_selection.assert_called_once_with(
        "https://exemple.test/video", subtitles_override=False, section=(30, 60))
    mw.MainWindow._on_formats_ready(fenetre, "https://exemple.test/video", {
        "subs": False, "section": (30, 60), "info": Mock(raw_formats=[{}])})
    options = fenetre._queue.add.call_args.kwargs
    assert options["format_id"] == "42"
    assert options["section"] == (30, 60)
    assert options["subtitles_override"] is False


def test_f5_relance_et_indique_etat(fenetre):
    fenetre._updater_running = False
    fenetre._queue.resume_bot_pause.return_value = False
    fenetre._queue.active_count = 1
    fenetre._queue.pending_count = 3
    mw.MainWindow._on_start(fenetre, None)
    fenetre._queue.start.assert_called_once()
    wx.MessageBox.assert_not_called()
    assert "En attente : 3" in fenetre.parole.call_args.args[0]


@pytest.mark.parametrize("urls,n", [
    (["https://exemple.test/"], 0),
    (["https://exemple.test/", "https://exemple.test/video"], 1),
])
def test_presse_papiers_compte_les_ajouts_reels(fenetre, monkeypatch, urls, n):
    monkeypatch.setattr(mw, "_urls_from_clipboard", lambda: urls)
    mw.MainWindow._on_paste_url(fenetre, None)
    assert fenetre._queue.add.call_count == n
    assert fenetre.parole.call_count == 1
    assert ("1 URL ajoutée" in fenetre.parole.call_args.args[0]) == bool(n)
