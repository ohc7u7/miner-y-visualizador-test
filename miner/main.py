import ast
import logging
import os
import re
import sys
import time
from typing import Generator, List, Optional, Set

import javalang
import redis
import requests

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
REDIS_HOST = os.environ.get("REDIS_HOST", "redis")
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
REDIS_CHANNEL = "words"

GITHUB_API = "https://api.github.com"
SEARCH_QUERY = "language:python language:java"
PER_PAGE = 30
MAX_FILE_SIZE = 500_000

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("miner")

PYTHON_KEYWORDS: Set[str] = {
    "false", "none", "true", "and", "as", "assert", "async", "await",
    "break", "class", "continue", "def", "del", "elif", "else", "except",
    "finally", "for", "from", "global", "if", "import", "in", "is",
    "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try",
    "while", "with", "yield",
}

JAVA_KEYWORDS: Set[str] = {
    "abstract", "assert", "boolean", "break", "byte", "case", "catch",
    "char", "class", "const", "continue", "default", "do", "double",
    "else", "enum", "extends", "final", "finally", "float", "for",
    "goto", "if", "implements", "import", "instanceof", "int",
    "interface", "long", "native", "new", "package", "private",
    "protected", "public", "return", "short", "static", "strictfp",
    "super", "switch", "synchronized", "this", "throw", "throws",
    "transient", "try", "void", "volatile", "while", "var", "record",
    "sealed", "permits", "non", "yield",
}

RESERVED = PYTHON_KEYWORDS | JAVA_KEYWORDS


class GitHubClient:
    def __init__(self, token: str):
        self.session = requests.Session()
        self.session.headers["Accept"] = "application/vnd.github.v3+json"
        if token:
            self.session.headers["Authorization"] = f"token {token}"
            log.info("Token configurado.")
        else:
            log.warning("Sin GITHUB_TOKEN, rate limits bajos.")

    def _request(self, url: str, params: Optional[dict] = None) -> Optional[requests.Response]:
        for attempt in range(1, 11):
            try:
                resp = self.session.get(url, params=params, timeout=30)

                if resp.status_code == 200:
                    return resp
                if resp.status_code == 404:
                    return None

                if resp.status_code in (403, 429):
                    reset_ts = resp.headers.get("X-RateLimit-Reset")
                    wait = max(int(reset_ts) - int(time.time()), 1) + 5 if reset_ts else 60 * attempt
                    log.warning("Rate limit (%s). Esperando %ds...", resp.status_code, wait)
                    time.sleep(wait)
                    continue

                if resp.status_code >= 500:
                    time.sleep(10 * attempt)
                    continue

                if resp.status_code == 422:
                    return None
                log.warning("Status inesperado %s para %s", resp.status_code, url)
                return None

            except requests.RequestException as exc:
                log.error("Error de red: %s. Reintento en %ds...", exc, 10 * attempt)
                time.sleep(10 * attempt)

        log.error("Reintentos agotados para %s", url)
        return None

    def search_repositories(self) -> Generator[dict, None, None]:
        page = 1
        while True:
            log.info("Buscando repositorios, pagina %d...", page)
            resp = self._request(
                f"{GITHUB_API}/search/repositories",
                params={
                    "q": SEARCH_QUERY,
                    "sort": "stars",
                    "order": "desc",
                    "per_page": PER_PAGE,
                    "page": page,
                },
            )
            if resp is None:
                time.sleep(30)
                continue

            items = resp.json().get("items", [])
            if not items:
                log.info("Sin resultados, reiniciando desde pagina 1.")
                page = 1
                time.sleep(10)
                continue

            for repo in items:
                yield repo

            page += 1
            if page > 34:
                log.info("Limite de GitHub alcanzado. Reiniciando.")
                page = 1
                time.sleep(60)

    def get_file_tree(self, owner: str, repo: str, branch: str) -> List[dict]:
        resp = self._request(
            f"{GITHUB_API}/repos/{owner}/{repo}/git/trees/{branch}",
            params={"recursive": "1"},
        )
        if resp is None:
            return []
        return resp.json().get("tree", [])

    def get_raw_content(self, owner: str, repo: str, path: str, branch: str) -> Optional[str]:
        url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
        resp = self._request(url)
        return resp.text if resp else None


