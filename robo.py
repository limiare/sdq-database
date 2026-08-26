import csv
import hashlib
import json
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

DOMINIO = "www.sdqinfo.org"

HEADERS = {
    "User-Agent": "Mozilla/5.0 SDQ-Database-Collector/1.0"
}

BASE = Path("dados")

HTML_DIR = BASE / "html"
TEXT_DIR = BASE / "texto"
PDF_DIR = BASE / "pdfs"
PDF_TEXT_DIR = BASE / "pdfs_texto"
LINK_DIR = BASE / "links"
DB_DIR = BASE / "database"
LOG_DIR = BASE / "logs"

for pasta in [
    HTML_DIR,
    TEXT_DIR,
    PDF_DIR,
    PDF_TEXT_DIR,
    LINK_DIR,
    DB_DIR,
    LOG_DIR,
]:
    pasta.mkdir(parents=True, exist_ok=True)


session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# BANCO DE DADOS
# ============================================================

DB = DB_DIR / "sdq.sqlite"

conn = sqlite3.connect(DB)

conn.executescript("""
CREATE TABLE IF NOT EXISTS paginas (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE,
    titulo TEXT,
    arquivo_html TEXT,
    arquivo_texto TEXT
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY,
    pagina_origem TEXT,
    texto TEXT,
    url TEXT,
    tipo TEXT,
    url_final TEXT,
    status INTEGER,
    content_type TEXT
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
    sha256 TEXT
);

CREATE TABLE IF NOT EXISTS erros (
    id INTEGER PRIMARY KEY,
    url TEXT,
    mensagem TEXT
);
""")

conn.commit()


# ============================================================
# FUNÇÕES
# ============================================================

def nome_seguro(nome):

    nome = unquote(nome)

    nome = "".join(
        c if c.isalnum() or c in "._-" else "_"
        for c in nome
    )

    return nome[:180] or "arquivo"


def normalizar_url(url, base=None):

    if base:
        url = urljoin(base, url)

    p = urlparse(url)

    if p.scheme not in ("http", "https"):
        return None

    return p._replace(
        fragment=""
    ).geturl()


def sha256(data):

    return hashlib.sha256(data).hexdigest()


def identificar_tipo(response):

    content_type = response.headers.get(
        "Content-Type",
        ""
    ).lower()

    inicio = response.content[:10]

    if inicio.startswith(b"%PDF"):
        return "PDF"

    if "application/pdf" in content_type:
        return "PDF"

    if content_type.startswith("image/"):
        return "IMAGEM"

    if "text/html" in content_type:
        return "HTML"

    return "OUTRO"


# ============================================================
# EXTRAIR LINKS
# ============================================================

def extrair_links(html, pagina):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    links = []

    # Links normais
    for tag in soup.find_all("a"):

        href = tag.get("href")

        if not href:
            continue

        url = normalizar_url(
            href,
            pagina
        )

        if not url:
            continue

        texto = tag.get_text(
            " ",
            strip=True
        )

        # Se o link contém imagem,
        # também pegamos o ALT.
        imagem = tag.find("img")

        if imagem and not texto:

            texto = imagem.get(
                "alt",
                ""
            )

        links.append(
            {
                "texto": texto.strip(),
                "url": url
            }
        )

    # Áreas clicáveis
    for tag in soup.find_all("area"):

        href = tag.get("href")

        if not href:
            continue

        url = normalizar_url(
            href,
            pagina
        )

        if url:

            links.append(
                {
                    "texto": tag.get(
                        "alt",
                        ""
                    ),
                    "url": url
                }
            )

    # Formulários
    for tag in soup.find_all("form"):

        action = tag.get("action")

        if not action:
            continue

        url = normalizar_url(
            action,
            pagina
        )

        if url:

            links.append(
                {
                    "texto": tag.get(
                        "title",
                        ""
                    ),
                    "url": url
                }
            )

    # Remove duplicados
    resultado = []
    vistos = set()

    for item in links:

        chave = (
            item["texto"],
            item["url"]
        )

        if chave in vistos:
            continue

        vistos.add(chave)

        resultado.append(item)

    return resultado


# ============================================================
# SALVAR LINK
# ============================================================

def salvar_link(
    origem,
    item,
    tipo,
    response
):

    conn.execute(
        """
        INSERT INTO links
        (
            pagina_origem,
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
            origem,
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

    conn.commit()


# ============================================================
# PDF
# ============================================================

def salvar_pdf(
    url,
    origem,
    response
):

    data = response.content

    digest = sha256(data)

    # Não baixar duas vezes o mesmo conteúdo.
    existente = conn.execute(
        """
        SELECT arquivo_pdf
        FROM documentos
        WHERE sha256 = ?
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

    if not nome.lower().endswith(".pdf"):
        nome += ".pdf"

    caminho = PDF_DIR / nome

    contador = 2

    while caminho.exists():

        caminho = (
            PDF_DIR
            / f"{Path(nome).stem}_{contador}.pdf"
        )

        contador += 1

    caminho.write_bytes(data)

    # --------------------------------------------------------
    # EXTRAIR TEXTO
    # --------------------------------------------------------

    texto = ""
    paginas = 0

    try:

        reader = PdfReader(
            str(caminho)
        )

        paginas = len(
            reader.pages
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
                f"=== PÁGINA {numero} ===\n"
                f"{conteudo}"
            )

        texto = "\n\n".join(partes)

    except Exception as erro:

        conn.execute(
            """
            INSERT INTO erros
            (url, mensagem)
            VALUES (?, ?)
            """,
            (
                url,
                f"Erro ao ler PDF: {erro}"
            )
        )

        conn.commit()

    texto_path = (
        PDF_TEXT_DIR
        / f"{caminho.stem}.txt"
    )

    texto_path.write_text(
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
            sha256
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            url,
            response.url,
            origem,
            caminho.name,
            str(caminho),
            str(texto_path),
            paginas,
            len(data),
            digest
        )
    )

    conn.commit()

    print(
        f"PDF BAIXADO: {caminho.name}"
    )


