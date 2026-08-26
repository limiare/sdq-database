import csv
import hashlib
import json
import re
import sqlite3
import zipfile
from collections import deque
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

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

DOMINIO = "www.sdqinfo.org"

BASE = Path("dados")

PASTAS = [
    "html",
    "texto",
    "arquivos",
    "pdfs",
    "pdfs_texto",
    "imagens",
    "links",
    "database",
    "logs",
]

for nome in PASTAS:
    (BASE / nome).mkdir(
        parents=True,
        exist_ok=True
    )


# ============================================================
# HTTP
# ============================================================

session = requests.Session()

session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 "
        "(Linux; Android 10) "
        "AppleWebKit/537.36 "
        "(KHTML, like Gecko) "
        "Chrome/120 Safari/537.36"
    ),
    "Accept": "*/*",
})


# ============================================================
# BANCO DE DADOS
# ============================================================

db = sqlite3.connect(
    BASE / "database" / "sdq.sqlite"
)

db.executescript(
    """
    CREATE TABLE IF NOT EXISTS paginas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT UNIQUE,
        url_final TEXT,
        titulo TEXT,
        arquivo_html TEXT,
        arquivo_texto TEXT
    );

    CREATE TABLE IF NOT EXISTS links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        origem TEXT,
        texto TEXT,
        url TEXT,
        elemento TEXT,
        atributo TEXT,
        tipo TEXT,
        url_final TEXT,
        status INTEGER,
        content_type TEXT
    );

    CREATE TABLE IF NOT EXISTS arquivos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT,
        url_final TEXT,
        origem TEXT,
        tipo TEXT,
        nome TEXT,
        arquivo TEXT,
        tamanho INTEGER,
        sha256 TEXT
    );

    CREATE TABLE IF NOT EXISTS erros (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT,
        origem TEXT,
        erro TEXT
    );
    """
)

db.commit()


# ============================================================
# FUNÇÕES AUXILIARES
# ============================================================

def normalizar_url(valor, base=None):

    if not valor:
        return None

    valor = str(valor).strip()

    if not valor:
        return None

    # Remove javascript:
    if valor.lower().startswith("javascript:"):
        return None

    if base:
        valor = urljoin(base, valor)

    try:
        partes = urlparse(valor)
    except Exception:
        return None

    if partes.scheme not in ("http", "https"):
        return None

    return partes._replace(
        fragment=""
    ).geturl()


def nome_seguro(nome):

    nome = unquote(nome)

    nome = re.sub(
        r"[^\w.\-]+",
        "_",
        nome,
        flags=re.UNICODE
    )

    nome = nome.strip("._")

    if not nome:
        nome = "arquivo"

    return nome[:180]


def calcular_sha256(data):

    return hashlib.sha256(data).hexdigest()


def identificar_tipo(response):

    content_type = response.headers.get(
        "Content-Type",
        ""
    ).lower()

    inicio = response.content[:20]

    # PDF pelo conteúdo real
    if inicio.startswith(b"%PDF"):
        return "PDF"

    # PDF pelo cabeçalho
    if "application/pdf" in content_type:
        return "PDF"

    if content_type.startswith("image/"):
        return "IMAGEM"

    if (
        "text/html" in content_type
        or "application/xhtml+xml" in content_type
    ):
        return "HTML"

    return "OUTRO"


def mesmo_dominio(url):

    try:
        host = urlparse(url).netloc.lower()
        return host == DOMINIO
    except Exception:
        return False


# ============================================================
# EXTRAÇÃO DE URLS
# ============================================================

def adicionar_link(lista, vistos, valor, base, texto, elemento, atributo):

    destino = normalizar_url(
        valor,
        base
    )

    if not destino:
        return

    chave = (
        destino,
        texto,
        elemento,
        atributo
    )

    if chave in vistos:
        return

    vistos.add(chave)

    lista.append({
        "texto": texto,
        "url": destino,
        "elemento": elemento,
        "atributo": atributo,
    })


