"""Les modules de la racine arrivent tous dans les paquets : pip (pyproject), PyInstaller (imports statiques depuis viewer.py)
et l'APK (copie des *.py hors tests, voir android/app/build.gradle.kts)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).parent
MODULES = {p.stem for p in ROOT.glob("*.py") if not p.stem.startswith("test_") and p.stem != "conftest"}


def test_pyproject_lists_every_root_module():
    toml = (ROOT / "pyproject.toml").read_text(encoding="utf-8")  # pas de tomllib : Python 3.10 (APK)
    declared = set(re.findall(r'"(\w+)"', re.search(r"py-modules\s*=\s*\[(.*?)\]", toml, re.S).group(1)))
    assert declared == MODULES


def test_pyinstaller_reaches_every_module_from_viewer():
    """PyInstaller suit les `import` statiques à partir de viewer.py : un module chargé autrement manquerait dans l'appli."""
    seen, todo = set(), ["viewer"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for n in ast.walk(ast.parse((ROOT / f"{name}.py").read_text(encoding="utf-8"))):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module else []
            todo += [m.split(".")[0] for m in mods if m.split(".")[0] in MODULES]
    assert MODULES - seen == set()


FRONT = ("index.html", "avatar.html", "three.module.min.js")  # fichiers du front servis par viewer._page


def test_front_files_in_every_package():
    yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    lines = [l for l in yml.splitlines() if "PyInstaller" in l and "--add-data" in l]
    assert len(lines) == 2 and all(f'"{f}' in l for l in lines for f in FRONT)
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "fr" / "petscan" / "MainActivity.java").read_text(encoding="utf-8")
    assert all(f'"{f}"' in gradle and f'"{f}"' in java and (ROOT / f).is_file() for f in FRONT)


def test_android_copies_root_python_files():
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r'include\("\*\.py"\)', gradle) and 'exclude("test_*.py")' in gradle
