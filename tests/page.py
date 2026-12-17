"""La page réassemblée (CSS et scripts remis en ligne, dans l'ordre de index.html) pour les garde-fous sans navigateur."""
import re
from pathlib import Path

WEB = Path(__file__).parents[1] / "web"
_read = lambda name: (WEB / name).read_text(encoding="utf-8")
SCRIPTS = re.findall(r'<script src="/([^"]+)"></script>', _read("index.html"))
PAGE = _read("index.html")
for _css in ("app.css", "etroit.css"):
    PAGE = PAGE.replace(f'<link rel="stylesheet" href="/{_css}">\n', f"<style>\n{_read(_css)}</style>\n")
PAGE = PAGE.replace("".join(f'<script src="/{n}"></script>\n' for n in SCRIPTS), "<script>\n" + "".join(map(_read, SCRIPTS)) + "</script>\n")
# un script non remis en ligne ferait passer à vide tous les contrôles « absent de la page »
assert SCRIPTS and '<script src="/' not in PAGE and "<style>" in PAGE and '<link rel="stylesheet"' not in PAGE
