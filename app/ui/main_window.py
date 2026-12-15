import logging
import os
import re
import subprocess
import sys
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import wx

_log = logging.getLogger("downaccess.ui")

_URL_RE = re.compile(r'https?://[^\s"\'<>]+', re.IGNORECASE)


# Cles internes (jamais traduites). search_dialog._TYPE_LABELS resout l'affichage.
_SEARCH_TYPE_ORDER = {"video": 0, "track": 0, "playlist": 1, "channel": 2}

# Filtres de type de la recherche YouTube (paramètre `sp` de la page de résultats).
# Permet de ne renvoyer qu'un type de résultat (vidéos / playlists / chaînes).
_YT_SEARCH_SP = {"video": "EgIQAQ==", "playlist": "EgIQAw==", "channel": "EgIQAg=="}


def _classify_search_entry(entry: dict, site_prefix: str) -> str:
    """Determine le type d'un resultat de recherche (cle interne)."""
    if site_prefix == "scsearch":
        return "track"
    ie_key = entry.get("ie_key") or ""
    url = entry.get("url") or ""
    if ie_key == "YoutubeTab":
        if "list=" in url or "/playlist" in url:
            return "playlist"
        return "channel"
    return "video"

from app.core import queue_store
from app.core import settings as cfg
from app.core import speech
from app.core import i18n
from app.core import updater
from app.core import app_updater
from app.core import announce
from app.core import amc_integration
from app.core import browser
from app.core.downloader import (
    DownloadInfo,
    DownloadProgress,
    bot_check_message,
    destination_missing_message,
    disk_full_message,
    drm_locked_video_message,
)
from app.core import error_summary
from app.ui.failure_summary_dialog import FailureSummaryDialog
from app.core.ffmpeg_utils import get_ffmpeg_path
from app.core.queue_manager import QueueManager
from app.ui.add_url_dialog import AddUrlDialog, FORMAT_MANUAL
from app.ui.announcement_dialog import AnnouncementDialog
from app.ui.download_list import (
    DownloadList,
    STATUS_PENDING,
    STATUS_PREPARING,
    STATUS_ACTIVE,
    STATUS_PAUSED,
    STATUS_PROCESSING,
    STATUS_DONE,
    STATUS_ALREADY,
    STATUS_ERROR,
)
from app.ui.format_dialog import FormatDialog
from app.ui.audio_track_dialog import AudioTrackDialog
from app.core.custom_sites import is_custom_site_url, detect_audio_tracks
from app.ui.playlist_dialog import PlaylistDialog
from app.ui.search_dialog import RESULT_BACK, SearchDialog, SearchResultsDialog
from app.ui.settings_dialog import SettingsDialog
from app.ui.subscriptions_dialog import SubscriptionsDialog
from app.ui.new_items_dialog import NewItemsDialog
from app.ui.transcript_dialog import TranscriptDialog
from app.ui.uge_dialog import UGEDialog
from app.ui.login_dialog import LoginDialog
from app.ui.login_required_dialog import LoginRequiredDialog
from app.ui.guided_login_dialog import GuidedLoginDialog
from app.ui.update_dialog import UpdateDialog
from app.ui.contact_dialog import ContactDialog
from app.ui.history_dialog import HistoryDialog
from app.core import history as history_log
from app.core.history import HistoryEntry
from app.ui.error_dialog import ErrorDialog
from app.ui.warning_dialog import WarningDialog
from app.ui.report_dialog import ReportDialog
from app.core import error_reporter
from app.core.downloader import Downloader, is_hopeless_error, is_transient_error

APP_NAME = "DownAccess"


def _is_bare_domain(url: str) -> bool:
    """Retourne True si l'URL est un domaine nu sans chemin vers un contenu."""
    try:
        parsed = urlparse(url)
        return not parsed.path.rstrip("/") and not parsed.query
    except Exception:
        return False

# IDs personnalisés pour les actions sans équivalent wx standard
ID_START        = wx.NewIdRef()
ID_PAUSE        = wx.NewIdRef()
ID_CANCEL       = wx.NewIdRef()
ID_CLEAR_ALL    = wx.NewIdRef()
ID_CLEAR_DONE   = wx.NewIdRef()
ID_SELECT_ALL   = wx.NewIdRef()
ID_RETRY        = wx.NewIdRef()
ID_MOVE_UP      = wx.NewIdRef()
ID_MOVE_DOWN    = wx.NewIdRef()
ID_UGE          = wx.NewIdRef()
ID_LOGIN        = wx.NewIdRef()
ID_SHORTCUTS    = wx.NewIdRef()
ID_UPDATE_YDL   = wx.NewIdRef()
ID_CLIP_TOGGLE  = wx.NewIdRef()
ID_SEARCH       = wx.NewIdRef()
ID_UPDATE_APP   = wx.NewIdRef()
ID_CONTACT      = wx.NewIdRef()
ID_GITHUB       = wx.NewIdRef()
ID_IMPORT_LIST  = wx.NewIdRef()
ID_HISTORY      = wx.NewIdRef()
ID_USER_GUIDE   = wx.NewIdRef()
ID_ADD_SECTION  = wx.NewIdRef()
ID_SUBSCRIPTIONS = wx.NewIdRef()
ID_QUEUE_STATUS = wx.NewIdRef()
ID_ANNOUNCE_TOGGLE = wx.NewIdRef()


def _docs_dir() -> Path:
    """Dossier des guides HTML (embarques), en dev comme en frozen."""
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS)
    else:
        base = Path(__file__).resolve().parents[2]
    return base / "docs"


