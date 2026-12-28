# Build from the repository root, not from service/:  docker build -f service/Dockerfile -t contrats .
# (the watcher's rules are the repository's own src/sillage/fraicheur.py, carried here as it is, never copied by hand)
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
COPY service/pyproject.toml service/uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY service/app.py service/acces.py service/data.py service/magasin.py service/maison.py service/questions.py service/travaux.py service/v1.py ./
COPY src/sillage/__init__.py src/sillage/config.py src/sillage/fraicheur.py src/sillage/pistes.py ./sillage/
COPY src/sillage/regles ./sillage/regles
RUN useradd --uid 10001 contrats && mkdir /data && chown contrats /data
USER contrats
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
EXPOSE 8080
# One process: the data and the limits live in its memory. No access log: a visitor's address is not kept.
CMD ["uvicorn", "app:main", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--limit-concurrency", "200"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/sante', timeout=4)"]
