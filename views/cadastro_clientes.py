"""Cadastro de clientes Flash Point — migração incremental, preservando OS e histórico."""
import re
import sqlite3
import streamlit as st
from services.hf_sync import backup_local_para_nuvem_async

def normalizar_fp(codigo):
    return re.sub(r"\s+", " ", str(codigo or "").strip()).upper()

def migrar_clientes(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS clientes_fp
        (fp_codigo TEXT PRIMARY KEY, cidade TEXT, contato TEXT)""")
    colunas = {r[1] for r in conn.execute("PRAGMA table_info(clientes_fp)")}
    campos = {"nome": "TEXT NOT NULL DEFAULT ''",
              "email": "TEXT NOT NULL DEFAULT ''",
              "observacoes": "TEXT NOT NULL DEFAULT ''",
              "ativo": "INTEGER NOT NULL DEFAULT 1"}
    for nome, tipo in campos.items():
        if nome not in colunas:
            conn.execute(f"ALTER TABLE clientes_fp ADD COLUMN {nome} {tipo}")
    conn.commit()

def buscar_cliente(conn, fp):
    fp = normalizar_fp(fp)
    if not fp:
        return None
    cursor = conn.execute("""SELECT fp_codigo, COALESCE(nome,'') nome,
       COALESCE(cidade,'') cidade, COALESCE(contato,'') contato,
       COALESCE(email,'') email, COALESCE(observacoes,'') observacoes,
       COALESCE(ativo,1) ativo FROM clientes_fp
       WHERE UPPER(TRIM(fp_codigo))=?""", (fp,))
    registro = cursor.fetchone()
    if registro is None:
        return None
    return dict(zip([x[0] for x in cursor.description], registro))

def _backup():
    try:
        backup_local_para_nuvem_async()
        st.info("Salvo localmente. Backup remoto solicitado, mas ainda não confirmado.")
    except Exception as exc:
        st.warning(f"Cadastro salvo localmente; falha ao solicitar backup: {exc}")

def render_cadastro_clientes(conn):
    st.subheader("👥 Cadastro de Clientes")
    st.caption("O código FP identifica o cliente. Arquivar não apaga suas ordens de serviço.")
    termo = st.text_input("🔎 Buscar por FP, nome, cidade ou contato", key="fp_busca")
    mostrar_inativos = st.checkbox("Mostrar clientes arquivados", key="fp_inativos")
    sql = """SELECT fp_codigo, COALESCE(nome,'') nome, COALESCE(cidade,'') cidade,
       COALESCE(contato,'') contato, COALESCE(email,'') email,
       COALESCE(observacoes,'') observacoes, COALESCE(ativo,1) ativo
       FROM clientes_fp WHERE 1=1"""
    params = []
    if not mostrar_inativos:
        sql += " AND ativo=1"
    if termo.strip():
        sql += " AND (fp_codigo LIKE ? OR nome LIKE ? OR cidade LIKE ? OR contato LIKE ?)"
        params = ["%" + termo.strip() + "%"] * 4
    sql += " ORDER BY fp_codigo COLLATE NOCASE"
    cur = conn.execute(sql, params)
    campos = [x[0] for x in cur.description]
    clientes = [dict(zip(campos, linha)) for linha in cur.fetchall()]
    st.caption(f"{len(clientes)} cadastro(s) encontrado(s)")
    modo = st.radio("Operação", ["Cadastrar", "Editar / arquivar"], horizontal=True, key="fp_modo")
    if modo == "Cadastrar":
        with st.form("fp_novo", clear_on_submit=True):
            fp = st.text_input("Código FP *", max_chars=80)
            nome = st.text_input("Nome / razão social *", max_chars=200)
            cidade = st.text_input("Cidade", max_chars=120)
            contato = st.text_input("Contato / telefone", max_chars=150)
            email = st.text_input("E-mail", max_chars=200)
            obs = st.text_area("Observações", max_chars=2000)
            salvar = st.form_submit_button("💾 Criar cadastro", type="primary")
        if salvar:
            codigo = normalizar_fp(fp)
            if not codigo or not nome.strip():
                st.error("Informe o código FP e o nome.")
            elif email.strip() and "@" not in email:
                st.error("E-mail inválido.")
            else:
                try:
                    conn.execute("""INSERT INTO clientes_fp
                        (fp_codigo,nome,cidade,contato,email,observacoes,ativo)
                        VALUES (?,?,?,?,?,?,1)""",
                        (codigo,nome.strip(),cidade.strip(),contato.strip(),email.strip(),obs.strip()))
                    conn.commit()
                    st.success("Cadastro criado.")
                    _backup()
                except sqlite3.IntegrityError:
                    st.error("Código FP já cadastrado. Selecione Editar / arquivar.")
    else:
        if not clientes:
            st.info("Nenhum cliente encontrado. Para reativar, marque 'Mostrar clientes arquivados'.")
            return
        por_fp = {c["fp_codigo"]: c for c in clientes}
        selecionado = st.selectbox("Cliente", list(por_fp),
            format_func=lambda fp: fp + " — " + (por_fp[fp]["nome"] or "Sem nome") + (" (arquivado)" if not por_fp[fp]["ativo"] else ""),
            key="fp_cliente_sel")
        cadastro = por_fp[selecionado]
        with st.form("fp_editar"):
            st.text_input("Código FP (não editável)", value=selecionado, disabled=True)
            nome = st.text_input("Nome / razão social *", value=cadastro["nome"], max_chars=200)
            cidade = st.text_input("Cidade", value=cadastro["cidade"], max_chars=120)
            contato = st.text_input("Contato / telefone", value=cadastro["contato"], max_chars=150)
            email = st.text_input("E-mail", value=cadastro["email"], max_chars=200)
            obs = st.text_area("Observações", value=cadastro["observacoes"], max_chars=2000)
            salvar = st.form_submit_button("💾 Salvar alterações", type="primary")
        if salvar:
            if not nome.strip():
                st.error("Informe o nome.")
            elif email.strip() and "@" not in email:
                st.error("E-mail inválido.")
            else:
                conn.execute("""UPDATE clientes_fp SET nome=?, cidade=?, contato=?,
                    email=?, observacoes=? WHERE fp_codigo=?""",
                    (nome.strip(),cidade.strip(),contato.strip(),email.strip(),obs.strip(),selecionado))
                conn.commit()
                st.success("Cadastro atualizado.")
                _backup()
        if cadastro["ativo"]:
            confirma = st.checkbox("Confirmo o arquivamento do cliente", key="fp_confirma_"+selecionado)
            if st.button("🗃️ Arquivar cliente", disabled=not confirma, key="fp_arquivar_"+selecionado):
                conn.execute("UPDATE clientes_fp SET ativo=0 WHERE fp_codigo=?", (selecionado,))
                conn.commit()
                _backup()
                st.rerun()
        elif st.button("♻️ Reativar cliente", key="fp_reativar_"+selecionado):
            conn.execute("UPDATE clientes_fp SET ativo=1 WHERE fp_codigo=?", (selecionado,))
            conn.commit()
            _backup()
            st.rerun()
    if clientes:
        st.divider()
        st.markdown("#### Lista de clientes")
        st.dataframe([{"FP": x["fp_codigo"], "Nome": x["nome"], "Cidade": x["cidade"],
            "Contato": x["contato"], "E-mail": x["email"],
            "Status": "Ativo" if x["ativo"] else "Arquivado"} for x in clientes],
            hide_index=True, use_container_width=True)
