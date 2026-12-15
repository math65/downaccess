"""Fenetres d'abonnement et de nouveautes."""

import pytest

wx = pytest.importorskip("wx")

pytestmark = pytest.mark.gui

from app.core.subscriptions import FeedEntry, Subscription
from app.ui.new_items_dialog import NewItemsDialog
from app.ui import subscriptions_dialog as sub_dlg
from app.ui.subscriptions_dialog import (
    FORMAT_CODES,
    AddSubscriptionDialog,
    EditSubscriptionDialog,
    SubscriptionsDialog,
    _format_labels,
)


def entree(n=1):
    return FeedEntry(entry_id=f"id{n}", title=f"Episode {n}",
                     url=f"https://a/{n}", published="2026-08-19T10:00:00+00:00",
                     summary=f"Resume {n}")


def abonnement(**kw):
    base = {"sub_id": "s1", "title": "ARTE", "url": "https://youtube.com/@arte",
            "feed_url": "https://youtube.com/feed", "kind": "youtube"}
    base.update(kw)
    return Subscription(**base)


class TestAjoutAbonnement:
    def test_focus_sur_l_adresse(self, frame):
        dlg = AddSubscriptionDialog(frame)
        assert dlg.FindFocus() is dlg.txt_url
        dlg.Destroy()

    def test_format_par_defaut_delegue_aux_preferences(self, frame):
        """Une chaine vide veut dire « suivre le reglage general » : changer
        ses preferences ne doit pas obliger a reprendre chaque abonnement."""
        dlg = AddSubscriptionDialog(frame)
        assert dlg.get_format() == ""
        dlg.Destroy()

    def test_choix_d_un_format_explicite(self, frame):
        dlg = AddSubscriptionDialog(frame)
        dlg.choice_fmt.SetSelection(FORMAT_CODES.index("mp3"))
        assert dlg.get_format() == "mp3"
        dlg.Destroy()

    def test_telechargement_automatique_desactive_par_defaut(self, frame):
        dlg = AddSubscriptionDialog(frame)
        assert dlg.get_auto_download() is False
        dlg.Destroy()

    def test_rattrapage_desactive_par_defaut(self, frame):
        """S'abonner ne doit pas deverser tout le catalogue sans qu'on l'ait
        demande : le rattrapage est un choix explicite."""
        dlg = AddSubscriptionDialog(frame)
        assert dlg.get_catch_up() is False
        dlg.Destroy()

    def test_rattrapage_activable(self, frame):
        dlg = AddSubscriptionDialog(frame)
        dlg.chk_catch_up.SetValue(True)
        assert dlg.get_catch_up() is True
        dlg.Destroy()

    def test_les_deux_cases_portent_une_etiquette(self, frame):
        """Sans etiquette, le lecteur d'ecran annonce « case a cocher » seule."""
        dlg = AddSubscriptionDialog(frame)
        for case in (dlg.chk_auto, dlg.chk_catch_up):
            assert case.GetLabel().strip()
            assert case.GetName().strip()
        dlg.Destroy()

    def test_adresse_nettoyee(self, frame):
        dlg = AddSubscriptionDialog(frame)
        dlg.txt_url.SetValue("  https://a/f.xml  ")
        assert dlg.get_url() == "https://a/f.xml"
        dlg.Destroy()


class TestListeAbonnements:
    def test_liste_vide_le_dit(self, frame, appdata):
        dlg = SubscriptionsDialog(frame)
        assert "aucune" in dlg.lbl.GetLabel().lower()
        assert dlg.lst.GetItemCount() == 0
        dlg.Destroy()

    def test_affiche_les_colonnes_utiles(self, frame, appdata, monkeypatch):
        from app.core import subscriptions as subs
        monkeypatch.setattr(subs, "load", lambda: [
            abonnement(format_spec="mp3", auto_download=True)])
        dlg = SubscriptionsDialog(frame)
        assert dlg.lst.GetItemCount() == 1
        assert dlg.lst.GetItemText(0, 0) == "ARTE"
        assert dlg.lst.GetItemText(0, 3) in ("oui", "yes")
        assert dlg.lst.GetItemText(0, 4)          # derniere verification
        dlg.Destroy()

    def test_une_collection_arte_s_annonce_comme_telle(self, frame, appdata,
                                                       monkeypatch):
        """Le type est lu par le lecteur d'ecran : « Collection Arte » doit
        distinguer un festival suivi d'une chaine YouTube."""
        from app.core import subscriptions as subs
        monkeypatch.setattr(subs, "load", lambda: [
            abonnement(title="Cabaret Vert", kind=subs.KIND_ARTE)])
        dlg = SubscriptionsDialog(frame)
        assert dlg.lst.GetItemText(0, 0) == "Cabaret Vert"
        assert "Arte" in dlg.lst.GetItemText(0, 1)
        dlg.Destroy()

    def test_bouton_nouveautes_inactif_sans_rien(self, frame, appdata, monkeypatch):
        from app.core import subscriptions as subs
        monkeypatch.setattr(subs, "load", lambda: [abonnement()])
        dlg = SubscriptionsDialog(frame)
        assert dlg.btn_new.IsEnabled() is False
        dlg.Destroy()

    def test_bouton_nouveautes_compte_ce_qui_attend(self, frame, appdata, monkeypatch):
        from app.core import subscriptions as subs
        monkeypatch.setattr(subs, "load", lambda: [abonnement()])
        dlg = SubscriptionsDialog(frame, on_new_items=lambda f, s: None,
                                  pending={"s1": [entree(1), entree(2)]})
        assert dlg.btn_new.IsEnabled() is True
        assert "2" in dlg.btn_new.GetLabel()
        dlg.Destroy()


