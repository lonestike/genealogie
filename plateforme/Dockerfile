FROM python:3.13-slim
WORKDIR /site
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY PROCEDURE.md lancer.sh importer_lectures.py importer_tables_pilote.py rapprocher_pilote.py publier_pilote.py ./
COPY app ./app
RUN useradd --system site
USER site
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/sante', timeout=4)"]
CMD ["./lancer.sh"]
