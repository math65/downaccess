"""File de telechargement : concurrence, ordre, annulation, remontee d'erreurs.

Le telechargeur est remplace par un double : on teste l'orchestration, pas
yt-dlp. Les callbacks sont appeles en direct (`post_to_ui` = appel immediat),
ce qui evite toute dependance a wxPython.
"""

import threading
import time
from typing import ClassVar

import pytest

from app.core.downloader import (
    DownloadError, DownloadInfo, DownloadProgress, LoginRequiredError,
)
from app.core.queue_manager import QueueManager


class FauxDownloader:
    """Telechargeur instrumente : le test decide de ce qui reussit ou echoue."""

    demarres: ClassVar[list] = []
    erreurs: ClassVar[dict] = {}
    duree = 0.0
    barriere = None
    porte = None            # Event : retient le telechargement AVANT les octets
    progression = False     # signaler « downloading » (les octets arrivent)

    def __init__(self, settings):
        self.settings = settings

    def fetch_info(self, download_id, url, **kw):
        return DownloadInfo(download_id=download_id, url=url,
                            title=f"Titre {url}", site="test", raw_formats=[])

    def download(self, download_id, url, on_progress, stop_event, **kw):
        type(self).demarres.append(url)
        if type(self).porte is not None:
            type(self).porte.wait(timeout=DELAI_BLOCAGE)
        if type(self).progression and not type(self).erreurs.get(url):
            on_progress(DownloadProgress(download_id=download_id, status="downloading"))
        if type(self).barriere is not None:
            try:
                type(self).barriere.wait(timeout=DELAI_BLOCAGE)
            except threading.BrokenBarrierError:
                pass
        if type(self).duree:
            time.sleep(type(self).duree)
        if stop_event.is_set():
            return
        exc = type(self).erreurs.get(url)
        if exc:
            raise exc
        return


@pytest.fixture
def faux(monkeypatch):
    """Un double NEUF par test.

    On cree une sous-classe a chaque fois plutot que de reinitialiser les
    attributs de classe : un thread encore vivant a la fin d'un test (worker
    bloque sur une barriere, telechargement simule en cours) continuerait
    sinon d'ecrire dans les compteurs du test suivant.
    """
    from app.core import queue_manager
    double = type("FauxDownloaderTest", (FauxDownloader,), {
        "demarres": [], "erreurs": {}, "duree": 0.0, "barriere": None,
        "porte": None, "progression": False,
    })
    monkeypatch.setattr(queue_manager, "Downloader", double)
    yield double
    if double.barriere is not None:
        double.barriere.abort()
    if double.porte is not None:
        double.porte.set()

    # Draine les files creees par le test. Un worker encore vivant instancierait
    # `queue_manager.Downloader`, c'est-a-dire le double du test SUIVANT (le
    # monkeypatch est global), et incrementerait ses compteurs : le test suivant
    # comptait alors deux demarrages la ou il en attendait un, et echouait sans
    # qu'aucun code applicatif soit en cause. Sur une machine peu chargee ces
    # workers avaient le temps de finir avant le test suivant, d'ou des echecs
    # intermittents. On attend ici qu'ils soient tous termines.
    encours = list(_FILES_CREEES)
    _FILES_CREEES.clear()
    for file in encours:
        file.cancel_all()
    limite = time.monotonic() + DELAI_EVENEMENT
    while time.monotonic() < limite and any(f.active_count for f in encours):
        time.sleep(0.02)


class Journal:
    """Collecte les evenements remontes a l'interface."""

    def __init__(self):
        self.completes = []
        self.erreurs = []
        self.infos = []
        self.fini = threading.Event()

    def on_complete(self, dl_id):
        self.completes.append(dl_id)
        self.fini.set()

    def on_error(self, dl_id, message, login_required):
        self.erreurs.append((dl_id, message, login_required))
        self.fini.set()

    def on_info(self, info):
        self.infos.append(info)


# Files creees pendant le test courant, drainees au demontage de `faux`.
_FILES_CREEES: list = []