class TestModificationAbonnement:
    """Changer les reglages d'un abonnement sans avoir a le recreer.

    Se desabonner puis se reabonner marchait, mais faisait perdre la memoire
    de ce qui avait deja ete vu : tout le catalogue etait reproposé.
    """

    class FauxDialogue:
        """Remplace la fenetre de reglages : le test pilote les reponses."""

        def __init__(self, fmt="", auto=False, catch_up=False, ok=True):
            self._fmt, self._auto = fmt, auto
            self._catch_up, self._ok = catch_up, ok

        def __call__(self, parent, sub):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def ShowModal(self):
            return wx.ID_OK if self._ok else wx.ID_CANCEL

        def get_format(self):
            return self._fmt

        def get_auto_download(self):
            return self._auto

        def get_catch_up(self):
            return self._catch_up

    def _liste(self, frame, monkeypatch, sub):
        from app.core import subscriptions as subs
        monkeypatch.setattr(subs, "load", lambda: [sub])
        enregistres = []
        monkeypatch.setattr(subs, "save", lambda liste: enregistres.append(liste))
        dlg = SubscriptionsDialog(frame)
        return dlg, enregistres

    def test_le_bouton_porte_une_etiquette(self, frame, appdata, monkeypatch):
        dlg, _ = self._liste(frame, monkeypatch, abonnement())
        assert dlg.btn_edit.GetLabel().strip()
        dlg.Destroy()

    def test_reglages_preremplis(self, frame):
        """Ouvrir les reglages doit montrer ceux en vigueur, pas des valeurs
        neuves : sinon on remet tout a zero sans le vouloir."""
        dlg = EditSubscriptionDialog(
            frame, abonnement(format_spec="mp3", auto_download=True))
        assert dlg.get_format() == "mp3"
        assert dlg.get_auto_download() is True
        dlg.Destroy()

    def test_focus_sur_le_contenu(self, frame):
        dlg = EditSubscriptionDialog(frame, abonnement())
        assert dlg.FindFocus() is dlg.choice_fmt
        dlg.Destroy()

    def test_rattrapage_jamais_coche_d_office(self, frame):
        """Rejouer le rattrapage reproposerait tout le catalogue : ce doit
        rester un choix explicite, meme sur un abonnement existant."""
        dlg = EditSubscriptionDialog(frame, abonnement(auto_download=True))
        assert dlg.get_catch_up() is False
        dlg.Destroy()

    def test_les_cases_portent_une_etiquette(self, frame):
        dlg = EditSubscriptionDialog(frame, abonnement())
        for case in (dlg.chk_auto, dlg.chk_catch_up):
            assert case.GetLabel().strip()
            assert case.GetName().strip()
        dlg.Destroy()

    def test_le_nouveau_format_est_enregistre(self, frame, appdata, monkeypatch):
        sub = abonnement(format_spec="mp4")
        dlg, enregistres = self._liste(frame, monkeypatch, sub)
        monkeypatch.setattr(sub_dlg, "EditSubscriptionDialog",
                            self.FauxDialogue(fmt="mp3", auto=True))
        dlg._on_edit(None)
        assert sub.format_spec == "mp3"
        assert sub.auto_download is True
        assert enregistres, "la modification doit etre ecrite sur le disque"
        dlg.Destroy()

    def test_la_liste_reflete_la_modification(self, frame, appdata, monkeypatch):
        """La ligne relue par le lecteur d'ecran est le seul retour visible."""
        sub = abonnement(format_spec="mp4")
        dlg, _ = self._liste(frame, monkeypatch, sub)
        monkeypatch.setattr(sub_dlg, "EditSubscriptionDialog",
                            self.FauxDialogue(fmt="mp3", auto=True))
        dlg._on_edit(None)
        assert dlg.lst.GetItemText(0, 2) == _format_labels()[FORMAT_CODES.index("mp3")]
        assert dlg.lst.GetItemText(0, 3) in ("oui", "yes")
        dlg.Destroy()

    def test_annuler_ne_change_rien(self, frame, appdata, monkeypatch):
        sub = abonnement(format_spec="mp4", auto_download=False)
        dlg, enregistres = self._liste(frame, monkeypatch, sub)
        monkeypatch.setattr(sub_dlg, "EditSubscriptionDialog",
                            self.FauxDialogue(fmt="mp3", auto=True, ok=False))
        dlg._on_edit(None)
        assert sub.format_spec == "mp4"
        assert sub.auto_download is False
        assert enregistres == []
        dlg.Destroy()

    def test_le_rattrapage_oublie_ce_qui_a_ete_vu(self, frame, appdata, monkeypatch):
        """Sans cela, les publications anterieures a l'abonnement resteraient
        invisibles a jamais : aucune verification ne peut les faire revenir."""
        sub = abonnement(seen_ids=["a", "b", "c"])
        dlg, _ = self._liste(frame, monkeypatch, sub)
        verifications = []
        monkeypatch.setattr(dlg, "_on_check", lambda evt: verifications.append(evt))
        monkeypatch.setattr(sub_dlg, "EditSubscriptionDialog",
                            self.FauxDialogue(catch_up=True))
        dlg._on_edit(None)
        assert sub.seen_ids == []
        assert verifications, "le rattrapage doit enchainer sur une verification"
        dlg.Destroy()

    def test_sans_rattrapage_la_memoire_est_conservee(self, frame, appdata,
                                                     monkeypatch):
        sub = abonnement(seen_ids=["a", "b"])
        dlg, _ = self._liste(frame, monkeypatch, sub)
        monkeypatch.setattr(dlg, "_on_check", lambda evt: None)
        monkeypatch.setattr(sub_dlg, "EditSubscriptionDialog",
                            self.FauxDialogue(fmt="m4a"))
        dlg._on_edit(None)
        assert sub.seen_ids == ["a", "b"]
        dlg.Destroy()


