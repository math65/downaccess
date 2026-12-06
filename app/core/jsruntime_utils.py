"""
Résolution du moteur JavaScript pour yt-dlp.

Depuis 2026, yt-dlp EXIGE un moteur JS externe pour résoudre le challenge de
signature/`n` de YouTube (sinon « Only images available » / « Requested format
is not available »). On embarque QuickJS-ng (`qjs.exe`, ~2 Mo) — le solveur
Le solveur lui-même (paquet `yt-dlp-ejs`) doit être à la version exacte
qu'exige yt-dlp : l'updater l'installe à côté de la copie AppData de yt-dlp
(voir `updater.ensure_ejs`), et `remote_components` sert de filet.

Priorité :
  1. Bundle PyInstaller : _internal/qjs.exe (à côté de l'exe)
  2. Développement : assets/qjs.exe (voir scripts/update_jsruntime.py)
  3. Aucun -> repli sur la détection système par yt-dlp (node/deno/quickjs)
"""
import sys
from pathlib import Path


def get_js_runtime_path() -> str | None:
    """Chemin du qjs.exe embarqué, ou None si introuvable."""
    if getattr(sys, "frozen", False):
        bundled = Path(sys.executable).parent / "_internal" / "qjs.exe"
        if bundled.exists():
            return str(bundled)

    dev_path = Path(__file__).parent.parent.parent / "assets" / "qjs.exe"
    if dev_path.exists():
        return str(dev_path)

    return None


def get_js_runtimes_opt() -> dict:
    """Valeur pour l'option yt-dlp `js_runtimes`.

    Si QuickJS est embarqué, on le désigne explicitement par son chemin.
    Sinon (dev sans qjs), on laisse yt-dlp chercher un runtime système.
    """
    path = get_js_runtime_path()
    if path:
        return {"quickjs": {"path": path}}
    return {"node": {}, "deno": {}, "quickjs": {}}


def get_remote_components_opt() -> list[str]:
    """Valeur pour l'option yt-dlp `remote_components`.

    Filet de sécurité : si le paquet `yt-dlp-ejs` disponible n'est pas la
    version qu'exige yt-dlp (nightly plus récent que le solveur installé),
    yt-dlp télécharge le solveur correspondant depuis les releases GitHub de
    yt-dlp/ejs (empreinte vérifiée, puis mis en cache). Il n'est utilisé
    qu'à défaut du paquet local : sans lui, toutes les vidéos YouTube
    échouaient en « Requested format is not available » (décembre 2026).
    """
    return ["ejs:github"]
