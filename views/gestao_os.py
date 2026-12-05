import hashlib
import json
import logging

import streamlit as st

import pandas as pd

import io

import os

import re

import time

import sqlite3
import unicodedata

from datetime import datetime

from services.hf_sync import backup_local_para_nuvem_async
from views.cadastro_clientes import migrar_clientes, buscar_cliente, render_cadastro_clientes

from docx import Document

from docx.enum.text import WD_ALIGN_PARAGRAPH

from docx.shared import Pt, RGBColor

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from openpyxl.styles import Font, Alignment, PatternFill

from openpyxl.utils import get_column_letter



_log = logging.getLogger(__name__)

BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))



# ==========================================

# CONEXÃO ISOLADA E SEGURA

# ==========================================

def conectar_db_seguro():

    """Garante uma conexão nova e exclusiva para evitar o erro de 'closed database'"""

    db_path = os.path.join(BASE_DIR, "eeprom_master.db")

    conn = sqlite3.connect(db_path, timeout=30.0)

    conn.execute("PRAGMA foreign_keys = ON;")

    return conn



# ==========================================

# EXPORTAÇÃO EXCEL AGRUPADA (COM TOTAL E ESPAÇO)

# ==========================================

def limpar_caracteres_excel(valor):
    """Limpa somente caracteres incompatíveis com XML 1.0 / Excel."""
    if not isinstance(valor, str):
        return valor
    # XML 1.0: TAB, LF, CR e caracteres gráficos permitidos.
    valor = "".join(
        ch for ch in valor
        if ord(ch) in (9, 10, 13)
        or 0x20 <= ord(ch) <= 0x7E
        or 0xA0 <= ord(ch) <= 0xD7FF
        or 0xE000 <= ord(ch) <= 0xFFFD
        or 0x10000 <= ord(ch) <= 0x10FFFF
    )
    return valor[:32767]  # Limite de caracteres por célula do Excel.


def escrever_linha_excel(ws, valores):
    """Grava células sem interpretar descrições recebidas como fórmulas."""
    from datetime import date, datetime
    import math
    import numbers

    linha = ws.max_row + 1
    for coluna, valor in enumerate(valores, start=1):
        # Tratar valores nulos (None, NaN, pd.NA, NaT).
        try:
            ausente = pd.isna(valor)
            if isinstance(ausente, (bool, numbers.Integral)) and ausente:
                valor = None
        except (TypeError, ValueError):
            pass

        if valor is None:
            ws.cell(row=linha, column=coluna, value=None)
            continue

        if isinstance(valor, str):
            texto = limpar_caracteres_excel(valor)
            celula = ws.cell(row=linha, column=coluna, value=texto)
            # openpyxl trata strings começando com '=' como fórmulas.
            # Aqui o texto original deve continuar sendo texto.
            celula.data_type = "s"
        elif isinstance(valor, numbers.Real):
            numero = float(valor)
            ws.cell(row=linha, column=coluna, value=valor if math.isfinite(numero) else None)
        elif isinstance(valor, (datetime, date, pd.Timestamp)):
            if getattr(valor, "tzinfo", None) is not None:
                valor = valor.replace(tzinfo=None)
            ws.cell(row=linha, column=coluna, value=valor)
        else:
            celula = ws.cell(row=linha, column=coluna, value=limpar_caracteres_excel(str(valor)))
            celula.data_type = "s"


def gerar_excel_agrupado(df):
    """Exporta por cliente/FP, com subtotais e XML validado antes do download."""
    import zipfile
    from xml.etree import ElementTree

    if df.empty:
        return io.BytesIO()

    df_sorted = df.copy()
    df_sorted.columns = [limpar_caracteres_excel(str(c)) for c in df_sorted.columns]
    if "Flash Point" in df_sorted.columns:
        df_sorted["Flash Point"] = df_sorted["Flash Point"].fillna("SEM_FP").astype(str)
        df_sorted = df_sorted.sort_values(by=["Flash Point"])

    wb = Workbook()
    ws = wb.active
    ws.title = "Faturamento"
    headers = list(df_sorted.columns)
    for col_num, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_num, value=header)
        cell.data_type = "s"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E88E5", end_color="1E88E5", fill_type="solid")
    for col_num, _ in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(col_num)].width = 22

    bold_font = Font(bold=True)
    total_fill = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")

    if "Flash Point" in df_sorted.columns:
        for fp, group in df_sorted.groupby("Flash Point", sort=False):
            for _, row in group.iterrows():
                escrever_linha_excel(ws, row.tolist())

            row_total = [""] * len(headers)
            row_total[headers.index("Flash Point")] = fp
            if "Descrição" in headers:
                row_total[headers.index("Descrição")] = "TOTAL DO CLIENTE"
            elif "Veículo" in headers:
                row_total[headers.index("Veículo")] = "TOTAL DO CLIENTE"
            if "Valor" in headers:
                # Usa a mesma interpretação numérica do restante do sistema.
                row_total[headers.index("Valor")] = sum(
                    higienizar_valor_monetario_para_calculo(v) for v in group["Valor"]
                )
            escrever_linha_excel(ws, row_total)
            current_row = ws.max_row
            for col_num in range(1, len(headers) + 1):
                cell = ws.cell(row=current_row, column=col_num)
                cell.font = bold_font
                cell.fill = total_fill
            escrever_linha_excel(ws, [""] * len(headers))
    else:
        for _, row in df_sorted.iterrows():
            escrever_linha_excel(ws, row.tolist())

    if "Valor" in headers:
        val_idx = headers.index("Valor") + 1
        for r in range(2, ws.max_row + 1):
            cell = ws.cell(row=r, column=val_idx)
            if isinstance(cell.value, (int, float)):
                cell.number_format = '"R$" #,##0.00'

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    # Verifica que o ZIP do XLSX e todos os documentos XML são legíveis.
    with zipfile.ZipFile(output) as pacote:
        if pacote.testzip() is not None:
            raise ValueError("Arquivo XLSX com conteúdo ZIP inválido")
        for nome in pacote.namelist():
            if nome.endswith((".xml", ".rels")):
                ElementTree.fromstring(pacote.read(nome))
    output.seek(0)
    return output


# ==========================================

# REGRAS DE ENGENHARIA AUTOMOTIVA

# ==========================================

# Identificadores aceitos na coluna Tipo, inclusive sufixos numéricos da família MD1.
SISTEMA_TARIFA_FP = re.compile(
    r"(?<![A-Z0-9])(?:MCM[ ._-]*2[ ._-]*1|MD[ ._-]*1[ ._-]*C[SE](?:[ ._-]*[0-9]+)?|EMS[ ._-]*10)(?![A-Z0-9])",
    re.I,
)
STAGE_2 = re.compile(r"(?<![A-Z0-9])S[ ._-]*T[ ._-]*(?:A[ ._-]*)?G[ ._-]*(?:E[ ._-]*)?2(?![A-Z0-9])", re.I)
MOD_OFF_FP = re.compile(r"(?<![A-Z0-9])(?:MOD|OFF|MODOFF|ST(?:AG(?:E)?|G)[ ._-]*1)(?![A-Z0-9])", re.I)


