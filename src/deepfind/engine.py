"""Managed llama.cpp process: shared model, authenticated loopback, offline assets."""
from __future__ import annotations
import atexit
import json
import os
import re
from pathlib import Path
import secrets
import socket
from .theme import t
import subprocess
import sys
import threading
import time
import urllib.request
import numpy as np
from . import paths

MODEL_VER = 'eg2-q8-256-v2'
DIM = 256
SORGU_ONEKI = 'task: search result | query: '
BELGE_ONEKI = 'title: none | text: '
VARSAYILAN_TOPLU = 1
VARSAYILAN_UZUNLUK = 512
MODEL_DOSYA = 'embeddinggemma-2-Q8_0.gguf'
_LOCK = threading.RLock()
_SESSION = None
_STATUS = {'state': 'Bekliyor', 'backend': '', 'error': ''}
_STATUS_CODE = ''
_BACKEND = 'auto'
_START_LOCK = threading.Lock()
_GENERATION = 0


def asset_root():
    return Path(sys._MEIPASS) / 'embedding' if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2] / 'build' / 'embedding'


def _varsayilan_model_yolu():
    """Model arama sirasi: paket ici, kullanici alani, ortak alan."""
    bundled = asset_root() / MODEL_DOSYA
    if bundled.is_file(): return str(bundled)
    from . import model_indir as _mi
    candidates = (user_model_path(),) if paths.is_portable() else (user_model_path(), shared_model_path())
    for aday in candidates:
        try:
            if aday.is_file() and _mi._sha256_yoksa(aday) == _mi.MODEL_SHA256:
                return str(aday)
        except OSError:
            continue
    # Indirme hedefi her zaman kullanici alanidir (yonetici yetkisi gerekmez).
    return str(user_model_path())


def shared_model_path():
    return Path(os.environ.get('PROGRAMDATA', 'C:/ProgramData')) / 'DeepFind' / 'models' / MODEL_DOSYA


def user_model_path():
    return paths.model_dir() / MODEL_DOSYA


def status():
    return dict(_STATUS)


def status_code():
    """Machine-readable readiness outcome: '' when ready/unknown.

    Fixed vocabulary (never paths or secrets): MODEL_MISSING, MODEL_CORRUPT,
    ENGINE_MISSING, ENGINE_START_ERROR, ENGINE_TIMEOUT, CANCELLED.
    """
    return _STATUS_CODE


def _kod_koy(kod):
    global _STATUS_CODE
    _STATUS_CODE = kod


def cuda_root():
    """CUDA motor dizini: once paket ici, yoksa eski kullanici dizini."""
    paketlenmis = asset_root() / 'cuda'
    if (paketlenmis / 'llama-server.exe').is_file():
        return paketlenmis
    return paths.engines_dir('b11972-cuda12')


def motor_secenekleri():
    """Which engines exist on disk right now (no download, no probing).

    Returns a list of dicts: key, installed, size_mb. 'auto' is always usable.
    """
    root = asset_root()
    rows = [{'key': 'auto', 'installed': True, 'size_mb': 0},
            {'key': 'cpu', 'installed': (root / 'cpu' / 'llama-server.exe').is_file(), 'size_mb': 0},
            {'key': 'vulkan', 'installed': (root / 'vulkan' / 'llama-server.exe').is_file(), 'size_mb': 0},
            {'key': 'cuda', 'installed': (cuda_root() / 'llama-server.exe').is_file(), 'size_mb': 0}]
    for row in rows:
        if row['installed'] and row['key'] != 'auto':
            folder = root / row['key'] if row['key'] != 'cuda' else cuda_root()
            try:
                row['size_mb'] = int(sum(p.stat().st_size for p in folder.rglob('*') if p.is_file()) / 1048576)
            except OSError:
                row['size_mb'] = 0
    return rows


def close():
    global _SESSION, _GENERATION
    with _LOCK:
        _GENERATION += 1
        old, _SESSION = _SESSION, None
        _STATUS.update(state=t('Bekliyor'), backend='', device='', error='')
        _kod_koy('')
    if old is not None: old.close()


