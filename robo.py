#!/usr/bin/env python3
"""
robo.py — Coletor do acervo SDQ (SDQInfo)

Executa UMA coleta completa a partir da URL inicial do SDQInfo em
português (Brasil), preservando páginas HTML, PDFs, outros arquivos,
textos extraídos e o mapa completo de links encontrados. Não é um
monitor: roda uma vez (via GitHub Actions, disparo manual) e gera
uma "fotografia" organizada e pesquisável do acervo.

Regra principal: não perder informação. Tudo o que for encontrado é
registrado — inclusive respostas inesperadas, que vão para dados/debug/
em vez de serem descartadas.
"""

import os
import re
import csv
import json
import time
import hashlib
import sqlite3
import logging
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, urldefrag
from pathlib import Path

import requests
from bs4 import BeautifulSoup

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


# ----------------------------------------------------------------------------
# CONFIGURAÇÃO
# ----------------------------------------------------------------------------

START_URL = "https://www.sdqinfo.org/py/sdqinfo/b3.py?language=Portugueseqz(Brazil)"
ALLOWED_DOMAINS = {"sdqinfo.org", "www.sdqinfo.org"}

MAX_PAGES = int(os.environ.get("SDQ_MAX_PAGES", "400"))
MAX_DEPTH = int(os.environ.get("SDQ_MAX_DEPTH", "6"))
REQUEST_TIMEOUT = 30
REQUEST_DELAY = float(os.environ.get("SDQ_REQUEST_DELAY", "0.5"))
USER_AGENT = "Mozilla/5.0 (compatible; SDQArchiveBot/1.0; +https://github.com/limiare/sdq-database)"

BASE_DIR = Path(__file__).resolve().parent
DADOS = BASE_DIR / "dados"
DIR_HTML = DADOS / "html"
DIR_PDFS = DADOS / "pdfs"
DIR_TEXTOS = DADOS / "textos"
DIR_ARQUIVOS = DADOS / "arquivos"
DIR_LINKS = DADOS / "links"
DIR_DEBUG = DADOS / "debug"
DIR_DB = DADOS / "database"

for d in (DIR_HTML, DIR_PDFS, DIR_TEXTOS, DIR_ARQUIVOS, DIR_LINKS, DIR_DEBUG, DIR_DB):
    d.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(DIR_DEBUG / "coleta.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("sdq-coletor")

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})


# ----------------------------------------------------------------------------
# BANCO DE DADOS
# ----------------------------------------------------------------------------

DB_PATH = DIR_DB / "sdq.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS paginas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE,
    url_final TEXT,
    titulo TEXT,
    caminho_html TEXT,
    caminho_texto TEXT,
    status_code INTEGER,
    content_type TEXT,
    profundidade INTEGER,
    coletado_em TEXT
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_origem TEXT,
    url_destino TEXT,
    texto_link TEXT,
    tipo_recurso TEXT,
    status_code INTEGER,
    url_final TEXT,
    content_type TEXT,
    observacoes TEXT,
    coletado_em TEXT
);

CREATE TABLE IF NOT EXISTS arquivos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    categoria TEXT,
    caminho_salvo TEXT,
    nome_arquivo TEXT,
    tipo_declarado TEXT,
    tipo_real TEXT,
    tamanho_bytes INTEGER,
    sha256 TEXT,
    pagina_origem TEXT,
    coletado_em TEXT
);

CREATE TABLE IF NOT EXISTS textos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_origem TEXT,
    tipo_origem TEXT,
    caminho_arquivo_original TEXT,
    caminho_texto TEXT,
    num_caracteres INTEGER,
    coletado_em TEXT
);

CREATE TABLE IF NOT EXISTS duplicidades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT,
    url_a TEXT,
    url_b TEXT,
    observacao TEXT
);

CREATE TABLE IF NOT EXISTS erros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    tipo_erro TEXT,
    mensagem TEXT,
    ocorrido_em TEXT
);

