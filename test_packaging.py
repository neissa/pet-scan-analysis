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


def test_android_copies_root_python_files():
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r'include\("\*\.py"\)', gradle) and 'exclude("test_*.py")' in gradle
