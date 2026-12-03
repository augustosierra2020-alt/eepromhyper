"""Testes de regressão: cobrança única por FP + Arquivo ID e reimportação de relatórios."""
import unittest
import pandas as pd
from views.gestao_os import calcular_valor_inicial, consolidar_cobrancas_por_arquivo, preparar_relatorio_os


def entrada(*linhas):
    return pd.DataFrame(linhas, columns=["Flash Point", "Nº Mapa", "Descrição", "Veículo", "Valor"])


class CobrancaArquivoTest(unittest.TestCase):
    def test_ori_off_stage2_mesmo_arquivo(self):
        df = entrada(
            ("FP1", 123, "DUCATO ORI", "FIAT", ""),
            ("FP1", 123, "DUCATO EGR OFF", "FIAT", ""),
            ("FP1", 123, "DUCATO STAG2", "FIAT", ""),
        )
        final, auditoria, faltantes, pendencias = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(final.iloc[0]["Valor"], 650)
        self.assertEqual(final.iloc[0]["Descrição"], "DUCATO STAG2")
        self.assertEqual(len(auditoria), 1)
        self.assertEqual(faltantes, 0)

    def test_ultimo_menor_nao_substitui_maior(self):
        df = entrada(("FP1", 10, "STAGE 2", "FIAT", ""),
                     ("FP1", 10, "OFF", "FIAT", ""))
        final, _, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(final.iloc[0]["Valor"], 650)
        self.assertEqual(final.iloc[0]["Descrição"], "STAGE 2")

    def test_empate_ultimo_registro(self):
        df = entrada(("FP1", 10, "EGR OFF", "FIAT", ""),
                     ("FP1", 10, "DPF OFF", "FIAT", ""))
        final, _, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(final.iloc[0]["Descrição"], "DPF OFF")

    def test_mapa_igual_fp_diferente_nao_mescla(self):
        df = entrada(("FP1", 10, "OFF", "FIAT", ""),
                     ("FP2", 10, "STAG2", "FIAT", ""))
        final, _, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 2)

    def test_id_numerico_equivalente(self):
        df = entrada(("FP1", 10.0, "OFF", "FIAT", ""),
                     ("FP1", "10", "STG2", "FIAT", ""))
        final, _, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(final.iloc[0]["Valor"], 650)

    def test_sem_id_nao_mescla(self):
        df = entrada(("FP1", None, "OFF", "FIAT", ""),
                     ("FP1", "", "STAG2", "FIAT", ""))
        final, _, alertas, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 2)
        self.assertEqual(alertas, 2)

    def test_mesma_descricao_varios_servicos_maior_valor(self):
        self.assertEqual(calcular_valor_inicial({"Descrição": "P0420 STAG2 OFF", "Veículo": "FIAT"}), 650)
        self.assertEqual(calcular_valor_inicial({"Descrição": "STAG2", "Veículo": "NEW HOLLAND"}), 1400)

    def test_ori_nao_fatura_valor_importado(self):
        df = entrada(("FP1", 10, "ORI ORIGINAL", "FIAT", 999))
        final, _, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertTrue(final.empty)

    def test_falha_sem_coluna_de_id(self):
        with self.assertRaisesRegex(ValueError, "Arquivo ID"):
            consolidar_cobrancas_por_arquivo(pd.DataFrame([{"Flash Point": "FP1", "Descrição": "OFF"}]))

    def test_f8884_ids_250_251(self):
        df = entrada(
            ("F8884", 250, "F8884 - 00250. STAG 2", "MASSEY FERGUSON", ""),
            ("F8884", 251, "F8884 - 00251. STAG 2", "MASSEY FERGUSON", ""),
        )
        final, _, _, pendencias = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 2)
        self.assertEqual(final["Valor"].tolist(), [1400.0, 1400.0])
        self.assertTrue(pendencias.empty)

    def test_cobra_off_com_sufixos_fpf(self):
        for desc in ("OFFbrs", "OFFdpf", "OFFF", "SCROFF__WEB", "P0420off"):
            with self.subTest(desc=desc):
                self.assertEqual(calcular_valor_inicial({"Descrição": desc, "Veículo": "FIAT"}), 350)

    def test_pendente_preservado_em_conferencia(self):
        df = entrada(("FP1", 77, "DTC SPN_1234", "FIAT", ""))
        final, _, _, pendencias = consolidar_cobrancas_por_arquivo(df)
        self.assertTrue(final.empty)
        self.assertEqual(len(pendencias), 1)
        self.assertEqual(pendencias.iloc[0]["Nº Mapa"], 77)

        # A decisão manual permite cobrança após validação pelo operador.
        resolvido, _, _, resto = consolidar_cobrancas_por_arquivo(df, {0: 350.0})
        self.assertEqual(len(resolvido), 1)
        self.assertEqual(resolvido.iloc[0]["Valor"], 350.0)
        self.assertTrue(resto.empty)

    def test_desempate_por_data_mais_recente(self):
        df = pd.DataFrame([
            {"Flash Point": "FP1", "Nº Mapa": 9, "Descrição": "OFF", "Veículo": "FIAT", "Data": "27/11/2026 10:00"},
            {"Flash Point": "FP1", "Nº Mapa": 9, "Descrição": "MOD", "Veículo": "FIAT", "Data": "26/11/2026 10:00"},
        ])
        final, _, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(final.iloc[0]["Descrição"], "OFF")

    def test_reimportacao_planilha_filtrada_sem_falsos_avisos(self):
        # Exportador inclui subtotal e linhas em branco entre clientes.
        df = pd.DataFrame([
            {"Flash Point": "F8884", "Nº Mapa": "250", "Descrição": "STAG 2", "Veículo": "MASSEY"},
            {"Flash Point": "F8884", "Nº Mapa": "", "Descrição": "TOTAL DO CLIENTE", "Veículo": None},
            {"Flash Point": None, "Nº Mapa": None, "Descrição": None, "Veículo": None},
            {"Flash Point": "F8884", "Nº Mapa": "251", "Descrição": "STAG 2", "Veículo": "MASSEY"},
        ])
        final, _, faltantes, pendencias = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 2)
        self.assertEqual(faltantes, 0)
        self.assertTrue(pendencias.empty)

    def test_linha_com_id_faltante_nao_e_descartada(self):
        df = entrada(("FP1", None, "OFF", "FIAT", ""))
        final, _, faltantes, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(faltantes, 1)
        self.assertEqual(len(final), 1)

    def test_tarifa_especial_do_sistema_permanece(self):
        for descricao, esperado in (("STAG 2", 1600), ("MOD", 1200), ("OFF", 1200)):
            with self.subTest(descricao=descricao):
                self.assertEqual(calcular_valor_inicial({
                    "Descrição": descricao, "Veículo": "IVECO", "Tipo": "MD1CS"
                }), esperado)
        self.assertEqual(calcular_valor_inicial({
            "Descrição": "STG2", "Veículo": "IVECO", "Ano Modelo": "2024"
        }), 1600)

    def test_relatorio_filtrado_preserva_valor_sem_recalcular(self):
        df = pd.DataFrame([
            {"T": "MOD", "Flash Point": "F4900", "Nº Mapa": "234",
             "Veículo": "NISSAN", "Descrição": "F4900 - 00234. STG2", "Valor": 999.0},
            {"T": "MOD", "Flash Point": "F4900", "Nº Mapa": "234",
             "Veículo": "NISSAN", "Descrição": "F4900 - 00234. OFF", "Valor": 350.0},
            {"T": "MOD", "Flash Point": None, "Nº Mapa": None,
             "Veículo": None, "Descrição": None, "Valor": None},
            {"T": "MOD", "Flash Point": "F4900", "Nº Mapa": None,
             "Veículo": None, "Descrição": "texto incompleto", "Valor": None},
        ])
        final, auditoria, rejeitados, pendencias, _ = preparar_relatorio_os(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(float(final.iloc[0]["Valor"]), 999.0)
        self.assertEqual(len(auditoria), 1)
        self.assertEqual(len(rejeitados), 2)
        self.assertTrue(pendencias.empty)

    def test_reimportacao_relatorio_real_com_subtotal(self):
        df = pd.DataFrame([
            {"Flash Point": "F8884", "Nº Mapa": "250", "Descrição": "STAG 2",
             "Valor": 1400.0},
            {"Flash Point": "F8884", "Nº Mapa": "251", "Descrição": "STAG 2",
             "Valor": 1400.0},
            {"Flash Point": "F8884", "Nº Mapa": None, "Descrição": "TOTAL DO CLIENTE",
             "Valor": 2800.0},
            {"Flash Point": None, "Nº Mapa": None, "Descrição": None, "Valor": None},
        ])
        final, _, rejeitados, pendencias, removidas = preparar_relatorio_os(df)
        self.assertEqual(len(final), 2)
        self.assertEqual(removidas, 2)
        self.assertTrue(rejeitados.empty)
        self.assertTrue(pendencias.empty)


if __name__ == "__main__":
    unittest.main()
