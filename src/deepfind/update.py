"""DeepFind self-update: from the public DeepFind release repo.

The source repo stays private; install and update packages ship in a separate
public repo. That way the app can ask "which version is newest?" without baking
credentials into the EXE. The GitHub API answers unauthenticated on public repos
(rate-limited per IP); one check a day costs a single request,
far under the limit.

A release invalidates its predecessors: an old version jumps straight to newest via
`releases/latest`, never downloading the steps in between.

Package integrity has two layers: the release's SHA-256 digest (arrives over the network
only) is verified after download, then the ZIP is opened and the manifest
version is checked. A file failing verification is never executed/installed."""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

RELEASE_REPO = "zeitgeist-c/DeepFind"
import os as _os
API_LATEST = _os.environ.get("DEEPFIND_UPDATE_URL") or f"https://api.github.com/repos/{RELEASE_REPO}/releases/latest"
from .version import __version__
from .installer import is_installed_exe, windows_file_version, spawn_installer
from . import paths
from .theme import t
USER_AGENT = f"DeepFind/{__version__}"
PROGRAM = "DeepFind"
log = logging.getLogger("deepfind.update")

# Legacy ZIP preparation keeps the original root folder convention.
_KLASOR_KALIBI = "DeepFind-{s}"


class UpdateError(Exception):
    """Error shown to the user verbatim: network, format, digest, permission."""


@dataclass
class UpdateInfo:
    version: str
    asset_name: str
    download_url: str
    sha256: str          # expected digest; "" when the release provides none
    size: int
    page_url: str