def ano_modelo_fp(valor):
    # Aceita ano numérico de Excel e pares fabricação/modelo, como 2023/24.
    match = re.fullmatch(r"((?:19|20)\d{2})(?:[.,]0+|\s*/\s*((?:19|20)\d{2}|\d{2}))?", str(valor).strip())
    if not match:
        return None
    ano, modelo = match.groups()
    if modelo and len(modelo) == 2:
        seguinte = int(ano) + 1
        return seguinte if seguinte % 100 == int(modelo) else int(ano[:2] + modelo)
    return int(modelo or ano)


def aplica_tarifa_fp(linha):
    anos_modelo = []
    anos = []
    for coluna, valor in linha.items():
        nome = unicodedata.normalize("NFKD", str(coluna).lower())
        nome = re.sub(r"[^a-z0-9]", "", nome)
        if nome == "tipo" and SISTEMA_TARIFA_FP.search(str(valor)):
            return True
        if nome in {"anomodelo", "anodomodelo", "anofabricacaomodelo", "anofabmod", "anomod"}:
            anos_modelo.append(ano_modelo_fp(valor))
        elif nome in {"ano", "anoveiculo", "anodoveiculo"}:
            anos.append(ano_modelo_fp(valor))
    modelos_validos = [ano for ano in anos_modelo if ano is not None]
    return any(ano is not None and ano > 2023 for ano in (modelos_validos or anos))


def _texto(valor):
    if valor is None or (not isinstance(valor, str) and pd.isna(valor)):
        return ""
    return str(valor).upper().strip()


def _eh_stage2(descricao):
    return bool(re.search(r"(?<![A-Z0-9])(?:STAGE|STAG|STG|STA)\s*[-_]?\s*2(?![0-9])", descricao))


def _eh_off(descricao):
    # FPF costuma anexar sufixos à sigla OFF: OFFbrs, OFFdpf, OFFF.
    return bool(re.search(
        r"(?<![A-Z0-9])OFF(?=$|[^A-Z0-9]|BRS\b|DPF\b|WEB\b|F\b)"
        r"|(?<![A-Z0-9])(?:CAT|SCR|EGR|DPF|ARLA)OFF(?=$|[^A-Z0-9])"
        r"|(?<=420)OFF(?=$|[^A-Z0-9]|BRS\b|DPF\b)",
        descricao))


def _eh_mod(descricao):
    return bool(re.search(
        r"(?<![A-Z0-9])(?:MOD|STG\s*1|STAGE\s*1)(?![A-Z0-9])",
        descricao))


def _eh_p0420(descricao):
    return bool(re.search(r"(?<![A-Z0-9])P\s*0?\s*420(?![0-9])", descricao))


def classificar_servico(linha):
    """Retorna (valor ou None, status). Nunca infere preços de serviços desconhecidos."""
    descricao = _texto(linha.get("Descrição", linha.get("Nome arquivo", "")))
    veiculo = _texto(linha.get("Veículo", linha.get("Fabricante", "")))

    if re.fullmatch(r"(?:TOTAL|SUBTOTAL)(?:\s+.*)?", descricao):
        return 0.0, "TOTAL"
    especial = any(f in veiculo for f in (
        "NEW HOLLAND", "VALTRA", "CASE", "MASSEY", "CLAAS",
        "DEERE", "FENDT", "JACTO", "VOLVO CE"
    )) and "VOLVO TRUCK" not in veiculo

    p420 = _eh_p0420(descricao)
    mod = _eh_mod(descricao)
    off = _eh_off(descricao)
    stage2 = _eh_stage2(descricao)
    valores = []
    if p420:
        valores.append((200.0, "P0420"))
    if mod and p420:
        valores.append((1400.0 if especial else 650.0, "MOD + P0420"))
    if stage2:
        valores.append((1400.0 if especial else 650.0, "STAG 2"))
    if mod or off:
        valores.append((700.0 if especial else 350.0,
                        "MOD" if mod else "OFF"))

    # Regra especial vigente na main: sistemas selecionados na coluna Tipo
    # e/ou ano modelo superior a 2023. Não soma serviços; maior valor vence.
    if aplica_tarifa_fp(linha):
        if stage2:
            valores.append((1600.0, "STAG 2 - TARIFA FP"))
        if mod or off:
            valores.append((1200.0, "MOD/OFF - TARIFA FP"))

    if valores:
        valor, tipo = max(valores, key=lambda x: x[0])
        return valor, tipo

    if re.search(r"(?<![A-Z0-9])(?:ORI|ORIGINAL)(?![A-Z0-9])", descricao):
        return 0.0, "ORI (não cobrado)"
    if re.search(r"(?<![A-Z0-9])(?:NO COBRE|NÃO COBRE)(?![A-Z0-9])", descricao):
        return 0.0, "SEM COBRANÇA (confirmar)"

    # Se houver Valor preenchido na planilha, preserve-o para análise manual.
    # Não inventa preço para DTC, testes, arquivos desconhecidos etc.
    return None, "REVISÃO MANUAL"


def calcular_valor_inicial(linha):
    return classificar_servico(linha)[0]


def _id_arquivo_normalizado(valor):
    if valor is None or pd.isna(valor):
        return ""
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    texto = str(valor).strip().upper()
    if re.fullmatch(r"\d+\.0+", texto):
        texto = texto.split(".")[0]
    return re.sub(r"\s+", " ", texto)



def limpar_linhas_estruturais_fp(df):
    """Retira separadores e totais gerados pela exportação; nunca remove serviço real."""
    base = df.copy()
    # Algumas planilhas já filtradas têm uma linha vazia após cada subtotal.
    sem_conteudo = base.apply(
        lambda linha: all(
            pd.isna(v) or (isinstance(v, str) and not v.strip())
            for v in linha
        ), axis=1
    )
    descricao = base["Descrição"].fillna("").astype(str).str.strip() if "Descrição" in base else pd.Series("", index=base.index)
    # Só trata texto de total como linha estrutural quando não existe Arquivo ID.
    identificador = base["Nº Mapa"] if "Nº Mapa" in base else pd.Series(None, index=base.index)
    sem_mapa = identificador.isna() | identificador.astype(str).str.strip().isin(("", "nan", "None"))
    soma_exportada = descricao.str.match(r"^(?:TOTAL(?:\s+DO\s+CLIENTE)?|SUBTOTAL)(?:\s|$)", case=False) & sem_mapa
    removidas = int((sem_conteudo | soma_exportada).sum())
    return base.loc[~(sem_conteudo | soma_exportada)].reset_index(drop=True), removidas