CREATE TABLE IF NOT EXISTS metadados_coleta (
    chave TEXT PRIMARY KEY,
    valor TEXT
);
"""


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ----------------------------------------------------------------------------
# FUNÇÕES AUXILIARES
# ----------------------------------------------------------------------------

def normalizar_url(url: str) -> str:
    url, _ = urldefrag(url)
    return url.strip()


def mesmo_acervo(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return False
    return any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def slug_from_url(url: str, maxlen: int = 120) -> str:
    parsed = urlparse(url)
    base = parsed.netloc + parsed.path + ("_" + parsed.query if parsed.query else "")
    base = re.sub(r"[^a-zA-Z0-9._-]+", "_", base)
    base = base.strip("_") or "pagina"
    if len(base) > maxlen:
        h = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
        base = base[:maxlen] + "_" + h
    return base


def is_pdf_bytes(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def classificar_binario(content_type: str, url: str) -> str:
    """Classifica um recurso não-HTML/PDF em uma categoria de arquivo."""
    ct = (content_type or "").lower()
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    imagem_exts = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".tif", ".tiff"}
    doc_exts = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".rtf", ".odt", ".txt", ".csv", ".zip"}
    if "pdf" in ct or ext == ".pdf":
        return "pdf"
    if any(t in ct for t in ["jpeg", "png", "gif", "image", "svg", "bmp", "tiff"]) or ext in imagem_exts:
        return "imagem"
    if ext in doc_exts or "word" in ct or "excel" in ct or "powerpoint" in ct or "zip" in ct:
        return "documento"
    if "html" in ct:
        return "html"
    return "outro"


# ----------------------------------------------------------------------------
# REGISTROS NO BANCO
# ----------------------------------------------------------------------------

def registrar_link(conn, origem, destino, texto, tipo_recurso, status_code, url_final, content_type, observacoes):
    conn.execute(
        """INSERT INTO links
           (url_origem, url_destino, texto_link, tipo_recurso, status_code, url_final, content_type, observacoes, coletado_em)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (origem, destino, texto, tipo_recurso, status_code, url_final, content_type, observacoes, now_iso()),
    )


def registrar_erro(conn, url, tipo_erro, mensagem):
    conn.execute(
        "INSERT INTO erros (url, tipo_erro, mensagem, ocorrido_em) VALUES (?,?,?,?)",
        (url, tipo_erro, mensagem, now_iso()),
    )
    log.warning(f"ERRO [{tipo_erro}] {url}: {mensagem}")