def parse_version(text: str) -> tuple:
    """'v0.7.10' / '0.7.10-beta' -> (0, 7, 10); a non-numeric tail stops."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text or ""))
    if not match:
        raise UpdateError(t("Sürüm numarası çözümlenemedi."))
    return tuple(int(part) for part in match.groups())


def is_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def parse_release(payload: dict, kucuk_izinli: bool = True) -> UpdateInfo:
    """Select a verified installer; ZIP assets are only for older clients."""
    if not isinstance(payload, dict):
        raise UpdateError(t("Güncelleme sunucusuna ulaşılamadı."))
    tag = str(payload.get("tag_name") or "")
    version = tag[1:] if tag.startswith("v") else tag
    # The version name enters the file path (Updates/<name>-<version>.exe); only
    # digits+dot accepted, otherwise writes outside the target dir via "../".
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise UpdateError(t("Yayın sürüm etiketi beklenen biçimde değil."))
    parse_version(version)  # reject tags we cannot compare
    # Modern clients always use the installer, including portable -> installed
    # migration. ZIP remains a release asset for pre-0.10 clients only.
    adaylar = {f'DeepFind-{version}.exe'}
    from .model_indir import paylasilan_hazir
    if kucuk_izinli and paylasilan_hazir():
        adaylar.update({f'DeepFind-{version}.zip', f'DeepFind-{version}.deepfind'})
    def priority(asset):
        name = str(asset.get('name',''))
        return 0 if name.endswith('.deepfind') else 1 if name.endswith('.exe') else 2
    assets = payload.get("assets")
    if not isinstance(assets, list):
        assets = []
    invalid_digest = False
    for asset in sorted((item for item in assets if isinstance(item, dict)), key=priority):
        name = asset.get("name")
        if not isinstance(name, str) or name not in adaylar:
            continue
        digest = str(asset.get("digest") or "")
        if not re.fullmatch(r'(?:sha256:)?[0-9a-fA-F]{64}', digest):
            invalid_digest = True
            continue
        url = asset.get("browser_download_url")
        try:
            size = int(asset.get("size") or 0)
        except (ValueError, TypeError):
            continue
        if size < 0 or not isinstance(url, str) or not url.strip():
            continue
        return UpdateInfo(
            version=version,
            asset_name=name,
            download_url=url,
            sha256=digest.split(":", 1)[1] if ":" in digest else digest,
            size=size,
            page_url=str(payload.get("html_url") or ""),
        )
    if invalid_digest:
        raise UpdateError('Yayın SHA-256 doğrulama bilgisi eksik.')
    raise UpdateError(t("En yeni yayında doğrulanabilir kurulum EXE'si bulunamadı."))


def fetch_latest() -> UpdateInfo:
    request = urllib.request.Request(API_LATEST, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(t("Henüz yayınlanmış bir sürüm yok.")) from exc
        raise UpdateError(t("Güncelleme sunucusuna ulaşılamadı.")) from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise UpdateError(t("Güncelleme sunucusuna ulaşılamadı.")) from exc
    return parse_release(payload)


def check_for_update(current: str) -> UpdateInfo | None:
    info = fetch_latest()
    return info if is_newer(info.version, current) else None


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def updates_dir() -> Path:
    base = paths.updates_dir()
    base.mkdir(parents=True, exist_ok=True)
    return base


def download(info: UpdateInfo, dest: Path, progress=None, cancel=None) -> Path:
    """Publish a completed download only after size and SHA-256 verification."""
    staged = None
    written = 0
    try:
        if cancel is not None and cancel.is_set():
            raise UpdateError("cancelled")
        request = urllib.request.Request(info.download_url, headers={"User-Agent": USER_AGENT})
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(request, timeout=60) as response:
            try:
                total = info.size or int(response.headers.get("Content-Length") or 0)
            except ValueError:
                total = 0
            with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=dest.name + ".",
                                             suffix=".part", delete=False) as out:
                staged = Path(out.name)
                digest = hashlib.sha256()
                while chunk := response.read(1024 * 256):
                    if cancel is not None and cancel.is_set():
                        raise UpdateError("cancelled")
                    written += len(chunk)
                    if info.size and written > info.size:
                        raise UpdateError(t("İndirilen dosyanın özeti tutmuyor."))
                    out.write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(written, total)
        if cancel is not None and cancel.is_set():
            raise UpdateError("cancelled")
        if info.size and written != info.size:
            raise UpdateError(t("İndirme, dosya tamamlanmadan bitti."))
        if info.sha256 and digest.hexdigest() != info.sha256.lower():
            raise UpdateError(t("İndirilen dosyanın özeti tutmuyor."))
        staged.replace(dest)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise UpdateError(t("Güncelleme indirmesi kesintiye uğradı.")) from exc
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return dest


def _zip_guvenli_mi(archive: zipfile.ZipFile, root_name: str) -> bool:
    """Every member must belong to the versioned package folder."""
    for uye in archive.infolist():
        ad = Path(uye.filename)
        if (ad.is_absolute() or ad.drive or ".." in ad.parts
                or not ad.parts or ad.parts[0] != root_name):
            return False
    return True


def extract_zip(zip_path: Path, hedef_ust: Path, beklenen_surum: str) -> Path:
    """Open the ZIP into the target parent; verify the root folder, EXE and manifest.

