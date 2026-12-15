"""Cycle de vie d'un abonnement : creation, releve, marquage, persistance.

Le reseau est remplace par les fixtures : chaque test controle exactement ce
que « publie » le flux, ce qui permet de verifier des scenarios impossibles a
provoquer sur un vrai site (une video retiree, un serveur en panne).
"""

import json

import pytest

from app.core import subscriptions as subs
from tests.conftest import read_fixture

ATOM = read_fixture("youtube_channel.atom.xml")


@pytest.fixture
def flux_fige(monkeypatch):
    """Remplace le reseau par un flux qu'on pilote depuis le test."""
    etat = {"data": ATOM}

    def faux_get(url):
        if isinstance(etat["data"], Exception):
            raise etat["data"]
        return etat["data"]

    monkeypatch.setattr(subs, "_http_get", faux_get)
    return etat


def abonnement(**kw):
    defauts = {"sub_id": "abc", "title": "ARTE", "url": "https://youtube.com/@arte",
               "feed_url": "https://youtube.com/feeds/videos.xml?channel_id=UC1",
               "kind": subs.KIND_YOUTUBE}
    defauts.update(kw)
    return subs.Subscription(**defauts)


class TestCreation:
    def test_marque_tout_le_passe_comme_vu(self, flux_fige):
        """S'abonner veut dire « previens-moi de ce qui arrive », pas
        « deverse-moi les quinze dernieres videos »."""
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1")
        assert len(sub.seen_ids) == 3
        assert subs.check(sub) == []

    def test_reprend_le_titre_du_flux(self, flux_fige):
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1")
        assert sub.title == "ARTE"

    def test_titre_impose_par_l_utilisateur(self, flux_fige):
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1",
                          title="Ma chaine preferee")
        assert sub.title == "Ma chaine preferee"

    def test_conserve_le_format_et_l_automatisme(self, flux_fige):
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1",
                          format_spec="mp3", auto_download=True)
        assert sub.format_spec == "mp3"
        assert sub.auto_download is True

    def test_rattrapage_propose_tout_le_catalogue(self, flux_fige):
        """En decouvrant un podcast on veut souvent ses anciens episodes. Sans
        cette option ils resteraient invisibles a jamais : aucune verification
        ulterieure ne peut faire reapparaitre une entree marquee comme vue."""
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1",
                          catch_up=True)
        assert sub.seen_ids == []
        assert len(subs.check(sub)) == 3

    def test_sans_rattrapage_le_passe_reste_invisible(self, flux_fige):
        """Le defaut ne change pas : c'est le comportement voulu."""
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1",
                          catch_up=False)
        assert subs.check(sub) == []

    def test_rattrapage_n_empeche_pas_de_marquer_vu(self, flux_fige):
        """Une fois les entrees proposees et traitees, elles ne doivent plus
        revenir a la verification suivante."""
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1",
                          catch_up=True)
        subs.mark_seen(sub, subs.check(sub))
        assert subs.check(sub) == []


