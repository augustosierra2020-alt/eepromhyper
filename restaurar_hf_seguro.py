"""Restauração explícita: execute APÓS PARAR todos os processos do Streamlit."""
import argparse
from services.hf_sync import restaurar_backup_nuvem

parser = argparse.ArgumentParser(description="Restaurar banco validado do HF. Streamlit deve estar parado.")
parser.add_argument("--confirmar", action="store_true", help="Confirma que o Streamlit está desligado e autoriza substituição do SQLite local.")
args = parser.parse_args()
if not args.confirmar:
    parser.error("Faça backup externo e execute com --confirmar somente com o app parado.")
print(restaurar_backup_nuvem(confirmar=True))
