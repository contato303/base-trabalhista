"""Robo semanal da Base Trabalhista.

Baixa as fontes oficiais (Planalto, MTE/NRs, TST, TRT-12), gera um arquivo .md por
verbete em verbetes/, monta INDICE.md / indice.json / ULTIMA_ATUALIZACAO.md
e, se houver mudanca, faz commit e push no GitHub (historico).

Uso:
    python robo/atualizar_base.py            # coleta + gera + commit + push
    python robo/atualizar_base.py --sem-git  # so coleta e gera
    python robo/atualizar_base.py --offline  # reaproveita brutas/ (sem baixar)

Dependencias: Python 3.10+, lxml, pymupdf.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import lxml.html
import pymupdf

BASE = Path(__file__).resolve().parent.parent
VERBETES = BASE / "verbetes"
BRUTAS = BASE / "brutas"
LOGS = BASE / "log"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# Se uma fonte gerar menos que esta fracao dos verbetes que ja existiam,
# os arquivos antigos NAO sao apagados (protege contra pagina quebrada).
LIMIAR_REMOCAO = 0.9

HOJE = dt.date.today().isoformat()


# ---------------------------------------------------------------- utilidades
def log(msg: str) -> None:
    linha = f"[{dt.datetime.now():%H:%M:%S}] {msg}"
    print(linha, flush=True)
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / f"{HOJE}.log", "a", encoding="utf-8") as f:
        f.write(linha + "\n")


def baixar(url: str, nome: str, offline: bool = False) -> bytes:
    """Baixa url (3 tentativas) e guarda copia em brutas/nome."""
    destino = BRUTAS / nome
    destino.parent.mkdir(parents=True, exist_ok=True)
    if offline:
        return destino.read_bytes()
    ultimo = None
    for tentativa in range(3):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*",
                "Accept-Language": "pt-BR,pt;q=0.9",
            })
            with urllib.request.urlopen(req, timeout=180) as r:
                dados = r.read()
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
            if len(dados) < 2000:
                raise RuntimeError(f"resposta pequena demais ({len(dados)} bytes)")
            destino.write_bytes(dados)
            return dados
        except Exception as e:  # noqa: BLE001
            ultimo = e
            time.sleep(5 * (tentativa + 1))
    raise RuntimeError(f"falha ao baixar {url}: {ultimo}")


def decodificar(dados: bytes) -> str:
    try:
        return dados.decode("utf-8")
    except UnicodeDecodeError:
        return dados.decode("cp1252", errors="replace")


def limpa(s: str) -> str:
    s = s.replace("\xa0", " ").replace("​", "").replace("﻿", "")
    return re.sub(r"[ \t\r\n]+", " ", s).strip()


def reflow(linhas: list[str], quebra: re.Pattern) -> list[str]:
    """Junta linhas quebradas do PDF em paragrafos, desfazendo hifenizacao."""
    out: list[str] = []
    for l in linhas:
        l = limpa(l)
        if not l:
            continue
        if not out or quebra.match(l):
            out.append(l)
            continue
        ant = out[-1]
        if re.search(r"[A-Za-zÀ-ÿ]-$", ant) and re.match(r"[A-Za-zÀ-ÿ]", l):
            out[-1] = ant[:-1] + l
        else:
            out[-1] = ant + " " + l
    return out


def frontmatter(meta: dict) -> str:
    linhas = ["---"]
    for k, v in meta.items():
        if v is None or v == "" or v == []:
            continue
        linhas.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
    linhas.append("---")
    return "\n".join(linhas)


class Gerador:
    """Acumula os verbetes de uma fonte e grava só o que mudou."""

    def __init__(self, pasta: str):
        self.pasta = VERBETES / pasta
        self.arquivos: dict[Path, str] = {}
        self.indice: list[dict] = []

    def add(self, nome: str, meta: dict, titulo: str, paragrafos: list[str]):
        corpo = "\n\n".join(p for p in paragrafos if p.strip())
        texto = f"{frontmatter(meta)}\n\n# {titulo}\n\n{corpo}\n"
        caminho = self.pasta / nome
        if caminho in self.arquivos:  # duplicado: anexa
            self.arquivos[caminho] = self.arquivos[caminho].rstrip("\n") + \
                "\n\n---\n\n" + corpo + "\n"
            return
        self.arquivos[caminho] = texto
        self.indice.append({
            "id": meta.get("id"),
            "rotulo": titulo,
            "titulo": meta.get("titulo") or meta.get("localizacao", ""),
            "situacao": meta.get("situacao", ""),
            "arquivo": caminho.relative_to(BASE).as_posix(),
            "fonte": meta.get("url", ""),
        })

    def manter(self, nome: str) -> bool:
        """Repete o verbete já gravado (quando o download dele falhou nesta rodada)."""
        caminho = self.pasta / nome
        if not caminho.exists():
            return False
        self.arquivos[caminho] = caminho.read_text(encoding="utf-8")
        self.indice.extend(i for i in indice_existente(self.pasta)
                           if i["arquivo"] == caminho.relative_to(BASE).as_posix())
        return True

    def gravar(self, mudancas: dict) -> int:
        antigos = set(self.pasta.rglob("*.md")) if self.pasta.exists() else set()
        for caminho, texto in self.arquivos.items():
            caminho.parent.mkdir(parents=True, exist_ok=True)
            atual = caminho.read_text(encoding="utf-8") if caminho.exists() else None
            if atual != texto:
                caminho.write_text(texto, encoding="utf-8", newline="\n")
                mudancas["novos" if atual is None else "alterados"].append(
                    caminho.relative_to(BASE).as_posix())
        sobra = antigos - set(self.arquivos)
        if sobra:
            if len(self.arquivos) >= LIMIAR_REMOCAO * len(antigos):
                for c in sorted(sobra):
                    c.unlink()
                    mudancas["removidos"].append(c.relative_to(BASE).as_posix())
            else:
                log(f"  ATENCAO: {self.pasta.name} gerou {len(self.arquivos)} "
                    f"de {len(antigos)} verbetes; nada foi apagado.")
        return len(self.arquivos)


# ------------------------------------------------------- Planalto (leis)
RE_ART = re.compile(
    r"^Art\.?\s*(\d{1,4}(?:\.\d{3})?)\s*(?:º|°|o)?\s*(?:-\s*([A-Z]{1,2})\b)?")
RE_ESTRUTURA = re.compile(
    r"^(PARTE|LIVRO|TÍTULO|CAPÍTULO|Seção|SEÇÃO|Subseção|SUBSEÇÃO)\b")
RE_FIM = re.compile(
    r"^(Rio de Janeiro, \d|Brasília, \d|Este texto não substitui|"
    r"\*\s*Este texto não substitui)")
RE_ADCT = re.compile(r"^ATO DAS DISPOSIÇÕES CONSTITUCIONAIS TRANSITÓRIAS")


def extrair_lei(dados: bytes, fonte: dict, ger: Gerador) -> None:
    doc = lxml.html.document_fromstring(decodificar(dados))
    for el in doc.xpath("//strike|//s|//del"):  # redacoes revogadas
        el.drop_tree()
    paragrafos = [limpa(p.text_content()) for p in doc.xpath("//p")]

    prefixo, rotulo_pref = "art", "Art."
    hierarquia: dict[str, str] = {}
    ultima_estrutura = None
    atual = None
    artigos: list[dict] = []

    for linha in paragrafos:
        if not linha:
            continue
        if RE_ADCT.match(linha):
            prefixo, rotulo_pref = "adct-art", "ADCT, Art."
            hierarquia = {"ADCT": "ADCT"}
            atual = None
            continue
        if RE_FIM.match(linha):
            atual = None
            continue
        m = RE_ESTRUTURA.match(linha)
        if m and len(linha) < 120:
            nivel = m.group(1).upper()
            ordem = ["PARTE", "LIVRO", "TÍTULO", "CAPÍTULO", "SEÇÃO", "SUBSEÇÃO"]
            for n in ordem[ordem.index(nivel):]:
                hierarquia.pop(n, None)
            hierarquia[nivel] = linha
            ultima_estrutura = nivel
            atual = None
            continue
        if ultima_estrutura and not RE_ART.match(linha) and linha.upper() == linha \
                and len(linha) < 200:
            hierarquia[ultima_estrutura] += " - " + linha
            continue
        ultima_estrutura = None
        m = RE_ART.match(linha)
        if m:
            num = m.group(1).replace(".", "")
            letra = m.group(2) or ""
            atual = {
                "num": int(num), "letra": letra, "pref": prefixo,
                "rotulo": f"{rotulo_pref} {int(num)}{'-' + letra if letra else ''}",
                "loc": " > ".join(hierarquia.values()),
                "linhas": [linha],
            }
            artigos.append(atual)
        elif atual is not None:
            atual["linhas"].append(linha)

    for a in artigos:
        sufixo = f"-{a['letra']}" if a["letra"] else ""
        nome = f"{a['pref']}-{a['num']:04d}{sufixo}.md"
        cabeca = a["linhas"][0]
        revogado = bool(re.search(r"\((Revogad|Vetad)", cabeca[:300]))
        ancora = f"art{a['num']}{a['letra'].lower()}" if a["pref"] == "art" else ""
        meta = {
            "id": f"{fonte['sigla']} {a['rotulo']}",
            "fonte": fonte["nome"],
            "tipo": "dispositivo legal",
            "dispositivo": a["rotulo"],
            "localizacao": a["loc"],
            "situacao": "revogado/vetado" if revogado else "vigente",
            "url": fonte["url"] + (f"#{ancora}" if ancora else ""),
        }
        ger.add(nome, meta, f"{fonte['sigla']} — {a['rotulo']}", a["linhas"])


# --------------------------------------------- TST: súmulas, OJs e PNs
TIPOS_TST = {
    "SUM": ("sumulas", "sumula", "Súmula {n} do TST"),
    "OJ-SDI1": ("oj-sdi1", "oj-sdi1", "OJ {n} da SBDI-1 do TST"),
    "OJ-SDI1T": ("oj-sdi1-transitoria", "oj-sdi1t", "OJ Transitória {n} da SBDI-1 do TST"),
    "OJ-SDI2": ("oj-sdi2", "oj-sdi2", "OJ {n} da SBDI-2 do TST"),
    "OJ-SDC": ("oj-sdc", "oj-sdc", "OJ {n} da SDC do TST"),
    "OJ-TP/OE": ("oj-tp-oe", "oj-tp-oe", "OJ {n} do Tribunal Pleno/Órgão Especial do TST"),
    "PN": ("precedentes-normativos", "pn", "Precedente Normativo {n} do TST"),
}
RE_MARCA_TST = re.compile(r"^(SUM|OJ-TP/OE|OJ-SDI1T|OJ-SDI1|OJ-SDI2|OJ-SDC|PN)-(\d+)(?!\d)\s*(.*)$")
RE_COD_PAG = re.compile(r"^[A-G]\s*-\s*\d+$")
RE_ROTULO_PAG = re.compile(
    r"^(SÚMULAS|TRIBUNAL PLENO\s*/|ÓRGÃO ESPECIAL|SBDI\s*[–-]\s*I{1,2}|"
    r"Transitória|SDC|PRECEDENTES|NORMATIVOS)$")
RE_QUEBRA_TST = re.compile(
    r"^(Histórico:|[IVX]{1,5}\s*[-–]\s|[a-z]\)\s|Redação original|Item |"
    r"N[º°]\s*\d|IRR-\d|\(?Ex-PN|\d+\.\s?[A-ZÁ-Ú])")


def extrair_livro_sumulas(dados: bytes, fonte: dict, geradores: dict) -> None:
    pdf = pymupdf.open(stream=dados, filetype="pdf")
    entradas: dict[tuple, dict] = {}
    atual = None
    for pno in range(pdf.page_count):
        linhas = [l.strip() for l in pdf[pno].get_text().split("\n") if l.strip()]
        if any(l.startswith("Índice Remissivo") for l in linhas[:4]):
            break
        cod = next((i for i, l in enumerate(linhas[:5]) if RE_COD_PAG.match(l)), None)
        if cod is None:  # capa de secao / pagina em branco
            continue
        linhas = linhas[cod + 1:]
        while linhas and RE_ROTULO_PAG.match(limpa(linhas[0])):
            linhas.pop(0)
        for l in linhas:
            m = RE_MARCA_TST.match(l)
            if m:
                chave = (m.group(1), int(m.group(2)))
                if chave in entradas:
                    atual = entradas[chave]
                    atual["linhas"].append("[continuação]")
                else:
                    atual = {"tipo": m.group(1), "num": int(m.group(2)),
                             "pag": pno + 1, "linhas": []}
                    entradas[chave] = atual
                if m.group(3):
                    atual["linhas"].append(m.group(3))
            elif atual is not None:
                atual["linhas"].append(l)

    for (tipo, num), e in entradas.items():
        pasta, pref, modelo = TIPOS_TST[tipo]
        paras = reflow(e["linhas"], RE_QUEBRA_TST)
        if not paras:
            continue
        cab = paras[0]
        titulo = re.match(r"^([^a-zà-ÿ(]*)", cab).group(1).strip(" -–.,")
        inicio = cab[:400]
        if re.search(r"\(\s*cancelad[ao]|\(\s*cancelamento", inicio):
            situacao = "cancelada"
        elif re.search(r"cancelad[ao]s?", inicio):
            situacao = "vigente com itens cancelados"
        else:
            situacao = "vigente"
        rotulo = modelo.format(n=num)
        meta = {
            "id": rotulo,
            "fonte": "TST — Livro de Súmulas, OJs e PNs",
            "tipo": tipo,
            "numero": num,
            "titulo": titulo,
            "situacao": situacao,
            "url": f"{fonte['url']}#page={e['pag']}",
            "pagina_pdf": e["pag"],
        }
        geradores[pasta].add(f"{pref}-{num:04d}.md", meta, rotulo, paras)


# ------------------------------- TST: livro de precedentes (IRR, RG, ADI...)
RE_MARCA_PREC = re.compile(r"^\W{0,3}\s*(RG|IRR|IAC|IRDR)\s+Tema:\s*(\d+)")
RE_MARCA_CC = re.compile(r"^\W{0,3}\s*Processo:\s*(ADI|ADC|ADPF|ADO)\s*(\d+)")
RE_TEMA_LIVRO = re.compile(r"^(\d{1,2})\.\s+([A-ZÁ-Ú].*)$")
RE_SUBSECAO = re.compile(r"^\d{1,2}\.\d{1,2}\s+[A-ZÁ-Ú]")
RE_QUEBRA_PREC = re.compile(
    r"^(Tribunal:|Título:|Tese|Assunto:|ASSUNTO SUMÁRIO:|Decisão|Transitado|"
    r"Processo|Processos Apensados|Questão|Situação|Observação|Obs\.)")
PASTAS_PREC = {
    "RG": ("stf-repercussao-geral", "Tema {n} de Repercussão Geral (STF)"),
    "IRR": ("tst-irr", "Tema {n} de IRR — Recurso de Revista Repetitivo (TST)"),
    "IAC": ("iac", "Tema {n} de IAC"),
    "IRDR": ("irdr", "Tema {n} de IRDR"),
    "CC": ("stf-controle-concentrado", "{n}"),
}


def extrair_livro_precedentes(dados: bytes, fonte: dict, geradores: dict) -> None:
    pdf = pymupdf.open(stream=dados, filetype="pdf")
    entradas: dict[str, dict] = {}
    atual = None
    tema, lendo_tema = "", False
    for pno in range(pdf.page_count):
        for l in pdf[pno].get_text().split("\n"):
            l = limpa(l)
            if not l or re.fullmatch(r"\d{1,3}", l):
                continue
            mt = RE_TEMA_LIVRO.match(l)
            if mt and l.upper() == l and not re.search(r"\.{5,}", l):
                tema, lendo_tema, atual = l, True, None
                continue
            if lendo_tema and l.upper() == l and not RE_SUBSECAO.match(l) \
                    and not RE_MARCA_PREC.match(l) and not RE_MARCA_CC.match(l):
                tema += " " + l
                continue
            lendo_tema = False
            if RE_SUBSECAO.match(l):
                atual = None
                continue
            m1, m2 = RE_MARCA_PREC.match(l), RE_MARCA_CC.match(l)
            if m1 or m2:
                if m1:
                    tipo, num, chave = m1.group(1), int(m1.group(2)), f"{m1.group(1)}-{m1.group(2)}"
                else:
                    tipo, num, chave = "CC", f"{m2.group(1)} {m2.group(2)}", f"{m2.group(1)}-{m2.group(2)}"
                if chave in entradas:
                    atual = None  # mesmo tema repetido em outro assunto
                    entradas[chave]["temas"].add(tema)
                    continue
                atual = {"tipo": tipo, "num": num, "pag": pno + 1, "temas": {tema},
                         "linhas": [l.lstrip("⃝○●•◯ ").strip()]}
                entradas[chave] = atual
            elif atual is not None:
                atual["linhas"].append(l)

    for chave, e in entradas.items():
        pasta, modelo = PASTAS_PREC[e["tipo"]]
        paras = reflow(e["linhas"], RE_QUEBRA_PREC)
        texto = " ".join(paras)
        mt = re.search(r"(?:Título|Assunto):\s*(.+?)(?=\s(?:Tese|Decisão|Tese Firmada)\b|$)", texto)
        titulo = mt.group(1).strip() if mt else ""
        mtrib = re.search(r"Tribunal:\s*(.+?)(?=\s(?:Título|Assunto):|$)", texto)
        rotulo = modelo.format(n=e["num"])
        if e["tipo"] == "CC":
            nome = chave.lower() + ".md"
        else:
            nome = f"tema-{e['num']:04d}.md"
        meta = {
            "id": rotulo,
            "fonte": "TST — Precedentes Trabalhistas (STF e TST)",
            "tipo": e["tipo"],
            "numero": e["num"],
            "titulo": titulo[:300],
            "tribunal": mtrib.group(1).strip() if mtrib else "",
            "assuntos": sorted(t for t in e["temas"] if t),
            "url": f"{fonte['url']}#page={e['pag']}",
            "pagina_pdf": e["pag"],
        }
        geradores[pasta].add(nome, meta, rotulo, paras)


# ---------------------------------------------------------- TRT-12
def marcar_tachado(doc) -> None:
    """No TRT-12 o texto tachado é item cancelado: mantém, marcado com ~~."""
    for el in doc.xpath("//s|//strike|//del"):
        if limpa(el.text_content()):
            el.text = "~~" + (el.text or "")
            el.tail = "~~ " + (el.tail or "")


def extrair_trt12_sumulas(dados: bytes, fonte: dict, ger: Gerador) -> None:
    doc = lxml.html.document_fromstring(decodificar(dados))
    marcar_tachado(doc)
    vistos = set()
    for th in doc.xpath("//th"):
        cab = limpa(th.text_content())
        m = re.match(r"^SÚMULA N\.?\s*[º°o]?\s*(\d+)\s*[-–]?\s*(.*)$", cab, re.I)
        if not m:
            continue
        num = int(m.group(1))
        if num in vistos:
            continue
        vistos.add(num)
        # Dois leiautes na mesma página: (a) texto em <p> irmãos da tabela do
        # cabeçalho, dentro do mesmo <td>; (b) texto numa <table> irmã seguinte.
        tab = th.xpath("ancestor::table[1]")[0]
        ps = [e for e in tab.itersiblings() if e.tag == "p"]
        if not ps:
            nxt = tab.getnext()
            if nxt is not None and nxt.tag == "table" and not nxt.xpath(".//th"):
                ps = nxt.xpath(".//p") or [nxt]
        paras = [p for p in (limpa(e.text_content()) for e in ps)
                 if p and "VOLTAR AO S" not in p.upper()]
        titulo = m.group(2).strip()
        corpo = " ".join(paras)
        if re.search(r"cancelad", cab, re.I) or re.match(r"^(OBS\.?:?\s*)?cancelad", corpo, re.I):
            situacao = "cancelada"
        elif "~~" in corpo or re.search(r"cancelad", corpo, re.I):
            situacao = "vigente com itens cancelados"
        else:
            situacao = "vigente"
        rotulo = f"Súmula {num} do TRT-12"
        meta = {
            "id": rotulo, "fonte": "TRT-12 — Súmulas", "tipo": "Súmula TRT-12",
            "numero": num, "titulo": titulo, "situacao": situacao,
            "obs": "trechos entre ~~ ~~ aparecem tachados (cancelados) na fonte"
                   if "~~" in corpo else "",
            "url": f"{fonte['url']}#sumula{num}",
        }
        ger.add(f"sumula-{num:04d}.md", meta, rotulo, paras or [cab])


def extrair_trt12_teses(dados: bytes, fonte: dict, ger: Gerador) -> None:
    """Cada tese: <tr> com 'TESE JURÍDICA N.º X EM IRDR (proveniente...)' e o
    texto no <tr> seguinte. A tabela do topo da página é só sumário (links),
    por isso exige-se o 'EM IRDR/IAC/IUJ' e um corpo que não seja outra tese."""
    doc = lxml.html.document_fromstring(decodificar(dados))
    marcar_tachado(doc)
    vistos = set()
    for td in doc.iter("td"):
        txt = limpa(td.text_content())
        m = re.match(r"^TESE JURÍDICA N\.?\s*[º°o]?\s*(\d+)\s*EM\s*(IRDR|IAC|IUJ)\b", txt, re.I)
        if not m or len(txt) > 800:
            continue
        tipo, num = m.group(2).upper(), int(m.group(1))
        tr = td.getparent()
        prox = tr.getnext() if tr is not None else None
        if prox is None or re.match(r"^\s*TESE JUR", prox.text_content()):
            continue
        if (tipo, num) in vistos:
            continue
        vistos.add((tipo, num))
        cab = [limpa(p.text_content()) for p in td.xpath(".//p")] or [txt]
        ps = prox.xpath(".//p") or [prox]
        paras = [limpa(p.text_content()) for p in ps]
        paras = [p for p in paras if p and "VOLTAR AO S" not in p.upper()]
        corpo = " ".join(paras)
        mt = re.match(r"^[\"“”]?([^a-zà-ÿ]{10,}\.)\s", corpo)
        if re.search(r"cancelad", txt, re.I) or re.search(r"OBS\.?:?\s*Cancelad", corpo, re.I):
            situacao = "cancelada"
        elif "~~" in corpo:
            situacao = "vigente com itens cancelados"
        else:
            situacao = "vigente"
        paras = [p for p in cab if p] + paras
        rotulo = f"Tese Jurídica {num} em {tipo} do TRT-12"
        meta = {
            "id": rotulo, "fonte": "TRT-12 — Teses Jurídicas (IRDR, IAC, IUJ)",
            "tipo": f"Tese {tipo} TRT-12", "numero": num,
            "titulo": mt.group(1) if mt else "", "situacao": situacao,
            "url": fonte["url"],
        }
        ger.add(f"tese-{tipo.lower()}-{num:03d}.md", meta, rotulo, paras or [txt])


# ------------------------------------------- NRs (Ministério do Trabalho)
RE_A_HREF = re.compile(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
RE_ANEXO_TXT = re.compile(r"ANEXO\s+(?:N[.º°o]*\s*)?(\d+\s*-?\s*[A-Z]?|[IVX]+-?[A-Z]?)\b", re.I)
RE_ANEXO_ARQ = re.compile(r"anexo[-_ ]?0*(\d+[a-z]?|[ivx]+)\b")
NR_EXCLUIR = re.compile(r"manual|cartilha|avaliacao|perguntas|nota|guia|faq", re.I)
# início de parágrafo numa NR: item 15.1.2, alínea a), inciso I -, ANEXO, QUADRO...
RE_QUEBRA_NR = re.compile(
    r"^(\d{1,2}(?:\.\d+)+\.?\s|\d{1,2}\.\s|[a-z]\)\s|[IVX]{1,5}\s*[-–.)]\s|ANEXO\b|QUADRO\b|"
    r"Quadro\b|TABELA\b|Tabela\b|SUMÁRIO|GLOSSÁRIO|Glossário|\(Redação|\(Inserid|\(Alterad|"
    r"\(Revogad|Publicação|Alterações|Portaria\b)")
RE_LIXO_NR = re.compile(r"^(Este texto não substitui o publicado no D\.?O\.?U\.?|\d{1,3}|"
                        r"Página \d+ de \d+)$", re.I)


def _txt(x: str) -> str:
    return limpa(re.sub(r"<[^>]+>", " ", html.unescape(x)))


def tabela_md(tab) -> str:
    """Tabela do PDF em markdown; desfaz a célula com várias linhas empilhadas
    (ex.: tabela de ruído da NR-15, em que cada coluna vem numa célula só)."""
    linhas = []
    for row in tab.extract():
        cels = [(c or "").strip() for c in row]
        partes = [c.split("\n") for c in cels]
        tam = {len(p) for p, c in zip(partes, cels) if c}
        if len(tam) == 1 and tam.pop() > 1 and sum(1 for c in cels if c) > 1:
            k = max(len(p) for p in partes)
            for i in range(k):
                linhas.append([limpa(p[i]) if i < len(p) else "" for p in partes])
        else:
            linhas.append([limpa(c) for c in cels])
    linhas = [l for l in linhas if any(l)]
    if not linhas:
        return ""
    n = max(len(l) for l in linhas)
    fmt = lambda l: "| " + " | ".join(c.replace("|", "/") for c in l + [""] * (n - len(l))) + " |"
    return "\n".join([fmt(linhas[0]), "|" + "---|" * n] + [fmt(l) for l in linhas[1:]])


def pdf_nr_paragrafos(dados: bytes) -> list[str]:
    """Texto do PDF de uma NR em parágrafos (um por item/alínea), com as tabelas
    convertidas em markdown no lugar em que aparecem."""
    pdf = pymupdf.open(stream=dados, filetype="pdf")
    fluxo: list[str] = []   # linhas de texto; tabelas entram como "\x00<md>"
    for pag in pdf:
        try:
            tabs = [t for t in pag.find_tables().tables if t.row_count >= 2]
        except Exception:  # noqa: BLE001
            tabs = []
        caixas = [pymupdf.Rect(t.bbox) for t in tabs]
        itens = []
        for b in pag.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for ln in b["lines"]:   # linha a linha: um bloco pode atravessar a tabela
                r = pymupdf.Rect(ln["bbox"])
                centro = pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
                if any(centro in c for c in caixas):
                    continue
                texto = "".join(s["text"] for s in ln["spans"])
                if texto.strip():
                    itens.append((r.y0, r.x0, [texto]))
        for t, c in zip(tabs, caixas):
            md = tabela_md(t)
            if md:
                itens.append((c.y0, c.x0, ["\x00" + md]))
        for _y, _x, linhas in sorted(itens, key=lambda i: (round(i[0]), i[1])):
            fluxo += [l for l in linhas if not RE_LIXO_NR.match(limpa(l))]
    paragrafos: list[str] = []
    bloco: list[str] = []
    for l in fluxo + ["\x00"]:
        if l.startswith("\x00"):
            paragrafos += reflow(bloco, RE_QUEBRA_NR)
            bloco = []
            if len(l) > 1:
                paragrafos.append(l[1:])
        else:
            bloco.append(l)
    return paragrafos


def descobrir_nrs(offline: bool) -> list[dict]:
    """Lista as NRs e, para cada uma, o PDF vigente do texto e de cada anexo."""
    cache = BRUTAS / "nrs.json"
    if offline:
        return json.loads(cache.read_text(encoding="utf-8"))
    pag = decodificar(baixar(NRS_LISTA, "nrs_lista.html"))
    nrs: list[dict] = []
    for u, x in RE_A_HREF.findall(pag):
        m = re.match(r"NR-(\d+)\s*-\s*(.*)", _txt(x))
        if m and int(m.group(1)) not in [n["nr"] for n in nrs]:
            nrs.append({"nr": int(m.group(1)), "titulo": m.group(2).strip(),
                        "pagina": html.unescape(u), "pdfs": []})
    for n in nrs:
        try:
            p = decodificar(baixar(n["pagina"], f"nr/nr-{n['nr']:02d}.html"))
        except Exception as e:  # noqa: BLE001
            n["erro"] = str(e)[:200]
            continue
        vistos: dict[str, dict] = {}
        # a página às vezes lista mais de uma versão do mesmo PDF (ex.: NR-1 "atualizada-2024"
        # e "atualizada-2025"): fica a de ano mais recente; empate -> pasta "vigentes",
        # depois a que aparece por último.
        def chave(h: str, ordem: int) -> tuple:
            anos = [int(a) for a in re.findall(r"(?<!\d)(20\d\d)(?!\d)", h.rsplit("/", 1)[-1])]
            return (max(anos, default=0), "vigentes" in h, ordem)
        for ordem, (h, x) in enumerate(RE_A_HREF.findall(p)):
            h, t = html.unescape(h), _txt(x)
            arq = h.rsplit("/", 1)[-1].lower()
            if not (t and arq.endswith(".pdf")) or NR_EXCLUIR.search(arq + " " + t):
                continue
            if not re.match(rf"nr[-_ ]?0*{n['nr']}(?!\d)", arq):
                continue
            m = RE_ANEXO_TXT.search(t) or RE_ANEXO_ARQ.search(arq)
            aid = re.sub(r"[\s-]", "", m.group(1)).upper() if m else ""
            url = h if h.startswith("http") else "https://www.gov.br" + h
            novo = {"anexo": aid, "rotulo": t, "url": url, "_k": chave(url, ordem)}
            if aid not in vistos or novo["_k"] > vistos[aid]["_k"]:
                vistos[aid] = novo
        for v in vistos.values():
            v.pop("_k")
        n["pdfs"] = list(vistos.values())
        time.sleep(0.3)
    cache.write_text(json.dumps(nrs, ensure_ascii=False, indent=1), encoding="utf-8")
    return nrs


def coletar_nrs(nrs: list[dict], ger: Gerador, offline: bool) -> list[str]:
    """Gera um verbete por NR (texto principal) e por anexo publicado à parte.
    Devolve a lista de falhas parciais (PDF que não baixou: mantém a versão anterior)."""
    falhas = []
    for n in nrs:
        for p in n["pdfs"]:
            aid = p["anexo"]
            suf = ""
            if aid:
                num = re.match(r"(\d+)([A-Z]?)$", aid)
                suf = f"-anexo-{int(num.group(1)):02d}{num.group(2).lower()}" if num \
                    else f"-anexo-{aid.lower()}"
            nome = f"nr-{n['nr']:02d}{suf}.md"
            revog = re.search(r"REVOGAD", (n["titulo"] if not aid else p["rotulo"]), re.I)
            try:
                dados = baixar(p["url"], f"nr/{nome[:-3]}.pdf", offline)
                pars = pdf_nr_paragrafos(dados)
                if sum(len(x) for x in pars) < 200 and not revog:
                    raise RuntimeError("texto curto demais (PDF escaneado?)")
            except Exception as e:  # noqa: BLE001
                falhas.append(f"{nome}: {e}")
                ger.manter(nome)
                continue
            rotulo = f"NR-{n['nr']}" + (f", Anexo {aid}" if aid else "")
            meta = {
                "id": rotulo,
                "fonte": "Normas Regulamentadoras (Ministério do Trabalho e Emprego)",
                "tipo": "norma regulamentadora",
                "titulo": (n["titulo"] if not aid else re.sub(
                    r"^NR-?\s*\d+\s*-\s*(ANEXO\s+\S+\s*-\s*)?", "", p["rotulo"], flags=re.I)).strip(),
                "situacao": "revogada" if revog else "vigente",
                "url": p["url"],
                "pagina": n["pagina"],
            }
            ger.add(nome, meta, f"{rotulo} — {meta['titulo']}", pars)
    return falhas


# ---------------------------------------------------------- fontes
PLANALTO ="https://www.planalto.gov.br/ccivil_03/"
LEIS = [
    ("CLT", "CLT (Decreto-Lei 5.452/1943)", "clt", PLANALTO + "decreto-lei/del5452.htm"),
    ("CF", "Constituição Federal de 1988", "cf", PLANALTO + "constituicao/constituicao.htm"),
    ("CPC", "Código de Processo Civil (Lei 13.105/2015)", "cpc",
     PLANALTO + "_ato2015-2018/2015/lei/l13105.htm"),
    ("Lei 8.213/91", "Lei 8.213/1991 (Benefícios da Previdência)", "lei-8213",
     PLANALTO + "leis/l8213cons.htm"),
    ("Lei 8.036/90", "Lei 8.036/1990 (FGTS)", "lei-8036", PLANALTO + "leis/l8036consol.htm"),
    ("Lei 5.584/70", "Lei 5.584/1970 (Processo do Trabalho)", "lei-5584",
     PLANALTO + "leis/l5584.htm"),
    ("Lei 12.506/11", "Lei 12.506/2011 (Aviso prévio proporcional)", "lei-12506",
     PLANALTO + "_ato2011-2014/2011/lei/l12506.htm"),
    ("Lei 605/49", "Lei 605/1949 (Repouso semanal remunerado)", "lei-605",
     PLANALTO + "leis/l0605.htm"),
    ("CC", "Código Civil (Lei 10.406/2002)", "cc", PLANALTO + "leis/2002/l10406compilada.htm"),
]
NRS_LISTA = ("https://www.gov.br/trabalho-e-emprego/pt-br/assuntos/inspecao-do-trabalho/"
             "seguranca-e-saude-no-trabalho/ctpp-nrs/normas-regulamentadoras-nrs")
TST_PAG_LIVRO = "https://www.tst.jus.br/livro-de-sumulas-ojs-e-pns"
TST_LIVRO_PADRAO = "https://www.tst.jus.br/documents/d/guest/livrointernet-12-pdf"
TST_PAG_JURIS = "https://www.tst.jus.br/jurisprudencia"
TST_PREC_PADRAO = "https://www.tst.jus.br/documents/d/guest/livro-precedentes-trabalhistas-v182025"
TRT12_SUMULAS = ("https://portal.trt12.jus.br/"
                 "uniformiza%C3%A7%C3%A3odejurisprud%C3%AAncias%C3%BAmulastrtsc")
TRT12_TESES = "https://portal.trt12.jus.br/teses-juridicas"


def descobrir_link(pagina: str, padrao: str, padrao_url: str, offline: bool) -> str:
    """Acha na pagina do TST o link da edicao mais recente do PDF."""
    if offline:
        return padrao_url
    try:
        t = decodificar(baixar(pagina, "pagina_" + re.sub(r"\W", "_", pagina[-30:]) + ".html"))
        achados = re.findall(r'href="([^"]*' + padrao + r'[^"]*)"', t)
        if achados:
            u = html.unescape(achados[0])
            return u if u.startswith("http") else "https://www.tst.jus.br" + u
    except Exception as e:  # noqa: BLE001
        log(f"  aviso: nao achei link novo em {pagina} ({e}); usando o conhecido")
    return padrao_url


def executar(offline: bool) -> tuple[dict, list[dict], list[dict]]:
    mudancas = {"novos": [], "alterados": [], "removidos": []}
    indice: list[dict] = []
    status: list[dict] = []

    def rodar(nome, url, arquivo_bruto, funcao, geradores):
        t0 = time.time()
        reg = {"fonte": nome, "url": url, "coletado_em": HOJE}
        try:
            dados = baixar(url, arquivo_bruto, offline)
            reg["sha256"] = hashlib.sha256(dados).hexdigest()
            reg["bytes"] = len(dados)
            funcao(dados)
            total = 0
            for g in geradores:
                total += g.gravar(mudancas)
                indice.extend(g.indice)
            if total == 0:
                raise RuntimeError("nenhum verbete extraido")
            reg.update(status="ok", verbetes=total)
            log(f"OK   {nome}: {total} verbetes ({time.time() - t0:.0f}s)")
        except Exception as e:  # noqa: BLE001
            reg.update(status="FALHA", erro=str(e)[:300])
            log(f"FALHA {nome}: {e}")
            log(traceback.format_exc())
            for g in geradores:  # mantém o que já existia no índice
                indice.extend(indice_existente(g.pasta))
        status.append(reg)

    for sigla, nome, pasta, url in LEIS:
        fonte = {"sigla": sigla, "nome": nome, "url": url}
        g = Gerador(f"legislacao/{pasta}")
        rodar(nome, url, f"{pasta}.html", lambda d, f=fonte, g=g: extrair_lei(d, f, g), [g])

    t0 = time.time()
    reg = {"fonte": "Normas Regulamentadoras (MTE)", "url": NRS_LISTA, "coletado_em": HOJE}
    gnr = Gerador("nrs")
    try:
        nrs = descobrir_nrs(offline)
        falhas = coletar_nrs(nrs, gnr, offline)
        falhas += [f"NR-{n['nr']}: página não abriu ({n['erro']})" for n in nrs if n.get("erro")]
        falhas += [f"NR-{n['nr']}: nenhum PDF achado na página" for n in nrs
                   if not n["pdfs"] and not n.get("erro")]
        total = gnr.gravar(mudancas)
        indice.extend(gnr.indice)
        if total == 0:
            raise RuntimeError("nenhum verbete extraido")
        reg.update(status="ok", verbetes=total)
        if falhas:
            reg["avisos"] = falhas[:30]
            for f in falhas:
                log(f"  aviso NR: {f}")
        log(f"OK   Normas Regulamentadoras: {total} verbetes, {len(falhas)} avisos "
            f"({time.time() - t0:.0f}s)")
    except Exception as e:  # noqa: BLE001
        reg.update(status="FALHA", erro=str(e)[:300])
        log(f"FALHA Normas Regulamentadoras: {e}")
        log(traceback.format_exc())
        indice.extend(indice_existente(gnr.pasta))
    status.append(reg)

    url = descobrir_link(TST_PAG_LIVRO, r"livrointernet-[^\"]*-pdf", TST_LIVRO_PADRAO, offline)
    gs = {v[0]: Gerador(f"tst/{v[0]}") for v in TIPOS_TST.values()}
    rodar("TST — Livro de Súmulas, OJs e PNs", url, "tst_livro_sumulas.pdf",
          lambda d, u=url: extrair_livro_sumulas(d, {"url": u}, gs), list(gs.values()))

    url = descobrir_link(TST_PAG_JURIS, r"livro-precedentes-trabalhistas", TST_PREC_PADRAO, offline)
    gp = {v[0]: Gerador(f"precedentes/{v[0]}") for v in PASTAS_PREC.values()}
    rodar("TST — Precedentes Trabalhistas (STF/TST)", url, "tst_livro_precedentes.pdf",
          lambda d, u=url: extrair_livro_precedentes(d, {"url": u}, gp),
          [g for g in gp.values()])

    g = Gerador("trt12/sumulas")
    rodar("TRT-12 — Súmulas", TRT12_SUMULAS, "trt12_sumulas.html",
          lambda d: extrair_trt12_sumulas(d, {"url": TRT12_SUMULAS}, g), [g])
    g2 = Gerador("trt12/teses-juridicas")
    rodar("TRT-12 — Teses Jurídicas", TRT12_TESES, "trt12_teses.html",
          lambda d: extrair_trt12_teses(d, {"url": TRT12_TESES}, g2), [g2])

    return mudancas, indice, status


def indice_existente(pasta: Path) -> list[dict]:
    itens = []
    for c in sorted(pasta.rglob("*.md")) if pasta.exists() else []:
        meta = {}
        for linha in c.read_text(encoding="utf-8").split("\n")[1:]:
            if linha == "---":
                break
            k, _, v = linha.partition(": ")
            try:
                meta[k] = json.loads(v)
            except json.JSONDecodeError:
                meta[k] = v
        itens.append({"id": meta.get("id"), "rotulo": meta.get("id"),
                      "titulo": meta.get("titulo") or meta.get("localizacao", ""),
                      "situacao": meta.get("situacao", ""),
                      "arquivo": c.relative_to(BASE).as_posix(),
                      "fonte": meta.get("url", "")})
    return itens


# ---------------------------------------------------------- índices
def gravar_indices(mudancas: dict, indice: list[dict], status: list[dict]) -> None:
    (BASE / "indice.json").write_text(
        json.dumps(indice, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    anterior = {}
    arq_fontes = BASE / "fontes.json"
    if arq_fontes.exists():
        anterior = {f["fonte"]: f for f in json.loads(arq_fontes.read_text(encoding="utf-8"))}
    for s in status:  # fonte que falhou mantém a data do último sucesso
        if s["status"] != "ok" and s["fonte"] in anterior:
            s["ultimo_sucesso"] = anterior[s["fonte"]].get("ultimo_sucesso",
                                                            anterior[s["fonte"]].get("coletado_em"))
        elif s["status"] == "ok":
            s["ultimo_sucesso"] = HOJE
    arq_fontes.write_text(json.dumps(status, ensure_ascii=False, indent=1),
                          encoding="utf-8", newline="\n")

    linhas = ["# Índice da Base Trabalhista", "",
              f"Gerado em {HOJE}. Um arquivo por verbete em `verbetes/`. "
              "Busca rápida: `indice.json` (campos id, titulo, situacao, arquivo).", "",
              "| Fonte | Situação da última coleta | Último sucesso | Verbetes |",
              "|---|---|---|---|"]
    for s in status:
        linhas.append(f"| [{s['fonte']}]({s['url']}) | {s['status']} | "
                      f"{s.get('ultimo_sucesso', '-')} | {s.get('verbetes', '-')} |")
    grupos: dict[str, list[dict]] = {}
    for i in indice:
        grupos.setdefault("/".join(i["arquivo"].split("/")[1:-1]), []).append(i)
    for g, itens in grupos.items():
        linhas += ["", f"## {g}", ""]
        for i in itens:
            sit = f" — *{i['situacao']}*" if i["situacao"] not in ("", "vigente") else ""
            tit = f" — {i['titulo'][:140]}" if i["titulo"] else ""
            linhas.append(f"- [{i['rotulo']}]({i['arquivo']}){tit}{sit}")
    (BASE / "INDICE.md").write_text("\n".join(linhas) + "\n", encoding="utf-8", newline="\n")

    ua = [f"# Última atualização — {HOJE}", ""]
    for s in status:
        extra = f" (erro: {s['erro']})" if s["status"] != "ok" else f" — {s['verbetes']} verbetes"
        ua.append(f"- {s['fonte']}: **{s['status']}**{extra}")
    for k in ("novos", "alterados", "removidos"):
        ua += ["", f"## {k.capitalize()} ({len(mudancas[k])})", ""]
        ua += [f"- {a}" for a in mudancas[k][:500]]
        if len(mudancas[k]) > 500:
            ua.append(f"- ... e mais {len(mudancas[k]) - 500}")
    (BASE / "ULTIMA_ATUALIZACAO.md").write_text("\n".join(ua) + "\n", encoding="utf-8",
                                                 newline="\n")


# ---------------------------------------------------------- git
def git(*args: str) -> str:
    r = subprocess.run(["git", "-C", str(BASE), *args], capture_output=True,
                       text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def publicar(mudancas: dict) -> None:
    git("add", "-A", "verbetes", "INDICE.md", "indice.json", "fontes.json",
        "ULTIMA_ATUALIZACAO.md", "guias")
    if not git("status", "--porcelain", "--", "verbetes", "indice.json", "guias"):
        log("Git: nenhum verbete mudou; sem commit.")
        git("reset", "-q")
        return
    st = [l.split("\t")[0][0] for l in
          git("diff", "--cached", "--name-status", "--", "verbetes").splitlines() if l]
    msg = (f"Atualização semanal {HOJE}: {st.count('A')} novos, "
           f"{st.count('M')} alterados, {st.count('D')} removidos")
    git("commit", "-q", "-m", msg)
    ramo = git("rev-parse", "--abbrev-ref", "HEAD")
    git("pull", "--rebase", "-q", "origin", ramo)
    git("push", "-q", "origin", ramo)
    log(f"Git: enviado ao GitHub ({ramo}) — {msg}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-git", action="store_true")
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    log("=== Início da atualização ===")
    mudancas, indice, status = executar(a.offline)
    gravar_indices(mudancas, indice, status)
    log(f"Resumo: {len(mudancas['novos'])} novos, {len(mudancas['alterados'])} alterados, "
        f"{len(mudancas['removidos'])} removidos")
    if not a.sem_git:
        try:
            publicar(mudancas)
        except Exception as e:  # noqa: BLE001
            log(f"FALHA no envio ao GitHub: {e}")
            return 2
    falhas = [s for s in status if s["status"] != "ok"]
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
