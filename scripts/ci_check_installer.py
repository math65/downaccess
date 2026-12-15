"""
ci_check_installer.py — Installe DownAccess-Setup.exe et verifie qu'il demarre.

Usage (Windows) :
    python scripts/ci_check_installer.py installer_output/DownAccess-Setup.exe

Lance par le runner GitHub (.github/workflows/release.yml) AVANT toute
publication : une release n'est creee que si ce script reussit.

Pourquoi pas le smoke test de build.py : il verifie que l'exe tourne encore
apres 4 secondes. Or un plantage au demarrage ouvre la fenetre d'erreur de
PyInstaller (« Traceback… », bouton Close) — le processus reste vivant, et le
test passe. C'est exactement ce qu'a vecu une utilisatrice en 0.2.8. Ici on
attend la preuve que l'app a vraiment demarre : la ligne « yt-dlp effectif »
du journal, ecrite une fois la fenetre principale affichee.

Scenarios, chacun avec son propre %APPDATA% vierge :
  1. Premier lancement : demarre sur le yt-dlp embarque, puis installe le
     nightly dans AppData.
  2. Relance : le nightly d'AppData est bien celui qui est charge.
  3. Mise a jour interrompue (le bug de la 0.2.8) : copie AppData abimee
     (compat/__init__.py absent). L'app doit demarrer quand meme, sur la
     copie embarquee, puis reparer la copie AppData toute seule.

Avant cela, le ffmpeg installe est essaye pour de bon (fusion image + son,
conversion en MP3) : le runner telecharge le ffmpeg le plus recent a chaque
build, et « le fichier existe » ne dit pas qu'il fonctionne.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.updater import _version_key, is_install_complete
from app.version import __version__

STARTED = "yt-dlp effectif"
START_TIMEOUT = 120    # s : premier lancement d'un exe PyInstaller + antivirus
UPDATE_TIMEOUT = 300   # s : telechargement du nightly depuis PyPI


class CheckFailed(Exception):
    pass


def step(msg: str) -> None:
    print(f"\n>> {msg}", flush=True)


def ok(msg: str) -> None:
    print(f"  OK  {msg}", flush=True)


def kill_all() -> None:
    subprocess.run(["taskkill", "/F", "/T", "/IM", "DownAccess.exe"],
                   capture_output=True)
    time.sleep(2)


def show_windows() -> None:
    """Titre des fenetres DownAccess ouvertes : distingue la fenetre principale
    d'une fenetre d'erreur PyInstaller."""
    subprocess.run([
        "powershell", "-NoProfile", "-Command",
        "Get-Process DownAccess -ErrorAction SilentlyContinue | "
        "Format-Table Id, MainWindowTitle -AutoSize",
    ])


def log_path(appdata: Path) -> Path:
    return appdata / "DownAccess" / "downaccess.log"


def read_log(appdata: Path) -> str:
    try:
        return log_path(appdata).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def dump(appdata: Path) -> None:
    print("----- journal DownAccess -----")
    print(read_log(appdata) or "(vide ou absent)")
    print("----- fenetres -----")
    show_windows()


def launch(exe: Path, appdata: Path) -> subprocess.Popen:
    env = dict(os.environ, APPDATA=str(appdata))
    proc = subprocess.Popen([str(exe)], env=env, cwd=str(exe.parent))
    # Le journal s'accumule d'un lancement a l'autre : on ne lira que ce que
    # CE lancement y ajoute.
    proc.log_start = len(read_log(appdata))
    return proc


def new_log(proc: subprocess.Popen, appdata: Path) -> str:
    return read_log(appdata)[proc.log_start:]


def wait_started(proc: subprocess.Popen, appdata: Path) -> str:
    """Attend la ligne « yt-dlp effectif » et retourne l'emplacement charge."""
    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        for line in new_log(proc, appdata).splitlines():
            if STARTED in line:
                return line
        if proc.poll() is not None:
            raise CheckFailed(f"l'app s'est arretee (code {proc.returncode})")
        time.sleep(1)
    raise CheckFailed(f"pas de « {STARTED} » apres {START_TIMEOUT} s : "
                      "l'app n'a pas demarre (fenetre d'erreur ?)")


def wait_ytdlp_complete(proc: subprocess.Popen, ytdlp_dir: Path) -> None:
    deadline = time.time() + UPDATE_TIMEOUT
    while time.time() < deadline:
        if is_install_complete(ytdlp_dir):
            time.sleep(3)  # laisse finir le menage (.old-*, dist-info)
            return
        if proc.poll() is not None:
            raise CheckFailed(f"l'app s'est arretee (code {proc.returncode})")
        time.sleep(2)
    raise CheckFailed(f"yt-dlp toujours incomplet dans AppData apres {UPDATE_TIMEOUT} s")


