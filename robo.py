import csv
import hashlib
import json
import re
import sqlite3
import zipfile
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

BASE = Path("dados")

PASTA_HTML = BASE / "html"
PASTA_PDFS = BASE / "pdfs"
PASTA_TEXTOS = BASE / "textos"
PASTA_ARQUIVOS = BASE / "arquivos"
PASTA_DEBUG = BASE / "debug"
PASTA_LINKS = BASE / "links"
PASTA_DB = BASE / "database"

for pasta in [
    PASTA_HTML,
    PASTA_PDFS,
    PASTA_TEXTOS,
    PASTA_ARQUIVOS,
    PASTA_DEBUG,
    PASTA_LINKS,
    PASTA_DB,
]:
    pasta.mkdir(
        parents=True,
        exist_ok=True
    )


# ============================================================
# SESSÃO HTTP
# ============================================================

session = requests.Session()

session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": (
        "pt-BR,pt;q=0.9,en;q=0.8"
    ),
})


# ============================================================
# BANCO DE DADOS
# ============================================================

db = sqlite3.connect(
    PASTA_DB / "sdq.sqlite"
)

db.execute("""
CREATE TABLE IF NOT EXISTS paginas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE,
    url_final TEXT,
    status INTEGER,
    content_type TEXT,
    titulo TEXT,
    arquivo TEXT
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    origem TEXT,
    texto TEXT,
    url TEXT,
    tipo_descoberta TEXT,
    status INTEGER,
    content_type TEXT,
    url_final TEXT,
    primeiros_bytes TEXT
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS arquivos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    url_final TEXT,
    tipo TEXT,
    nome TEXT,
    arquivo TEXT,
    tamanho INTEGER,
    sha256 TEXT
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS erros (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    erro TEXT
)
""")

db.commit()


# ============================================================
# FUNÇÕES AUXILIARES
# ============================================================

def normalizar_url(valor, base):

    if not valor:
        return None

    valor = str(valor).strip()

    if not valor:
        return None

    if valor.startswith("#"):
        return None

    if valor.lower().startswith("javascript:"):
        return None

    try:
        valor = urljoin(
            base,
            valor
        )

        partes = urlparse(
            valor
        )

        if partes.scheme not in (
            "http",
            "https"
        ):
            return None

        return partes._replace(
            fragment=""
        ).geturl()

    except Exception:
        return None


def nome_seguro(nome):

    nome = unquote(
        str(nome)
    )

    nome = re.sub(
        r"[^\w.\-]+",
        "_",
        nome,
        flags=re.UNICODE
    )

    nome = nome.strip(
        "._"
    )

    if not nome:
        nome = "arquivo"

    return nome[:180]


def calcular_sha256(data):

    return hashlib.sha256(
        data
    ).hexdigest()


def primeiros_bytes(data):

    return data[:32].hex()


def identificar_tipo(response):

    content_type = (
        response.headers
        .get(
            "Content-Type",
            ""
        )
        .lower()
    )

    inicio = response.content[:32]

    # PDF verdadeiro
    if inicio.startswith(
        b"%PDF"
    ):
        return "PDF"

    # ZIP
    if inicio.startswith(
        b"PK"
    ):
        return "ZIP"

    # PNG
    if inicio.startswith(
        b"\x89PNG"
    ):
        return "IMAGEM"

    # JPEG
    if inicio.startswith(
        b"\xff\xd8\xff"
    ):
        return "IMAGEM"

    # GIF
    if inicio.startswith(
        b"GIF8"
    ):
        return "IMAGEM"

    # RIFF / WEBP
    if inicio.startswith(
        b"RIFF"
    ):
        return "IMAGEM"

    if "application/pdf" in content_type:
        return "PDF"

    if content_type.startswith(
        "image/"
    ):
        return "IMAGEM"

    if (
        "text/html" in content_type
        or
        "application/xhtml+xml"
        in content_type
    ):
        return "HTML"

    return "OUTRO"


