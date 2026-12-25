#!/usr/bin/env python3
"""
Descarga toda la obra de Gustavo Adolfo Bécquer en texto plano desde
Wikisource en español (es.wikisource.org) usando la API oficial de MediaWiki
y genera un corpus limpio en UTF-8 listo para entrenar becquerlm.

Uso:
    py -3 scripts/fetch_becquer.py
    py -3 scripts/fetch_becquer.py --output data/becquer.txt --save-individual
"""

from __future__ import annotations

import argparse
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
AUTHOR_PAGE = "Autor:Gustavo Adolfo Bécquer"
AUTHOR_CATEGORIES = [
    "Categoría:Gustavo Adolfo Bécquer",
    "Categoría:Obras de Gustavo Adolfo Bécquer",
]
USER_AGENT = "BecquerLMCorpusFetcher/1.0 (https://github.com/nairec/becquerlm; educational LLM project)"

# Clases CSS de Wikisource que contienen navegación, licencias, notas o metadatos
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
    """Convierte HTML de Wikisource a texto plano limpio preservando versos y párrafos."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0
        self.skip_tag_stack: list[str] = []

    def _should_skip(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in SKIP_TAGS:
            return True
        attr_dict = dict(attrs)
        classes = (attr_dict.get("class") or "").lower().split()
        if any(cls in SKIP_CLASSES for cls in classes):
            return True
        elem_id = (attr_dict.get("id") or "").lower()
        if elem_id in {"toc", "catlinks", "siteSub", "contentSub", "jump-to-nav"}:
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
        tag = tag.lower()
        if self.skip_depth > 0:
            self.skip_depth -= 1
            return

        if tag in BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth > 0:
            return
        self.parts.append(data)

    def get_text(self) -> str:
        raw = "".join(self.parts)
        return clean_text(raw)


def clean_text(text: str) -> str:
    """Normaliza espacios, saltos de línea y caracteres Unicode para entrenamiento."""
    text = html.unescape(text)
    text = unicodedata.normalize("NFC", text)
    # Reemplazar espacios duros y caracteres invisibles
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[\u200b\u200c\u200d\ufeff\u00ad]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Quitar espacios al inicio/fin de cada línea y colapsar espacios repetidos
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    text = "\n".join(lines)

    # Colapsar 3 o más saltos de línea a un único separador de párrafo (\n\n)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def api_get(params: dict[str, str], retries: int = 3) -> dict:
    """Ejecuta una consulta GET a la API de MediaWiki con reintentos."""
    query_params = {"format": "json", "formatversion": "2", **params}
    url = f"{API_URL}?{urllib.parse.urlencode(query_params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})

    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if attempt == retries:
                raise RuntimeError(f"Error consultando {url}: {exc}") from exc
            time.sleep(1.5 * attempt)
    return {}


def get_links_from_page(title: str) -> list[str]:
    """Obtiene todos los enlaces en el espacio de nombres principal (ns=0) de una página."""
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

        cont = data.get("continue", {})
        plcontinue = cont.get("plcontinue")
        if not plcontinue:
            break

    return titles


def get_category_members(category: str) -> list[str]:
    """Obtiene las páginas (ns=0) pertenecientes a una categoría."""
    titles: list[str] = []
    cmcontinue: str | None = None

    while True:
        params = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": category,
            "cmnamespace": "0",
            "cmlimit": "max",
        }
        if cmcontinue:
            params["cmcontinue"] = cmcontinue

        data = api_get(params)
        for member in data.get("query", {}).get("categorymembers", []):
            if member.get("ns") == 0 and member.get("title"):
                titles.append(member["title"])

        cont = data.get("continue", {})
        cmcontinue = cont.get("cmcontinue")
        if not cmcontinue:
            break

    return titles


def get_subpages(prefix: str) -> list[str]:
    """Obtiene todas las subpáginas (ns=0) que comienzan por '<prefix>/'."""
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

        cont = data.get("continue", {})
        apcontinue = cont.get("apcontinue")
        if not apcontinue:
            break

    return titles


def discover_works(delay: float) -> list[str]:
    """Descubre todas las obras y subpáginas de Bécquer en Wikisource."""
    print(f"Buscando obras desde '{AUTHOR_PAGE}'...")
    seeds: set[str] = set(get_links_from_page(AUTHOR_PAGE))
    time.sleep(delay)

    for cat in AUTHOR_CATEGORIES:
        members = get_category_members(cat)
        if members:
            print(f"  + {len(members)} páginas encontradas en {cat}")
            seeds.update(members)
        time.sleep(delay)

    # Expandir subpáginas de cada obra raíz (ej. Rimas/..., Cartas desde mi celda/...)
    all_titles: set[str] = set(seeds)
    root_titles = sorted({t.split("/")[0] for t in seeds})
    print(f"Buscando subpáginas para {len(root_titles)} títulos raíz...")

    for root in root_titles:
        subpages = get_subpages(root)
        if subpages:
            all_titles.update(subpages)
            # Si una obra tiene subpáginas, su página raíz suele ser solo un índice
            if len(subpages) >= 2 and root in all_titles:
                all_titles.discard(root)
        time.sleep(delay * 0.5)

    return sorted(all_titles)


def fetch_page_text(title: str) -> tuple[int | None, str, str]:
    """Descarga y extrae el texto plano de una página de Wikisource."""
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
    canonical_title = parsed.get("title", title)
    raw_html = parsed.get("text", "")

    parser = WikisourceHTMLToText()
    parser.feed(raw_html)
    parser.close()
    text = parser.get_text()
    return pageid, canonical_title, text


def safe_filename(title: str) -> str:
    """Convierte un título de Wikisource en un nombre de archivo válido en Windows."""
    name = re.sub(r'[<>:"/\\|?*]', "_", title)
    name = re.sub(r"\s+", " ", name).strip().strip(".")
    return name[:120] or "obra"


def main() -> int:
    argp = argparse.ArgumentParser(
        description="Descarga toda la obra de Gustavo Adolfo Bécquer en texto plano desde Wikisource."
    )
    argp.add_argument(
        "--output",
        type=Path,
        default=Path("data/becquer.txt"),
        help="Archivo de salida con todo el corpus unido (por defecto: data/becquer.txt)",
    )
    argp.add_argument(
        "--save-individual",
        action="store_true",
        help="Guarda además cada obra en un archivo individual dentro de data/becquer_obras/",
    )
    argp.add_argument(
        "--delay",
        type=float,
        default=0.2,
        help="Pausa en segundos entre peticiones a la API (por defecto: 0.2)",
    )
    argp.add_argument(
        "--min-chars",
        type=int,
        default=120,
        help="Longitud mínima en caracteres para incluir una página (para Rimas se permiten >= 40)",
    )
    args = argp.parse_args()

    titles = discover_works(args.delay)
    print(f"Total de páginas candidatas: {len(titles)}\n")

    seen_pageids: set[int] = set()
    works: list[tuple[str, str]] = []

    for idx, title in enumerate(titles, start=1):
        try:
            pageid, canonical_title, text = fetch_page_text(title)
        except Exception as exc:
            print(f"[{idx}/{len(titles)}] ERROR en '{title}': {exc}", file=sys.stderr)
            continue

        if pageid is None or pageid in seen_pageids:
            continue
        seen_pageids.add(pageid)

        min_len = 40 if "rima" in canonical_title.lower() else args.min_chars
        if len(text) < min_len:
            continue

        works.append((canonical_title, text))
        print(f"[{idx}/{len(titles)}] OK: {canonical_title} ({len(text):,} chars)")
        time.sleep(args.delay)

    if not works:
        print("No se pudo descargar ninguna obra.", file=sys.stderr)
        return 1

    # Guardar obras individuales si se pidió
    if args.save_individual:
        indiv_dir = args.output.parent / "becquer_obras"
        indiv_dir.mkdir(parents=True, exist_ok=True)
        for title, text in works:
            out_file = indiv_dir / f"{safe_filename(title)}.txt"
            out_file.write_text(text + "\n", encoding="utf-8", newline="\n")

    # Unir todo el corpus con separador de párrafo (\n\n), compatible con corpus_split_paragraphs()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    sections = [f"{title}\n\n{text}" for title, text in works]
    full_corpus = "\n\n".join(sections) + "\n"
    args.output.write_text(full_corpus, encoding="utf-8", newline="\n")

    size_bytes = os.path.getsize(args.output)
    print("\n=== Resumen ===")
    print(f"Obras incluidas : {len(works)}")
    print(f"Archivo generado: {args.output}")
    print(f"Tamaño total    : {size_bytes:,} bytes ({size_bytes / 1024:.1f} KB)")
    print(f"Caracteres      : {len(full_corpus):,}")
    print(f"Líneas          : {full_corpus.count(chr(10)):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