def check_windows_version(path: Path) -> None:
    """Lire les propriétés du binaire lui-même, comme l'Explorateur."""
    result = subprocess.run([
        "powershell", "-NoProfile", "-Command",
        "$v = (Get-Item -LiteralPath $env:DA_BINARY -ErrorAction Stop).VersionInfo; "
        "$v.FileMajorPart,$v.FileMinorPart,$v.FileBuildPart,$v.FilePrivatePart -join '.'; "
        "$v.ProductMajorPart,$v.ProductMinorPart,$v.ProductBuildPart,$v.ProductPrivatePart -join '.'",
    ], env=dict(os.environ, DA_BINARY=str(path)), capture_output=True, text=True)
    expected = f"{__version__}.0"
    if result.returncode or result.stdout.splitlines() != [expected, expected]:
        raise CheckFailed(f"{path.name} : versions Windows attendues {expected}, "
                          f"obtenu {result.stdout!r} {result.stderr!r}")
    ok(f"{path.name} : fichier et produit {expected}")


def installed_version(ytdlp_dir: Path) -> str:
    versions = []
    for dist_info in ytdlp_dir.glob("yt_dlp-*.dist-info"):
        for line in (dist_info / "METADATA").read_text(encoding="utf-8").splitlines():
            if line.startswith("Version:"):
                versions.append(line.split(":", 1)[1].strip())
                break
    return max(versions, key=_version_key)


def expect_location(line: str, appdata: Path, want_appdata: bool) -> None:
    in_appdata = str(appdata / "DownAccess" / "yt-dlp").lower() in line.lower()
    if in_appdata != want_appdata:
        where = "AppData" if want_appdata else "embarque (_internal)"
        raise CheckFailed(f"yt-dlp attendu depuis {where}, journal : {line}")