def extrair_links(html, pagina):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    encontrados = []
    vistos = set()

    # --------------------------------------------------------
    # TAG <a>
    # --------------------------------------------------------

    for tag in soup.find_all("a"):

        texto = tag.get_text(
            " ",
            strip=True
        )

        for atributo in [
            "href",
            "data-href",
            "data-url",
            "data-link",
            "data-src",
        ]:

            valor = tag.get(
                atributo
            )

            adicionar_link(
                encontrados,
                vistos,
                valor,
                pagina,
                texto,
                "a",
                atributo
            )

    # --------------------------------------------------------
    # IMAGENS
    # --------------------------------------------------------

    for tag in soup.find_all("img"):

        texto = tag.get(
            "alt",
            ""
        )

        for atributo in [
            "src",
            "data-src",
            "data-original",
            "data-url",
            "data-href",
        ]:

            valor = tag.get(
                atributo
            )

            adicionar_link(
                encontrados,
                vistos,
                valor,
                pagina,
                texto,
                "img",
                atributo
            )

    # --------------------------------------------------------
    # AREA
    # --------------------------------------------------------

    for tag in soup.find_all("area"):

        adicionar_link(
            encontrados,
            vistos,
            tag.get("href"),
            pagina,
            tag.get("alt", ""),
            "area",
            "href"
        )

    # --------------------------------------------------------
    # OBJECT
    # --------------------------------------------------------

    for tag in soup.find_all("object"):

        adicionar_link(
            encontrados,
            vistos,
            tag.get("data"),
            pagina,
            "",
            "object",
            "data"
        )

    # --------------------------------------------------------
    # EMBED
    # --------------------------------------------------------

    for tag in soup.find_all("embed"):

        adicionar_link(
            encontrados,
            vistos,
            tag.get("src"),
            pagina,
            "",
            "embed",
            "src"
        )

    # --------------------------------------------------------
    # FORM
    # --------------------------------------------------------

    for tag in soup.find_all("form"):

        adicionar_link(
            encontrados,
            vistos,
            tag.get("action"),
            pagina,
            "",
            "form",
            "action"
        )

    # --------------------------------------------------------
    # TODOS OS ATRIBUTOS
    # --------------------------------------------------------

    for tag in soup.find_all(True):

        for atributo, valor in tag.attrs.items():

            if isinstance(valor, list):
                valor = " ".join(
                    str(x)
                    for x in valor
                )

            if not isinstance(valor, str):
                continue

            # URLs completas
            urls = re.findall(
                r'https?://[^\s"\'<>]+',
                valor
            )

            for encontrado in urls:

                encontrado = encontrado.rstrip(
                    ".,;)]}"
                )

                adicionar_link(
                    encontrados,
                    vistos,
                    encontrado,
                    pagina,
                    tag.get_text(
                        " ",
                        strip=True
                    )[:200],
                    tag.name,
                    atributo
                )

            # Arquivos relativos
            arquivos = re.findall(
                r'(?:"|\')([^"\']+\.(?:pdf|PDF|zip|ZIP|png|PNG|jpg|JPG|jpeg|JPEG))(?:"|\')',
                valor
            )

            for encontrado in arquivos:

                adicionar_link(
                    encontrados,
                    vistos,
                    encontrado,
                    pagina,
                    "",
                    tag.name,
                    atributo
                )

    # --------------------------------------------------------
    # JAVASCRIPT
    # --------------------------------------------------------

    for script in soup.find_all("script"):

        codigo = script.get_text()

        if not codigo:
            continue

        # URLs completas
        urls = re.findall(
            r'https?://[^\s"\'<>]+',
            codigo
        )

        for encontrado in urls:

            encontrado = encontrado.rstrip(
                ".,;)]}"
            )

            adicionar_link(
                encontrados,
                vistos,
                encontrado,
                pagina,
                "",
                "script",
                "url"
            )

        # PDFs e outros arquivos relativos
        arquivos = re.findall(
            r'["\']([^"\']+\.(?:pdf|PDF|zip|ZIP|png|PNG|jpg|JPG|jpeg|JPEG))["\']',
            codigo
        )

        for encontrado in arquivos:

            adicionar_link(
                encontrados,
                vistos,
                encontrado,
                pagina,
                "",
                "script",
                "arquivo"
            )

    return encontrados


