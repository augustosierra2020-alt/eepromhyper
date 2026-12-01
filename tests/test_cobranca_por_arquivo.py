"""Testes de regressão: uma cobrança por arquivo FP, com maior preço."""
import unittest
import pandas as pd
from views.gestao_os import calcular_valor_inicial, consolidar_cobrancas_por_arquivo


def entrada(*linhas):
    return pd.DataFrame(linhas, columns=["Flash Point", "Nº Mapa", "Descrição", "Veículo", "Valor"])


class CobrancaArquivoTest(unittest.TestCase):
    def test_ori_off_stage2_mesmo_arquivo(self):
        df = entrada(
            ("FP1", 123, "DUCATO ORI", "FIAT", ""),
            ("FP1", 123, "DUCATO EGR OFF", "FIAT", ""),
            ("FP1", 123, "DUCATO STAG2", "FIAT", ""),
        )
        final, auditoria, faltantes = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(final.iloc[0]["Valor"], 650)
        self.assertEqual(final.iloc[0]["Descrição"], "DUCATO STAG2")
        self.assertEqual(len(auditoria), 1)
        self.assertEqual(faltantes, 0)

    def test_ultimo_menor_nao_substitui_maior(self):
        df = entrada(("FP1", 10, "STAGE 2", "FIAT", ""),
                     ("FP1", 10, "OFF", "FIAT", ""))
        final, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(final.iloc[0]["Valor"], 650)
        self.assertEqual(final.iloc[0]["Descrição"], "STAGE 2")

    def test_empate_ultimo_registro(self):
        df = entrada(("FP1", 10, "EGR OFF", "FIAT", ""),
                     ("FP1", 10, "DPF OFF", "FIAT", ""))
        final, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(final.iloc[0]["Descrição"], "DPF OFF")

    def test_mapa_igual_fp_diferente_nao_mescla(self):
        df = entrada(("FP1", 10, "OFF", "FIAT", ""),
                     ("FP2", 10, "STAG2", "FIAT", ""))
        final, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 2)

    def test_id_numerico_equivalente(self):
        df = entrada(("FP1", 10.0, "OFF", "FIAT", ""),
                     ("FP1", "10", "STG2", "FIAT", ""))
        final, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 1)
        self.assertEqual(final.iloc[0]["Valor"], 650)

    def test_sem_id_nao_mescla(self):
        df = entrada(("FP1", None, "OFF", "FIAT", ""),
                     ("FP1", "", "STAG2", "FIAT", ""))
        final, _, alertas = consolidar_cobrancas_por_arquivo(df)
        self.assertEqual(len(final), 2)
        self.assertEqual(alertas, 2)

    def test_mesma_descricao_varios_servicos_maior_valor(self):
        self.assertEqual(calcular_valor_inicial({"Descrição": "P0420 STAG2 OFF", "Veículo": "FIAT"}), 650)
        self.assertEqual(calcular_valor_inicial({"Descrição": "STAG2", "Veículo": "NEW HOLLAND"}), 1400)

    def test_ori_nao_fatura_valor_importado(self):
        df = entrada(("FP1", 10, "ORI ORIGINAL", "FIAT", 999))
        final, _, _ = consolidar_cobrancas_por_arquivo(df)
        self.assertTrue(final.empty)

    def test_falha_sem_coluna_de_id(self):
        with self.assertRaisesRegex(ValueError, "Arquivo ID"):
            consolidar_cobrancas_por_arquivo(pd.DataFrame([{"Flash Point": "FP1", "Descrição": "OFF"}]))


if __name__ == "__main__":
    unittest.main()