When any step fails, the half-opened folder dies too:
no unverified package stays on disk."""
    zip_path = Path(zip_path)
    hedef_ust = Path(hedef_ust)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", beklenen_surum):
        raise UpdateError(t("Yayın sürüm etiketi beklenen biçimde değil."))
    kok = hedef_ust / _KLASOR_KALIBI.format(s=beklenen_surum)
    try:
        hedef_ust.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=hedef_ust, prefix=".extract-") as directory:
            candidate = Path(directory) / kok.name
            with zipfile.ZipFile(zip_path) as archive:
                if not _zip_guvenli_mi(archive, kok.name):
                    raise UpdateError(t("Paket beklenmeyen dosya yolları içeriyor."))
                archive.extractall(directory)
            if not candidate.is_dir():
                raise UpdateError(t("Paket yapısı beklenenden farklı."))
            if not (candidate / f"{kok.name}.exe").is_file():
                raise UpdateError(t("Paket içinde uygulama dosyası bulunamadı."))
            if not (candidate / "_internal").is_dir():
                raise UpdateError(t("Paket eksik görünüyor."))
            try:
                manifest = json.loads((candidate / "manifest.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise UpdateError(t("Paket sürüm bilgisi okunamadı.")) from exc
            if (not isinstance(manifest, dict) or manifest.get("program") != PROGRAM
                    or manifest.get("version") != beklenen_surum):
                raise UpdateError(t("Paket sürüm bilgisi beklenenden farklı."))
            if kok.exists():
                shutil.rmtree(kok)
            candidate.rename(kok)
        return kok
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise UpdateError(t("Paket açılamadı.")) from exc


def tam_exe_bilgi() -> UpdateInfo:
    """Re-read the channel and select only the verified full installer.

    Used when the small package turns out unsuitable: the app picks the
    full EXE itself instead of sending the user to the browser."""

    request = urllib.request.Request(API_LATEST, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise UpdateError(t("Güncelleme sunucusuna ulaşılamadı.")) from exc
    return parse_release(payload, kucuk_izinli=False)


def prepare(info: UpdateInfo, progress=None, cancel=None) -> Path:
    """Download + open + verify; return the folder ready to settle.

    When opening/verification fails the downloaded ZIP dies too: a halted or
    broken package leaves no residue on disk.

    When the small package turns out unsuitable, the verified full installer
    is picked automatically (no browser round-trip)."""
    klasor = updates_dir()
    if info.asset_name.endswith('.deepfind'):
        try:
            return prepare_incremental(info, klasor, progress, cancel)
        except UpdateError as hata:
            if "tam kurulum gerekli" not in str(hata):
                raise
            log.info("kucuk paket uygun degil, tam EXE seciliyor")
            tam = tam_exe_bilgi()
            return prepare(tam, progress, cancel)
    if info.asset_name.lower().endswith('.exe'):
        target = klasor / f'DeepFind-{info.version}.exe'
        download(info, target, progress=progress, cancel=cancel)
        try:
            if windows_file_version(target) != parse_version(info.version):
                raise UpdateError('Kurulum dosyasının sürümü doğrulanamadı.')
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return target
    zip_yolu = klasor / f"{_KLASOR_KALIBI.format(s=info.version)}.zip"
    download(info, zip_yolu, progress=progress, cancel=cancel)
    try:
        return extract_zip(zip_yolu, klasor, info.version)
    except UpdateError:
        zip_yolu.unlink(missing_ok=True)
        raise


def prepare_incremental(info, directory, progress=None, cancel=None):
    """Only two permitted members: versioned installer and strict model manifest."""
    from .model_indir import MODEL_SHA256, paylasilan_hazir
    if not paylasilan_hazir(): raise UpdateError('Model doğrulanamadı; tam kurulum gerekli.')
    archive = directory / f'DeepFind-{info.version}.deepfind'
    download(info, archive, progress=progress, cancel=cancel)
    target = directory / f'DeepFind-{info.version}.exe'
    try:
        with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=directory) as folder:
            installer = f'DeepFind-{info.version}.exe'
            if len(z.infolist()) != 2 or set(z.namelist()) != {installer, 'manifest.json'}:
                raise UpdateError('Güncelleme paketi beklenmeyen dosyalar içeriyor.')
            if z.getinfo('manifest.json').file_size > 65536 or z.getinfo(installer).file_size > 2*1024**3:
                raise UpdateError('Güncelleme paketi boyut sınırını aşıyor.')
            meta = json.loads(z.read('manifest.json'))
            if meta != {'program':PROGRAM, 'version':info.version, 'model_sha256':MODEL_SHA256}:
                raise UpdateError('Güncelleme modeli/sürümü uyuşmuyor; tam kurulum gerekli.')
            staged = Path(folder) / installer
            with z.open(installer) as source, staged.open('wb') as out:
                shutil.copyfileobj(source, out, 1024*1024)
            if windows_file_version(staged) != parse_version(info.version):
                raise UpdateError('Kurulum sürümü uyuşmuyor.')
            staged.replace(target)
        return target
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise UpdateError(t("Paket açılamadı.")) from exc
    finally:
        archive.unlink(missing_ok=True)


def prepare_recovery(current: Path, progress=None, cancel=None) -> tuple[Path, str] | None:
    """Prepare the exact installed release before offering to close the app."""
    if not is_installed_exe(current):
        return None
    version_parts = windows_file_version(current)
    version = ".".join(map(str, version_parts))
    request = urllib.request.Request(
        f"https://api.github.com/repos/{RELEASE_REPO}/releases/tags/v{version}",
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.load(response)
        if payload.get("draft") or payload.get("prerelease"):
            raise UpdateError("Geri dönüş için kararlı kurulum paketi bulunamadı.")
        info = parse_release(payload, kucuk_izinli=False)
        if info.version != version:
            raise UpdateError("Geri dönüş paketinin yayın sürümü kurulu sürümle eşleşmiyor.")
        path = updates_dir() / f"recovery-{version}-{info.sha256.lower()}.exe"
        if not path.is_file() or _sha256_of(path).lower() != info.sha256.lower():
            download(info, path, progress=progress, cancel=cancel)
        if windows_file_version(path) != version_parts:
            raise UpdateError("Geri dönüş kurucusunun dosya sürümü doğrulanamadı.")
        path.touch(exist_ok=True)
        return path, info.sha256
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise UpdateError(t("Önceki sürümün kurucusu doğrulanamadı; güncelleme başlatılmadı.")) from exc


def spawn_swap(old_pid: int, hazir_klasor: Path, calisan_exe: Path,
               kasa_yolu: str, recovery=None) -> Path:
    """Install the watcher script that swaps the running version for the fresh copy.

