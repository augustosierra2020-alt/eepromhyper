"""O fluxo Streamlit deve retirar o DOCX assim que a origem mudar."""
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from openpyxl import Workbook
from streamlit.testing.v1 import AppTest

from views import gestao_os


def word(titulo):
    doc = Document()
    doc.add_paragraph(titulo)
    dados = doc.add_table(rows=1, cols=2)
    dados.cell(0, 0).text = "Cliente:"
    servicos = doc.add_table(rows=1, cols=6)
    servicos.cell(0, 0).text = "Nº Mapa"
    out = io.BytesIO()
    doc.save(out)
    return "modelo.docx", out.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def excel(mapa, valor=350):
    livro = Workbook()
    livro.active.append(["Flash Point", "Nº Mapa", "Descrição", "Veículo", "Valor"])
    livro.active.append(["FP1", mapa, "MOD", "VEÍCULO FICTÍCIO", valor])
    out = io.BytesIO()
    livro.save(out)
    return "fechamento.xlsx", out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class EmissaoOSTest(unittest.TestCase):
    def setUp(self):
        pasta = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(pasta, "teste.db")
        with sqlite3.connect(self.db) as conn:
            gestao_os.migrar_clientes(conn)
            conn.executescript("""
                CREATE TABLE planilhas_mensais (mes_ano TEXT, dados_json TEXT, total_faturado REAL);
                CREATE TABLE os_salvas (id INTEGER PRIMARY KEY, fp_codigo TEXT,
                    mes_ano TEXT, nome_arquivo TEXT, dados_bytes BLOB, valor_total REAL);
                INSERT INTO clientes_fp (fp_codigo, nome, cidade, contato)
                    VALUES ('FP1', 'Cliente fictício', 'Cidade fictícia', '0000');
            """)
        self.enterContext(patch.object(gestao_os, "conectar_db_seguro",
                                      side_effect=lambda: sqlite3.connect(self.db)))
        self.backup = self.enterContext(patch.object(gestao_os, "backup_local_para_nuvem_async"))
        self.tela = AppTest.from_string("""
import streamlit as st
from views.gestao_os import _render_processamento_fragment, _render_emissor_os_fragment
st.session_state.setdefault("df_filtrado", None)
a, b = st.tabs(["Processar", "Gerar OS"])
with a:
    _render_processamento_fragment()
with b:
    _render_emissor_os_fragment()
""")
        self.tela.run()
        self.enviar(0, excel(101))
        self.enviar(1, word("Modelo A"))

    def enviar(self, posicao, arquivo):
        self.tela.file_uploader[posicao].set_value(arquivo).run()
        self.assertFalse(self.tela.exception)

    def emitir(self):
        next(b for b in self.tela.button if "Preencher e Gerar" in b.label).click().run()
        self.assertFalse(self.tela.exception)
        self.assert_acoes(True)
        return self.tela.session_state["os_rascunho"]

    def assert_acoes(self, visiveis):
        baixar = any("Baixar Arquivo da OS" in b.label for b in self.tela.get("download_button"))
        arquivar = any("Armazenar Permanentemente" in b.label for b in self.tela.button)
        self.assertEqual((baixar, arquivar), (visiveis, visiveis))

    def test_troca_planilha_mesmo_nome_cliente_e_total(self):
        self.emitir()
        self.enviar(0, excel(202))
        self.assert_acoes(False)
        self.assertNotIn("os_rascunho", self.tela.session_state)
        novo = self.emitir()
        doc = Document(io.BytesIO(novo["dados"]))
        self.assertEqual(doc.tables[1].cell(1, 0).text, "202")
        self.assertEqual(novo["valor"], 350.0)

    def test_troca_e_remove_modelo_word_mesmo_nome(self):
        anterior = self.emitir()
        self.enviar(1, word("Modelo B"))
        self.assert_acoes(False)
        self.enviar(1, ("modelo.docx", anterior["dados"], word("")[2]))
        self.assert_acoes(False)
        self.enviar(1, word("Modelo B"))
        novo = self.emitir()
        self.assertEqual(Document(io.BytesIO(novo["dados"])).paragraphs[0].text, "Modelo B")
        self.enviar(1, None)
        self.assert_acoes(False)

    def test_remove_planilha(self):
        self.emitir()
        self.enviar(0, None)
        self.assert_acoes(False)
        self.assertIsNone(self.tela.session_state["df_filtrado"])

    def test_rejeita_upload_corrompido_sem_reusar_ultima_planilha(self):
        self.emitir()
        self.enviar(0, ("fechamento.xlsx", b"xlsx invalido", excel(1)[2]))
        self.assert_acoes(False)
        self.assertIsNone(self.tela.session_state["df_filtrado"])

    def test_editar_cliente_invalida_e_arquiva_so_documento_atual(self):
        self.emitir()
        self.tela.text_input(key="os_nome_FP1").set_value("Nome editado").run()
        self.assert_acoes(False)
        novo = self.emitir()
        next(b for b in self.tela.button if "Armazenar Permanentemente" in b.label).click().run()
        self.assertFalse(self.tela.exception)
        with sqlite3.connect(self.db) as conn:
            salvas = conn.execute("SELECT fp_codigo, dados_bytes, valor_total FROM os_salvas").fetchall()
        self.assertEqual(salvas, [("FP1", novo["dados"], 350.0)])
        self.assertEqual(Document(io.BytesIO(salvas[0][1])).tables[0].cell(0, 1).text, "Nome editado - FP1")
        self.backup.assert_called_once()

    def test_editar_servico_atual_invalida_mesmo_sem_mudar_total(self):
        self.emitir()
        assinatura = self.tela.session_state["_excel_fp_assinatura"]
        chave = f"os_servicos_{assinatura}_FP1"
        self.tela.session_state[chave] = {
            "edited_rows": {0: {"Nº Mapa": "909"}}, "added_rows": [], "deleted_rows": [],
        }
        self.tela.run()
        self.assertFalse(self.tela.exception)
        self.assert_acoes(False)

    def test_fontes_inalteradas_preservam_download(self):
        anterior = self.emitir()
        self.tela.run()
        self.assertFalse(self.tela.exception)
        self.assert_acoes(True)
        self.assertEqual(self.tela.session_state["os_rascunho"], anterior)


if __name__ == "__main__":
    unittest.main()
