# Notes de mémoire à intégrer

Écrites le 1er décembre 2026 depuis une session cloud, sans accès au PC.
Sur le PC : demander à Claude de les intégrer à sa mémoire (une note par
section), puis supprimer ce fichier.

---

## 1. Titre des podcasts (projet)

Un épisode de podcast se télécharge par l'adresse de son MP3 (l'« enclosure »
du flux RSS), traitée par l'extracteur **générique** de yt-dlp, qui prend le
nom du fichier pour titre. Chez Audiomeans (Europe 1 et beaucoup d'autres),
c'est un identifiant : `3bd7c59a-….mp3`.

Depuis la 0.2.11, `title_hint` (le titre connu à l'ajout, depuis le flux ou la
playlist) suit l'élément :
`_enqueue_url` → `QueueManager.add` → `QueueItem` → `queue_store` (survit à la
fermeture) → `Downloader.download`. Là, `_TitleHintPP` (pre_process) remplace
le titre, **uniquement si l'extracteur est Generic** (`uses_title_hint`). Le
nom du fichier et l'étiquette ID3 en profitent tous les deux.

**À appliquer :** tout nouveau chemin qui met en file une URL dont le titre est
déjà connu doit passer `title_hint`, relances comprises (F2, cookies, MP3, file
reprise au lancement : `_dl_data["title_hint"]`).

## 2. Site de recherche mémorisé (projet)

La fenêtre de recherche (Ctrl+F) repartait toujours sur YouTube : des
utilisateurs croyaient qu'Arte et france.tv ne donnaient rien. Depuis la
0.2.11, elle retient le dernier site (réglage `search_last_site`) et l'annonce
à l'ouverture (« Site : Arte. »).

**À appliquer :** face à un « je ne trouve que des résultats YouTube », penser
d'abord à la liste « Site » de la fenêtre de recherche, pas aux Préférences.

## 3. Publication d'une version (référence)

La branche par défaut est **master** (pas main). Les étapes :

1. Commit « chore: notes de version X » sur master : `RELEASE_NOTES.md` et
   `RELEASE_NOTES.en.md`, première ligne « ## DownAccess X », sinon le
   contrôle préalable refuse.
2. Workflow « Publier une version » en essai à blanc (publier décoché) : il
   construit l'installeur et lance les tests Windows, fenêtres comprises.
3. Même workflow avec publier coché : il pousse lui-même « chore: version X »
   et crée la release.

Depuis une session cloud :
`gh api -X POST repos/math65/downaccess/actions/workflows/release.yml/dispatches -f ref=master -f 'inputs[version]=X' -F 'inputs[publier]=true'`

La 0.2.11 a été publiée le 1er décembre 2026 (titres des podcasts et site de
recherche retenu), après les remarques de Muriel. La réponse lui a été envoyée
le même jour.

## 4. Sessions cloud (retour d'expérience)

- wxPython ne s'installe pas sous Linux (pas de GTK) : `uv sync` échoue. Pour
  les tests core, prendre un venv séparé avec yt-dlp, pytest, mistune, polib,
  psutil, mutagen, curl_cffi et imageio-ffmpeg.
- Deux tests échouent forcément sous Linux (`test_volume_absent_detecte`,
  `test_chrome_orphelin_ferme_meme_si_edge_est_demande`) : ce n'est pas une
  régression. Les tests des fenêtres ne tournent que sur le runner Windows.
- Le PC Windows n'est pas relié à Remote Control : une session cloud ne peut
  pas écrire dans sa mémoire.
- Toujours répondre en français, récapitulatifs techniques compris.
