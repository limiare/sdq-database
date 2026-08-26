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


URL = "https://www.sdqinfo.org/py/sdqinfo/b3.py?language=Portugueseqz(Brazil)"

BASE = Path("dados")
PDFS = BASE / "pdfs"
TEXTOS = BASE / "textos"
HTML = BASE / "html"
ARQUIVOS = BASE / "arquivos"
DBDIR = BASE / "database"
LINKS = BASE / "links"

for p in [PDFS, TEXTOS, HTML, ARQUIVOS, DBDIR, LINKS]:
    p.mkdir(parents=True, exist_ok=True)


session = requests.Session()

session.headers.update({
    "User-Agent": "Mozilla/5.0",
    "Accept": "*/*"
})


db = sqlite3.connect(DBDIR / "sdq.sqlite")

db.execute("""
CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    texto TEXT,
    url TEXT,
    tipo TEXT,
    status INTEGER,
    content_type TEXT,
    url_final TEXT
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS arquivos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    url_final TEXT,
    tipo TEXT,
    arquivo TEXT,
    tamanho INTEGER,
    sha256 TEXT
)
""")

db.commit()


def normalizar(valor):

    if not valor:
        return None

    valor = str(valor).strip()

    if not valor:
        return None

    if valor.startswith("#"):
        return None

    if valor.lower().startswith("javascript:"):
        return None

    if valor.startswith("//"):
        valor = "https:" + valor

    elif not valor.startswith(("http://", "https://")):
        valor = urljoin(URL, valor)

    try:
        p = urlparse(valor)

        if p.scheme not in ("http", "https"):
            return None

        return p._replace(fragment="").geturl()

    except Exception:
        return None


def nome_seguro(nome):

    nome = unquote(nome)

    nome = re.sub(
        r"[^\w.\-]+",
        "_",
        nome
    )

    return nome[:180] or "arquivo"


def tipo(response):

    ct = response.headers.get(
        "Content-Type",
        ""
    ).lower()

    if response.content[:4] == b"%PDF":
        return "PDF"

    if "application/pdf" in ct:
        return "PDF"

    if ct.startswith("image/"):
        return "IMAGEM"

    if "text/html" in ct:
        return "HTML"

    return "OUTRO"


