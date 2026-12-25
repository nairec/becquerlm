#!/usr/bin/env python3
"""
Descarga ~50 MB extra de literatura EXCLUSIVAMENTE ESPAÑOLA (sin autores
hispanoamericanos ni Gustavo Adolfo Bécquer) desde Wikisource en español,
deduplicando contra un corpus existente para evitar textos repetidos.

Uso:
    py -3 -I scripts/fetch_lit_es_extra.py --existing data/literatura_xix.txt --output data/literatura_es_extra.txt --target-mb 50
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

API_URL = "https://es.wikisource.org/w/api.php"
USER_AGENT = "BecquerLMSpanishCorpusFetcher/1.0 (https://github.com/nairec/becquerlm; educational LLM project)"

# Autores EXCLUSIVAMENTE de España (siglo XIX, Generación del 98, XVIII y Siglo de Oro)
SPANISH_ONLY_AUTHORS = [
    # Siglo XIX y principios del XX (España)
    "Autor:Emilia Pardo Bazán",
    "Autor:Vicente Blasco Ibáñez",
    "Autor:José María de Pereda",
    "Autor:Juan Valera",
    "Autor:Leopoldo Alas",
    "Autor:Pedro Antonio de Alarcón",
    "Autor:Armando Palacio Valdés",
    "Autor:Fernán Caballero",
    "Autor:Marcelino Menéndez Pelayo",
    "Autor:Pío Baroja",
    "Autor:Miguel de Unamuno",
    "Autor:Ramón del Valle-Inclán",
    "Autor:Azorín",
    "Autor:José Martínez Ruiz",
    "Autor:Jacinto Benavente",
    "Autor:Gabriel Miró",
    "Autor:Concha Espina",
    "Autor:Felipe Trigo",
    "Autor:Alejandro Pérez Lugín",
    "Autor:Wenceslao Fernández Flórez",
    "Autor:Carlos Arniches",
    "Autor:Serafín y Joaquín Álvarez Quintero",
    "Autor:Ángel Ganivet",
    "Autor:Enrique Gil y Carrasco",
    "Autor:Mariano José de Larra",
    "Autor:José Zorrilla",
    "Autor:José de Espronceda",
    "Autor:Rosalía de Castro",
    "Autor:Ángel de Saavedra",
    "Autor:Ramón de Mesonero Romanos",
    "Autor:Serafín Estébanez Calderón",
    "Autor:Ramón de Campoamor",
    "Autor:Gaspar Núñez de Arce",
    "Autor:Juan Eugenio Hartzenbusch",
    "Autor:Manuel Tamayo y Baus",
    "Autor:José Echegaray",
    "Autor:Luis Coloma",
    "Autor:Carolina Coronado",
    "Autor:Antonio García Gutiérrez",
    "Autor:Manuel Bretón de los Herreros",
    "Autor:Benito Pérez Galdós",
    # Siglo XVIII y Siglo de Oro (España) por si hace falta completar los 50 MB
    "Autor:Leandro Fernández de Moratín",
    "Autor:Gaspar Melchor de Jovellanos",
    "Autor:José Cadalso",
    "Autor:Benito Jerónimo Feijoo",
    "Autor:Miguel de Cervantes",
    "Autor:Francisco de Quevedo",
    "Autor:Lope de Vega",
    "Autor:Pedro Calderón de la Barca",
    "Autor:Tirso de Molina",
    "Autor:Mateo Alemán",
    "Autor:Baltasar Gracián",
]

SKIP_CLASSES = {
    "ws-noexport",
    "ws-header",
    "ws-footer",
    "headertemplate",
    "footertemplate",
    "noprint",
    "mw-editsection",
    "toc",
    "printfooter",
    "catlinks",
    "licensecontainer",
    "references",
    "reflist",
    "reference",
    "navbox",
    "metadata",
    "ambox",
    "mbox-text",
    "pagenum",
    "page-number",
    "prp-page-qualityheader",
    "sisterproject",
    "interwiki",
    "magnify",
    "thumbcaption",
    "gallery",
}

SKIP_TAGS = {"script", "style", "table", "sup", "noscript", "figure", "figcaption"}
BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "dd", "dt"}


class WikisourceHTMLToText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0

    def _should_skip(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in SKIP_TAGS:
            return True
        attr_dict = dict(attrs)
        classes = (attr_dict.get("class") or "").lower().split()
        if any(cls in SKIP_CLASSES for cls in classes):
            return True
        elem_id = (attr_dict.get("id") or "").lower()
        if elem_id in {"toc", "catlinks", "sitesub", "contentsub", "jump-to-nav"}:
            return True
        role = (attr_dict.get("role") or "").lower()
        if role in {"navigation", "note"}:
            return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.skip_depth > 0:
            self.skip_depth += 1
            return
        if self._should_skip(tag, attrs):
            self.skip_depth = 1
            return
        if tag == "br":
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if tag.lower() in BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth == 0:
            self.parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self.parts))
        text = unicodedata.normalize("NFC", raw)
        text = text.replace("\u00a0", " ")
        text = re.sub(r"[\u200b\u200c\u200d\ufeff\u00ad]", "", text)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def api_get(params: dict[str, str], retries: int = 5) -> dict:
    query_params = {"format": "json", "formatversion": "2", **params}
    url = f"{API_URL}?{urllib.parse.urlencode(query_params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < retries:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait = float(retry_after) if (retry_after and retry_after.isdigit()) else min(30.0, 2.5 * attempt)
                time.sleep(wait)
                continue
            if attempt == retries:
                raise RuntimeError(f"Error consultando {url}: {exc}") from exc
            time.sleep(1.5 * attempt)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if attempt == retries:
                raise RuntimeError(f"Error consultando {url}: {exc}") from exc
            time.sleep(1.5 * attempt)
    return {}


def get_links_from_page(title: str) -> list[str]:
    titles: list[str] = []
    plcontinue: str | None = None
    while True:
        params = {
            "action": "query",
            "titles": title,
            "prop": "links",
            "plnamespace": "0",
            "pllimit": "max",
            "redirects": "1",
        }
        if plcontinue:
            params["plcontinue"] = plcontinue
        data = api_get(params)
        for page in data.get("query", {}).get("pages", []):
            for link in page.get("links", []):
                if link.get("ns") == 0 and link.get("title"):
                    titles.append(link["title"])
        plcontinue = data.get("continue", {}).get("plcontinue")
        if not plcontinue:
            break
    return titles


def get_subpages(prefix: str) -> list[str]:
    titles: list[str] = []
    apcontinue: str | None = None
    full_prefix = f"{prefix}/"
    while True:
        params = {
            "action": "query",
            "list": "allpages",
            "apprefix": full_prefix,
            "apnamespace": "0",
            "aplimit": "max",
        }
        if apcontinue:
            params["apcontinue"] = apcontinue
        data = api_get(params)
        for page in data.get("query", {}).get("allpages", []):
            if page.get("title"):
                titles.append(page["title"])
        apcontinue = data.get("continue", {}).get("apcontinue")
        if not apcontinue:
            break
    return titles


def fetch_page_text(title: str) -> tuple[int | None, str, str]:
    data = api_get(
        {
            "action": "parse",
            "page": title,
            "prop": "text",
            "redirects": "1",
            "disablelimitreport": "1",
            "disableeditsection": "1",
        }
    )
    if "error" in data:
        return None, title, ""
    parsed = data.get("parse", {})
    pageid = parsed.get("pageid")
    canonical = parsed.get("title", title)
    raw_html = parsed.get("text", "")
    parser = WikisourceHTMLToText()
    parser.feed(raw_html)
    parser.close()
    return pageid, canonical, parser.get_text()


def _safe_fetch(title: str) -> tuple[int | None, str, str]:
    try:
        return fetch_page_text(title)
    except Exception:
        return None, title, ""


def fingerprint(text: str) -> str:
    norm = re.sub(r"\s+", " ", text[:240]).strip().lower()
    return hashlib.blake2b(norm.encode("utf-8"), digest_size=12).hexdigest()


def load_existing_fingerprints(path: Path) -> set[str]:
    fps: set[str] = set()
    if not path.exists():
        return fps
    print(f"Indexando textos existentes en {path} para evitar duplicados...", flush=True)
    text = path.read_text(encoding="utf-8", errors="ignore")
    for para in text.split("\n\n"):
        p = para.strip()
        if len(p) >= 120:
            fps.add(fingerprint(p))
    print(f"  -> {len(fps):,} huellas cargadas.", flush=True)
    return fps


def expand_author_pages(author_page: str) -> list[str]:
    try:
        seeds = get_links_from_page(author_page)
    except Exception as exc:
        print(f"  Aviso en {author_page}: {exc}", file=sys.stderr)
        return []

    filtered: list[str] = []
    roots: set[str] = set()
    for t in seeds:
        low = t.lower()
        if "bécquer" in low or "becquer" in low or "quijote" in low:
            continue
        filtered.append(t)
        roots.add(t.split("/")[0])

    all_pages: set[str] = set(filtered)
    for root in sorted(roots):
        try:
            subs = get_subpages(root)
        except Exception:
            continue
        if subs:
            all_pages.update(subs)
            if len(subs) >= 2:
                all_pages.discard(root)
        time.sleep(0.10)
    return sorted(all_pages)


def is_duplicate(text: str, existing_fps: set[str]) -> bool:
    for para in text.split("\n\n"):
        p = para.strip()
        if len(p) >= 120:
            if fingerprint(p) in existing_fps:
                return True
            return False
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Descarga ~50 MB extra de literatura exclusivamente española desde Wikisource."
    )
    parser.add_argument("--existing", type=Path, default=Path("data/literatura_xix.txt"))
    parser.add_argument("--output", type=Path, default=Path("data/literatura_es_extra.txt"))
    parser.add_argument("--target-mb", type=float, default=50.0)
    parser.add_argument("--max-per-author-mb", type=float, default=6.0)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    existing_fps = load_existing_fingerprints(args.existing)
    target_bytes = int(args.target_mb * 1024 * 1024)
    author_cap_bytes = int(args.max_per_author_mb * 1024 * 1024)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    pages_written = 0
    skipped_dups = 0
    seen_pageids: set[int] = set()
    seen_titles: set[str] = set()

    print(
        f"Descargando hasta ~{args.target_mb:.1f} MB extra de autores españoles "
        f"(máx {args.max_per_author_mb:.1f} MB nuevos/autor, {len(SPANISH_ONLY_AUTHORS)} autores)...",
        flush=True,
    )
    with args.output.open("w", encoding="utf-8", newline="\n") as out:
        for author in SPANISH_ONLY_AUTHORS:
            if total_bytes >= target_bytes:
                break

            author_pages = [t for t in expand_author_pages(author) if t not in seen_titles]
            if not author_pages:
                continue
            seen_titles.update(author_pages)

            author_bytes = 0
            author_count = 0
            batch_size = 24
            for i in range(0, len(author_pages), batch_size):
                if total_bytes >= target_bytes or author_bytes >= author_cap_bytes:
                    break
                batch = author_pages[i : i + batch_size]
                with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
                    results = list(pool.map(_safe_fetch, batch))

                for pageid, canonical, text in results:
                    if total_bytes >= target_bytes or author_bytes >= author_cap_bytes:
                        break
                    if pageid is None or pageid in seen_pageids:
                        continue
                    seen_pageids.add(pageid)
                    if len(text) < 300:
                        continue
                    if is_duplicate(text, existing_fps):
                        skipped_dups += 1
                        continue
                    # Registrar huella para evitar duplicados internos
                    for para in text.split("\n\n"):
                        p = para.strip()
                        if len(p) >= 120:
                            existing_fps.add(fingerprint(p))
                            break
                    section = f"{canonical}\n\n{text}\n\n"
                    nbytes = len(section.encode("utf-8"))
                    out.write(section)
                    total_bytes += nbytes
                    author_bytes += nbytes
                    author_count += 1
                    pages_written += 1

            print(
                f"  [{author}] +{author_bytes / 1024:7.1f} KB ({author_count:3d} nuevos) | "
                f"Total extra: {total_bytes / (1024 * 1024):5.2f} MB (dups omitidos: {skipped_dups})",
                flush=True,
            )

    if pages_written == 0:
        print("No se pudo descargar ningún texto nuevo.", file=sys.stderr)
        return 1

    final_size = os.path.getsize(args.output)
    print("\n=== Resumen ===")
    print(f"Textos nuevos    : {pages_written} (duplicados omitidos: {skipped_dups})")
    print(f"Archivo generado : {args.output}")
    print(f"Tamaño total     : {final_size:,} bytes ({final_size / (1024 * 1024):.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
