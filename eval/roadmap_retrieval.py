"""Repeatable real-model retrieval benchmark on synthetic DeepFind documents."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from deepfind import coordinator, engine, migrate, rank, vault


TEXT = (
    "Ankara elektrik faturası. Ocak elektrik tüketimi 450 kWh. Fatura no: AB-000042.",
    "Ankara doğalgaz faturası. Şubat ayında ısınma tüketimi 144 metreküp. Fatura no: AB-000043.",
    "Ahmet Öz vekâletname. Avukat Selin Aydın'a tapuda taşınmaz satış yetkisi verildi.",
    "Ahmet Öz araç onarım faturası. Fren balatası ve motor yağı değiştirildi.",
    "İş sağlığı ve güvenliği denetimi. Fabrikada koruyucu donanım kullanımı incelendi.",
    "Havale dekontu. Banka hesabından tedarikçinin hesabına satın alma ödemesi yapıldı.",
    "2024 maaş bordrosu. Kesintiler, çalışma günü ve personele ödenen net ücret.",
    "2023 maaş bordrosu. Kesintiler, çalışma günü ve personele ödenen net ücret.",
    "Vergi levhası. Mükellefin vergi kimlik bilgileri ve faaliyet kodu kayıtlıdır.",
    "Satın alma siparişi teslim tutanağı. Malzeme deposuna teslim alındı.",
    "Selin Aydın vekâletname. Avukat Mehmet Kaya'ya dava takibi yetkisi verildi.",
    "Teknik servis raporu. Bilgisayarın arızalı ekranı garanti kapsamında değiştirildi.",
)
PDF = (
    ("Tapu kayıtları ve evrak listesi. Ekler ve genel taşınmaz açıklaması.",
     "İşyeri kira sözleşmesi. Aylık kira 40000 TL. Depozito iki aylık kira bedelidir. Sözleşme no: K-00017.",
     "Kiralanan işyerinin anahtar teslim tutanağı ve demirbaş listesi."),
    ("Delta şirketinin genel faaliyetleri, yönetim kurulu ve ticaret sicili kayıtları.",
     "Delta fabrikası yeni tesise taşınıyor. Üretim hattı ve personel yeni fabrikaya aktarılacaktır.",
     "Delta fabrikası bakım takvimi. Taşıma araçlarının arıza ve bakım kayıtları."),
)
CASES = (
    ("elektrik kullanım bedeli", 1, None, {}),
    ("doğalgaz tüketimi ısınma", 2, None, {}),
    ("Ahmet Öz vekalet belgesi", 3, None, {}),
    ("Ahmet Öz araç tamir masrafı", 4, None, {}),
    ("işyerinde çalışan güvenliği denetimi", 5, None, {}),
    ("banka transfer ödeme belgesi", 6, None, {}),
    ("2024 personele yapılan aylık ödeme", 7, None, {"year": "2024"}),
    ("2023 personel ücret belgesi", 8, None, {"year": "2023"}),
    ("mükellef vergi bilgileri", 9, None, {}),
    ("sipariş edilen malzemenin teslim kaydı", 10, None, {}),
    ("Selin Aydın dava takibi vekaletnamesi", 11, None, {}),
    ("dizüstü ekran garanti onarımı", 12, None, {}),
    ("işyeri kira depozito tutarı", 13, 2, {"ext": ".pdf"}),
    ("AB-000042 Ankara elektrik faturası", 1, None, {}),
    ("kira sözleşmesi K-00017", 13, 2, {}),
    ("Delta üretim personelinin yeni fabrikaya geçişi", 14, 2, {}),
    ("liman nakliye sevkiyat zimmet tutanağı", 15, 1, {}),
    ("Delta fabrikası taşıma aracı periyodik bakımı", 14, 3, {}),
    ("elektrik faturası", None, None, {"year": "1900"}),
    ("2024 bordro", None, None, {"ext": ".docx"}),
)


def write_corpus(directory):
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/arial.ttf"
    pdfmetrics.registerFont(TTFont("Roadmap", str(font)))
    for code, content in enumerate(TEXT, 1):
        (directory / f"{code}.txt").write_text(content, encoding="utf-8")
    for code, pages in enumerate(PDF, 13):
        document = canvas.Canvas(str(directory / f"{code}.pdf"))
        for page in pages:
            document.setFont("Roadmap", 11)
            document.drawString(35, 780, page)
            document.showPage()
        document.save()
    image = Image.new("RGB", (1200, 550), "white")
    ImageDraw.Draw(image).multiline_text(
        (50, 65), "LIMAN NAKLIYE SEVKIYAT TUTANAGI\nKonteyner zimmet belgesi\n"
        "Teslim edilen yük depoya aktarıldı.", fill="black",
        font=ImageFont.truetype(str(font), 38), spacing=24,
    )
    image.save(directory / "15.png")
    stable = time.time() - 10
    for path in directory.iterdir():
        os.utime(path, (stable, stable))


def measure(directory, backend):
    with tempfile.TemporaryDirectory(prefix="roadmap-", dir=directory) as folder:
        work = Path(folder)
        source = work / "source"
        source.mkdir()
        write_corpus(source)
        db = str(work / "retrieval.db")
        engine.set_backend(backend)
        started = time.perf_counter()
        session = engine.isit_oturumu()
        startup = time.perf_counter() - started
        if session is None:
            raise RuntimeError(engine.status())
        con = vault.open_vault(db)
        try:
            migrate.ensure_current(con)
            scan = coordinator.run_scan(con, db, str(source))
            coverage = {Path(path).stem: state for path, state in
                        con.execute("SELECT path,index_status FROM files")}
            embedded = {int(Path(path).stem) for (path,) in con.execute(
                "SELECT DISTINCT f.path FROM files f JOIN segments s USING(file_id) "
                "JOIN embeddings e USING(seg_id)")}
            cases = []
            for ordinal, (query, expected, page, filters) in enumerate(CASES, start=1):
                started = time.perf_counter()
                results = rank.search_semantic(con, query, limit=5, **filters)["results"]
                seconds = time.perf_counter() - started
                hits = [(int(Path(result["path"]).stem), result["page"]) for result in results]
                cases.append({
                    "case": ordinal, "split": "holdout" if ordinal >= 16 else "development",
                    "expected": expected, "expected_page": page, "observed": hits,
                    "top1": bool(hits and hits[0][0] == expected),
                    "top5": any(code == expected for code, _ in hits),
                    "correct_page": (expected, page) in hits if page is not None else None,
                    "empty_ok": not hits if expected is None else None,
                    "missing_vectors": expected is not None and expected not in embedded,
                    "seconds": round(seconds, 4),
                })
            positive = [case for case in cases if case["expected"] is not None]
            pages = [case for case in positive if case["expected_page"] is not None]
            negative = [case for case in cases if case["expected"] is None]
            return {
                "corpus": "synthetic documents, real extraction, OCR and embedding",
                "backend": session.backend, "device": session.device, "model": engine.MODEL_VER,
                "startup_seconds": round(startup, 4),
                "warm_query_median_seconds": median(case["seconds"] for case in cases),
                "scan": {"result": scan["result"], "coverage": coverage, "embedded": sorted(embedded)},
                "metrics": {
                    "top1": [sum(case["top1"] for case in positive), len(positive)],
                    "top5": [sum(case["top5"] for case in positive), len(positive)],
                    "correct_page": [sum(case["correct_page"] for case in pages), len(pages)],
                    "expected_empty": [sum(case["empty_ok"] for case in negative), len(negative)],
                },
                "cases": cases,
            }
        finally:
            con.close()
            engine.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", default="cpu", choices=("cpu", "vulkan", "cuda"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    report = measure(output.parent, args.backend)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["metrics"]))


if __name__ == "__main__":
    main()