def registrar_debug(url, motivo, conteudo_bytes=None, conteudo_texto=None, extra: dict = None):
    """Preserva uma resposta inesperada/difícil de classificar para diagnóstico posterior."""
    nome = slug_from_url(url) + "_" + hashlib.sha1(url.encode()).hexdigest()[:6]
    meta = {"url": url, "motivo": motivo, "registrado_em": now_iso()}
    if extra:
        meta.update(extra)
    (DIR_DEBUG / f"{nome}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    if conteudo_bytes is not None:
        try:
            (DIR_DEBUG / f"{nome}.bin").write_bytes(conteudo_bytes[:2_000_000])
        except Exception:
            pass
    if conteudo_texto is not None:
        try:
            (DIR_DEBUG / f"{nome}.txt").write_text(conteudo_texto[:200_000], encoding="utf-8", errors="ignore")
        except Exception:
            pass


# ----------------------------------------------------------------------------
# REQUISIÇÃO
# ----------------------------------------------------------------------------

def buscar(url: str):
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        return resp, None
    except requests.RequestException as e:
        return None, str(e)


# ----------------------------------------------------------------------------
# PROCESSAMENTO DE PÁGINA HTML
# ----------------------------------------------------------------------------

def processar_pagina_html(conn, url, resp, profundidade):
    html_bytes = resp.content
    texto_html = resp.text
    soup = BeautifulSoup(texto_html, "html.parser")
    titulo = soup.title.string.strip() if (soup.title and soup.title.string) else ""

    nome = slug_from_url(url)
    caminho_html = DIR_HTML / f"{nome}.html"
    caminho_html.write_bytes(html_bytes)

    texto_extraido = soup.get_text(separator="\n", strip=True)
    caminho_texto = None
    if texto_extraido:
        caminho_texto = DIR_TEXTOS / f"{nome}.txt"
        caminho_texto.write_text(texto_extraido, encoding="utf-8")

    conn.execute(
        """INSERT OR REPLACE INTO paginas
           (url, url_final, titulo, caminho_html, caminho_texto, status_code, content_type, profundidade, coletado_em)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            url,
            resp.url,
            titulo,
            str(caminho_html.relative_to(BASE_DIR)),
            str(caminho_texto.relative_to(BASE_DIR)) if caminho_texto else None,
            resp.status_code,
            resp.headers.get("Content-Type", ""),
            profundidade,
            now_iso(),
        ),
    )

    if caminho_texto:
        conn.execute(
            """INSERT INTO textos (url_origem, tipo_origem, caminho_arquivo_original, caminho_texto, num_caracteres, coletado_em)
               VALUES (?,?,?,?,?,?)""",
            (url, "html", str(caminho_html.relative_to(BASE_DIR)), str(caminho_texto.relative_to(BASE_DIR)),
             len(texto_extraido), now_iso()),
        )

    descobertos = []

    for tag in soup.find_all(["a", "area"]):
        href = tag.get("href")
        if not href:
            continue
        destino = normalizar_url(urljoin(url, href))
        if destino.lower().startswith(("mailto:", "javascript:", "tel:")):
            continue
        descobertos.append((destino, tag.get_text(strip=True)))

    for tag in soup.find_all(["img", "embed", "iframe", "source"]):
        src = tag.get("src")
        if not src:
            continue
        destino = normalizar_url(urljoin(url, src))
        descobertos.append((destino, tag.get("alt", "") or ""))

    for form in soup.find_all("form"):
        action = form.get("action")
        destino_form = normalizar_url(urljoin(url, action)) if action else url
        campos = [inp.get("name") for inp in form.find_all(["input", "select", "textarea"]) if inp.get("name")]
        registrar_link(conn, url, destino_form, f"[formulário] campos: {', '.join(campos)}",
                        "formulario", None, None, None,
                        "Formulário identificado e registrado; não submetido automaticamente.")

    return descobertos


# ----------------------------------------------------------------------------
# PROCESSAMENTO DE ARQUIVO (PDF / DOCUMENTO / IMAGEM / OUTRO)
# ----------------------------------------------------------------------------

def processar_arquivo(conn, url, resp, pagina_origem, tipo_declarado):
    conteudo = resp.content
    tipo_real = "pdf" if is_pdf_bytes(conteudo) else classificar_binario(
        resp.headers.get("Content-Type", ""), url)

    nome_base = slug_from_url(url)

    if tipo_real == "html":
        # A URL parecia um arquivo, mas a resposta foi HTML — não perder essa informação.
        registrar_debug(
            url, "Esperava-se arquivo, mas a resposta foi HTML",
            conteudo_texto=resp.text,
            extra={
                "content_type": resp.headers.get("Content-Type", ""),
                "status_code": resp.status_code,
                "pagina_origem": pagina_origem,
            },
        )
        return tipo_real, None

    sha = sha256_bytes(conteudo)

    if tipo_real == "pdf":
        pasta_destino, ext = DIR_PDFS, ".pdf"
    elif tipo_real == "imagem":
        pasta_destino = DIR_ARQUIVOS
        ext = os.path.splitext(urlparse(url).path)[1] or ".img"
    else:
        pasta_destino = DIR_ARQUIVOS
        ext = os.path.splitext(urlparse(url).path)[1] or ".bin"

    nome_arquivo = f"{nome_base}{ext}"
    caminho_salvo = pasta_destino / nome_arquivo
    contador = 1
    while caminho_salvo.exists():
        try:
            if sha256_bytes(caminho_salvo.read_bytes()) == sha:
                break  # já temos exatamente este conteúdo salvo
        except Exception:
            pass
        nome_arquivo = f"{nome_base}_{contador}{ext}"
        caminho_salvo = pasta_destino / nome_arquivo
        contador += 1

    if not caminho_salvo.exists():
        caminho_salvo.write_bytes(conteudo)

    conn.execute(
        """INSERT INTO arquivos
           (url, categoria, caminho_salvo, nome_arquivo, tipo_declarado, tipo_real, tamanho_bytes, sha256, pagina_origem, coletado_em)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (url, tipo_real, str(caminho_salvo.relative_to(BASE_DIR)), nome_arquivo, tipo_declarado, tipo_real,
         len(conteudo), sha, pagina_origem, now_iso()),
    )

    cur = conn.execute("SELECT url FROM arquivos WHERE sha256=? AND url<>?", (sha, url))
    for (outra_url,) in cur.fetchall():
        conn.execute(
            "INSERT INTO duplicidades (sha256, url_a, url_b, observacao) VALUES (?,?,?,?)",
            (sha, url, outra_url, "Conteúdo idêntico encontrado em URLs diferentes."),
        )

    if tipo_real == "pdf" and PdfReader is not None:
        try:
            reader = PdfReader(str(caminho_salvo))
            paginas_texto = []
            for pagina in reader.pages:
                try:
                    paginas_texto.append(pagina.extract_text() or "")
                except Exception:
                    paginas_texto.append("")
            texto_total = "\n\n".join(paginas_texto).strip()
            if texto_total:
                caminho_texto = DIR_TEXTOS / f"{nome_base}.txt"
                caminho_texto.write_text(texto_total, encoding="utf-8")
                conn.execute(
                    """INSERT INTO textos (url_origem, tipo_origem, caminho_arquivo_original, caminho_texto, num_caracteres, coletado_em)
                       VALUES (?,?,?,?,?,?)""",
                    (url, "pdf", str(caminho_salvo.relative_to(BASE_DIR)), str(caminho_texto.relative_to(BASE_DIR)),
                     len(texto_total), now_iso()),
                )
        except Exception as e:
            registrar_erro(conn, url, "extracao_texto_pdf", str(e))

    return tipo_real, caminho_salvo


# ----------------------------------------------------------------------------
# LOOP PRINCIPAL DE COLETA (BFS, restrito ao domínio do acervo)
# ----------------------------------------------------------------------------

def coletar():
    init_db()
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO metadados_coleta (chave, valor) VALUES ('url_inicial', ?)", (START_URL,))
    conn.execute("INSERT OR REPLACE INTO metadados_coleta (chave, valor) VALUES ('inicio', ?)", (now_iso(),))
    conn.commit()

    visitados = set()
    fila = [(normalizar_url(START_URL), 0, None, "")]
    paginas_coletadas = 0
    arquivos_coletados = 0
    links_registrados = 0

    while fila and paginas_coletadas < MAX_PAGES:
        url, profundidade, origem, texto_link = fila.pop(0)
        if url in visitados:
            continue
        visitados.add(url)

        time.sleep(REQUEST_DELAY)
        resp, erro = buscar(url)

        if erro:
            registrar_erro(conn, url, "requisicao", erro)
            registrar_link(conn, origem, url, texto_link, "desconhecido", None, None, None,
                            f"Falha na requisição: {erro}")
            registrar_debug(url, f"Falha na requisição: {erro}")
            conn.commit()
            continue

        content_type = resp.headers.get("Content-Type", "")
        eh_html = "html" in content_type.lower()
        parece_pdf_pela_url = url.lower().endswith(".pdf")

        if resp.status_code >= 400:
            registrar_erro(conn, url, f"http_{resp.status_code}", f"Status {resp.status_code}")
            registrar_link(conn, origem, url, texto_link, "erro_http", resp.status_code, resp.url, content_type,
                            "Resposta de erro HTTP.")
            registrar_debug(url, f"Status HTTP {resp.status_code}", conteudo_bytes=resp.content,
                             extra={"status_code": resp.status_code, "content_type": content_type})
            conn.commit()
            continue

        if is_pdf_bytes(resp.content) or "pdf" in content_type.lower() or (parece_pdf_pela_url and not eh_html):
            tipo_real, caminho = processar_arquivo(conn, url, resp, origem, "pdf" if parece_pdf_pela_url else content_type)
            observ = ("PDF confirmado por conteúdo (assinatura %PDF-)." if tipo_real == "pdf"
                      else "URL parecia PDF, mas o conteúdo real foi diferente — ver dados/debug.")
            registrar_link(conn, origem, url, texto_link, "pdf", resp.status_code, resp.url, content_type, observ)
            if tipo_real == "pdf":
                arquivos_coletados += 1
            links_registrados += 1
            conn.commit()
            continue

        if eh_html:
            paginas_coletadas += 1
            descobertos = processar_pagina_html(conn, url, resp, profundidade)
            registrar_link(conn, origem, url, texto_link, "pagina_html", resp.status_code, resp.url, content_type, "")
            links_registrados += 1
            conn.commit()

            for destino, texto in descobertos:
                if mesmo_acervo(destino):
                    registrar_link(conn, url, destino, texto, "link_encontrado", None, None, None,
                                    "Aguardando coleta.")
                    if destino not in visitados and profundidade < MAX_DEPTH:
                        fila.append((destino, profundidade + 1, url, texto))
                else:
                    registrar_link(conn, url, destino, texto, "link_externo", None, None, None,
                                    "Fora do domínio do acervo; registrado, mas não seguido.")
                links_registrados += 1
            conn.commit()
            continue

        # Não é HTML nem PDF: outro tipo de recurso (imagem, documento, etc.)
        tipo_real, caminho = processar_arquivo(conn, url, resp, origem, content_type)
        registrar_link(conn, origem, url, texto_link, tipo_real, resp.status_code, resp.url, content_type, "")
        if caminho:
            arquivos_coletados += 1
        links_registrados += 1
        conn.commit()

    conn.execute("INSERT OR REPLACE INTO metadados_coleta (chave, valor) VALUES ('fim', ?)", (now_iso(),))
    conn.execute("INSERT OR REPLACE INTO metadados_coleta (chave, valor) VALUES ('paginas_coletadas', ?)",
                 (str(paginas_coletadas),))
    conn.execute("INSERT OR REPLACE INTO metadados_coleta (chave, valor) VALUES ('arquivos_coletados', ?)",
                 (str(arquivos_coletados),))
    conn.execute("INSERT OR REPLACE INTO metadados_coleta (chave, valor) VALUES ('links_registrados', ?)",
                 (str(links_registrados),))
    conn.commit()
    conn.close()

    return paginas_coletadas, arquivos_coletados, links_registrados


# ----------------------------------------------------------------------------
# EXPORTAÇÃO CSV / JSON
# ----------------------------------------------------------------------------

def exportar_tabela(conn, nome_tabela, pasta_destino):
    cur = conn.execute(f"SELECT * FROM {nome_tabela}")
    colunas = [d[0] for d in cur.description]
    linhas = cur.fetchal
