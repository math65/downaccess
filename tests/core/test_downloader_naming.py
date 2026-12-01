"""Timecodes, noms de fichiers et estimation de taille."""

import pytest

from app.core.downloader import (
    _display_title,
    _enrich_arte_collection_titles,
    _domain_from_url,
    _fmt_size,
    _normalize_youtube_channel_url,
    _sanitize_dirname,
    _should_use_cookies,
    _target_ext,
    _timecode_for_filename,
    _title_template,
    estimate_total_bytes,
    format_timecode,
    parse_timecode,
)


class TestTimecodes:
    @pytest.mark.parametrize("texte,secondes", [
        ("0", 0),
        ("42", 42),
        ("4:20", 260),
        ("1:05:30", 3930),
        ("00:00:05", 5),
        (" 2:00 ", 120),
        ("1:30,5", 90.5),
    ])
    def test_lecture(self, texte, secondes):
        assert parse_timecode(texte) == pytest.approx(secondes)

    @pytest.mark.parametrize("texte", [
        "", "   ", "bidule", "1:2:3:4", "::", "1::30", "-5",
    ])
    def test_refuse_ce_qui_n_est_pas_un_moment(self, texte):
        with pytest.raises(ValueError):
            parse_timecode(texte)

    @pytest.mark.parametrize("secondes,attendu", [
        (0, "0:00"),
        (65, "1:05"),
        (260, "4:20"),
        (3930, "1:05:30"),
        (3600, "1:00:00"),
    ])
    def test_ecriture(self, secondes, attendu):
        assert format_timecode(secondes) == attendu

    def test_aller_retour(self):
        for secondes in (0, 7, 61, 599, 3661, 86399):
            assert parse_timecode(format_timecode(secondes)) == secondes

    def test_nom_de_fichier_sans_deux_points(self):
        """Windows interdit « : » dans un nom de fichier."""
        assert ":" not in _timecode_for_filename(3930)
        assert _timecode_for_filename(3930) == "1-05-30"

    def test_extrait_sans_fin_se_lit_fin(self):
        assert _timecode_for_filename(float("inf")) == "fin"


class TestNomsDeDossier:
    @pytest.mark.parametrize("brut,attendu", [
        ("Ma playlist", "Ma playlist"),
        (r'a/b\c:d*e?f"g<h>i|j', "a_b_c_d_e_f_g_h_i_j"),
        ("  espaces  ", "espaces"),
        ("...", "Playlist"),
        ("", "Playlist"),
    ])
    def test_nettoyage(self, brut, attendu):
        assert _sanitize_dirname(brut) == attendu


class TestTailleLisible:
    @pytest.mark.parametrize("octets,attendu", [
        (0, "0 Ko"),
        (2048, "2 Ko"),
        (1_048_576, "1 Mo"),
        (41_000_000, "39 Mo"),
        (2_360_000_000, "2.2 Go"),
    ])
    def test_formatage(self, octets, attendu):
        assert _fmt_size(octets) == attendu

    def test_valeur_negative_ne_casse_pas(self):
        assert _fmt_size(-1) == "0 Ko"


class TestExtensionCible:
    @pytest.mark.parametrize("spec,attendu", [
        ("mp3", "mp3"),
        ("m4a", "m4a"),
        ("mp4", "mp4"),
        ("auto", ""),            # le conteneur depend de la fusion
        ("amc_audio", ""),
        ("amc_video", ""),
        ("subtitles_only", ""),
    ])
    def test_connue_seulement_quand_c_est_certain(self, spec, attendu):
        assert _target_ext(spec, None) == attendu

    def test_format_manuel_reste_inconnu(self):
        """Regression : poser une pochette sur un conteneur inconnu ferait
        echouer un telechargement pourtant reussi."""
        assert _target_ext("mp4", "137+140") == ""


class TestEstimationTaille:
    def test_video_plus_audio(self):
        formats = [
            {"vcodec": "avc1", "acodec": "none", "filesize": 1000},
            {"vcodec": "none", "acodec": "mp4a", "filesize": 100},
        ]
        assert estimate_total_bytes(formats, "auto") == 1100

    def test_audio_seul_ne_compte_que_l_audio(self):
        formats = [
            {"vcodec": "avc1", "acodec": "none", "filesize": 1000},
            {"vcodec": "none", "acodec": "mp4a", "filesize": 100},
        ]
        assert estimate_total_bytes(formats, "mp3") == 100

    def test_repli_sur_debit_fois_duree(self):
        """france.tv n'annonce aucun filesize : sans ce repli la barre reste plate."""
        formats = [{"vcodec": "none", "acodec": "mp4a", "tbr": 128}]
        estime = estimate_total_bytes(formats, "mp3", duration=60)
        assert estime == pytest.approx(128 * 1000 / 8 * 60, rel=0.01)

    def test_sans_format_retourne_zero(self):
        assert estimate_total_bytes([], "auto") == 0