class TestReleve:
    def test_detecte_ce_qui_est_nouveau(self, flux_fige):
        sub = abonnement(seen_ids=[])
        assert len(subs.check(sub)) == 3

    def test_ne_remonte_que_l_inconnu(self, flux_fige):
        _titre, entries = subs.parse_feed(ATOM)
        sub = abonnement(seen_ids=[entries[0].entry_id])
        nouveaux = subs.check(sub)
        assert len(nouveaux) == 2
        assert entries[0].entry_id not in [e.entry_id for e in nouveaux]

    def test_ne_modifie_pas_l_abonnement(self, flux_fige):
        """Fermer la fenetre sans rien faire ne doit pas perdre les nouveautes :
        c'est l'appelant qui decide quand marquer comme vu."""
        sub = abonnement(seen_ids=[])
        subs.check(sub)
        assert sub.seen_ids == []

    def test_marquage_puis_plus_rien(self, flux_fige):
        sub = abonnement(seen_ids=[])
        subs.mark_seen(sub, subs.check(sub))
        assert subs.check(sub) == []

    def test_marquage_sans_doublon(self, flux_fige):
        sub = abonnement(seen_ids=[])
        nouveaux = subs.check(sub)
        subs.mark_seen(sub, nouveaux)
        subs.mark_seen(sub, nouveaux)
        assert len(sub.seen_ids) == len(set(sub.seen_ids)) == 3

    def test_catalogue_long_sans_rotation_des_nouveautes(self, appdata, monkeypatch, flux_fige):
        flux = [subs.FeedEntry(entry_id=str(i)) for i in range(701)]
        monkeypatch.setattr(subs, "fetch_entries", lambda *a: ("titre", flux))
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1")
        assert subs.check(sub) == []
        flux.insert(0, subs.FeedEntry(entry_id="nouveau"))
        assert subs.check(sub) == flux[:1]
        subs.mark_seen(sub, flux[:1])
        subs.save([sub])
        assert subs.check(subs.load()[0]) == []

    def test_fusion_du_releve_et_des_modifications(self, appdata):
        avant = [abonnement(sub_id="a"), abonnement(sub_id="b")]
        subs.touch(avant[0])
        subs.save([abonnement(sub_id="a", format_spec="mp3", seen_ids=["1"]),
                   abonnement(sub_id="c")])
        flux = [subs.FeedEntry(entry_id=str(i)) for i in (1, 2)]
        apres, fresh = subs.merge_check(avant, {"a": flux, "b": flux})
        assert [s.sub_id for s in apres] == ["a", "c"]
        assert apres[0].format_spec == "mp3"
        assert apres[0].last_checked == avant[0].last_checked
        assert fresh == {"a": flux[1:]}

    def test_horodatage_de_verification(self, flux_fige):
        sub = abonnement()
        assert sub.last_checked_label() == "jamais"
        subs.touch(sub)
        assert sub.last_checked_label() != "jamais"


class TestReleveGroupe:
    def test_un_flux_en_panne_n_empeche_pas_les_autres(self, monkeypatch):
        """Regression de conception : une chaine dont l'adresse a change ne
        doit jamais masquer les nouveautes des autres abonnements."""
        def faux_get(url):
            if "casse" in url:
                raise subs.FeedError("Le serveur a repondu 404 (Not Found).")
            return ATOM

        monkeypatch.setattr(subs, "_http_get", faux_get)
        bon = abonnement(sub_id="bon", seen_ids=[])
        casse = abonnement(sub_id="casse", title="Chaine morte",
                           feed_url="https://exemple.org/casse.xml")

        fresh, errors = subs.check_all([casse, bon])
        assert len(fresh["bon"]) == 3
        assert "casse" not in fresh
        assert len(errors) == 1
        assert "Chaine morte" in errors[0]

    def test_aucune_nouveaute(self, flux_fige):
        _titre, entries = subs.parse_feed(ATOM)
        sub = abonnement(seen_ids=[e.entry_id for e in entries])
        fresh, errors = subs.check_all([sub])
        assert fresh == {}
        assert errors == []

    def test_erreur_inattendue_est_capturee(self, monkeypatch):
        def explose(url):
            raise RuntimeError("panne imprevue")
        monkeypatch.setattr(subs, "_http_get", explose)
        fresh, errors = subs.check_all([abonnement()])
        assert fresh == {}
        assert len(errors) == 1


