import csv
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import zipfile

from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import (
    urljoin,
    urlparse,
    urlunparse,
    unquote,
)

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader


# ============================================================
# CONFIGURAÇÃO
# ============================================================

URL_INICIAL = (
    "https://www.sdqinfo.org/py/sdqinfo/b3.py"
    "?language=Portugueseqz(Brazil)"
)

DOMINIO_PERMITIDO = "www.sdqinfo.org"

# Páginas HTML que serão rastreadas.
# Isso impede que o robô saia percorrendo o site inteiro.
PREFIXO_PAGINAS = "/py/sdqinfo/"

# PDFs podem estar em outros diretórios do mesmo domínio.
PERMITIR_PDFS_EM_TODO_DOMINIO = True

# Segurança contra loops infinitos.
MAX_PAGINAS = 5000
MAX_PROFUNDIDADE = 15

# Tamanho máximo de HTML baixado.
MAX_HTML_BYTES = 20 * 1024 * 1024

# Tamanho máximo de PDF baixado.
MAX_PDF_BYTES = 100 * 1024 * 1024

TIMEOUT = 45

INTERVALO_REQUISICOES = 0.3

USER_AGENT = (
    "SDQ-Database-Collector/1.0 "
    "(research/data collection)"
)

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

# ============================================================
# DIRETÓRIOS
# ============================================================

BASE = Path("dados")

DIR_ORIGINAIS = BASE / "01_ORIGINAIS"
DIR_PAGINAS_HTML = BASE / "02_PAGINAS_HTML"
DIR_PAGINAS_TEXTO = BASE / "03_PAGINAS_TEXTO"

DIR_PDFS = BASE / "04_PDFS"
DIR_PDFS_ORIGINAIS = DIR_PDFS / "originais"
DIR_PDFS_TEXTO = DIR_PDFS / "texto"

DIR_LINKS = BASE / "05_LINKS"
DIR_DATABASE = BASE / "06_DATABASE"
DIR_RELATORIO = BASE / "07_RELATORIO"
DIR_LOGS = BASE / "08_LOGS"

TODOS_DIRS = [
    DIR_ORIGINAIS,
    DIR_PAGINAS_HTML,
    DIR_PAGINAS_TEXTO,
    DIR_PDFS_ORIGINAIS,
    DIR_PDFS_TEXTO,
    DIR_LINKS,
    DIR_DATABASE,
    DIR_RELATORIO,
    DIR_LOGS,
]


# ============================================================
# FUNÇÕES GERAIS
# ============================================================

def agora():
    return datetime.now(timezone.utc).isoformat()


def normalizar_texto(texto):
    if texto is None:
        return ""

    texto = texto.replace("\xa0", " ")

    linhas = []

    for linha in texto.splitlines():
        linha = re.sub(r"[ \t]+", " ", linha).strip()

        if linha:
            linhas.append(linha)

    return "\n".join(linhas)


def slug(texto, limite=100):
    texto = unquote(texto or "")

    texto = unicodedata.normalize(
        "NFKD",
        texto
    )

    texto = "".join(
        c for c in texto
        if not unicodedata.combining(c)
    )

    texto = re.sub(
        r"[^a-zA-Z0-9_-]+",
        "_",
        texto
    )

    texto = texto.strip("_")

    if not texto:
        texto = "arquivo"

    return texto[:limite]


def sha256_bytes(conteudo):
    return hashlib.sha256(conteudo).hexdigest()


def sha256_arquivo(caminho):
    h = hashlib.sha256()

    with caminho.open("rb") as f:

        while True:
            bloco = f.read(1024 * 1024)

            if not bloco:
                break

            h.update(bloco)

    return h.hexdigest()


def criar_diretorios():
    for diretorio in TODOS_DIRS:
        diretorio.mkdir(
            parents=True,
            exist_ok=True
        )


def salvar_texto(caminho, texto):
    caminho.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    caminho.write_text(
        texto,
        encoding="utf-8"
    )