class FileExtractor:
    EXTENSIONS = (".py", ".java")

    @staticmethod
    def filter_files(tree: List[dict]) -> List[dict]:
        return [
            n for n in tree
            if n.get("type") == "blob"
            and any(n["path"].endswith(ext) for ext in FileExtractor.EXTENSIONS)
            and n.get("size", 0) <= MAX_FILE_SIZE
        ]


class ASTParser:
    @staticmethod
    def extract_python(source: str) -> List[str]:
        names = []
        try:
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.append(node.name)
        except SyntaxError:
            pass
        except Exception:
            pass
        return names

    @staticmethod
    def extract_java(source: str) -> List[str]:
        names = []
        try:
            tree = javalang.parse.parse(source)
            for _, node in tree.filter(javalang.tree.MethodDeclaration):
                names.append(node.name)
        except javalang.parser.JavaSyntaxError:
            pass
        except Exception:
            pass
        return names


class Tokenizer:
    _SPLIT = re.compile(r"[_]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

    @staticmethod
    def tokenize(name: str) -> List[str]:
        parts = Tokenizer._SPLIT.split(name)
        words = []
        for p in parts:
            w = p.lower().strip()
            if len(w) <= 1 or w in RESERVED:
                continue
            words.append(w)
        return words


class RedisPublisher:
    def __init__(self, host: str, port: int, channel: str):
        self.channel = channel
        self.client: Optional[redis.Redis] = None
        self.host = host
        self.port = port

    def connect(self):
        while True:
            try:
                client = redis.Redis(host=self.host, port=self.port, decode_responses=True)
                client.ping()
                self.client = client
                log.info("Conectado a Redis en %s:%s", self.host, self.port)
                return
            except redis.ConnectionError as exc:
                log.warning("Redis no disponible (%s). Reintentando...", exc)
                time.sleep(3)

    def publish(self, word: str):
        client = self.client
        if client is None:
            return
        try:
            client.publish(self.channel, word)
        except redis.ConnectionError:
            log.warning("Conexion a Redis perdida. Reconectando...")
            self.connect()
            client = self.client
            if client is not None:
                client.publish(self.channel, word)


def process_repository(repo, github, parser, tokenizer, publisher):
    owner = repo["owner"]["login"]
    name = repo["name"]
    branch = repo.get("default_branch", "main")
    count = 0

    log.info("Procesando: %s/%s (★ %s)", owner, name, repo.get("stargazers_count", "?"))

    tree = github.get_file_tree(owner, name, branch)
    if not tree:
        return 0

    files = FileExtractor.filter_files(tree)
    log.info("  %d archivos relevantes en %s/%s", len(files), owner, name)

    for f in files:
        path = f["path"]
        content = github.get_raw_content(owner, name, path, branch)
        if content is None:
            continue

        if path.endswith(".py"):
            methods = parser.extract_python(content)
        else:
            methods = parser.extract_java(content)

        for method in methods:
            for word in tokenizer.tokenize(method):
                publisher.publish(word)
                count += 1

    log.info("  %d palabras publicadas de %s/%s", count, owner, name)
    return count


def main():
    log.info("=" * 50)
    log.info("Miner iniciando...")
    log.info("=" * 50)

    if not GITHUB_TOKEN:
        log.warning("GITHUB_TOKEN no configurado. Rate limits muy bajos.")

    github = GitHubClient(GITHUB_TOKEN)
    parser = ASTParser()
    tokenizer = Tokenizer()
    publisher = RedisPublisher(REDIS_HOST, REDIS_PORT, REDIS_CHANNEL)
    publisher.connect()

    total = 0
    for repo in github.search_repositories():
        try:
            n = process_repository(repo, github, parser, tokenizer, publisher)
            total += n
            log.info("Total acumulado: %d palabras", total)
        except Exception as exc:
            log.error("Error procesando repo: %s", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