def set_backend(name):
    global _BACKEND
    if name not in ('auto', 'cpu', 'vulkan', 'cuda'):
        raise ValueError('Geçersiz motor')
    close()
    _BACKEND = name


def hazir_oturum(yol=None):
    if _SESSION is not None:
        if _SESSION.alive(): return _SESSION
        _STATUS.update(state=t('Model süreci durdu'), backend='', device='', error=t('Anlamsal arama için motoru yeniden başlatın.'))
    return None


def isit_oturumu(yol=None, cancel=None, zaman_asimi=90):
    global _SESSION
    generation = _GENERATION
    with _START_LOCK:
        cancelled = lambda: generation != _GENERATION or bool(cancel and cancel())
        if cancelled(): return None
        if hazir_oturum(yol) is not None:
            return _SESSION
        if _SESSION is not None:
            _SESSION.close()
            _SESSION = None
        if not Path(yol or _varsayilan_model_yolu()).is_file():
            _STATUS.update(state=t('Model eksik'), error=t('Kurulumu onarın; model dosyası bulunamadı.'))
            _kod_koy('MODEL_MISSING')
            return None
        _STATUS.update(state=t('Model yükleniyor'), error='')
        _kod_koy('')
        try:
            if yol is None:
                from .model_indir import gerekli_mi
                if gerekli_mi():
                    _kod_koy('MODEL_CORRUPT')
                    raise ValueError('Model dosyasının SHA-256 doğrulaması başarısız; kurulumu onarın.')
            new = Oturum(yol, backend=_BACKEND, cancel=cancelled, zaman_asimi=zaman_asimi)
            with _LOCK:
                if cancelled():
                    new.close()
                    _kod_koy('CANCELLED')
                    return None
                _SESSION = new
                _kod_koy('')
                _STATUS.update(state=t('Hazır'), backend=new.backend, device=new.device, error=new.fallback)
                return new
        except InterruptedError as exc:
            if generation == _GENERATION:
                _kod_koy('CANCELLED')
                _STATUS.update(state=t('Klasik arama etkin'), error=str(exc))
            return None
        except Exception as exc:
            if generation == _GENERATION:
                ileti = str(exc)
                if 'zaman aşımı' in ileti or 'timed out' in ileti.lower():
                    _kod_koy('ENGINE_TIMEOUT')
                elif isinstance(exc, ValueError) and 'SHA-256' in ileti:
                    _kod_koy('MODEL_CORRUPT')
                elif 'motor kurulu değil' in ileti or 'bulunamadı' in ileti:
                    _kod_koy('ENGINE_MISSING')
                else:
                    _kod_koy('ENGINE_START_ERROR')
                _STATUS.update(state=t('Klasik arama etkin'), error=ileti)
            return None


atexit.register(close)


def normalize(v):
    v = np.asarray(v, dtype=np.float32)
    if not np.isfinite(v).all():
        raise ValueError('Model sonlu olmayan vektör üretti')
    norm = np.linalg.norm(v, axis=-1, keepdims=True)
    if np.any(norm < 1e-12):
        raise ValueError('Model boş vektör üretti')
    return (v / norm).astype(np.float32)


_AYGIT_SATIRI = re.compile(
    r"^\s*(cuda|vulkan)(\d+):\s*(.+?)\s*\(\s*([\d.]+)\s*MiB\s*,\s*([\d.]+)\s*MiB\s*free\s*\)\s*$",
    re.IGNORECASE | re.MULTILINE)

VRAM_SORGU_SURESI = 30.0
VRAM_ONBELLEK_SURESI = 120.0
VRAM_YENIDEN_DENEME_SURESI = 30.0


def _vram_sorgula(exe_yolu, backend, beklenen_aygit, zaman_asimi=VRAM_SORGU_SURESI):
    """Ayni exe'nin `--list-devices` ciktisindan GPU bellegi.

    Donus: {'vram_bos_mb','vram_bos_oran','aygit','toplam_mb'} ya da None.
    Tek sart: o backend'den tam 1 aygit ve startup'taki aygit satiriyle
    ayni (backend, indis, ad) eslesmesi. Birden fazla GPU varsa ilk aygit
    varsayilmaz (belirsiz -> None). Sayi yoksa, eslesme yoksa, sure
    asiminda ya da her hatada None: RAM VRAM yerine kullanilmaz.
    """
    bilgi, _kalici = _vram_cozumle(exe_yolu, backend, beklenen_aygit, zaman_asimi)
    return bilgi


