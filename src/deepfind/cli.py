"""DeepFind CLI: kasa kur, tara, ara. Arayuz A7'de; bu komut dikey akis kanitidir."""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from .migration import default_vault_path


def _load():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from deepfind import vault, schema, scan, extract, index, search  # noqa: E402
    from deepfind import coordinator, exclusions, history, rank  # noqa: E402
    from deepfind.migrate import ensure_v4  # noqa: E402
    return vault, schema, scan, extract, index, search, rank, history, None, \
        coordinator, exclusions, ensure_v4


def _open_db(args):
    """Kasa ac + sema zincirini uygula (idempotent). Sifresiz SQLite."""
    vault, schema, _s, _e, _i, _se, _r, _h, _v, _c, _x, _m = _load()
    from deepfind.migrate import ensure_current
    try:
        con = vault.open_vault(args.kasa)
    except vault.EncryptedVaultError:
        print("HATA: kasa eski sifreli bicimde; once 'kasa-donustur' ile donusturun.",
              flush=True)
        raise SystemExit(3)
    except Exception:
        # Penceresiz pakette islenmemis hata masaustunde iletisim kutusu acar;
        # temiz cikis ver, iz birakma.
        print("HATA: kasa acilmadi (yolu ve erisimi kontrol edin).", flush=True)
        raise SystemExit(3)
    try:
        ensure_current(con)
    except Exception:
        try:
            con.close()
        except Exception:
            pass
        print("HATA: kasa acilmadi (sema/butunluk).", flush=True)
        raise SystemExit(3)
    return con


def cmd_tani(args) -> int:
    """Tani ciktisi: surumler, sayilar, OCR durumu, yedek durumu (sirsiz)."""
    from deepfind.version import __version__
    from deepfind import ocr as _ocr
    con = _open_db(args)
    try:
        meta = {k: v for k, v in con.execute("SELECT k, v FROM schema_meta").fetchall()}
        n_belge = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        n_seg = con.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
        try:
            bekleyen = con.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('pending','running')").fetchone()[0]
        except Exception:
            bekleyen = -1
        try:
            kokler = con.execute("SELECT COUNT(*) FROM roots WHERE enabled=1").fetchone()[0]
        except Exception:
            kokler = -1
    finally:
        con.close()
    try:
        motor_hazir, motor_eksik = _ocr.engine_ok()
    except Exception:
        motor_hazir, motor_eksik = False, ["bilinmiyor"]
    try:
        ram_mb = _ocr.avail_ram()
    except Exception:
        ram_mb = None
    print(f"DeepFind {__version__}", flush=True)
    print(f"sema={meta.get('schema_version', '?')} "
          f"normalizer={meta.get('normalizer_version', '?')} "
          f"extractor={meta.get('extractor_version', '?')} "
          f"ocr={meta.get('ocr_version', '?')}", flush=True)
    print(f"belge={n_belge} segment={n_seg} bekleyen_is={bekleyen} kok={kokler}",
          flush=True)
    print(f"rapidocr={'hazir' if motor_hazir else 'eksik:' + ','.join(motor_eksik)}",
          flush=True)
    print(f"ram_kullanilabilir_mb={ram_mb if ram_mb is not None else '?'}", flush=True)
    return 0


def cmd_init(args) -> int:
    vault, schema, *_ = _load()
    os.makedirs(os.path.dirname(os.path.abspath(args.kasa)), exist_ok=True)
    con = _open_db(args)
    try:
        pass
    finally:
        con.close()
    print(f"Kasa hazir: {args.kasa}", flush=True)
    return 0


def cmd_donustur(args) -> int:
    """Eski sifreli kasayi sifresiz bicime donustur (sentetik kopyada denendi)."""
    from deepfind import vault as _v, vault_convert as _vc
    if not os.path.isfile(args.kasa):
        print(f"HATA: kasa bulunamadi: {args.kasa}", flush=True)
        return 2
    if not _v.is_encrypted(args.kasa):
        print("Kasa zaten sifresiz bicimde; islem gerekmedi.", flush=True)
        return 0
    try:
        sessiz = _vc.passwordless_convert(args.kasa)
    except Exception:
        sessiz = None
    if sessiz is not None:
        print(f"Donustu (parolasiz kurulum sessiz yukseltildi): {sessiz['kasa']} "
              f"(eski sifreli yedek: {sessiz['rollback']})", flush=True)
        return 0
    pw = getpass.getpass("Mevcut kasa parolasi (yalniz donusum icin istenir): ")
    try:
        rapor = _vc.convert(args.kasa, pw)
    except ValueError as e:
        print(f"HATA: {e}", flush=True)
        return 3
    print(f"Donustu: {rapor['kasa']} (eski sifreli yedek: {rapor['rollback']})",
          flush=True)
    return 0


