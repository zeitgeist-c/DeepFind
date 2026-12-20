"""Semantic document retrieval from encrypted embeddings, with source filters."""
from __future__ import annotations
import re
import time
from . import normalize as nz, snippet as snip
from .theme import t


def _apply_meta_filters(filters, args, *, year=None, ext=None, tag=None):
    """Apply year (single or range), ext (single or multi), and tag (multi + -exclude)."""
    if year:
        ys = str(year).strip()
        m = re.fullmatch(r"(\d{4})\s*(?:-|\.\.)\s*(\d{4})", ys)
        if m:
            y1, y2 = sorted((int(m.group(1)), int(m.group(2))))
            filters.append(
                "EXISTS(SELECT 1 FROM file_years y WHERE y.file_id=f.file_id"
                " AND CAST(y.year AS INTEGER) BETWEEN ? AND ?)"
            )
            args.extend([y1, y2])
        else:
            filters.append("EXISTS(SELECT 1 FROM file_years y WHERE y.file_id=f.file_id AND y.year=?)")
            args.append(ys)
    if ext:
        if isinstance(ext, (list, tuple, set)):
            exts = [str(e).strip().lower() for e in ext if str(e).strip()]
        else:
            exts = [p.strip().lower() for p in str(ext).split(",") if p.strip()]
        if len(exts) == 1:
            filters.append("f.ext=?")
            args.append(exts[0])
        elif len(exts) > 1:
            ph = ",".join("?" * len(exts))
            filters.append(f"f.ext IN ({ph})")
            args.extend(exts)
    if tag:
        tokens = [p.strip().lower() for p in re.split(r"[,;]+|\s+", str(tag).strip()) if p.strip()]
        for tok in tokens:
            if tok.startswith("-") and len(tok) > 1:
                filters.append(
                    "NOT EXISTS(SELECT 1 FROM file_tags t WHERE t.file_id=f.file_id AND t.tag=?)"
                )
                args.append(tok[1:])
            else:
                filters.append(
                    "EXISTS(SELECT 1 FROM file_tags t WHERE t.file_id=f.file_id AND t.tag=?)"
                )
                args.append(tok)

def _terim_eslesir(terim, jetonlar):
    """Fold edilmis jeton kumesinde terim var mi (Turkce ek/circumflex toleransli)."""
    if terim in jetonlar:
        return True
    if len(terim) < 5:
        return False
    for jeton in jetonlar:
        if len(jeton) >= 5 and (jeton.startswith(terim) or terim.startswith(jeton)):
            return True
    return False


# Sayfa seciminde ayrinti kirilmasi icin durak kelimeler (V3).
# Anlamsal bant disinda kalanlari elemez; yalniz yakin skorlar arasinda
# sorgunun birden cok ayrintisini ayni baglamda karsilayani one cikarir.
DURDUR = frozenset(("ve", "veya", "bir", "da", "de", "ki", "mı", "mi", "mu", "mü",
    "ile", "için", "gibi", "kadar", "olan", "olarak", "hem", "ama", "fakat",
    "çünkü", "diye", "sonra", "önce", "daha", "çok", "az", "ise", "ya",
    "bu", "şu", "o", "ne", "her"))

SAYFA_BANT = 0.02  # en iyi segmentin bu kadar gerisindeki adaylar kapsama yarisir


def _sayfa_sec(terimler, adaylar, metinler):
    """Dar bantta en cok ayrinti karsilayan sayfayi sec.

    `adaylar`: [(benzerlik, seg_id, label, page), ...] (en iyi ilk).
    `metinler`: {seg_id: raw_text}. Donus: (seg_id, label, page).
    Skor disi birakilmaz; esitlikte yuksek benzerlik kazanir.
    """
    en_b = max(s for s, _, _, _ in adaylar)
    yaris = [(s, i, e, p) for s, i, e, p in adaylar if s >= en_b - SAYFA_BANT - 1e-9]
    en_iyi = (-1, -1.0)
    sec = (yaris[0][1], yaris[0][2], yaris[0][3])
    for s, i, e, p in yaris:
        jetonlar = set(nz.tokens_folded(metinler.get(i, "")))
        kapsama = sum(1 for t in terimler if _terim_eslesir(t, jetonlar))
        if (kapsama, s) > en_iyi:
            en_iyi = (kapsama, s)
            sec = (i, e, p)
    return sec

HAVUZ = 500  # odaksal daraltma icin sabit aday havuzu (sayfadan bagimsiz)