# ============================================================
# PROCESSAR A PÁGINA
# ============================================================

def processar_pagina(url):

    print()
    print("=" * 60)
    print("PÁGINA:")
    print(url)
    print("=" * 60)

    response = session.get(
        url,
        timeout=60
    )

    response.raise_for_status()

    tipo = identificar_tipo(response)

    if tipo != "HTML":

        print(
            "Não é HTML:",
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

    # Salvar HTML
    numero = conn.execute(
        "SELECT COUNT(*) FROM paginas"
    ).fetchone()[0] + 1

    html_path = (
        HTML_DIR
        / f"pagina_{numero:04d}.html"
    )

    text_path = (
        TEXT_DIR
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

    conn.execute(
        """
        INSERT OR IGNORE INTO paginas
        (
            url,
            titulo,
            arquivo_html,
            arquivo_texto
        )
        VALUES (?, ?, ?, ?)
        """,
        (
            url,
            titulo,
            str(html_path),
            str(text_path)
        )
    )

    conn.commit()

    links = extrair_links(
        html,
        response.url
    )

    print(
        "Links encontrados:",
        len(links)
    )

    novas_paginas = []

    for item in links:

        link = item["url"]

        print(
            "  →",
            item["texto"][:60],
            "|",
            link
        )

        try:

            r = session.get(
                link,
                timeout=60,
                allow_redirects=True
            )

            tipo = identificar_tipo(r)

            salvar_link(
                url,
                item,
                tipo,
                r
            )

            if tipo == "PDF":

                salvar_pdf(
                    link,
                    url,
                    r
                )

            elif tipo == "HTML":

                final = normalizar_url(
                    r.url
                )

                p = urlparse(final)

                # Só continua dentro do SDQ.
                if (
                    p.netloc.lower()
                    == DOMINIO
                    and p.path.startswith(
                        "/py/sdqinfo/"
                    )
                ):

                    novas_paginas.append(
                        final
                    )

        except Exception as erro:

            print(
                "ERRO:",
                link,
                erro
            )

            conn.execute(
                """
                INSERT INTO erros
                (url, mensagem)
                VALUES (?, ?)
                """,
                (
                    link,
                    str(erro)
                )
            )

            conn.commit()

    return novas_paginas


# ============================================================
# COLETA
# ============================================================

visitadas = set()
fila = [URL_INICIAL]

while fila:

    url = fila.pop(0)

    if url in visitadas:
        continue

    visitadas.add(url)

    try:

        novas = processar_pagina(
            url
        )

        for nova in novas:

            if nova not in visitadas:

                fila.append(nova)

    except Exception as erro:

        print(
            "ERRO NA PÁGINA:",
            url,
            erro
        )

        conn.execute(
            """
            INSERT INTO erros
            (url, mensagem)
            VALUES (?, ?)
            """,
            (
                url,
                str(erro)
            )
        )

        conn.commit()


# ============================================================
# EXPORTAR LINKS CSV
# ============================================================

csv_path = (
    LINK_DIR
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

    writer.writerow(
        [
            "pagina_origem",
            "texto",
            "url",
            "tipo",
            "url_final",
            "status",
            "content_type"
        ]
    )

    for row in conn.execute(
        """
        SELECT
            pagina_origem,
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


# ============================================================
# RESUMO
# ============================================================

paginas = conn.execute(
    "SELECT COUNT(*) FROM paginas"
).fetchone()[0]

links = conn.execute(
    "SELECT COUNT(*) FROM links"
).fetchone()[0]

pdfs = conn.execute(
    "SELECT COUNT(*) FROM documentos"
).fetchone()[0]

erros = conn.execute(
    "SELECT COUNT(*) FROM erros"
).fetchone()[0]


resumo = f"""
SDQ DATABASE
============

URL inicial:
{URL_INICIAL}

Páginas coletadas:
{paginas}

Links encontrados:
{links}

PDFs baixados:
{pdfs}

Erros:
{erros}
""".strip()


(LOG_DIR / "resumo.txt").write_text(
    resumo,
    encoding="utf-8"
)


# ============================================================
# JSON
# ============================================================

dados = {
    "url_inicial": URL_INICIAL,
    "paginas": paginas,
    "links": links,
    "pdfs": pdfs,
    "erros": erros
}

(DB_DIR / "resumo.json").write_text(
    json.dumps(
        dados,
        ensure_ascii=False,
        indent=2
    ),
    encoding="utf-8"
)


# ============================================================
# FECHAR BANCO
# ============================================================

conn.close()


# ============================================================
# ZIP
# ============================================================

zip_path = Path(
    "sdq-database-completo.zip"
)

with zipfile.ZipFile(
    zip_path,
    "w",
    zipfile.ZIP_DEFLATED
) as zip_file:

    for arquivo in BASE.rglob("*"):

        if arquivo.is_file():

            zip_file.write(
                arquivo,
                arquivo.relative_to(
                    BASE.parent
                )
            )


print()
print("=" * 60)
print("COLETA CONCLUÍDA")
print("=" * 60)
print(resumo)
print()
print(
    "Arquivo criado:",
    zip_path
)
