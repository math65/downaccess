import copy
import json
import os
from pathlib import Path

DEFAULTS: dict = {
    "download_folder": str(Path.home() / "Downloads"),
    "max_concurrent_downloads": 2,
    "concurrent_fragments": 1,      # 1=désactivé, >1=fragments en parallèle (-N)
    # Pause (minutes) quand un site oppose son controle anti-robot : la file
    # attend puis repart seule (demande de Brad). Doublee si le controle
    # revient aussitot, plafonnee a 60. 0 = ancien comportement (echecs).
    "bot_check_pause_minutes": 5,
    # Secondes minimum entre deux demarrages de telechargement : espace les
    # requetes vers le site, contre son controle anti-robot. 0 = aucun delai.
    "delay_between_downloads": 0,
    "post_processing": "auto",      # format par défaut (codes de add_url_dialog) :
                                    # auto | mp4 | mp3 | m4a | amc_video | amc_audio
    "open_folder_when_done": False,
    "remove_completed": False,      # retirer de la liste les telechargements termines
    "amc_path": "",                  # emplacement de l'exe AMC (vide = détection auto)
    "ffmpeg_path": "ffmpeg",
    "proxy_http": "",
    "proxy_socks": "",
    "user_agent": "",
    "ratelimit_bytes": 0,           # 0 = illimité, sinon octets/seconde
    "auto_subtitles": False,
    "subtitle_langs": ["fr", "en"],
    "subtitle_format": "srt",       # srt | vtt | original
    "subtitle_mode": "separate",    # separate | embed | burn
    "audio_description_mode": "ask",    # sur france.tv/arte, que faire des pistes :
                                        # ask | ad_only | original_and_ad | original_only
    "embed_metadata": True,        # titre/artiste/album + pochette + chapitres
                                   # dans les fichiers produits (MP3, M4A, MP4)
    "chapters_mode": "embed",      # que faire des chapitres d'une video :
                                   # embed  = un seul fichier, reperes dedans
                                   # split  = un fichier par chapitre
                                   # ignore = aucun repere
    "subscriptions_check_on_start": True,   # relever les abonnements au lancement
    "subscriptions_announce": False,        # annoncer vocalement les nouveautes
    "subscriptions_on_new": "counter",      # au lancement : counter | window
    "subscriptions_daily_only": False,      # ne pas relever plus d'une fois par jour
    "subscriptions_default_format": "",     # format des nouveaux abonnements ("" = preferences)
                                            # (silencieux par defaut, cf. regle UX)
    "organize_by_site": False,
    "organize_by_playlist": False,
    "playlist_numbering": 0,       # 0=original, 1=séquentiel, 2=aucun
    "search_last_site": "ytsearch",  # site de la derniere recherche (Ctrl+F) :
                                     # la fenetre le repropose a l'ouverture
    "playlist_full_harvest_auto": False,  # récupérer auto les playlists plafonnées
                                          # via le navigateur (sans redemander)
    "download_announcements": "always",  # always | foreground | never
                                          # annonces vocales début/fin de téléchargement
    "clipboard_monitor": False,
    "ytdlp_extra_opts": [],
    "user_email": "",
    "cookie_sites": [],
    "intercept_use_page_title": True,
    # Moteur de navigation de l'extraction guidée :
    #   "auto"     -> WebView2 (fourni par Windows) s'il est present, sinon
    #                 le navigateur installe ;
    #   "webview2" -> WebView2, avec repli silencieux s'il manque ;
    #   "browser"  -> toujours le navigateur installe (Chrome/Edge/Brave).
    # Les deux moteurs se pilotent par le meme protocole (CDP) : le reste de
    # l'extraction est rigoureusement identique. Voir app/core/webview_host.py.
    "uge_engine": "auto",
    "browser_choice": "auto",      # navigateur pour l'extraction guidée et la
                                   # connexion : auto | chrome | edge | brave
    "results_paging": "pages",     # parcours des résultats de recherche :
                                   # pages = boutons Page précédente/suivante
                                   # continuous = la suite se charge en bas de liste
    # Cocher d'office les resultats d'une recherche. Qui enchaine les
    # playlists cochait ses vingt lignes une par une a chaque fois (demande de
    # Brad, 2026-09-01). Faux par defaut : cocher tout d'office sur une
    # recherche large enverrait beaucoup de choses en file sans qu'on l'ait
    # voulu — c'est un choix a poser, pas a subir.
    "search_check_all": False,
    # Reprendre au demarrage les telechargements non termines de la session
    # precedente. Sans cela, fermer l'application perdait tout ce qui n'avait
    # pas abouti — l'historique ne garde que les reussites.
    "resume_queue_on_start": True,
    # Enfiler d'office toutes les videos d'une playlist, sans passer par la
    # fenetre de selection. Qui remplit un disque externe de playlists devait
    # confirmer chaque liste une par une (demande de Brad, 2026-09-01). Faux
    # par defaut : sauter une fenetre de confirmation ne doit pas arriver par
    # surprise, ca se demande — la case vit dans cette meme fenetre.
    "playlist_download_all": False,
    "suppressed_warnings": [],     # clés des avertissements masqués
    # Dialogues d'explication montres UNE SEULE fois. Ils doivent figurer ici :
    # `load()` ne conserve que les cles presentes dans DEFAULTS, donc une cle
    # absente est ecrite sur le disque puis jetee au demarrage suivant — et le
    # dialogue revenait a chaque lancement.
    "_uge_intro_shown": False,
    "_login_intro_shown": False,
    "language": "auto",            # auto | fr | en
    "install_id": "",              # identifiant anonyme d'installation (généré au 1er lancement)
    "seen_announcements": [],      # ids des annonces "once" déjà affichées
}