# Anlamsal kuyruk esigi: en iyi skordan bu kadar geride kalan elenir.
# Vektor uzayinda alakasiz belgeler bile 0.7+ benzerlik verir (ortak yon),
# bu yuzden mutlak esik degil, en iyiye gore bagil marj kullanilir.
# En iyi sonuc her zaman korunur (en az 1 sonuc).
ESIK_MARJ = 0.03

# Karsiliksiz sorgu tabani: en iyi skor bunun altindaysa guclu eslesme yok
# sayilir, liste bos doner (zayif adaylar ayrica istenebilir).
# Kalibrasyon: 15 sorguluk gercek model olcumunde karsilikli sorgularin
# en iyisi >=0.760, karsiliksiz sorgularin en iyisi <=0.725 cikti.
MUTLAK_ESIK = 0.74


def _dosya_metinleri(con, file_ids):
    """Havuzdaki dosyalarin tum metin parcalarini birlestir (cok parcali kapsama)."""
    if not file_ids:
        return {}
    yer = ",".join("?" * len(file_ids))
    out = {}
    for fid, metin in con.execute(
            f"SELECT file_id, raw_text FROM segments WHERE file_id IN ({yer})",
            list(file_ids)):
        out.setdefault(fid, []).append(metin or "")
    return {fid: "\n".join(parcalar) for fid, parcalar in out.items()}


def _odakla(con, ordered, terimler):
    """Sorgu terimlerini birlikte karsilayan belgeleri one cikar.

    Kisi + belge turu gibi cok terimli sorguda (ornegin "Ahmet Oz vekaletname")
    yalniz bir terimi gecen belgeler sonucu doldurmaz. Genel dogal dil sorgusu
    kelime zorunluluguna indirilmez: daraltma YALNIZCA su uc kosul birlikte
    saglanirsa uygulanir:
    1) en az 2 bilgilendirici terim korpusta geciyor,
    2) havuzda tum terimleri karsilayan en az bir belge var,
    3) anlamsal birincinin kendisi tum terimleri karsiliyor.
    Aksi halde saf anlamsal siralama korunur (farkli sozcuklu dogru hedefler ve
    esanlamli anlatimlar elenmez). Havuz sabittir; sayfa/boyut degisince sonuc
    listesi degismez, tekrar/kayip olmaz.
    """
    if not terimler or not ordered:
        return ordered
    havuz = ordered[:HAVUZ]
    metinler = _dosya_metinleri(con, [fid for fid, (_sim, _d) in havuz])
    if not metinler:
        return ordered
    jetonlar = {fid: set(nz.tokens_folded(m)) for fid, m in metinler.items()}
    bilgilendirici = [t for t in terimler
                      if any(_terim_eslesir(t, j) for j in jetonlar.values())]
    if len(bilgilendirici) < 2:
        return ordered
    puanlar = {fid: sum(1 for t in bilgilendirici if _terim_eslesir(t, jetonlar.get(fid, ()))) / len(bilgilendirici)
               for fid, (_sim, _d) in havuz}
    if max(puanlar.values()) < 1.0:
        # Hicbir belge tum terimleri karsilamiyor: anlamsal siralama korunur.
        return ordered
    birinci = havuz[0][0]
    if puanlar.get(birinci, 0.0) < 1.0:
        # Anlamsal birinci farkli sozcuklu dogru hedef olabilir: eleme.
        return ordered
    return [oge for oge in havuz if puanlar.get(oge[0], 0.0) >= 1.0 - 1e-9]