class TestUrlsYouTube:
    @pytest.mark.parametrize("url,attendu", [
        # Playlist « envois » auto-generee -> onglet Videos de la chaine
        ("https://www.youtube.com/playlist?list=UUabcdefghijklmnopqrstuv",
         "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv/videos"),
        # Chaine nue -> ajout de /videos
        ("https://www.youtube.com/@arte", "https://www.youtube.com/@arte/videos"),
        ("https://www.youtube.com/channel/UCabc", "https://www.youtube.com/channel/UCabc/videos"),
        ("https://www.youtube.com/user/quelquun", "https://www.youtube.com/user/quelquun/videos"),
    ])
    def test_reecrit_vers_l_onglet_videos(self, url, attendu):
        assert _normalize_youtube_channel_url(url) == attendu

    @pytest.mark.parametrize("url", [
        # Playlist curee : la reecrire perdrait le contenu demande
        "https://www.youtube.com/playlist?list=PLabcdef",
        # Onglet deja specifique
        "https://www.youtube.com/@arte/videos",
        # Autre site
        "https://vimeo.com/12345",
        # Video simple
        "https://www.youtube.com/watch?v=abc123",
    ])
    def test_laisse_le_reste_intact(self, url):
        assert _normalize_youtube_channel_url(url) == url


class TestDomainesEtCookies:
    @pytest.mark.parametrize("url,domaine", [
        ("https://www.youtube.com/watch?v=x", "youtube.com"),
        ("https://WWW.Arte.TV/fr/", "arte.tv"),
        ("https://sub.example.org/a", "sub.example.org"),
    ])
    def test_domaine(self, url, domaine):
        assert _domain_from_url(url) == domaine

    def test_cookies_par_site(self):
        settings = {"cookie_sites": ["youtube.com"]}
        assert _should_use_cookies(settings, "https://www.youtube.com/watch?v=x")
        assert _should_use_cookies(settings, "https://music.youtube.com/watch?v=x")
        assert not _should_use_cookies(settings, "https://vimeo.com/1")

    def test_liste_vide(self):
        assert not _should_use_cookies({"cookie_sites": []}, "https://youtube.com/x")


class TestTitreDistinctifArte:
    """Deux videos du meme programme Arte doivent donner deux fichiers.

    Regression signalee le 2026-08-26 : les six concerts du festival
    Cabaret Vert arrivaient tous sous le nom « Cabaret Vert 2026 », donc un
    seul fichier survivait. L'extracteur Arte de yt-dlp expose le SOUS-TITRE
    de la page comme `title` (commun a tout le festival) et le titre reel du
    concert comme `alt_title`.
    """

    ARTE = "https://www.arte.tv/fr/videos/133232-006-A/ofenbach/"

    def test_arte_prefixe_le_titre_par_alt_title(self):
        assert _title_template(self.ARTE, 100).startswith("%(alt_title&")

    @pytest.mark.parametrize("url", [
        "https://www.youtube.com/watch?v=abc123",
        "https://www.france.tv/france-2/journal-20h/1234-episode.html",
    ])
    def test_les_autres_sites_gardent_le_titre_seul(self, url):
        assert _title_template(url, 100) == "%(title).100s"

    def test_repli_sur_le_titre_seul_quand_le_budget_est_minuscule(self):
        """Chemin deja tres long : mieux vaut un titre court qu'un nom tronque
        des deux cotes."""
        assert _title_template(self.ARTE, 30) == "%(title).30s"

    def test_budget_respecte(self):
        """Garde-fou MAX_PATH : le gabarit ne doit pas depasser son budget."""
        import yt_dlp
        tmpl = _title_template(self.ARTE, 60) + ".%(ext)s"
        info = {"title": "T" * 200, "alt_title": "A" * 200, "ext": "mp4"}
        with yt_dlp.YoutubeDL({"quiet": True, "outtmpl": tmpl}) as ydl:
            nom = ydl.prepare_filename(info)
        assert len(nom) <= 60 + len(".mp4")

    def test_deux_concerts_donnent_deux_fichiers(self):
        """Le vrai symptome : meme `title`, `alt_title` different."""
        import yt_dlp
        tmpl = _title_template(self.ARTE, 100) + ".%(ext)s"
        noms = set()
        for groupe in ("Ofenbach", "Ultra Vomit", "Body Count & Ice-T"):
            info = {"title": "Cabaret Vert 2026", "alt_title": groupe, "ext": "mp4"}
            with yt_dlp.YoutubeDL({"quiet": True, "outtmpl": tmpl}) as ydl:
                noms.add(ydl.prepare_filename(info))
        assert len(noms) == 3
        assert any(n.startswith("Ofenbach - Cabaret Vert 2026") for n in noms)

    def test_sans_alt_title_le_nom_ne_change_pas(self):
        """Une video Arte hors collection garde son nom d'avant le correctif."""
        import yt_dlp
        tmpl = _title_template(self.ARTE, 100) + ".%(ext)s"
        info = {"title": "La loi de Teheran", "alt_title": None, "ext": "mp4"}
        with yt_dlp.YoutubeDL({"quiet": True, "outtmpl": tmpl}) as ydl:
            assert ydl.prepare_filename(info) == "La loi de Teheran.mp4"


