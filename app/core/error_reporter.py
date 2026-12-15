"""
Rapport d'erreur DownAccess.
Construit et envoie un rapport multipart/form-data au backend app-backend via
HTTPS, sur la route générique /api/feedback/report (payload `app` + `sections`).
"""
import importlib.metadata
import io
import json
import platform
import re
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, UTC
from urllib.parse import urlsplit
from collections.abc import Callable

from app.version import __version__
from app.core.i18n import _translate as _

REPORT_URL  = "https://mathieumartin.ovh/api/feedback/report"
CONTACT_URL = "https://mathieumartin.ovh/api/feedback/contact"
_BEARER     = "a5b84358b988e5e1fecbf2bc28191bb279db2769bf95c2b0df74b4246dabd93e"
_APP_ID     = "downaccess"

MAX_VERBOSE  = 100_000   # caractères
_MAX_COMMENT  =   2_000

# Libellés lisibles des clés system_info. La route générique /api/feedback/report
# ne libelle rien (contrairement à l'ancien adaptateur legacy) : on relabellise
# donc côté client. En français codé en dur — l'email part vers le développeur,
# pas vers l'utilisateur. Identique à downAccessLabels du backend Go.
_SYSTEM_INFO_LABELS = {
    "python":           "Python",
    "wxpython":         "wxPython",
    "ffmpeg":           "FFmpeg",
    "ram_available_mb": "RAM disponible (Mo)",
    "ram_total_mb":     "RAM totale (Mo)",
    "os_platform":      "Plateforme OS",
    "os_edition":       "Édition Windows",
    "architecture":     "Architecture",
    "cpu":              "Processeur",
    "cpu_count":        "Cœurs CPU",
    "disk_free_gb":     "Disque libre (Go)",
    "disk_total_gb":    "Disque total (Go)",
    "system_locale":    "Locale système",
    "app_language":     "Langue de l'application",
    "screen_reader":    "Lecteur d'écran",
    "frozen":           "Exécutable compilé",
}


def _domain(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _clean_error(text: str) -> str:
    """Les erreurs peuvent contenir des URL signées, chemins et en-têtes."""
    lines = []
    for line in (text or "").splitlines():
        if re.search(r"(?i)cookie|authorization|bearer|password|token|proxy|api[_-]?key", line):
            continue
        line = re.sub(r"(?i)https?://\S+", lambda m: _domain(m[0]), line)
        line = re.sub(r"(?i)(?:[a-z]:[\\/]|\\\\|/(?:home|Users)/).*", "[chemin]", line)
        lines.append(line)
    return "\n".join(lines)


def build_report(
    url: str,
    site: str,
    format_spec: str,
    error_message: str,
    verbose_log: str,
    user_comment: str,
    email: str = "",
    preferences: dict | None = None,
    queue_state: dict | None = None,
    system_info: dict | None = None,
    extra_sections: dict | None = None,
    subject_label: str = "",
) -> dict:
    try:
        ytdlp_ver = importlib.metadata.version("yt-dlp")
    except Exception:
        ytdlp_ver = "inconnu"

    now = datetime.now(UTC)
    site_label = _clean_error(site) or "inconnu"

    # Sections de l'email, dans l'ordre d'affichage (préservé jusqu'au rendu :
    # dict ordonné -> json.dumps -> décodeur ordonné côté backend). Le type de
    # chaque section est déduit par la route d'après la forme des données
    # (objet -> table clé/valeur, objet avec active/pending -> file d'attente,
    # chaîne -> texte). Les sections vides sont ignorées par le backend.
    sections: dict = {
        "Informations techniques": {
            "Version DownAccess": __version__,
            "Version yt-dlp":     ytdlp_ver,
            "Système":            platform.version(),
            "Date":               now.isoformat(),
            "Domaine":            _domain(url),
            "Site":               site_label,
            "Format":             format_spec or "",
            "Email utilisateur":  email or "—",
        },
    }
    # Rapport groupe (bilan de fin de file) : la liste de tous les echecs, juste
    # apres l'en-tete. Une chaine = section de texte, sans rien changer cote
    # serveur.
    for titre, contenu in (extra_sections or {}).items():
        if contenu:
            sections[titre] = _clean_error(contenu)
    if system_info:
        sections["Informations système"] = {
            _SYSTEM_INFO_LABELS.get(k, k): v for k, v in system_info.items()
        }
    # Pas de liste d'adresses, de préférences libres ou de journal brut.
    # Les lignes de commande yt-dlp peuvent contenir des cookies et chemins.
    if queue_state:
        sections["File d'attente"] = {
            "En cours": len(queue_state.get("active", [])),
            "En attente": len(queue_state.get("pending", [])),
        }
    if verbose_log:
        codes = sorted(set(re.findall(r"HTTP Error ([45][0-9]{2})", verbose_log)))
        if codes:
            sections["Codes HTTP du diagnostic"] = ", ".join(codes)

    # Le message d'erreur n'est PAS mis dans `sections` : la route l'ajoute
    # automatiquement (section « Message d'erreur » en rouge) à partir de `summary`.
    return {
        "app":          _APP_ID,
        "email":        (email or "")[:200],
        "summary":      _clean_error(error_message),
        "subject_hint": f"Erreur — {subject_label or site_label} — v{__version__} — {now.strftime('%Y-%m-%d %H:%M')}",
        "user_comment": (user_comment or "")[:_MAX_COMMENT],
        "sections":     sections,
    }


def _make_multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    """Construit un corps multipart/form-data et retourne (body, content_type)."""
    boundary = uuid.uuid4().hex
    body = io.BytesIO()

    for name, value in fields.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.write(f"{value}\r\n".encode())

    for name, (filename, content) in files.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            .encode()
        )
        body.write(content if isinstance(content, bytes) else content.encode("utf-8"))
        body.write(b"\r\n")

    body.write(f"--{boundary}--\r\n".encode())
    return body.getvalue(), f"multipart/form-data; boundary={boundary}"