def nome_arquivo_url(url, indice, extensao=".bin"):
    parsed = urlparse(url)

    nome = os.path.basename(parsed.path)

    nome = unquote(nome)

    nome = re.sub(
        r"[^A-Za-z0-9._-]+",
        "_",
        nome
    )

    if not nome:
        nome = f"arquivo_{indice}"

    if extensao and not nome.lower().endswith(extensao):
        nome += extensao

    return nome[:180]


# ============================================================
# URLS
# ============================================================

def normalizar_url(url, base=None):

    if base:
        url = urljoin(base, url)

    url = url.strip()

    parsed = urlparse(url)

    if parsed.scheme.lower() not in (
        "http",
        "https"
    ):
        return None

    host = parsed.netloc.lower()

    if host.endswith(":80") and parsed.scheme == "http":
        host = host[:-3]

    if host.endswith(":443") and parsed.scheme == "https":
        host = host[:-4]

    caminho = parsed.path or "/"

    # Remove ./ e // desnecessários
    caminho = re.sub(
        r"/{2,}",
        "/",
        caminho
    )

    # Mantém query string porque pode definir a página.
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


def eh_dominio_permitido(url):

    parsed = urlparse(url)

    host = parsed.netloc.lower()

    return (
        host == DOMINIO_PERMITIDO
        or host.endswith(
            "." + DOMINIO_PERMITIDO
        )
    )


def eh_pdf_url(url):

    caminho = urlparse(url).path.lower()

    return (
        caminho.endswith(".pdf")
        or ".pdf?" in url.lower()
    )


def eh_pagina_rastreavel(url):

    if not eh_dominio_permitido(url):
        return False

    if eh_pdf_url(url):
        return False

    caminho = urlparse(url).path

    return caminho.startswith(
        PREFIXO_PAGINAS
    )


# ============================================================
# HTTP
# ============================================================

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def requisicao(url):

    time.sleep(INTERVALO_REQUISICOES)

    resposta = SESSION.get(
        url,
        timeout=TIMEOUT,
        allow_redirects=True,
        stream=False
    )

    resposta.raise_for_status()

    return resposta


def baixar_pdf(url):

    time.sleep(INTERVALO_REQUISICOES)

    resposta = SESSION.get(
        url,
        timeout=TIMEOUT,
        allow_redirects=True,
        stream=True
    )

    resposta.raise_for_status()

    content_type = (
        resposta.headers
        .get("Content-Type", "")
        .lower()
    )

    conteudo = bytearray()

    for bloco in resposta.iter_content(
        chunk_size=1024 * 128
    ):

        if not bloco:
            continue

        conteudo.extend(bloco)

        if len(conteudo) > MAX_PDF_BYTES:

            resposta.close()

            raise RuntimeError(
                "PDF excedeu o limite de "
                f"{MAX_PDF_BYTES} bytes."
            )

    dados = bytes(conteudo)

    eh_pdf = (
        dados[:4] == b"%PDF"
        or "application/pdf" in content_type
        or eh_pdf_url(resposta.url)
    )

    if not eh_pdf:

        raise RuntimeError(
            "A URL não retornou um PDF."
        )

    return (
        dados,
        resposta.url,
        content_type
    )


# ============================================================
# EXTRAÇÃO HTML
# ============================================================

def extrair_pagina(url, conteudo_html):

    soup = BeautifulSoup(
        conteudo_html,
        "html.parser"
    )

    # Remove elementos que não fazem parte
    # do conteúdo textual.
    for tag in soup([
        "script",
        "style",
        "noscript",
        "svg"
    ]):
        tag.decompose()

    titulo = ""

    if soup.title:
        titulo = normalizar_texto(
            soup.title.get_text(" ", strip=True)
        )

    texto = normalizar_texto(
        soup.get_text(
            "\n",
            strip=True
        )
    )

    links = []

    for tag in soup.find_all(
        "a",
        href=True
    ):

        href = tag.get("href", "").strip()

        if not href:
            continue

        if href.lower().startswith(
            (
                "javascript:",
                "mailto:",
                "tel:"
            )
        ):
            continue

        link_url = normalizar_url(
            href,
            url
        )

        if not link_url:
            continue

        texto_link = normalizar_texto(
            tag.get_text(
                " ",
                strip=True
            )
        )

        links.append(
            {
                "texto": texto_link,
                "url": link_url,
                "pagina_origem": url,
            }
        )

    # Remove links duplicados.
    links_unicos = []

    vistos = set()

    for link in links:

        chave = (
            link["url"],
            link["texto"]
        )

        if chave in vistos:
            continue

        vistos.add(chave)
        links_unicos.append(link)

    return {
        "titulo": titulo,
        "texto": texto,
        "links": links_unicos,
    }