class TestTitreAffiche:
    """La file d'attente doit afficher ce que portera le fichier."""

    def test_arte_affiche_le_nom_du_concert(self):
        info = {"title": "Cabaret Vert 2026", "alt_title": "Ofenbach",
                "webpage_url": "https://www.arte.tv/fr/videos/133232-006-A/ofenbach/"}
        assert _display_title(info) == "Ofenbach - Cabaret Vert 2026"

    def test_url_de_repli_quand_yt_dlp_ne_donne_pas_la_page(self):
        info = {"title": "Cabaret Vert 2026", "alt_title": "Ofenbach"}
        url = "https://www.arte.tv/fr/videos/133232-006-A/ofenbach/"
        assert _display_title(info, url) == "Ofenbach - Cabaret Vert 2026"

    def test_ailleurs_le_titre_reste_intact(self):
        info = {"title": "Ma video", "alt_title": "Autre chose",
                "webpage_url": "https://www.youtube.com/watch?v=abc"}
        assert _display_title(info) == "Ma video"

    def test_sans_alt_title(self):
        info = {"title": "La loi de Teheran", "alt_title": "",
                "webpage_url": "https://www.arte.tv/fr/videos/1-A/x/"}
        assert _display_title(info) == "La loi de Teheran"


class TestCollectionArteNommee:
    """Les entrees d'une collection Arte arrivent nues chez yt-dlp.

    `ArteTVPlaylistIE` renvoie de simples `url_result` : ni titre ni duree. La
    fenetre de selection n'avait donc que l'URL a annoncer au lecteur d'ecran.
    On complete depuis l'API EMAC, en rapprochant par identifiant de video.
    """

    COLLECTION = "https://www.arte.tv/fr/videos/RC-014468/cabaret-vert/"

    def _api(self, monkeypatch, decrites, appels=None):
        import app.core.site_search as site_search

        def faux(url):
            if appels is not None:
                appels.append(url)
            return decrites

        monkeypatch.setattr(site_search, "arte_collection_entries", faux)

    def test_complete_les_titres_manquants(self, monkeypatch):
        self._api(monkeypatch, [{
            "title": "Speed — Cabaret Vert 2026",
            "duration": 2882,
            "_summary": "Le groupe australien.",
            "webpage_url": "https://www.arte.tv/fr/videos/133232-001-A/speed/",
        }])
        entries = [{"url": "https://www.arte.tv/fr/videos/133232-001-A/speed/"}]
        _enrich_arte_collection_titles(self.COLLECTION, entries)
        assert entries[0]["title"] == "Speed — Cabaret Vert 2026"
        assert entries[0]["duration"] == 2882
        assert entries[0]["description"] == "Le groupe australien."

    def test_rapproche_meme_si_la_langue_ou_le_slug_different(self, monkeypatch):
        """Le meme episode s'atteint par plusieurs URL : seul l'id est fiable."""
        self._api(monkeypatch, [{
            "title": "Speed",
            "webpage_url": "https://www.arte.tv/de/videos/133232-001-A/autre-slug/",
        }])
        entries = [{"url": "https://www.arte.tv/fr/videos/133232-001-A/speed/"}]
        _enrich_arte_collection_titles(self.COLLECTION, entries)
        assert entries[0]["title"] == "Speed"

    def test_laisse_intactes_les_entrees_inconnues(self, monkeypatch):
        """Une grande collection d'archives n'est pas exposee en entier."""
        self._api(monkeypatch, [{
            "title": "Speed",
            "webpage_url": "https://www.arte.tv/fr/videos/133232-001-A/speed/",
        }])
        entries = [{"url": "https://www.arte.tv/fr/videos/999999-000-A/inconnue/"}]
        _enrich_arte_collection_titles(self.COLLECTION, entries)
        assert not entries[0].get("title")

    def test_ne_touche_pas_a_un_titre_deja_donne(self, monkeypatch):
        self._api(monkeypatch, [{
            "title": "Depuis l'API",
            "webpage_url": "https://www.arte.tv/fr/videos/133232-001-A/speed/",
        }])
        entries = [{"url": "https://www.arte.tv/fr/videos/133232-001-A/speed/",
                    "title": "Deja nomme"}]
        _enrich_arte_collection_titles(self.COLLECTION, entries)
        assert entries[0]["title"] == "Deja nomme"

    def test_aucun_appel_reseau_hors_arte(self, monkeypatch):
        appels = []
        self._api(monkeypatch, [], appels)
        entries = [{"url": "https://www.youtube.com/watch?v=abc"}]
        _enrich_arte_collection_titles(
            "https://www.youtube.com/playlist?list=PLabc", entries)
        assert appels == []

    def test_aucun_appel_si_tout_est_deja_nomme(self, monkeypatch):
        """Playlist Arte deja decrite : pas de requete inutile."""
        appels = []
        self._api(monkeypatch, [], appels)
        entries = [{"url": "https://www.arte.tv/fr/videos/133232-001-A/speed/",
                    "title": "Speed"}]
        _enrich_arte_collection_titles(self.COLLECTION, entries)
        assert appels == []

    def test_api_en_panne_ne_casse_rien(self, monkeypatch):
        import app.core.site_search as site_search

        def explose(url):
            raise OSError("reseau coupe")

        monkeypatch.setattr(site_search, "arte_collection_entries", explose)
        entries = [{"url": "https://www.arte.tv/fr/videos/133232-001-A/speed/"}]
        _enrich_arte_collection_titles(self.COLLECTION, entries)
        assert not entries[0].get("title")