def manager(journal, max_concurrent=2):
    file = QueueManager(
        settings={"download_folder": ".", "max_concurrent_downloads": max_concurrent},
        post_to_ui=lambda fn, *a: fn(*a),
        on_info=journal.on_info,
        on_progress=lambda p: None,
        on_complete=journal.on_complete,
        on_error=journal.on_error,
    )
    _FILES_CREEES.append(file)
    return file


# Duree pendant laquelle un worker simule reste bloque sur la barriere. Rien ne
# l'attend jamais : la barriere sert a immobiliser un telechargement le temps
# que le test inspecte la file. Le delai doit donc etre franchement plus long
# que la duree des assertions, sinon le worker repart tout seul sous charge et
# la file avance en plein milieu du test (echecs intermittents). La fixture
# `faux` appelle abort() au demontage : aucun test n'attend reellement ce delai.
DELAI_BLOCAGE = 60

# Plafond d'attente d'un evenement asynchrone (worker demarre, callback
# recu). Meme raisonnement que ci-dessus : large, car il ne se paie que
# sur un test deja voue a echouer.
DELAI_EVENEMENT = 30


def attendre(condition, delai=DELAI_EVENEMENT):
    """Attend qu'une condition devienne vraie (les workers sont asynchrones).

    Le delai est volontairement large. Il ne coute rien quand tout va bien (on
    sort des que la condition est vraie) et ne se paie que sur un test qui
    echouera de toute facon. Trop court, il transforme une machine chargee en
    faux echec : c'est ce qui rendait ce fichier intermittent.
    """
    limite = time.monotonic() + delai
    while time.monotonic() < limite:
        if condition():
            return True
        time.sleep(0.02)
    return False


class TestDeroulementNominal:
    def test_un_telechargement_va_au_bout(self, faux):
        j = Journal()
        q = manager(j)
        dl_id = q.add("https://a/1")
        assert j.fini.wait(DELAI_EVENEMENT)
        assert j.completes == [dl_id]
        assert faux.demarres == ["https://a/1"]

    def test_les_infos_remontent_avant_le_telechargement(self, faux):
        j = Journal()
        q = manager(j)
        q.add("https://a/1")
        assert j.fini.wait(DELAI_EVENEMENT)
        assert j.infos[0].title == "Titre https://a/1"

    def test_identifiants_uniques(self, faux):
        j = Journal()
        q = manager(j)
        assert q.add("https://a/1") != q.add("https://a/2")


class TestConcurrence:
    def test_respecte_la_limite(self, faux):
        """Deux telechargements simultanes au maximum : le troisieme attend."""
        faux.barriere = threading.Barrier(3, timeout=DELAI_BLOCAGE)
        j = Journal()
        q = manager(j, max_concurrent=2)
        for i in range(3):
            q.add(f"https://a/{i}")
        assert attendre(lambda: len(faux.demarres) == 2)
        time.sleep(0.2)
        assert len(faux.demarres) == 2, "le 3e ne doit pas avoir demarre"
        assert q.active_count == 2
        faux.barriere.abort()
        assert attendre(lambda: len(faux.demarres) == 3)

    def test_le_creneau_est_rendu_apres_une_erreur(self, faux):
        """Regression : une exception inattendue tuait le thread sans liberer
        le creneau, et la file restait bloquee."""
        faux.erreurs = {"https://a/0": RuntimeError("panne")}
        j = Journal()
        q = manager(j, max_concurrent=1)
        q.add("https://a/0")
        q.add("https://a/1")
        assert attendre(lambda: len(faux.demarres) == 2)
        assert attendre(lambda: q.active_count == 0)