# ============================================================
# EXTRAÇÃO DE PDF
# ============================================================

def extrair_texto_pdf(caminho):

    textos = []

    paginas = 0

    try:

        leitor = PdfReader(
            str(caminho)
        )

        paginas = len(
            leitor.pages
        )

        for numero, pagina in enumerate(
            leitor.pages,
            start=1
        ):

            try:

                texto = pagina.extract_text()

            except Exception:

                texto = ""

            texto = normalizar_texto(
                texto or ""
            )

            if texto:

                textos.append(
                    f"--- PÁGINA {numero} ---\n"
                    f"{texto}"
                )

        texto_final = "\n\n".join(
            textos
        )

        return (
            texto_final,
            paginas
        )

    except Exception as erro:

        return (
            "",
            paginas
        )


# ============================================================
# BANCO SQLITE
# ============================================================

DB_PATH = DIR_DATABASE / "sdq_database.sqlite"


def conectar_banco():

    conn = sqlite3.connect(
        DB_PATH
    )

    conn.execute(
        "PRAGMA foreign_keys = ON"
    )

    return conn


def criar_banco(conn):

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS paginas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            url_final TEXT,
            titulo TEXT,
            profundidade INTEGER,
            data_coleta TEXT,
            arquivo_html TEXT,
            arquivo_texto TEXT,
            sha256 TEXT,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pagina_origem TEXT NOT NULL,
            texto TEXT,
            url TEXT NOT NULL,
            tipo TEXT,
            interno INTEGER,
            pdf INTEGER
        );

        CREATE TABLE IF NOT EXISTS documentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            url_final TEXT,
            nome_arquivo TEXT,
            arquivo_pdf TEXT,
            arquivo_texto TEXT,
            titulo TEXT,
            paginas INTEGER,
            tamanho_bytes INTEGER,
            sha256 TEXT,
            data_coleta TEXT,
            status TEXT
        );

        CREATE TABLE IF NOT EXISTS erros (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT,
            tipo TEXT,
            mensagem TEXT,
            data TEXT
        );
        """
    )

    conn.commit()


# ============================================================
# COLETOR
# ============================================================

class Coletor:

    def __init__(self):

        self.conn = conectar_banco()

        criar_banco(
            self.conn
        )

        self.paginas_visitadas = set()

        self.pdfs_processados = set()

        self.fila = deque()

        self.links_encontrados = {}

        self.erros = []

        self.estatisticas = {
            "inicio": agora(),
            "paginas_visitadas": 0,
            "pdfs_encontrados": 0,
            "pdfs_baixados": 0,
            "links": 0,
            "erros": 0,
        }

    # --------------------------------------------------------
    # ERRO
    # --------------------------------------------------------

    def registrar_erro(
        self,
        url,
        tipo,
        mensagem
    ):

        self.erros.append(
            {
                "url": url,
                "tipo": tipo,
                "mensagem": mensagem,
                "data": agora(),
            }
        )

        self.conn.execute(
            """
            INSERT INTO erros
            (url, tipo, mensagem, data)
            VALUES (?, ?, ?, ?)
            """,
            (
                url,
                tipo,
                mensagem,
                agora()
            )
        )

        self.conn.commit()

        self.estatisticas["erros"] += 1

        print(
            f"[ERRO] {url}\n"
            f"       {mensagem}"
        )

    # --------------------------------------------------------
    # REGISTRAR LINK
    # --------------------------------------------------------

    def registrar_link(
        self,
        pagina_origem,
        link
    ):

        url = link["url"]

        tipo = "externo"

        if eh_pdf_url(url):

            tipo = "pdf"

        elif eh_pagina_rastreavel(url):

            tipo = "pagina"

        interno = int(
            eh_dominio_permitido(url)
        )

        pdf = int(
            eh_pdf_url(url)
        )

        self.conn.execute(
            """
            INSERT INTO links
            (
                pagina_origem,
                texto,
                url,
                tipo,
                interno,
                pdf
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                pagina_origem,
                link["texto"],
                url,
                tipo,
                interno,
                pdf
            )
        )

        self.conn.commit()

        self.links_encontrados[
            (
                pagina_origem,
                url
            )
        ] = {
            **link,
            "tipo": tipo,
            "interno": bool(interno),
            "pdf": bool(pdf),
        }

    # --------------------------------------------------------
    # PROCESSAR PDF
    # --------------------------------------------------------

    def processar_pdf(
        self,
        url,
        origem
    ):

        if url in self.pdfs_processados:

            return

        self.pdfs_processados.add(url)

        self.estatisticas[
            "pdfs_encontrados"
        ] += 1

        print()
        print(
            "[PDF]",
            url
        )

        try:

            dados, url_final, content_type = (
                baixar_pdf(url)
            )

            digest = sha256_bytes(
                dados
            )

            # Verifica se esse conteúdo já foi
            # baixado com outra URL.
            cursor = self.conn.execute(
                """
                SELECT arquivo_pdf
                FROM documentos
                WHERE sha256 = ?
                LIMIT 1
                """,
                (digest,)
            )

            existente = cursor.fetchone()

            if existente:

                self.conn.execute(
                    """
                    INSERT OR IGNORE INTO documentos
                    (
                        url,
                        url_final,
                        nome_arquivo,
                        arquivo_pdf,
                        arquivo_texto,
                        titulo,
                        paginas,
                        tamanho_bytes,
                        sha256,
                        data_coleta,
                        status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        url,
                        url_final,
                        Path(
                            existente[0]
                        ).name,
                        existente[0],
                        "",
                        "",
                        0,
                        len(dados),
                        digest,
                        agora(),
                        "duplicado"
                    )
                )

                self.conn.commit()

                print(
                    "[PDF] Conteúdo duplicado."
                )

                return

            nome_base = nome_arquivo_url(
                url_final,
                self.estatisticas[
                    "pdfs_encontrados"
                ],
                ".pdf"
            )

            # Garante nome único.
            nome_base = (
                slug(
                    Path(nome_base).stem
                )
                + ".pdf"
            )

            caminho_pdf = (
                DIR_PDFS_ORIGINAIS
                / nome_base
            )

            contador = 2

            while caminho_pdf.exists():

                caminho_pdf = (
                    DIR_PDFS_ORIGINAIS
                    / f"{Path(nome_base).stem}_{contador}.pdf"
                )

                contador += 1

            caminho_pdf.write_bytes(
                dados
            )

            texto, paginas = (
                extrair_texto_pdf(
                    caminho_pdf
                )
            )

            caminho_txt = (
                DIR_PDFS_TEXTO
                / f"{caminho_pdf.stem}.txt"
            )

            salvar_texto(
                caminho_txt,
                texto
            )

            self.conn.execute(
                """
                INSERT OR REPLACE INTO documentos
                (
                    url,
                    url_final,
                    nome_arquivo,
                    arquivo_pdf,
                    arquivo_texto,
                    titulo,
                    paginas,
                    tamanho_bytes,
                    sha256,
                    data_coleta,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    url,
                    url_final,
                    caminho_pdf.name,
                    str(caminho_pdf),
                    str(caminho_txt),
                    caminho_pdf.stem,
                    paginas,
                    len(dados),
                    digest,
                    agora(),
                    "baixado"
                )
            )

            self.conn.commit()

            self.estatisticas[
                "pdfs_baixados"
            ] += 1

            print(
                "[PDF] Salvo:",
                caminho_pdf
            )

            print(
                "[PDF] Páginas:",
                paginas
            )

            print(
                "[PDF] Texto:",
                len(texto),
                "caracteres"
            )

        except Exception as erro:

            self.registrar_erro(
                url,
                "PDF",
                str(erro)
            )

    # --------------------------------------------------------
    # PROCESSAR PÁGINA
    # --------------------------------------------------------

    def processar_pagina(
        self,
        url,
        profundidade
    ):

        if url in self.paginas_visitadas:

            return

        if len(
            self.paginas_visitadas
        ) >= MAX_PAGINAS:

            print(
                "Limite de páginas atingido."
            )

            return

        if profundidade > MAX_PROFUNDIDADE:

            return

        self.paginas_visitadas.add(
            url
        )

        self.estatisticas[
            "paginas_visitadas"
        ] += 1

        print()
        print("=" * 70)
        print(
            f"PÁGINA "
            f"{self.estatisticas['paginas_visitadas']}"
        )
        print(url)
        print(
            "Profundidade:",
            profundidade
        )
        print("=" * 70)

        try:

            resposta = requisicao(
                url
            )

            url_final = normalizar_url(
                resposta.url
            )

            content_type = (
                resposta.headers
                .get(
                    "Content-Type",
                    ""
                )
                .lower()
            )

            if (
                "text/html"
                not in content_type
                and not url_final.endswith(".py")
            ):

                print(
                    "Não parece HTML."
                )

                return

            dados = resposta.content

            if len(dados) > MAX_HTML_BYTES:

                raise RuntimeError(
                    "HTML excedeu o limite."
                )

            digest = sha256_bytes(
                dados
            )

            html_original = (
                DIR_PAGINAS_HTML
                / (
                    f"pagina_"
                    f"{self.estatisticas['paginas_visitadas']:05d}"
                    ".html"
                )
            )

            html_original.write_bytes(
                dados
            )

            resultado = extrair_pagina(
                url_final,
                resposta.text
            )

            titulo = resultado[
                "titulo"
            ]

            texto = resultado[
                "texto"
            ]

            caminho_texto = (
                DIR_PAGINAS_TEXTO
                / (
                    f"pagina_"
                    f"{self.estatisticas['paginas_visitadas']:05d}"
                    ".txt"
                )
            )

            salvar_texto(
                caminho_texto,
                texto
            )

            self.conn.execute(
                """
                INSERT OR REPLACE INTO paginas
                (
                    url,
                    url_final,
                    titulo,
                    profundidade,
                    data_coleta,
                    arquivo_html,
                    arquivo_texto,
                    sha256,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    url,
                    url_final,
                    titulo,
                    profundidade,
                    agora(),
                    str(html_original),
                    str(caminho_texto),
                    digest,
                    "coletada"
                )
            )

            self.conn.commit()

            print(
                "Título:",
                titulo
            )

            print(
                "Texto:",
                len(texto),
                "caracteres"
            )

            # Processa todos os links.
            for link in resultado[
                "links"
            ]:

                self.registrar_link(
                    url_final,
                    link
                )

                self.estatisticas[
                    "links"
                ] += 1

                link_url = link[
                    "url"
                ]

                # PDF
                if eh_pdf_url(
                    link_url
                ):

                    if (
                        eh_dominio_permitido(
                            link_url
                        )
                        or PERMITIR_PDFS_EM_TODO_DOMINIO
                    ):

                        self.processar_pdf(
                            link_url,
                            url_final
                        )

                    continue

                # Página interna relevante
                if eh_pagina_rastreavel(
                    link_url
                ):

                    self.fila.append(
                        (
                            link_url,
                            profundidade + 1
                        )
                    )

        except Exception as erro:

            self.registrar_erro(
                url,
                "HTML",
                str(erro)
            )

    # --------------------------------------------------------
    # EXECUTAR CRAWLER
    # --------------------------------------------------------

    def executar(self):

        self.fila.append(
            (
                URL_INICIAL,
                0
            )
        )

        while self.fila:

            url, profundidade = (
                self.fila.popleft()
            )

            if url in self.paginas_visitadas:
                continue

            self.processar_pagina(
                url,
                profundidade
            )

        self.estatisticas[
            "fim"
        ] = agora()

        self.gerar_arquivos_finais()

        self.conn.close()

    # --------------------------------------------------------
    # JSON
    # --------------------------------------------------------

    def gerar_json(self):

        paginas = []

        cursor = self.conn.execute(
            """
            SELECT
                id,
                url,
                url_final,
                titulo,
                profundidade,
                data_coleta,
                arquivo_html,
                arquivo_texto,
                sha256,
                status
            FROM paginas
            ORDER BY id
            """
        )

        for row in cursor.fetchall():

            paginas.append(
                {
                    "id": row[0],
                    "url": row[1],
                    "url_final": row[2],
                    "titulo": row[3],
                    "profundidade": row[4],
                    "data_coleta": row[5],
                    "arquivo_html": row[6],
                    "arquivo_texto": row[7],
                    "sha256": row[8],
                    "status": row[9],
                }
            )

        documentos = []

        cursor = self.conn.execute(
            """
            SELECT
                id,
                url,
                url_final,
                nome_arquivo,
                arquivo_pdf,
                arquivo_texto,
                titulo,
                paginas,
                tamanho_bytes,
                sha256,
                data_coleta,
                status
            FROM documentos
            ORDER BY id
            """
        )

        for row in cursor.fetchall():

            documentos.append(
                {
                    "id": row[0],
                    "url": row[1],
                    "url_final": row[2],
                    "nome_arquivo": row[3],
                    "arquivo_pdf": row[4],
                    "arquivo_texto": row[5],
                    "titulo": row[6],
                    "paginas": row[7],
                    "tamanho_bytes": row[8],
                    "sha256": row[9],
                    "data_coleta": row[10],
                    "status": row[11],
                }
            )

        links = []

        cursor = self.conn.execute(
            """
            SELECT
                id,
                pagina_origem,
                texto,
                url,
                tipo,
                interno,
                pdf
            FROM links
            ORDER BY id
            """
        )

        for row in cursor.fetchall():

            links.append(
                {
                    "id": row[0],
                    "pagina_origem": row[1],
                    "texto": row[2],
                    "url": row[3],
                    "tipo": row[4],
                    "interno": bool(row[5]),
                    "pdf": bool(row[6]),
                }
            )

        erros = []

        cursor = self.conn.execute(
            """
            SELECT
                id,
                url,
                tipo,
                mensagem,
                data
            FROM erros
            ORDER BY id
            """
        )

        for row in cursor.fetchall():

            erros.append(
                {
                    "id": row[0],
                    "url": row[1],
                    "tipo": row[2],
                    "mensagem": row[3],
                    "data": row[4],
                }
            )

        banco = {
            "projeto": "SDQ Database",
            "url_inicial": URL_INICIAL,
            "dominio": DOMINIO_PERMITIDO,
            "coleta": self.estatisticas,
            "paginas": paginas,
            "documentos": documentos,
            "links": links,
            "erros": erros,
        }

        caminho = (
            DIR_DATABASE
            / "sdq_database.json"
        )

        caminho.write_text(
            json.dumps(
                banco,
                ensure_ascii=False,
                indent=2
            ),
            encoding="utf-8"
        )

    # --------------------------------------------------------
    # CSV
    # --------------------------------------------------------

    def gerar_csv(self):

        caminho = (
            DIR_LINKS
            / "todos_os_links.csv"
        )

        with caminho.open(
            "w",
            newline="",
            encoding="utf-8-sig"
        ) as f:

            escritor = csv.writer(
                f
            )

            escritor.writerow(
                [
                    "pagina_origem",
                    "texto",
                    "url",
                    "tipo",
                    "interno",
                    "pdf",
                ]
            )

            for item in (
                self.links_encontrados.values()
            ):

                escritor.writerow(
                    [
                        item[
                            "pagina_origem"
                        ],
                        item["texto"],
                        item["url"],
                        item["tipo"],
                        item["interno"],
                        item["pdf"],
                    ]
                )

        caminho_txt = (
            DIR_LINKS
            / "todos_os_links.txt"
        )

        with caminho_txt.open(
            "w",
            encoding="utf-8"
        ) as f:

            for item in (
                self.links_encontrados.values()
            ):

                f.write(
                    f"TEXTO: "
                    f"{item['texto']}\n"
                )

                f.write(
                    f"URL: "
                    f"{item['url']}\n"
                )

                f.write(
                    f"ORIGEM: "
                    f"{item['pagina_origem']}\n"
                )

                f.write(
                    f"TIPO: "
                    f"{item['tipo']}\n"
                )

                f.write(
                    "\n"
                )

    # --------------------------------------------------------
    # RELATÓRIO HTML
    # --------------------------------------------------------

    def gerar_relatorio(self):

        documentos = list(
            self.conn.execute(
                """
                SELECT
                    nome_arquivo,
                    arquivo_pdf,
                    arquivo_texto,
                    titulo,
                    paginas,
                    tamanho_bytes,
                    url,
                    status
                FROM documentos
                ORDER BY id
                """
            )
        )

        paginas = list(
            self.conn.execute(
                """
                SELECT
                    titulo,
                    url,
                    arquivo_texto
                FROM paginas
                ORDER BY id
                """
            )
        )

        linhas_pdf = []

        for documento in documentos:

            (
                nome,
                arquivo_pdf,
                arquivo_texto,
                titulo,
                numero_paginas,
                tamanho,
                url,
                status
            ) = documento

            link_pdf = ""

            if arquivo_pdf:

                rel = Path(
                    arquivo_pdf
                ).relative_to(
                    DIR_RELATORIO.parent
                )

                link_pdf = (
                    f'<a href="../'
                    f'{html.escape(str(rel))}">'
                    f'PDF</a>'
                )

            linhas_pdf.append(
                f"""
                <tr>
                    <td>{html.escape(nome or '')}</td>
                    <td>{html.escape(titulo or '')}</td>
                    <td>{numero_paginas}</td>
                    <td>{tamanho}</td>
                    <td>{html.escape(status or '')}</td>
                    <td>
                        {link_pdf}
                        &nbsp;
                        <a href="{html.escape(url)}"
                           target="_blank">
                           origem
                        </a>
                    </td>
                </tr>
                """
            )

        linhas_paginas = []

        for titulo, url, arquivo_texto in paginas:

            linhas_paginas.append(
                f"""
                <tr>
                    <td>{html.escape(titulo or '')}</td>
                    <td>
                        <a href="{html.escape(url)}"
                           target="_blank">
                           abrir página
                        </a>
                    </td>
                </tr>
                """
            )

        relatorio = f"""
<!DOCTYPE html>

<html lang="pt-BR">

<head>

<meta charset="UTF-8">

<title>SDQ Database</title>

<style>

body {{
    font-family: Arial, sans-serif;
    margin: 30px;
    line-height: 1.5;
}}

h1 {{
    margin-bottom: 5px;
}}

.card {{
    display: inline-block;
    border: 1px solid #ddd;
    border-radius: 8px;
    padding: 15px;
    margin: 5px;
    min-width: 150px;
}}

table {{
    width: 100%;
    border-collapse: collapse;
    margin-top: 15px;
}}

th, td {{
    border: 1px solid #ddd;
    padding: 8px;
    vertical-align: top;
}}

th {{
    background: #eee;
}}

a {{
    word-break: break-all;
}}

.small {{
    color: #666;
}}

</style>

</head>

<body>

<h1>SDQ Database</h1>

<p class="small">
Coleta única realizada em:
{html.escape(self.estatisticas["fim"])}
</p>

<div class="card">
<strong>Páginas</strong><br>
{self.estatisticas["paginas_visitadas"]}
</div>

<div class="card">
<strong>Links</strong><br>
{self.estatisticas["links"]}
</div>

<div class="card">
<strong>PDFs encontrados</strong><br>
{self.estatisticas["pdfs_encontrados"]}
</div>

<div class="card">
<strong>PDFs baixados</strong><br>
{self.estatisticas["pdfs_baixados"]}
</div>

<div class="card">
<strong>Erros</strong><br>
{self.estatisticas["erros"]}
</div>

<h2>Documentos PDF</h2>

<table>

<thead>

<tr>
<th>Arquivo</th>
<th>Título</th>
<th>Páginas</th>
<th>Tamanho</th>
<th>Status</th>
<th>Acesso</th>
</tr>

</thead>

<tbody>

{"".join(linhas_pdf)}

</tbody>

</table>

<h2>Páginas coletadas</h2>

<table>

<thead>

<tr>
<th>Título</th>
<th>URL</th>
</tr>

</thead>

<tbody>

{"".join(linhas_paginas)}

</tbody>

</table>

<h2>Origem</h2>

<p>
{html.escape(URL_INICIAL)}
</p>

</body>

</html>
"""

        caminho = (
            DIR_RELATORIO
            / "indice.html"
        )

        caminho.write_text(
            relatorio,
            encoding="utf-8"
        )

    # --------------------------------------------------------
    # RESUMO
    # --------------------------------------------------------

    def gerar_resumo(self):

        caminho = (
            DIR_LOGS
            / "resumo.json"
        )

        caminho.write_text(
            json.dumps(
                self.estatisticas,
                ensure_ascii=False,
                indent=2
            ),
            encoding="utf-8"
        )

        caminho_txt = (
            DIR_LOGS
            / "resumo.txt"
        )

        texto = f"""
SDQ DATABASE
============

URL inicial:
{URL_INICIAL}

Início:
{self.estatisticas.get("inicio")}

Fim:
{self.estatisticas.get("fim")}

Páginas visitadas:
{self.estatisticas["paginas_visitadas"]}

Links encontrados:
{self.estatisticas["links"]}

PDFs encontrados:
{self.estatisticas["pdfs_encontrados"]}

PDFs baixados:
{self.estatisticas["pdfs_baixados"]}

Erros:
{self.estatisticas["erros"]}
"""

        caminho_txt.write_text(
            texto.strip(),
            encoding="utf-8"
        )

    # --------------------------------------------------------
    # ZIP
    # --------------------------------------------------------

    def criar_zip(self):

        caminho_zip = Path(
            "sdq-database-completo.zip"
        )

        if caminho_zip.exists():
            caminho_zip.unlink()

        with zipfile.ZipFile(
            caminho_zip,
            "w",
            compression=zipfile.ZIP_DEFLATED
        ) as zipf:

            for arquivo in BASE.rglob("*"):

                if arquivo.is_file():

                    zipf.write(
                        arquivo,
                        arquivo.relative_to(
                            BASE.parent
                        )
                    )

        print()
        print(
            "ZIP:",
            caminho_zip
        )

    # --------------------------------------------------------
    # FINAL
    # --------------------------------------------------------

    def gerar_arquivos_finais(self):

        self.gerar_json()

        self.gerar_csv()

        self.gerar_relatorio()

        self.gerar_resumo()

        # Fecha e reabre o banco para garantir
        # que todos os dados estejam gravados.
        self.conn.commit()

        self.criar_zip()


# ============================================================
# MAIN
# ============================================================

def main():

    print()
    print("=" * 70)
    print("SDQ DATABASE COLLECTOR")
    print("=" * 70)
    print()

    print(
        "URL inicial:"
    )

    print(
        URL_INICIAL
    )

    print()

    print(
        "Este programa realizará uma coleta única."
    )

    print(
        "Não existe agendamento automático."
    )

    print()

    criar_diretorios()

    coletor = Coletor()

    try:

        coletor.executar()

    except KeyboardInterrupt:

        print()
        print(
            "Execução interrompida."
        )

        try:
            coletor.conn.close()
        except Exception:
            pass

        sys.exit(2)

    except Exception as erro:

        print()
        print(
            "ERRO FATAL:"
        )

        print(
            str(erro)
        )

        try:
            coletor.conn.close()
        except Exception:
            pass

        sys.exit(1)

    print()
    print("=" * 70)
    print("COLETA CONCLUÍDA")
    print("=" * 70)

    for chave, valor in (
        coletor.estatisticas.items()
    ):

        print(
            f"{chave}: {valor}"
        )

    print()
    print(
        "Arquivo final:"
    )

    print(
        "sdq-database-completo.zip"
    )


if __name__ == "__main__":
    main()
