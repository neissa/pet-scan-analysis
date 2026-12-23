# NETScan en conteneur : voir « Docker et accès depuis le téléphone » dans le README.
FROM python:3.13-slim AS netscan
RUN useradd --create-home netscan
WORKDIR /app
COPY pyproject.toml LICENSE ./
# dépendances d'abord, lues dans pyproject.toml : un changement de code ne les retélécharge pas
RUN python -c "import tomllib; print(*tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies'], sep='\\n')" > /tmp/deps.txt && pip install --no-cache-dir -r /tmp/deps.txt
COPY *.py ./
COPY web web
# -e : viewer.py lit web/ à côté de lui, donc il reste dans /app
RUN pip install --no-cache-dir -e .
USER netscan
# le dossier de données (cartes de suivi, réglages, caches) : créé ici pour que le volume appartienne à l'utilisateur
RUN mkdir /home/netscan/.netscan
ENV PYTHONUNBUFFERED=1 PETSCAN_FOLDER=/data
EXPOSE 8000
# 0.0.0.0 : seulement dans le conteneur ; compose.yaml ne publie le port que sur 127.0.0.1 de la machine
CMD ["python", "viewer.py", "--bind", "0.0.0.0"]

# --- Conteneur « totalseg » : remplit le cache d'organes TotalSegmentator des séances de /data, puis s'arrête (voir README).
# TotalSegmentator vit dans son propre Python 3.12 (~/.netscan-totalseg, là où totalseg.python() le cherche), poids compris.
# Étape à part, sans le code de l'appli : un changement de code ne retélécharge ni PyTorch ni le modèle.
FROM python:3.13-slim AS totalseg-env
RUN pip install --no-cache-dir uv && useradd --create-home netscan
USER netscan
ENV UV_NO_CACHE=1 TOTALSEG_HOME_DIR=/home/netscan/.netscan-totalseg/home
RUN uv venv --python 3.12 /home/netscan/.netscan-totalseg \
 && uv pip install --python /home/netscan/.netscan-totalseg torch --index-url https://download.pytorch.org/whl/cu128 \
 && uv pip install --python /home/netscan/.netscan-totalseg TotalSegmentator
# pas de statistiques d'usage envoyées, puis le modèle (tâche « total »)
RUN mkdir -p "$TOTALSEG_HOME_DIR" \
 && echo '{"totalseg_id": "netscan", "send_usage_stats": false, "prediction_counter": 0}' > "$TOTALSEG_HOME_DIR/config.json" \
 && /home/netscan/.netscan-totalseg/bin/totalseg_download_weights -t total
# torchvision de PyPI ne va pas avec le torch cu128 (« torchvision::nms does not exist ») : celui du même index
RUN uv pip install --python /home/netscan/.netscan-totalseg --reinstall-package torchvision torchvision --index-url https://download.pytorch.org/whl/cu128

FROM netscan AS totalseg
# le Python 3.12 du venv (téléchargé par uv) et le venv lui-même, aux mêmes chemins
COPY --from=totalseg-env --chown=netscan:netscan /home/netscan/.local/share/uv /home/netscan/.local/share/uv
COPY --from=totalseg-env --chown=netscan:netscan /home/netscan/.netscan-totalseg /home/netscan/.netscan-totalseg
CMD ["python", "rebuild.py", "/data"]