def search_semantic(con, query, year=None, ext=None, limit=50, folder=None,
                    offset=0, tag=None, kodla=None, zayiflari_goster=False):
    from . import embed as embed_mod
    import numpy as np
    query=(query or '').strip()
    if len(query)>2000:
        raise ValueError('Sorgu çok uzun; en fazla 2000 karakter kullanın.')
    limit=max(1,min(int(limit),200));offset=max(0,int(offset))
    output=dict(results=[],suggestions=[],class_counts={'semantic':0},empty=not query,
                has_more=False,offset=offset,semantic=True)
    if not query:
        return output
    if kodla is None:
        session=embed_mod.hazir_oturum()
        if session is None:
            return dict(output,engine_status=embed_mod.status(),
                        semantic_error=t('Anlamsal arama modeli hazır değil. Model durumunu kontrol edip yeniden deneyin.'))
        kodla=lambda texts:session.encode(texts,gorev='sorgu')
    try:
        qvec=np.asarray(kodla([query]),dtype=np.float32)
        if qvec.shape!=(1,embed_mod.DIM) or not np.isfinite(qvec).all():
            raise ValueError('Geçersiz sorgu vektörü')
        qvec=qvec[0];qnorm=np.linalg.norm(qvec)
        if not np.isfinite(qnorm) or qnorm<1e-12:raise ValueError('Boş sorgu vektörü')
        qvec=qvec/qnorm
    except Exception:
        return dict(output,semantic_error=t('Arama modeli sorguyu işleyemedi. Model durumunu kontrol edip yeniden deneyin.'))
    filters = ["e.model_ver=?", "e.dim=?", "f.index_status NOT IN ('excluded','pending','missing')", "f.source_status='ok'", "s.kind NOT IN ('name_only','context')"]
    args = [embed_mod.MODEL_VER, embed_mod.DIM]
    _apply_meta_filters(filters, args, year=year, ext=ext, tag=tag)
    if folder:
        filters.append('instr(lower(f.path),lower(?))>0'); args.append(folder)
    cursor = con.execute("SELECT f.file_id,f.path,f.name,f.ext,f.index_status,f.error_code,"
                         "s.seg_id,s.label,s.page,e.vec FROM embeddings e "
                         "JOIN segments s ON s.seg_id=e.seg_id JOIN files f ON f.file_id=s.file_id "
                         "WHERE " + ' AND '.join(filters), args)
    best = {}
    adaylar = {}
    indexed = 0
    for fid,path,name,fext,state,error,sid,label,page,blob in cursor:
        if len(blob) != embed_mod.DIM * 4: continue
        v = np.frombuffer(blob, dtype=np.float32)
        if not np.isfinite(v).all(): continue
        norm = np.linalg.norm(v)
        if not np.isfinite(norm) or norm < 1e-12: continue
        indexed += 1
        similarity = float(np.clip(np.dot(qvec, v / norm), -1.0, 1.0))
        if similarity <= 0: continue
        # Sayfa kirilmasi yalniz ilk 12 adayi kullanir; bellek sabit tutulur.
        liste = adaylar.setdefault(fid, [])
        liste.append((similarity, sid, label, page))
        if len(liste) > 12:
            liste.remove(min(liste))
        if fid in best and best[fid][0] >= similarity: continue
        best[fid] = (similarity, (path,name,fext,state,error,sid,label,page))

    ordered=sorted(best.items(),key=lambda item:(-item[1][0],item[1][1][0],item[0]))
    # Kisi + belge turu birlikte aranir; genel dogal dil sorgusu kelime
    # zorunluluguna indirilmez (bk. _odakla).
    ordered=_odakla(con, ordered, nz.tokens_folded(query))
    gizlenen = 0
    zayif_sadece = False
    if ordered and not zayiflari_goster:
        if ordered[0][1][0] < MUTLAK_ESIK:
            gizlenen = len(ordered)
            ordered = []
            zayif_sadece = True
        else:
            esik = ordered[0][1][0] - ESIK_MARJ
            tutulan = [oge for oge in ordered if oge[1][0] >= esik - 1e-9]
            gizlenen = len(ordered) - len(tutulan)
            ordered = tutulan or ordered[:1]
    selected=ordered[offset:offset+limit]
    # V3 sayfa kirilmasi: gosterilen her belgede, en iyiye yakin bantta
    # sorgunun en cok ayrintisini karsilayan sayfa one cikar (belge sirasi ayni).
    if selected:
        ter = [t for t in nz.tokens_folded(query) if len(t) > 2 and t not in DURDUR]
        sirali = {}
        for fid, (_sim, _data) in selected:
            sirali[fid] = sorted(adaylar.get(fid, []), reverse=True)[:12]
        tum_sidler = [sid for liste in sirali.values() for s, sid, _e, _p in liste
                      if s >= liste[0][0] - SAYFA_BANT - 1e-9]
        metinler = {}
        if tum_sidler:
            yer = ",".join("?" * len(tum_sidler))
            metinler = {r[0]: r[1] or "" for r in con.execute(
                f"SELECT seg_id, raw_text FROM segments WHERE seg_id IN ({yer})", tum_sidler)}
        yeni = []
        for fid, (sim, data) in selected:
            try:
                sid, etiket, sayfa = _sayfa_sec(ter, sirali[fid], metinler)
            except Exception:
                sid, etiket, sayfa = data[5], data[6], data[7]
            yeni.append((fid, (sim, (data[0], data[1], data[2], data[3],
                                    data[4], sid, etiket, sayfa))))
        selected = yeni
    # Page summary and years read in one query for the selected records; record
    # two queries per item (N+1) grew to 401 queries at limit=200.
    seg_idler = [data[5] for _fid, (_sim, data) in selected]
    dosya_idler = [fid for fid, _item in selected]
    raw_haritasi = {}
    if seg_idler:
        yer = ",".join("?" * len(seg_idler))
        raw_haritasi = {r[0]: r[1] for r in con.execute(
            f"SELECT seg_id, raw_text FROM segments WHERE seg_id IN ({yer})", seg_idler)}
    yil_haritasi = {}
    if dosya_idler:
        yer = ",".join("?" * len(dosya_idler))
        for fid, yil in con.execute(
                f"SELECT file_id, year FROM file_years WHERE file_id IN ({yer})", dosya_idler):
            yil_haritasi.setdefault(fid, []).append(yil)
    terimler = nz.tokens_folded(query)
    results=[]
    for fid,(similarity,data) in selected:
        path,name,fext,state,error,sid,label,page=data
        raw=raw_haritasi.get(sid,"")
        years=yil_haritasi.get(fid,[])
        results.append(dict(file_id=fid,path=path,name=name,ext=fext,label=label,page=page,
            seg_id=sid,snippet=snip.highlight(raw or '',terimler),
            score=round(similarity*100,1),score_class='semantic',vec_skor=round(similarity,3),
            why=['anlamsal benzerlik'],years=years,index_status=state,error_code=error,
            content_available=True))
    return dict(output,results=results,class_counts={'semantic':len(results)},
                has_more=len(ordered)>offset+limit,indexed_documents=len(best),
                gizlenen=gizlenen,zayif_sadece=zayif_sadece,
                index_message='' if indexed else 'Bu kapsamda aranabilir içerik vektörü yok. Kaynaklarınızı tarayın.')