class TestTitreDuFluxPourUnFichierNu:
    """Episode de podcast telecharge par l'adresse de son MP3.

    L'extracteur generique nomme le fichier d'apres l'adresse : chez
    Audiomeans (Europe 1), un identifiant — « 3bd7c59a-....mp3 ». Le titre de
    l'episode, connu du flux, doit l'emporter (remarque de Muriel, 2026-12-01).
    """

    UUID = "3bd7c59a-7fc7-469d-bc86-ec7a03849dd5"
    TITRE = "Michel Simon : « J'ai fait le premier film parlant en 1926 »"

    def _resoudre(self, extracteur, titre_flux):
        """Fait passer un resultat d'extraction par yt-dlp, comme au
        telechargement, et rend le nom de fichier calcule."""
        import yt_dlp
        from app.core.downloader import _TitleHintPP

        info = {
            "id": self.UUID, "title": self.UUID, "ext": "mp3",
            "url": f"https://audio.audiomeans.fr/file/x/{self.UUID}.mp3",
            "extractor": extracteur.lower(), "extractor_key": extracteur,
            "webpage_url": f"https://audio.audiomeans.fr/file/x/{self.UUID}.mp3",
        }
        opts = {"quiet": True, "simulate": True, "outtmpl": "%(title)s.%(ext)s"}
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.add_post_processor(_TitleHintPP(ydl, titre_flux), when="pre_process")
            resultat = ydl.process_ie_result(info, download=False)
            return ydl.prepare_filename(resultat), resultat

    def test_le_nom_du_fichier_prend_le_titre_du_flux(self):
        nom, resultat = self._resoudre("Generic", self.TITRE)
        assert nom.startswith("Michel Simon")
        assert self.UUID not in nom
        # Meme titre pour l'etiquette ID3, ecrite plus tard depuis `title`.
        assert resultat["title"] == self.TITRE

    def test_un_extracteur_dedie_garde_son_titre(self):
        """YouTube, Arte, france.tv : leur titre est le bon, on n'y touche pas."""
        _nom, resultat = self._resoudre("Youtube", self.TITRE)
        assert resultat["title"] == self.UUID

    def test_sans_titre_connu_rien_ne_change(self):
        _nom, resultat = self._resoudre("Generic", "")
        assert resultat["title"] == self.UUID

    @pytest.mark.parametrize("info,attendu", [
        ({"extractor_key": "Generic"}, True),
        ({"extractor": "generic"}, True),
        ({"extractor_key": "Youtube"}, False),
        ({}, False),
    ])
    def test_seul_l_extracteur_generique_est_concerne(self, info, attendu):
        from app.core.downloader import uses_title_hint
        assert uses_title_hint(info) is attendu