# ============================================================
# REGISTRAR LINK
# ============================================================

def registrar_link(item, response, tipo):

    db.execute(
        """
        INSERT INTO links
        (
            origem,
            texto,
            url,
            elemento,
            atributo,
            tipo,
            url_final,
            status,
            content_type
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["origem"],
            item["texto"],
            item["url"],
            item["elemento"],
            item["atributo"],
            tipo,
            response.url,
            response.status_code,
            response.headers.get(
                "Content-Type",
                ""
            )
        )
    )

    db.commit()


# ============================================================
# SALVAR ARQUIVO
# ============================================================

def salvar_arquivo(
    response,
    url,
    origem,
    tipo
):

    data = response.content

    digest = calcular_sha256(data)

    # Não salvar conteúdo duplicado
    existente = db.execute(
        """
        SELECT arquivo
        FROM arquivos
        WHERE sha256 = ?
        LIMIT 1
        """,
        (digest,)
    ).fetchone()

    if existente:
        print(
            "       DUPLICADO:",
            existente[0]
        )
        return

    caminho_url = urlparse(
        response.url
    ).path

    nome = Path(
        unquote(caminho_url)
    ).name

    nome = nome_seguro(nome)

    if tipo == "PDF":

        if not nome.lower().endswith(".pdf"):
            nome += ".pdf"

        pasta = BASE / "pdfs"

    elif tipo == "IMAGEM":

        pasta = BASE / "imagens"

    else:

        pasta = BASE / "arquivos"

    caminho = pasta / nome

    contador = 2

    while caminho.exists():

        caminho = (
            pasta
            / (
                Path(nome).stem
                + "_"
                + str(contador)
                + Path(nome).suffix
            )
        )

        contador += 1

    caminho.write_bytes(data)

    # --------------------------------------------------------
    # EXTRAÇÃO DE TEXTO DO PDF
    # --------------------------------------------------------

    if tipo == "PDF":

        texto_path = (
            BASE
            / "pdfs_texto"
            / f"{caminho.stem}.txt"
        )

        texto = ""

        try:

            reader = PdfReader(
                str(caminho)
            )

            partes = []

            for numero, pagina in enumerate(
                reader.pages,
                start=1
            ):

                conteudo = (
                    pagina.extract_text()
                    or ""
                )

                partes.append(
                    "=== PÁGINA "
                    + str(numero)
                    + " ===\n"
                    + conteudo
                )

            texto = "\n\n".join(
                partes
            )

        except Exception as erro:

            print(
                "       ERRO LENDO PDF:",
                erro
            )

            db.execute(
                """
                INSERT INTO erros
                (url, origem, erro)
                VALUES (?, ?, ?)
                """,
                (
                    url,
                    origem,
                    "PDF: " + str(erro)
                )
            )

            db.commit()

        texto_path.write_text(
            texto,
            encoding="utf-8"
        )

    # --------------------------------------------------------
    # REGISTRAR
    # --------------------------------------------------------

    db.execute(
        """
        INSERT INTO arquivos
        (
            url,
            url_final,
            origem,
            tipo,
            nome,
            arquivo,
            tamanho,
            sha256
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            url,
            response.url,
            origem,
            tipo,
            nome,
            str(caminho),
            len(data),
            digest
        )
    )

    db.commit()

    print(
        "       >>> SALVO:",
        tipo,
        caminho
    )