class TestPersistance:
    def test_aller_retour(self, appdata, flux_fige):
        sub = subs.create("https://www.youtube.com/feeds/videos.xml?channel_id=UC1",
                          format_spec="mp3", auto_download=True)
        subs.save([sub])
        recharge = subs.load()
        assert len(recharge) == 1
        assert recharge[0].title == sub.title
        assert recharge[0].format_spec == "mp3"
        assert recharge[0].auto_download is True
        assert recharge[0].seen_ids == sub.seen_ids

    def test_ancienne_limite_pas_de_telechargement_massif(self, appdata):
        ancien = {"sub_id": "s1", "seen_ids": [str(i) for i in range(500)]}
        subs._store_file().write_text(json.dumps({"subscriptions": [ancien]}), encoding="utf-8")
        sub, = subs.load()
        assert sub.review_legacy_feed
        subs.mark_seen(sub, [subs.FeedEntry(entry_id="501")])
        subs.save([sub])
        assert not subs.load()[0].review_legacy_feed
        subs.save([abonnement(seen_ids=ancien["seen_ids"])])
        assert not subs.load()[0].review_legacy_feed

    def test_fichier_absent(self, appdata):
        assert subs.load() == []

    def test_fichier_corrompu_ne_fait_pas_planter(self, appdata):
        chemin = appdata / "DownAccess" / "subscriptions.json"
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text("{ pas du json", encoding="utf-8")
        assert subs.load() == []

    def test_champ_inconnu_ignore(self, appdata):
        """Un fichier ecrit par une version future ne doit pas tout casser."""
        chemin = appdata / "DownAccess" / "subscriptions.json"
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(json.dumps({"version": 99, "subscriptions": [
            {"sub_id": "x", "title": "T", "champ_du_futur": 1}]}), encoding="utf-8")
        charge = subs.load()
        assert len(charge) == 1
        assert charge[0].title == "T"

    def test_identifiant_manquant_regenere(self, appdata):
        chemin = appdata / "DownAccess" / "subscriptions.json"
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(json.dumps({"subscriptions": [{"title": "Sans id"}]}),
                          encoding="utf-8")
        assert subs.load()[0].sub_id

    def test_ecriture_atomique_sans_residu(self, appdata, flux_fige):
        """Une coupure pendant la sauvegarde ne doit pas laisser un fichier
        tronque qui ferait perdre tous les abonnements."""
        subs.save([abonnement()])
        fichiers = {p.name for p in (appdata / "DownAccess").iterdir()}
        assert "subscriptions.json" in fichiers
        assert not any(f.endswith(".tmp") for f in fichiers)


# --- Collections Arte ---------------------------------------------------------

COLLECTION = "https://www.arte.tv/fr/videos/RC-014468/cabaret-vert/"

VIDEOS_ARTE = [
    {"title": "Speed — Cabaret Vert 2026",
     "webpage_url": "https://www.arte.tv/fr/videos/133232-001-A/speed/",
     "_published": "2026-08-20T15:00:00Z", "_summary": "Punk australien."},
    {"title": "Ofenbach — Cabaret Vert 2026",
     "webpage_url": "https://www.arte.tv/fr/videos/133232-006-A/ofenbach/",
     "_published": "2026-08-23T17:00:00Z", "_summary": ""},
]


@pytest.fixture
def arte_fige(monkeypatch):
    """Remplace l'API d'Arte par une collection qu'on pilote depuis le test.

    `_http_get` est neutralise : une collection Arte n'a pas de flux, elle ne
    doit passer par aucune requete de flux.
    """
    etat = {"titre": "Cabaret Vert", "videos": list(VIDEOS_ARTE)}
    import app.core.site_search as site_search

    monkeypatch.setattr(site_search, "arte_program",
                        lambda url: (etat["titre"], etat["videos"]))
    monkeypatch.setattr(site_search, "arte_collection_entries",
                        lambda url: etat["videos"])

    def pas_de_flux(url):
        raise AssertionError("une collection Arte n'a pas de flux a telecharger")

    monkeypatch.setattr(subs, "_http_get", pas_de_flux)
    return etat