def salvar_arquivo(response, url):

    t = tipo(response)

    data = response.content

    digest = hashlib.sha256(data).hexdigest()

    existe = db.execute(
        "SELECT arquivo FROM arquivos WHERE sha256 = ?",
        (digest,)
    ).fetchone()

    if existe:
        print("DUPLICADO:", existe[0])
        return

    caminho = urlparse(response.url).path

    nome = Path(
        unquote(caminho)
    ).name

    nome = nome_seguro(nome)

    if t == "PDF":

        if not nome.lower().endswith(".pdf"):
            nome += ".pdf"

        destino = PDFS / nome

    else:

        destino = ARQUIVOS / nome

    contador = 2

    while destino.exists():

        destino = (
            destino.parent
            / (
                destino.stem
                + "_"
                + str(contador)
                + destino.suffix
            )
        )

        contador += 1

    destino.write_bytes(data)

    print("SALVO:", t, destino)

    if t == "PDF":

        texto_path = (
            TEXTOS
            / (destino.stem + ".txt")
        )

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
                    "=== PAGINA "
                    + str(numero)
                    + " ===\n"
                    + (
                        pagina.extract_text()
                        or ""
                    )
                )

            texto = "\n\n".join(partes)

        except Exception as erro:

            texto = (
                "ERRO AO EXTRAIR TEXTO:\n"
                + str(erro)
            )

        texto_path.write_text(
            texto,
            encoding="utf-8"
        )

    db.execute(
        """
        INSERT INTO arquivos
        (url, url_final, tipo, arquivo, tamanho, sha256)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            url,
            response.url,
            t,
            str(destino),
            len(data),
            digest
        )
    )

    db.commit()


print("=" * 60)
print("BAIXANDO PAGINA PRINCIPAL")
print("=" * 60)

r = session.get(
    URL,
    timeout=60
)

r.raise_for_status()

(HTML / "pagina_inicial.html").write_text(
    r.text,
    encoding="utf-8"
)

soup = BeautifulSoup(
    r.text,
    "html.parser"
)


# ============================================================
# DESCOBRIR TODOS OS LINKS
# ============================================================

encontrados = []
vistos = set()


def adicionar(valor, texto):

    destino = normalizar(valor)

    if not destino:
        return

    if destino in vistos:
        return

    vistos.add(destino)

    encontrados.append(
        (texto, destino)
    )


# A
for tag in soup.find_all("a"):

    texto = tag.get_text(
        " ",
        strip=True
    )

    for atributo in [
        "href",
        "data-href",
        "data-url",
        "data-src",
    ]:

        adicionar(
            tag.get(atributo),
            texto
        )


# IMG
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
    ]:

        adicionar(
            tag.get(atributo),
            texto
        )


# AREA
for tag in soup.find_all("area"):

    adicionar(
        tag.get("href"),
        tag.get("alt", "")
    )


# OBJECT
for tag in soup.find_all("object"):

    adicionar(
        tag.get("data"),
        ""
    )


# EMBED
for tag in soup.find_all("embed"):

    adicionar(
        tag.get("src"),
        ""
    )


# FORM
for tag in soup.find_all("form"):

    adicionar(
        tag.get("action"),
        ""
    )


# ============================================================
# URLs ESCRITAS NO HTML
# ============================================================

html = r.text

for valor in re.findall(
    r'https?://[^\s"\'<>]+',
    html
):

    adicionar(
        valor.rstrip(".,;)]}"),
        ""
    )


# ============================================================
# CAMINHOS DE ARQUIVOS ESCRITOS NO HTML
# ============================================================

for valor in re.findall(
    r'["\']([^"\']+\.(?:pdf|PDF|png|PNG|jpg|JPG|jpeg|JPEG|gif|GIF))["\']',
    html
):

    adicionar(
        valor,
        ""
    )


print()
print("TOTAL DE DESTINOS ENCONTRADOS:", len(encontrados))
print()


# ============================================================
# TESTAR CADA DESTINO
# ============================================================

csv_file = (
    LINKS
    / "todos_os_links.csv"
)

with csv_file.open(
    "w",
    newline="",
    encoding="utf-8-sig"
) as f:

    writer = csv.writer(f)

    writer.writerow([
        "texto",
        "url",
        "tipo",
        "status",
        "content_type",
        "url_final"
    ])

    for texto, destino in encontrados:

        print("-" * 60)
        print("LINK:", texto)
        print("URL:", destino)

        try:

            resposta = session.get(
                destino,
                timeout=60,
                allow_redirects=True
            )

            t = tipo(resposta)

            print(
                "STATUS:",
                resposta.status_code
            )

            print(
                "CONTENT-TYPE:",
                resposta.headers.get(
                    "Content-Type",
                    ""
                )
            )

            print(
                "TIPO:",
                t
            )

            writer.writerow([
                texto,
                destino,
                t,
                resposta.status_code,
                resposta.headers.get(
                    "Content-Type",
                    ""
                ),
                resposta.url
            ])

            db.execute(
                """
                INSERT INTO links
                (texto, url, tipo, status, content_type, url_final)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    texto,
                    destino,
                    t,
                    resposta.status_code,
                    resposta.headers.get(
                        "Content-Type",
                        ""
                    ),
                    resposta.url
                )
            )

            db.commit()

            if t in (
                "PDF",
                "IMAGEM",
                "OUTRO"
            ):

                salvar_arquivo(
                    resposta,
                    destino
                )

        except Exception as erro:

            print(
                "ERRO:",
                erro
            )


# ============================================================
# RESUMO
# ============================================================

pdfs = db.execute(
    "SELECT COUNT(*) FROM arquivos WHERE tipo='PDF'"
).fetchone()[0]

imagens = db.execute(
    "SELECT COUNT(*) FROM arquivos WHERE tipo='IMAGEM'"
).fetchone()[0]

arquivos = db.execute(
    "SELECT COUNT(*) FROM arquivos"
).fetchone()[0]

links = db.execute(
    "SELECT COUNT(*) FROM links"
).fetchone()[0]


resumo = {
    "url_inicial": URL,
    "links": links,
    "arquivos": arquivos,
    "pdfs": pdfs,
    "imagens": imagens
}


(DBDIR / "resumo.json").write_text(
    json.dumps(
        resumo,
        ensure_ascii=False,
        indent=2
    ),
    encoding="utf-8"
)


(BASE / "resumo.txt").write_text(
    "COLETA SDQ\n\n"
    "Links: " + str(links) + "\n"
    "Arquivos: " + str(arquivos) + "\n"
    "PDFs: " + str(pdfs) + "\n"
    "Imagens: " + str(imagens) + "\n",
    encoding="utf-8"
)


db.close()


# ============================================================
# ZIP
# ============================================================

zip_path = Path(
    "sdq-database-completo.zip"
)

if zip_path.exists():
    zip_path.unlink()

with zipfile.ZipFile(
    zip_path,
    "w",
    zipfile.ZIP_DEFLATED
) as z:

    for arquivo in BASE.rglob("*"):

        if arquivo.is_file():

            z.write(
                arquivo,
                arquivo.relative_to(
                    BASE.parent
                )
            )


print()
print("=" * 60)
print("COLETA TERMINADA")
print("=" * 60)
print(
    "Links:",
    links
)

print(
    "Arquivos:",
    arquivos
)

print(
    "PDFs:",
    pdfs
)

print(
    "Imagens:",
    imagens
)

print(
    "ZIP:",
    zip_path
)