Windows never relocates a running EXE: the script waits until this process exits,
moves the ready folder next to the running program, launches the new EXE with
a normal vault-independent launch, and deletes itself. Installed programs never
take this path (a ZIP cannot install); they go through spawn_installer."""
    hazir_klasor = Path(hazir_klasor)
    if hazir_klasor.is_file() and hazir_klasor.suffix.lower() == '.exe':
        return spawn_installer(old_pid, hazir_klasor, Path(calisan_exe), kasa_yolu, recovery=recovery)
    calisan_exe = Path(calisan_exe)
    if (calisan_exe.resolve().parent / "unins000.exe").is_file():
        # Installed program + ZIP-only package: there is no installer inside,
        # and running from the temp copy is not an update. Refuse cleanly;
        # the old version keeps running untouched.
        shutil.rmtree(hazir_klasor, ignore_errors=True)
        raise UpdateError(t("Bu yayın kurulu programı güncelleyemez; tam kurulum bekleniyor."))
    hedef_ust = calisan_exe.resolve().parent
    yeni_exe = hedef_ust / hazir_klasor.name / f"{hazir_klasor.name}.exe"
    gecici_exe = hazir_klasor / f"{hazir_klasor.name}.exe"
    betik = hazir_klasor.parent / "deepfind-guncelleme.bat"
    sonuc = hazir_klasor.parent / "son-guncelleme.txt"
    zip_yolu = hazir_klasor.parent / f"{hazir_klasor.name}.zip"
    sistem = "%SystemRoot%\\System32"
    satirlar = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        f'set "PID={old_pid}"',
        f'set "SRCDIR={hazir_klasor}"',
        f'set "DESTPARENT={hedef_ust}"',
        f'set "NEWEXE={yeni_exe}"',
        f'set "GECICI={gecici_exe}"',
        f'set "KASA={kasa_yolu}"',
        f'set "SONUC={sonuc}"',
        "set /a TRIES=0",
        ":wait",
        f'"{sistem}\\tasklist.exe" /FI "PID eq %PID%" 2>NUL | '
        f'"{sistem}\\find.exe" " %PID% " >NUL',
        "if errorlevel 1 goto gone",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 300 goto gone",
        f'"{sistem}\\ping.exe" -n 2 127.0.0.1 >NUL',
        "goto wait",
        ":gone",
        'if not exist "%NEWEXE%" move "%SRCDIR%" "%DESTPARENT%" >NUL 2>NUL',
        'if exist "%NEWEXE%" (',
        '  echo ok>"%SONUC%"',
        '  start "" "%NEWEXE%" --restarted --kasa "%KASA%"',
        ') else (',
        '  echo fallback>"%SONUC%"',
        '  start "" "%GECICI%" --restarted --kasa "%KASA%"',
        ')',
        f'del "{zip_yolu}" >NUL 2>NUL',
        'del "%~f0"',
        "endlocal",
    ]
    betik.write_text("\r\n".join(satirlar), encoding="utf-8", newline="")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(["cmd", "/c", str(betik)], creationflags=flags,
                     cwd=str(betik.parent), close_fds=True)
    log.info("swap armed: pid=%s yeni=%s", old_pid, yeni_exe)
    return betik


def dogrulandi_yaz(surum: str, exe_yolu: str | Path, kasa_yolu: str | Path) -> None:
    """Record a verified restart: the new version runs from the install path
    and the same vault was opened.

    Raises UpdateError when the running EXE is outside the install directory
    or the vault file is missing; nothing is written then, so the watcher
    script restores the old version instead of reporting success."""

    from .installer import install_directory
    exe = Path(exe_yolu).resolve()
    kok = install_directory(exe)
    try:
        exe.relative_to(kok)
    except ValueError:
        raise UpdateError("Yeni sürüm kurulum yolundan açılmadı.")
    if not Path(kasa_yolu).is_file():
        raise UpdateError("Güncelleme sonrası kasa açılamadı.")
    yol = updates_dir() / "son-guncelleme.txt"
    gecici = yol.with_suffix(".tmp")
    gecici.write_text(f"verified:{surum}", encoding="utf-8")
    gecici.replace(yol)


def son_sonuc(temizle: bool = True) -> str:
    """Read the result stamp left by the watcher script ("ok"/"fallback"/"").