@st.cache_data(show_spinner=False, max_entries=6)
def ler_planilha_fp_cached(nome, conteudo):
    """Armazena a leitura por conteúdo; não reinterpreta arquivos a cada clique."""
    nome = nome.lower()
    if nome.endswith(".csv"):
        import csv
        # O arquivo FP usa ';', mas planilhas já filtradas podem usar ','.
        texto = None
        for encoding in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                texto = conteudo.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if texto is None:
            raise ValueError("Não foi possível identificar a codificação do CSV.")
        amostra = texto[:16000]
        try:
            separador = csv.Sniffer().sniff(amostra, delimiters=";,\t").delimiter
        except csv.Error:
            separador = ";" if amostra.count(";") >= amostra.count(",") else ","
        tabela = pd.read_csv(io.StringIO(texto), sep=separador, dtype={"Arquivo ID": "string", "Nº Mapa": "string", "FlashPoint": "string", "Flash Point": "string"})
    else:
        tabela = pd.read_excel(io.BytesIO(conteudo), dtype={"Arquivo ID": "string", "Nº Mapa": "string", "FlashPoint": "string", "Flash Point": "string"})
    tabela.columns = [limpar_caracteres_excel(str(c).strip()) for c in tabela.columns]
    for col in list(tabela.columns):
        # normaliza espaços e grafias sem trocar os nomes do cliente ou serviço
        chave = re.sub(r"\s+", "", col).casefold()
        if chave == "flashpoint" and col != "Flash Point":
            tabela.rename(columns={col: "Flash Point"}, inplace=True)
    aliases = {"Arquivo ID": "Nº Mapa", "Fabricante": "Veículo",
               "Matrícula": "Placa", "Nome arquivo": "Descrição", "Dada": "Data"}
    tabela.rename(columns=aliases, inplace=True, errors="ignore")
    if tabela.columns.duplicated().any():
        repetidas = tabela.columns[tabela.columns.duplicated()].tolist()
        raise ValueError(f"Colunas duplicadas após normalização: {repetidas}")
    obrigatorias = {"Flash Point", "Nº Mapa", "Descrição"}
    if not obrigatorias.issubset(tabela.columns):
        raise ValueError(f"Faltam colunas: {sorted(obrigatorias - set(tabela.columns))}. Confirme se é uma lista FP ou relatório filtrado.")
    return tabela


def preparar_relatorio_os(df):
    """Lê uma planilha já faturada sem recalcular nem perder o valor aprovado.

    As linhas de subtotal, separação e registros sem identificação são
    separados em relatórios de conferência, nunca vendidos como serviços.
    """
    base, removidas = limpar_linhas_estruturais_fp(df)
    ids = base["Nº Mapa"].map(_id_arquivo_normalizado)
    fps = base["Flash Point"].map(_id_arquivo_normalizado)
    invalidos = ids.eq("") | fps.eq("")
    rejeitados = base.loc[invalidos].copy()
    validos = base.loc[~invalidos].copy().reset_index(drop=True)
    if "Valor" not in validos.columns:
        raise ValueError("Relatório filtrado sem coluna 'Valor'. Use o modo Lista FP original.")
    if validos.empty:
        raise ValueError("Nenhuma linha com FP e Arquivo ID válidos foi encontrada.")
    validos["Valor"] = validos["Valor"].map(higienizar_valor_monetario_para_calculo)
    # O relatório filtrado é uma fonte já precificada: não atribui tarifas novas.
    # Valores ausentes ou zerados são separados para conferência.
    sem_preco = validos["Valor"] <= 0
    pendentes = validos.loc[sem_preco].copy()
    validos = validos.loc[~sem_preco].copy()
    validos["_fp_key"] = validos["Flash Point"].map(_id_arquivo_normalizado)
    validos["_id_key"] = validos["Nº Mapa"].map(_id_arquivo_normalizado)
    validos["_ordem"] = range(len(validos))
    validos = validos.sort_values(["Valor", "_ordem"], kind="stable")
    grupos = validos.groupby(["_fp_key", "_id_key"], sort=False).size()
    final = validos.drop_duplicates(["_fp_key", "_id_key"], keep="last")
    auditoria = []
    for chave, n in grupos.items():
        if n > 1:
            linha = final.loc[(final["_fp_key"] == chave[0]) & (final["_id_key"] == chave[1])].iloc[0]
            auditoria.append({"Flash Point": linha["Flash Point"], "Nº Mapa": linha["Nº Mapa"],
                "Ocorrências": int(n), "Valor cobrado": float(linha["Valor"])})
    final = final.sort_values("_ordem").drop(columns=["_fp_key", "_id_key", "_ordem"]).reset_index(drop=True)
    return final, pd.DataFrame(auditoria), rejeitados, pendentes, removidas


@st.cache_data(show_spinner=False, max_entries=4)
def excel_fp_cached(df):
    return gerar_excel_agrupado(df).getvalue()


def consolidar_cobrancas_por_arquivo(df, decisoes=None):
    """Uma cobrança por FP + Arquivo ID, pelo maior valor; desempate por data."""
    for coluna in ("Nº Mapa", "Flash Point", "Descrição"):
        if coluna not in df.columns:
            raise ValueError(f"Coluna obrigatória ausente: {coluna} (Arquivo ID / Flash Point / Descrição). Confira o cabeçalho da planilha FP.")

    base, linhas_estruturais = limpar_linhas_estruturais_fp(df)
    base["_posicao"] = range(len(base))
    base["_fp"] = base["Flash Point"].map(_id_arquivo_normalizado)
    base["_id"] = base["Nº Mapa"].map(_id_arquivo_normalizado)
    sem_id = base["_fp"].eq("") | base["_id"].eq("")
    base["_chave"] = [
        ("SEM_ID", i) if vazio else ("ARQUIVO", fp, arq)
        for i, (vazio, fp, arq) in enumerate(zip(sem_id, base["_fp"], base["_id"]))
    ]
    if "Data" in base:
        base["_data"] = pd.to_datetime(base["Data"], format="%d/%m/%Y %H:%M", errors="coerce")
    else:
        base["_data"] = pd.NaT

    classificados = base.apply(classificar_servico, axis=1)
    base["_preco"] = classificados.map(lambda x: x[0])
    base["_tipo"] = classificados.map(lambda x: x[1])
    decisoes = decisoes or {}
    for pos, preco in decisoes.items():
        pos = int(pos)
        if 0 <= pos < len(base) and pd.isna(base.at[pos, "_preco"]):
            base.at[pos, "_preco"] = float(preco)
            base.at[pos, "_tipo"] = "VALOR MANUAL" if float(preco) > 0 else "ISENTO MANUAL"
    pendentes = base.loc[base["_preco"].isna()].copy()
    pendentes["Linha importada"] = pendentes["_posicao"] + 2
    # Inclui todo registro não identificado na conferência, ainda que o ID tenha
    # outro serviço reconhecido (o operador pode descobrir um preço maior).
    colunas_pendentes = [c for c in
        ["Linha importada", "Flash Point", "Nº Mapa", "Cliente", "Veículo", "Descrição", "Data", "_tipo"]
        if c in pendentes.columns]
    pendentes = pendentes[colunas_pendentes].rename(columns={"_tipo": "Situação"})

    validos = base.loc[base["_preco"].notna()].copy()
    validos["_preco"] = validos["_preco"].astype(float)
    # Para mesmo valor, o envio mais recente vence; sem data válida,
    # desempata pela ordem de importação.
    ordenado = validos.sort_values(
        ["_preco", "_data", "_posicao"], kind="stable", na_position="first"
    )
    eleitos = ordenado.drop_duplicates(subset="_chave", keep="last")
    eleitos = eleitos.loc[eleitos["_preco"] > 0].sort_values("_posicao")
    eleitos["Valor"] = eleitos["_preco"]
    # Auditoria vetorizada: evita varrer todo o DataFrame uma vez para cada ID.
    auditoria = []
    contagem = base.groupby("_chave", sort=False).agg(
        ocorrencias=("_posicao", "size"),
        pendencias=("_preco", lambda coluna: int(coluna.isna().sum())),
    )
    vencedores = {
        linha["_chave"]: linha
        for _, linha in ordenado.drop_duplicates(subset="_chave", keep="last").iterrows()
    }
    for chave, dados in contagem.loc[contagem["ocorrencias"] > 1].iterrows():
        escolhido = vencedores.get(chave)
        if escolhido is None:
            continue
        auditoria.append({
            "Flash Point": escolhido["Flash Point"],
            "Nº Mapa": escolhido["Nº Mapa"],
            "Ocorrências": int(dados["ocorrencias"]),
            "Serviço cobrado": escolhido["Descrição"],
            "Valor cobrado": float(escolhido["_preco"]),
            "Registros sem classificação": int(dados["pendencias"]),
        })
    internas = ["_posicao", "_fp", "_id", "_chave", "_data", "_preco", "_tipo"]
    return eleitos.drop(columns=internas), pd.DataFrame(auditoria), int(sem_id.sum()), pendentes


