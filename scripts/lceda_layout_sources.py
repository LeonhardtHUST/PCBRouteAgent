"""Rebuild the eight legacy references. For updates use scripts.lceda_layout_catalog."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "runs/lceda/books"
# Bind PDF page references to the verified editions. No filenames or source paths in the index.
BOOKS = {
    "scope": (523, "b3b2763c0065d95acd5075630294ad546b6669233e8faa01c1034efb49b219b4"),
    "tl": (604, "5edaeb9e5631dbcf5bf73fbde16f62c7ccf561269b20abd54bdacaaefccb7b68"),
    "si": (521, "8552726900704857a760e98e894d7e03b35306e56941fbdbf14e2783fbdcf6e5"),
    "pdn1": (48, "68de1a0de03081af57da0d1935d4abf2e2770d24f7eabb8f0e90d38ad77d7a0f"),
    "pdn2": (161, "8f6ee0599baba9873f1f00a3ca1ee45583cc6cde09957e6113f26cec75aa19bb"),
    "pdn3": (226, "c98c35a7307d7060b48c8e72d7abdf1e056d271d4d1b715694d03867287cdbe5"),
    "pdn5": (190, "ab085228b4b23d6111898e0da67679ccffe7f22fc2d7025b2f7cef688abb3323"),
    "pdn6": (293, "879a0cc39ddbf7d714ba893b5e7e9931180b5ef80431ac1955c5c71343aa0d1b"),
}
# Textless pages checked visually in the editions above.
BLANKS = {"scope": {3, 13, 61, 135, 215, 257, 393, 473}, "tl": {501}}


def source_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identify(directory: Path) -> dict[str, Path]:
    found = {}
    for pdf in directory.glob("*.pdf"):
        digest = source_digest(pdf)
        for book, (_, expected) in BOOKS.items():
            if digest == expected:
                found[book] = pdf
    if missing := BOOKS.keys() - found.keys():
        raise ValueError(f"missing or changed editions: {sorted(missing)}")
    return found


def pdf_pages(pdf: Path, count: int) -> list[str]:
    raw = subprocess.check_output(["pdftotext", "-layout", pdf, "-"], encoding="utf-8", stderr=subprocess.DEVNULL, timeout=600)
    pages = raw.split("\f")
    if pages.pop() or len(pages) != count:
        raise ValueError("unexpected page count")
    return pages


def text_pages(book: str, pdf: Path) -> list[str]:
    return pdf_pages(pdf, BOOKS[book][0])


def start_ocr(tessdata: Path) -> None:
    import tesserocr

    global reader
    reader = tesserocr.PyTessBaseAPI(path=str(tessdata), lang="eng")


def recognize(job: tuple[Path, int]) -> tuple[str, int]:
    from PIL import Image

    pdf, page = job
    data = subprocess.check_output(["pdftoppm", "-gray", "-f", str(page), "-singlefile", "-r", "96", pdf])
    image = Image.open(io.BytesIO(data))
    # The chapter files contain ~500 px wide scans centered on Letter paper.
    bounds = image.point(lambda x: 255 if x < 180 else 0).getbbox()
    if not bounds:
        return "", 0
    left, top, right, bottom = bounds
    image = image.crop((left - 12, top - 12, right + 12, bottom + 12))
    reader.SetImage(image.resize((2 * image.width, 2 * image.height)))
    return reader.GetUTF8Text(), reader.MeanTextConf()


def index_book(book: str, pdf: Path, pool: ProcessPoolExecutor) -> list[dict]:
    pages = text_pages(book, pdf)
    target = OUTPUT / book
    target.mkdir(parents=True, exist_ok=True)
    scans = pool.map(recognize, ((pdf, i) for i in range(1, len(pages) + 1))) if book.startswith("pdn") else None
    records = []
    for i, text in enumerate(pages, 1):
        record = {"page": i, "method": "text"}
        if scans is not None:
            text, confidence = next(scans)
            record.update(method="ocr", confidence=confidence)
            if book == "pdn6" and i == 134:
                record["method"] = "figure"  # Figure 6.18, caption on the next page
        elif i == 1:
            record["method"] = "cover"
        elif i in BLANKS.get(book, set()):
            record["method"] = "blank"
        text = text.strip()
        if not text and record["method"] in ("text", "ocr"):
            record["method"] = "review"
        record["chars"] = len(text)
        (target / f"{i:04}.txt").write_text(text, encoding="utf-8")
        records.append(record)
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="local PDF directory")
    parser.add_argument("--tessdata", required=True, type=Path, help="local directory containing eng.traineddata")
    args = parser.parse_args()
    if not (args.tessdata / "eng.traineddata").is_file():
        parser.error("missing eng.traineddata")
    files = identify(args.directory)
    os.environ["OMP_THREAD_LIMIT"] = "1"
    index = {}
    review = []
    with ProcessPoolExecutor(2, initializer=start_ocr, initargs=(args.tessdata,)) as pool:
        for book, (_, digest) in BOOKS.items():
            pages = index_book(book, files[book], pool)
            index[book] = {"sha256": digest, "pages": pages}
            review.extend((book, p["page"]) for p in pages if p["method"] == "review")
            print(f"{book}: {len(pages)} pages", flush=True)
    (OUTPUT / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
    if review:
        print(f"empty results for visual review: {review}")
    return int(bool(review))


if __name__ == "__main__":
    raise SystemExit(main())
