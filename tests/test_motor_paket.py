"""Motor paketi testleri: uc motor + paylasilan model + manifest kayitlari."""
import hashlib
import json
import os
import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from deepfind import engine  # noqa: E402

KOK = Path(__file__).resolve().parents[1]
VARLIK = KOK / "build" / "embedding"


def _sha(p):
    with p.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def test_manifest_kayitlari_tam():
    man = json.loads((VARLIK / "manifest.json").read_text(encoding="utf-8"))
    assert man["engine"] == "b11972"
    assert man["files"]["embeddinggemma-2-Q8_0.gguf"]["sha256"] == \
        "2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135"
    for name in ("llama-b11972-bin-win-cuda-12.4-x64.zip",
                 "cudart-llama-bin-win-cuda-12.4-x64.zip"):
        assert man["files"][name]["sha256"], name
        assert (VARLIK / name).is_file(), name
    for backend in ("cpu", "vulkan", "cuda"):
        assert "llama-server.exe" in man["extracted"][backend], backend
        assert (VARLIK / backend / "llama-server.exe").is_file(), backend
    assert "llama-server.exe" in man["extracted"]["cuda"]
    assert "Blackwell" in man.get("cuda_note", "") or "5060" in man.get("cuda_note", "")


def test_uc_motor_diskte(monkeypatch):
    monkeypatch.setattr(engine, "asset_root", lambda: VARLIK)
    sec = {r["key"]: r for r in engine.motor_secenekleri()}
    assert set(sec) == {"auto", "cpu", "vulkan", "cuda"}
    for anahtar in ("cpu", "vulkan", "cuda"):
        assert sec[anahtar]["installed"] is True, anahtar
        assert sec[anahtar]["size_mb"] > 0, anahtar


def test_cuda_paket_oncelikli_kullanici_yedekli(tmp_path, monkeypatch):
    paketlenmis = tmp_path / "emb"
    (paketlenmis / "cuda").mkdir(parents=True)
    monkeypatch.setattr(engine, "asset_root", lambda: paketlenmis)
    monkeypatch.setattr(engine.paths, "engines_dir", lambda *_a: tmp_path / "kullanici")
    assert engine.cuda_root() == tmp_path / "kullanici"
    (paketlenmis / "cuda" / "llama-server.exe").write_bytes(b"x")
    assert engine.cuda_root() == paketlenmis / "cuda"


def test_staged_runtime_files_match_manifest():
    manifest = json.loads((VARLIK / "manifest.json").read_text(encoding="utf-8"))
    for backend in ("cpu", "vulkan", "cuda"):
        for name, metadata in manifest["extracted"][backend].items():
            path = VARLIK / backend / name
            assert path.stat().st_size == metadata["size"], path
            assert _sha(path) == metadata["sha256"], path


def test_spec_keeps_cuda_dll_and_ignores_stale_build_files(tmp_path, monkeypatch):
    version = tmp_path / "src/deepfind/version.py"
    version.parent.mkdir(parents=True)
    version.write_text('__version__ = "1.2.3"', encoding="utf-8")
    embedding = tmp_path / "build/embedding"
    manifest = {"extracted": {}}
    for backend in ("cpu", "vulkan", "cuda"):
        directory = embedding / backend
        directory.mkdir(parents=True)
        dll = directory / "llama.dll"
        dll.write_bytes(b"cuda" if backend == "cuda" else b"portable")
        manifest["extracted"][backend] = {dll.name: {}}
    (embedding / "cpu/stale.dll").write_bytes(b"stale")
    (embedding / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def no_dependencies(*_args, **_kwargs):
        return []

    hooks = ModuleType("PyInstaller.utils.hooks")
    for name in ("collect_data_files", "collect_dynamic_libs", "collect_submodules"):
        setattr(hooks, name, no_dependencies)
    versioninfo = ModuleType("PyInstaller.utils.win32.versioninfo")
    for name in ("VSVersionInfo", "FixedFileInfo", "StringFileInfo", "StringTable",
                 "StringStruct", "VarFileInfo", "VarStruct"):
        setattr(versioninfo, name, no_dependencies)
    monkeypatch.setitem(sys.modules, hooks.__name__, hooks)
    monkeypatch.setitem(sys.modules, versioninfo.__name__, versioninfo)

    def analysis(*_args, datas, **_kwargs):
        return SimpleNamespace(binaries=[], datas=[
            (str(Path(target) / Path(source).name), source, "DATA") for source, target in datas
        ], pure=[], scripts=[])

    result = runpy.run_path(str(KOK / "packaging/DeepFind.spec"), init_globals={
        "SPECPATH": str(tmp_path / "packaging"), "Analysis": analysis, "PYZ": no_dependencies,
        "EXE": no_dependencies, "COLLECT": no_dependencies,
    })
    dlls = {Path(target).as_posix(): Path(source).read_bytes()
            for target, source, _ in result["a"].datas if target.endswith(".dll")}
    assert dlls == {"embedding/common/llama.dll": b"portable", "embedding/cuda/llama.dll": b"cuda"}
