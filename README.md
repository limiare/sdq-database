# sdq-database

Coleta e estruturação do acervo disponibilizado pelo site do **SDQ (Strengths
and Difficulties Questionnaire)**, a partir da página em português (Brasil):

```
https://www.sdqinfo.org/py/sdqinfo/b3.py?language=Portugueseqz(Brazil)
```

## Objetivo

Este repositório existe para realizar **uma única coleta completa** de tudo
o que estiver acessível a partir da URL acima — páginas, textos, links,
PDFs, documentos, imagens, formulários e demais recursos relacionados ao
questionário SDQ — preservando o material original em uma base local,
organizada e pesquisável.

Não é um monitor do site: não há execução agendada, e não é necessário
verificar depois se surgiram arquivos novos. A coleta roda uma vez,
manualmente, via GitHub Actions.

A base gerada aqui servirá, em uma etapa futura, como fonte para o
desenvolvimento de um aplicativo baseado no questionário SDQ. Este
repositório **não** cria esse aplicativo, não monta a interface do
questionário, não interpreta resultados nem altera o conteúdo original.

## Origem dos dados

Todo o conteúdo é obtido a partir do domínio `sdqinfo.org`, começando pela
URL inicial acima. O coletor segue apenas links pertencentes a esse
domínio; links externos são registrados, mas não são visitados.

## Estrutura das pastas

```
sdq-database/
│
├── .github/workflows/coletar-sdq.yml   # workflow de execução manual
├── robo.py                             # programa da coleta
├── requirements.txt                    # dependências
│
└── dados/
    ├── html/       # páginas HTML originais preservadas
    ├── pdfs/       # PDFs originais encontrados
    ├── textos/     # texto extraído de PDFs e páginas HTML
    ├── arquivos/   # outros arquivos (imagens, documentos, etc.)
    ├── links/      # mapa completo de links encontrados (CSV/JSON)
    ├── debug/      # respostas inesperadas, preservadas para diagnóstico
    └── database/   # banco SQLite + exportações CSV/JSON + relatório final
```

### O que cada pasta guarda

- **`dados/html/`** — cópia integral de cada página HTML visitada. A
  página inicial é sempre preservada.
- **`dados/pdfs/`** — todo PDF é validado pelo conteúdo real do arquivo
  (assinatura `%PDF-`), não apenas pela extensão da URL.
- **`dados/textos/`** — texto extraído de PDFs (via `pypdf`) e das páginas
  HTML, para facilitar buscas posteriores.
- **`dados/arquivos/`** — imagens, documentos e outros arquivos que não
  sejam PDF nem HTML.
- **`dados/links/`** — `links.csv` / `links.json` com origem, destino,
  texto do link, tipo de recurso, status HTTP, URL final e observações
  para cada link encontrado.
- **`dados/debug/`** — qualquer resposta que não correspondeu ao
  esperado (por exemplo, uma URL de PDF que devolveu HTML, um erro HTTP,
  um redirecionamento estranho) é preservada aqui em vez de ser
  descartada.
- **`dados/database/`** — `sdq.db` (SQLite) com as tabelas `paginas`,
  `links`, `arquivos`, `textos`, `duplicidades`, `erros` e
  `metadados_coleta`, além de exportações em CSV/JSON e o
  `relatorio_final.md`.

## Como executar a coleta

1. Acesse a aba **Actions** deste repositório no GitHub.
2. Selecione o workflow **"Coletar base SDQ"**.
3. Clique em **"Run workflow"** (execução manual — não há agendamento).
4. Aguarde a conclusão. Ao final, um artefato chamado
   **`sdq-database-completo`** ficará disponível para download, contendo
   toda a pasta `dados/` e o relatório final.

Também é possível rodar localmente:

```bash
pip install -r requirements.txt
python robo.py
```

## Onde encontrar os resultados

- Todo o material coletado fica em `dados/`.
- Um resumo legível da coleta é gerado em `RELATORIO.md` (raiz do
  repositório) e em `dados/database/relatorio_final.md`.
- O índice pesquisável de tudo o que foi encontrado é o banco
  `dados/database/sdq.db`.

## Regra principal

Não perder informação: tudo o que for encontrado é registrado. PDF vira
PDF salvo; HTML vira HTML salvo; link vira registro de link; recurso que
não pôde ser baixado vira registro com o motivo; erro vira registro de
erro. O resultado é uma fotografia completa do acervo acessível a partir
da URL inicial no momento da execução.
