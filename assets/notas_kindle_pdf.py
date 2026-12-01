#!/usr/bin/env python3
"""Convert Kindle notebook PDF exports to separate Markdown files.

Python 3 must be installed and .py files must be associated with the console
Python interpreter.

On its first run, this script installs PyMuPDF in a reusable private virtual
environment if it isn't already available (Internet required for installation;
no administrator privileges needed). Subsequent runs work offline.
"""

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import venv

# Delayed import: dependency can be installed on first launch.
fitz = None


def dependency_environment():
    """Choose a per-user cache directory; never install into system Python."""
    if os.name == "nt":
        cache = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        subdir, interpreter = "Scripts", "python.exe"
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        subdir, interpreter = "bin", "python"
    version = f"py{sys.version_info.major}{sys.version_info.minor}-{platform.machine()}"
    env_dir = cache / "kindle-pdf-to-md" / version
    return env_dir, env_dir / subdir / interpreter


def ensure_dependency():
    """Import PyMuPDF, or install it privately and restart this program.

    Returns None if already available, otherwise the child's exit code.
    The child never prompts, so the original double-clicked console owns the
    sole final 'Press Enter' prompt.
    """
    global fitz
    try:
        import pymupdf
        fitz = pymupdf
        return None
    except (ImportError, OSError) as exc:
        missing_reason = str(exc)

    if os.environ.get("KINDLE_PDF_SETUP_CHILD") == "1":
        raise RuntimeError("PyMuPDF could not be imported after setup: " + missing_reason)

    env_dir, env_python = dependency_environment()
    print("PyMuPDF is not available; setting it up for this user.", flush=True)
    print(f"Private environment: {env_dir}", flush=True)
    try:
        if not env_python.is_file():
            env_dir.parent.mkdir(parents=True, exist_ok=True)
            print("Creating private Python environment...", flush=True)
            venv.EnvBuilder(with_pip=True).create(env_dir)
        test = subprocess.run(
            [str(env_python), "-c", "import pymupdf"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if test.returncode != 0:
            print("Installing PyMuPDF (internet required for this first run)...", flush=True)
            subprocess.run(
                [str(env_python), "-m", "pip", "install",
                 "--disable-pip-version-check", "pymupdf"], check=True,
            )
    except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
        raise RuntimeError(
            "Could not set up PyMuPDF. Check your internet connection, "
            "Python's venv/pip support, and permissions. " + str(exc)
        ) from exc

    env = os.environ.copy()
    env["KINDLE_PDF_SETUP_CHILD"] = "1"
    return subprocess.run(
        [str(env_python), str(Path(__file__).resolve()), *sys.argv[1:]],
        env=env, check=False,
    ).returncode


# Labels vary with the Kindle interface language (not necessarily the language
# of the book). Keep these groups separate so all recognized page references
# normalize to "Page" and all positions/locations normalize to "Location".
# Includes abbreviations found in Portuguese, English, Spanish and German.
PAGE_LABEL = (
    r"Páginas?|Págs?\.?|Paginas?|Pags?\.?|Pages?|"
    r"Seiten?|S\."
)
LOCATION_LABEL = (
    r"Posições|Posição|Posicoes|Posicao|Posiciones|Posición|Posiciones|Posicion|"
    r"Positionen|Positions?|Pos\.?|"
    r"Localizações|Localização|Localizacoes|Localizacao|"
    r"Localizaciones|Localización|Localizacion|"
    r"Ubicaciones|Ubicación|Ubicacion|Ubic\.?|Locations?|Loc\.?|"
    r"Stellen?|Orte?|Ort"
)
REFERENCE_LABEL = rf"(?:{PAGE_LABEL}|{LOCATION_LABEL})"

# Highlight labels versus personal notes. The longest or most specific forms
# appear first. For example, a German "Notiz" is not a highlighted quotation.
HIGHLIGHT_KIND = (
    r"Textmarkierung(?:en)?|Hervorhebung(?:en)?|Unterstreichung(?:en)?|"
    r"Markierung(?:en)?|Markierte\s+Stellen?|"
    r"Subrayados?|Resaltados?|Destacados?|Texto\s+resaltado|"
    r"Destaques?|Highlights?"
)
NOTE_KIND = r"Anmerkung(?:en)?|Notiz(?:en)?|Notas?|Notes?"
ANNOTATION_RE = re.compile(
    rf"^\s*(?P<label>{REFERENCE_LABEL})(?![A-Za-zÀ-ÿ])\s*[:#]?\s*"
    r"(?P<number>[^|｜│]+?)\s*[|｜│]\s*"
    rf"(?P<kind>{HIGHLIGHT_KIND}|{NOTE_KIND})\b",
    re.IGNORECASE,
)
HIGHLIGHT_KIND_RE = re.compile(rf"^(?:{HIGHLIGHT_KIND})$", re.IGNORECASE)
SUMMARY_RE = re.compile(
    r"^(?:Anotações|Anotaciones|Notes|Notebook|"
    r"Cuaderno\s+de\s+(?:notas|anotaciones)|"
    r"Notizen|Notizbuch|Anmerkungen)\s*\(\d+\)",
    re.IGNORECASE,
)
# Only use a separately reported HIGHLIGHT count, not the total annotation
# count (which may include user notes). Match singular and plural variants.
HIGHLIGHT_COUNT_RE = re.compile(
    rf"\b(?P<count>\d+)\s+(?:{HIGHLIGHT_KIND})\b", re.IGNORECASE,
)

# Support "13 de octubre de 2026", "4. Okt. 2026", "October 13, 2026",
# numeric formats and the Portuguese / English variants already recognized.
# Weekday and "Added on" prefixes are stripped separately below.
DATE_RE = re.compile(
    r"^(?:"
    r"\d{1,2}\s+de\s+[\wÀ-ÿ.]+\s+de\s+\d{4}"
    r"|[A-Za-zÀ-ÿ.]+\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\.\s*[A-Za-zÀ-ÿ.]+\s+\d{4}"
    r"|\d{1,2}\s+[A-Za-zÀ-ÿ.]+\s+\d{4}"
    r"|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"
    r")$",
    re.IGNORECASE,
)
DATE_PREFIX_RE = re.compile(
    r"^(?:Added\s+on|Created\s+on|Adicionado\s+em|Criado\s+em|"
    r"Añadid[oa]\s+el|Agregad[oa]\s+el|Creado\s+el|"
    r"Hinzugefügt\s+am|Hinzugefuegt\s+am|Erstellt\s+am|"
    r"(?:Montag|Dienstag|Mittwoch|Donnerstag|Freitag|Samstag|Sonntag|"
    r"lunes|martes|miércoles|miercoles|jueves|viernes|sábado|sabado|domingo)\s*,)"
    r"\s*[:\-]?\s*",
    re.IGNORECASE,
)


@dataclass
class Highlight:
    chapter: str
    reference: str
    quote: str


def merge_lines(lines):
    """Flatten PDF line wrapping, keeping genuine end-of-line hyphens intact.

    Kindle occasionally wraps 'colocando-\nos', which must become
    'colocando-os', not 'colocando- os'. Remove soft hyphens (U+00AD) used
    solely to split a word; leave visible hyphens in place.
    """
    output = ""
    for raw in lines:
        line = " ".join(raw.split())
        if not line:
            continue
        if not output:
            output = line
        elif output.endswith("\u00ad") and line[0].isalnum():
            output = output[:-1] + line
        elif re.search(r"\w-$", output) and line[0].isalnum():
            output += line
        else:
            output += " " + line
    return output


def extract_blocks(page):
    """Yield extracted PDF text blocks with location and boldness information."""
    for block in page.get_text("dict", sort=True)["blocks"]:
        if "lines" not in block:  # images, vectors, etc.
            continue
        lines, fonts = [], []
        for line in block["lines"]:
            text = "".join(span["text"] for span in line["spans"]).strip()
            if text:
                lines.append(text)
                fonts.extend(span["font"] for span in line["spans"])
        if lines:
            yield (
                block["bbox"][0], block["bbox"][1],
                merge_lines(lines),
                any("bold" in font.lower() for font in fonts),
            )


def normalized_reference(match):
    """Standardize Kindle page/position labels to 'Page' or 'Location'."""
    label = match.group("label")
    number = " ".join(match.group("number").split())
    kind = "Page" if re.fullmatch(PAGE_LABEL, label, re.IGNORECASE) else "Location"
    return f"{kind} {number}"


def is_date(text):
    """Recognize date metadata without accidentally dropping real quotations."""
    return bool(DATE_RE.fullmatch(DATE_PREFIX_RE.sub("", text.strip())))


def get_expected_highlights(doc):
    """Read Kindle's stated highlight count, when explicitly available."""
    if not len(doc):
        return None
    text = doc[0].get_text(sort=True)
    match = HIGHLIGHT_COUNT_RE.search(text)
    return int(match.group("count")) if match else None


def extract_highlights(pdf_path):
    """Parse chapter names, highlight text, and page/location references.

    Performs two separate completeness checks:
    - Every recognized highlight header must yield one nonempty quotation.
    - If Kindle reports a total in its notebook header, it must agree with the
      number of recognized highlight headers.
    A mismatch raises an error instead of silently writing incomplete output.
    """
    results = []
    current = None
    chapter = "Unknown chapter"
    seen_headers = 0
    empty_headers = []

    with fitz.open(pdf_path) as doc:
        expected = get_expected_highlights(doc)
        # Measure this PDF's annotation header margin; do not hardcode page size.
        header_xs = [
            x for page in doc for x, _, text, _ in extract_blocks(page)
            if ANNOTATION_RE.match(text)
        ]
        if not header_xs:
            raise ValueError(
                "No Kindle highlight headers recognized. The PDF may be scanned "
                "or use an unsupported export format."
            )
        header_xs.sort()
        header_x = header_xs[len(header_xs) // 2]

        def finish_highlight():
            nonlocal current
            if current is not None:
                quote = merge_lines(current["parts"])
                if quote:
                    results.append(Highlight(current["chapter"], current["reference"], quote))
                else:
                    empty_headers.append(current["reference"])
            current = None

        for page in doc:
            for x, y, text, bold in extract_blocks(page):
                # Ignore printed PDF page numbers (not Kindle book references).
                if (text.isdecimal() and
                        y > page.rect.height * 0.90 and
                        x > page.rect.width * 0.65):
                    continue

                annotation = ANNOTATION_RE.match(text)
                if annotation:
                    finish_highlight()
                    if HIGHLIGHT_KIND_RE.fullmatch(annotation.group("kind")):
                        seen_headers += 1
                        current = {
                            "chapter": chapter,
                            "reference": normalized_reference(annotation),
                            "parts": [],
                        }
                    # Notes are not highlighted quotations; skip their contents.
                    continue

                # Chapter headings are bold and start to the left of metadata.
                if (bold and x < header_x - 5
                        and not SUMMARY_RE.match(text) and not is_date(text)):
                    finish_highlight()
                    chapter = text
                    continue

                if current is None:
                    continue
                if is_date(text):
                    finish_highlight()
                    continue
                # Keep the body of a highlight on subsequent PDF pages. The
                # quote may have the same left margin as a metadata header in
                # some Kindle versions, so use a tolerant bound here.
                if x < header_x - 3:
                    finish_highlight()
                    continue
                current["parts"].append(text)

        finish_highlight()

    if empty_headers:
        raise ValueError(
            f"{len(empty_headers)} highlight(s) had no readable text "
            f"(e.g. {', '.join(empty_headers[:3])})."
        )
    if seen_headers != len(results):
        raise ValueError(
            f"Found {seen_headers} highlight headers but extracted "
            f"{len(results)} quotes; conversion aborted to avoid data loss."
        )
    if expected is not None and expected != seen_headers:
        raise ValueError(
            f"Kindle reports {expected} highlights, but only {seen_headers} "
            "headers were recognized; conversion aborted to avoid data loss."
        )
    return results, expected


def escape_markdown(text):
    """Escape markup in both highlights and chapter titles."""
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", text)


def to_markdown(highlights):
    sections = [
        f"> {escape_markdown(h.quote)}\n>\n"
        f"> **{escape_markdown(h.chapter)}** ({h.reference})"
        for h in highlights
    ]
    return "\n\n---\n\n".join(sections) + "\n"


def atomic_write_text(path, content):
    """Do not corrupt or truncate an existing Markdown on write failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n",
            dir=path.parent, prefix=".kindle-convert-", suffix=".tmp",
            delete=False,
        ) as file:
            temp_path = Path(file.name)
            file.write(content)
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=Path(__file__).resolve().parent,
        help="Scan this directory (default: directory containing this script)",
    )
    parser.add_argument(
        "--output-dir", type=Path,
        help="Place converted Markdown files here (default: beside each PDF)",
    )
    parser.add_argument(
        "--recursive", action="store_true", help="Include PDFs in subdirectories",
    )
    parser.add_argument(
        "--pause", action="store_true", help="Always prompt for Enter when finished",
    )
    parser.add_argument(
        "--no-pause", action="store_true", help="Never prompt when finished",
    )
    args = parser.parse_args()

    source_dir = args.directory.expanduser().resolve()
    if not source_dir.is_dir():
        parser.error(f"Not a directory: {source_dir}")

    candidates = source_dir.rglob("*") if args.recursive else source_dir.iterdir()
    pdfs = sorted(
        (p for p in candidates if p.is_file() and p.suffix.lower() == ".pdf"),
        key=lambda p: str(p).casefold(),
    )
    if not pdfs:
        print(f"No PDFs found in {source_dir}")
        return 0

    restarted_status = ensure_dependency()
    if restarted_status is not None:
        return restarted_status

    successes, failures, warnings = [], [], []
    for pdf in pdfs:
        if args.output_dir:
            rel = pdf.relative_to(source_dir).with_suffix(".md")
            target = args.output_dir.expanduser().resolve() / rel
        else:
            target = pdf.with_suffix(".md")
        try:
            quotes, declared = extract_highlights(pdf)
            if not quotes:
                raise ValueError("No highlights found")
            atomic_write_text(target, to_markdown(quotes))
            successes.append((pdf, target, len(quotes), declared))
            if any(h.chapter == "Unknown chapter" for h in quotes):
                warnings.append(f"{pdf.name}: some chapter headings were unavailable")
        except Exception as exc:
            failures.append((pdf, str(exc)))

    print("\nConversions:")
    for pdf, target, count, declared in successes:
        verification = "count verified" if declared is not None else "count unavailable"
        print(f"  OK     {pdf.name} -> {target.name} ({count} quotes; {verification})")
    for pdf, reason in failures:
        print(f"  FAILED {pdf.name}: {reason}")
    for warning in warnings:
        print(f"  WARNING {warning}")
    print(
        f"\nTotal: {len(successes)} converted, {len(failures)} failed, "
        f"{sum(count for _, _, count, _ in successes)} quotes."
    )
    return 1 if failures else 0


def should_pause():
    if "--no-pause" in sys.argv:
        return False
    if os.environ.get("KINDLE_PDF_SETUP_CHILD") == "1":
        return False
    if "--pause" in sys.argv:
        return True
    return os.name == "nt" and sys.stdin.isatty()


if __name__ == "__main__":
    pause = should_pause()
    try:
        code = main()
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        code = 130
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        code = 1
    finally:
        if pause:
            try:
                input("\nPress Enter to close this window...")
            except (EOFError, KeyboardInterrupt):
                pass
    sys.exit(code)