def cmd_tara(args) -> int:
    vault, schema, scan, extract, index, _s6, _r, _h, _v, coordinator, _exc, _m4 = _load()
    try:
        con = _open_db(args)
    except Exception:
        print("HATA: kasa acilmadi (surum/butunluk).", flush=True)
        return 3
    try:
        stats = coordinator.run_scan(con, args.kasa, args.kok, limit=getattr(args, "limit", None))
    except coordinator.AlreadyRunning:
        print("HATA: baska bir tarama aktif (tek koordinator).", flush=True)
        return 4
    finally:
        con.close()
    print(f"Tarama: {stats['result']} — {stats['found']} bulundu, {stats['done']} islendi,"
          f" {stats['failed']} basarisiz, {stats['missing']} kayip.", flush=True)
    return 0


def cmd_haric(args) -> int:
    _vault, _schema, _s3, _e4, _i5, _s6, rank, history, _v9, _c10, exclusions, _m4 = _load()
    con = _open_db(args)
    try:
        with _c10.ScanLock(args.kasa):
            rule, n = exclusions.add_and_purge(con, args.kural)
    finally:
        con.close()
    print(f"Haric: {rule} — {n} dosyanin icerigi temizlendi.", flush=True)
    return 0


def cmd_ara(args) -> int:
    _vault, _schema, _s3, _e4, _i5, _v1search, rank, history, _v9, _c10, _e11, _m4 = _load()
    con = _open_db(args)
    try:
        kw = {"year": args.yil, "ext": args.tur} if (args.yil or args.tur) else {}
        if getattr(args, "zayif", False):
            kw["zayiflari_goster"] = True
        from deepfind import embed
        try:
            embed.isit_oturumu()
        except (InterruptedError, TimeoutError):
            pass
        try:
            out = rank.search_semantic(con, args.sorgu, limit=int(args.limit), **kw)
        finally:
            embed.close()
        if out.get('semantic_error'):
            print(out['semantic_error'],flush=True)
            return 4
        filt = f"|yil={args.yil}|tur={args.tur}" if kw else ""
        history.save(con, args.sorgu, filt)
    finally:
        con.close()
    if out["empty"]:
        print("Bos sorgu: son aramalar (A7).", flush=True)
        return 0
    if not out["results"]:
        if out.get("zayif_sadece"):
            print("Guclu eslesme yok.", flush=True)
        else:
            print("Sonuc yok.", flush=True)
        if out.get("gizlenen"):
            print(f"{out['gizlenen']} zayif eslesme gizlendi (--zayif ile goster).",flush=True)
        if out["suggestions"]:
            print("Yakin oneriler: " + ", ".join(out["suggestions"]), flush=True)
        return 0
    for r in out["results"]:
        yer = r["label"] + (f" (sayfa {r['page']})" if r["page"] else "")
        print(f"- {r['name']} [{r['ext']}] @{yer} <{r['score_class']}> ({', '.join(r['why'])})"
              f"\n  {r['snippet']}\n  {r['path']}",flush=True)
    if out.get("gizlenen"):
        print(f"{out['gizlenen']} zayif eslesme gizlendi (ayrinti icin GUI).",flush=True)
    if out["suggestions"]:
        print("Yakin oneriler: " + ", ".join(out["suggestions"]), flush=True)
    return 0


def cmd_yedek(args) -> int:
    _vault, _schema, *_rest, _m4 = _load()
    from deepfind import backup as _yb
    con = _open_db(args)
    try:
        y = _yb.create_backup(con, args.kasa, None, args.hedef,
                              manual=args.manuel, forbid_under=[args.kok] if args.kok else None)
    except ValueError as e:
        print(f"HATA: {e}", flush=True)
        return 2
    finally:
        con.close()
    print(f"Yedek: {y}", flush=True)
    return 0


def cmd_yedek_liste(args) -> int:
    from deepfind import backup as _yb
    for b in _yb.list_backups(args.hedef):
        print(f"- {os.path.basename(b['path'])} "
              f"({'manuel' if b['manuel'] else 'otomatik'}, {b['boyut'] // 1024} KB)",
              flush=True)
    return 0