def _config_dir() -> Path:
    appdata = os.environ.get("APPDATA", str(Path.home()))
    path = Path(appdata) / "DownAccess"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _config_file() -> Path:
    return _config_dir() / "settings.json"


def load() -> dict:
    # Copie PROFONDE : plusieurs valeurs par defaut sont des listes, et le code
    # appelant y ajoute parfois un element en place (`cookie_sites.append(...)`,
    # `seen_announcements.append(...)`). Avec une copie de surface, ces ajouts
    # modifieraient DEFAULTS lui-meme et se retrouveraient dans une
    # configuration neuve chargee plus tard dans la meme session.
    cfg = copy.deepcopy(DEFAULTS)
    saved: dict = {}
    try:
        with open(_config_file(), encoding="utf-8") as f:
            saved = json.load(f)
        cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    except (json.JSONDecodeError, OSError):
        # Fichier tronque ou illisible (coupure de courant, disque plein au
        # moment de l'ecriture) : on repart des valeurs par defaut plutot que
        # de refuser de demarrer. `history` et `subscriptions` font de meme.
        pass
    # Migration : l'ancien code de format par défaut « none » correspond
    # désormais à « auto » (vocabulaire unifié avec le dialogue d'ajout).
    if cfg.get("post_processing") == "none":
        cfg["post_processing"] = "auto"
    # Migration : la case « un fichier par chapitre » est devenue un choix a
    # trois entrees. Qui l'avait cochee garde son comportement ; les autres
    # basculent sur le defaut (« embed »), qui est ce qui se passait deja.
    if "chapters_mode" not in saved and saved.get("split_chapters"):
        cfg["chapters_mode"] = "split"
    return cfg


def save(settings: dict) -> None:
    with open(_config_file(), "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)


def toggle_download_announcements(settings: dict) -> bool:
    """Coupe ou rétablit les annonces vocales de téléchargement (Ctrl+Maj+A).

    Couper retient le mode d'avant (« toujours » ou « au premier plan ») pour
    le rendre au rallumage : on ne veut pas écraser le choix fait dans les
    Préférences. Modifie `settings` en place ; renvoie True si les annonces
    sont maintenant actives.
    """
    mode = settings.get("download_announcements", "always")
    if mode != "never":
        settings["download_announcements_before_mute"] = mode
        settings["download_announcements"] = "never"
        return False
    before = settings.get("download_announcements_before_mute", "always")
    if before not in ("always", "foreground"):
        before = "always"
    settings["download_announcements"] = before
    return True