def limpar_descricao_os(desc):

    desc = str(desc).upper().strip()

    match = re.search(r'P\s*0?\s*420', desc)

    if match: 

        return f"MOD OFF {match.group(0).replace(' ', '')}" if "MOD" in desc and "OFF" in desc else f"MOD {match.group(0).replace(' ', '')}" if "MOD" in desc else f"OFF {match.group(0).replace(' ', '')}" if "OFF" in desc else match.group(0).replace(" ", "")

    if _eh_stage2(desc): return "STAG 2"

    return "MOD" if "MOD" in desc else "OFF" if "OFF" in desc else desc



def higienizar_valor_monetario_para_calculo(val):

    if pd.isna(val) or str(val).strip() == "": return 0.0

    val = str(val).upper().replace("R$", "").strip()

    try: 

        return float(val.replace(".", "").replace(",", ".") if "." in val and "," in val else val.replace(",", "."))

    except: 

        return 0.0



def modificar_modelo_docx(modelo_bytes, flash_point, cliente_nome, city, contato, linhas_tabela, total_valor):

    doc = Document(io.BytesIO(modelo_bytes))

    for t in doc.tables:

        for row in t.rows:

            if len(row.cells) >= 2:

                txt = row.cells[0].text.upper().strip()

                if "CLIENTE:" in txt: row.cells[1].text = f"{cliente_nome} - {flash_point}"

                elif "CIDADE:" in txt: row.cells[1].text = city

                elif "CONTATO:" in txt: row.cells[1].text = contato



    linhas_validas = [l for l in linhas_tabela if pd.notna(l.get("Valor")) and str(l.get("Valor")).strip() not in ["", "NAN", "0", "0.0"]]

    tabela_servicos = next((t for t in doc.tables if len(t.rows) > 0 and "Nº MAPA" in t.rows[0].cells[0].text.upper()), None)



    if tabela_servicos:

        for i, linha in enumerate(linhas_validas):

            idx = i + 1  

            row_cells = tabela_servicos.add_row().cells if idx >= len(tabela_servicos.rows) else tabela_servicos.rows[idx].cells

            val_fmt = f"R$ {higienizar_valor_monetario_para_calculo(linha.get('Valor', 0)):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

            dados = [str(linha.get("Nº Mapa", "")), str(linha.get("Data", "")), str(linha.get("Veículo", "")), str(linha.get("Placa", "")), limpar_descricao_os(linha.get("Descrição", "")), val_fmt]



            for c_idx, val in enumerate(dados):

                if c_idx < len(row_cells):

                    row_cells[c_idx].text = val

                    for p in row_cells[c_idx].paragraphs:

                        if c_idx in [0, 1, 3, 5]: p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                        for r in p.runs: r.font.name = 'Arial'; r.font.size = Pt(10)

        while len(tabela_servicos.rows) > len(linhas_validas) + 1: 

            tabela_servicos._tbl.remove(tabela_servicos.rows[len(linhas_validas) + 1]._tr)



    val_tot_fmt = f"{float(total_valor if pd.notna(total_valor) else 0.0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    for t in doc.tables:

        for row in t.rows:

            if any("TOTAL" in c.text.upper() for c in row.cells):

                for c in row.cells:

                    if "R$" in c.text or "NAN" in c.text.upper() or c.text.strip() == "":

                        c.text = f"R$ {val_tot_fmt}"

                        for p in c.paragraphs:

                            p.alignment = WD_ALIGN_PARAGRAPH.LEFT

                            for r in p.runs: r.bold = True; r.font.name = 'Arial'; r.font.size = Pt(12); r.font.color.rgb = RGBColor(234, 88, 12)

    target = io.BytesIO()

    doc.save(target)

    target.seek(0)

    return target



# ==========================================

# RENDERIZAÇÃO INTERFACE GESTÃO E OS

# ==========================================

def _atualizar_base_os(assinatura, df_filtrado):
    """Atualiza a fonte da OS e retira downloads pendentes da outra aba."""
    fonte_mudou = st.session_state.get("_excel_fp_assinatura") != assinatura
    st.session_state.df_filtrado = df_filtrado
    if not fonte_mudou:
        return
    st.session_state["_excel_fp_assinatura"] = assinatura
    st.session_state.pop("excel_fp_pronto", None)
    if st.session_state.pop("os_rascunho", None) is not None:
        st.session_state["_os_fontes_alteradas"] = True
        # O fragmento da planilha não redesenha sozinho a aba Gerar OS.
        # Apenas se houver um download a retirar, refaz a página uma vez.
        st.rerun()


def _assinatura_os(assinatura_planilha, modelo_bytes, fp, nome, cidade, contato, linhas, total):
    """Vincula o arquivo gerado a todos os dados que foram usados nele."""
    # Os campos de serviço do DOCX são renderizados em texto; preservar a
    # ordem das linhas é necessário para detectar exclusões/reordenações.
    campos = ("Nº Mapa", "Data", "Veículo", "Placa", "Descrição", "Valor")
    servicos = [[str(linha.get(campo, "")) for campo in campos] for linha in linhas]
    origem = [assinatura_planilha, hashlib.sha256(modelo_bytes).hexdigest(),
              fp, nome, cidade, contato, servicos, float(total)]
    return hashlib.sha256(json.dumps(origem, ensure_ascii=False).encode("utf-8")).hexdigest()