class TestCollectionArte:
    """Arte ne publie aucun flux : ses collections se suivent via son API."""

    def test_reconnue_comme_collection(self, arte_fige):
        feed, kind, titre = subs.resolve_feed(COLLECTION)
        assert kind == subs.KIND_ARTE
        assert titre == "Cabaret Vert"
        assert feed == COLLECTION

    def test_libelle_de_type(self):
        assert abonnement(kind=subs.KIND_ARTE).kind_label() == "Collection Arte"

    def test_abonnement_complet(self, arte_fige):
        sub = subs.create(COLLECTION)
        assert sub.title == "Cabaret Vert"
        assert sub.kind == subs.KIND_ARTE
        assert len(sub.seen_ids) == 2
        assert subs.check(sub) == []

    def test_identifiant_stable_et_non_l_adresse(self, arte_fige):
        """L'id Arte survit a un changement de langue ou de slug dans l'URL ;
        l'adresse, non. Sans ca, une video deja vue reapparaitrait."""
        sub = subs.create(COLLECTION)
        assert "133232-001-A" in sub.seen_ids

    def test_nouvelle_video_detectee(self, arte_fige):
        sub = subs.create(COLLECTION)
        arte_fige["videos"].append({
            "title": "Marguerite — Cabaret Vert 2026",
            "webpage_url": "https://www.arte.tv/fr/videos/133232-004-A/marguerite/",
            "_published": "2026-08-25T10:00:00Z",
        })
        neuf = subs.check(sub)
        assert [e.title for e in neuf] == ["Marguerite — Cabaret Vert 2026"]
        assert neuf[0].url.endswith("/marguerite/")

    def test_la_plus_recente_d_abord(self, arte_fige):
        sub = subs.create(COLLECTION, catch_up=True)
        titres = [e.title for e in subs.check(sub)]
        assert titres[0].startswith("Ofenbach")      # 23/08 avant 20/08
        assert subs.check(sub)[0].published_label() == "23/08/2026"

    def test_resume_conserve(self, arte_fige):
        sub = subs.create(COLLECTION, catch_up=True)
        speed = next(e for e in subs.check(sub) if e.title.startswith("Speed"))
        assert speed.summary == "Punk australien."

    def test_collection_vide_le_dit(self, arte_fige):
        arte_fige["videos"] = []
        with pytest.raises(subs.FeedError):
            subs.resolve_feed(COLLECTION)

    def test_repli_sur_l_api_web_sans_jeton(self, arte_fige, monkeypatch):
        """Jeton indisponible : mieux vaut suivre une partie de la collection
        que de refuser l'abonnement."""
        import app.core.site_search as site_search
        monkeypatch.setattr(site_search, "arte_program", lambda url: ("", []))
        _feed, kind, titre = subs.resolve_feed(COLLECTION)
        assert kind == subs.KIND_ARTE
        assert titre == ""                     # l'appelant retombe sur l'URL
        assert len(subs.create(COLLECTION).seen_ids) == 2


class TestReleveUneFoisParJour:
    """Reglage « au plus une fois par jour » : qui ouvre l'app dix fois dans la
    journee n'a pas besoin de dix releves — le catalogue d'une chaine ne bouge
    pas entre deux lancements."""

    def test_deja_releve_aujourd_hui(self):
        from datetime import UTC, datetime
        sub = abonnement(last_checked=datetime.now(UTC).isoformat())
        assert subs.checked_today([sub])

    def test_releve_d_hier(self):
        from datetime import UTC, datetime, timedelta
        hier = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        assert not subs.checked_today([abonnement(last_checked=hier)])

    def test_jamais_releve(self):
        assert not subs.checked_today([abonnement(last_checked="")])
        assert not subs.checked_today([])

    def test_date_illisible_ne_bloque_pas_le_releve(self):
        """Un fichier abime ne doit pas priver l'utilisateur de ses nouveautes."""
        assert not subs.checked_today([abonnement(last_checked="n'importe quoi")])

    def test_un_seul_abonnement_recent_suffit(self):
        from datetime import UTC, datetime, timedelta
        vieux = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        recent = datetime.now(UTC).isoformat()
        assert subs.checked_today([abonnement(sub_id="a", last_checked=vieux),
                                   abonnement(sub_id="b", last_checked=recent)])


class TestReleveAuLancement:
    """Le relevé du démarrage tourne dans un thread : rien de ce qui s'y passe
    ne doit pouvoir empêcher l'application de démarrer ni les nouveautés
    d'arriver jusqu'à l'utilisateur.
    """

    def test_un_abonnement_qui_explose_n_emporte_pas_les_autres(self, monkeypatch):
        bon = abonnement(sub_id="ok")
        casse = abonnement(sub_id="ko", feed_url="https://exemple.test/casse")

        def faux_get(url):
            if "casse" in url:
                raise ValueError("reponse impossible a lire")
            return ATOM

        monkeypatch.setattr(subs, "_http_get", faux_get)
        fresh, errors = subs.check_all([casse, bon])
        assert "ok" in fresh
        assert len(errors) == 1

    def test_un_abonnement_qui_disparait_du_reseau_est_signale(self, monkeypatch):
        def injoignable(url):
            raise subs.FeedError("serveur muet")

        monkeypatch.setattr(subs, "_http_get", injoignable)
        fresh, errors = subs.check_all([abonnement()])
        assert fresh == {}
        assert errors and "serveur muet" in errors[0]
