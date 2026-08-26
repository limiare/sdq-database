# SDQ Database

Coleta única de conteúdo público acessível a partir da página do SDQ em Português (Brasil).

## Fonte inicial

https://www.sdqinfo.org/py/sdqinfo/b3.py?language=Portugueseqz(Brazil)

## Objetivo

Construir uma base estruturada para desenvolvimento posterior de aplicativo baseado nos materiais coletados.

## O coletor

O projeto:

- percorre páginas internas relevantes;
- preserva HTML original;
- extrai texto;
- identifica links;
- baixa PDFs;
- extrai texto dos PDFs;
- registra URLs de origem;
- mantém banco SQLite;
- gera JSON;
- gera CSV;
- gera relatório HTML;
- cria um arquivo ZIP com toda a coleta.

## Execução

A coleta é executada manualmente através do GitHub Actions.

Não há execução automática programada.

## Estrutura

```text
dados/
├── 01_ORIGINAIS/
├── 02_PAGINAS_HTML/
├── 03_PAGINAS_TEXTO/
├── 04_PDFS/
│   ├── originais/
│   └── texto/
├── 05_LINKS/
├── 06_DATABASE/
├── 07_RELATORIO/
└── 08_LOGS/