def salvar_debug(url, response):

    digest = calcular_sha256(
        response.content
    )

    arquivo = (
        PASTA_DEBUG
        / (
            digest
            + ".bin"
        )
    )

    arquivo.write_bytes(
        response.content
    )

    return arquivo


# ============================================================
# DESCOBRIR URLS
# ============================================================

def descobrir_candidatos(
    html,
    base
):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    candidatos = []
    vistos = set()

    def adicionar(
        valor,
        texto,
        metodo
    ):

        destino = normalizar_url(
            valor,
            base
        )

        if not destino:
            return

        if destino in vistos:
            return

        vistos.add(
            destino
        )

        candidatos.append({
            "url": destino,
            "texto": texto.strip(),
            "metodo": metodo
        })

    # --------------------------------------------------------
    # TODOS OS ELEMENTOS E ATRIBUTOS
    # --------------------------------------------------------

    for tag in soup.find_all(True):

        texto = tag.get_text(
            " ",
            strip=True
        )

        for atributo, valor in (
            tag.attrs.items()
        ):

            if isinstance(
                valor,
                list
            ):

                valor = " ".join(
                    str(x)
                    for x in valor
                )

            if not isinstance(
                valor,
                str
            ):
                continue

            adicionar(
                valor,
                texto,
                (
                    "atributo:"
                    + tag.name
                    + ":"
                    + atributo
                )
            )

    # --------------------------------------------------------
    # URLS ABSOLUTAS ESCRITAS NO HTML
    # --------------------------------------------------------

    for valor in re.findall(
        r'https?://[^"\'<>\s]+',
        html
    ):

        valor = valor.rstrip(
            ".,;)]}"
        )

        adicionar(
            valor,
            "",
            "regex_url"
        )

    # --------------------------------------------------------
    # ARQUIVOS ESCRITOS NO HTML
    # --------------------------------------------------------

    padrao = (
        r'["\']'
        r'([^"\']+\.(?:'
        r'pdf|PDF|'
        r'doc|DOC|'
        r'docx|DOCX|'
        r'zip|ZIP|'
        r'png|PNG|'
        r'jpg|JPG|'
        r'jpeg|JPEG|'
        r'gif|GIF'
        r'))'
        r'["\']'
    )

    for valor in re.findall(
        padrao,
        html
    ):

        adicionar(
            valor,
            "",
            "regex_arquivo"
        )

    return candidatos


# ============================================================
# EXTRAIR INFORMAÇÕES TEXTUAIS DA PÁGINA
# ============================================================

def extrair_texto_completo(
    html
):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    for tag in soup([
        "script",
        "style",
        "noscript"
    ]):

        tag.decompose()

    return soup.get_text(
        "\n",
        strip=True
    )


def extrair_itens_sdq(
    html
):

    texto = extrair_texto_completo(
        html
    )

    linhas = []

    for linha in texto.splitlines():

        linha = linha.strip()

        if linha:
            linhas.append(
                linha
            )

    return list(
        dict.fromkeys(
            linhas
        )
    )


# ============================================================
# SALVAR PDF
# ============================================================