The stamp is deleted once read; the notice shows exactly once."""
    yol = updates_dir() / "son-guncelleme.txt"
    try:
        metin = yol.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return ""
    if temizle:
        try:
            yol.unlink(missing_ok=True)
        except OSError:
            pass
    return metin


def temizle(aktif_klasor: Path | None = None, min_yas_sn: float = 6 * 3600) -> None:
    """Collect the old leftovers in the Updates area.

Two guards: never touch the folder being run from (an unmoved copy),
and keep freshly prepared items — a pending swap script may not have
moved yet; the 6-hour threshold closes that race."""
    import time as _zaman
    try:
        kok = updates_dir()
    except OSError:
        return
    aktif = None
    if aktif_klasor is not None:
        try:
            aktif = Path(aktif_klasor).resolve()
        except OSError:
            aktif = None
    simdi = _zaman.time()
    for oge in kok.iterdir():
        try:
            if aktif is not None and oge.resolve() == aktif:
                continue
            if simdi - oge.stat().st_mtime < min_yas_sn:
                continue
            if oge.is_dir():
                shutil.rmtree(oge, ignore_errors=True)
            else:
                oge.unlink(missing_ok=True)
        except OSError:
            continue


def last_check_is_old(stamp: str, max_age_seconds: float = 24 * 3600) -> bool:
    """Damga eksik ya da pencereden eskiyse True (denetim gerekir)."""
    if not stamp:
        return True
    try:
        import datetime
        when = datetime.datetime.fromisoformat(stamp)
    except ValueError:
        return True
    import datetime
    age = (datetime.datetime.now() - when.replace(tzinfo=None)).total_seconds()
    return age > max_age_seconds


def now_stamp() -> str:
    import datetime
    return datetime.datetime.now().isoformat(timespec="seconds")
