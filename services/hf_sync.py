"""Sincronização segura do SQLite com um dataset no Hugging Face.

Requisitos: huggingface_hub, acesso de escrita no dataset e HF_TOKEN.
Instale em /app/services/hf_sync.py.

IMPORTANTE: a recuperação explícita deve ocorrer com o Streamlit desligado.
"""

import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from huggingface_hub import HfApi, hf_hub_download, snapshot_download

LOG = logging.getLogger(__name__)
HF_DATASET_REPO = os.environ.get("HF_DATASET_REPO", "GrizzlyBear25/HyperTork_DB")
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "eeprom_master.db"
_UPLOAD_LOCK = threading.Lock()


def _token():
    # Lê a variável em cada operação, facilitando configuração no runtime.
    return os.environ.get("HF_TOKEN")


def verificar_integridade_banco(caminho):
    """True somente se o SQLite conseguir ler o banco e confirmar integridade.

    Não tenta inferir validade pela quantidade de bytes ou pelo número de registros:
    um SQLite vazio pode ser perfeitamente íntegro.
    """
    caminho = Path(caminho)
    if not caminho.is_file():
        return False
    try:
        # mode=ro não cria um banco inexistente nem altera o arquivo.
        with sqlite3.connect(f"{caminho.resolve().as_uri()}?mode=ro", uri=True, timeout=10) as conn:
            resultado = conn.execute("PRAGMA integrity_check").fetchall()
            return len(resultado) == 1 and resultado[0][0] == "ok"
    except (sqlite3.Error, OSError, ValueError) as exc:
        LOG.error("Banco SQLite inválido em %s: %s", caminho, exc)
        return False


def _possui_dados_de_negocio(caminho):
    """Evita substituir na nuvem um banco com esquema mas sem dados de negócio.

    Conserva a proteção da versão original: precisa existir pelo menos uma linha
    em montadoras ou os_salvas. Ajuste conforme o banco real, se necessário.
    """
    try:
        with sqlite3.connect(f"{Path(caminho).resolve().as_uri()}?mode=ro", uri=True, timeout=10) as conn:
            tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for nome in ("montadoras", "os_salvas"):
                if nome in tabelas and conn.execute(f'SELECT 1 FROM "{nome}" LIMIT 1').fetchone():
                    return True
        return False
    except sqlite3.Error:
        return False


def _baixar_banco_validado(pasta_temporaria):
    token = _token()
    if not token:
        raise RuntimeError("HF_TOKEN ausente. Não é possível baixar o backup.")
    origem = hf_hub_download(
        repo_id=HF_DATASET_REPO,
        filename="eeprom_master.db",
        repo_type="dataset",
        token=token,
        force_download=True,
    )
    destino = Path(pasta_temporaria) / "remoto.db"
    shutil.copy2(origem, destino)
    if not verificar_integridade_banco(destino):
        raise RuntimeError("O backup remoto falhou no PRAGMA integrity_check; arquivo local preservado.")
    return destino


def sincronizar_nuvem_para_local():
    """Inicialização não destrutiva: só instala backup quando banco não existe.

    Se o SQLite local estiver corrompido, NÃO substitui o arquivo automaticamente.
    """
    if DB_PATH.exists():
        if not verificar_integridade_banco(DB_PATH):
            raise RuntimeError(
                f"Banco local corrompido em {DB_PATH}. Inicialização interrompida; "
                "preserve o arquivo e execute a recuperação com o Streamlit parado."
            )
        LOG.info("SQLite local íntegro. Download do banco ignorado.")
    elif _token():
        with tempfile.TemporaryDirectory(prefix="hf_restore_") as pasta:
            remoto = _baixar_banco_validado(pasta)
            # link exclusivo: não sobrescreve arquivo que apareceu enquanto baixávamos.
            try:
                os.link(remoto, DB_PATH)
            except FileExistsError:
                raise RuntimeError("Um banco local surgiu durante o download; instalação abortada.")
            except OSError:
                # Fallback para sistemas sem hardlinks: abertura exclusiva.
                try:
                    with open(DB_PATH, "xb") as novo, open(remoto, "rb") as origem:
                        shutil.copyfileobj(origem, novo)
                except FileExistsError:
                    raise RuntimeError("Um banco local surgiu durante o download; instalação abortada.")
            LOG.info("Banco remoto validado e instalado no diretório local.")
    else:
        LOG.info("Sem banco local e sem HF_TOKEN: o init_db pode criar um banco novo.")
    # Outros arquivos são apenas auxiliares; falhas não inviabilizam o SQLite.
    _sincronizar_arquivos_auxiliares()
    return True


