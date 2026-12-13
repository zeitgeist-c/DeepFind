"""Tüketim klasörü: kararlı dosya hedefe taşınır, indeks normal taramaya kalır."""
import os
import time

from deepfind import consume


def test_tuket_tasir(tmp_path):
    import sqlite3
    from deepfind import migrate, schema
    from deepfind.migrate import ensure_v5
    gelen = tmp_path / "gelen"
    gelen.mkdir()
    hedef = tmp_path / "arsiv"
    hedef.mkdir()
    dosya = gelen / "fatura.pdf"
    dosya.write_bytes(b"%PDF-1.4 x")
    past = time.time() - 10
    os.utime(dosya, (past, past))
    con = sqlite3.connect(str(tmp_path / "kasa.db"))
    schema.ensure_schema(con)
    ensure_v5(con)
    migrate.ensure_current(con)
    try:
        assert consume.tuket(con, str(dosya), str(hedef)) == "moved"
        assert not dosya.exists()
        assert (hedef / "fatura.pdf").exists()
    finally:
        con.close()


def test_tuket_cakisansa_numara_verir(tmp_path):
    import sqlite3
    from deepfind import migrate, schema
    from deepfind.migrate import ensure_v5
    gelen = tmp_path / "gelen"
    gelen.mkdir()
    hedef = tmp_path / "arsiv"
    hedef.mkdir()
    (hedef / "fatura.pdf").write_bytes(b"eski")
    dosya = gelen / "fatura.pdf"
    dosya.write_bytes(b"%PDF-1.4 yeni")
    past = time.time() - 10
    os.utime(dosya, (past, past))
    con = sqlite3.connect(str(tmp_path / "kasa.db"))
    schema.ensure_schema(con)
    ensure_v5(con)
    migrate.ensure_current(con)
    try:
        assert consume.tuket(con, str(dosya), str(hedef)) == "moved"
        assert (hedef / "fatura (2).pdf").exists()
    finally:
        con.close()


def test_failed_move_keeps_source_index(tmp_path, monkeypatch):
    from deepfind import migrate, vault

    target = tmp_path / "archive"
    target.mkdir()
    source = tmp_path / "invoice.pdf"
    source.write_bytes(b"invoice")
    past = time.time() - 10
    os.utime(source, (past, past))
    con = vault.open_vault(str(tmp_path / "vault.db"))
    try:
        migrate.ensure_current(con)
        con.execute("INSERT INTO files(path, name, ext) VALUES (?, ?, ?)",
                    (str(source), source.name, source.suffix))
        con.commit()

        def fail_move(*args):
            raise PermissionError("file in use")

        monkeypatch.setattr(consume.os, "rename", fail_move)
        assert consume.tuket(con, str(source), str(target)) == "skipped"
        assert con.execute("SELECT path FROM files").fetchone() == (str(source),)
        assert source.read_bytes() == b"invoice"
    finally:
        con.close()


def test_tuket_kararsiz_ve_desteksiz_bekler(tmp_path):
    import sqlite3
    from deepfind import migrate, schema
    from deepfind.migrate import ensure_v5
    gelen = tmp_path / "gelen"
    gelen.mkdir()
    hedef = tmp_path / "arsiv"
    hedef.mkdir()
    taze = gelen / "taze.pdf"
    taze.write_bytes(b"%PDF-1.4 x")
    exe = gelen / "kur.exe"
    exe.write_bytes(b"MZ")
    con = sqlite3.connect(str(tmp_path / "kasa.db"))
    schema.ensure_schema(con)
    ensure_v5(con)
    migrate.ensure_current(con)
    # Kararlilik esigi mtime'a bakar; yavas/antiviruslu diskte dosya olusturma
    # ile kontrol arasinda 2 sn gecebiliyor. Niyeti sabitlemek icin mtime'i
    # "az once degisti" olarak acikca isaretle (esik degismiyor).
    now = time.time()
    os.utime(taze, (now, now))
    try:
        assert consume.tuket(con, str(taze), str(hedef)) == "unstable"
        assert taze.exists()
        assert consume.tuket(con, str(exe), str(hedef)) == "skipped"
        assert exe.exists()
    finally:
        con.close()