@st.fragment
def _render_processamento_fragment():
    """Evita que interações e uploads recarreguem todas as abas e o aplicativo."""
    conn = conectar_db_seguro()
    try:
        cursor = conn.cursor()
        with st.container():

            st.subheader("Processamento Inteligente (Suporte a Múltiplos Arquivos)")

            arquivos_carregados = st.file_uploader("Arraste uma ou mais planilhas de faturamento:", type=["xlsx", "xls", "csv"], accept_multiple_files=True)



            if not arquivos_carregados:
                _atualizar_base_os(None, None)
            else:
                fonte_processada = False
                try:

                    dfs = []
                    for arquivo in arquivos_carregados:
                        df_temp = ler_planilha_fp_cached(arquivo.name, arquivo.getvalue())
                        dfs.append(df_temp)

                    if dfs:
                        df_entrada = pd.concat(dfs, ignore_index=True)
                        relatorio_sugerido = "Valor" in df_entrada.columns and (
                            "T" in df_entrada.columns or
                            any("fechamento" in arquivo.name.lower() or "relatorio_final" in arquivo.name.lower() for arquivo in arquivos_carregados))
                        modo = st.radio(
                            "Tipo de planilha",
                            ["Relatório já filtrado (para gerar OS)", "Lista FP original (calcular cobranças)"],
                            index=0 if relatorio_sugerido else 1,
                            horizontal=True, key="modo_importacao_gestao",
                            help="Relatórios filtrados mantêm o Valor aprovado; lista FP original recalcula MOD/OFF/STAG 2.",
                        )
                        relatorio_pronto = modo.startswith("Relatório")
                        df, linhas_estruturais = limpar_linhas_estruturais_fp(df_entrada)
                        if linhas_estruturais:
                            st.caption(f"{linhas_estruturais} linhas de subtotal/separação ignoradas.")
                        if relatorio_pronto:
                            df_filtrado, auditoria_duplicados, rejeitados, pendencias, _ = preparar_relatorio_os(df)
                            ids_pendentes = len(rejeitados)
                        else:
                            df_filtrado, auditoria_duplicados, ids_pendentes, pendencias = consolidar_cobrancas_por_arquivo(df)
                            rejeitados = df.loc[
                                df["Nº Mapa"].map(_id_arquivo_normalizado).eq("") |
                                df["Flash Point"].map(_id_arquivo_normalizado).eq("")
                            ].copy()

                        origem_planilha = [modo, [
                            [arq.name, hashlib.sha256(arq.getvalue()).hexdigest()]
                            for arq in arquivos_carregados
                        ]]
                        assinatura = hashlib.sha256(
                            json.dumps(origem_planilha, ensure_ascii=False).encode("utf-8")
                        ).hexdigest()
                        fonte_processada = True
                        _atualizar_base_os(assinatura, df_filtrado)
                        if df_filtrado.empty:
                            st.warning("Não há serviços com valor positivo para gerar OS.")
                        else:
                            st.success(f"{len(df_filtrado)} arquivo(s) com valores disponíveis para gerar OS.")
                            st.dataframe(df_filtrado, use_container_width=True, height=350)

                        if ids_pendentes:
                            st.warning(
                                f"{ids_pendentes} linha(s) com FP ou Arquivo ID ausente foram separadas. "
                                "As OS dos demais arquivos podem ser geradas normalmente."
                            )
                            with st.expander("Conferir linhas sem identificação"):
                                st.dataframe(rejeitados, hide_index=True, use_container_width=True)
                                st.download_button("Baixar linhas sem identificação (CSV)",
                                    data=rejeitados.to_csv(index=False, sep=";").encode("utf-8-sig"),
                                    file_name="fp_sem_identificacao.csv", mime="text/csv")

                        if not pendencias.empty:
                            st.warning(f"{len(pendencias)} registro(s) sem cobrança definida exigem conferência.")
                            with st.expander("Conferir registros sem cobrança", expanded=False):
                                st.dataframe(pendencias, hide_index=True, use_container_width=True)
                                st.download_button("Baixar pendências (CSV)",
                                    data=pendencias.to_csv(index=False, sep=";").encode("utf-8-sig"),
                                    file_name="fp_pendencias.csv", mime="text/csv")

                        if not auditoria_duplicados.empty:
                            with st.expander("Conferir arquivos com múltiplos envios"):
                                st.dataframe(auditoria_duplicados, hide_index=True, use_container_width=True)

                        st.markdown("### Exportar planilha processada")
                        st.caption("A exportação é preparada somente quando solicitada, evitando atrasos na abertura da tela.")
                        # Não recalcular Excel a cada alteração de campo na tela.
                        if st.button("📥 Preparar Excel para download", disabled=df_filtrado.empty,
                                     key="gerar_excel_fp"):
                            st.session_state["excel_fp_pronto"] = excel_fp_cached(df_filtrado)
                        if st.session_state.get("excel_fp_pronto"):
                            st.download_button(
                                "⬇️ Baixar planilha filtrada (.xlsx)",
                                data=st.session_state["excel_fp_pronto"],
                                file_name=f"FPF_Relatorio_Final_{datetime.now().strftime('%d_%m_%Y')}.xlsx",
                                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                key="baixar_excel_fp",
                            )
                        st.markdown("### Salvar planilha do mês")
                        col_sm1, col_sm2 = st.columns(2)
                        mes_nome_in = col_sm1.selectbox("Informe o Mês:", [
                            "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
                            "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"],
                            index=datetime.now().month-1)
                        ano_nome_in = col_sm2.number_input("Informe o Ano:", value=datetime.now().year, step=1)
                        pasta_mes_designada = f"{mes_nome_in} - {ano_nome_in}"
                        if ids_pendentes or not pendencias.empty:
                            st.caption("Para salvar mesmo com linhas excluídas, é necessário confirmar que os itens separados foram revisados.")
                        confirmar_exclusoes = st.checkbox(
                            "Conferi as linhas separadas e autorizo salvar somente os serviços identificados",
                            value=False, key="confirmar_pendencias_salvar_fp",
                        ) if (ids_pendentes or not pendencias.empty) else True
                        cursor.execute("SELECT 1 FROM planilhas_mensais WHERE mes_ano = ?", (pasta_mes_designada,))
                        existe_mes = cursor.fetchone() is not None
                        confirmar_substituicao = st.checkbox(
                            "Confirmo substituir o fechamento deste mês já existente",
                            value=False, key="confirmar_substituir_fp",
                        ) if existe_mes else True
                        salvar_habilitado = not df_filtrado.empty and confirmar_exclusoes and confirmar_substituicao
                        if st.button("💾 Salvar planilha mensal",
                                     disabled=not salvar_habilitado, type="primary",
                                     key="salvar_planilha_fp"):
                            valor_total = pd.to_numeric(df_filtrado["Valor"], errors="coerce").sum()
                            cursor.execute(
                                "INSERT OR REPLACE INTO planilhas_mensais (mes_ano, dados_json, total_faturado) VALUES (?, ?, ?)",
                                (pasta_mes_designada, df_filtrado.to_json(orient="records"), float(valor_total))
                            )
                            for fp in df_filtrado["Flash Point"].dropna().unique():
                                codigo = str(fp).strip().upper()
                                if codigo:
                                    cursor.execute(
                                        "INSERT OR IGNORE INTO clientes_fp (fp_codigo, cidade, contato) VALUES (?, '', '')",
                                        (codigo,)
                                    )
                            conn.commit()
                            backup_local_para_nuvem_async()
                            st.success("Fechamento salvo localmente. Backup remoto solicitado, ainda não confirmado.")
                except Exception as e:

                    # Não continuar emitindo a partir do último upload válido.
                    if not fonte_processada:
                        _atualizar_base_os(None, None)
                    st.error(f"Erro no processamento da planilha: {e}")
    finally:
        conn.close()


