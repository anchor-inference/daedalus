"""List every picture the documentation shows and say whether the file is there.

A screen that was renamed or retired leaves its picture's reference behind, and GitHub renders a
missing image as a broken icon with no other sign. This reads the READMEs and every Markdown file
under docs/ and desktop/, resolves each Markdown image and each <img src> against the file that
names it, and exits 1 when one does not exist. Remote addresses and template placeholders are
skipped: they are not files of this tree.

    python scripts/check_doc_images.py          # the misses only
    python scripts/check_doc_images.py --all    # every reference with its state
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_IMAGE = re.compile(r"<img\b[^>]*?\bsrc=[\"']([^\"']+)[\"']", re.IGNORECASE)
PICTURE = re.compile(r"\.(png|jpe?g|gif|svg|webp)$", re.IGNORECASE)


def documents() -> list[Path]:
    found = [ROOT / "README.md", ROOT / "README.ru.md"]
    for folder in ("docs", "desktop"):
        found += sorted((ROOT / folder).rglob("*.md"))
    return [path for path in found if path.is_file() and "node_modules" not in path.parts]


def references(document: Path) -> list[tuple[int, str]]:
    found = []
    for number, line in enumerate(document.read_text(encoding="utf-8").splitlines(), start=1):
        for pattern in (MARKDOWN_IMAGE, HTML_IMAGE):
            for target in pattern.findall(line):
                # Placeholders such as files/<file id>/<name> describe a shape, not a file.
                if "://" in target or "<" in target or target.startswith(("#", "data:")):
                    continue
                found.append((number, target.split("#")[0].split("?")[0]))
    return found


def main() -> int:
    show_all = "--all" in sys.argv[1:]
    misses = 0
    total = 0
    for document in documents():
        for number, target in references(document):
            if not PICTURE.search(target):
                continue
            total += 1
            exists = (document.parent / target).resolve().is_file()
            misses += not exists
            if show_all or not exists:
                state = "ok     " if exists else "MISSING"
                print(f"{state} {document.relative_to(ROOT)}:{number} {target}")
    print(f"{total} picture references, {misses} missing")
    return 1 if misses else 0


if __name__ == "__main__":
    sys.exit(main())