def send_report(report: dict, on_done: Callable[[bool, str], None]) -> None:
    """
    Envoie le rapport en multipart/form-data en arrière-plan.
    on_done(success, message) est appelé dans le thread — utiliser wx.CallAfter côté UI.
    """
    def _run() -> None:
        try:
            fields = {"report": json.dumps(report, ensure_ascii=False)}
            data, content_type = _make_multipart(fields, {})

            req = urllib.request.Request(REPORT_URL, data=data, method="POST")
            req.add_header("Content-Type", content_type)
            req.add_header("Authorization", f"Bearer {_BEARER}")
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read())
            if body.get("ok"):
                on_done(True, _("Rapport envoyé avec succès."))
            else:
                on_done(False, body.get("message", _("Erreur inconnue.")))

        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read())
                on_done(False, body.get("message", _("Erreur HTTP {code}.").format(code=exc.code)))
            except Exception:
                on_done(False, _("Erreur HTTP {code}.").format(code=exc.code))
        except Exception as exc:
            on_done(False, str(exc))

    threading.Thread(target=_run, daemon=True).start()


def send_contact(
    contact_type: str,
    email: str,
    message: str,
    on_done: Callable[[bool, str], None],
) -> None:
    """
    Envoie un message de contact/suggestion en arrière-plan.
    on_done(success, message) est appelé dans le thread — utiliser wx.CallAfter côté UI.
    """
    payload = {
        "app": _APP_ID,
        "app_version": __version__,
        "contact_type": contact_type,
        "email": email,
        "message": message[:2000],
    }

    def _run() -> None:
        try:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req  = urllib.request.Request(CONTACT_URL, data=data, method="POST")
            req.add_header("Content-Type", "application/json; charset=utf-8")
            req.add_header("Authorization", f"Bearer {_BEARER}")
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = json.loads(resp.read())
            if body.get("ok"):
                on_done(True, _("Message envoyé. Merci pour votre retour !"))
            else:
                on_done(False, body.get("message", _("Erreur inconnue.")))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read())
                on_done(False, body.get("message", _("Erreur HTTP {code}.").format(code=exc.code)))
            except Exception:
                on_done(False, _("Erreur HTTP {code}.").format(code=exc.code))
        except Exception as exc:
            on_done(False, str(exc))

    threading.Thread(target=_run, daemon=True).start()