def similar_documents(con, file_id: int, *, limit: int = 20) -> list[dict]:
    """Return semantically nearest indexed documents to the given file_id."""
    from . import embed as embed_mod
    import numpy as np

    limit = max(1, min(int(limit), 100))
    src_rows = con.execute(
        "SELECT e.vec FROM embeddings e JOIN segments s ON s.seg_id=e.seg_id"
        " WHERE s.file_id=? AND e.model_ver=?",
        (int(file_id), embed_mod.MODEL_VER),
    ).fetchall()
    if not src_rows:
        return []
    src_vecs = [np.frombuffer(v, dtype=np.float32) for (v,) in src_rows if v]
    if not src_vecs:
        return []
    centroid = np.mean(np.vstack(src_vecs), axis=0)
    norm = float(np.linalg.norm(centroid))
    if norm <= 1e-12:
        return []
    centroid = centroid / norm

    cand_rows = con.execute(
        "SELECT f.file_id, f.path, f.name, f.ext, f.index_status, f.error_code,"
        " s.seg_id, s.label, s.page, e.vec"
        " FROM embeddings e"
        " JOIN segments s ON s.seg_id=e.seg_id"
        " JOIN files f ON f.file_id=s.file_id"
        " WHERE e.model_ver=? AND f.file_id!=?"
        " AND f.index_status NOT IN ('missing', 'excluded')",
        (embed_mod.MODEL_VER, int(file_id)),
    ).fetchall()
    best: dict[int, tuple[float, tuple]] = {}
    for fid, path, name, fext, state, error, sid, label, page, blob in cand_rows:
        if not blob:
            continue
        vec = np.frombuffer(blob, dtype=np.float32)
        if vec.shape != centroid.shape:
            continue
        vn = float(np.linalg.norm(vec))
        if vn <= 1e-12:
            continue
        sim = float(np.dot(centroid, vec / vn))
        if fid not in best or sim > best[fid][0]:
            best[fid] = (sim, (path, name, fext, state, error, sid, label, page))
    ordered = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)[:limit]
    if not ordered:
        return []
    seg_ids = [data[5] for _fid, (_sim, data) in ordered]
    file_ids = [fid for fid, _item in ordered]
    raw_map = {}
    if seg_ids:
        ph = ",".join("?" * len(seg_ids))
        raw_map = {r[0]: r[1] or "" for r in con.execute(
            f"SELECT seg_id, raw_text FROM segments WHERE seg_id IN ({ph})", seg_ids)}
    year_map: dict[int, list] = {}
    if file_ids:
        ph = ",".join("?" * len(file_ids))
        for fid, yil in con.execute(
                f"SELECT file_id, year FROM file_years WHERE file_id IN ({ph})", file_ids):
            year_map.setdefault(fid, []).append(yil)
    results = []
    for fid, (sim, data) in ordered:
        path, name, fext, state, error, sid, label, page = data
        raw = raw_map.get(sid, "")
        results.append(dict(
            file_id=fid, path=path, name=name, ext=fext, label=label, page=page,
            seg_id=sid, snippet=snip.highlight(raw, []),
            score=round(sim * 100, 1), score_class="semantic", vec_skor=round(sim, 3),
            why=[t("Benzer belge")], years=year_map.get(fid, []),
            index_status=state, error_code=error, content_available=True,
        ))
    return results