class TestErreurs:
    def test_erreur_de_telechargement_remontee(self, faux):
        faux.erreurs = {"https://a/1": DownloadError("disque plein")}
        j = Journal()
        q = manager(j)
        dl_id = q.add("https://a/1")
        assert j.fini.wait(DELAI_EVENEMENT)
        assert j.erreurs[0][0] == dl_id
        assert "disque plein" in j.erreurs[0][1]
        assert j.erreurs[0][2] is False

    def test_connexion_requise_signalee_a_part(self, faux):
        """L'interface propose la connexion guidee sur ce drapeau."""
        faux.erreurs = {"https://a/1": LoginRequiredError("connexion requise")}
        j = Journal()
        q = manager(j)
        q.add("https://a/1")
        assert j.fini.wait(DELAI_EVENEMENT)
        assert j.erreurs[0][2] is True

    def test_exception_inattendue_ne_tue_pas_le_worker(self, faux):
        faux.erreurs = {"https://a/1": RuntimeError("imprevu")}
        j = Journal()
        q = manager(j)
        q.add("https://a/1")
        assert j.fini.wait(DELAI_EVENEMENT)
        assert len(j.erreurs) == 1


class TestAnnulation:
    def test_annuler_avant_le_demarrage(self, faux):
        faux.barriere = threading.Barrier(2, timeout=DELAI_BLOCAGE)
        j = Journal()
        q = manager(j, max_concurrent=1)
        q.add("https://a/0")
        en_attente = q.add("https://a/1")
        assert attendre(lambda: len(faux.demarres) == 1)
        q.cancel(en_attente)
        faux.barriere.abort()
        time.sleep(0.3)
        assert "https://a/1" not in faux.demarres

    def test_annulation_n_est_pas_une_erreur(self, faux):
        """Annuler est un choix de l'utilisateur : aucune fenetre d'erreur."""
        faux.duree = 0.3
        j = Journal()
        q = manager(j)
        dl_id = q.add("https://a/1")
        assert attendre(lambda: len(faux.demarres) == 1)
        q.cancel(dl_id)
        time.sleep(0.5)
        assert j.erreurs == []

    def test_tout_annuler_vide_la_file(self, faux):
        faux.duree = 0.2
        j = Journal()
        q = manager(j, max_concurrent=2)
        for i in range(4):
            q.add(f"https://a/{i}")
        q.cancel_all()
        assert q.get_state()["pending"] == []
        assert attendre(lambda: q.active_count == 0)


class TestOrdre:
    def test_reordonner_l_attente(self, faux):
        faux.barriere = threading.Barrier(2, timeout=DELAI_BLOCAGE)
        j = Journal()
        q = manager(j, max_concurrent=1)
        q.add("https://a/0")                 # part immediatement
        assert attendre(lambda: len(faux.demarres) == 1)
        second = q.add("https://a/1")
        troisieme = q.add("https://a/2")

        assert [e["id"] for e in q.get_state()["pending"]] == [second, troisieme]
        assert q.move_up(troisieme) is True
        assert [e["id"] for e in q.get_state()["pending"]] == [troisieme, second]
        assert q.move_down(troisieme) is True
        assert [e["id"] for e in q.get_state()["pending"]] == [second, troisieme]
        faux.barriere.abort()

    def test_bornes_de_deplacement(self, faux):
        faux.barriere = threading.Barrier(2, timeout=DELAI_BLOCAGE)
        j = Journal()
        q = manager(j, max_concurrent=1)
        q.add("https://a/0")
        assert attendre(lambda: len(faux.demarres) == 1)
        premier = q.add("https://a/1")
        dernier = q.add("https://a/2")
        assert q.move_up(premier) is False       # deja en tete
        assert q.move_down(dernier) is False     # deja en queue
        faux.barriere.abort()

    def test_deplacer_un_inconnu(self, faux):
        j = Journal()
        q = manager(j)
        assert q.move_up("inexistant") is False
        assert q.move_down("inexistant") is False


class TestPause:
    def test_pause_puis_reprise(self, faux):
        faux.duree = 0.4
        j = Journal()
        q = manager(j)
        dl_id = q.add("https://a/1")
        assert attendre(lambda: q.is_active(dl_id))
        q.pause(dl_id)
        assert q.is_paused(dl_id) is True
        q.resume(dl_id)
        assert q.is_paused(dl_id) is False

    def test_etat_d_un_inconnu(self, faux):
        j = Journal()
        q = manager(j)
        assert q.is_paused("inexistant") is False
        assert q.is_active("inexistant") is False


