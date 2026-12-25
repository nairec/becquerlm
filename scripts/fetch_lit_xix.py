#!/usr/bin/env python3
"""
Descarga literatura clásica en español (siglo XIX y principios del XX) con alta
diversidad de autores y géneros desde Wikisource en español (es.wikisource.org),
aplicando un tope por autor para evitar que uno solo domine el corpus y excluyendo
a Gustavo Adolfo Bécquer para evitar fuga de datos con data/becquer.txt.

Uso:
    py -3 -I scripts/fetch_lit_xix.py --output data/literatura_variada.txt --target-mb 28 --max-per-author-mb 2.5 --skip-galdos
"""

from __future__ import annotations

import argparse
import concurrent.futures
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
USER_AGENT = "BecquerLMPretrainFetcher/1.1 (https://github.com/nairec/becquerlm; educational LLM project)"

# Autores diversos en español (Romanticismo, cuentos, poesía, Realismo, Naturalismo, Modernismo y 98)
AUTHORS_DIVERSE = [
    # Romanticismo, poesía, leyendas y teatro (muy afines a Bécquer)
    "Autor:José Zorrilla",
    "Autor:José de Espronceda",
    "Autor:Rosalía de Castro",
    "Autor:Mariano José de Larra",
    "Autor:Ángel de Saavedra",
    "Autor:Carolina Coronado",
    "Autor:Gertrudis Gómez de Avellaneda",
    "Autor:Ramón de Campoamor",
    "Autor:Gaspar Núñez de Arce",
    "Autor:Juan Eugenio Hartzenbusch",
    "Autor:Manuel Tamayo y Baus",
    "Autor:José Echegaray",
    # Realismo, Naturalismo y cuentos del XIX
    "Autor:Emilia Pardo Bazán",
    "Autor:Leopoldo Alas",
    "Autor:Juan Valera",
    "Autor:José María de Pereda",
    "Autor:Pedro Antonio de Alarcón",
    "Autor:Vicente Blasco Ibáñez",
    "Autor:Armando Palacio Valdés",
    "Autor:Fernán Caballero",
    "Autor:Ramón de Mesonero Romanos",
    "Autor:Luis Coloma",
    # Modernismo, Generación del 98 y relatos fantásticos/líricos
    "Autor:Rubén Darío",
    "Autor:Ramón del Valle-Inclán",
    "Autor:Miguel de Unamuno",
    "Autor:Pío Baroja",
    "Autor:Antonio Machado",
    "Autor:Juan Ramón Jiménez",
    "Autor:Horacio Quiroga",
    "Autor:Leopoldo Lugones",
    "Autor:Amado Nervo",
    "Autor:José Martí",
    "Autor:Ricardo Palma",
    "Autor:Jorge Isaacs",
    "Autor:Manuel Gutiérrez Nájera",
    "Autor:José Asunción Silva",
    "Autor:Benito Pérez Galdós",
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
        time.sleep(0.12)
    return sorted(all_pages)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Descarga corpus variado de literatura en español desde Wikisource."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/literatura_variada.txt"),
        help="Archivo de salida (por defecto: data/literatura_variada.txt)",
    )
    parser.add_argument(
        "--target-mb",
        type=float,
        default=28.0,
        help="Tamaño objetivo en megabytes (por defecto: 28.0)",
    )
    parser.add_argument(
        "--max-per-author-mb",
        type=float,
        default=2.5,
        help="Máximo de MB por autor para garantizar diversidad (por defecto: 2.5)",
    )
    parser.add_argument(
        "--skip-galdos",
        action="store_true",
        help="Omite a Benito Pérez Galdós (si ya está incluido en literatura_xix.txt)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Peticiones concurrentes a Wikisource (por defecto: 2)",
    )
    parser.add_argument(
        "--append",
        action="store_true",
        help="Añade al archivo de salida existente contando su tamaño actual",
    )
    parser.add_argument(
        "--start-author",
        default="",
        help="Empieza desde el primer autor cuyo nombre contenga esta subcadena",
    )
    args = parser.parse_args()

    target_bytes = int(args.target_mb * 1024 * 1024)
    author_cap_bytes = int(args.max_per_author_mb * 1024 * 1024)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    authors = [
        a for a in AUTHORS_DIVERSE
        if not (args.skip_galdos and "galdós" in a.lower())
    ]
    if args.start_author:
        needle = args.start_author.lower()
        for idx, a in enumerate(authors):
            if needle in a.lower():
                authors = authors[idx:]
                break

    total_bytes = os.path.getsize(args.output) if (args.append and args.output.exists()) else 0
    pages_written = 0
    seen_pageids: set[int] = set()
    seen_titles: set[str] = set()

    print(
        f"Descargando hasta ~{args.target_mb:.1f} MB "
        f"(actual: {total_bytes / (1024 * 1024):.2f} MB, máx {args.max_per_author_mb:.1f} MB/autor, {len(authors)} autores)...",
        flush=True,
    )
    mode = "a" if args.append else "w"
    with args.output.open(mode, encoding="utf-8", newline="\n") as out:
        for author in authors:
            if total_bytes >= target_bytes:
                break

            author_pages = [t for t in expand_author_pages(author) if t not in seen_titles]
            if not author_pages:
                continue
            seen_titles.update(author_pages)

            author_bytes = 0
            author_count = 0
            batch_size = 30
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
                    if len(text) < 250:
                        continue
                    section = f"{canonical}\n\n{text}\n\n"
                    nbytes = len(section.encode("utf-8"))
                    out.write(section)
                    total_bytes += nbytes
                    author_bytes += nbytes
                    author_count += 1
                    pages_written += 1

            print(
                f"  [{author}] +{author_bytes / 1024:7.1f} KB ({author_count:3d} textos) | "
                f"Total: {total_bytes / (1024 * 1024):5.2f} MB",
                flush=True,
            )

    if pages_written == 0:
        print("No se pudo descargar ningún texto.", file=sys.stderr)
        return 1

    final_size = os.path.getsize(args.output)
    print("\n=== Resumen ===")
    print(f"Textos incluidos : {pages_written}")
    print(f"Archivo generado : {args.output}")
    print(f"Tamaño total     : {final_size:,} bytes ({final_size / (1024 * 1024):.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
