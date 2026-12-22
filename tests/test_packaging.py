"""Les modules de la racine arrivent tous dans les paquets : pip (pyproject), PyInstaller (imports statiques depuis viewer.py)
et l'APK (copie des *.py de la racine, voir android/app/build.gradle.kts)."""
import ast
import re
from pathlib import Path

from viewer import FRONT

ROOT = Path(__file__).parents[1]
MODULES = {p.stem for p in ROOT.glob("*.py")}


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


def test_front_files_in_every_package():
    assert set(FRONT) == {p.name for p in (ROOT / "web").iterdir()}  # tout fichier de web/ est servi, et réciproquement
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert set(re.findall(r'(?:src|href)="/([\w.]+)"', html)) <= set(FRONT)
    yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    lines = [l for l in yml.splitlines() if "PyInstaller" in l and "--add-data" in l]
    assert len(lines) == 2 and all(re.search(r'--add-data "web[;:]web"', l) for l in lines)
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    java = (ROOT / "android" / "app" / "src" / "main" / "java" / "fr" / "petscan" / "MainActivity.java").read_text(encoding="utf-8")
    assert 'resolve("web")' in gradle and 'getAssets().list("web")' in java


def test_release_waits_for_pytest_and_falls_back_without_keystore():
    yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    jobs = dict(re.findall(r"^  (\w+):\n((?:    .*\n|\n)+)", yml.split("\njobs:\n")[1], re.M))
    assert "pytest -q" in jobs["tests"]
    assert all("    needs: tests\n" in jobs[j] for j in ("windows", "linux", "android"))
    assert "    needs: [windows, linux, android]\n" in jobs["publish"]
    assert "sleep" not in yml and yml.count("--retry-connrefused") == 2  # attente bornée, pas de délai fixe
    assert "NETSCAN_KEYSTORE_FILE: " not in yml  # posée seulement si le secret existe : sinon clé debug
    assert re.search(r'if \[ -n "\$KS_B64" \]; then\n.*base64 -d.*\n.*NETSCAN_KEYSTORE_FILE=.*GITHUB_ENV', yml)


def test_apk_versions_are_the_tested_ones():
    """numpy, scipy et matplotlib : mêmes versions dans l'APK et dans les tests « apk » (tests.yml, release.yml)."""
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    pins = set(re.findall(r'install\("(\w+==[^"]+)"\)', gradle))
    assert {p.split("==")[0] for p in pins} == {"numpy", "scipy", "matplotlib"}
    for f in ("tests.yml", "release.yml"):
        assert set(re.findall(r'"(\w+==[^"]+)"', (ROOT / ".github" / "workflows" / f).read_text(encoding="utf-8"))) == pins


def test_android_copies_root_python_files():
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert re.search(r'include\("\*\.py"\)', gradle)
    assert '"sfolder".equals(field)' in (java := (ROOT / "android/app/src/main/java/fr/petscan/MainActivity.java").read_text(encoding="utf-8"))
    assert "srsAddFolder" in java  # le sélecteur Android remplit le champ du pool de séances