def cmd_geri_yukle(args) -> int:
    _vault, _schema, *_rest, _m4 = _load()
    from deepfind import backup as _yb
    con = _open_db(args)
    con.close()
    rap = _yb.restore_replace(args.kasa, None, args.yedek, args.staging,
                              backup_password=args.yedek_sifre)
    print(f"Geri yuklendi: {rap['kasa_counts']} (korunan kural: "
          f"{len(rap.get('korunan_kurallar', []))})", flush=True)
    return 0


def cmd_parola(args) -> int:
    print("HATA: parola ozelligi kaldirildi; kasa sifresiz kullanilir.", flush=True)
    return 2


def cmd_sikistir(args) -> int:
    """VACUUM: shrink the physical size. Run while the app is CLOSED;
on a large vault it takes minutes and needs temp disk equal to the vault size."""
    _vault, _schema, *_rest, _m4 = _load()
    before = os.path.getsize(args.kasa) if os.path.exists(args.kasa) else 0
    con = _open_db(args)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("VACUUM")
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        pages = con.execute("PRAGMA page_count").fetchone()[0]
        size_page = con.execute("PRAGMA page_size").fetchone()[0]
    finally:
        con.close()
    after = os.path.getsize(args.kasa) if os.path.exists(args.kasa) else 0
    print(f"once={before/1024**3:.2f} GB sonar={after/1024**3:.2f} GB "
          f"sayfa={pages}x{size_page}", flush=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="deepfind")
    ap.add_argument("--kasa")
    ap.add_argument("--sifre", help="(yok sayilir) eski cagrilarla uyumluluk")
    sub = ap.add_subparsers(dest="komut", required=True)
    sub.add_parser("init", help="Yeni sifresiz kasa kur")
    p_t = sub.add_parser("tara", help="Kok dizini tara ve indeksle")
    p_t.add_argument("kok")
    p_t.add_argument("--limit", type=int, default=None,
                     help="Bu calistirmada en fazla kac dosya islenir (kalan sonraki tura kalir)")
    p_a = sub.add_parser("ara", help="Kasada ara")
    p_a.add_argument("sorgu")
    p_a.add_argument("--limit", default="50")
    p_a.add_argument("--yil", default=None)
    p_a.add_argument("--tur", default=None)
    p_a.add_argument("--zayif", action="store_true",
                     help="Zayif eslesmeleri de goster (esik uygulanmaz)")
    p_h = sub.add_parser("haric-tut", help="Klasoru kapsam disi birak ve icerigini temizle")
    p_h.add_argument("kural")
    p_y = sub.add_parser("yedek-al", help="Sifreli indeks yedegi olustur")
    p_y.add_argument("--hedef", required=True)
    p_y.add_argument("--kok", default=None)
    p_y.add_argument("--manuel", action="store_true")
    p_yl = sub.add_parser("yedek-liste", help="Yedekleri listele")
    p_yl.add_argument("--hedef", required=True)
    p_g = sub.add_parser("geri-yukle", help="Yedekten geri yukle (rollback'li)")
    p_g.add_argument("yedek")
    p_g.add_argument("--staging", required=True)
    p_g.add_argument("--yedek-sifre", default=None)
    sub.add_parser("kasa-donustur", help="Eski sifreli kasayi sifresiz bicime donustur")
    p_p = sub.add_parser("parola-degistir", help="(kaldirildi) Kasa parolasini degistir (once yedek)")
    p_p.add_argument("yeni")
    p_p.add_argument("--hedef", required=True)
    sub.add_parser("tani", help="Tani ciktisi: surumler, sayilar, OCR durumu")
    sub.add_parser("sikistir", help="Kasayi VACUUM ile fiziksel kucult (uygulama kapali iken)")
    args = ap.parse_args(argv)
    if args.kasa is None:
        args.kasa = str(default_vault_path())
    if args.komut == "init":
        return cmd_init(args)
    if args.komut == "tara":
        return cmd_tara(args)
    if args.komut == "haric-tut":
        return cmd_haric(args)
    if args.komut == "yedek-al":
        return cmd_yedek(args)
    if args.komut == "yedek-liste":
        return cmd_yedek_liste(args)
    if args.komut == "geri-yukle":
        return cmd_geri_yukle(args)
    if args.komut == "parola-degistir":
        return cmd_parola(args)
    if args.komut == "kasa-donustur":
        return cmd_donustur(args)
    if args.komut == "tani":
        return cmd_tani(args)
    if args.komut == "sikistir":
        return cmd_sikistir(args)
    return cmd_ara(args)


if __name__ == "__main__":
    raise SystemExit(main())