def check_ffmpeg(ffmpeg: Path, work: Path) -> None:
    """Fait faire au ffmpeg embarque ce que DownAccess lui demande : fusionner
    une image et un son telecharges a part, et convertir un son en MP3."""
    if not ffmpeg.exists():
        raise CheckFailed(f"ffmpeg absent de l'installation : {ffmpeg}")
    work.mkdir(parents=True, exist_ok=True)
    video, audio = work / "image.mp4", work / "son.m4a"
    fusion, mp3 = work / "fusion.mp4", work / "son.mp3"
    commandes = [
        ("fabrication d'une image", video,
         ["-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
          "-c:v", "libx264", "-pix_fmt", "yuv420p"]),
        ("fabrication d'un son", audio,
         ["-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "aac"]),
        ("fusion image + son", fusion,
         ["-i", str(video), "-i", str(audio), "-map", "0:v", "-map", "1:a",
          "-c", "copy"]),
        ("conversion en MP3", mp3,
         ["-i", str(audio), "-c:a", "libmp3lame"]),
    ]
    for quoi, sortie, args in commandes:
        r = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", *args, str(sortie)],
            capture_output=True, text=True, errors="replace", timeout=120)
        if r.returncode != 0 or not sortie.exists() or sortie.stat().st_size == 0:
            print(r.stderr)
            raise CheckFailed(f"ffmpeg : {quoi} en echec (code {r.returncode})")


def run_scenario(name: str, exe: Path, appdata: Path, body) -> None:
    step(name)
    proc = launch(exe, appdata)
    try:
        body(proc)
    except CheckFailed:
        dump(appdata)
        raise
    finally:
        proc.kill()
        kill_all()


def check_upgrade(setup: Path, work: Path) -> None:
    """Essai 1.0.0 uniquement, dans le profil jetable du runner Windows."""
    step("4. Mise à niveau de la dernière 0.x vers la 1.0.0")
    previous = work / "DownAccess-0.2.12.exe"
    subprocess.run([
        "curl.exe", "--fail", "--location", "--silent", "--show-error", "--retry", "2",
        "--max-time", "180", "--output", str(previous),
        "https://github.com/math65/downaccess/releases/download/v0.2.12/DownAccess-Setup.exe",
    ], check=True)
    with previous.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != "c83c259d88080a036d4b70ddfbea5af965f13ce956c745f63a9e9c75b0d12a90":
        raise CheckFailed("Empreinte de la 0.2.12 incorrecte")

    folder = work / "upgrade"
    profile = work / "appdata-upgrade"
    data = profile / "DownAccess"
    data.mkdir(parents=True)
    fixtures = {
        "settings.json": {"post_processing": "mp3", "subscriptions_check_on_start": False},
        "history.json": {"version": 1, "entries": [
            {"title": "Épisode témoin", "url": "https://example.org/1.mp3"}]},
        "subscriptions.json": {"version": 1, "subscriptions": [
            {"sub_id": "podcast", "title": "Journal", "seen_ids": ["1", "2"]}]},
    }
    for name, payload in fixtures.items():
        (data / name).write_text(json.dumps(payload), encoding="utf-8")

    exe = folder / "DownAccess.exe"
    for package in (previous, setup):
        subprocess.run([
            str(package), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={folder}",
        ], check=True, timeout=180, env=dict(os.environ, APPDATA=str(profile)))
        time.sleep(5)
        kill_all()
        if not exe.is_file():
            raise CheckFailed(f"Installation impossible : {package.name}")
        if package == previous:
            before = hashlib.sha256(exe.read_bytes()).digest()
        elif hashlib.sha256(exe.read_bytes()).digest() == before:
            raise CheckFailed("L'exécutable n'a pas été remplacé")
        run_scenario(f"Démarrage après {package.name}", exe, profile,
                     lambda proc: wait_started(proc, profile))
    check_windows_version(exe)
    for name, expected in fixtures.items():
        actual = json.loads((data / name).read_text(encoding="utf-8"))
        if any(actual.get(key) != value for key, value in expected.items()):
            raise CheckFailed(f"Données perdues après mise à niveau : {name}")
    ok("0.2.12 → 1.0.0 : préférences, historique et abonnements conservés")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    setup = Path(sys.argv[1]).resolve()
    # resolve() : forme longue du chemin. Le TEMP du runner est en nom court
    # (C:\Users\RUNNER~1\...), qui ne se comparerait pas au chemin du journal.
    work = Path(tempfile.mkdtemp(prefix="da-check-")).resolve()
    install_dir = work / "app"

    step(f"Installation silencieuse de {setup.name}...")
    check_windows_version(setup)
    kill_all()
    r = subprocess.run([
        str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        f"/DIR={install_dir}", f"/LOG={work / 'install.log'}",
    ])
    # L'installeur relance l'app tout seul ([Run] skipifnotsilent) : on la
    # ferme pour repartir de lancements maitrises.
    time.sleep(5)
    kill_all()
    exe = install_dir / "DownAccess.exe"
    if r.returncode != 0 or not exe.exists():
        print((work / "install.log").read_text(encoding="utf-8", errors="replace"))
        print(f"  ERR installation echouee (code {r.returncode})")
        return 1
    ok(f"Installe dans {install_dir}")
    check_windows_version(exe)
    notices = install_dir / "_internal" / "licenses"
    for filename in ("LICENSE", "GPL-3.txt", "QuickJS-ng.txt", "ffmpeg_version.txt", "qjs_version.txt"):
        if not (notices / filename).is_file():
            raise CheckFailed(f"Notice absente : {filename}")
    if not (notices / "python").is_dir():
        raise CheckFailed("Notices des dépendances Python absentes")
    ok("Notices et versions des composants installées")

    bundled = (install_dir / "_internal" / "ytdlp_bundled.txt").read_text(
        encoding="utf-8").strip()
    ok(f"yt-dlp embarque : {bundled}")

    step("ffmpeg embarque...")
    check_ffmpeg(install_dir / "_internal" / "ffmpeg.exe", work / "ffmpeg")
    ok("ffmpeg fusionne et convertit")

    first = work / "appdata-1"
    first.mkdir()
    first_ytdlp = first / "DownAccess" / "yt-dlp"

    def scenario_first(proc):
        line = wait_started(proc, first)
        expect_location(line, first, want_appdata=False)
        ok("Demarre sur le yt-dlp embarque")
        wait_ytdlp_complete(proc, first_ytdlp)
        ok(f"Nightly installe dans AppData : {installed_version(first_ytdlp)}")

    run_scenario("1. Premier lancement", exe, first, scenario_first)

    nightly = installed_version(first_ytdlp)
    nightly_newer = _version_key(nightly) > _version_key(bundled)

    def scenario_relaunch(proc):
        line = wait_started(proc, first)
        # Le nightly n'est prioritaire que s'il est plus recent que l'embarque.
        expect_location(line, first, want_appdata=nightly_newer)
        ok("Nightly d'AppData charge" if nightly_newer
           else "Nightly = embarque : copie embarquee gardee (normal)")

    run_scenario("2. Relance", exe, first, scenario_relaunch)

    broken = work / "appdata-2"
    broken_ytdlp = broken / "DownAccess" / "yt-dlp"
    shutil.copytree(first / "DownAccess" / "yt-dlp", broken_ytdlp)
    (broken_ytdlp / "yt_dlp" / "compat" / "__init__.py").unlink()

    def scenario_broken(proc):
        line = wait_started(proc, broken)
        expect_location(line, broken, want_appdata=False)
        if "incomplete" not in new_log(proc, broken):
            raise CheckFailed("copie abimee non signalee dans le journal")
        ok("Demarre malgre la copie abimee (repli sur l'embarque)")
        wait_ytdlp_complete(proc, broken_ytdlp)
        ok("Copie AppData reparee toute seule")

    run_scenario("3. Mise a jour interrompue (bug 0.2.8)", exe, broken, scenario_broken)

    print("\nOK  L'installeur demarre dans les 3 scenarios.")
    if (__version__ == "1.0.0" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("PUBLIER") == "false"):
        check_upgrade(setup, work)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CheckFailed as exc:
        print(f"  ERR {exc}")
        sys.exit(1)