class TestNouveautes:
    def test_focus_sur_la_liste(self, frame):
        dlg = NewItemsDialog(frame, [("ARTE", entree(1), "")])
        assert dlg.FindFocus() is dlg.lst
        dlg.Destroy()

    def test_tout_coche_par_defaut(self, frame):
        items = [("ARTE", entree(i), "") for i in range(3)]
        dlg = NewItemsDialog(frame, items)
        assert len(dlg.get_selected()) == 3
        dlg.Destroy()

    def test_selection_reflete_les_cases(self, frame):
        items = [("ARTE", entree(i), "") for i in range(3)]
        dlg = NewItemsDialog(frame, items)
        dlg.lst.CheckItem(1, False)
        choisis = dlg.get_selected()
        assert len(choisis) == 2
        assert all(e.entry_id != "id1" for _s, e, _f in choisis)
        dlg.Destroy()

    def test_tout_decocher_puis_tout_cocher(self, frame):
        items = [("ARTE", entree(i), "") for i in range(3)]
        dlg = NewItemsDialog(frame, items)
        dlg._check_all(False)
        assert dlg.get_selected() == []
        dlg._check_all(True)
        assert len(dlg.get_selected()) == 3
        dlg.Destroy()

    def test_colonnes_titre_source_date(self, frame):
        dlg = NewItemsDialog(frame, [("Global News", entree(7), "mp3")])
        assert dlg.lst.GetItemText(0, 0) == "Episode 7"
        assert dlg.lst.GetItemText(0, 1) == "Global News"
        assert dlg.lst.GetItemText(0, 2) == "19/08/2026"
        dlg.Destroy()

    def test_resume_de_l_element_courant(self, frame):
        dlg = NewItemsDialog(frame, [("ARTE", entree(1), "")])
        assert dlg.txt_summary.GetValue() == "Resume 1"
        dlg.Destroy()

    def test_element_sans_resume(self, frame):
        vide = FeedEntry(entry_id="x", title="T", url="https://a/x")
        dlg = NewItemsDialog(frame, [("ARTE", vide, "")])
        assert dlg.txt_summary.GetValue()      # message de repli, jamais vide
        dlg.Destroy()

    def test_format_de_l_abonnement_conserve(self, frame):
        """Chaque nouveaute repart avec le format choisi pour sa source."""
        dlg = NewItemsDialog(frame, [("Podcast", entree(1), "mp3")])
        assert dlg.get_selected()[0][2] == "mp3"
        dlg.Destroy()