def _vram_cozumle(exe_yolu, backend, beklenen_aygit, zaman_asimi=VRAM_SORGU_SURESI):
    """_vram_sorgula + kalicilik: (bilgi|None, kalici_bool).

    kalici=True: cikti cozumlendi ama esleme guvenilir degil (birden fazla
    aygit, ad/indis uyusmazligi, tutarsiz sayi) — oturumda yeniden denemek
    sonucu degistirmez. kalici=False: surec hatasi/zaman asimi — gecici
    olabilir, daha sonra yeniden denenebilir.
    """
    try:
        butce = max(1.0, float(zaman_asimi))
    except (TypeError, ValueError):
        butce = VRAM_SORGU_SURESI
    try:
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        child_env = os.environ.copy()
        common = asset_root() / 'common'
        if common.is_dir():
            child_env['PATH'] = str(common) + os.pathsep + child_env.get('PATH', '')
        bitmis = subprocess.run([str(exe_yolu), '--list-devices'], capture_output=True,
                                timeout=butce, creationflags=flags, env=child_env)
        if bitmis.returncode:
            return None, False
        cikti = (bitmis.stdout + bitmis.stderr).decode('utf-8', 'replace')
        hedef = (backend or '').lower()
        adaylar = [(m.group(2), m.group(3).strip(), float(m.group(4)), float(m.group(5)))
                   for m in _AYGIT_SATIRI.finditer(cikti)
                   if m.group(1).lower() == hedef]
        if len(adaylar) != 1:
            return None, True
        indis, ad, toplam, bos = adaylar[0]
        beklenen = _AYGIT_SATIRI.search(beklenen_aygit or '')
        if (beklenen is None or beklenen.group(1).lower() != hedef
                or beklenen.group(2) != indis
                or beklenen.group(3).strip() != ad):
            return None, True
        if not (toplam > 0 and 0 <= bos <= toplam):
            return None, True
        return {'vram_bos_mb': bos, 'vram_bos_oran': bos / toplam,
                'aygit': f'{hedef}{indis}: {ad}', 'toplam_mb': toplam}, True
    except Exception:
        return None, False


def _own_process(process):
    """Kill native worker if the application crashes (Windows job ownership)."""
    if os.name != 'nt': return None
    import ctypes as c
    from ctypes import wintypes as w
    class Limits(c.Structure):
        _fields_ = [('user',c.c_int64),('jobuser',c.c_int64),('flags',w.DWORD),
                    ('min',c.c_size_t),('max',c.c_size_t),('count',w.DWORD),
                    ('affinity',c.c_size_t),('priority',w.DWORD),('scheduling',w.DWORD)]
    class Extended(c.Structure):
        _fields_ = [('basic',Limits),('io',c.c_uint64*6),('processmem',c.c_size_t),
                    ('jobmem',c.c_size_t),('peakprocess',c.c_size_t),('peakjob',c.c_size_t)]
    kernel = c.windll.kernel32
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE,c.c_int,c.c_void_p,w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE,w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.CreateJobObjectW(None,None)
    info = Extended(); info.basic.flags = 0x2000  # KILL_ON_JOB_CLOSE
    if not handle: raise OSError('Model süreç sahipliği kurulamadı')
    if not kernel.SetInformationJobObject(handle,9,c.byref(info),c.sizeof(info)) or not kernel.AssignProcessToJobObject(handle,w.HANDLE(int(process._handle))):
        kernel.CloseHandle(handle)
        raise OSError('Model süreci uygulamaya bağlanamadı')
    return handle