@st.fragment
def _render_emissor_os_fragment():
    """Evita que interações e uploads recarreguem todas as abas e o aplicativo."""
    conn = conectar_db_seguro()
    try:
        cursor = conn.cursor()
        with st.container():

            st.subheader("📄 Emissor de Ordem de Serviço")

            modelo_word = st.file_uploader("Selecione o arquivo de Template .docx:", type=["docx"])

            if st.session_state.df_filtrado is None or st.session_state.df_filtrado.empty: 

                st.session_state.pop("os_rascunho", None)
                st.info("Carregue e filtre uma planilha na aba anterior primeiro.")

            elif modelo_word is None: 

                st.session_state.pop("os_rascunho", None)
                st.warning("Anexe o template Word da oficina.")

            else:

                df_base = st.session_state.df_filtrado

                assinatura_planilha = st.session_state.get("_excel_fp_assinatura")
                fp_normalizado = df_base["Flash Point"].astype("string").str.strip()
                fp_list = sorted(fp_normalizado.dropna().unique().tolist())

                fp_sel = st.selectbox("Selecione o Código do Cliente (Flash Point):", fp_list)



                bloco = df_base[fp_normalizado == fp_sel]

                cadastro = buscar_cliente(conn, fp_sel)
                nome_padrao = (cadastro or {}).get("nome") or str(bloco.iloc[0].get("Cliente", f"Parceiro {fp_sel}"))
                cliente_in = st.text_input("Nome do Cliente Responsável:", value=nome_padrao, key=f"os_nome_{fp_sel}")
                cidade_in = st.text_input("Cidade:", value=(cadastro or {}).get("cidade", ""), key=f"os_cidade_{fp_sel}")
                contato_in = st.text_input("Contato:", value=(cadastro or {}).get("contato", ""), key=f"os_contato_{fp_sel}")



                df_prev = bloco.copy()

                if "Descrição" in df_prev.columns: df_prev["Descrição"] = df_prev["Descrição"].apply(limpar_descricao_os)

                df_ed = st.data_editor(
                    df_prev, num_rows="dynamic", use_container_width=True,
                    key=f"os_servicos_{assinatura_planilha}_{fp_sel}",
                )

                soma_total = df_ed["Valor"].apply(higienizar_valor_monetario_para_calculo).sum()



                st.metric("Valor Consolidado da OS (Serviços Puros)", f"R$ {soma_total:,.2f}")



                # A sessão retém só o último documento e a assinatura de origem.
                # Não reabilita rascunhos anteriores ao trocar as entradas.
                rascunho = st.session_state.get("os_rascunho")
                gerar = st.button("🚀 Preencher e Gerar Documento de OS", use_container_width=True)
                if gerar or rascunho is not None:
                    modelo_bytes = modelo_word.getvalue()
                    linhas = df_ed.to_dict(orient="records")
                    assinatura = _assinatura_os(
                        assinatura_planilha, modelo_bytes, fp_sel, cliente_in, cidade_in,
                        contato_in, linhas, soma_total,
                    )
                    if rascunho is not None and rascunho["assinatura"] != assinatura:
                        st.session_state.pop("os_rascunho", None)
                        st.session_state["_os_fontes_alteradas"] = True
                        rascunho = None
                    if gerar:
                        st.session_state.pop("os_rascunho", None)
                        rascunho = None
                        try:
                            buffer_docx = modificar_modelo_docx(
                                modelo_bytes, fp_sel, cliente_in, cidade_in, contato_in,
                                linhas, soma_total,
                            )
                        except Exception:
                            _log.exception("Falha ao preencher o modelo de OS")
                            st.error("Não consegui preencher esse modelo Word. Confira o arquivo .docx e tente novamente.")
                        else:
                            rascunho = {
                                "assinatura": assinatura,
                                "dados": buffer_docx.getvalue(),
                                "valor": float(soma_total),
                            }
                            st.session_state["os_rascunho"] = rascunho
                            st.session_state.pop("_os_fontes_alteradas", None)
                            st.success("Ordem de serviço gerada com sucesso e pronta para arquivamento!")

                if st.session_state.get("_os_fontes_alteradas"):
                    st.info("Os dados da OS mudaram. Gere um novo documento para baixar ou salvar.")

                if rascunho is not None:
                    st.download_button(
                        "📥 Baixar Arquivo da OS (.docx)", data=rascunho["dados"],
                        file_name=f"{fp_sel} - OS.docx",
                        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        key=f"os_baixar_{rascunho['assinatura']}", use_container_width=True,
                    )

                    st.markdown("### 💾 Opção: Salvar e Destinar à Pasta Compartilhada do Cliente")

                    col_c1, col_c2 = st.columns(2)

                    m_os = col_c1.selectbox("Mês de Competência:", ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"], index=datetime.now().month-1, key="os_mes_comp")

                    a_os = col_c2.number_input("Ano Alvo:", value=datetime.now().year, step=1, key="os_ano_comp")

                    periodo_chave_os = f"{m_os} - {a_os}"



                    if st.button(
                        "💾 Armazenar Permanentemente na Pasta Virtual do Cliente",
                        type="primary", use_container_width=True,
                        key=f"os_arquivar_{rascunho['assinatura']}",
                    ):

                        cursor.execute("INSERT OR IGNORE INTO clientes_fp (fp_codigo, cidade, contato) VALUES (?, '', '')", (str(fp_sel).strip().upper(),))

                        nome_custom = f"{fp_sel} - OS {m_os} {a_os}.docx"

                        cursor.execute("INSERT INTO os_salvas (fp_codigo, mes_ano, nome_arquivo, dados_bytes, valor_total) VALUES (?, ?, ?, ?, ?)", (str(fp_sel).strip().upper(), periodo_chave_os, nome_custom, rascunho["dados"], rascunho["valor"]))

                        conn.commit()

                        backup_local_para_nuvem_async()

                        st.success(f"✅ OS blindada na biblioteca de arquivos digitais do parceiro {fp_sel}!")
    finally:
        conn.close()


def render_gestao_os():

    st.title("📊 Gestão Estrutural & Ordens de Serviço (OS)")



    if "df_filtrado" not in st.session_state: st.session_state.df_filtrado = None

    if "os_mes_selecionado" not in st.session_state: st.session_state.os_mes_selecionado = ""

    if "os_cliente_selecionado" not in st.session_state: st.session_state.os_cliente_selecionado = ""

    if "backup_cliente_sel" not in st.session_state: st.session_state.backup_cliente_sel = ""



    aba1, aba2, aba_cadastro, aba3_mensal, aba3_geral, aba4 = st.tabs([

        "📋 Processamento", 

        "📄 Gerar OS",
        "👥 Cadastro de Clientes", 

        "📅 Histórico Mensal", 

        "💾 Backup de Clientes", 

        "📊 Painel"

    ])



    conn = conectar_db_seguro()

    try:

        migrar_clientes(conn)
        cursor = conn.cursor()



        # ====================================================

        # ABA 1: PROCESSAMENTO E EXTRAÇÃO AUTOMATIZADA

        # ====================================================

        with aba1:
            _render_processamento_fragment()

        # ====================================================

        # ABA 2: EMISSOR DE OS INDIVIDUAL/LOTE VIA DOCX

        # ====================================================

        with aba2:
            _render_emissor_os_fragment()

        # ====================================================

        # ABA 3: PASTAS DIGITAIS DOS CLIENTES (VISÃO MENSAL)

        # ====================================================

        with aba_cadastro:
            render_cadastro_clientes(conn)

        with aba3_mensal:

            cursor.execute("SELECT DISTINCT mes_ano FROM planilhas_mensais")

            p1 = [r[0] for r in cursor.fetchall()]

            cursor.execute("SELECT DISTINCT mes_ano FROM os_salvas")

            p2 = [r[0] for r in cursor.fetchall()]

            lista_meses_arquivados = sorted(list(set(p1 + p2)))



            if st.session_state.os_mes_selecionado == "":

                st.subheader("📅 Central Histórica: Pastas por Mês")

                st.markdown("### Selecione o Período Mensal para gerenciar as pastas dos parceiros:")

                if not lista_meses_arquivados: st.info("Nenhuma pasta ou faturamento arquivado até o momento.")

                else:

                    for i in range(0, len(lista_meses_arquivados), 4):

                        cols_m = st.columns(4)

                        for j in range(4):

                            if i + j < len(lista_meses_arquivados):

                                m_folder = lista_meses_arquivados[i + j]

                                with cols_m[j]:

                                    with st.container(border=True):

                                        st.markdown(f"<div style='display: flex; justify-content: center; align-items: center; height: 110px; width: 100%; margin-bottom: 10px; background: linear-gradient(135deg, #1E88E5 0%, #0D47A1 100%); border-radius: 12px;'><p style='text-align:center; font-weight:bold; color:#FFFFFF; margin:0; font-size: 1.1rem;'>📅 {m_folder}</p></div>", unsafe_allow_html=True)

                                        if st.button("Abrir Pasta Mensal", key=f"f_m_{m_folder}", use_container_width=True):

                                            st.session_state.os_mes_selecionado = m_folder

                                            st.session_state.os_cliente_selecionado = ""

                                            st.rerun()

            else:

                col_b1, col_t1 = st.columns([1, 4])

                if col_b1.button("⬅️ Mudar de Mês", use_container_width=True, type="primary"):

                    st.session_state.os_mes_selecionado = ""; st.session_state.os_cliente_selecionado = ""; st.rerun()

                col_t1.markdown(f"## 📂 Pasta Mensal: {st.session_state.os_mes_selecionado}")

                st.markdown("---")



                cursor.execute("SELECT DISTINCT fp_codigo FROM os_salvas WHERE mes_ano = ?", (st.session_state.os_mes_selecionado,))

                c_os = [r[0] for r in cursor.fetchall()]

                cursor.execute("SELECT dados_json FROM planilhas_mensais WHERE mes_ano = ?", (st.session_state.os_mes_selecionado,))

                row_json = cursor.fetchone()



                c_pl = []

                if row_json:

                    try: 

                        df_m = pd.read_json(io.StringIO(row_json[0]))

                        if "Flash Point" in df_m.columns: c_pl = df_m["Flash Point"].dropna().unique().tolist()

                    except: pass



                clientes_do_mes = sorted(list(set([str(c).strip().upper() for c in (c_os + c_pl) if c])))



                if st.session_state.os_cliente_selecionado == "":

                    st.markdown("### Clientes identificados neste período:")

                    if not clientes_do_mes: st.info("Nenhum parceiro registrou ordens de serviço neste período.")

                    else:

                        for i in range(0, len(clientes_do_mes), 4):

                            cols_c = st.columns(4)

                            for j in range(4):

                                if i + j < len(clientes_do_mes):

                                    c_code = clientes_do_mes[i + j]

                                    with cols_c[j]:

                                        with st.container(border=True):

                                            st.markdown(f"<div style='display: flex; justify-content: center; align-items: center; height: 90px; width: 100%; margin-bottom: 10px; background: linear-gradient(135deg, #8E24AA 0%, #4A148C 100%); border-radius: 12px;'><p style='text-align:center; font-weight:bold; color:#FFFFFF; margin:0; font-size: 1rem;'>📁 {c_code}</p></div>", unsafe_allow_html=True)

                                            if st.button(f"Ver Pasta de {c_code}", key=f"f_c_{c_code}", use_container_width=True):

                                                st.session_state.os_cliente_selecionado = c_code; st.rerun()

                else:

                    col_b2, col_t2 = st.columns([1, 4])

                    if col_b2.button("⬅️ Mudar Cliente", use_container_width=True): 

                        st.session_state.os_cliente_selecionado = ""; st.rerun()

                    col_t2.markdown(f"### 🗂️ OS Salvas no Mês para: {st.session_state.os_cliente_selecionado}")



                    cursor.execute("SELECT id, mes_ano, nome_arquivo, dados_bytes, valor_total FROM os_salvas WHERE fp_codigo = ? AND mes_ano = ? ORDER BY id DESC", (st.session_state.os_cliente_selecionado, st.session_state.os_mes_selecionado))

                    arquivos_cliente = cursor.fetchall()



                    if not arquivos_cliente: st.info("Nenhum documento anexado ao histórico deste cliente neste mês.")

                    else:

                        for doc_id, doc_mes, doc_nome, doc_bytes, doc_val in arquivos_cliente:

                            with st.container(border=True):

                                col_f1, col_f2, col_f3 = st.columns([4, 1, 1])

                                col_f1.write(f"📄 **{doc_nome}** \n\n📅 Referência: `{doc_mes}` | 💰 Faturamento da OS: **R$ {doc_val:,.2f}**")

                                col_f2.download_button("📥 Baixar Documento", data=doc_bytes, file_name=doc_nome, mime="application/octet-stream", key=f"dl_f_{doc_id}", use_container_width=True)

                                if col_f3.button("🗑️ Excluir", key=f"del_f_{doc_id}", use_container_width=True):

                                    cursor.execute("DELETE FROM os_salvas WHERE id = ?", (doc_id,))

                                    conn.commit()

                                    backup_local_para_nuvem_async()

                                    st.rerun()



                    st.markdown("---")

                    st.markdown("### Anexar Manualmente Documento Adicional ao Parceiro (Neste Mês)")

                    up_manual = st.file_uploader("Arraste ordens assinadas ou laudos mecânicos:", key="up_manual_shared")

                    val_m = st.number_input("Valor do Serviço Anexo (R$):", value=0.0, step=50.0)



                    if st.button("💾 Inserir Documento", use_container_width=True, type="primary"):

                        if up_manual:

                            cursor.execute("INSERT INTO os_salvas (fp_codigo, mes_ano, nome_arquivo, dados_bytes, valor_total) VALUES (?, ?, ?, ?, ?)", (st.session_state.os_cliente_selecionado, st.session_state.os_mes_selecionado, up_manual.name, up_manual.read(), float(val_m)))

                            conn.commit()

                            backup_local_para_nuvem_async()

                            st.success("Documento injetado e sincronizado com a nuvem!"); st.rerun()



        # ====================================================

        # ABA 4: BACKUP DE CLIENTES (PASTA VIVA E UNIFICADA DO BANCO)

        # ====================================================

        with aba3_geral:

            st.subheader("💾 Backup de Clientes")

            st.caption("Acesse diretamente a pasta viva e centralizada de cada cliente, contendo todo o histórico de serviços independente do mês.")



            cursor.execute("SELECT DISTINCT fp_codigo FROM os_salvas")

            c_os_all = [r[0] for r in cursor.fetchall()]

            cursor.execute("SELECT DISTINCT fp_codigo FROM clientes_fp")

            c_fp_all = [r[0] for r in cursor.fetchall()]



            todos_clientes_com_os = sorted(list(set([str(c).strip().upper() for c in (c_os_all + c_fp_all) if c])))



            if st.session_state.backup_cliente_sel == "":

                st.markdown("### Selecione o cliente para acessar a pasta viva:")

                if not todos_clientes_com_os:

                    st.info("Nenhum cliente possui arquivos de OS salvos no banco de dados ainda.")

                else:

                    for i in range(0, len(todos_clientes_com_os), 4):

                        cols_bc = st.columns(4)

                        for j in range(4):

                            if i + j < len(todos_clientes_com_os):

                                cli = todos_clientes_com_os[i + j]

                                with cols_bc[j]:

                                    with st.container(border=True):

                                        st.markdown(f"<div style='display: flex; justify-content: center; align-items: center; height: 90px; width: 100%; margin-bottom: 10px; background: linear-gradient(135deg, #FF8C00 0%, #E65100 100%); border-radius: 12px;'><p style='text-align:center; font-weight:bold; color:#FFFFFF; margin:0; font-size: 1rem;'>👤 {cli}</p></div>", unsafe_allow_html=True)

                                        if st.button(f"Abrir Pasta de {cli}", key=f"bkp_btn_{cli}", use_container_width=True):

                                            st.session_state.backup_cliente_sel = cli

                                            st.rerun()

            else:

                cli_atual = st.session_state.backup_cliente_sel

                c1_bkp, c2_bkp = st.columns([1, 4])

                if c1_bkp.button("⬅️ Voltar à Lista", type="primary"):

                    st.session_state.backup_cliente_sel = ""

                    st.rerun()

                c2_bkp.markdown(f"## 📂 Pasta Unificada Viva: {cli_atual}")

                st.markdown("---")



                cursor.execute("SELECT id, mes_ano, nome_arquivo, dados_bytes, valor_total FROM os_salvas WHERE fp_codigo = ? ORDER BY id DESC", (cli_atual,))

                todo_historico_cliente = cursor.fetchall()



                st.markdown(f"#### Histórico Completo de Serviços Anexados ({len(todo_historico_cliente)} arquivo(s))")

                if not todo_historico_cliente:

                    st.info("Nenhuma OS salva nesta pasta viva ainda.")

                else:

                    for doc_id, doc_mes, doc_nome, doc_bytes, doc_val in todo_historico_cliente:

                        with st.container(border=True):

                            col_h1, col_h2, col_h3 = st.columns([4, 1, 1])

                            col_h1.write(f"📄 **{doc_nome}** \n\n📅 Mês Referência: `{doc_mes}` | 💰 Faturamento: **R$ {doc_val:,.2f}**")

                            col_h2.download_button("📥 Baixar", data=doc_bytes, file_name=doc_nome, mime="application/octet-stream", key=f"dl_bkp_{doc_id}", use_container_width=True)

                            if col_h3.button("🗑️ Excluir", key=f"del_bkp_{doc_id}", use_container_width=True):

                                cursor.execute("DELETE FROM os_salvas WHERE id = ?", (doc_id,))

                                conn.commit(); backup_local_para_nuvem_async(); st.rerun()



        # ====================================================

        # ABA 5: MONITORAMENTO FINANCEIRO E AUDITORIA MENSAL

        # ====================================================

        with aba4:

            st.subheader("📊 Painel de Monitoramento Mensal (Réplica de Planilhas)")

            cursor.execute("SELECT DISTINCT mes_ano FROM planilhas_mensais")

            p_sheets = [r[0] for r in cursor.fetchall()]

            cursor.execute("SELECT DISTINCT mes_ano FROM os_salvas")

            p_docs = [r[0] for r in cursor.fetchall()]

            todos_periodos = sorted(list(set(p_sheets + p_docs)))



            if not todos_periodos: st.info("Sem fechamentos ativos no banco remoto.")

            else:

                mes_escolhido = st.selectbox("Selecione o Período para Auditoria Financeira:", todos_periodos)

                if mes_escolhido:

                    cursor.execute("SELECT dados_json, total_faturado FROM planilhas_mensais WHERE mes_ano = ?", (mes_escolhido,))

                    row_p = cursor.fetchone()

                    cursor.execute("SELECT fp_codigo, valor_total FROM os_salvas WHERE mes_ano = ?", (mes_escolhido,))

                    rows_os = cursor.fetchall()



                    tot_p = row_p[1] if row_p else 0.0

                    tot_os = sum([r[1] for r in rows_os])



                    st.markdown(f"### Resumo Financeiro Consolidado: {mes_escolhido}")

                    nc1, nc2 = st.columns(2)

                    with nc1.container(border=True):

                        st.markdown("📈 **Faturamento Planilha Base (Serviços Totais)**")

                        st.markdown(f"<h2 style='color:#1E88E5;'>R$ {tot_p:,.2f}</h2>", unsafe_allow_html=True)

                    with nc2.container(border=True):

                        st.markdown("📄 **Valor Capturado em OS Individuais Emitidas**")

                        st.markdown(f"<h2 style='color:#EA580C;'>R$ {tot_os:,.2f}</h2>", unsafe_allow_html=True)



                    if row_p and row_p[0]:

                        st.markdown(f"### 📋 Planilha FP Original Arquivada para Consulta Coletiva ({mes_escolhido})")

                        try:

                            df_salvo = pd.read_json(io.StringIO(row_p[0]))

                            st.dataframe(df_salvo, use_container_width=True)

                        except Exception as err:

                            st.error(f"Erro ao reestruturar planilha extraída: {err}")



                    if st.button("🗑️ Destruir Registro Mensal Deste Período (Ação Irreversível)", use_container_width=True):

                        cursor.execute("DELETE FROM planilhas_mensais WHERE mes_ano = ?", (mes_escolhido,))

                        conn.commit()

                        backup_local_para_nuvem_async()

                        st.warning("Faturamento apagado definitivamente da nuvem."); st.rerun()



    finally:

        if 'conn' in locals():

            conn.close()