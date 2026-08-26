import csv
import hashlib
import json
import re
import sqlite3
import time
import zipfile

from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse, unquote

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader


# ============================================================
# CONFIGURAÇÃO
# ============================================================

URL_INICIAL = (
    "https://www.sdqinfo.org/py/sdqinfo/b3.py"
    "?language=Portugueseqz%28Brazil%29"
)

DOMINIO = "www.sdqinfo.org"

# Vamos rastrear páginas do SDQ.
PREFIXOS_PERMITIDOS = (
    "/py/sdqinfo/",
)

MAX_PAGINAS = 5000
MAX_PROFUNDIDADE = 20
TIMEOUT = 60
INTERVALO = 0.5

MAX_HTML = 30 * 1024 * 1024
MAX_PDF = 150 * 1024 * 1024

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 "
        "(compatible; SDQ-Database-Collector/1.0)"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/pdf,*/*"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}


# ============================================================
# DIRETÓRIOS
# ============================================================

BASE = Path("dados")

HTML_DIR = BASE / "paginas" / "html"
TXT_DIR = BASE / "paginas" / "texto"

PDF_DIR = BASE / "pdfs" / "originais"
PDF_TXT_DIR = BASE / "pdfs" / "texto"

IMAGEM_DIR = BASE / "imagens"

DATABASE_DIR = BASE / "database"
LINKS_DIR = BASE / "links"
RELATORIO_DIR = BASE / "relatorio"
LOG_DIR = BASE / "logs"

DB_FILE = DATABASE_DIR / "sdq_database.sqlite"

for pasta in [
    HTML_DIR,
    TXT_DIR,
    PDF_DIR,
    PDF_TXT_DIR,
    IMAGEM_DIR,
    DATABASE_DIR,
    LINKS_DIR,
    RELATORIO_DIR,
    LOG_DIR,
]:
    pasta.mkdir(
        parents=True,
        exist_ok=True
    )


# ============================================================
# SESSÃO HTTP
# ============================================================

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# UTILIDADES
# ============================================================

def agora():
    return datetime.now(
        timezone.utc
    ).isoformat()


def sha256_bytes(data):
    return hashlib.sha256(
        data
    ).hexdigest()


def limpar_texto(texto):

    if not texto:
        return ""

    texto = texto.replace(
        "\xa0",
        " "
    )

    linhas = []

    for linha in texto.splitlines():

        linha = re.sub(
            r"[ \t]+",
            " ",
            linha
        ).strip()

        if linha:
            linhas.append(linha)

    return "\n".join(linhas)


def nome_seguro(texto):

    texto = unquote(
        texto or ""
    )

    texto = re.sub(
        r"[^\w.\-]+",
        "_",
        texto,
        flags=re.UNICODE
    )

    texto = texto.strip(
        "._"
    )

    if not texto:
        texto = "arquivo"

    return texto[:180]


def normalizar_url(url, base=None):

    if base:
        url = urljoin(
            base,
            url
        )

    parsed = urlparse(
        url.strip()
    )

    if parsed.scheme.lower() not in (
        "http",
        "https"
    ):
        return None

    host = parsed.netloc.lower()

    caminho = parsed.path or "/"

    return urlunparse(
        (
            parsed.scheme.lower(),
            host,
            caminho,
            "",
            parsed.query,
            ""
        )
    )


def eh_sdq(url):

    parsed = urlparse(url)

    host = parsed.netloc.lower()

    return (
        host == DOMINIO
        or host.endswith(
            "." + DOMINIO
        )
    )


def eh_pagina_sdq(url):

    if not eh_sdq(url):
        return False

    caminho = urlparse(url).path

    return caminho.startswith(
        PREFIXOS_PERMITIDOS
    )


def parece_pdf(url):

    return (
        ".pdf" in
        urlparse(url).path.lower()
        or ".pdf" in url.lower()
    )


# ============================================================
# BANCO
# ============================================================

def criar_banco():

    conn = sqlite3.connect(
        DB_FILE
    )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS paginas (
            id INTEGER PRIMARY KEY,
            url TEXT UNIQUE,
            url_final TEXT,
            titulo TEXT,
            profundidade INTEGER,
            arquivo_html TEXT,
            arquivo_texto TEXT,
            tamanho INTEGER,
            sha256 TEXT,
            coletado_em TEXT,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS links (
            id INTEGER PRIMARY KEY,
            pagina_origem TEXT,
            texto TEXT,
            url TEXT,
            tipo_detectado TEXT,
            url_final TEXT,
            status_http INTEGER,
            content_type TEXT,
            coletado_em TEXT
        );

        CREATE TABLE IF NOT EXISTS documentos (
            id INTEGER PRIMARY KEY,
            url TEXT UNIQUE,
            url_final TEXT,
            pagina_origem TEXT,
            nome TEXT,
            arquivo_pdf TEXT,
            arquivo_texto TEXT,
            paginas INTEGER,
            tamanho INTEGER,
            sha256 TEXT,
            content_type TEXT,
            coletado_em TEXT,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS imagens (
            id INTEGER PRIMARY KEY,
            url TEXT UNIQUE,
            url_final TEXT,
            pagina_origem TEXT,
            arquivo TEXT,
            content_type TEXT,
            tamanho INTEGER,
            sha256 TEXT,
            coletado_em TEXT,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS erros (
            id INTEGER PRIMARY KEY,
            url TEXT,
            pagina_origem TEXT,
            tipo TEXT,
            mensagem TEXT,
            coletado_em TEXT
        );
        """
    )

    conn.commit()

    return conn


conn = criar_banco()


# ============================================================
# ESTATÍSTICAS
# ============================================================

stats = {
    "inicio": agora(),
    "paginas": 0,
    "links": 0,
    "pdfs_detectados": 0,
    "pdfs_baixados": 0,
    "imagens": 0,
    "erros": 0,
}


# ============================================================
# DOWNLOAD GENÉRICO
# ============================================================

def requisitar(url):

    time.sleep(
        INTERVALO
    )

    resposta = session.get(
        url,
        timeout=TIMEOUT,
        allow_redirects=True
    )

    return resposta


# ============================================================
# IDENTIFICAÇÃO DE RECURSO
# ============================================================

def identificar_tipo(
    url,
    resposta
):

    content_type = (
        resposta.headers
        .get(
            "Content-Type",
            ""
        )
        .lower()
    )

    dados = resposta.content[:20]

    # PDF pelo conteúdo real
    if dados.startswith(
        b"%PDF"
    ):
        return "pdf"

    if "application/pdf" in content_type:
        return "pdf"

    # Imagens
    if content_type.startswith(
        "image/"
    ):
        return "imagem"

    # HTML
    if (
        "text/html" in content_type
        or "application/xhtml+xml"
        in content_type
    ):
        return "pagina"

    # Fallback
    if parece_pdf(url):
        return "pdf"

    return "outro"


# ============================================================
# EXTRAÇÃO DE LINKS
# ============================================================

def extrair_links(
    html,
    pagina_url
):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    encontrados = []

    # --------------------------------------------------------
    # A
    # --------------------------------------------------------

    for tag in soup.find_all(
        "a"
    ):

        href = tag.get(
            "href"
        )

        if not href:
            continue

        url = normalizar_url(
            href,
            pagina_url
        )

        if not url:
            continue

        texto = limpar_texto(
            tag.get_text(
                " ",
                strip=True
            )
        )

        # Caso o link contenha imagem
        img = tag.find(
            "img"
        )

        alt = ""

        if img:
            alt = limpar_texto(
                img.get(
                    "alt",
                    ""
                )
            )

        if not texto:
            texto = alt

        encontrados.append(
            {
                "url": url,
                "texto": texto,
                "origem": pagina_url,
                "elemento": "a",
            }
        )

    # --------------------------------------------------------
    # AREA / MAP
    # --------------------------------------------------------

    for tag in soup.find_all(
        "area"
    ):

        href = tag.get(
            "href"
        )

        if not href:
            continue

        url = normalizar_url(
            href,
            pagina_url
        )

        if not url:
            continue

        encontrados.append(
            {
                "url": url,
                "texto": limpar_texto(
                    tag.get(
                        "alt",
                        ""
                    )
                ),
                "origem": pagina_url,
                "elemento": "area",
            }
        )

    # --------------------------------------------------------
    # FORM ACTION
    # --------------------------------------------------------

    for tag in soup.find_all(
        "form"
    ):

        action = tag.get(
            "action"
        )

        if not action:
            continue

        url = normalizar_url(
            action,
            pagina_url
        )

        if not url:
            continue

        encontrados.append(
            {
                "url": url,
                "texto": limpar_texto(
                    tag.get(
                        "title",
                        ""
                    )
                ),
                "origem": pagina_url,
                "elemento": "form",
            }
        )

    # --------------------------------------------------------
    # URLS ESCRITAS NO HTML
    # --------------------------------------------------------

    padrao_url = re.compile(
        r'https?://[^\s"\'<>]+',
        re.IGNORECASE
    )

    for encontrada in padrao_url.findall(
        html
    ):

        encontrada = encontrada.rstrip(
            ".,;:)]}"
        )

        url = normalizar_url(
            encontrada
        )

        if url:
            encontrados.append(
                {
                    "url": url,
                    "texto": "",
                    "origem": pagina_url,
                    "elemento": "texto",
                }
            )

    # --------------------------------------------------------
    # DEDUPLICAÇÃO
    # --------------------------------------------------------

    resultado = []

    vistos = set()

    for item in encontrados:

        chave = (
            item["url"],
            item["texto"]
        )

        if chave in vistos:
            continue

        vistos.add(
            chave
        )

        resultado.append(
            item
        )

    return resultado


# ============================================================
# SALVAR LINK
# ============================================================

def salvar_link(
    item,
    tipo,
    resposta=None
):

    status = None
    content_type = ""
    url_final = item["url"]

    if resposta is not None:

        status = resposta.status_code

        content_type = (
            resposta.headers
            .get(
                "Content-Type",
                ""
            )
        )

        url_final = normalizar_url(
            resposta.url
        )

    conn.execute(
        """
        INSERT INTO links
        (
            pagina_origem,
            texto,
            url,
            tipo_detectado,
            url_final,
            status_http,
            content_type,
            coletado_em
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["origem"],
            item["texto"],
            item["url"],
            tipo,
            url_final,
            status,
            content_type,
            agora()
        )
    )

    conn.commit()


# ============================================================
# PDF
# ============================================================

pdfs_vistos = set()


def processar_pdf(
    url,
    origem,
    resposta
):

    if url in pdfs_vistos:
        return

    pdfs_vistos.add(
        url
    )

    stats[
        "pdfs_detectados"
    ] += 1

    dados = resposta.content

    if len(dados) > MAX_PDF:
        raise RuntimeError(
            "PDF excedeu o limite."
        )

    digest = sha256_bytes(
        dados
    )

    url_final = normalizar_url(
        resposta.url
    )

    # Se o mesmo PDF já apareceu por outro link,
    # não criamos outra cópia.
    cursor = conn.execute(
        """
        SELECT arquivo_pdf
        FROM documentos
        WHERE sha256 = ?
        LIMIT 1
        """,
        (
            digest,
        )
    )

    existente = cursor.fetchone()

    if existente:

        conn.execute(
            """
            INSERT OR IGNORE INTO documentos
            (
                url,
                url_final,
                pagina_origem,
                nome,
                arquivo_pdf,
                arquivo_texto,
                paginas,
                tamanho,
                sha256,
                content_type,
                coletado_em,
                status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                url,
                url_final,
                origem,
                Path(
                    existente[0]
                ).name,
                existente[0],
                "",
                0,
                len(dados),
                digest,
                resposta.headers.get(
                    "Content-Type",
                    ""
                ),
                agora(),
                "duplicado"
            )
        )

        conn.commit()

        return

    nome_url = Path(
        unquote(
            urlparse(
                url_final
            ).path
        )
    ).name

    nome_url = nome_seguro(
        nome_url
    )

    if not nome_url.lower().endswith(
        ".pdf"
    ):
        nome_url += ".pdf"

    caminho_pdf = (
        PDF_DIR
        / nome_url
    )

    contador = 2

    while caminho_pdf.exists():

        caminho_pdf = (
            PDF_DIR
            / (
                Path(
                    nome_url
                ).stem
                + f"_{contador}.pdf"
            )
        )

        contador += 1

    caminho_pdf.write_bytes(
        dados
    )

    # --------------------------------------------------------
    # EXTRAÇÃO DO TEXTO
    # --------------------------------------------------------

    texto = ""
    numero_paginas = 0

    try:

        reader = PdfReader(
            str(caminho_pdf)
        )

        numero_paginas = len(
            reader.pages
        )

        paginas_texto = []

        for numero, pagina in enumerate(
            reader.pages,
            start=1
        ):

            try:

                pagina_texto = (
                    pagina.extract_text()
                    or ""
                )

            except Exception:

                pagina_texto = ""

            pagina_texto = limpar_texto(
                pagina_texto
            )

            if pagina_texto:

                paginas_texto.append(
                    "=== PÁGINA "
                    + str(numero)
                    + " ===\n"
                    + pagina_texto
                )

        texto = "\n\n".join(
            paginas_texto
        )

    except Exception as erro:

        registrar_erro(
            url,
            origem,
            "PDF_EXTRACAO",
            str(erro)
        )

    caminho_txt = (
        PDF_TXT_DIR
        / (
            caminho_pdf.stem
            + ".txt"
        )
    )

    caminho_txt.write_text(
        texto,
        encoding="utf-8"
    )

    conn.execute(
        """
        INSERT INTO documentos
        (
            url,
            url_final,
            pagina_origem,
            nome,
            arquivo_pdf,
            arquivo_texto,
            paginas,
            tamanho,
            sha256,
            content_type,
            coletado_em,
            status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            url,
            url_final,
            origem,
            caminho_pdf.name,
            str(caminho_pdf),
            str(caminho_txt),
            numero_paginas,
            len(dados),
            digest,
            resposta.headers.get(
                "Content-Type",
                ""
            ),
            agora(),
            "baixado"
        )
    )

    conn.commit()

    stats[
        "pdfs_baixados"
    ] += 1

    print(
        f"      PDF BAIXADO: "
        f"{caminho_pdf.name} "
        f"({len(dados)} bytes)"
    )


# ============================================================
# IMAGEM
# ============================================================

imagens_vistas = set()


def processar_imagem(
    url,
    origem,
    resposta
):

    if url in imagens_vistas:
        return

    imagens_vistas.add(
        url
    )

    dados = resposta.content

    digest = sha256_bytes(
        dados
    )

    url_final = normalizar_url(
        resposta.url
    )

    nome = Path(
        unquote(
            urlparse(
                url_final
            ).path
        )
    ).name

    nome = nome_seguro(
        nome
    )

    if "." not in nome:

        extensao = (
            resposta.headers
            .get(
                "Content-Type",
                ""
            )
            .split("/")
            [-1]
            .split(";")
            [0]
        )

        if extensao:
            nome += "." + extensao

    caminho = (
        IMAGEM_DIR
        / nome
    )

    contador = 2

    while caminho.exists():

        caminho = (
            IMAGEM_DIR
            / (
                Path(
                    nome
                ).stem
                + f"_{contador}"
                + Path(nome).suffix
            )
        )

        contador += 1

    caminho.write_bytes(
        dados
    )

    conn.execute(
        """
        INSERT OR IGNORE INTO imagens
        (
            url,
            url_final,
            pagina_origem,
            arquivo,
            content_type,
            tamanho,
            sha256,
            coletado_em,
            status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            url,
            url_final,
            origem,
            str(caminho),
            resposta.headers.get(
                "Content-Type",
                ""
            ),
            len(dados),
            digest,
            agora(),
            "baixada"
        )
    )

    conn.commit()

    stats[
        "imagens"
    ] += 1


# ============================================================
# ERROS
# ============================================================

def registrar_erro(
    url,
    origem,
    tipo,
    mensagem
):

    stats[
        "erros"
    ] += 1

    conn.execute(
        """
        INSERT INTO erros
        (
            url,
            pagina_origem,
            tipo,
            mensagem,
        