def browse_filtered(con, *, year=None, ext=None, folder=None, tag=None, limit=50, offset=0):
    """List indexed documents by metadata without requiring a model."""
    args = []
    filters = ["f.index_status NOT IN ('excluded','pending','missing')", "f.source_status='ok'"]
    _apply_meta_filters(filters, args, year=year, ext=ext, tag=tag)
    if folder:
        import ntpath
        needle = ntpath.normcase(ntpath.normpath(folder)).casefold()

        def matches_folder(path):
            parent = ntpath.normcase(ntpath.dirname(path)).casefold()
            if ntpath.isabs(needle) or ntpath.splitdrive(needle)[0]:
                return parent == needle or parent.startswith(needle.rstrip("\\") + "\\")
            return any(needle in part for part in parent.split("\\"))

        con.create_function("deepfind_matches_folder", 1, matches_folder, deterministic=True)
        filters.append("deepfind_matches_folder(f.path)")
    offset = max(0, int(offset))
    limit = max(1, min(200, int(limit)))
    output = dict(results=[], suggestions=[], has_more=False, offset=offset, filter_only=True)
    if not args and not folder:
        return output
    rows = con.execute(
        "SELECT f.file_id,f.path,f.name,f.ext,f.index_status,f.error_code FROM files f WHERE "
        + " AND ".join(filters) + " ORDER BY f.name COLLATE NOCASE, f.path COLLATE NOCASE, f.file_id "
        "LIMIT ? OFFSET ?", (*args, limit + 1, offset),
    ).fetchall()
    output["has_more"] = len(rows) > limit
    output["results"] = [
        dict(file_id=fid, path=path, name=name, ext=kind, index_status=status, error_code=error,
             label="", why=[t("Seçili filtrelerle eşleşiyor")])
        for fid, path, name, kind, status, error in rows[:limit]
    ]
    return output


def save_search(con, name: str, query: str, year=None, ext=None, folder=None, tag=None) -> None:
    name = (name or "").strip()
    query = (query or "").strip()
    if not name or not (query or any((year, ext, folder, tag))):
        raise ValueError(t("Arama adı ve sorgu veya filtre gerekli."))
    con.execute("INSERT INTO saved_searches(name, query, year, ext, folder, tag) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(name) DO UPDATE SET query=excluded.query, year=excluded.year,"
                " ext=excluded.ext, folder=excluded.folder, tag=excluded.tag",
                (name, query, year, ext, folder, tag))
    con.commit()


def saved_searches(con) -> list:
    return [dict(name=name, query=query, year=year, ext=ext, folder=folder,
                 **({"tag": tag} if tag else {}))
            for name, query, year, ext, folder, tag in con.execute(
                "SELECT name, query, year, ext, folder, tag FROM saved_searches ORDER BY name")]


def delete_search(con, name: str) -> None:
    con.execute("DELETE FROM saved_searches WHERE name=?", (name,))
    con.commit()


def _csv_hucre(deger):
    """Neutralize CSV formula injection.

Excel/LibreOffice runs a cell starting with `=,+,-,@` as a formula;
since file names and tags are user/source controlled, a single quote is
prepended (the cell reads as text, the displayed value never changes)."""
    metin = "" if deger is None else str(deger)
    tehlikeli = ("=", "+", "-", "@", chr(9), chr(13))
    if metin.startswith(tehlikeli):
        return "'" + metin
    return metin


def results_csv(con, results) -> str:
    """Make search results into CSV text (file writing stays with the caller)."""
    import csv
    import io
    satirlar = list(results)
    # Tags in one query: per-row queries (N+1) were slowing down export.
    etiketler = tags_many_map(con, [r.get("file_id") for r in satirlar])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["dosya", "yol", "tur", "sayfa", "yil", "etiketler", "neden"])
    for r in satirlar:
        w.writerow([_csv_hucre(r.get("name", "")), _csv_hucre(r.get("path", "")),
                    _csv_hucre(r.get("ext", "")), _csv_hucre(r.get("page") or ""),
                    _csv_hucre(",".join(r.get("years", []))),
                    _csv_hucre(", ".join(etiketler.get(r.get("file_id"), []))),
                    _csv_hucre(" + ".join(r.get("why", [])))])
    return buf.getvalue()