class Oturum:
    def __init__(self, model_yolu=None, *, backend='auto', cancel=None, zaman_asimi=90):
        self.model = str(Path(model_yolu or _varsayilan_model_yolu()).resolve())
        self._kilit = threading.RLock()
        self._close_lock = threading.Lock()
        self.proc = None
        self.fallback = ''
        self.cancel = cancel
        self.exe = ''
        self.device = ''
        self._vram = None
        self._vram_olc_zamani = 0.0
        self._vram_deneme_zamani = 0.0
        self._vram_sorguda = False
        self._son = time.monotonic() + max(zaman_asimi, 1)
        errors = []
        for choice in (['cuda', 'vulkan', 'cpu'] if backend == 'auto' else [backend]):
            if cancel and cancel(): raise InterruptedError('Model yüklemesi iptal edildi')
            directory = cuda_root() if choice == 'cuda' else asset_root() / choice
            exe = directory / 'llama-server.exe'
            if not exe.is_file():
                if backend != 'auto': errors.append(f'{choice}: motor kurulu değil')
                continue
            try:
                kalan = self._son - time.monotonic()
                if kalan <= 0:
                    raise TimeoutError('Model yükleme zaman aşımı')
                self._start(exe, choice, zaman_asimi=kalan)
                self.backend, self.fallback = choice, '; '.join(errors)
                return
            except InterruptedError:
                self.close()
                raise
            except Exception as exc:
                # Zaman aşımı dahil her _start hatası birleştirilir; bilgi metinde
                # üst katmana taşınır, sonraki motora geçiş sürer.
                self.close()
                errors.append(f'{choice}: {exc}')
        raise RuntimeError('; '.join(errors) or 'Embedding motoru bulunamadı')

    def _start(self, exe, backend, zaman_asimi=90):
        deadline = time.monotonic() + zaman_asimi
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        child_env = os.environ.copy()
        common = asset_root() / 'common'
        if common.is_dir():
            child_env['PATH'] = str(common) + os.pathsep + child_env.get('PATH','')
        self.exe = str(exe)
        if backend != 'cpu':
            check = subprocess.run([str(exe), '--list-devices'], capture_output=True,
                                   timeout=min(45, max(0, deadline - time.monotonic())),
                                   creationflags=flags, env=child_env)
            devices = (check.stdout + check.stderr).decode('utf-8', 'replace')
            required = 'CUDA' if backend == 'cuda' else 'Vulkan'
            if check.returncode or not re.search(r'^\s*'+required+r'\d+:',devices,re.MULTILINE):
                raise RuntimeError('Uygun GPU/sürücü bulunamadı')
            self.device = next(line.strip() for line in devices.splitlines() if re.match(r'\s*'+required+r'\d+:',line))
        else:
            self.device = 'CPU'
        if time.monotonic() >= deadline:
            raise TimeoutError('Model yükleme zaman aşımı')
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.key = secrets.token_hex(32)
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cmd = [str(exe), '-m', self.model, '--host', '127.0.0.1', '--port', str(self.port),
               '--api-key', self.key, '--embeddings', '--pooling', 'mean', '--ctx-size', '2048',
               '--batch-size', '1024', '--ubatch-size', '512', '--parallel', '1',
               '--n-gpu-layers', '0' if backend == 'cpu' else '99', '--no-webui', '--log-disable']
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=flags, cwd=exe.parent, env=child_env)
        self._job = _own_process(self.proc)
        while time.monotonic() < deadline:
            if self.cancel and self.cancel(): raise InterruptedError('Model yüklemesi iptal edildi')
            if not self.alive(): raise RuntimeError('Model süreci açılamadı')
            try:
                self.request('/health', timeout=min(1, max(0.001, deadline - time.monotonic())))
                return
            except Exception: time.sleep(0.1)
        raise TimeoutError('Model yükleme zaman aşımı')

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _vram_kilitle(self):
        """Kisa vadeli kilit; encode suruyorsa beklemeden eldekiyle don."""
        try:
            if self._kilit.acquire(blocking=False):
                return True
        except Exception:
            pass
        return False

    def vram_bilgi(self, zaman_asimi=VRAM_SORGU_SURESI):
        """Bu oturumun GPU bellegi ya da None. Asla bekletmez.

        Yalniz taze olcum doner (`VRAM_ONBELLEK_SURESI`): suresi dolan
        eski yuksek deger karara sokulmaz. Olcum yoksa/hazir degilse arka
        planda tek sorgu baslatilir (ust uste sorgu acilmaz) ve None
        doner; tarama beklemeden normal boyutta yurur. Gecici sorgu
        hatasi/uzamasi kalici kilit yaratmaz (sonra yeniden denenir);
        kalici esleme belirsizliginde None doner. CPU'da aranmaz.
        """
        if getattr(self, 'backend', 'cpu') == 'cpu':
            return None
        if not self._vram_kilitle():
            return self._taze_vram()
        try:
            if self._taze_vram() is not None:
                return self._taze_vram()
            if self._vram_sorguda:
                return None
            simdi = time.monotonic()
            if simdi - self._vram_deneme_zamani < VRAM_YENIDEN_DENEME_SURESI:
                # Yeni basarisiz deneme; hiz kesmeden bekle.
                return None
            self._vram_sorguda = True
            self._vram_deneme_zamani = simdi
            try:
                butce = max(1.0, float(zaman_asimi))
            except (TypeError, ValueError):
                butce = VRAM_SORGU_SURESI
            exe, backend, aygit = self.exe, self.backend, self.device
        finally:
            self._kilit.release()
        import threading as _th

        def _arka_plan():
            try:
                bilgi, kalici = _vram_cozumle(exe, backend, aygit, butce)
            except Exception:
                bilgi, kalici = None, False
            with self._kilit:
                self._vram_sorguda = False
                if bilgi is not None:
                    self._vram = bilgi
                    self._vram_olc_zamani = time.monotonic()
                elif kalici:
                    self._vram = False
                    self._vram_olc_zamani = time.monotonic()
                # else: gecici hata — olcum zamani degismez; suresi dolan
                # eski deger karara sokulmaz, sonra yeniden denenir.

        _th.Thread(target=_arka_plan, daemon=True).start()
        return None

    def _taze_vram(self):
        """Taze olcum sozlugu ya da None. Kilit disinda da cagrilabilir."""
        try:
            olcum = self._vram
            olc_zamani = self._vram_olc_zamani
        except AttributeError:
            return None
        if not isinstance(olcum, dict):
            return None
        try:
            taze = time.monotonic() - float(olc_zamani) < VRAM_ONBELLEK_SURESI
        except (TypeError, ValueError):
            return None
        return olcum if taze else None

    def vram_durumu(self) -> str:
        """'hazir' | 'bekliyor' | 'bilinmiyor'. Sorgu baslatmaz, bekletmez."""
        if getattr(self, 'backend', 'cpu') == 'cpu':
            return 'hazir'
        if not self._vram_kilitle():
            return 'bekliyor'
        try:
            if self._taze_vram() is not None:
                return 'hazir'
            if getattr(self, '_vram_sorguda', False):
                return 'bekliyor'
            if self._vram is False and self._vram_olc_zamani > 0.0:
                return 'bilinmiyor'
            return 'bekliyor'
        finally:
            self._kilit.release()

    def close(self):
        with self._close_lock:
            if self.proc is not None:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    try:
                        self.proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                        self.proc.wait(timeout=5)
                self.proc = None
            job = getattr(self, '_job', None)
            if job:
                self._job = None
                import ctypes
                ctypes.windll.kernel32.CloseHandle(job)

    @property
    def gpu_mu(self):
        return self.backend != 'cpu'

    def request(self, path, data=None, timeout=120):
        body = json.dumps(data).encode('utf-8') if data is not None else None
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=body,
                                     headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
        with self.http.open(req, timeout=timeout) as response: return json.load(response)

    def encode(self, metinler, gorev='sorgu', toplu=1, cancel=None, zaman_asimi=None):
        from . import embed_tune as _tune
        if not metinler: return np.zeros((0, DIM), dtype=np.float32)
        try:
            toplu = max(1, min(_tune.MAX_TOPLU, int(toplu)))
        except (TypeError, ValueError):
            toplu = _tune.NORMAL_TOPLU
        if zaman_asimi is None:
            zaman_asimi = _tune.PROBE_ZAMAN_ASIMI if toplu > 1 else _tune.NORMAL_ZAMAN_ASIMI
        try:
            butce = max(1.0, float(zaman_asimi))
        except (TypeError, ValueError):
            butce = _tune.NORMAL_ZAMAN_ASIMI
        # Toplam butce: kilit bekleme + tokenizasyon + tum embedding cagrilari.
        bitis = time.monotonic() + butce

        def kalan() -> float:
            return bitis - time.monotonic()

        def cagri_suresi() -> float:
            artakalan = kalan()
            if artakalan <= 0:
                raise TimeoutError('Gömme toplam süre aşımı')
            return min(butce, artakalan)

        prefix = SORGU_ONEKI if gorev == 'sorgu' else BELGE_ONEKI
        if not self._kilit.acquire(timeout=max(0.0, kalan())):
            raise TimeoutError('Gömme kilit zaman aşımı')
        try:
            if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
            header = self.request('/tokenize', {'content': prefix, 'add_special': True},
                                  timeout=cagri_suresi())['tokens']
            capacity = _tune.MAX_GIRDI_JETON - len(header)
            if capacity < 128: raise ValueError('Geçersiz görev öneki')
            adim = capacity - _tune.KAPLAMA_JETON
            # Metin -> ortusmeli jeton parcalari (sessiz kirpma yok).
            sahipler: list[int] = []
            parcalar: list[list[int]] = []
            for dizin, text in enumerate(metinler):
                if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
                tokens = self.request('/tokenize', {'content': text or ' ', 'add_special': False},
                                      timeout=cagri_suresi())['tokens']
                for start in range(0, max(1, len(tokens)), adim):
                    if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
                    parcalar.append(header + tokens[start:start + capacity])
                    sahipler.append(dizin)
                    if start + capacity >= len(tokens): break
            if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
            gruplar = _tune.toplu_grupla([len(p) for p in parcalar], toplu)
            parca_vektor: list = [None] * len(parcalar)
            for grup in gruplar:
                if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
                yigin = [parcalar[i] for i in grup]
                if len(yigin) > 1:
                    try:
                        yanit = self.request('/embedding', {'input': yigin},
                                             timeout=cagri_suresi())
                    except TimeoutError:
                        # Toplu istek zaman asimina ugradi: ayni kilit altinda
                        # sinirsiz tekli geri donuse girilmez; deneme bu
                        # tarama oturumunda kapatilir (cagiran kilitler).
                        raise
                    except InterruptedError:
                        raise
                    except Exception:
                        yanit = None  # Tekli geri donus ayni grubu isler.
                    else:
                        if isinstance(yanit, list) and len(yanit) == len(yigin):
                            for sira, oge in zip(grup, yanit):
                                v = np.asarray(oge['embedding'], dtype=np.float32).reshape(-1)
                                if v.size != 768: raise ValueError('Beklenmeyen model çıktı boyutu')
                                parca_vektor[sira] = normalize(v[:DIM])
                            if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
                            continue
                        # Bozuk toplu yanit: tekli geri donuse dus.
                    for sira in grup:
                        if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
                        tek = self.request('/embedding', {'input': parcalar[sira]},
                                           timeout=cagri_suresi())
                        v = np.asarray(tek[0]['embedding'], dtype=np.float32).reshape(-1)
                        if v.size != 768: raise ValueError('Beklenmeyen model çıktı boyutu')
                        parca_vektor[sira] = normalize(v[:DIM])
                    continue
                for sira in grup:
                    if cancel and cancel(): raise InterruptedError('Gömme iptal edildi')
                    tek = self.request('/embedding', {'input': parcalar[sira]},
                                       timeout=cagri_suresi())
                    v = np.asarray(tek[0]['embedding'], dtype=np.float32).reshape(-1)
                    if v.size != 768: raise ValueError('Beklenmeyen model çıktı boyutu')
                    parca_vektor[sira] = normalize(v[:DIM])
            vectors = []
            for dizin in range(len(metinler)):
                toplanego = [parca_vektor[i] for i, s in enumerate(sahipler) if s == dizin]
                vectors.append(normalize(np.mean(toplanego, axis=0)))
            return np.asarray(vectors, dtype=np.float32)
        finally:
            self._kilit.release()