def salvar_pdf(
    response,
    url
):

    data = response.content

    digest = calcular_sha256(
        data
    )

    existente = db.execute(
        """
        SELECT arquivo
        FROM arquivos
        WHERE sha256 = ?
        AND tipo = 'PDF'
        LIMIT 1
        """,
        (
            digest,
        )
    ).fetchone()

    if existente:

        print(
            "PDF DUPLICADO:",
            existente[0]
        )

        return existente[0]

    caminho = urlparse(
        response.url
    ).path

    nome = Path(
        unquote(caminho)
    ).name

    nome = nome_seguro(
        nome
    )

    if not nome.lower().endswith(
        ".pdf"
    ):

        nome += ".pdf"

    destino = (
        PASTA_PDFS
        / nome
    )

    contador = 2

    while destino.exists():

        destino = (
            PASTA_PDFS
            / (
                Path(nome).stem
                + "_"
                + str(contador)
                + ".pdf"
            )
        )

        contador += 1

    destino.write_bytes(
        data
    )

    print(
        "PDF SALVO:",
        destino
    )

    # --------------------------------------------------------
    # EXTRAIR TEXTO
    # --------------------------------------------------------

    texto = ""

    try:

        leitor = PdfReader(
            str(destino)
        )

        partes = []

        for numero, pagina in enumerate(
            leitor.pages,
            1
        ):

            partes.append(
                "=== PÁGINA "
                + str(numero)
                + " ===\n"
                + (
                    pagina.extract_text()
                    or ""
                )
            )

        texto = "\n\n".join(
            partes
        )

    except Exception as erro:

        texto = (
            "ERRO AO EXTRAIR TEXTO:\n"
            + str(erro)
        )

    texto_path = (
        PASTA_TEXTOS
        / (
            destino.stem
            + ".txt"
        )
    )

    texto_path.write_text(
        texto,
        encoding="utf-8"
    )

    # --------------------------------------------------------
    # BANCO
    # --------------------------------------------------------

    db.execute(
        """
        INSERT INTO arquivos
        (
            url,
            url_final,
            tipo,
            nome,
            arquivo,
            tamanho,
            sha256
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            url,
            response.url,
            "PDF",
            destino.name,
            str(destino),
            len(data),
            digest
        )
    )

    db.commit()

    return str(
        destino
    )


# ============================================================
# INÍCIO DA COLETA
# ============================================================

print()
print("=" * 70)
print("COLETA ÚNICA DO SDQ")
print("=" * 70)
print()
print(
    "URL INICIAL:"
)
print(
    URL_INICIAL
)
print()


# ============================================================
# ACESSAR PÁGINA
# ============================================================

try:

    response = session.get(
        URL_INICIAL,
        timeout=60,
        allow_redirects=True
    )

    print(
        "STATUS:",
        response.status_code
    )

    print(
        "URL FINAL:",
        response.url
    )

    print(
        "CONTENT-TYPE:",
        response.headers.get(
            "Content-Type",
            ""
        )
    )

    print(
        "TAMANHO:",
        len(response.content)
    )

    print(
        "PRIMEIROS BYTES:",
        primeiros_bytes(
            response.content
        )
    )

    response.raise_for_status()

except Exception as erro:

    print()
    print(
        "ERRO AO ACESSAR A PÁGINA:"
    )

    print(
        erro
    )

    db.execute(
        """
        INSERT INTO erros
        (
            url,
            erro
        )
        VALUES (?, ?)
        """,
        (
            URL_INICIAL,
            str(erro)
        )
    )

    db.commit()
    db.close()

    raise SystemExit(1)


# ============================================================
# SALVAR HTML ORIGINAL
# ============================================================

html = response.text

html_path = (
    PASTA_HTML
    / "pagina_inicial.html"
)

html_path.write_text(
    html,
    encoding="utf-8"
)

print()
print(
    "HTML SALVO:"
)
print(
    html_path
)


# ============================================================
# TÍTULO
# ============================================================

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


# ============================================================
# REGISTRAR PÁGINA NO BANCO
# ============================================================

db.execute(
    """
    INSERT OR REPLACE INTO paginas
    (
        url,
        url_final,
        status,
        content_type,
        titulo,
        arquivo
    )
    VALUES (?, ?, ?, ?, ?, ?)
    """,
    (
        URL_INICIAL,
        response.url,
        response.status_code,
        response.headers.get(
            "Content-Type",
            ""
        ),
        titulo,
        str(html_path)
    )
)

db.commit()


# ============================================================
# SALVAR TEXTO COMPLETO DA PÁGINA
# ============================================================

texto_pagina = extrair_texto_completo(
    html
)

texto_pagina_path = (
    BASE
    / "pagina_inicial.txt"
)

texto_pagina_path.write_text(
    texto_pagina,
    encoding="utf-8"
)


# ============================================================
# IDENTIFICAR ITENS
# ============================================================

itens = extrair_itens_sdq(
    html
)

print()
print(
    "LINHAS/TEXTOS IDENTIFICADOS:",
    len(itens)
)

for numero, item in enumerate(
    itens,
    1
):

    print(
        str(numero)
        + ".",
        item
    )


# ============================================================
# DESCOBRIR CANDIDATOS
# ============================================================

candidatos = descobrir_candidatos(
    html,
    response.url
)

print()
print(
    "CANDIDATOS DE URL:",
    len(candidatos)
)


# ============================================================
# CSV
# ============================================================

csv_path = (
    PASTA_LINKS
    / "todos_os_links.csv"
)

with csv_path.open(
    "w",
    newline="",
    encoding="utf-8-sig"
) as arquivo:

    writer = csv.writer(
        arquivo
    )

    writer.writerow([
        "texto",
        "url",
        "metodo",
        "status",
        "tipo",
        "content_type",
        "url_final",
        "primeiros_bytes"
    ])

    # --------------------------------------------------------
    # TESTAR CADA CANDIDATO
    # --------------------------------------------------------

    for numero, candidato in enumerate(
        candidatos,
        1
    ):

        url = candidato["url"]

        print()
        print(
            "-" * 70
        )

        print(
            "["
            + str(numero)
            + "/"
            + str(len(candidatos))
            + "]"
        )

        print(
            "URL:",
            url
        )

        try:

            r = session.get(
                url,
                timeout=60,
                allow_redirects=True
            )

            tipo = identificar_tipo(
                r
            )

            bytes_hex = primeiros_bytes(
                r.content
            )

            print(
                "STATUS:",
                r.status_code
            )

            print(
                "CONTENT-TYPE:",
                r.headers.get(
                    "Content-Type",
                    ""
                )
            )

            print(
                "TIPO:",
                tipo
            )

            print(
                "PRIMEIROS BYTES:",
                bytes_hex
            )

            writer.writerow([
                candidato["texto"],
                url,
                candidato["metodo"],
                r.status_code,
                tipo,
                r.headers.get(
                    "Content-Type",
                    ""
                ),
                r.url,
                bytes_hex
            ])

            db.execute(
                """
                INSERT INTO links
                (
                    origem,
                    texto,
                    url,
                    tipo_descoberta,
                    status,
                    content_type,
                    url_final,
                    primeiros_bytes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    response.url,
                    candidato["texto"],
                    url,
                    candidato["metodo"],
                    r.status_code,
                    r.headers.get(
                        "Content-Type",
                        ""
                    ),
                    r.url,
                    bytes_hex
                )
            )

            db.commit()

            # ------------------------------------------------
            # PDF
            # ------------------------------------------------

            if tipo == "PDF":

                salvar_pdf(
                    r,
                    url
                )

            # ------------------------------------------------
            # OUTROS ARQUIVOS
            # ------------------------------------------------

            elif tipo in (
                "ZIP",
                "IMAGEM",
                "OUTRO"
            ):

                debug = salvar_debug(
                    url,
                    r
                )

                print(
                    "RESPOSTA SALVA:",
                    debug
                )

            # ------------------------------------------------
            # HTML
            # ------------------------------------------------

            elif tipo == "HTML":

                digest = calcular_sha256(
                    r.content
                )

                arquivo_html = (
                    PASTA_DEBUG
                    / (
                        digest
                        + ".html"
                    )
                )

                arquivo_html.write_text(
                    r.text,
                    encoding="utf-8"
                )

                print(
                    "HTML DE DESTINO SALVO:",
                    arquivo_html
                )

        except Exception as erro:

            print(
                "ERRO:",
                erro
            )

            db.execute(
                """
                INSERT INTO erros
                (
                    url,
                    erro
                )
                VALUES (?, ?)
                """,
                (
                    url,
                    str(erro)
                )
            )

            db.commit()


# ============================================================
# PROCURAR REFERÊNCIAS .PD
