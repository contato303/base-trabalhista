# Base Trabalhista

Base local de legislação e jurisprudência trabalhista, **um arquivo `.md` por verbete**,
atualizada toda semana por um robô que roda no PC do escritório (o GitHub Actions é
bloqueado pelo TST e pelo TRT-12). Cada atualização vira um commit aqui, de modo que o
histórico do Git mostra exatamente o que mudou e quando.

## O que tem

| Pasta | Fonte | Conteúdo |
|---|---|---|
| `verbetes/legislacao/clt` | Planalto | CLT, um arquivo por artigo (redações revogadas/tachadas removidas) |
| `verbetes/legislacao/cf` | Planalto | Constituição (`art-*`) e ADCT (`adct-art-*`) |
| `verbetes/legislacao/cpc`, `cc` (Código Civil), `lei-8213`, `lei-8036`, `lei-5584`, `lei-12506`, `lei-605` | Planalto | Demais leis, por artigo |
| `verbetes/nrs` | Ministério do Trabalho e Emprego (PDFs oficiais) | NR-1 a NR-38: um arquivo por NR (`nr-15.md`) e por anexo publicado à parte (`nr-15-anexo-03.md`, `nr-17-anexo-ii.md`), item a item, com as tabelas em markdown; o robô pega sempre a versão mais recente listada na página de cada NR |
| `verbetes/tst/sumulas`, `oj-sdi1`, `oj-sdi1-transitoria`, `oj-sdi2`, `oj-sdc`, `oj-tp-oe`, `precedentes-normativos` | TST — Livro de Súmulas, OJs e PNs (PDF oficial) | Uma súmula/OJ/PN por arquivo, com situação (vigente/cancelada) e página do PDF |
| `verbetes/precedentes/tst-irr`, `stf-repercussao-geral`, `stf-controle-concentrado`, `iac`, `irdr` | TST — Precedentes Trabalhistas (PDF oficial) | Temas de IRR, Repercussão Geral, ADI/ADC/ADPF com tese e trânsito em julgado |
| `verbetes/trt12/sumulas`, `trt12/teses-juridicas` | Portal do TRT-12 | Súmulas e teses de IRDR/IUJ do TRT-SC; itens cancelados marcados com `~~ ~~` |

Fora de `verbetes/`:

- `guias/` — material institucional convertido para leitura (não é norma): por ora, o
  Guia TST/CSJT sobre assédio, violência e discriminação no trabalho (2024). O PDF original
  fica ao lado, fora do Git (só no MEGA).

Arquivos de apoio:

- `INDICE.md` — índice navegável de tudo, com situação de cada fonte na última coleta.
- `indice.json` — o mesmo índice em JSON (id, título, situação, arquivo, link da fonte).
- `fontes.json` — por fonte: URL, data da coleta, hash SHA-256 do arquivo baixado, status e data do último sucesso.
- `ULTIMA_ATUALIZACAO.md` — o que entrou, mudou ou saiu na última execução.

Cada verbete começa com um cabeçalho (frontmatter) com `id`, `fonte`, `situacao` e `url`
(link direto para a fonte oficial — para PDFs, com `#page=` da página).

## Robô

```
python robo/atualizar_base.py            # coleta, gera e envia ao GitHub
python robo/atualizar_base.py --sem-git  # só coleta e gera
python robo/atualizar_base.py --offline  # regenera a partir de brutas/ (sem baixar)
```

- Requer Python 3.10+ com `lxml` e `pymupdf`.
- Agendado no Windows pela tarefa **"Base Trabalhista - atualizacao semanal"** (`robo/rodar_semanal.ps1`).
- Proteções: se uma fonte falhar, os verbetes dela ficam como estavam (nada é apagado) e
  `fontes.json` mantém a data do último sucesso. Se uma fonte gerar menos de 90% dos
  verbetes que já existiam, nenhum arquivo antigo é removido.
- `brutas/` (cópia das páginas/PDFs baixados) e `log/` ficam só no PC (fora do Git).

## Limites conhecidos

- O texto de súmulas, OJs e precedentes vem de PDF: o conteúdo é fiel, mas quebras de
  linha e hifenização foram refeitas. Para **transcrição literal** em peça, conferir no
  link `url` do verbete.
- A pesquisa de jurisprudência do TST (`jurisprudencia.tst.jus.br`) não é usada; a fonte
  é o livro oficial em PDF, que o TST atualiza periodicamente. O robô procura sempre o
  link da edição mais recente nas páginas do TST.
- NRs: o texto vem do PDF consolidado do MTE. Portaria nova que ainda não entrou no PDF
  consolidado não aparece; tabelas complexas (ex.: Anexo 11 da NR-15) podem sair com células
  mescladas — conferir no PDF (`url`) antes de transcrever valores.
- Teses de IAC do TRT-12 não estão na página de teses (só em PDF próprio) — ainda não coletadas.
- Acórdãos e jurisprudência comum não fazem parte da base: ela cobre texto de lei e
  jurisprudência consolidada.