# ============================================================
# PROCESSAR PÁGINA
# ============================================================

def processar_pagina(url):

    print()
    print("=" * 70)
    print("PÁGINA:")
    print(url)
    print("=" * 70)

    response = session.get(
        url,
        timeout=60,
        allow_redirects=True
    )

    response.raise_for_status()

    tipo = identificar_tipo(
        response
    )

    if tipo != "HTML":

        print(
            "Resposta não HTML:",
            tipo
        )

        return []

    html = response.text

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    titulo = ""

    if soup.title:

        titulo = soup.title.get_text(
            " ",
            strip=True
        )

    # --------------------------------------------------------
    # SALVAR HTML
    # --------------------------------------------------------

    numero = (
        db.execute(
            "SELECT COUNT(*) FROM paginas"
        ).fetchone()[0]
        + 1
    )

    html_path = (
        BASE
        / "html"
        / f"pagina_{numero:04d}.html"
    )

    texto_path = (
        BASE
        / "texto"
        / f"pagina_{numero:04d}.txt"
    )

    html_path.write_text(
        html,
        encoding="utf-8"
    )

    texto_path.write_text(
        soup.get_text(
            "\n",
            strip=True
        ),
        encoding="utf-8"
    )

    db.execute(
        """
        INSERT OR IGNORE INTO paginas
        (
            url,
            url_final,
            titulo,
            arquivo_html,
            arquivo_texto
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            url,
            response.url,
            titulo,
            str(html_path),
            str(texto_path)
        )
    )

    db.commit()

    # --------------------------------------------------------
    # LINKS
    # --------------------------------------------------------

    links = extrair_links(
        html,
        response.url
    )

    print(
        "LINKS ENCONTRADOS:",
        len(links)
    )

    novas_paginas = []

    for item in links:

        destino = item["url"]

        print()
        print(
            "  LINK:",
            item["texto"][:80]
        )

        print(
            "  URL:",
            destino
        )

        try:

            r = session.get(
                destino,
                timeout=60,
                allow_redirects=True
            )

            tipo_destino = identificar_tipo(
                r
            )

            print(
                "  STATUS:",
                r.status_code
            )

            print(
                "  CONTENT-TYPE:",
                r.headers.get(
                    "Content-Type",
                    ""
                )
            )

            print(
                "  TIPO:",
                tipo_destino
            )

            registrar_link(
                {
                    "origem": response.url,
                    "texto": item["texto"],
                    "url": destino,
                    "elemento": item["elemento"],
                    "atributo": item["atributo"],
                },
                r,
                tipo_destino
            )

            # Arquivo
            if tipo_destino in (
                "PDF",
                "IMAGEM",
                "OUTRO"
            ):

                salvar_arquivo(
                    r,
                    destino,
                    response.url,
                    tipo_destino
                )

            # Página HTML
            elif tipo_destino == "HTML":

                final = normalizar_url(
                    r.url
                )

                if final and mesmo_dominio(
                    final
                ):

                    caminho = urlparse(
                        final
                    ).path

                    if caminho.startswith(
                        "/py/sdqinfo/"
                    ):

                        novas_paginas.append(
                            final
                        )

        except Exception as erro:

            print(
                "  ERRO:",
                erro
            )

            db.execute(
                """
                INSERT INTO erros
                (url, origem, erro)
                VALUES (?, ?, ?)
                """,
                (
                    destino,
                    response.url,
                    str(erro)
                )
            )

            db.commit()

    return novas_paginas


# ============================================================
# CRAWLER
# ============================================================

fila = deque(
    [URL_INICIAL]
)

visitadas = set()

while fila:

    url = fila.popleft()

    if url in visitadas:
        continue

    visitadas.add(url)

    try:

        novas = processar_pagina(
            url
        )

        for nova in novas:

            if nova not in visitadas:

                fila.append(
                    nova
                )

    except Exception a