class TestDemandeAudioSurVideoVerrouillee:
    """M6 chiffre l'image et laisse le son : le garde-fou DRM ne doit se
    declencher que si l'utilisateur attendait une VIDEO. Demande de Veronique
    (2026-08-28) : recuperer ses emissions M6 « meme en audio »."""

    def _capture(self, faux):
        vus = {}

        def fetch_info(self, download_id, url, **kw):
            vus[url] = kw.get("accept_audio_only")
            return DownloadInfo(download_id=download_id, url=url,
                                title="Titre", site="test", raw_formats=[])

        faux.fetch_info = fetch_info
        return vus

    def test_un_mp3_demande_leve_le_garde_fou(self, faux):
        vus = self._capture(faux)
        j = Journal()
        q = manager(j)
        q.add("https://m6/1", format_spec="mp3")
        assert attendre(lambda: "https://m6/1" in vus)
        assert vus["https://m6/1"] is True

    def test_une_demande_de_video_reste_protegee(self, faux):
        vus = self._capture(faux)
        j = Journal()
        q = manager(j)
        q.add("https://m6/2", format_spec="auto")
        assert attendre(lambda: "https://m6/2" in vus)
        assert vus["https://m6/2"] is False


class TestDossierIntrouvable:
    """Disque de destination disparu (rapport de Brad, 0.2.3 : lecteur D:
    debranche en pleine file de 1 300 videos). La file doit s'arreter au lieu
    d'analyser chaque video sur le site pour la faire echouer a l'ecriture."""

    def _file(self, journal, monkeypatch, disque):
        from app.core import queue_manager
        monkeypatch.setattr(queue_manager, "destination_unreachable",
                            lambda dossier: not disque["present"])
        retenues = []
        file = QueueManager(
            settings={"download_folder": r"D:\youtube", "max_concurrent_downloads": 2},
            post_to_ui=lambda fn, *a: fn(*a),
            on_info=journal.on_info,
            on_progress=lambda p: None,
            on_complete=journal.on_complete,
            on_error=journal.on_error,
            on_held=retenues.append,
        )
        _FILES_CREEES.append(file)
        return file, retenues

    def test_rien_ne_demarre_et_une_seule_alerte(self, faux, monkeypatch):
        j = Journal()
        disque = {"present": False}
        q, retenues = self._file(j, monkeypatch, disque)
        for i in range(5):
            q.add(f"https://a/{i}")
        assert q.is_held
        assert retenues == [r"D:\youtube"]      # une alerte, pas cinq
        assert faux.demarres == [] and j.erreurs == []
        assert q.pending_count == 5              # toujours en attente

    def test_la_file_repart_au_retour_du_disque(self, faux, monkeypatch):
        j = Journal()
        disque = {"present": False}
        q, _ = self._file(j, monkeypatch, disque)
        q.add("https://a/1")
        assert not q.retry_held()                # toujours absent
        disque["present"] = True
        assert q.retry_held()
        assert attendre(lambda: j.completes)
        assert not q.is_held


def test_volume_absent_detecte():
    import os
    import string
    from app.core.downloader import destination_unreachable
    libre = next((L for L in reversed(string.ascii_uppercase)
                  if not os.path.exists(f"{L}:\\")), None)
    if libre is None:
        pytest.skip("aucune lettre de lecteur libre")
    assert destination_unreachable(rf"{libre}:\youtube")
    # Un dossier absent sur un disque present n'est pas « introuvable » :
    # yt-dlp le cree.
    assert not destination_unreachable(os.path.join(os.getcwd(), "pas-encore-cree"))


