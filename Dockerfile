# NETScan en conteneur : voir « Docker et accès depuis le téléphone » dans le README.
FROM python:3.13-slim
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