def file_tags(con, file_id) -> list:
    try:
        return [r[0] for r in con.execute(
            "SELECT tag FROM file_tags WHERE file_id=? ORDER BY tag", (file_id,)).fetchall()]
    except Exception:
        return []


def tags_many_map(con, file_ids) -> dict:
    """Bulk tag read: {file_id: [tag, ...]} in one query.

Paths walking N records like result lists/CSV must not open one query
per row (N+1); returns an empty dict when the table is missing."""
    idler = [fid for fid in dict.fromkeys(file_ids) if fid is not None]
    if not idler:
        return {}
    yer = ",".join("?" * len(idler))
    try:
        satirlar = con.execute(
            f"SELECT file_id, tag FROM file_tags WHERE file_id IN ({yer}) ORDER BY tag",
            idler).fetchall()
    except Exception:
        return {}
    out: dict = {}
    for fid, tag in satirlar:
        out.setdefault(fid, []).append(tag)
    return out


def set_tag(con, file_id, tag: str, auto: int = 0) -> None:
    tag = (tag or "").strip().lower()
    if not tag:
        raise ValueError("etiket gerekli")
    con.execute("INSERT INTO file_tags(file_id, tag, auto) VALUES (?,?,?)"
                " ON CONFLICT(file_id, tag) DO NOTHING", (file_id, tag, auto))
    con.commit()


def remove_tag(con, file_id, tag: str) -> None:
    con.execute("DELETE FROM file_tags WHERE file_id=? AND tag=?", (file_id, (tag or "").strip().lower()))
    con.commit()


def tags_many(con, file_ids, tag: str, *, auto: int = 0, remove: bool = False) -> int:
    """Add/remove tags on several documents: one transaction, all rolled back on error.

A single `commit` runs only after every row is written, so that no
partially applied bulk job is ever left behind; any error rolls back."""
    tag = (tag or "").strip().lower()
    if not tag:
        raise ValueError("etiket gerekli")
    idler = list(file_ids)
    if not idler:
        return 0
    try:
        if remove:
            con.executemany("DELETE FROM file_tags WHERE file_id=? AND tag=?",
                            ((fid, tag) for fid in idler))
        else:
            con.executemany("INSERT INTO file_tags(file_id, tag, auto) VALUES (?,?,?)"
                            " ON CONFLICT(file_id, tag) DO NOTHING",
                            ((fid, tag, auto) for fid in idler))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return len(idler)


def add_rule(con, tag: str, keywords: str, mode: str = "any") -> int:
    tag = (tag or "").strip().lower()
    keywords = (keywords or "").strip()
    if not tag or not keywords or mode not in ("any", "all"):
        raise ValueError("etiket, anahtar kelimeler ve kip(any/all) gerekli")
    cur = con.execute("INSERT INTO tag_rules(tag, keywords, mode) VALUES (?,?,?)",
                      (tag, keywords, mode))
    con.commit()
    return cur.lastrowid


def tag_rules(con) -> list:
    try:
        return [dict(rule_id=r[0], tag=r[1], keywords=r[2], mode=r[3]) for r in
                con.execute("SELECT rule_id, tag, keywords, mode FROM tag_rules ORDER BY tag").fetchall()]
    except Exception:
        return []


def delete_rule(con, rule_id: int) -> None:
    con.execute("DELETE FROM tag_rules WHERE rule_id=?", (rule_id,))
    con.commit()


def get_note(con, file_id: int) -> str:
    try:
        row = con.execute("SELECT note FROM file_notes WHERE file_id=?", (int(file_id),)).fetchone()
        return row[0] if row and row[0] else ""
    except Exception:
        return ""


def set_note(con, file_id: int, note: str) -> None:
    text = (note or "").strip()
    if not text:
        con.execute("DELETE FROM file_notes WHERE file_id=?", (int(file_id),))
    else:
        con.execute(
            "INSERT INTO file_notes(file_id, note, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(file_id) DO UPDATE SET note=excluded.note, updated_at=excluded.updated_at",
            (int(file_id), text, int(time.time())),
        )
    con.commit()