class TestPauseAntiRobot:
    """Controle anti-robot (demande de Brad, 2026-11-07) : la file s'arrete,
    les videos touchees repassent en attente au lieu d'echouer, et tout
    repart seul a la fin de la pause."""

    BRUT = "Le site a interrompu le telechargement (robot)"

    def _file(self, journal, minutes=5, max_concurrent=1):
        ev = {"pauses": [], "reprises": 0, "remises": []}

        def reprise():
            ev["reprises"] += 1

        file = QueueManager(
            settings={"download_folder": ".", "max_concurrent_downloads": max_concurrent,
                      "bot_check_pause_minutes": minutes},
            post_to_ui=lambda fn, *a: fn(*a),
            on_info=journal.on_info,
            on_progress=lambda p: None,
            on_complete=journal.on_complete,
            on_error=journal.on_error,
            on_bot_pause=ev["pauses"].append,
            on_bot_resume=reprise,
            on_requeued=ev["remises"].append,
        )
        _FILES_CREEES.append(file)
        return file, ev

    def test_pause_au_lieu_d_echouer(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j)
        id1 = q.add("https://a/1")
        q.add("https://a/2")
        q.add("https://a/3")
        assert attendre(lambda: ev["pauses"])
        assert ev["pauses"] == [5]
        assert ev["remises"] == [id1]
        assert j.erreurs == []                   # rien n'est marque en echec
        assert q.is_bot_paused
        assert 0 < q.bot_pause_remaining <= 5 * 60
        assert q.pending_count == 3              # la video touchee en tete
        assert q.get_state()["pending"][0]["id"] == id1
        time.sleep(0.2)
        assert faux.demarres == ["https://a/1"]  # rien d'autre n'est parti

    def test_reprise_a_la_main_relance_tout(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j)
        q.add("https://a/1")
        q.add("https://a/2")
        assert attendre(lambda: q.is_bot_paused)
        del faux.erreurs["https://a/1"]          # le site a leve sa limite
        assert q.resume_bot_pause()
        assert attendre(lambda: len(j.completes) == 2)
        assert not q.is_bot_paused
        assert ev["reprises"] == 0               # reprise demandee : pas d'annonce
        assert not q.resume_bot_pause()          # plus de pause a lever

    def test_reprise_automatique(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j, minutes=0.002)     # ~0,1 s
        q.add("https://a/1")
        assert attendre(lambda: ev["pauses"])
        del faux.erreurs["https://a/1"]
        assert attendre(lambda: j.completes)
        assert ev["reprises"] == 1

    def test_la_pause_double_si_le_controle_revient(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j)
        q.add("https://a/1")
        assert attendre(lambda: ev["pauses"] == [5])
        q.resume_bot_pause()                     # le controle est toujours la
        assert attendre(lambda: ev["pauses"] == [5, 10])
        q.resume_bot_pause()
        assert attendre(lambda: ev["pauses"] == [5, 10, 20])
        # Une reussite apres la reprise : la prochaine pause repart de 5.
        del faux.erreurs["https://a/1"]
        q.resume_bot_pause()
        assert attendre(lambda: j.completes)
        faux.erreurs["https://a/2"] = BotCheckError(self.BRUT)
        q.add("https://a/2")
        assert attendre(lambda: ev["pauses"] == [5, 10, 20, 5])

    def test_plafond_d_une_heure(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j, minutes=40)
        q.add("https://a/1")
        assert attendre(lambda: ev["pauses"] == [40])
        q.resume_bot_pause()
        assert attendre(lambda: ev["pauses"] == [40, 60])

    def test_une_seule_pause_pour_plusieurs_videos_touchees(self, faux):
        from app.core.downloader import BotCheckError
        faux.barriere = threading.Barrier(3)     # trois partent ensemble
        for i in range(3):
            faux.erreurs[f"https://a/{i}"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j, max_concurrent=3)
        for i in range(3):
            q.add(f"https://a/{i}")
        assert attendre(lambda: len(ev["remises"]) == 3)
        assert ev["pauses"] == [5]
        assert j.erreurs == []
        assert q.pending_count == 3

    def test_desactivee_l_echec_remonte_comme_avant(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = self._file(j, minutes=0)
        q.add("https://a/1")
        assert attendre(lambda: j.erreurs)
        assert ev["pauses"] == [] and not q.is_bot_paused

    def test_vider_la_file_leve_la_pause(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, _ev = self._file(j)
        q.add("https://a/1")
        assert attendre(lambda: q.is_bot_paused)
        q.cancel_all()
        assert not q.is_bot_paused and q.pending_count == 0


class TestSondageApresPause:
    """Apres une pause anti-robot, un seul telechargement repart d'abord
    (Brad, 2026-11-09 : relancer tous les creneaux d'un coup faisait buter
    chacun sur le controle deux secondes apres la reprise)."""

    BRUT = TestPauseAntiRobot.BRUT

    def test_un_seul_repart_puis_les_creneaux_se_rouvrent(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/0"] = BotCheckError(self.BRUT)
        j = Journal()
        q, _ev = TestPauseAntiRobot._file(None, j, max_concurrent=3)
        q.add("https://a/0")
        assert attendre(lambda: q.is_bot_paused)
        q.add("https://a/1")
        q.add("https://a/2")
        # Le site a leve sa limite ; les telechargements restent en cours.
        del faux.erreurs["https://a/0"]
        faux.porte = threading.Event()
        faux.barriere = threading.Barrier(99)
        faux.progression = True
        assert q.resume_bot_pause()
        assert attendre(lambda: q.active_count == 1)
        time.sleep(0.2)
        assert q.active_count == 1 and q.is_probing, "un seul creneau pendant le sondage"
        faux.porte.set()                         # les octets arrivent
        assert attendre(lambda: q.active_count == 3)
        assert not q.is_probing

    def test_le_sondage_bute_encore_la_pause_double(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/0"] = BotCheckError(self.BRUT)
        faux.erreurs["https://a/1"] = BotCheckError(self.BRUT)
        j = Journal()
        q, ev = TestPauseAntiRobot._file(None, j, max_concurrent=3)
        q.add("https://a/0")
        assert attendre(lambda: ev["pauses"] == [5])
        q.add("https://a/1")
        q.resume_bot_pause()
        assert attendre(lambda: ev["pauses"] == [5, 10])
        assert faux.demarres == ["https://a/0", "https://a/0"],             "seul le premier de la file a sonde le site"

    def test_tout_annuler_met_fin_au_sondage(self, faux):
        from app.core.downloader import BotCheckError
        faux.erreurs["https://a/0"] = BotCheckError(self.BRUT)
        j = Journal()
        q, _ev = TestPauseAntiRobot._file(None, j, max_concurrent=3)
        q.add("https://a/0")
        assert attendre(lambda: q.is_bot_paused)
        faux.porte = threading.Event()
        q.resume_bot_pause()
        assert attendre(lambda: q.is_probing)
        q.cancel_all()
        assert not q.is_probing


class TestDelaiEntreTelechargements:
    """Reglage `delay_between_downloads` (Brad, 2026-11-09) : espacer les
    demarrages pour ne pas declencher le controle anti-robot."""

    def _file(self, journal, delai, max_concurrent=3):
        file = QueueManager(
            settings={"download_folder": ".", "max_concurrent_downloads": max_concurrent,
                      "delay_between_downloads": delai},
            post_to_ui=lambda fn, *a: fn(*a),
            on_info=journal.on_info,
            on_progress=lambda p: None,
            on_complete=journal.on_complete,
            on_error=journal.on_error,
        )
        _FILES_CREEES.append(file)
        return file

    def test_les_demarrages_sont_espaces(self, faux):
        faux.barriere = threading.Barrier(99)    # restent en cours
        q = self._file(Journal(), delai=0.3)
        debut = time.monotonic()
        for i in range(3):
            q.add(f"https://a/{i}")
        assert q.active_count == 1, "le premier part tout de suite, seul"
        assert attendre(lambda: q.active_count == 3)
        assert time.monotonic() - debut >= 0.55

    def test_sans_delai_tout_part_ensemble(self, faux):
        faux.barriere = threading.Barrier(99)
        q = self._file(Journal(), delai=0)
        for i in range(3):
            q.add(f"https://a/{i}")
        assert q.active_count == 3

    def test_un_reglage_illisible_vaut_zero(self, faux):
        q = self._file(Journal(), delai="beaucoup")
        assert q.start_delay == 0.0