class _AppDownloadDialog(wx.Frame):
    """
    Fenêtre de progression du téléchargement d'une mise à jour DownAccess.
    Non-modale pour ne pas bloquer l'UI. Reste au premier plan.
    """

    def __init__(self, parent, version: str):
        super().__init__(
            parent,
            title=_("Téléchargement de DownAccess {version}").format(version=version),
            style=(
                wx.DEFAULT_FRAME_STYLE
                & ~(wx.RESIZE_BORDER | wx.MAXIMIZE_BOX | wx.MINIMIZE_BOX)
            ) | wx.STAY_ON_TOP,
            size=(420, 200),
        )
        # Fonction à appeler pour demander l'annulation (fournie par le caller
        # une fois le téléchargement lancé) ; voir set_cancel_handler.
        self._cancel_handler = None
        self._cancelling = False
        self._build_ui(version)
        self.CentreOnParent()
        # La croix / Alt+F4 doit annuler proprement, pas tuer le thread en cours.
        self.Bind(wx.EVT_CLOSE, self._on_close)

    def _build_ui(self, version: str) -> None:
        panel = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)

        self._lbl = wx.StaticText(
            panel,
            label=_("Téléchargement de DownAccess {version}…").format(version=version),
        )
        self._gauge = wx.Gauge(
            panel, range=100,
            style=wx.GA_HORIZONTAL | wx.GA_SMOOTH,
            name=_("Progression du téléchargement"),
        )
        self._lbl_pct = wx.StaticText(panel, label="0 %")
        self._lbl_eta = wx.StaticText(
            panel, label=_("Temps restant estimé : calcul en cours…"))
        self._btn_cancel = wx.Button(panel, label=_("&Annuler"))
        self._btn_cancel.Bind(wx.EVT_BUTTON, self._on_cancel_btn)

        sizer.Add(self._lbl,       0, wx.ALL,                        12)
        sizer.Add(self._gauge,     0, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
        sizer.Add(self._lbl_pct,   0, wx.LEFT | wx.TOP,              12)
        sizer.Add(self._lbl_eta,   0, wx.LEFT | wx.TOP,              12)
        sizer.Add(self._btn_cancel, 0, wx.ALL | wx.ALIGN_RIGHT,       12)
        panel.SetSizer(sizer)

        # Frame sizer pour que le panel remplisse correctement la frame
        frame_sizer = wx.BoxSizer(wx.VERTICAL)
        frame_sizer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(frame_sizer)
        self.Layout()

    def set_cancel_handler(self, handler) -> None:
        """Enregistre la fonction à appeler pour demander l'annulation."""
        self._cancel_handler = handler

    def focus_gauge(self) -> None:
        """Donne le focus à la gauge pour que NVDA suive la progression."""
        self._gauge.SetFocus()

    def update(self, percent: float) -> None:
        pct = int(min(max(percent, 0), 100))
        self._gauge.SetValue(pct)
        self._lbl_pct.SetLabel(f"{pct} %")
        if pct >= 100 and not self._cancelling:
            message = _("Vérification du fichier téléchargé…")
            self._lbl.SetLabel(message)
            self._lbl_eta.SetLabel("")
            speech.speak(message)

    def set_eta(self, eta_seconds: int | None) -> None:
        """Met à jour l'affichage du temps restant estimé."""
        if eta_seconds is None:
            self._lbl_eta.SetLabel(_("Temps restant estimé : calcul en cours…"))
            return
        total = max(int(eta_seconds), 0)
        minutes, seconds = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            duree = _("{hours} h {minutes} min").format(hours=hours, minutes=minutes)
        elif minutes:
            duree = _("{minutes} min {seconds} s").format(minutes=minutes, seconds=seconds)
        else:
            duree = _("{seconds} s").format(seconds=seconds)
        self._lbl_eta.SetLabel(_("Temps restant estimé : {duree}").format(duree=duree))

    def _confirm_cancel(self) -> bool:
        """Demande confirmation avant d'annuler une mise à jour en cours.
        Retourne True si l'utilisateur confirme l'annulation."""
        with wx.MessageDialog(
            self,
            _("Voulez-vous vraiment annuler la mise à jour en cours ?"),
            _("Annuler la mise à jour"),
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
        ) as dlg:
            return dlg.ShowModal() == wx.ID_YES

    def _request_cancel(self) -> bool:
        """Demande l'annulation du téléchargement. Ne détruit pas la fenêtre :
        la fermeture effective vient du rappel on_cancel (cf. _on_app_dl_cancelled)
        une fois que le thread a bien arrêté et nettoyé le fichier partiel."""
        if self._cancelling or not self._cancel_handler:
            return False
        self._cancelling = True
        self._btn_cancel.Enable(False)
        self._lbl.SetLabel(_("Annulation en cours…"))
        if self._cancel_handler() is False:
            self._lbl.SetLabel(_("Installation en cours…"))
            return False
        return True

    def _on_cancel_btn(self, _event) -> None:
        if self._confirm_cancel():
            self._request_cancel()

    def _on_close(self, event) -> None:
        # Annulation déjà en cours : on attend l'accusé de réception (on_cancel).
        if self._cancelling:
            event.Veto()
            return
        # Tant que le téléchargement tourne, la croix / Alt+F4 = Annuler,
        # avec confirmation. Un refus garde la fenêtre et le téléchargement.
        if self._cancel_handler:
            if self._confirm_cancel():
                self._request_cancel()
            event.Veto()
        else:
            event.Skip()


class _URLDropTarget(wx.TextDropTarget):
    """Accepte du texte glissé-déposé et le transmet au callback."""

    def __init__(self, on_drop):
        super().__init__()
        self._on_drop = on_drop

    def OnDropText(self, x, y, text):
        wx.CallAfter(self._on_drop, text)
        return True


def _retry_options(data: dict) -> dict:
    """Options du téléchargement initial, sans état d'exécution ni analyse périmée."""
    return {k: data[k] for k in (
        "format_id", "audio_groups", "track_label", "referer", "cookies",
        "playlist_title", "playlist_number", "title_hint", "use_cookies",
        "subtitles_override", "section", "skip_info",
    ) if k in data}


class MainWindow(wx.Frame):
    def __init__(self, parent):
        super().__init__(
            parent,
            title=APP_NAME,
            style=wx.DEFAULT_FRAME_STYLE,
        )
        self.settings = cfg.load()
        self._build_ui()
        self._bind_events()
        self._init_queue()
        self._init_clipboard()
        self.Maximize()
        # Focus initial : passe apres la reprise de la file (main.py), qui
        # tourne avant la boucle d'evenements.
        wx.CallAfter(self._initial_focus)

    # ------------------------------------------------------------------
    # Queue
    # ------------------------------------------------------------------

    def _init_clipboard(self) -> None:
        self._clip_seen: set[str] = set() # URLs déjà ajoutées via surveillance
        self._clip_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_clip_tick, self._clip_timer)
        # Ignorer le contenu actuel du presse-papiers au démarrage
        self._clip_last: str = _clipboard_text()
        # Restaurer l'état de surveillance depuis les préférences
        if self.settings.get("clipboard_monitor", False):
            self.mi_clip_toggle.Check(True)
            self._clip_timer.Start(1500)  # vérif toutes les 1,5 s

    def _init_queue(self) -> None:
        # Stocke les données par download_id pour le retry
        self._dl_data: dict[str, dict] = {}
        # Progression courante par download_id (pour la gauge)
        self._progress: dict[str, float] = {}
        self._gauge_dl_id: str | None = None
        # Mise à jour yt-dlp en cours au démarrage → bloquer les téléchargements
        self._updater_running: bool = True
        self.mi_update_ydl.Enable(False)
        # Nouveautes d'abonnements relevees au demarrage, en attente que
        # l'utilisateur ouvre la fenetre (Ctrl+B).
        self._pending_new_items: dict = {}
        self._editing_subscriptions = False
        self._deferred_check = None
        # Etat de la derniere recherche (contexte + page affichee) et URL de
        # playlist qui en proviennent : permet de revenir aux resultats depuis
        # la selection des videos d'une playlist.
        self._search_snapshot: dict | None = None
        self._search_playlist_urls: set[str] = set()
        # Erreurs en rafale : une meme panne qui frappe 200 videos enfilees
        # ne doit ouvrir qu'UNE fenetre. Cle = site + nature de l'erreur,
        # valeur = nombre d'echecs identiques passes sous silence depuis.
        self._error_bursts: dict[str, int] = {}
        # Echecs simples mis de cote jusqu'a la fin de la file, pour un seul
        # bilan et un seul rapport (cf. `_flush_failures_if_idle`).
        self._deferred_failures: list[error_summary.Failure] = []
        # Conservation de la file sur le disque : un minuteur regroupe les
        # rafales d'ajouts (une playlist de 200 videos = une seule ecriture),
        # et le gel evite qu'une ecriture tardive n'efface le fichier apres
        # l'annulation generale de la fermeture.
        self._queue_save_timer: wx.CallLater | None = None
        self._queue_save_frozen: bool = False
        self._queue = QueueManager(
            settings=self.settings,
            post_to_ui=wx.CallAfter,
            on_info=self._on_dl_info,
            on_progress=self._on_dl_progress,
            on_complete=self._on_dl_complete,
            on_error=self._on_dl_error,
            on_playlist=self._on_dl_playlist,
            on_warning=self._on_dl_warning,
            on_change=self._on_queue_changed,
            on_held=self._on_queue_held,
            on_bot_pause=self._on_bot_pause,
            on_bot_resume=self._on_bot_resume,
            on_requeued=self._on_requeued,
        )
        self._queue.set_updating(True)
        self._bot_pause_explained = False   # fenetre de pause : une par session
        # File retenue (disque de destination introuvable) : on reessaie a
        # intervalle regulier, et la file repart seule au retour du disque.
        self._held_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_held_timer, self._held_timer)

    def _announce_download(self, text: str, interrupt: bool = False) -> None:
        """Annonce vocale d'un evenement de telechargement, selon le reglage
        'download_announcements' :
          - always     : toujours annoncer
          - foreground : seulement si la fenetre DownAccess est au premier plan
          - never      : ne jamais annoncer
        L'info reste de toute facon visible (barre de statut + liste)."""
        mode = self.settings.get("download_announcements", "always")
        if mode == "never":
            return
        if mode == "foreground" and not self.IsActive():
            return
        speech.speak(text, interrupt=interrupt)

    def _on_dl_info(self, info: DownloadInfo) -> None:
        self.download_list.update_info(info.download_id, info.title, info.site, info.fmt)
        if info.download_id in self._dl_data:
            self._dl_data[info.download_id]["site"]  = info.site
            self._dl_data[info.download_id]["title"] = info.title
        title = info.title or info.url
        self._announce_download(_("Téléchargement démarré : {title}.").format(title=title))

    def _on_dl_progress(self, prog: DownloadProgress) -> None:
        # Capture du chemin (sur chaque partie terminée, pas seulement la fin)
        if prog.filepath:
            data = self._dl_data.get(prog.download_id)
            if data is not None:
                data["filepath"] = prog.filepath
        # Chemin final connu (apres conversion) : rien a afficher de plus.
        if prog.status == "located":
            return
        # Phase de préparation (analyse, manifestes) avant le premier octet
        if prog.status == "preparing":
            self.download_list.set_status(prog.download_id, STATUS_PREPARING)
            self.set_status(_("Préparation du téléchargement…"))
            return
        # Phase de post-traitement (fusion/conversion ffmpeg) : statut « Traitement »
        if prog.status == "processing":
            self._progress[prog.download_id] = 100.0
            if self._gauge_dl_id in (None, prog.download_id):
                self._update_gauge(prog.download_id, 100.0)
            self.download_list.set_status(prog.download_id, STATUS_PROCESSING)
            self.set_status(_("Traitement du fichier en cours…"))
            return
        # Fichier déjà présent : yt-dlp n'a rien retéléchargé. On le marque comme
        # tel (statut « Déjà téléchargé ») au lieu d'un faux « Terminé ».
        if prog.status == "already_downloaded":
            data = self._dl_data.get(prog.download_id)
            if data is not None:
                data["already_downloaded"] = True
            self.download_list.already_downloaded_item(prog.download_id, prog.size)
            return
        self.download_list.update_progress(prog.download_id, prog.percent, prog.size)
        self._progress[prog.download_id] = prog.percent
        # La gauge suit le dernier download actif sauf si l'utilisateur
        # a sélectionné un autre item dans la liste
        if self._gauge_dl_id is None or self._gauge_dl_id == prog.download_id:
            self._update_gauge(prog.download_id, prog.percent)

    def _on_dl_complete(self, download_id: str) -> None:
        dl_data = self._dl_data.get(download_id, {})
        # Ce site remarche : la prochaine panne, s'il y en a une, aura droit
        # a sa fenetre.
        self._clear_error_burst_for_site(dl_data.get("url", ""))
        self._progress.pop(download_id, None)
        if self._gauge_dl_id == download_id:
            self._reset_gauge()
        if dl_data.get("already_downloaded"):
            # Le fichier était déjà dans le dossier : ne pas faire croire à un
            # vrai téléchargement.
            self.download_list.already_downloaded_item(download_id)
            self.set_status(_("Ce fichier était déjà dans votre dossier de "
                              "téléchargements."))
            self._announce_download(
                _("Ce fichier était déjà téléchargé."), interrupt=False)
        else:
            self.download_list.complete_item(download_id)
            self.set_status(_("Téléchargement terminé."))
            self._announce_download(_("Téléchargement terminé."), interrupt=False)
        # Format « Ouvrir avec Access Media Converter » : passer le fichier à AMC.
        self._maybe_handoff_to_amc(dl_data)
        self._log_history(dl_data, status="success")
        # Si c'était un retry avec cookies, proposer de mémoriser le site
        if dl_data.get("use_cookies"):
            self._propose_remember_cookie_site(dl_data.get("url", ""))
        # Ouvrir le dossier si tous les téléchargements sont terminés
        if self.settings.get("open_folder_when_done") and self._all_done():
            self._open_download_folder()
        # En dernier : `_all_done` compte les lignes terminees, et le retrait
        # avant lui empecherait le dossier de s'ouvrir.
        if self.settings.get("remove_completed"):
            self._forget_items([download_id])

    # ------------------------------------------------------------------
    # Abonnements (chaines suivies et podcasts)
    # ------------------------------------------------------------------

    def _on_subscriptions(self, _event) -> None:
        dlg = SubscriptionsDialog(self, on_new_items=self._show_new_items,
                                  pending=self._pending_new_items)
        self._editing_subscriptions = True
        try:
            dlg.ShowModal()
        finally:
            dlg.Destroy()
            self._editing_subscriptions = False
        wx.CallAfter(self._focus_queue)
        if self._deferred_check is not None:
            result, self._deferred_check = self._deferred_check, None
            self._merge_startup_check(*result)

    def _show_new_items(self, fresh: dict, subs_list: list) -> None:
        """Presente les nouveautes relevees et met en file ce qui est choisi.

        `fresh` : {sub_id: [FeedEntry]}. Trois issues possibles, et une seule
        marque « vu » sans rien telecharger — fermer la fenetre doit pouvoir
        laisser les nouveautes en attente pour plus tard.
        """
        from app.core import subscriptions as subs_mod

        by_id = {s.sub_id: s for s in subs_list}
        items = []
        for sub_id, entries in fresh.items():
            sub = by_id.get(sub_id)
            if sub is None:
                continue
            for entry in entries:
                items.append((sub.title, entry, sub.format_spec))
        if not items:
            return

        dlg = NewItemsDialog(self, items)
        result = dlg.ShowModal()
        chosen = dlg.get_selected() if result == wx.ID_OK else []
        dlg.Destroy()

        if result == wx.ID_CANCEL:
            # « Plus tard » : rien n'est marque, tout ressortira au prochain releve.
            wx.CallAfter(self.download_list.SetFocus)
            return

        default_fmt = self.settings.get("post_processing", "auto")
        if default_fmt == "none":
            default_fmt = "auto"
        for _source, entry, fmt in chosen:
            self._enqueue_url(entry.url, fmt or default_fmt,
                              title_hint=entry.title, announce=len(chosen) == 1)
        if chosen:
            if not self._save_queue_now():
                return
            if len(chosen) > 1:
                speech.speak(_("{count} vidéos ajoutées à la file.").format(count=len(chosen)))

        # Telecharge ou non, ce qui a ete montre est considere comme vu : les
        # entrees ecartees sont un choix, pas un oubli.
        for sub_id, entries in fresh.items():
            sub = by_id.get(sub_id)
            if sub is not None:
                subs_mod.mark_seen(sub, entries)
        subs_mod.save(subs_list)
        self._pending_new_items = {}
        self._update_subscriptions_label(0)
        wx.CallAfter(self.download_list.SetFocus)

    def _update_subscriptions_label(self, count: int) -> None:
        """Affiche le nombre de nouveautes directement dans l'entree de menu :
        c'est visible sans rien annoncer, donc compatible avec la regle des
        verifications de demarrage silencieuses."""
        if count:
            base = _("A&bonnements ({n} nouveautés)...").format(n=count)
        else:
            base = _("A&bonnements...")
        label = base + "\tCtrl+B"
        try:
            self.mi_subs.SetItemLabel(label)
        except Exception:
            pass

    def check_subscriptions_at_startup(self) -> None:
        """Releve silencieux des abonnements au lancement.

        Rien ne s'affiche si rien n'est nouveau. Les abonnements marques
        « automatique » partent directement en file ; les autres sont annonces
        par le compteur du menu (et vocalement seulement si l'utilisateur l'a
        demande dans les preferences).
        """
        if not self.settings.get("subscriptions_check_on_start", True):
            return
        from app.core import subscriptions as subs_mod

        import threading

        subs_list = subs_mod.load()
        if not subs_list:
            return
        if (self.settings.get("subscriptions_daily_only", False)
                and subs_mod.checked_today(subs_list)):
            _log.info("Releve des abonnements deja fait aujourd'hui, ignore")
            return

        def worker() -> None:
            # Rien de ce qui se passe ici ne doit pouvoir empecher l'annonce des
            # nouveautes. `check_all` isole deja chaque abonnement ; restent
            # l'ecriture du fichier (dossier en lecture seule, disque plein) et
            # l'imprevu. Sans ce filet, le thread mourait en silence et les
            # nouveautes n'etaient jamais presentees.
            fresh: dict = {}
            try:
                fresh, _errors = subs_mod.check_all(subs_list)
            except Exception:
                _log.exception("Releve des abonnements interrompu")
            wx.CallAfter(self._merge_startup_check, fresh, subs_list)

        threading.Thread(target=worker, daemon=True).start()

    def _merge_startup_check(self, fresh: dict, checked: list) -> None:
        from app.core import subscriptions as subs_mod

        if self._editing_subscriptions:
            self._deferred_check = fresh, checked
            return
        if self._queue_save_frozen:
            return
        current, pending = subs_mod.merge_check(checked, fresh)
        if not current:
            return
        try:
            subs_mod.save(current)
        except OSError:
            _log.exception("Abonnements non enregistrés après le relevé")
        self._on_subscriptions_checked(pending, current)

    def _on_subscriptions_checked(self, fresh: dict, subs_list: list) -> None:
        from app.core import subscriptions as subs_mod

        by_id = {s.sub_id: s for s in subs_list}
        auto_count = 0
        auto_entries = []
        manual: dict = {}
        default_fmt = self.settings.get("post_processing", "auto")
        if default_fmt == "none":
            default_fmt = "auto"

        for sub_id, entries in fresh.items():
            sub = by_id.get(sub_id)
            if sub is None:
                continue
            if sub.auto_download and not sub.review_legacy_feed:
                accepted = []
                for entry in entries:
                    if self._enqueue_url(entry.url, sub.format_spec or default_fmt,
                                         title_hint=entry.title, announce=False):
                        accepted.append(entry)
                auto_count += len(accepted)
                auto_entries.append((sub, accepted))
            else:
                manual[sub_id] = entries
        if auto_count and self._save_queue_now():
            # En cas d'échec d'écriture, garder les nouveautés pour le prochain relevé.
            for sub, accepted in auto_entries:
                subs_mod.mark_seen(sub, accepted)
            try:
                subs_mod.save(subs_list)
            except OSError:
                _log.exception("Impossible de mémoriser les épisodes téléchargés")

        self._pending_new_items = manual
        pending = sum(len(v) for v in manual.values())
        self._update_subscriptions_label(pending)
        # Trace du releve : cette fonction est volontairement silencieuse a
        # l'ecran, le journal est donc le seul endroit ou verifier qu'elle a
        # bien tourne — et le premier reflexe sur un rapport « je ne vois
        # jamais mes nouveautes ».
        _log.info("Abonnements releves : %d nouveaute(s) en attente, "
                  "%d telechargee(s) automatiquement, %d source(s) concernee(s)",
                  pending, auto_count, len(fresh))

        if auto_count:
            self.set_status(_("{n} nouveautés de vos abonnements ajoutées à la file.")
                            .format(n=auto_count))
        elif pending:
            self.set_status(_("{n} nouveautés dans vos abonnements (Ctrl+B).")
                            .format(n=pending))
            if self.settings.get("subscriptions_announce", False):
                speech.speak(_("{n} nouveautés dans vos abonnements.").format(n=pending),
                             interrupt=False)
            # Presentation immediate, si l'utilisateur l'a demandee. Par defaut
            # le demarrage n'interrompt personne : seul le compteur du menu
            # change. La fenetre passe par CallAfter pour ne jamais se
            # superposer a l'annonce de lancement, deja modale.
            if self.settings.get("subscriptions_on_new") == "window":
                wx.CallAfter(self._show_new_items, manual, subs_list)

    # ------------------------------------------------------------------
    # Menu contextuel de la file (clic droit / touche Menu)
    # ------------------------------------------------------------------

    def _on_list_context_menu(self, _event) -> None:
        """Affiche le menu contextuel sur l'item sélectionné de la file."""
        dl_id = self.download_list.get_selected_id()
        if dl_id is None:
            return
        status = self.download_list.get_selected_status()
        filepath = self._dl_data.get(dl_id, {}).get("filepath", "")
        ready = (status in (STATUS_DONE, STATUS_ALREADY)
                 and bool(filepath) and os.path.exists(filepath))

        menu = wx.Menu()
        item_amc = menu.Append(wx.ID_ANY,
                               _("Ouvrir dans Access Media Converter"))
        item_amc.Enable(ready)
        menu.Bind(wx.EVT_MENU,
                  lambda _e: self._on_open_in_amc(filepath), item_amc)

        url = self._dl_data.get(dl_id, {}).get("url", "")
        item_transcript = menu.Append(wx.ID_ANY, _("Lire la transcription"))
        item_transcript.Enable(bool(url))
        title = self.download_list.get_selected_title() or ""
        menu.Bind(wx.EVT_MENU,
                  lambda _e: self._on_show_transcript(url, title), item_transcript)

        self.download_list.PopupMenu(menu)
        menu.Destroy()
        wx.CallAfter(self.download_list.SetFocus)

    def _on_show_transcript(self, url: str, title: str) -> None:
        """Recupere les sous-titres du media et les affiche en texte lisible.

        La recuperation passe par le reseau (quelques secondes) : elle se fait
        dans un thread pour ne pas figer la fenetre, et le resultat revient par
        `wx.CallAfter`.
        """
        import threading
        from app.core.transcript import TranscriptError, fetch_transcript

        self.set_status(_("Récupération de la transcription…"))
        speech.speak(_("Récupération de la transcription."))

        def worker() -> None:
            try:
                text, lang = fetch_transcript(self.settings, url)
            except TranscriptError as exc:
                wx.CallAfter(self._on_transcript_failed, str(exc))
            except Exception as exc:      # jamais tuer le thread silencieusement
                _log.exception("Transcription : erreur inattendue")
                wx.CallAfter(self._on_transcript_failed, str(exc))
            else:
                wx.CallAfter(self._on_transcript_ready, title, text, lang)

        threading.Thread(target=worker, daemon=True).start()

    def _on_transcript_ready(self, title: str, text: str, language: str) -> None:
        self.set_status(_("Transcription prête."))
        dlg = TranscriptDialog(self, title, text, language)
        dlg.ShowModal()
        dlg.Destroy()
        wx.CallAfter(self.download_list.SetFocus)

    def _on_transcript_failed(self, message: str) -> None:
        self.set_status(_("Transcription indisponible."))
        wx.MessageBox(
            _("La transcription de ce média n'a pas pu être obtenue.\n\n"
              "Beaucoup de vidéos n'ont tout simplement pas de sous-titres. "
              "Si celle-ci en propose, réessayez dans un moment : le site les "
              "refuse parfois temporairement.\n\nDétail : {error}").format(
                  error=message[:300]),
            _("Transcription indisponible"), wx.OK | wx.ICON_INFORMATION, self)
        wx.CallAfter(self.download_list.SetFocus)

    def _on_open_in_amc(self, filepath: str) -> None:
        """Ouvre le fichier dans Access Media Converter, ou guide l'installation."""
        if amc_integration.open_in_amc(filepath, self.settings):
            self.set_status(_("Ouverture dans Access Media Converter…"))
        else:
            self._prompt_amc_not_installed()
        wx.CallAfter(self.download_list.SetFocus)

    def _maybe_handoff_to_amc(self, dl_data: dict) -> None:
        """Si le téléchargement a été fait en mode « Ouvrir avec AMC », passe le
        fichier (original, non réencodé) à Access Media Converter pour conversion."""
        if dl_data.get("format_spec") not in ("amc_video", "amc_audio"):
            return
        filepath = dl_data.get("filepath", "")
        if not filepath:
            return
        if amc_integration.open_in_amc(filepath, self.settings):
            self.set_status(_("Ouverture dans Access Media Converter…"))
        elif not getattr(self, "_amc_prompt_shown", False):
            # AMC absent : on ne prévient qu'une fois par session (évite N modales
            # si plusieurs fichiers AMC se terminent à la suite).
            self._amc_prompt_shown = True
            self._prompt_amc_not_installed()

    def _prompt_amc_not_installed(self) -> None:
        """AMC introuvable : propose d'ouvrir sa page de téléchargement."""
        dlg = wx.MessageDialog(
            self,
            _("Access Media Converter n'a pas été trouvé sur cet ordinateur.\n\n"
              "C'est une application gratuite et accessible qui convertit vos "
              "fichiers audio et vidéo dans d'autres formats.\n\n"
              "Voulez-vous ouvrir sa page de téléchargement ?"),
            _("Access Media Converter introuvable"),
            wx.YES_NO | wx.ICON_INFORMATION,
        )
        if dlg.ShowModal() == wx.ID_YES:
            webbrowser.open(amc_integration.AMC_RELEASES_URL)
        dlg.Destroy()

    def _on_diagnostic_recovered(self, download_id: str, filepath: str) -> None:
        """La relance de diagnostic (lancée pour le rapport d'erreur) a finalement
        réussi en reprenant le fichier partiel : l'échec initial était transitoire.
        On rétablit l'item en « terminé » et on signale que le fichier est bien là."""
        self.download_list.complete_item(download_id)
        self._progress.pop(download_id, None)
        data = self._dl_data.get(download_id)
        if data is not None and filepath:
            data["filepath"] = filepath
        self._log_history(self._dl_data.get(download_id, {}), status="success")
        self.set_status(_("Le téléchargement a finalement réussi : le fichier "
                          "est dans votre dossier de téléchargements."))
        self._announce_download(_("Le téléchargement a finalement réussi. Le fichier est "
                                  "dans votre dossier de téléchargements."))

    # ------------------------------------------------------------------
    # Erreurs en rafale
    # ------------------------------------------------------------------

    def _error_burst_key(self, dl_data: dict, message: str,
                         login_required: bool) -> str:
        """Identifie la *nature* d'un echec, pour reconnaitre les repetitions.

        Site + nature, et non l'URL : c'est la meme panne qui frappe toute la
        file. La nature distingue les parcours qui ouvrent des fenetres
        differentes, pour qu'une panne vraiment nouvelle ait toujours la
        sienne.
        """
        site = self._site_label(dl_data.get("url", ""))
        if login_required:
            nature = "login_failed" if dl_data.get("use_cookies") else "login"
        else:
            nature = message
        return f"{site}|{nature}"

    def _claim_error_dialog(self, dl_data: dict, message: str,
                            login_required: bool) -> bool:
        """Vrai si cet echec a le droit d'ouvrir une fenetre.

        Le premier de son espece l'obtient ; les suivants sont comptes et
        annonces dans la barre d'etat. Sans ce garde-fou, une file de deux
        cents fictions audio bloquees par le meme controle anti-robot ouvrait
        deux cents fenetres modales a la suite, impossibles a fermer assez
        vite (rapport de Brad, 0.2.3).
        """
        cle = self._error_burst_key(dl_data, message, login_required)
        if cle not in self._error_bursts:
            self._error_bursts[cle] = 0
            return True

        self._error_bursts[cle] += 1
        etouffes = self._error_bursts[cle]
        site = self._site_label(dl_data.get("url", ""))
        self.set_status(
            _("{count} téléchargements ont échoué pour la même raison "
              "({site}). Ils sont marqués dans la liste.")
            .format(count=etouffes + 1, site=site))
        if etouffes == 1:
            # Une seule fois : annoncer les deux cents suivants serait la
            # meme rafale, en vocal.
            speech.speak(
                _("D'autres téléchargements échouent pour la même raison. "
                  "Ils sont marqués en erreur dans la liste, sans nouvelle "
                  "fenêtre."), interrupt=False)
        self._reset_error_bursts_if_idle()
        return False

    def _reset_error_bursts_if_idle(self) -> None:
        """Rearme les fenetres d'erreur quand la file est retombee a vide.

        La rafale est finie : la prochaine panne, plus tard, merite a nouveau
        d'etre montree franchement.
        """
        if self._queue.is_idle:
            self._error_bursts.clear()

    def _clear_error_burst_for_site(self, url: str) -> None:
        """Un telechargement a abouti sur ce site : la panne est passee."""
        site = self._site_label(url)
        prefixe = f"{site}|"
        for cle in [c for c in self._error_bursts if c.startswith(prefixe)]:
            del self._error_bursts[cle]

    def _on_dl_error(self, download_id: str, message: str,
                     login_required: bool = False) -> None:
        self.download_list.error_item(download_id)
        self._progress.pop(download_id, None)
        if self._gauge_dl_id == download_id:
            self._reset_gauge()
        self.set_status(_("Erreur lors du téléchargement."))
        dl_data = self._dl_data.get(download_id, {})
        self._log_history(dl_data, status="failed", error=message)

        # Echec simple : rien a faire sur le moment, il attend la fin de la
        # file. Un seul bilan presentera tous les echecs, avec un seul rapport
        # (demande de Brad, 2026-11-16). L'item est deja marque en erreur dans
        # la liste : le retour visuel immediat existe.
        if not self._is_actionable_error(message, login_required):
            self._deferred_failures.append(error_summary.Failure(
                download_id=download_id,
                url=dl_data.get("url", ""),
                message=message,
                title=self.download_list.get_title(download_id),
                site=dl_data.get("site") or self._site_label(dl_data.get("url", "")),
            ))
            wx.CallAfter(self._flush_failures_if_idle)
            return

        # Une meme panne sur une file entiere n'ouvre qu'une fenetre. L'item
        # est deja marque en erreur dans la liste : le retour visuel existe,
        # c'est la fenetre modale repetee qui n'a pas lieu d'etre.
        if not self._claim_error_dialog(dl_data, message, login_required):
            return

        # Échec faute de connexion → parcours de connexion guidée.
        if login_required:
            if dl_data.get("use_cookies"):
                # Connexion déjà tentée et insuffisante (pas le bon compte,
                # ou contenu nécessitant un abonnement) → message final.
                self._login_failed_after_attempt(download_id)
            else:
                self._on_login_required(download_id)
            return

        # Disque de destination disparu avec des videos encore en attente : la
        # file est retenue et sa propre fenetre explique deja tout. Deux
        # fenetres pour la meme cause, ce serait une de trop.
        if (message == destination_missing_message(self.settings.get("download_folder", ""))
                and (self._queue.is_held or self._queue.pending_count)):
            return

        # Image verrouillee, son accessible : proposer la bande-son sur place.
        # Le message explique deja la marche a suivre, mais la refaire a la
        # main coute un aller-retour — et deux testeurs sont alles changer le
        # format dans les Preferences, ce qui ne relance pas celui-ci.
        self._show_error_dialog(download_id, message,
                                audio_offer=message == drm_locked_video_message())

    def _show_error_dialog(self, download_id: str, message: str,
                           audio_offer: bool = False) -> None:
        """La fenetre d'erreur d'UN telechargement, et ses deux suites."""
        dlg = ErrorDialog(self, message, audio_offer=audio_offer)
        dlg.ShowModal()
        veut_audio  = dlg.wants_audio()
        veut_rapport = dlg.wants_report()
        dlg.Destroy()

        if veut_audio:
            self._redownload_as_audio(download_id)
        elif veut_rapport:
            self._start_error_report(download_id, message)

    def _is_actionable_error(self, message: str, login_required: bool) -> bool:
        """Vrai si l'echec demande une action MAINTENANT, sans attendre la fin
        de la file : se connecter, liberer ou rebrancher un disque, laisser
        passer un controle anti-robot, ou accepter la bande-son d'une video
        verrouillee. Attendre laisserait toute la file echouer pour la meme
        raison avant qu'on le dise.

        Les messages sont deja traduits a ce stade : on les compare a ceux que
        produisent les memes fonctions, pas a des mots-cles.
        """
        if login_required:
            return True
        dossier = self.settings.get("download_folder", "")
        if message in (bot_check_message(), drm_locked_video_message(),
                       destination_missing_message(dossier)):
            return True
        # Disque plein : la suite du message chiffre l'espace libre, qui a pu
        # bouger depuis. Seule la premiere phrase est stable.
        return message.split("\n\n")[0] == disk_full_message("").split("\n\n")[0]

    def _flush_failures_if_idle(self) -> None:
        """La file est vide : montrer les echecs simples mis de cote.

        Un seul echec garde sa fenetre habituelle. A partir de deux, un bilan
        unique, regroupe par cause, avec un seul rapport pour l'ensemble.
        Appelee apres chaque echec et a chaque changement de la file : elle ne
        fait rien tant qu'un telechargement tourne ou attend.
        """
        if not self._deferred_failures or not self._queue.is_idle:
            return
        echecs, self._deferred_failures = self._deferred_failures, []
        if len(echecs) == 1:
            self._show_error_dialog(echecs[0].download_id, echecs[0].message)
            return

        groupes = error_summary.group_failures(echecs)
        self.set_status(_("{count} téléchargements ont échoué.").format(count=len(echecs)))
        dlg = FailureSummaryDialog(self, error_summary.summary_text(groupes))
        dlg.ShowModal()
        veut_rapport = dlg.wants_report()
        dlg.Destroy()
        if veut_rapport:
            self._start_error_report(
                echecs[0].download_id, error_summary.report_summary(groupes),
                groups=groupes)
        else:
            wx.CallAfter(self.download_list.SetFocus)

    def _on_queue_held(self, folder: str) -> None:
        """Le dossier de telechargement est introuvable : la file s'arrete.

        Les videos restent « En attente » au lieu d'echouer une a une ; elles
        repartent seules quand le disque revient (minuteur), ou tout de suite
        si l'utilisateur choisit un autre dossier dans les Preferences.
        """
        self.set_status(_("Dossier de téléchargement introuvable : la file est "
                          "en attente."))
        if not self._held_timer.IsRunning():
            self._held_timer.Start(5000)
        dlg = wx.MessageDialog(self, destination_missing_message(folder),
                               _("Dossier introuvable"), wx.OK | wx.ICON_WARNING)
        dlg.ShowModal()
        dlg.Destroy()

    def _on_requeued(self, download_id: str) -> None:
        """Telechargement interrompu par le controle anti-robot : il repasse
        en attente, il repartira a la fin de la pause."""
        self._progress.pop(download_id, None)
        if self._gauge_dl_id == download_id:
            self._reset_gauge()
        self.download_list.set_status(download_id, STATUS_PENDING)

    def _on_bot_pause(self, minutes: float) -> None:
        """Le site a oppose son controle anti-robot : la file fait une pause.

        Rien n'echoue : les videos touchees sont de nouveau « En attente » et
        tout repart seul a la fin de la pause. Une seule fenetre par session —
        la file tourne souvent sans personne devant l'ecran, et une longue
        nuit peut enchainer plusieurs pauses.
        """
        duree = max(1, round(minutes))
        texte = _("Le site demande de vérifier que vous n'êtes pas un robot. "
                  "Les téléchargements reprendront seuls dans {count} minutes.").format(
                      count=duree)
        self.set_status(texte)
        if self._bot_pause_explained:
            speech.speak(texte)
            return
        self._bot_pause_explained = True
        dlg = wx.MessageDialog(
            self,
            _("Le site a interrompu les téléchargements pour vérifier que vous "
              "n'êtes pas un robot. C'est une limite déclenchée par le nombre de "
              "téléchargements lancés coup sur coup ; vous connecter n'y "
              "changerait rien.\n\n"
              "DownAccess fait donc une pause de {count} minutes, puis reprend "
              "la file tout seul. Aucune vidéo n'est perdue : celles qui ont été "
              "interrompues sont de nouveau en attente.\n\n"
              "Pour reprendre avant la fin de la pause, appuyez sur F5. Si cela "
              "se reproduit souvent, réduisez le nombre de téléchargements "
              "simultanés dans Préférences > Général.").format(count=duree),
            _("Pause des téléchargements"),
            wx.OK | wx.ICON_INFORMATION,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_bot_resume(self) -> None:
        texte = _("Fin de la pause : les téléchargements reprennent.")
        self.set_status(texte)
        speech.speak(texte)

    def _on_held_timer(self, _event) -> None:
        if self._queue.retry_held():
            self._held_timer.Stop()
            texte = _("Le dossier de téléchargement est de nouveau accessible : "
                      "les téléchargements reprennent.")
            self.set_status(texte)
            speech.speak(texte)
        elif not self._queue.is_held:
            # Plus rien a attendre (file videe entre-temps).
            self._held_timer.Stop()

    def _redownload_as_audio(self, download_id: str) -> None:
        """Relance en MP3 le telechargement refuse faute d'image accessible.

        L'item echoue disparait : il est remplace par la nouvelle tentative,
        comme pour un « Reessayer » (F2).
        """
        data = self._dl_data.get(download_id)
        if not data:
            self.set_status(_("Impossible de relancer : données introuvables."))
            return
        self.download_list.remove_item(download_id)
        self._dl_data.pop(download_id, None)
        self.set_count(self.download_list.count())
        options = _retry_options(data)
        # L'ancien identifiant peut désigner une piste vidéo.
        options.pop("format_id", None)
        self._enqueue_url(data["url"], "mp3", **options)
        self.set_status(_("Téléchargement relancé en MP3."))
        wx.CallAfter(self.download_list.SetFocus)

    def _log_history(self, dl_data: dict, status: str, error: str = "") -> None:
        """Enregistre une entrée d'historique pour ce téléchargement."""
        if not dl_data or not dl_data.get("url"):
            return
        try:
            filepath = dl_data.get("filepath", "")
            file_size = 0
            if filepath:
                try:
                    file_size = os.path.getsize(filepath)
                except OSError:
                    file_size = 0
            history_log.add(HistoryEntry(
                url=dl_data.get("url", ""),
                title=dl_data.get("title", ""),
                site=dl_data.get("site", ""),
                format_spec=dl_data.get("format_spec", "auto"),
                format_id=dl_data.get("format_id"),
                filepath=filepath,
                file_size=file_size,
                status=status,
                error=error,
            ))
        except Exception:
            _log.exception("Impossible d'enregistrer l'entrée d'historique")

    def _on_show_history(self, _event) -> None:
        dlg = HistoryDialog(self, on_redownload=self._on_history_redownload)
        dlg.ShowModal()
        dlg.Destroy()
        wx.CallAfter(self._focus_queue)

    def _on_history_redownload(self, entry: HistoryEntry) -> None:
        """Callback : ré-ajoute une entrée de l'historique à la queue."""
        self._enqueue_url(
            entry.url,
            format_spec=entry.format_spec or "auto",
            format_id=entry.format_id,
            title_hint=entry.title or None,
        )

    def _retry_with_cookies(self, download_id: str) -> None:
        """Relance le téléchargement avec les cookies du navigateur."""
        data = self._dl_data.get(download_id)
        if not data:
            self.set_status(_("Impossible de réessayer : données introuvables."))
            return
        self._forget_items([download_id])
        options = _retry_options(data)
        options["use_cookies"] = True
        self._enqueue_url(data["url"], data.get("format_spec", "auto"), **options)
        self.set_status(_("Reprise du téléchargement après connexion..."))
        speech.speak(_("Reprise du téléchargement."))

    # ------------------------------------------------------------------
    # Parcours de connexion guidée (échec faute de connexion au site)
    # ------------------------------------------------------------------

    @staticmethod
    def _site_label(url: str) -> str:
        """Nom lisible du site à partir de l'URL (ex: 'YouTube')."""
        host = (urlparse(url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        known = {
            "youtube.com": "YouTube", "youtu.be": "YouTube",
            "vimeo.com": "Vimeo", "dailymotion.com": "Dailymotion",
            "twitch.tv": "Twitch", "facebook.com": "Facebook",
            "instagram.com": "Instagram", "tiktok.com": "TikTok",
            "twitter.com": "Twitter", "x.com": "X",
        }
        if host in known:
            return known[host]
        # Repli : domaine sans le TLD, première lettre en majuscule.
        base = host.split(".")[0] if host else ""
        return base.capitalize() if base else _("ce site")

    def _on_login_required(self, download_id: str) -> None:
        """Affiche le dialogue « Connexion nécessaire » puis, si l'utilisateur
        accepte, lance la connexion guidée."""
        data = self._dl_data.get(download_id, {})
        url = data.get("url", "")
        site = self._site_label(url)
        speech.speak(_("Connexion nécessaire pour télécharger cette vidéo {site}.").format(site=site))
        dlg = LoginRequiredDialog(self, site)
        dlg.ShowModal()
        wants = dlg.wants_login()
        dlg.Destroy()
        if wants:
            self._open_guided_login(download_id)
        else:
            wx.CallAfter(self.download_list.SetFocus)

    def _open_guided_login(self, download_id: str) -> None:
        """Ouvre le dialogue de connexion guidée (minimal) sur le site, puis
        relance le téléchargement automatiquement une fois connecté."""
        data = self._dl_data.get(download_id, {})
        url = data.get("url", "")
        parsed = urlparse(url)
        login_url = f"{parsed.scheme}://{parsed.hostname}" if parsed.hostname else url
        site = self._site_label(url)
        dlg = GuidedLoginDialog(
            self,
            site_url=login_url,
            site_name=site,
            on_done=lambda ok, did=download_id, u=url: self._guided_login_done(ok, did, u),
        )
        dlg.Show()

    def _guided_login_done(self, success: bool, download_id: str, url: str) -> None:
        """Callback de fin de connexion guidée : relance le téléchargement si
        la connexion a réussi, sinon redonne le focus à la liste."""
        if success:
            self._propose_remember_cookie_site(url)
            self._retry_with_cookies(download_id)
        else:
            wx.CallAfter(self.download_list.SetFocus)

    def _login_failed_after_attempt(self, download_id: str) -> None:
        """La connexion a été faite mais le téléchargement échoue toujours :
        mauvais compte, ou contenu nécessitant un abonnement/des droits."""
        data = self._dl_data.get(download_id, {})
        site = self._site_label(data.get("url", ""))
        speech.speak(_("La connexion n'a pas suffi pour télécharger cette vidéo."))
        dlg = wx.MessageDialog(
            self,
            _(
                "Vous êtes connecté, mais cette vidéo {site} n'a pas pu être "
                "téléchargée.\n\n"
                "Soit vous n'êtes pas connecté au bon compte, soit ce contenu "
                "nécessite un abonnement ou des droits que votre compte n'a pas.\n\n"
                "Voulez-vous réessayer de vous connecter ?"
            ).format(site=site),
            _("Connexion insuffisante"),
            wx.YES_NO | wx.ICON_WARNING,
        )
        retry = dlg.ShowModal() == wx.ID_YES
        dlg.Destroy()
        if retry:
            self._open_guided_login(download_id)
        else:
            wx.CallAfter(self.download_list.SetFocus)

    def _propose_remember_cookie_site(self, url: str) -> None:
        """Après une connexion réussie, mémorise le site silencieusement :
        les prochaines vidéos du même site passeront direct, sans dialogue."""
        if not url:
            return
        host = urlparse(url).hostname or ""
        if host.startswith("www."):
            host = host[4:]
        host = host.lower()
        if not host:
            return
        sites = self.settings.get("cookie_sites", [])
        if host in sites:
            return
        sites.append(host)
        self.settings["cookie_sites"] = sites
        from app.core import settings as cfg
        cfg.save(self.settings)
        site = self._site_label(url)
        self.set_status(_("Connexion à {site} mémorisée.").format(site=site))
        speech.speak(
            _("DownAccess se souviendra de votre connexion à {site} pour "
              "les prochaines vidéos.").format(site=site)
        )

    def _on_dl_warning(self, download_id: str, message: str) -> None:
        self.set_status(_("Téléchargement terminé avec avertissement."))
        self._announce_download(_("Téléchargement terminé avec avertissement."))
        dlg = WarningDialog(self, message)
        dlg.ShowModal()
        if dlg.wants_report():
            self._start_error_report(download_id, message)
        dlg.Destroy()

    def _start_error_report(self, download_id: str, error_message: str,
                            groups=None) -> None:
        """Avant de laisser l'utilisateur rédiger un rapport, vérifie que l'app
        est à jour : si une version plus récente existe, le bug est peut-être
        déjà corrigé — on bloque et on propose la mise à jour, sans faire perdre
        de temps à rédiger. Si GitHub est injoignable, on laisse passer (ne pas
        perdre le rapport d'un utilisateur hors-ligne)."""
        self.set_status(_("Vérification de la version…"))
        speech.speak(_("Vérification de la version."))

        def _on_checked(status: str, info: str, _notes: str) -> None:
            if status == "update_available":
                self._report_blocked_outdated(info)
            else:
                self._open_report_form(download_id, error_message, groups)

        app_updater.check_for_update(
            on_done=lambda s, i, n: wx.CallAfter(_on_checked, s, i, n)
        )

    def _report_blocked_outdated(self, new_version: str) -> None:
        """Empêche l'envoi d'un rapport tant que l'app n'est pas à jour."""
        self.set_status(_("Mise à jour requise avant d'envoyer un rapport."))
        dlg = wx.MessageDialog(
            self,
            _(
                "Une version plus récente de DownAccess est disponible "
                "(version {version}).\n\n"
                "Votre problème est peut-être déjà corrigé. Merci de mettre à "
                "jour l'application, puis de réessayer si le problème persiste.\n\n"
                "Voulez-vous mettre à jour maintenant ?"
            ).format(version=new_version),
            _("Mise à jour requise"),
            wx.YES_NO | wx.ICON_INFORMATION,
        )
        do_update = dlg.ShowModal() == wx.ID_YES
        dlg.Destroy()
        if do_update:
            self._on_update_app(None)
        else:
            wx.CallAfter(self.download_list.SetFocus)

    def _diagnostic_rerun(self, url, format_spec, format_id, referer, cookies,
                          error_message, stop_evt, pause_evt, data=None):
        """Rejoue le telechargement en mode verbeux pour le rapport d'erreur.

        Retourne `(log, chemin_recupere)` — `chemin_recupere` non nul quand la
        relance a finalement abouti (l'item est alors retabli dans la liste).

        Certaines erreurs ne changent jamais d'avis : on ne les rejoue pas.
        Sur une video dont seule la bande-son a echappe au verrou, la relance
        contournait le garde-fou — pose a l'analyse, pas au telechargement —
        et ramenait le fichier audio que ce garde-fou existe pour eviter, en
        annoncant « le fichier est complet » (rapport Seb, 0.2.1).
        """
        if not url:
            # Rien a rejouer : yt-dlp repondait « '' is not a valid URL » et ce
            # message remplacait l'erreur d'origine dans le rapport (Brad,
            # 2026-11-09, sur une video reprise sans ligne dans la liste).
            return (
                "[DownAccess] Relance de diagnostic non tentée : l'adresse du "
                "téléchargement est inconnue. Le rapport porte sur l'échec "
                "initial." + "\n\n" + (error_message or ""),
                None,
            )
        if is_hopeless_error(error_message):
            return (
                "[DownAccess] Relance de diagnostic non tentée : l'erreur "
                "signalée ne peut pas se résoudre en réessayant (image "
                "verrouillée par le site, ou disque plein). Le rapport porte "
                "sur l'échec initial." + "\n\n" + (error_message or ""),
                None,
            )

        log = []
        recovered = {"ok": False, "filepath": ""}

        def _diag_progress(p):
            if p.filepath and p.status in ("located", "already_downloaded"):
                recovered["filepath"] = p.filepath
            elif p.filepath and p.status == "finished" and not recovered["filepath"]:
                recovered["filepath"] = p.filepath

        try:
            downloader = Downloader(self.settings)
            downloader.download(
                download_id=str(uuid.uuid4()),
                url=url,
                on_progress=_diag_progress,
                stop_event=stop_evt,
                pause_event=pause_evt,
                format_spec=format_spec,
                format_id=format_id,
                referer=referer,
                cookies=cookies,
                verbose=True,
                on_verbose_log=lambda txt: log.append(txt),
                **{k: v for k, v in _retry_options(data or {}).items() if k in (
                    "audio_groups", "playlist_title", "playlist_number", "use_cookies",
                    "subtitles_override", "section", "title_hint")},
            )
            # La relance de diagnostic reprend le .part laisse par l'echec.
            # Si elle aboutit sans lever d'erreur, c'est que l'echec initial
            # etait transitoire (connexion instable) et que le fichier est
            # bien present -> on retablit l'item dans l'UI.
            recovered["ok"] = True
        except Exception:
            pass

        verbose = log[0] if log else ""
        if (not recovered["ok"] or not recovered["filepath"]
                or ".da-tmp" in Path(recovered["filepath"]).parts):
            return verbose, None

        # Qualifier honnetement l'erreur d'origine plutot que de supposer
        # systematiquement « connexion instable » : un 403 YouTube est un refus
        # serveur (anti-robot), pas un probleme de reseau cote utilisateur.
        _low = (error_message or "").lower()
        if is_transient_error(error_message):
            _cause = (
                "YouTube a temporairement refusé l'URL de téléchargement "
                "(protection anti-robot d'un serveur YouTube, pas un problème "
                "de connexion). Une nouvelle extraction a permis de récupérer "
                "le fichier complet."
            )
        elif any(x in _low for x in ("timed out", "timeout", "connection",
                                     "réseau", "reseau")):
            _cause = ("l'erreur initiale était transitoire "
                      "(connexion instable).")
        else:
            _cause = ("l'erreur initiale était temporaire ; une nouvelle "
                      "tentative a abouti et le fichier est complet.")
        verbose = ("[DownAccess] La relance de diagnostic a repris et "
                   "terminé le téléchargement : " + _cause + "\n\n" + verbose)
        return verbose, recovered["filepath"]

    def _open_report_form(self, download_id: str, error_message: str,
                          groups=None) -> None:
        """Formulaire puis envoi du rapport.

        `groups` (bilan de fin de file) : le rapport couvre alors tous les
        echecs en UN mail — un diagnostic par cause, les causes les plus
        frequentes d'abord, et la liste complete des adresses.
        """
        dl_data = self._dl_data.get(download_id, {})
        url         = dl_data.get("url", "")
        site        = dl_data.get("site", "")
        format_spec = dl_data.get("format_spec", "auto")
        format_id   = dl_data.get("format_id")
        referer     = dl_data.get("referer")
        cookies     = dl_data.get("cookies")

        import threading as _th

        def _on_confirmed(comment: str, email: str) -> None:
            if email:
                self.settings["user_email"] = email
                from app.core import settings as cfg
                cfg.save(self.settings)
            verbose_log_holder = []
            stop_evt  = _th.Event()
            pause_evt = _th.Event()

            def _run_verbose():
                if groups:
                    journaux = []
                    for echec in error_summary.representatives(groups):
                        d = self._dl_data.get(echec.download_id, {})
                        journal, recupere = self._diagnostic_rerun(
                            echec.url, d.get("format_spec", "auto"),
                            d.get("format_id"), d.get("referer"),
                            d.get("cookies"), echec.message, stop_evt, pause_evt, d)
                        if recupere is not None:
                            wx.CallAfter(self._on_diagnostic_recovered,
                                         echec.download_id, recupere)
                        journaux.append((echec, journal))
                    verbose_log_holder.append(error_summary.join_logs(
                        journaux, error_reporter.MAX_VERBOSE))
                    wx.CallAfter(_send_report)
                    return
                verbose, recovered = self._diagnostic_rerun(
                    url, format_spec, format_id, referer, cookies,
                    error_message, stop_evt, pause_evt, dl_data)
                if recovered is not None:
                    wx.CallAfter(self._on_diagnostic_recovered,
                                 download_id, recovered)
                verbose_log_holder.append(verbose)
                wx.CallAfter(_send_report)

            def _send_report():
                import sys
                import platform as _plat
                import locale as _locale
                import shutil as _shutil
                import subprocess as _sp

                # État de la file
                queue_state = self._queue.get_state()

                # Infos système étendues
                def _ffmpeg_ver() -> str:
                    # get_ffmpeg_path() : meme resolution que les telechargements
                    # (binaire embarque dans _internal). Interroger directement
                    # le reglage `ffmpeg_path` remontait "indisponible" chez tout
                    # le monde, puisqu'il vaut "ffmpeg" par defaut et que ffmpeg
                    # n'est pas dans le PATH -> diagnostic trompeur.
                    try:
                        r = _sp.run(
                            [get_ffmpeg_path(self.settings), "-version"],
                            capture_output=True, text=True, timeout=3,
                            creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0),
                        )
                        return r.stdout.splitlines()[0] if r.returncode == 0 else "indisponible"
                    except Exception:
                        return "indisponible"

                try:
                    import psutil as _psutil
                    mem = _psutil.virtual_memory()
                    ram_available_mb = mem.available // 1_048_576
                    ram_total_mb     = mem.total     // 1_048_576
                except Exception:
                    ram_available_mb = -1
                    ram_total_mb     = -1

                # Édition Windows (Pro / Famille…) — best effort
                try:
                    os_edition = _plat.win32_edition() or "inconnue"
                except Exception:
                    os_edition = "inconnue"

                # Espace disque libre sur le dossier de téléchargement (cause
                # classique d'échec : disque plein)
                try:
                    usage = _shutil.disk_usage(self.settings.get("download_folder", "."))
                    disk_free_gb  = round(usage.free  / 1_073_741_824, 1)
                    disk_total_gb = round(usage.total / 1_073_741_824, 1)
                except Exception:
                    disk_free_gb  = -1
                    disk_total_gb = -1

                # Langue / locale du système
                try:
                    sys_locale = ".".join(filter(None, _locale.getlocale())) or "inconnue"
                except Exception:
                    sys_locale = "inconnue"

                system_info = {
                    "python":           sys.version,
                    "wxpython":         wx.version(),
                    "ffmpeg":           _ffmpeg_ver(),
                    "ram_available_mb": ram_available_mb,
                    "ram_total_mb":     ram_total_mb,
                    "os_platform":      _plat.platform(),
                    "os_edition":       os_edition,
                    "architecture":     _plat.machine(),
                    "cpu":              _plat.processor() or "inconnu",
                    "cpu_count":        os.cpu_count() or -1,
                    "disk_free_gb":     disk_free_gb,
                    "disk_total_gb":    disk_total_gb,
                    "system_locale":    sys_locale,
                    "app_language":     self.settings.get("language", "auto"),
                    "screen_reader":    speech.active_screen_reader(),
                    "frozen":           bool(getattr(sys, "frozen", False)),
                }

                report = error_reporter.build_report(
                    url=url,
                    site=site,
                    format_spec=format_spec,
                    error_message=error_message,
                    verbose_log=verbose_log_holder[0] if verbose_log_holder else "",
                    user_comment=comment,
                    email=email,
                    queue_state=queue_state,
                    system_info=system_info,
                    extra_sections=(
                        {"Échecs regroupés": error_summary.report_details(groups)}
                        if groups else None),
                    subject_label=(
                        f"{sum(len(g.failures) for g in groups)} échecs regroupés"
                        if groups else ""),
                )
                error_reporter.send_report(
                    report,
                    on_done=lambda ok, msg: wx.CallAfter(_on_sent, ok, msg),
                )

            def _on_sent(success: bool, msg: str):
                if report_dlg:
                    report_dlg.set_done(success, msg)
                if success:
                    self.set_status(_("Rapport d'erreur envoyé."))
                else:
                    self.set_status(_("Échec de l'envoi du rapport."))

            _th.Thread(target=_run_verbose, daemon=True).start()

        if groups:
            # Le formulaire presente « URL » et « Site » : pour un bilan, le
            # nombre d'echecs et les sites concernes en tiennent lieu.
            nombre = sum(len(g.failures) for g in groups)
            sites = sorted({f.site for g in groups for f in g.failures if f.site})
            url_affichee = _("{count} téléchargements en échec").format(count=nombre)
            site_affiche = ", ".join(sites)
        else:
            url_affichee, site_affiche = url, site
        report_dlg = ReportDialog(
            self, url=url_affichee, site=site_affiche, error_message=error_message,
            on_confirmed=_on_confirmed,
            saved_email=self.settings.get("user_email", ""),
        )
        report_dlg.ShowModal()
        report_dlg.Destroy()
        wx.CallAfter(self._focus_queue)

    def _on_dl_playlist(self, info: DownloadInfo) -> None:
        """Playlist détectée — supprimer l'item placeholder puis, selon le cas,
        récupérer la liste complète via le navigateur (si yt-dlp est plafonné)
        ou afficher directement le dialogue de sélection."""
        data = self._dl_data.pop(info.download_id, None)
        if data is None:
            return  # Annulation pendant l'analyse.
        info.playlist_options = {k: data[k] for k in (
            "format_spec", "subtitles_override", "section", "use_cookies"
        ) if k in data}
        self.download_list.remove_item(info.download_id)
        self.set_count(self.download_list.count())

        # Plafonné = YouTube annonce plus de vidéos que yt-dlp n'en a extraites.
        capped = info.playlist_count > len(info.playlist_entries)
        host = (urlparse(info.url).hostname or "").lower()
        is_youtube = host.endswith("youtube.com") or host.endswith("youtu.be")

        total = info.playlist_count if capped else len(info.playlist_entries)
        speech.speak(
            _("Playlist détectée : {title}. {count} vidéos.").format(
                title=info.title, count=total
            )
        )

        if capped and is_youtube:
            self._maybe_harvest_full_playlist(info)
        else:
            self._show_playlist_dialog(info)

    def _maybe_harvest_full_playlist(self, info: DownloadInfo) -> None:
        """Playlist plafonnée par YouTube : proposer (1ʳᵉ fois) puis, si l'option
        est mémorisée, récupérer automatiquement la liste complète via navigateur."""
        if self.settings.get("playlist_full_harvest_auto"):
            self._start_playlist_harvest(info)
            return

        dlg = wx.RichMessageDialog(
            self,
            _("Cette playlist contient {total} vidéos, mais YouTube n'en rend "
              "que {got} accessibles directement.\n\n"
              "Voulez-vous récupérer la liste complète via le navigateur ? "
              "Cela peut prendre un moment pour les grandes playlists.").format(
                total=info.playlist_count, got=len(info.playlist_entries)),
            _("Playlist incomplète"),
            wx.YES_NO | wx.ICON_QUESTION,
        )
        dlg.SetYesNoLabels(_("Récupérer la liste complète"),
                           _("Garder les premières"))
        dlg.ShowCheckBox(_("Toujours récupérer automatiquement (ne plus demander)"))
        answer = dlg.ShowModal()
        remember = dlg.IsCheckBoxChecked()
        dlg.Destroy()

        if answer == wx.ID_YES:
            if remember:
                self.settings["playlist_full_harvest_auto"] = True
                cfg.save(self.settings)
            self._start_playlist_harvest(info)
        else:
            self._show_playlist_dialog(info)

    def _start_playlist_harvest(self, info: DownloadInfo) -> None:
        """Lance la récolte navigateur dans un thread, avec dialogue de
        progression accessible. Le résultat repasse par `_on_harvest_done`."""
        import threading

        from app.ui.playlist_harvest_dialog import PlaylistHarvestDialog

        self._harvest_stop = False
        self._harvest_dlg = PlaylistHarvestDialog(
            self, info.title, info.playlist_count,
            on_cancel=lambda: setattr(self, "_harvest_stop", True),
        )
        self._harvest_dlg.Show()

        def work() -> None:
            from app.core import browser
            try:
                entries = browser.harvest_youtube_playlist(
                    info.url,
                    on_progress=lambda n: wx.CallAfter(self._on_harvest_progress, n),
                    should_stop=lambda: self._harvest_stop,
                )
                wx.CallAfter(self._on_harvest_done, info, entries, None)
            except Exception as exc:
                wx.CallAfter(self._on_harvest_done, info, None, exc)

        threading.Thread(target=work, daemon=True).start()

    def _on_harvest_progress(self, n: int) -> None:
        dlg = getattr(self, "_harvest_dlg", None)
        if dlg:
            dlg.set_progress(n)

    def _on_harvest_done(self, info: DownloadInfo, entries, exc) -> None:
        from app.core.browser import ConsentRequiredError

        dlg = getattr(self, "_harvest_dlg", None)
        self._harvest_dlg = None
        if dlg:
            try:
                dlg.Destroy()
            except Exception:
                pass

        # Consentement / connexion YouTube requis -> connexion guidée puis reprise.
        if isinstance(exc, ConsentRequiredError):
            self._harvest_consent_login(info)
            return

        if exc is not None:
            _log.error("Echec recolte playlist via navigateur — %s", exc)
            self.set_status(_("Récupération impossible. Liste partielle affichée."))
            self._show_playlist_dialog(info)
            return

        # Annulé ou rien récolté -> on garde la liste yt-dlp (les premières).
        if self._harvest_stop or not entries:
            self._show_playlist_dialog(info)
            return

        info.playlist_entries = entries
        info.playlist_count = len(entries)
        self._show_playlist_dialog(info)

    def _harvest_consent_login(self, info: DownloadInfo) -> None:
        """YouTube réclame d'accepter son consentement (cookies/conditions) avant
        de lister la playlist. On ouvre YouTube dans le navigateur dédié pour que
        l'utilisateur l'accepte, puis on relance la récolte. Pas besoin de compte
        pour une playlist publique — d'où un wording « consentement », pas « login »."""
        speech.speak(_("YouTube demande d'accepter ses conditions pour récupérer la playlist."))
        dlg = wx.MessageDialog(
            self,
            _("Pour récupérer la liste complète, DownAccess va ouvrir YouTube "
              "dans le navigateur.\n\n"
              "Acceptez les conditions affichées par YouTube (et connectez-vous "
              "si vous le souhaitez), puis revenez ici : la récupération "
              "reprendra automatiquement."),
            _("Une étape dans le navigateur"),
            wx.OK | wx.CANCEL | wx.ICON_INFORMATION,
        )
        dlg.SetOKCancelLabels(_("Ouvrir YouTube"), _("Annuler"))
        proceed = dlg.ShowModal() == wx.ID_OK
        dlg.Destroy()
        if not proceed:
            self._show_playlist_dialog(info)
            return
        gdlg = GuidedLoginDialog(
            self,
            site_url="https://www.youtube.com",
            site_name="YouTube",
            title=_("YouTube dans le navigateur"),
            intro=_(
                "DownAccess ouvre YouTube dans son navigateur.\n\n"
                "Acceptez les conditions affichées (et connectez-vous si vous le "
                "souhaitez), puis revenez ici et cliquez sur « J'ai terminé » : "
                "la récupération de la playlist reprendra automatiquement.\n\n"
                "Inutile de fermer le navigateur vous-même, DownAccess s'en charge."
            ),
            action_text=_(
                "Acceptez les conditions de YouTube dans le navigateur, puis "
                "cliquez sur « J'ai terminé »."
            ),
            on_done=lambda ok, i=info: (
                self._start_playlist_harvest(i) if ok
                else self._show_playlist_dialog(i)
            ),
        )
        gdlg.Show()

    def _show_playlist_dialog(self, info: DownloadInfo) -> None:
        """Affiche le dialogue de sélection des entrées et enfile la sélection.

        Sauf si l'utilisateur a demandé à ne plus être consulté : la playlist
        part alors entière, directement en file.
        """
        from app.ui.playlist_dialog import NUMBER_ORIGINAL
        from app.core import settings as cfg

        # « Retour aux résultats » n'a de sens que si cette playlist vient d'une
        # recherche dont on a garde l'etat : sinon le bouton n'aurait nulle part
        # ou revenir.
        can_go_back = bool(self._search_snapshot) and info.url in self._search_playlist_urls

        default_num = self.settings.get("playlist_numbering", NUMBER_ORIGINAL)

        if self.settings.get("playlist_download_all", False):
            toutes = list(enumerate(info.playlist_entries, start=1))
            self._enqueue_playlist_entries(info, toutes, default_num)
            return

        with PlaylistDialog(self, info.title, info.playlist_entries,
                            default_numbering=default_num,
                            allow_back=can_go_back) as dlg:
            code = dlg.ShowModal()
            if code == RESULT_BACK:
                snapshot = self._search_snapshot
                self._search_playlist_urls.discard(info.url)
                self.set_status(_("Retour aux résultats de recherche."))
                wx.CallAfter(self._show_search_results,
                             snapshot["ctx"], snapshot["result"])
                return
            if code != wx.ID_OK:
                self.set_status(_("Téléchargement de playlist annulé."))
                return
            selected = dlg.get_selected_entries()
            numbering = dlg.get_numbering_mode()
            plus_jamais = dlg.always_download_all()

        # Mémoriser le choix de numérotation
        if numbering != default_num:
            self.settings["playlist_numbering"] = numbering
            cfg.save(self.settings)

        if plus_jamais:
            self.settings["playlist_download_all"] = True
            cfg.save(self.settings)
            speech.speak(
                _("Les prochaines playlists seront téléchargées entièrement, "
                  "sans confirmation."), interrupt=False)

        self._enqueue_playlist_entries(info, selected, numbering)

    def _enqueue_playlist_entries(self, info: DownloadInfo,
                                  entries: list[tuple[int, dict]],
                                  numbering: int) -> None:
        """Enfile des entrées de playlist déjà choisies.

        Partagé par la sélection manuelle et par le mode « tout télécharger
        sans demander » : les deux doivent numéroter et nommer les fichiers
        exactement pareil.
        """
        from app.ui.playlist_dialog import NUMBER_ORIGINAL, NUMBER_SEQUENTIAL

        options = info.playlist_options
        enfiles = 0
        for seq, (orig_idx, entry) in enumerate(entries, start=1):
            url = entry.get("url") or entry.get("webpage_url") or entry.get("id")
            if not url:
                continue
            if numbering == NUMBER_ORIGINAL:
                num = orig_idx
            elif numbering == NUMBER_SEQUENTIAL:
                num = seq
            else:
                num = None
            self._enqueue_url(url, **options, playlist_title=info.title,
                              playlist_number=num, announce=False,
                              title_hint=entry.get("title"))
            enfiles += 1

        self.set_status(
            _("{count} vidéo(s) de « {title} » ajoutée(s) à la file.")
            .format(count=enfiles, title=info.title))
        speech.speak(_("{count} vidéos ajoutées à la file.").format(count=enfiles))

    def _update_gauge(self, dl_id: str, percent: float) -> None:
        self._gauge_dl_id = dl_id
        self.gauge.SetValue(int(percent))
        title = self._dl_data.get(dl_id, {}).get("title") or self._dl_data.get(dl_id, {}).get("url", "")
        self.lbl_gauge_title.SetLabel(title)

    def _reset_gauge(self) -> None:
        # Si un autre download est encore actif, lui passer la gauge
        for dl_id, pct in self._progress.items():
            self._update_gauge(dl_id, pct)
            return
        self._gauge_dl_id = None
        self.gauge.SetValue(0)
        self.lbl_gauge_title.SetLabel("")

    def _on_list_select(self, event) -> None:
        dl_id = self.download_list.get_selected_id()
        if dl_id and dl_id in self._progress:
            self._update_gauge(dl_id, self._progress[dl_id])
        event.Skip()

    def _all_done(self) -> bool:
        """Retourne True si aucun téléchargement n'est en cours ou en attente."""
        count = self.download_list.count()
        done  = (self.download_list.count_by_status(STATUS_DONE)
                 + self.download_list.count_by_status(STATUS_ALREADY))
        return count > 0 and done >= count

    def _open_download_folder(self) -> None:
        folder = self.settings.get("download_folder", "")
        if folder:
            subprocess.Popen(["explorer", folder])

    # ------------------------------------------------------------------
    # Construction de l'interface
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._build_menubar()
        self._build_toolbar()
        self._build_main_panel()
        self._build_statusbar()

    def _build_menubar(self) -> None:
        mb = wx.MenuBar()

        # ---- Fichier ----
        file_menu = wx.Menu()
        self.mi_add = file_menu.Append(
            wx.ID_NEW, _("&Ajouter URL...\tCtrl+N"),
            _("Ajouter un ou plusieurs URLs à télécharger"),
        )
        self.mi_section = file_menu.Append(
            ID_ADD_SECTION, _("Télécharger un &extrait...\tCtrl+E"),
            _("Ne télécharger qu'un passage précis d'une vidéo, entre deux moments"),
        )
        self.mi_uge = file_menu.Append(
            ID_UGE, _("Extraction &guidée...\tCtrl+G"),
            _("Ouvrir le navigateur intégré pour détecter les médias sur n'importe quelle page"),
        )
        self.mi_login = file_menu.Append(
            ID_LOGIN, _("Se &connecter à un site..."),
            _("Ouvrir un navigateur pour se connecter à un site et sauvegarder les cookies"),
        )
        self.mi_subs = file_menu.Append(
            ID_SUBSCRIPTIONS, _("A&bonnements...\tCtrl+B"),
            _("Suivre des chaînes et des podcasts, et voir les nouveautés"),
        )
        self.mi_search = file_menu.Append(
            ID_SEARCH, _("&Rechercher...\tCtrl+F"),
            _("Rechercher des vidéos ou musiques sur YouTube, SoundCloud, etc."),
        )
        self.mi_import = file_menu.Append(
            ID_IMPORT_LIST, _("&Importer une liste d'URLs..."),
            _("Charger un fichier texte contenant une URL par ligne"),
        )
        file_menu.AppendSeparator()
        self.mi_open_folder = file_menu.Append(
            wx.ID_OPEN, _("&Ouvrir le dossier de destination\tCtrl+O"),
            _("Ouvrir le dossier de téléchargement dans l'Explorateur"),
        )
        file_menu.AppendSeparator()
        self.mi_prefs = file_menu.Append(
            wx.ID_PREFERENCES, _("&Préférences...\tCtrl+P"),
            _("Ouvrir les préférences"),
        )
        file_menu.AppendSeparator()
        self.mi_quit = file_menu.Append(
            wx.ID_EXIT, _("&Quitter\tAlt+F4"),
            _("Quitter DownAccess"),
        )
        mb.Append(file_menu, _("&Fichier"))

        # ---- Téléchargements ----
        dl_menu = wx.Menu()
        self.mi_start = dl_menu.Append(
            ID_START, _("Dé&marrer\tF5"),
            _("Démarrer les téléchargements en attente"),
        )
        dl_menu.Append(
            ID_QUEUE_STATUS, _("État de la &file...\tCtrl+I"),
            _("Combien de téléchargements tournent, attendent ou ont échoué"),
        )
        self.mi_pause = dl_menu.Append(
            ID_PAUSE, _("&Pause / Reprendre\tSpace"),
            _("Mettre en pause ou reprendre le téléchargement sélectionné"),
        )
        self.mi_cancel = dl_menu.Append(
            ID_CANCEL, _("Annu&ler\tDelete"),
            _("Supprimer le téléchargement sélectionné"),
        )
        dl_menu.Append(
            ID_CLEAR_ALL, _("&Vider la liste\tShift+Delete"),
            _("Annuler tous les téléchargements et vider la liste"),
        )
        dl_menu.Append(
            ID_CLEAR_DONE, _("Ret&irer les terminés\tCtrl+Delete"),
            _("Retirer de la liste les téléchargements terminés"),
        )
        dl_menu.Append(
            ID_SELECT_ALL, _("&Tout sélectionner\tCtrl+A"),
            _("Sélectionner tous les téléchargements de la liste"),
        )
        dl_menu.AppendSeparator()
        self.mi_retry = dl_menu.Append(
            ID_RETRY, _("&Réessayer\tF2"),
            _("Réessayer le téléchargement échoué sélectionné"),
        )
        dl_menu.AppendSeparator()
        self.mi_move_up = dl_menu.Append(
            ID_MOVE_UP, _("Mo&nter dans la file\tAlt+Up"),
            _("Déplacer l'item sélectionné vers le haut"),
        )
        self.mi_move_down = dl_menu.Append(
            ID_MOVE_DOWN, _("Descen&dre dans la file\tAlt+Down"),
            _("Déplacer l'item sélectionné vers le bas"),
        )
        dl_menu.AppendSeparator()
        self.mi_clip_toggle = dl_menu.AppendCheckItem(
            ID_CLIP_TOGGLE, _("&Surveiller le presse-papiers\tCtrl+Shift+V"),
            _("Détecter automatiquement les URLs copiées"),
        )
        self.mi_announce_toggle = dl_menu.AppendCheckItem(
            ID_ANNOUNCE_TOGGLE,
            _("&Annonces vocales des téléchargements\tCtrl+Shift+A"),
            _("Couper ou rétablir les annonces « Téléchargement démarré » et "
              "« Téléchargement terminé »"),
        )
        self.mi_announce_toggle.Check(
            self.settings.get("download_announcements", "always") != "never")
        dl_menu.AppendSeparator()
        self.mi_history = dl_menu.Append(
            ID_HISTORY, _("&Historique...\tCtrl+H"),
            _("Afficher l'historique des téléchargements"),
        )
        mb.Append(dl_menu, _("&Téléchargements"))

        # ---- Aide ----
        help_menu = wx.Menu()
        self.mi_user_guide = help_menu.Append(
            ID_USER_GUIDE, _("&Guide d'utilisation\tF1"),
            _("Ouvrir le guide d'utilisation dans le navigateur"),
        )
        self.mi_shortcuts = help_menu.Append(
            ID_SHORTCUTS, _("Raccourcis cla&vier"),
            _("Afficher la liste des raccourcis clavier"),
        )
        help_menu.AppendSeparator()
        self.mi_update_ydl = help_menu.Append(
            ID_UPDATE_YDL, _("Mettre à jour &yt-dlp"),
            _("Télécharger et installer la dernière version de yt-dlp"),
        )
        self.mi_update_app = help_menu.Append(
            ID_UPDATE_APP, _("Mettre à jour &DownAccess"),
            _("Vérifier et installer la dernière version de DownAccess"),
        )
        self.mi_contact = help_menu.Append(
            ID_CONTACT, _("&Contacter le support / Faire une suggestion"),
            _("Envoyer un message, une suggestion ou signaler un problème"),
        )
        self.mi_github = help_menu.Append(
            ID_GITHUB, _("Page Git&Hub du projet"),
            _("Ouvrir la page GitHub de DownAccess dans le navigateur"),
        )
        help_menu.AppendSeparator()
        self.mi_about = help_menu.Append(
            wx.ID_ABOUT, _("À &propos de DownAccess"),
            _("Informations sur DownAccess"),
        )
        mb.Append(help_menu, _("&Aide"))

        self.SetMenuBar(mb)

    def _build_toolbar(self) -> None:
        tb = self.CreateToolBar(wx.TB_HORIZONTAL | wx.TB_TEXT | wx.TB_NOICONS)
        tb.AddTool(wx.ID_NEW,  _("Ajouter URL"), wx.NullBitmap, shortHelp=_("Ajouter URL (Ctrl+N)"))
        tb.AddSeparator()
        tb.AddTool(ID_START,  _("Démarrer"),   wx.NullBitmap, shortHelp=_("Démarrer (F5)"))
        tb.AddTool(ID_PAUSE,  _("Pause"),      wx.NullBitmap, shortHelp=_("Pause/Reprendre (Espace)"))
        tb.AddTool(ID_CANCEL, _("Annuler"),    wx.NullBitmap, shortHelp=_("Annuler (Suppr)"))
        tb.Realize()

    def _build_main_panel(self) -> None:
        panel = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)

        # Message affiché quand la liste est vide.
        # TextCtrl read-only pour que NVDA lise directement le contenu au focus.
        self.lbl_empty = wx.TextCtrl(
            panel,
            value=_(
                "Aucun téléchargement pour le moment.\r\n\r\n"
                "Ajoutez une URL via le menu Fichier, collez-la depuis le "
                "presse-papiers, glissez-déposez du texte sur cette fenêtre, "
                "ou utilisez la recherche pour trouver des médias."
            ),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.BORDER_NONE,
        )
        self.lbl_empty.SetBackgroundColour(panel.GetBackgroundColour())
        # Le TextCtrl lecture seule capte Ctrl+V nativement (collage sans effet)
        # et empêche l'accélérateur global. On redirige Ctrl+V vers le collage
        # d'URL pour que la zone d'aide reste utilisable au clavier (NVDA).
        self.lbl_empty.Bind(wx.EVT_CHAR_HOOK, self._on_empty_char_hook)
        sizer.Add(self.lbl_empty, 1, wx.EXPAND | wx.ALL, 24)

        self.download_list = DownloadList(panel)
        sizer.Add(self.download_list, 1, wx.EXPAND | wx.ALL, 4)
        self.download_list.Hide()  # caché tant que la liste est vide
        # Menu contextuel (clic droit + touche Menu → accessible NVDA).
        self.download_list.Bind(wx.EVT_CONTEXT_MENU, self._on_list_context_menu)

        # Barre de progression native
        prog_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self.lbl_gauge_title = wx.StaticText(panel, label="", size=(220, -1),
                                             style=wx.ST_ELLIPSIZE_END)
        self.gauge = wx.Gauge(panel, range=100,
                              style=wx.GA_HORIZONTAL | wx.GA_SMOOTH,
                              name=_("Progression du téléchargement actif"))
        prog_sizer.Add(self.lbl_gauge_title, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        prog_sizer.Add(self.gauge, 1, wx.EXPAND | wx.ALL, 6)
        sizer.Add(prog_sizer, 0, wx.EXPAND)

        panel.SetSizer(sizer)

        # Glisser-déposer d'URLs (texte) sur la fenêtre principale.
        panel.SetDropTarget(_URLDropTarget(self._on_url_dropped))
        self.lbl_empty.SetDropTarget(_URLDropTarget(self._on_url_dropped))
        self.download_list.SetDropTarget(_URLDropTarget(self._on_url_dropped))

    def _build_statusbar(self) -> None:
        self.statusbar = self.CreateStatusBar(2)
        self.statusbar.SetStatusWidths([-1, 220])
        self.statusbar.SetStatusText(_("Prêt"), 0)
        self.statusbar.SetStatusText(_("0 téléchargement(s)"), 1)

    # ------------------------------------------------------------------
    # Liaison des événements
    # ------------------------------------------------------------------

    def _bind_events(self) -> None:
        self.Bind(wx.EVT_MENU, self._on_add_url,        id=wx.ID_NEW)
        self.Bind(wx.EVT_MENU, self._on_add_section,    id=ID_ADD_SECTION)
        self.Bind(wx.EVT_MENU, self._on_subscriptions,  id=ID_SUBSCRIPTIONS)
        self.Bind(wx.EVT_MENU, self._on_uge,            id=ID_UGE)
        self.Bind(wx.EVT_MENU, self._on_login,          id=ID_LOGIN)
        self.Bind(wx.EVT_MENU, self._on_search,         id=ID_SEARCH)
        self.Bind(wx.EVT_MENU, self._on_open_folder,    id=wx.ID_OPEN)
        self.Bind(wx.EVT_MENU, self._on_preferences,    id=wx.ID_PREFERENCES)
        self.Bind(wx.EVT_MENU, self._on_quit,           id=wx.ID_EXIT)
        self.Bind(wx.EVT_MENU, self._on_start,          id=ID_START)
        self.Bind(wx.EVT_MENU, self._on_pause,          id=ID_PAUSE)
        self.Bind(wx.EVT_MENU, self._on_cancel,         id=ID_CANCEL)
        self.Bind(wx.EVT_MENU, self._on_clear_all,      id=ID_CLEAR_ALL)
        self.Bind(wx.EVT_MENU, self._on_clear_done,     id=ID_CLEAR_DONE)
        self.Bind(wx.EVT_MENU, self._on_select_all,     id=ID_SELECT_ALL)
        self.Bind(wx.EVT_MENU, self._on_retry,          id=ID_RETRY)
        self.Bind(wx.EVT_MENU, self._on_move_up,        id=ID_MOVE_UP)
        self.Bind(wx.EVT_MENU, self._on_queue_status,   id=ID_QUEUE_STATUS)
        self.Bind(wx.EVT_MENU, self._on_move_down,      id=ID_MOVE_DOWN)
        self.Bind(wx.EVT_MENU, self._on_clip_toggle,    id=ID_CLIP_TOGGLE)
        self.Bind(wx.EVT_MENU, self._on_announce_toggle, id=ID_ANNOUNCE_TOGGLE)
        self.Bind(wx.EVT_MENU, self._on_shortcuts,      id=ID_SHORTCUTS)
        self.Bind(wx.EVT_MENU, self._on_update_ytdlp,   id=ID_UPDATE_YDL)
        self.Bind(wx.EVT_MENU, self._on_update_app,     id=ID_UPDATE_APP)
        self.Bind(wx.EVT_MENU, self._on_contact,        id=ID_CONTACT)
        self.Bind(wx.EVT_MENU, self._on_github,         id=ID_GITHUB)
        self.Bind(wx.EVT_MENU, self._on_user_guide,     id=ID_USER_GUIDE)
        self.Bind(wx.EVT_MENU, self._on_import_urls,    id=ID_IMPORT_LIST)
        self.Bind(wx.EVT_MENU, self._on_show_history,   id=ID_HISTORY)
        self.Bind(wx.EVT_MENU, self._on_about,          id=wx.ID_ABOUT)
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.download_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_list_select)
        # Ctrl+V global sur la fenêtre principale → coller URL directement
        accel = wx.AcceleratorTable([
            (wx.ACCEL_CTRL, ord("V"), wx.ID_PASTE),
            (wx.ACCEL_ALT, wx.WXK_UP,   ID_MOVE_UP),
            (wx.ACCEL_ALT, wx.WXK_DOWN, ID_MOVE_DOWN),
        ])
        self.SetAcceleratorTable(accel)
        self.Bind(wx.EVT_MENU, self._on_paste_url, id=wx.ID_PASTE)

    # ------------------------------------------------------------------
    # Gestionnaires d'événements
    # ------------------------------------------------------------------

    def _on_search(self, _event) -> None:
        with SearchDialog(self, site=self.settings.get("search_last_site", "")) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            if dlg.get_site_prefix() != self.settings.get("search_last_site"):
                self.settings["search_last_site"] = dlg.get_site_prefix()
                try:
                    cfg.save(self.settings)
                except Exception:
                    _log.exception("Site de recherche non memorise")
            ctx = {
                "query":       dlg.get_query(),
                "category":    dlg.get_category(),
                "cat_label":   dlg.get_category_label(),
                "site_prefix": dlg.get_site_prefix(),
                "site_label":  dlg.get_site_label(),
                "search_type": dlg.get_search_type(),
                "n":           dlg.get_n(),
            }
        self._start_search(ctx, page=1)

    def _start_search(self, ctx: dict, page: int) -> None:
        """Lance la récupération d'une page de résultats en arrière-plan."""
        if ctx["category"]:
            self.set_status(_("Chargement de la catégorie {category}…").format(
                category=ctx["cat_label"]))
            speech.speak(_("Chargement de {category} sur {site}…").format(
                category=ctx["cat_label"], site=ctx["site_label"]))
        else:
            self.set_status(_("Recherche en cours : {query}…").format(query=ctx["query"]))
            speech.speak(_("Recherche sur {site}…").format(site=ctx["site_label"]))

        import threading

        def fetch():
            try:
                result = self._fetch_results(ctx, page)
            except Exception as exc:
                result = {"error": str(exc)}
            wx.CallAfter(self._on_search_done, ctx, result)

        threading.Thread(target=fetch, daemon=True).start()

    def _fetch_results(self, ctx: dict, page: int) -> dict:
        """Récupère une page de résultats.

        APPELE DEPUIS UN THREAD DE TRAVAIL : aucun appel wx ici. Retourne
        ``{"entries", "page", "total_pages", "total_count"}``.
        """
        site = ctx["site_prefix"]
        n = ctx["n"]

        # france.tv / Arte : API HTTP dédiée (pas de préfixe de recherche yt-dlp).
        if site in ("francetv", "arte"):
            from app.core import i18n, site_search
            lang = i18n.get_current_language_code()
            if ctx["category"]:
                return site_search.browse(site, ctx["category"], n, lang, page)
            return site_search.search(site, ctx["query"], n, lang, page)

        # yt-dlp : pas de pagination native sur les recherches. On demande
        # n * page resultats et on ne garde que la tranche voulue. Le surcout
        # reste modere (extract_flat) et evite de dependre d'un curseur que
        # l'extracteur n'expose pas.
        wanted = n * page
        query = ctx["query"]
        if site == "ytsearch" and ctx["search_type"] in _YT_SEARCH_SP:
            # Filtre par type via la page de résultats YouTube (paramètre `sp`).
            import urllib.parse
            search_url = "https://www.youtube.com/results?" + urllib.parse.urlencode(
                {"search_query": query, "sp": _YT_SEARCH_SP[ctx["search_type"]]})
        else:
            search_url = f"{site}{wanted}:{query}"

        import yt_dlp
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
            "playlistend": wanted,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(search_url, download=False)
        entries = [e for e in (info.get("entries") or []) if e] if info else []
        for e in entries:
            e["_dl_type"] = _classify_search_entry(e, site)
        entries.sort(key=lambda e: _SEARCH_TYPE_ORDER.get(e.get("_dl_type", ""), 3))

        # Une page pleine laisse supposer qu'il en reste : on annonce une page
        # de plus que celle atteinte, sans pretendre connaitre le total (les
        # extracteurs ne le donnent pas).
        has_more = len(entries) >= wanted
        return {
            "entries": entries[(page - 1) * n:page * n],
            "page": page,
            "total_pages": page + 1 if has_more else page,
            "total_count": 0,
        }

    def _on_search_done(self, ctx: dict, result: dict) -> None:
        if "error" in result:
            self.set_status(_("Erreur lors de la recherche."))
            wx.MessageBox(
                _("Erreur de recherche :\n\n{error}").format(error=result["error"]),
                _("Erreur"), wx.OK | wx.ICON_ERROR,
            )
            return

        if not result.get("entries"):
            self.set_status(_("Aucun résultat trouvé."))
            speech.speak(_("Aucun résultat trouvé."))
            return

        self._show_search_results(ctx, result)

    def _show_search_results(self, ctx: dict, result: dict) -> None:
        """Ouvre les résultats et traite le retour (bouton Retour → recherche)."""
        site_label = ctx["site_label"]
        if ctx["category"]:
            site_label = _("{site} — {category}").format(
                site=site_label, category=ctx["cat_label"])

        with SearchResultsDialog(
            self, site_label, result["entries"],
            settings=self.settings,
            fetch_page=lambda p: self._fetch_results(ctx, p),
            page=result.get("page", 1),
            total_pages=result.get("total_pages", 1),
            total_count=result.get("total_count", 0),
            allow_back=True,
            paging_mode=self.settings.get("results_paging", "pages"),
        ) as dlg:
            code = dlg.ShowModal()
            if code == RESULT_BACK:
                # Retour au formulaire de recherche, sans rien enfiler.
                wx.CallAfter(self._on_search, None)
                return
            if code != wx.ID_OK:
                self.set_status(_("Recherche annulée."))
                self._search_snapshot = None
                return
            selected = dlg.get_selected_entries()
            fmt      = dlg.get_format()
            # Memorise l'etat exact pour pouvoir revenir ici depuis la
            # selection des videos d'une playlist.
            self._search_snapshot = {"ctx": ctx, "result": dlg.get_page_state()}

        site_prefix = ctx["site_prefix"]
        is_custom = site_prefix in ("francetv", "arte")
        enqueued = 0
        for entry in selected:
            url = entry.get("webpage_url") or entry.get("url") or ""
            # yt-dlp peut retourner un ID nu sans schéma en mode extract_flat
            if url and not url.startswith("http") and not url.startswith("francetv:"):
                ie_key = (entry.get("ie_key") or entry.get("extractor_key") or "").lower()
                vid_id = entry.get("id", "") or url
                if "youtube" in ie_key or not ie_key:
                    url = f"https://www.youtube.com/watch?v={vid_id}"
                else:
                    url = ""
            if not url:
                continue
            # Retenir les URL de playlist/chaîne issues de CETTE recherche : ce
            # sont les seules pour lesquelles « Retour aux résultats » a un sens
            # dans le dialogue de sélection des vidéos.
            if entry.get("_dl_type") in ("playlist", "channel"):
                self._search_playlist_urls.add(url)
            # Sites personnalisés : une vidéo unique passe par le choix de piste
            # audio (français / audiodescription) ; les collections (playlists)
            # suivent le flux normal (yt-dlp les développe en épisodes).
            if is_custom and entry.get("_dl_type") == "video":
                self._enqueue_with_audio_track_selection(url, fmt)
            else:
                self._enqueue_url(url, format_spec=fmt)
            enqueued += 1

        n = enqueued
        if n > 1:
            msg = _("{count} résultats ajoutés à la file.").format(count=n)
        else:
            msg = _("{count} résultat ajouté à la file.").format(count=n)
        self.set_status(msg)
        speech.speak(msg)

    def _on_uge(self, _event) -> None:
        # Dialogue d'explication à la première utilisation
        if not self.settings.get("_uge_intro_shown"):
            wx.MessageBox(
                _(
                    "L'extraction guidée ouvre une fenêtre de navigation "
                    "à côté de DownAccess.\n\n"
                    "Naviguez sur le site et lancez la vidéo dans cette fenêtre.\n"
                    "Les médias détectés apparaîtront dans la fenêtre DownAccess.\n\n"
                    "Vous pourrez ensuite les ajouter à la file de téléchargement.\n\n"
                    "Note : les contenus protégés par DRM (Netflix, Disney+, Prime Video…) "
                    "ne sont pas pris en charge."
                ),
                _("Extraction guidée — Comment ça marche"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            self.settings["_uge_intro_shown"] = True
            cfg.save(self.settings)

        dlg = UGEDialog(
            self,
            # Format par defaut des Preferences, comme tout ajout qui ne passe
            # pas par le dialogue. Sans ca, l'extraction guidee ajoutait
            # toujours en « auto » : l'utilisateur qui avait choisi MP3 se
            # voyait refuser une video M6 dont seul le son est accessible,
            # alors qu'il avait justement demande le son (rapport Seb, 0.2.1).
            on_add_url=lambda url, referer=None, cookies=None, skip_info=False:
                self._enqueue_url(url, self._default_format(), referer=referer,
                                  cookies=cookies, skip_info=skip_info),
        )
        dlg.Show()

    def _on_login(self, _event) -> None:
        # Dialogue d'explication à la première utilisation
        if not self.settings.get("_login_intro_shown"):
            wx.MessageBox(
                _(
                    "Cette fonction ouvre un navigateur dédié à DownAccess pour vous\n"
                    "connecter à un site (par exemple YouTube).\n\n"
                    "Vous restez connecté une fois pour toutes : les vidéos réservées aux\n"
                    "personnes connectées pourront alors être téléchargées. Si un\n"
                    "téléchargement nécessite une connexion, DownAccess vous proposera\n"
                    "aussi de vous connecter au moment voulu.\n\n"
                    "Note : les contenus protégés par DRM (Netflix, Disney+, Prime Video…) "
                    "ne sont pas pris en charge."
                ),
                _("Connexion à un site — Comment ça marche"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            self.settings["_login_intro_shown"] = True
            cfg.save(self.settings)

        dlg = LoginDialog(self)
        dlg.Show()

    def _on_add_section(self, _event) -> None:
        """Meme dialogue que l'ajout classique, avec les deux champs de decoupe."""
        default_fmt = self.settings.get("post_processing", "none")
        if default_fmt == "none":
            default_fmt = "auto"
        with AddUrlDialog(self, default_format=default_fmt,
                          default_subtitles=self.settings.get("auto_subtitles", False),
                          with_range=True) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            urls    = dlg.get_urls()
            fmt     = dlg.get_format_choice()
            subs    = dlg.get_subtitles()
            section = dlg.get_section()
        if fmt == FORMAT_MANUAL and len(urls) == 1:
            self._enqueue_with_format_selection(urls[0], subtitles_override=subs, section=section)
            return
        for url in urls:
            self._enqueue_url(url, fmt, subtitles_override=subs, section=section)

    def _on_add_url(self, _event) -> None:
        default_fmt = self.settings.get("post_processing", "none")
        if default_fmt == "none":
            default_fmt = "auto"
        default_subs = self.settings.get("auto_subtitles", False)
        with AddUrlDialog(self, default_format=default_fmt,
                          default_subtitles=default_subs) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            urls       = dlg.get_urls()
            fmt_choice = dlg.get_format_choice()
            subs       = dlg.get_subtitles()

        if fmt_choice == FORMAT_MANUAL and len(urls) == 1:
            self._enqueue_with_format_selection(urls[0], subtitles_override=subs)
        elif (len(urls) == 1 and fmt_choice not in (FORMAT_MANUAL, "subtitles_only")
              and is_custom_site_url(urls[0])):
            # Site personnalisé (france.tv, arte) : proposer la piste audio
            self._enqueue_with_audio_track_selection(urls[0], fmt_choice,
                                                     subtitles_override=subs)
        else:
            for url in urls:
                self._enqueue_url(url, fmt_choice, subtitles_override=subs)

    def _ask_video_or_playlist(self, url: str) -> str | None:
        """
        URL contenant vidéo + playlist → demander à l'utilisateur.
        Retourne l'URL (éventuellement nettoyée), ou None si annulé.
        """
        dlg = wx.MessageDialog(
            self,
            _(
                "Cette URL contient une vidéo et une playlist.\n\n"
                "Voulez-vous télécharger la playlist entière\n"
                "ou uniquement cette vidéo ?"
            ),
            _("Vidéo ou playlist ?"),
            wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION,
        )
        dlg.SetYesNoCancelLabels(_("La playlist"), _("La vidéo"), _("Annuler"))
        result = dlg.ShowModal()
        dlg.Destroy()

        if result == wx.ID_CANCEL:
            return None

        from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
        parsed = urlparse(url)
        params = parse_qs(parsed.query)

        if result == wx.ID_NO:
            # Vidéo seule → retirer le paramètre list= de l'URL
            params.pop("list", None)
            params.pop("index", None)
            clean_query = urlencode(params, doseq=True)
            return urlunparse(parsed._replace(query=clean_query))

        # Playlist → construire une URL playlist pure pour que yt-dlp
        # l'extraie comme playlist et non comme vidéo unique
        list_id = params.get("list", [None])[0]
        if list_id and "youtube" in (parsed.hostname or ""):
            return f"https://www.youtube.com/playlist?list={list_id}"
        return url

    def _enqueue_url(self, url: str, format_spec: str = "auto",
                     format_id: str | None = None,
                     audio_groups: list[list[str]] | None = None,
                     track_label: str | None = None,
                     prefetched_info=None,
                     referer: str | None = None,
                     cookies: str | None = None,
                     playlist_title: str | None = None,
                     playlist_number: int | None = None,
                     skip_info: bool = False,
                     subtitles_override: bool | None = None,
                     section: tuple[float, float] | None = None,
                     announce: bool = True,
                     title_hint: str | None = None,
                     use_cookies: bool = False) -> bool:
        """Ajoute une URL à la file et sa ligne dans la liste.

        `announce=False` pour un ajout en lot : enfiler une playlist de deux
        cents videos ferait sinon dire deux cents fois « Ajouté à la file »
        avant que l'utilisateur puisse faire quoi que ce soit. L'appelant
        annonce le total, une fois.
        """
        # Détection URL mixte vidéo + playlist (ex: YouTube watch?v=...&list=...)
        if not playlist_title and "list=" in url and ("watch?" in url or "/watch/" in url):
            url = self._ask_video_or_playlist(url)
            if url is None:
                return False

        # Une seule file même pendant la vérification yt-dlp : seul le
        # démarrage des workers est suspendu, pas l'affichage ni la sauvegarde.
        options = {
            "format_spec": format_spec, "format_id": format_id,
            "audio_groups": audio_groups, "referer": referer, "cookies": cookies,
            "playlist_title": playlist_title, "playlist_number": playlist_number,
            "skip_info": skip_info, "subtitles_override": subtitles_override,
            "section": section, "title_hint": title_hint, "use_cookies": use_cookies,
        }
        dl_id = self._queue.add(url, prefetched_info=prefetched_info, **options)
        self.download_list.add_item(dl_id, url, site="—",
                                    fmt=self._format_label(format_spec, track_label),
                                    select=announce)
        self._dl_data[dl_id] = dict(options, url=url, track_label=track_label, site="")
        self.set_count(self.download_list.count())
        if self._updater_running:
            self.set_status(_("URL en file d'attente — mise à jour yt-dlp en cours…"))
            if announce:
                speech.speak(
                    _("URL ajoutée. Le téléchargement démarrera après la mise à jour de yt-dlp."),
                    interrupt=False,
                )
            return True

        self.set_status(_("URL ajoutée : {url}").format(url=url))
        if announce:
            speech.speak(_("Ajouté à la file."), interrupt=False)
        return True

    def _enqueue_with_format_selection(self, url: str,
                                       subtitles_override: bool | None = None,
                                       section: tuple[float, float] | None = None) -> None:
        """Fetch info → FormatDialog → enqueue avec format_id."""
        self.set_status(_("Récupération des formats disponibles…"))
        speech.speak(_("Récupération des formats disponibles."))

        import threading
        from app.core.downloader import Downloader, DownloadError

        result = {"subs": subtitles_override, "section": section}

        def fetch():
            try:
                dl = Downloader(self.settings)
                # Choix manuel : l'utilisateur va designer lui-meme un format
                # dans la liste, donc aucune surprise possible s'il ne reste
                # que du son (M6 et ses videos verrouillees).
                info = dl.fetch_info("__fmt__", url, accept_audio_only=True)
                result["info"] = info
            except DownloadError as exc:
                result["error"] = str(exc)
            wx.CallAfter(self._on_formats_ready, url, result)

        threading.Thread(target=fetch, daemon=True).start()

    def _on_formats_ready(self, url: str, result: dict) -> None:
        subs = result.get("subs")
        if "error" in result:
            self.set_status(_("Impossible de récupérer les formats."))
            wx.MessageBox(
                _("Impossible de récupérer les formats :\n\n{error}").format(error=result["error"]),
                _("Erreur"), wx.OK | wx.ICON_ERROR,
            )
            return

        info = result.get("info")
        if not info:
            self.set_status(_("Aucune information disponible."))
            return

        formats = info.raw_formats if hasattr(info, "raw_formats") else []
        if not formats:
            # Pas de formats détaillés → enqueue en auto
            self._enqueue_url(url, "auto", subtitles_override=subs, section=result.get("section"))
            self.set_status(_("Formats non disponibles, téléchargement en qualité auto."))
            return

        with FormatDialog(self, info.title, formats) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                fmt_id = dlg.get_format_id()
                self._enqueue_url(url, "manual", format_id=fmt_id,
                                  subtitles_override=subs, section=result.get("section"))
            else:
                self.set_status(_("Sélection de format annulée."))

    def _enqueue_with_audio_track_selection(self, url: str, format_spec: str,
                                            subtitles_override: bool | None = None) -> None:
        """Site personnalisé : fetch info → AudioTrackDialog → enqueue avec piste."""
        self.set_status(_("Recherche des pistes audio disponibles…"))
        speech.speak(_("Recherche des pistes audio disponibles."))

        import threading
        from app.core.downloader import Downloader, DownloadError

        result = {"format_spec": format_spec, "subs": subtitles_override}

        def fetch():
            try:
                dl = Downloader(self.settings)
                info = dl.fetch_info("__tracks__", url)
                result["info"] = info
            except DownloadError as exc:
                result["error"] = str(exc)
            wx.CallAfter(self._on_audio_tracks_ready, url, result)

        threading.Thread(target=fetch, daemon=True).start()

    def _on_audio_tracks_ready(self, url: str, result: dict) -> None:
        format_spec = result.get("format_spec", "auto")
        subs = result.get("subs")

        if "error" in result:
            # Échec de l'extraction : laisser le worker réessayer normalement.
            self.set_status(_("Pistes audio non disponibles, téléchargement standard."))
            self._enqueue_url(url, format_spec, subtitles_override=subs)
            return

        info = result.get("info")
        # Playlist ou info absente → flux normal (périmètre : vidéo unique)
        if not info or getattr(info, "is_playlist", False):
            self._enqueue_url(url, format_spec, subtitles_override=subs)
            return

        formats = info.raw_formats if hasattr(info, "raw_formats") else []
        tracks = detect_audio_tracks(formats)
        if len(tracks) < 2:
            # Une seule piste (ou aucune détectée) : rien à demander.
            self._enqueue_url(url, format_spec, subtitles_override=subs)
            return

        # Sélection automatique selon la préférence Audiodescription : on évite
        # le dialogue quand le mode peut être satisfait. Repli sur le dialogue si
        # la ou les pistes voulues n'existent pas (ex. mode AD mais aucune AD).
        ad_mode = self.settings.get("audio_description_mode", "ask")
        if ad_mode != "ask":
            from app.core import i18n
            ui_lang = i18n.get_current_language_code()

            def _pick(lst):
                # Privilégie la langue de l'interface, sinon la première piste.
                lst = sorted(lst, key=lambda t: 0 if t.key.endswith(f"-{ui_lang}") else 1)
                return lst[0] if lst else None

            ad_tracks = [t for t in tracks if t.is_audio_description]
            std_tracks = [t for t in tracks if not t.is_audio_description]
            audio_only = format_spec in ("mp3", "m4a")

            groups: list[list[str]] | None = None
            label = None
            if ad_mode == "ad_only" and ad_tracks:
                t = _pick(ad_tracks)
                groups, label = [t.format_ids], t.label
            elif ad_mode == "original_only" and std_tracks:
                t = _pick(std_tracks)
                groups, label = [t.format_ids], t.label
            elif ad_mode == "original_and_ad" and ad_tracks:
                ad = _pick(ad_tracks)
                if audio_only or not std_tracks:
                    # Un fichier audio ne porte qu'une piste → AD seule.
                    groups, label = [ad.format_ids], ad.label
                else:
                    orig = _pick(std_tracks)
                    groups = [orig.format_ids, ad.format_ids]
                    label = f"{orig.label} + {ad.label}"

            if groups:
                self.set_status(
                    _("Piste audio sélectionnée automatiquement : {label}").format(label=label))
                speech.speak(
                    _("Piste audio sélectionnée automatiquement : {label}").format(label=label),
                    interrupt=False)
                self._enqueue_url(
                    url, format_spec,
                    audio_groups=groups,
                    track_label=label,
                    prefetched_info=info,
                    subtitles_override=subs,
                )
                return
            # Mode auto non satisfait (piste absente) → on retombe sur le dialogue.

        # Mode audio (mp3/m4a) : un fichier audio ne porte qu'une piste → choix
        # unique. Mode vidéo : multi-pistes (commutables dans le lecteur).
        single = format_spec in ("mp3", "m4a")
        with AudioTrackDialog(self, info.title, tracks, single_select=single) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                chosen = dlg.get_selected_tracks()
                # Toutes les pistes cochées vont dans UN seul fichier (multi-flux).
                self._enqueue_url(
                    url, format_spec,
                    audio_groups=[t.format_ids for t in chosen],
                    track_label=" + ".join(t.label for t in chosen),
                    prefetched_info=info,
                    subtitles_override=subs,
                )
            else:
                self.set_status(_("Choix de piste audio annulé."))
                wx.CallAfter(self.download_list.SetFocus)

    def _on_open_folder(self, _event) -> None:
        self._open_download_folder()

    def _on_preferences(self, _event) -> None:
        with SettingsDialog(self, self.settings) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.settings = dlg.get_settings()
                cfg.save(self.settings)
                self._queue._settings = self.settings
                # Un nouveau dossier peut debloquer une file retenue.
                if self._queue.retry_held():
                    self._held_timer.Stop()
                # Le reglage de conservation vient peut-etre de changer :
                # decocher doit effacer le fichier tout de suite, pas au
                # prochain evenement de file.
                self._save_queue_now()
                browser.set_preferred_browser(self.settings.get("browser_choice", "auto"))
                self.mi_announce_toggle.Check(
                    self.settings.get("download_announcements", "always") != "never")
                speech.speak(_("Préférences enregistrées."))
                if dlg.restart_requested():
                    self._restart_app()

    def _restart_app(self) -> None:
        if getattr(sys, "frozen", False):
            args = [sys.executable] + sys.argv[1:]
        else:
            args = [sys.executable] + sys.argv
        try:
            subprocess.Popen(args, close_fds=True)
        except Exception:
            _log.exception("Échec du redémarrage automatique")
        self.Close(force=True)

    def _on_quit(self, _event) -> None:
        self.Close()

    def _on_start(self, _event) -> None:
        # Pause anti-robot en cours : F5 reprend tout de suite.
        if self._queue.resume_bot_pause():
            texte = _("Pause levée : les téléchargements reprennent.")
            self.set_status(texte)
            speech.speak(texte)
            return
        if self._updater_running:
            texte = _("Vérification de la version yt-dlp…")
        else:
            self._queue.start()
            texte = _("En cours : {count}").format(count=self._queue.active_count)
            texte += ". " + _("En attente : {count}").format(count=self._queue.pending_count)
        self.set_status(texte)
        speech.speak(texte)

    # Statuts d'un element que la file fait encore avancer : le retirer de la
    # liste doit aussi l'annuler, sinon il continue en arriere-plan, invisible.
    # (Avant 0.2.4, seuls « En cours » et « En attente » etaient annules : un
    # element en Preparation, en Pause ou en Traitement survivait au retrait.)
    _UNFINISHED = (STATUS_PENDING, STATUS_PREPARING, STATUS_ACTIVE,
                   STATUS_PAUSED, STATUS_PROCESSING)

    def _on_select_all(self, _event) -> None:
        # Ctrl+A dans un champ texte de la fenetre garde son sens habituel.
        focus = wx.Window.FindFocus()
        if isinstance(focus, wx.TextCtrl):
            focus.SelectAll()
            return
        n = self.download_list.select_all()
        self.download_list.SetFocus()
        texte = _("{count} téléchargements sélectionnés.").format(count=n)
        self.set_status(texte)
        speech.speak(texte)

    def _on_pause(self, _event) -> None:
        ids = self.download_list.get_selected_ids()
        if not ids:
            speech.speak(_("Aucun téléchargement sélectionné."))
            return
        if len(ids) > 1:
            self._pause_many(ids)
            return
        dl_id = ids[0]
        if not self._queue.is_active(dl_id):
            self.set_status(_("Ce téléchargement n'est pas en cours."))
            speech.speak(_("Ce téléchargement n'est pas en cours."))
            return
        if self._queue.is_paused(dl_id):
            self._queue.resume(dl_id)
            self.download_list.set_status(dl_id, STATUS_ACTIVE)
            speech.speak(_("Téléchargement repris."))
            self.set_status(_("Téléchargement repris."))
        else:
            self._queue.pause(dl_id)
            self.download_list.set_status(dl_id, STATUS_PAUSED)
            speech.speak(_("Téléchargement mis en pause."))
            self.set_status(_("Téléchargement mis en pause."))

    def _pause_many(self, ids: list[str]) -> None:
        """Espace sur plusieurs elements : une touche, un etat coherent.
        S'il en tourne au moins un, tous passent en pause ; s'ils sont tous
        deja en pause, tous reprennent."""
        actifs = [i for i in ids if self._queue.is_active(i)]
        if not actifs:
            texte = _("Aucun des téléchargements sélectionnés n'est en cours.")
        elif any(not self._queue.is_paused(i) for i in actifs):
            for i in actifs:
                self._queue.pause(i)
                self.download_list.set_status(i, STATUS_PAUSED)
            texte = _("{count} téléchargements mis en pause.").format(count=len(actifs))
        else:
            for i in actifs:
                self._queue.resume(i)
                self.download_list.set_status(i, STATUS_ACTIVE)
            texte = _("{count} téléchargements repris.").format(count=len(actifs))
        self.set_status(texte)
        speech.speak(texte)

    def _forget_items(self, ids) -> None:
        """Retire des elements de la liste et oublie leur etat."""
        self.download_list.remove_ids(ids)
        for dl_id in ids:
            self._progress.pop(dl_id, None)
            self._dl_data.pop(dl_id, None)
        if self._gauge_dl_id in ids:
            self._reset_gauge()
        self.set_count(self.download_list.count())

    def _on_cancel(self, _event) -> None:
        ids = self.download_list.get_selected_ids()
        if not ids:
            self.set_status(_("Aucun téléchargement sélectionné."))
            return
        en_cours = [i for i in ids
                    if self.download_list.get_status(i) in self._UNFINISHED]
        if en_cours:
            if len(ids) == 1:
                question = _("Annuler ce téléchargement ?")
            else:
                question = _("{count} téléchargements sont en cours ou en attente.\n\n"
                             "Les annuler et retirer les {total} éléments sélectionnés ?"
                             ).format(count=len(en_cours), total=len(ids))
            if wx.MessageBox(question, _("Confirmer l'annulation"),
                             wx.YES_NO | wx.ICON_QUESTION) != wx.YES:
                return
            for dl_id in en_cours:
                self._queue.cancel(dl_id)
        self._forget_items(ids)
        if len(ids) == 1:
            self.set_status(_("Téléchargement supprimé de la liste."))
            speech.speak(_("Supprimé."))
        else:
            texte = _("{count} éléments retirés de la liste.").format(count=len(ids))
            self.set_status(texte)
            speech.speak(texte)

    def _on_clear_done(self, _event) -> None:
        """Retire les telechargements termines. Rien n'est annule et les
        fichiers restent sur le disque : pas de confirmation."""
        ids = [i for i in self.download_list.get_all_ids()
               if self.download_list.get_status(i) in (STATUS_DONE, STATUS_ALREADY)]
        if not ids:
            texte = _("Aucun téléchargement terminé dans la liste.")
        else:
            self._forget_items(ids)
            texte = _("{count} téléchargements terminés retirés de la liste.").format(
                count=len(ids))
        self.set_status(texte)
        speech.speak(texte)

    def _on_clear_all(self, _event) -> None:
        if self.download_list.count() == 0:
            self.set_status(_("La liste est déjà vide."))
            return
        # Vérifier s'il y a des téléchargements en cours
        unfinished = sum(self.download_list.count_by_status(s) for s in self._UNFINISHED)
        if unfinished:
            msg = _("Il y a {count} téléchargement(s) en cours ou en attente.\n\nTout annuler et vider la liste ?").format(
                count=unfinished
            )
        else:
            msg = _("Vider toute la liste ?")
        if wx.MessageBox(msg, _("Confirmer"), wx.YES_NO | wx.ICON_QUESTION) != wx.YES:
            return
        # Annuler tous les téléchargements actifs
        for dl_id in self.download_list.get_all_ids():
            self._queue.cancel(dl_id)
        self.download_list.clear_all()
        self._progress.clear()
        self._dl_data.clear()
        self._reset_gauge()
        self.set_count(0)
        self.set_status(_("Liste vidée."))
        speech.speak(_("Liste vidée."))

    def _on_retry(self, _event) -> None:
        ids = self.download_list.get_selected_ids()
        if not ids:
            self.set_status(_("Aucun téléchargement sélectionné."))
            return
        if len(ids) == 1:
            if self.download_list.get_status(ids[0]) != STATUS_ERROR:
                texte = _("Aucun téléchargement en erreur dans la sélection.")
                self.set_status(texte)
                speech.speak(texte)
                return
            if self._retry_one(ids[0]):
                self.set_status(_("Téléchargement relancé."))
            else:
                self.set_status(_("Impossible de réessayer : données introuvables."))
            return
        # Plusieurs : seuls les echecs repartent. Apres un Ctrl+A, relancer
        # aussi les termines ou les en-cours serait un piege. C'est le geste
        # de Brad apres son disque debranche : Ctrl+A puis F2.
        echecs = [i for i in ids
                  if self.download_list.get_status(i) == STATUS_ERROR]
        relances = sum(1 for i in echecs if self._retry_one(i, announce=False))
        if relances:
            texte = _("{count} téléchargements relancés.").format(count=relances)
        else:
            texte = _("Aucun téléchargement en erreur dans la sélection.")
        self.set_status(texte)
        speech.speak(texte)

    def _retry_one(self, dl_id: str, announce: bool = True) -> bool:
        """Retire l'element et le remet en file. Faux sans donnees."""
        data = self._dl_data.get(dl_id)
        if not data:
            return False
        self._forget_items([dl_id])
        self._enqueue_url(data["url"], data.get("format_spec", "auto"),
                          announce=announce, **_retry_options(data))
        return True

    def _on_move_up(self, _event) -> None:
        self._move_in_queue(-1)

    def _on_move_down(self, _event) -> None:
        self._move_in_queue(+1)

    def _move_in_queue(self, sens: int) -> None:
        """Échange le téléchargement sélectionné avec son voisin DANS LA FILE.

        La liste mêle terminés, en cours et en attente ; la file, elle, ne
        contient que les attentes. Échanger avec la ligne voisine de la liste
        (ancien comportement) désaccordait les deux : la ligne bougeait à
        l'écran, mais l'ordre réel des téléchargements n'était plus celui
        affiché (rapport de Brad, 2026-11-09). On échange donc la ligne avec
        celle du voisin réel dans la file.
        """
        dl_id = self.download_list.get_selected_id()
        if dl_id is None:
            return
        attente = [p["id"] for p in self._queue.get_state()["pending"]]
        voisin = None
        if dl_id in attente:
            j = attente.index(dl_id) + sens
            if 0 <= j < len(attente):
                voisin = attente[j]
        moved = (self._queue.move_up(dl_id) if sens < 0
                 else self._queue.move_down(dl_id))
        if moved and voisin is not None:
            self.download_list.swap_items(dl_id, voisin)
            speech.speak(_("Déplacé vers le haut.") if sens < 0
                         else _("Déplacé vers le bas."), interrupt=False)
        elif dl_id not in attente:
            speech.speak(_("Seuls les téléchargements en attente se déplacent."),
                         interrupt=False)
        else:
            speech.speak(_("Impossible de déplacer."), interrupt=False)

    def _queue_status_text(self) -> str:
        """Résumé de la file pour Ctrl+I (demande de Brad, 2026-11-09 : savoir
        ce qui tourne, ce qui attend, combien à la fois)."""
        liste = self.download_list
        etat = self._queue.get_state()
        lignes = [_("En cours : {count}").format(count=len(etat["active"]))]
        for a in etat["active"]:
            titre = ""
            idx = liste._items.get(a["id"])
            if idx is not None:
                titre = liste.GetItemText(idx, 0)
            titre = titre or a["url"]
            pct = self._progress.get(a["id"])
            if pct:
                lignes.append(_("  - {title} ({percent} %)").format(
                    title=titre, percent=int(pct)))
            else:
                lignes.append(_("  - {title} (analyse)").format(title=titre))
        lignes.append(_("En attente : {count}").format(count=len(etat["pending"])))
        lignes.append(_("Terminés : {done}, déjà présents : {already}, "
                        "en erreur : {error}").format(
            done=liste.count_by_status(STATUS_DONE),
            already=liste.count_by_status(STATUS_ALREADY),
            error=liste.count_by_status(STATUS_ERROR)))
        lignes.append("")
        if self._queue.is_bot_paused:
            minutes = max(1, round(self._queue.bot_pause_remaining / 60))
            lignes.append(_("Pause anti-robot : reprise dans {count} minutes. "
                            "F5 reprend tout de suite.").format(count=minutes))
        elif self._queue.is_probing:
            lignes.append(_("Après la pause anti-robot, un seul téléchargement "
                            "à la fois, le temps de vérifier que le site "
                            "répond de nouveau."))
        else:
            lignes.append(_("Téléchargements simultanés : {count}").format(
                count=self._queue.max_concurrent))
        delai = int(self._queue.start_delay)
        if delai:
            lignes.append(_("Délai entre deux téléchargements : {count} secondes")
                          .format(count=delai))
        return "\n".join(lignes)

    def _on_queue_status(self, _event) -> None:
        dlg = wx.MessageDialog(self, self._queue_status_text(),
                               _("État de la file — DownAccess"),
                               wx.OK | wx.ICON_INFORMATION)
        dlg.ShowModal()
        dlg.Destroy()
        wx.CallAfter(self.download_list.SetFocus)

    def _on_import_urls(self, _event) -> None:
        """Importe un fichier texte contenant des URLs (une par ligne)."""
        with wx.FileDialog(
            self,
            _("Importer une liste d'URLs"),
            wildcard=_("Fichiers texte (*.txt)|*.txt|Tous les fichiers|*"),
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError as exc:
            wx.MessageBox(
                _("Impossible de lire le fichier :\n{error}").format(error=exc),
                _("Erreur de lecture"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return
        self._on_url_dropped(content)

    def _on_url_dropped(self, text: str) -> None:
        """Glisser-déposer de texte : extrait les URLs et ouvre AddUrlDialog pré-rempli."""
        urls = [u for u in _URL_RE.findall(text or "") if not _is_bare_domain(u)]
        if not urls:
            wx.MessageBox(
                _("Le texte déposé ne contient aucune URL valide."),
                _("Aucune URL détectée"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return

        default_fmt = self.settings.get("post_processing", "none")
        if default_fmt == "none":
            default_fmt = "auto"
        default_subs = self.settings.get("auto_subtitles", False)
        with AddUrlDialog(
            self,
            default_format=default_fmt,
            initial_urls="\n".join(urls),
            default_subtitles=default_subs,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            picked     = dlg.get_urls()
            fmt_choice = dlg.get_format_choice()
            subs       = dlg.get_subtitles()

        if fmt_choice == FORMAT_MANUAL and len(picked) == 1:
            self._enqueue_with_format_selection(picked[0], subtitles_override=subs)
        else:
            for url in picked:
                self._enqueue_url(url, fmt_choice, subtitles_override=subs)

    def _on_empty_char_hook(self, event) -> None:
        """Redirige Ctrl+V depuis la zone d'aide (TextCtrl lecture seule) vers le
        collage d'URL — sinon le contrôle natif l'avale sans rien faire."""
        if event.ControlDown() and not event.AltDown() and event.GetKeyCode() == ord("V"):
            self._on_paste_url(None)
            return  # ne pas Skip : le TextCtrl ne traite pas la touche
        event.Skip()

    def _default_format(self) -> str:
        """Format à appliquer aux ajouts qui NE passent pas par le dialogue
        (Ctrl+V, surveillance du presse-papiers) : le « Format par défaut » des
        Préférences. Replie l'ancien code « none » sur « auto »."""
        fmt = self.settings.get("post_processing", "auto")
        return "auto" if fmt == "none" else fmt

    def _on_paste_url(self, _event) -> None:
        """Ctrl+V global : colle l'URL du presse-papiers sans ouvrir de dialogue."""
        urls = _urls_from_clipboard()
        if not urls:
            self.set_status(_("Aucune URL valide dans le presse-papiers."))
            speech.speak(_("Aucune URL dans le presse-papiers."))
            return
        default_fmt = self._default_format()
        n = 0
        for url in urls:
            if _is_bare_domain(url):
                continue
            if is_custom_site_url(url):
                # La mise en file dépend encore du choix de piste.
                self._enqueue_with_audio_track_selection(url, default_fmt)
            elif self._enqueue_url(url, default_fmt, announce=False):
                n += 1
        if n > 1:
            msg = _("{count} URLs ajoutées depuis le presse-papiers.").format(count=n)
        elif n:
            msg = _("{count} URL ajoutée depuis le presse-papiers.").format(count=n)
        elif all(_is_bare_domain(url) for url in urls):
            msg = _("Aucune URL valide dans le presse-papiers.")
        else:
            return
        self.set_status(msg)
        speech.speak(msg)

    def _on_clip_toggle(self, _event) -> None:
        """Active/désactive la surveillance du presse-papiers."""
        active = self.mi_clip_toggle.IsChecked()
        self.settings["clipboard_monitor"] = active
        cfg.save(self.settings)
        if active:
            self._clip_seen.clear()
            self._clip_last = _clipboard_text()
            self._clip_timer.Start(1500)
            speech.speak(_("Surveillance du presse-papiers activée."))
            self.set_status(_("Surveillance du presse-papiers activée."))
        else:
            self._clip_timer.Stop()
            speech.speak(_("Surveillance du presse-papiers désactivée."))
            self.set_status(_("Surveillance du presse-papiers désactivée."))

    def _on_announce_toggle(self, _event) -> None:
        """Coupe ou rétablit les annonces de téléchargement (demande de Seb).

        La confirmation est toujours dite, même en coupant : c'est la réponse
        à une touche, pas une annonce de téléchargement.
        """
        active = cfg.toggle_download_announcements(self.settings)
        cfg.save(self.settings)
        self.mi_announce_toggle.Check(active)
        if active:
            texte = _("Annonces de téléchargement activées.")
        else:
            texte = _("Annonces de téléchargement désactivées.")
        speech.speak(texte)
        self.set_status(texte)

    def _on_clip_tick(self, _event) -> None:
        """Appelé toutes les 1,5 s — vérifie si une nouvelle URL a été copiée."""
        text = _clipboard_text()
        if text == self._clip_last:
            return
        self._clip_last = text
        urls = _URL_RE.findall(text)
        new_urls = [u for u in dict.fromkeys(urls) if u not in self._clip_seen]
        default_fmt = self._default_format()
        for url in new_urls:
            self._clip_seen.add(url)
            if _is_bare_domain(url):
                continue
            if is_custom_site_url(url):
                self._enqueue_with_audio_track_selection(url, default_fmt)
                continue
            if not self._enqueue_url(url, default_fmt, announce=False):
                continue
            msg = _("URL détectée et ajoutée : {url}").format(url=url)
            self.set_status(msg)
            speech.speak(msg)

    def _on_shortcuts(self, _event) -> None:
        msg = _(
            "F1               Ouvrir le guide d'utilisation\n"
            "Ctrl+N           Ajouter URL(s)\n"
            "Ctrl+E           Télécharger un extrait\n"
            "Ctrl+B           Abonnements (chaînes et podcasts)\n"
            "Ctrl+F           Rechercher (YouTube, SoundCloud...)\n"
            "Ctrl+G           Extraction guidée (navigateur intégré)\n"
            "Ctrl+V           Coller URL depuis le presse-papiers\n"
            "Ctrl+Shift+V     Activer/désactiver la surveillance du presse-papiers\n"
            "Ctrl+Shift+A     Couper/rétablir les annonces de téléchargement\n"
            "Ctrl+H           Afficher l'historique\n"
            "F5               Démarrer la file\n"
            "Ctrl+I           État de la file\n"
            "Espace           Pause / Reprendre\n"
            "Suppr            Supprimer de la liste\n"
            "Maj+Suppr        Vider toute la liste\n"
            "Ctrl+Suppr       Retirer les téléchargements terminés\n"
            "Ctrl+A           Tout sélectionner\n"
            "F2               Réessayer\n"
            "Alt+Haut         Monter dans la file\n"
            "Alt+Bas          Descendre dans la file\n"
            "Ctrl+O           Ouvrir le dossier de destination\n"
            "Ctrl+P           Préférences\n"
            "Alt+F4           Quitter"
        )
        dlg = wx.Dialog(self, title=_("Raccourcis clavier"), size=(450, 400))
        sizer = wx.BoxSizer(wx.VERTICAL)
        txt = wx.TextCtrl(dlg, value=msg, style=wx.TE_MULTILINE | wx.TE_READONLY)
        sizer.Add(txt, 1, wx.EXPAND | wx.ALL, 10)
        btn = wx.Button(dlg, wx.ID_CLOSE, _("Fermer"))
        btn.Bind(wx.EVT_BUTTON, lambda e: dlg.EndModal(wx.ID_CLOSE))
        sizer.Add(btn, 0, wx.ALIGN_CENTER | wx.BOTTOM, 10)
        dlg.SetSizer(sizer)
        txt.SetInsertionPoint(0)
        txt.SetFocus()
        dlg.ShowModal()
        dlg.Destroy()

    def _on_update_app(self, _event) -> None:
        self.mi_update_app.Enable(False)
        self.set_status(_("Vérification de la mise à jour DownAccess…"))
        speech.speak(_("Vérification de la mise à jour."))
        app_updater.check_for_update(
            on_done=lambda status, info, notes: wx.CallAfter(self._on_app_update_checked, status, info, notes)
        )

    def _on_app_update_checked(self, status: str, info: str, release_notes: str = "") -> None:
        self.mi_update_app.Enable(True)
        update_started = False
        if status == "up_to_date":
            msg = _("DownAccess est à jour. Version {version}.").format(version=info)
            self.set_status(msg)
            wx.MessageBox(
                _("Vous utilisez déjà la dernière version de DownAccess.\n\nVersion actuelle : {version}").format(version=info),
                _("Aucune mise à jour disponible"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
        elif status == "update_available":
            dlg = UpdateDialog(self, new_version=info, release_notes=release_notes)
            if dlg.ShowModal() == wx.ID_OK:
                self.mi_update_app.Enable(False)
                self._app_dl_progress_dlg = _AppDownloadDialog(self, info)
                self._app_dl_progress_dlg.Show()
                self._app_dl_progress_dlg.Raise()
                self._app_dl_progress_dlg.focus_gauge()
                update_started = True
                cancel_handler = app_updater.download_and_install(
                    new_version=info,
                    on_progress=lambda pct, eta=None: wx.CallAfter(self._on_app_dl_progress, pct, eta),
                    on_error=lambda msg: wx.CallAfter(self._on_app_dl_error, msg),
                    on_cancel=lambda: wx.CallAfter(self._on_app_dl_cancelled),
                    on_quit=lambda: wx.CallAfter(self.Close),
                )
                self._app_dl_progress_dlg.set_cancel_handler(cancel_handler)
            else:
                self.set_status(_("Mise à jour DownAccess {version} reportée.").format(version=info))
            dlg.Destroy()
        elif status == "error":
            msg = _("Impossible de vérifier la mise à jour.")
            self.set_status(msg)
            speech.speak(msg)
            wx.MessageBox(
                _("Impossible de vérifier la mise à jour.\n\n{error}\n\nVérifiez votre connexion et réessayez.").format(error=info),
                _("Erreur de vérification"),
                wx.OK | wx.ICON_ERROR,
                self,
            )
        # Ne pas voler le focus au dialogue de progression s'il vient d'ouvrir
        if not update_started:
            wx.CallAfter(self.download_list.SetFocus)

    def _on_app_dl_progress(self, percent: float, eta_seconds: int | None = None) -> None:
        self.set_status(_("Téléchargement de la mise à jour… {percent} %").format(percent=int(percent)))
        if hasattr(self, "_app_dl_progress_dlg") and self._app_dl_progress_dlg:
            self._app_dl_progress_dlg.update(percent)
            if percent < 100:
                self._app_dl_progress_dlg.set_eta(eta_seconds)

    def _on_app_dl_error(self, message: str) -> None:
        self.mi_update_app.Enable(True)
        if hasattr(self, "_app_dl_progress_dlg") and self._app_dl_progress_dlg:
            self._app_dl_progress_dlg.Destroy()
            self._app_dl_progress_dlg = None
        self.set_status(_("Erreur lors du téléchargement de la mise à jour."))
        wx.MessageBox(
            _("Impossible de télécharger la mise à jour :\n\n{error}").format(error=message),
            _("Erreur de mise à jour"), wx.OK | wx.ICON_ERROR, self,
        )

    def _on_app_dl_cancelled(self) -> None:
        """Le téléchargement de la mise à jour a été annulé par l'utilisateur :
        le thread a arrêté et nettoyé le fichier partiel. On ferme le dialogue
        de progression et on réactive l'option de mise à jour du menu."""
        self.mi_update_app.Enable(True)
        if hasattr(self, "_app_dl_progress_dlg") and self._app_dl_progress_dlg:
            self._app_dl_progress_dlg.Destroy()
            self._app_dl_progress_dlg = None
        self.set_status(_("Mise à jour annulée."))
        speech.speak(_("Mise à jour annulée."))
        wx.CallAfter(self.download_list.SetFocus)

    def check_app_update_at_startup(self) -> None:
        """Vérification silencieuse au démarrage — annonce seulement si mise à jour dispo."""
        def _on_done(status, info, notes):
            if status == "update_available":
                wx.CallAfter(self._on_app_update_checked, status, info, notes)
        app_updater.check_for_update(on_done=_on_done)

    def check_announcement_at_startup(self) -> None:
        """Vérification silencieuse d'une annonce serveur au démarrage."""
        install_id = self.settings.get("install_id", "")
        if not install_id:
            install_id = uuid.uuid4().hex
            self.settings["install_id"] = install_id
            cfg.save(self.settings)
        announce.check_announcement(
            install_id,
            on_done=lambda ann: wx.CallAfter(self._on_announcement_received, ann),
        )

    def _on_announcement_received(self, ann: dict | None) -> None:
        """Affiche l'annonce (si non vue), puis enchaine la verif MAJ."""
        try:
            if not ann:
                return
            title = ann.get("title") or APP_NAME
            body = ann.get("body") or ""
            if not body:
                return
            ann_id = ann.get("id") or ""
            mode = ann.get("mode") or "every"

            if mode == "once" and ann_id in self.settings.get("seen_announcements", []):
                return

            # /announce/check renvoie le lien comme objet imbrique {label, url}
            # (deja localise par le backend), ou null. Pas de champs plats.
            link = ann.get("link") or {}
            link_url = link.get("url") or ""
            if link_url:
                # Annonce « interactive » : dialogue avec bouton lien + /click.
                iid = self.settings.get("install_id", "")
                dlg = AnnouncementDialog(
                    self, title=title, body=body,
                    link_label=link.get("label") or "",
                    link_url=link_url,
                    on_link=(lambda: announce.click_announcement(iid, ann_id)) if ann_id else None,
                )
                dlg.ShowModal()
                dlg.Destroy()
            else:
                icon = wx.ICON_WARNING if ann.get("style") == "warning" else wx.ICON_INFORMATION
                wx.MessageBox(body, title, wx.OK | icon, self)

            if mode == "once" and ann_id:
                seen = self.settings.setdefault("seen_announcements", [])
                if ann_id not in seen:
                    seen.append(ann_id)
                    cfg.save(self.settings)
            if ann_id:
                announce.ack_announcement(self.settings.get("install_id", ""), ann_id)
        finally:
            # Quoi qu'il arrive (annonce affichee, deja vue, ou aucune), on
            # enchaine la verif MAJ — jamais avant la fermeture de l'annonce.
            self.check_app_update_at_startup()

    def _on_update_ytdlp(self, _event) -> None:
        if self._updater_running:
            return
        self._updater_running = True
        self._queue.set_updating(True)
        self.set_status(_("Vérification de la version yt-dlp…"))
        speech.speak(_("Vérification en cours."))
        self.mi_update_ydl.Enable(False)

        updater.check_and_update(
            on_done=lambda status, info: wx.CallAfter(
                self.on_ytdlp_update_done, status, info, from_menu=True
            )
        )

    def _on_contact(self, _event) -> None:
        def _save_email(email: str) -> None:
            self.settings["user_email"] = email
            from app.core import settings as cfg
            cfg.save(self.settings)

        dlg = ContactDialog(
            self,
            saved_email=self.settings.get("user_email", ""),
            on_email_saved=_save_email,
        )
        dlg.ShowModal()
        dlg.Destroy()

    def _on_github(self, _event) -> None:
        wx.LaunchDefaultBrowser("https://github.com/math65/downaccess")

    def _on_user_guide(self, _event) -> None:
        """Ouvre le guide d'utilisation (HTML embarqué) dans le navigateur.

        Choisit la langue selon l'UI courante, avec repli sur le français.
        Le navigateur + lecteur d'écran assurent une lecture accessible (la
        règle a11y du projet déconseille WebView2 embarqué pour ce contenu).
        """
        lang = i18n.get_current_language_code()
        docs = _docs_dir()
        for path in (docs / f"guide.{lang}.html", docs / "guide.fr.html"):
            if path.exists():
                wx.LaunchDefaultBrowser(path.as_uri())
                return
        wx.MessageBox(
            _("Le guide d'utilisation est introuvable."),
            _("Guide d'utilisation"),
            wx.OK | wx.ICON_ERROR, self,
        )

    def _on_about(self, _event) -> None:
        wx.MessageBox(
            _(
                "DownAccess\n\n"
                "Téléchargeur vidéo/audio Windows,\n"
                "entièrement accessible avec NVDA.\n\n"
                "Propulsé par yt-dlp et ffmpeg."
            ),
            _("À propos de DownAccess"),
            wx.OK | wx.ICON_INFORMATION,
        )

    # ------------------------------------------------------------------
    # Conservation de la file (queue.json)
    # ------------------------------------------------------------------

    #: Delai de regroupement des ecritures. Assez court pour qu'une fermeture
    #: brutale ne perde qu'une seconde de file, assez long pour qu'enfiler une
    #: playlist entiere n'ecrive pas le fichier a chaque ligne.
    _QUEUE_SAVE_DELAY_MS = 800

    def _on_queue_changed(self) -> None:
        """La file a changé : programmer son écriture.

        Appelée depuis n'importe quel thread (les workers de téléchargement
        signalent ici leur fin), d'où le passage par `wx.CallAfter`.
        """
        # Avant le test du gel : c'est ce signal qui annonce la file vide, donc
        # le moment du bilan des echecs. L'echec lui-meme arrive par le meme
        # canal juste avant (`_post` puis `_finish`) : l'ordre est garanti.
        wx.CallAfter(self._flush_failures_if_idle)
        if self._queue_save_frozen:
            return
        wx.CallAfter(self._schedule_queue_save)

    def _schedule_queue_save(self) -> None:
        """Thread principal : arme le minuteur d'écriture s'il ne l'est pas."""
        if self._queue_save_frozen:
            return
        if self._queue_save_timer is not None and self._queue_save_timer.IsRunning():
            return          # une ecriture est deja prevue, elle prendra tout
        self._queue_save_timer = wx.CallLater(self._QUEUE_SAVE_DELAY_MS,
                                              self._save_queue_now)

    def _save_queue_now(self, clean_exit: bool = False) -> bool:
        """Écrit la file conservée. Ne lève jamais : rien ici ne doit
        interrompre un téléchargement ni empêcher la fermeture.

        `clean_exit` : appel de fermeture normale. Il remet à zéro le décompte
        des reprises, qui ne doit mesurer que les fins brutales.
        """
        if self._queue_save_frozen:
            return False
        try:
            if self.settings.get("resume_queue_on_start", True):
                return queue_store.save(self._queue.unfinished(), reset_attempts=clean_exit)
            queue_store.clear()
            return True
        except Exception as exc:
            _log.warning("File non conservee : %s", exc)
            return False

    def _stop_queue_save_timer(self) -> None:
        if self._queue_save_timer is not None:
            self._queue_save_timer.Stop()
            self._queue_save_timer = None

    def restore_queue_at_startup(self) -> None:
        """Remet en file les téléchargements de la session précédente.

        Silencieux : les lignes réapparaissent dans la liste et repartent
        d'elles-mêmes. Un dialogue au lancement serait un obstacle de plus pour
        l'utilisateur qui voulait justement retrouver sa file.
        """
        if not self.settings.get("resume_queue_on_start", True):
            queue_store.clear()
            return
        try:
            entrees = queue_store.load()
        except Exception as exc:
            _log.warning("File conservee illisible : %s", exc)
            return
        if not entrees:
            return
        # Le fichier n'est plus efface ici : il l'etait pour qu'un
        # telechargement qui fait planter l'application ne reparte pas en
        # boucle, mais la file etant desormais reecrite a chaque changement,
        # l'effacement n'aurait tenu qu'une seconde. C'est `queue_store.load()`
        # qui tient ce role, en decomptant les reprises sur le disque.
        repris = self._queue.restore(entrees)
        # Chaque telechargement repris a besoin de sa ligne. Sans elle (bug
        # de 0.2.3 a 0.2.6), la file tournait en silence derriere le message
        # « Aucun telechargement » : Brad rajoutait ses playlists, d'ou des
        # doublons et encore plus de requetes vers YouTube.
        for dl_id, entree in repris:
            url = entree.get("url", "")
            format_spec = entree.get("format_spec") or "auto"
            self.download_list.add_item(dl_id, url, site="—",
                                        fmt=self._format_label(format_spec), select=False)
            self._dl_data[dl_id] = dict(entree, format_spec=format_spec, site="")
        if repris:
            self.set_count(self.download_list.count())
            self.set_status(
                _("{count} téléchargement(s) repris de la session précédente.")
                .format(count=len(repris)))

    def _focus_queue(self) -> None:
        """Après une fenêtre modale, ne jamais cibler la liste masquée."""
        if self and self.IsActive():
            (self.download_list if self.download_list.count() else self.lbl_empty).SetFocus()

    def _initial_focus(self) -> None:
        """Focus au lancement : la liste si la file a repris, sinon le message.

        Le message d'accueil est cache des que la liste a des lignes : y
        laisser le focus faisait lire « Aucun telechargement » a NVDA alors
        que la file reprise tournait (demande de Brad, 2026-11-09 : arriver
        directement sur la liste).
        """
        if self.download_list.count():
            self.download_list._select_only(0)
            self.download_list.SetFocus()
        else:
            self.lbl_empty.SetFocus()

    @staticmethod
    def _format_label(format_spec: str, track_label: str | None = None) -> str:
        """Libelle de la colonne Format pour un ajout a la file."""
        if format_spec == "auto":
            label = _("Auto")
        elif format_spec == "subtitles_only":
            label = _("Sous-titres")
        else:
            label = format_spec.upper()
        if track_label:
            label = f"{label} — {track_label}"
        return label

    def _on_close(self, event) -> None:
        n_active = self._queue.active_count
        if n_active > 0 and event.CanVeto():
            result = wx.MessageBox(
                _("{count} téléchargement(s) en cours.\n\nIls seront "
                  "interrompus, puis repris au prochain démarrage de "
                  "DownAccess.\n\nVoulez-vous vraiment quitter ?").format(count=n_active),
                _("Téléchargements en cours — DownAccess"),
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                self,
            )
            if result != wx.YES:
                event.Veto()
                return

        # Conserver la file AVANT l'annulation : `cancel_all()` pose le drapeau
        # d'arret sur les elements actifs, et `unfinished()` les ecarterait.
        # Puis geler : sans cela, l'annulation generale ci-dessous declencherait
        # une derniere ecriture, cette fois d'une file vide — elle effacerait
        # ce qu'on vient tout juste de conserver.
        self._stop_queue_save_timer()
        self._held_timer.Stop()
        self._queue.stop_bot_pause_timer()
        self._save_queue_now(clean_exit=True)
        self._queue_save_frozen = True

        if n_active > 0:
            self._queue.cancel_all()
            deadline = time.monotonic() + 3.0
            while self._queue.active_count > 0 and time.monotonic() < deadline:
                wx.Yield()
                time.sleep(0.05)

        cfg.save(self.settings)
        event.Skip()

    # ------------------------------------------------------------------
    # API publique (appelée depuis les threads via wx.CallAfter)
    # ------------------------------------------------------------------

    def on_ytdlp_update_done(self, status: str, info: str, from_menu: bool = False) -> None:
        """
        Callback pour bootstrap() (démarrage, silencieux) et le menu Mettre à jour (from_menu=True).
        status : "up_to_date" | "updated" | "installed" | "error"
        info   : version ou message d'erreur
        """
        self.mi_update_ydl.Enable(True)
        self._updater_running = False

        # La vérification au démarrage reste silencieuse, mais les demandes
        # en attente doivent repartir dans tous les cas, même après un échec.
        if from_menu:
            self._show_ytdlp_update_result(status, info)

        n = self._queue.set_updating(False)
        if n:
            if n > 1:
                msg = _("Démarrage de {count} téléchargements en attente.").format(count=n)
            else:
                msg = _("Démarrage de {count} téléchargement en attente.").format(count=n)
            self._announce_download(msg, interrupt=False)

    def _show_ytdlp_update_result(self, status: str, info: str) -> None:
        # Déclenchement manuel depuis le menu
        if status == "up_to_date":
            self.set_status(_("yt-dlp est à jour. Version {version}.").format(version=info))
            wx.MessageBox(
                _("yt-dlp est déjà à jour.\n\nVersion actuelle : {version}").format(version=info),
                _("yt-dlp à jour"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
        elif status == "updated":
            self.set_status(_("yt-dlp mis à jour. Version {version}.").format(version=info))
            wx.MessageBox(
                _("yt-dlp a été mis à jour avec succès.\n\nNouvelle version : {version}").format(version=info),
                _("yt-dlp mis à jour"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
        elif status == "installed":
            self.set_status(_("yt-dlp installé. Version {version}.").format(version=info))
            wx.MessageBox(
                _("yt-dlp a été installé avec succès.\n\nVersion : {version}").format(version=info),
                _("yt-dlp installé"),
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
        elif status == "error":
            self.set_status(_("Échec de la mise à jour de yt-dlp."))
            wx.MessageBox(
                _("La mise à jour de yt-dlp a échoué :\n\n{error}\n\nVérifiez votre connexion et réessayez via Aide → Mettre à jour yt-dlp.").format(error=info),
                _("Erreur yt-dlp"),
                wx.OK | wx.ICON_ERROR,
                self,
            )

        # Remettre le focus sur la liste pour NVDA (déféré pour laisser wx nettoyer les modaux)
        wx.CallAfter(self.download_list.SetFocus)

    def set_status(self, message: str) -> None:
        """Met à jour le premier panneau de la barre de statut (lu par NVDA)."""
        self.statusbar.SetStatusText(message, 0)

    def set_count(self, count: int) -> None:
        """Met à jour le compteur de téléchargements dans la barre de statut."""
        self.statusbar.SetStatusText(_("{count} téléchargement(s)").format(count=count), 1)
        # Bascule entre le message de liste vide et la liste de téléchargements
        empty = (count == 0)
        if self.lbl_empty.IsShown() != empty:
            self.lbl_empty.Show(empty)
            self.download_list.Show(not empty)
            self.lbl_empty.GetParent().Layout()
            # Si le focus était sur le contrôle qu'on vient de cacher, déplace-le
            focused = self.FindFocus()
            if empty and focused is self.download_list:
                self.lbl_empty.SetFocus()
            elif (not empty) and focused is self.lbl_empty:
                self.download_list.SetFocus()


# ------------------------------------------------------------------
# Fonctions utilitaires presse-papiers (hors classe)
# ------------------------------------------------------------------

def _clipboard_text() -> str:
    """Retourne le texte brut du presse-papiers, ou chaîne vide."""
    try:
        if wx.TheClipboard.Open():
            data = wx.TextDataObject()
            ok = wx.TheClipboard.GetData(data)
            wx.TheClipboard.Close()
            return data.GetText() if ok else ""
    except Exception:
        pass
    return ""


def _urls_from_clipboard() -> list[str]:
    """Extrait les URLs http/https du presse-papiers."""
    text = _clipboard_text()
    return [u for u in _URL_RE.findall(text) if u]
