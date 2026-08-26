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


URL_INICIAL = (
    "https://www.sdqinfo.org/py/sdqinfo/b3.py"
    "?language=Portugueseqz(Brazil)"
)

HOST = "www.sdqinfo.org"

BASE = Path("dados")

for nome in [
    "html",
    "texto",
    "arquivos",
    "pdfs",
    "pdfs_texto",
    "imagens",
    "links",
    "database",
    "logs",
]:
    (BASE / nome).mkdir(
        parents=True,
        exist_ok=True
    )

session = requests.Session()

session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 10) "
        "AppleWebKit/537.36 "
        "Chrome/120 Safari/537.36"
    ),
    "Accept": "*/*",
})


# ------------------------------------------------------------
# BANCO
# ------------------------------------------------------------

db = sqlite3.connect(
    BASE / "database" / "sdq.sqlite"
)

db.executescript("""
CREATE TABLE IF NOT EXISTS paginas (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE,
    url_final TEXT,
    titulo TEXT,
    arquivo_html TEXT,
    arquivo_texto TEXT
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY,
    origem TEXT,
    texto TEXT,
    url TEXT,
    tipo TEXT,
    url_final TEXT,
    status INTEGER,
    content_type TEXT
);

CREATE TABLE IF NOT EXISTS arquivos (
    id INTEGER PRIMARY KEY,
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
    id INTEGER PRIMARY KEY,
    url TEXT,
    origem TEXT,
    erro TEXT
);
""")

db.commit()


# ------------------------------------------------------------
# FUNÇÕES BÁSICAS
# ------------------------------------------------------------