class TestRoutageAuDemarrage:
    """Ce que devient une nouveaute relevee au lancement.

    On appelle la methode sur un objet minimal plutot que de construire toute
    la fenetre principale : ce qui est teste ici, c'est l'aiguillage — file
    d'attente, compteur du menu, ou ouverture de la fenetre — pas l'interface.
    """

    class Fausse:
        def __init__(self, **reglages):
            from app.core.settings import DEFAULTS
            self.settings = dict(DEFAULTS)
            self.settings.update(reglages)
            self._pending_new_items = {}
            self.enfilees = []
            self.compteur = None
            self.statuts = []
            self.fenetre_ouverte = []

        def _enqueue_url(self, url, fmt, **kw):
            self.enfilees.append((url, fmt))
            return True

        def _save_queue_now(self):
            self.sauvegarde = list(self.enfilees)
            return True

        def _update_subscriptions_label(self, n):
            self.compteur = n

        def set_status(self, message):
            self.statuts.append(message)

        def _show_new_items(self, fresh, subs_list):
            self.fenetre_ouverte.append(fresh)

    def _appel(self, faux, subs_list, fresh, monkeypatch):
        import wx

        from app.ui import main_window as mw
        monkeypatch.setattr(wx, "CallAfter",
                            lambda fn, *a, **kw: fn(*a, **kw))
        mw.MainWindow._on_subscriptions_checked(faux, fresh, subs_list)

    def _entrees(self, n=2):
        from app.core.subscriptions import FeedEntry
        return [FeedEntry(entry_id=f"id{i}", title=f"Video {i}",
                          url=f"https://exemple.test/{i}") for i in range(n)]

    def test_sans_automatisme_seul_le_compteur_bouge(self, appdata, monkeypatch):
        from app.core import subscriptions as subs
        sub = abonnement(sub_id="s1")
        faux = self.Fausse()
        self._appel(faux, [sub], {"s1": self._entrees(3)}, monkeypatch)
        assert faux.enfilees == []
        assert faux.compteur == 3
        assert faux.fenetre_ouverte == []
        # Rien n'est marque vu : fermer l'application ne perd pas les nouveautes.
        assert subs.load() == [] or sub.seen_ids == []

    def test_avec_automatisme_tout_part_en_file(self, appdata, monkeypatch):
        sub = abonnement(sub_id="s1", auto_download=True, format_spec="mp3")
        faux = self.Fausse()
        self._appel(faux, [sub], {"s1": self._entrees(2)}, monkeypatch)
        assert [f for _u, f in faux.enfilees] == ["mp3", "mp3"]
        assert faux.compteur == 0
        assert faux.sauvegarde == faux.enfilees
        assert sub.seen_ids == ["id0", "id1"]      # marque vu : pas deux fois

    def test_ancien_plafond_propose_sans_telecharger(self, appdata, monkeypatch):
        sub = abonnement(sub_id="s1", auto_download=True, review_legacy_feed=True)
        faux = self.Fausse()
        self._appel(faux, [sub], {"s1": self._entrees(3)}, monkeypatch)
        assert not faux.enfilees and faux.compteur == 3

    def test_echec_ecriture_file_garde_episode_non_vu(self, appdata, monkeypatch):
        sub = abonnement(sub_id="s1", auto_download=True)
        faux = self.Fausse()
        faux._save_queue_now = lambda: False
        self._appel(faux, [sub], {"s1": self._entrees(1)}, monkeypatch)
        assert not sub.seen_ids

    def test_format_de_l_abonnement_absent_suit_les_preferences(self, appdata,
                                                                monkeypatch):
        sub = abonnement(sub_id="s1", auto_download=True, format_spec="")
        faux = self.Fausse(post_processing="mp4")
        self._appel(faux, [sub], {"s1": self._entrees(1)}, monkeypatch)
        assert faux.enfilees[0][1] == "mp4"

    def test_reglage_fenetre_ouvre_la_liste(self, appdata, monkeypatch):
        """Nouveau reglage : « Ouvrir la fenetre des nouveautes »."""
        sub = abonnement(sub_id="s1")
        faux = self.Fausse(subscriptions_on_new="window")
        self._appel(faux, [sub], {"s1": self._entrees(2)}, monkeypatch)
        assert faux.fenetre_ouverte and len(faux.fenetre_ouverte[0]["s1"]) == 2

    def test_reglage_par_defaut_n_ouvre_rien(self, appdata, monkeypatch):
        """Le demarrage ne doit interrompre personne sans qu'on l'ait demande."""
        sub = abonnement(sub_id="s1")
        faux = self.Fausse(subscriptions_on_new="counter")
        self._appel(faux, [sub], {"s1": self._entrees(2)}, monkeypatch)
        assert faux.fenetre_ouverte == []

    def test_rien_de_neuf_ne_dit_rien(self, appdata, monkeypatch):
        faux = self.Fausse(subscriptions_on_new="window")
        self._appel(faux, [abonnement(sub_id="s1")], {}, monkeypatch)
        assert faux.compteur == 0
        assert faux.statuts == []
        assert faux.fenetre_ouverte == []