def _sincronizar_arquivos_auxiliares():
    token = _token()
    if not token:
        return
    try:
        fp = hf_hub_download(repo_id=HF_DATASET_REPO, filename="Fp.xlsx", repo_type="dataset", token=token)
        shutil.copy2(fp, BASE_DIR / "Fp.xlsx")
    except Exception as exc:
        LOG.warning("Não foi possível sincronizar Fp.xlsx: %s", exc)
    try:
        raiz = snapshot_download(repo_id=HF_DATASET_REPO, repo_type="dataset", allow_patterns="Logos/*", token=token)
        logos = Path(raiz) / "Logos"
        if logos.is_dir():
            (BASE_DIR / "Logos").mkdir(exist_ok=True)
            for item in logos.iterdir():
                if item.is_file():
                    shutil.copy2(item, BASE_DIR / "Logos" / item.name)
    except Exception as exc:
        LOG.warning("Não foi possível sincronizar Logos: %s", exc)


def executar_backup_sincrono():
    """Cria snapshot consistente pelo SQLite Online Backup API e envia a cópia."""
    if not _token():
        return False, "Token HF_TOKEN ausente."
    if not _UPLOAD_LOCK.acquire(blocking=False):
        return False, "Outro backup já está em andamento."
    try:
        if not verificar_integridade_banco(DB_PATH):
            return False, "Upload bloqueado: banco local corrompido ou ausente."
        with tempfile.TemporaryDirectory(prefix="hf_backup_") as pasta:
            snapshot = Path(pasta) / "eeprom_master.db"
            with sqlite3.connect(f"{DB_PATH.resolve().as_uri()}?mode=ro", uri=True, timeout=30) as origem:
                with sqlite3.connect(snapshot, timeout=30) as destino:
                    origem.backup(destino)
            if not verificar_integridade_banco(snapshot):
                return False, "Upload bloqueado: snapshot do SQLite não passou na verificação."
            if not _possui_dados_de_negocio(snapshot):
                return False, "Upload bloqueado: snapshot não tem registros em montadoras/os_salvas."

            api = HfApi(token=_token())
            api.upload_file(
                path_or_fileobj=str(snapshot),
                path_in_repo="eeprom_master.db",
                repo_id=HF_DATASET_REPO,
                repo_type="dataset",
            )
            fp = BASE_DIR / "Fp.xlsx"
            if fp.is_file():
                api.upload_file(path_or_fileobj=str(fp), path_in_repo="Fp.xlsx", repo_id=HF_DATASET_REPO, repo_type="dataset")
            logos = BASE_DIR / "Logos"
            if logos.is_dir() and any(logos.iterdir()):
                api.upload_folder(folder_path=str(logos), path_in_repo="Logos", repo_id=HF_DATASET_REPO, repo_type="dataset")
        return True, "Snapshot íntegro enviado ao Hugging Face."
    except Exception as exc:
        LOG.exception("Falha no backup para Hugging Face")
        return False, f"Erro no backup: {exc}"
    finally:
        _UPLOAD_LOCK.release()


def _backup_worker():
    sucesso, mensagem = executar_backup_sincrono()
    if sucesso:
        LOG.info("%s", mensagem)
    else:
        LOG.error("%s", mensagem)


def backup_local_para_nuvem_async():
    """Agenda backup; não significa que o upload já terminou."""
    thread = threading.Thread(target=_backup_worker, name="hf-sqlite-backup", daemon=True)
    thread.start()
    return thread


backup_local_para_nuvem = backup_local_para_nuvem_async


def restaurar_backup_nuvem(confirmar=False):
    """Restaura backup validado COM A APLICAÇÃO DESLIGADA.

    Não chamar via botão do Streamlit. A função deve ser executada em processo
    administrativo exclusivo, sem conexões com o banco. Mantém cópia de segurança
    do banco antigo e de WAL/SHM quando existentes.
    """
    if not confirmar:
        raise RuntimeError("Restauração exige confirmar=True e Streamlit desligado.")
    with tempfile.TemporaryDirectory(prefix="hf_recovery_") as pasta:
        novo = _baixar_banco_validado(pasta)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        seguranca = BASE_DIR / f"recuperacao_anterior_{timestamp}"
        seguranca.mkdir(parents=True, exist_ok=False)
        for sufixo in ("", "-wal", "-shm"):
            caminho = Path(str(DB_PATH) + sufixo)
            if caminho.exists():
                shutil.copy2(caminho, seguranca / caminho.name)
        # A aplicação precisa estar parada. Remove WAL/SHM antigos, depois instala DB.
        # Não misturar o WAL antigo com o banco restaurado.
        for sufixo in ("-wal", "-shm"):
            caminho = Path(str(DB_PATH) + sufixo)
            if caminho.exists():
                caminho.unlink()
        os.replace(novo, DB_PATH)
        return f"Banco restaurado e validado. Arquivos anteriores preservados em: {seguranca}"