def normalizar(url, base=None):

    if base:
        url = urljoin(base, url)

    url = url.strip()

    if not url:
        return None

    parsed = urlparse(url)

    if parsed.scheme not in (
        "http",
        "https"
    ):
        return None

    return parsed._replace(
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

    return nome[:180] or "arquivo"


def hash_bytes(data):

    return hashlib.sha256(
        data
    ).hexdigest()


def tipo_resposta(response):

    ct = response.headers.get(
        "Content-Type",
        ""
    ).lower()

    inicio = response.content[:20]

    if inicio.startswith(b"%PDF"):
        return "PDF"

    if "application/pdf" in ct:
        return "PDF"

    if ct.startswith("image/"):
        return "IMAGEM"

    if (
        "text/html" in ct
        or "application/xhtml+xml" in ct
    ):
        return "HTML"

    return "OUTRO"


# ------------------------------------------------------------
# EXTRAÇÃO PROFUNDA DE LINKS
# ------------------------------------------------------------

def extrair_links(html, url):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    encontrados = []

    # A
    for tag in soup.find_all("a"):

        for atributo in [
            "href",
            "data-href",
            "data-url",
            "data-src",
            "data-link",
        ]:

            valor = tag.get(
                atributo
            )

            if not valor:
                continue

            destino = normalizar(
                valor,
                url
            )

            if destino:

                encontrados.append({
                    "texto": tag.get_text(
                        " ",
                        strip=True
                    ),
                    "url": destino,
                    "origem": url,
                    "elemento": "a",
                    "atributo": atributo,
                })

    # IMG
    for tag in soup.find_all("img"):

        for atributo in [
            "src",
            "data-src",
            "data-original",
            "data-url",
        ]:

            valor = tag.get(
                atributo
            )

            if not valor:
                continue

            destino = normalizar(
                valor,
                url
            )

            if destino:

                encontrados.append({
                    "texto": tag.get(
                        "alt",
                        ""
                    ),
                    "url": destino,
                    "origem": url,
                    "elemento": "img",
                    "atributo": atributo,
                })

    # AREA
    for tag in soup.find_all("area"):

        valor = tag.get("href")

        if valor:

            destino = normalizar(
                valor,
                url
            )

            if destino:

                encontrados.append({
                    "texto": tag.get(
                        "alt",
                        ""
                    ),
                    "url": destino,
                    "origem": url,
                    "elemento": "area",
                    "atributo": "href",
                })

    # OBJECT
    for tag in soup.find_all("object"):

        valor = tag.get("data")

        if valor:

            destino = normalizar(
                valor,
                url
            )

            if destino:

                encontrados.append({
                    "texto": "",
                    "url": destino,
                    "origem": url,
                    "elemento": "object",
                    "atributo": "data",
                })

    # EMBED
    for tag in soup.find_all("embed"):

        valor = tag.get("src")

        if valor:

            destino = normalizar(
                valor,
                url
            )

            if destino:

                encontrados.append({
                    "texto": "",
                    "url": destino,
                    "origem": url,
                    "elemento": "embed",
                    "atributo": "src",
                })

    # FORM
    for tag in soup.find_all("form"):

        valor = tag.get("action")

        if valor:

            destino = normalizar(
                valor,
                url
            )

            if destino:

                encontrados.append({
                    "texto": "",
                    "url": destino,
                    "origem": url,
                    "elemento": "form",
                    "atributo": "action",
                })

    # --------------------------------------------------------
    # URLs escondidas em atributos
    # --------------------------------------------------------

    for tag in soup.find_all(True):

        for valor in tag.attrs.values():

            if isinstance(valor, list):
                valor = " ".join(
                    str(x)
                    for x in valor
                )

            if not isinstance(
                valor,
                str
            ):
                continue

            urls = re.findall(
                r'https?://[^"\'>\s]+',
                valor
            )

            for encontrada in urls:

                destino = normalizar(
                    encontrada
                )

                if destino:

                    encontrados.append({
                        "texto": "",
                        "url": destino,
                        "origem": url,
                        "elemento": tag.name,
                        "atributo": "url",
                    })

    # --------------------------------------------------------
    # URLs dentro de scripts
    # --------------------------------------------------------

    for script in soup.find_all("script"):

        codigo = script.string or script.get_text()

        if not codigo:
            continue

        # URLs completas
        urls = re.findall(
            r'https?://[^"\'\s<>]+',
            codigo
        )

        for encontrada in urls:

            encontrada = encontrada.rstrip(
                ");,]}"
            )

            destino = normalizar(
                encontrada
            )

            if destino:

                encontrados.append({
                    "texto": "",
                    "url": destino,
                    "origem": url,
                    "elemento": "script",
                    "atributo": "url",
                })

        # caminhos relativos que pareçam arquivos
        relativos = re.findall(
            r'["\']([^"\']+\.(?:pdf|PDF|png|jpg|jpeg|gif|zip))["\']',
            codigo
        )

        for encontrada in relativos:

            destino = normalizar(
                encontrada,
                url
            )

            if destino:

                encontrados.append({
                    "texto": "",
                    "url": destino,
                    "origem": url,
                    "elemento": "script",
                    "atributo": "arquivo",
                })

    # --------------------------------------------------------
    # DEDUPLICAR
    # --------------------------------------------------------

    resultado = []
    vistos = set()

    for item in encontrados:

        chave = (
            item["url"],
            item["texto"],
        )

        if chave in vistos:
            continue

        vistos.add(chave)

        resultado.append(item)

    return resultado


# ------------------------------------------------------------
# SALVAR LINK
# ------------------------------------------------------------

def registrar_link(
    item,
    tipo,
    response
):

    db.execute(
        """
        INSERT INTO links
        (
            origem,
            texto,
            url,
            tipo,
            url_final,
            status,
            content_type
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["origem"],
            item["texto"],
            item["url"],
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


# ------------------------------------------------------------
# SALVAR ARQUIVO
# ------------------------------------------------------------

def salvar_arquivo(
    response,
    url,
    origem,
    tipo
):

    data = response.content

    digest = hash_bytes(data)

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
        return

    caminho_url = urlparse(
        response.url
    ).path

    nome = Path(
        unquote(caminho_url)
    ).name

    nome = nome_seguro(nome)

    if not nome:
        nome = f"arquivo_{digest[:12]}"

    if tipo == "PDF":

        if not nome.lower().endswith(
            ".pdf"
        ):
            nome += ".pdf"

        pasta = BASE / "pdfs"

    elif tipo == "IMAGEM":

        pasta = BASE / "imagens"

    else:

        pasta = BASE / "arquivos"

    caminho = pasta / nome

    n = 2

    while caminho.exists():

        caminho = (
            pasta
            / (
                Path(nome).stem
                + "_"
                + str(n)
                + Path(nome).suffix
            )
        )

        n += 1

    caminho.write_bytes(data)

    texto_path = ""

    # PDF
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

            db.execute(
                """
                INSERT INTO erros
                (url, origem, erro)
                VALUES (?, ?, ?)
                """,
                (
                    url,
                    origem,
                    f"PDF: {erro}"
                )
            )

        texto_path.write_text(
            texto,
            encoding="utf-8"
        )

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
        f"    >>> {tipo} SALVO: {caminho}"
    )


# ------------------------------------------------------------
# PROCESSAR PÁGINA
# ------------------------------------------------------------

def processar(url):

    print()
    print("=" * 70)
    print("ABRINDO:")
    print(url)
    print("=" * 70)

    response = session.get(
        url,
        timeout=60,
        allow_redirects=True
    )

    response.raise_for_status()

    tipo = tipo_resposta(
        response
    )

    if tipo != "HTML":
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

    text_path = (
        BASE
        / "texto"
        / f"pagina_{numero:04d}.txt"
    )

    html_path.write_text(
        html,
        encoding="utf-8"
    )

    text_path.write_text(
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
            str(text_path)
        )
    )

    db.commit()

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

        print(
            "  ",
            item["texto"][:50],
            "=>",
            destino
        )

        try:

            r = session.get(
                destino,
                timeout=60,
                allow_redirects=True
            )

            tipo = tipo_resposta(r)

            registrar_link(
                item,
                tipo,
                r
            )

            print(
                "       TIPO:",
                tipo,
                "|",
                r.status_code,
                "|",
                r.headers.get(
                    "Content-Type",
                    ""
                )
            )

            if tipo in (
                "PDF",
                "IMAGEM",
                "OUTRO"
            ):

                salvar_arquivo(
                    r,
                    destino,
                    url,
                    tipo
                )

            elif tipo == "HTML":

                final = normalizar(
                    r.url
                )

                p = urlparse(
                    final
                )

                if (
                    p.netloc.lower()
                    == HOST
                    and p.path.startswith(
                        "/py/sdqinfo/"
                    )
                ):

                    novas_paginas.append(
                        final
                    )

        except Exception as erro:

            print(
                "       ERRO:",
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
                    url,
                    str(erro)
                )
            )

            db.commit()

    return novas_paginas


# ------------------------------------------------------------
# CRAWLER
# ------------------------------------------------------------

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

        novas = processar(
            url
        )

        for nova in novas:

            if nova not in visitadas:
                fila.append(nova)

    except Exception as erro:

        print(
            "ERRO:",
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
                url,
                str(erro)
            )
        )

        db.commit()


# ------------------------------------------------------------
# CSV
# ------------------------------------------------------------

csv_path = (
    BASE
    / "links"
    / "todos_os_links.csv"
)

with csv_path.open(
    "w",
    newline="",
    encoding="utf-8-sig"
) as f:

    writer = csv.writer(f)

    writer.writerow([
        "origem",
        "texto",
        "url",
        "tipo",
        "url_final",
        "status",
        "content_type"
    ])

    for row in db.execute(
        """
        SELECT
            origem,
            texto,
            url,
            tipo,
            url_final,
            status,
            content_type
        FROM links
        """
    ):

        writer.writerow(row)


# ------------------------------------------------------------
# RESUMO
# ------------------------------------------------------------

q_paginas = db.execute(
    "SELECT COUNT(*) FROM paginas"
).fetchone()[0]

q_links = db.execute(
    "SELECT COUNT(*) FROM links"
).fetchone()[0]

q_pdfs = db.execute(
    """
    SELECT COUNT(*)
    FROM arquivos
    WHERE tipo = 'PDF'
    """
).fetchone()[0]

q_imagens = db.execute(
    """
    SELECT COUNT(*)
    FROM arquivos
    WHERE tipo = 'IMAGEM'
    """
).fetchone()[0]

q_erros = db.execute(
    "SELECT COUNT(*) FROM erros"
).fetchone()[0]


resumo = f"""
SDQ DATABASE — COLETA ÚNICA

URL inicial:
{URL_INICIAL}

Páginas:
{q_paginas}

Links:
{q_links}

PDFs:
{q_pdfs}

Imagens:
{q_imagens}

Erros:
{q_erros}
""".strip()


(
    BASE
    / "logs"
    / "resumo.txt"
).write_text(
    resumo,
    encoding="utf-8"
)


# ------------------------------------------------------------
# JSON
# ------------------------------------------------------------

(
    BASE
    / "database"
    / "resumo.json"
).write_text(
    json.dumps(
        {
            "url_inicial": URL_INICIAL,
            "paginas": q_paginas,
            "links": q_links,
            "pdfs": q_pdfs,
            "imagens": q_imagens,
            "erros": q_erros,
        },
        ensure_
