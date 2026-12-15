import os
import re
import unicodedata
from datetime import datetime, timedelta

import pandas as pd
import streamlit as st
from supabase import Client, create_client

st.set_page_config(
    page_title="ABA-Route",
    page_icon="🗺️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("ABA-Route")

# URLs diretos (Raw) dos ficheiros CSV no GitHub
# URL_CLIENTES é usado apenas para subir/sincronizar dados com o Supabase
URL_CLIENTES = "https://raw.githubusercontent.com/tiagomazza/aba-route/main/clientes.csv"
URL_SAGE = "https://raw.githubusercontent.com/tiagomazza/aba-sales/main/data/SAGE.csv"
ENCODING = "latin-1"

COLUNAS_OBRIGATORIAS_CLIENTES = [
    "Cliente",
    "Nome",
    "Morada",
    "Localidade",
    "Telefone",
    "Telemóvel",
    "Vendedor",
    "Inactivo",
    "Cód.Postal",
]

# Mapeamento das colunas do CSV para as colunas da tabela `clientes` no Supabase
MAPA_COLUNAS_CLIENTES_SUPABASE = {
    "Cliente": "numero",
    "Número": "numero",
    "Numero": "numero",
    "Nome": "nome",
    "Morada": "morada",
    "Localidade": "localidade",
    "Telefone": "telefone",
    "Telemóvel": "telemovel",
    "Telemovel": "telemovel",
    "Vendedor": "vendedor",
    "Inactivo": "inactivo",
    "Inativo": "inactivo",
    "Cód.Postal": "cod_postal",
    "Cod.Postal": "cod_postal",
    "Cód. Postal": "cod_postal",
    "Cod. Postal": "cod_postal",
    "Código Postal": "cod_postal",
    "Codigo Postal": "cod_postal",
}

# Colunas numéricas (bigint/int) na tabela `clientes` do Supabase
COLUNAS_NUMERICAS_SUPABASE = {"numero", "telefone", "telemovel", "cod_postal"}


@st.cache_resource
def init_supabase() -> Client:
    url = st.secrets.get("SUPABASE_URL") or os.environ.get("SUPABASE_URL")
    key = st.secrets.get("SUPABASE_KEY") or os.environ.get("SUPABASE_KEY")

    if not url or not key:
        st.error(
            "Credenciais do Supabase em falta. Configure `SUPABASE_URL` e "
            "`SUPABASE_KEY` em `.streamlit/secrets.toml` ou nos Secrets do Streamlit Cloud."
        )
        st.stop()

    return create_client(url, key)


def normalizar_nome_coluna(col):
    s = str(col).strip().lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s)
    return s


def verificar_colunas_obrigatorias(df, colunas_obrigatorias):
    colunas_existentes_norm = {normalizar_nome_coluna(c) for c in df.columns}
    return [
        col
        for col in colunas_obrigatorias
        if normalizar_nome_coluna(col) not in colunas_existentes_norm
    ]


# Função auxiliar robusta para limpar e padronizar códigos/números de cliente
def limpar_codigo_cliente(val):
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    digitos = "".join(re.findall(r"\d+", s))
    if not digitos:
        return ""
    try:
        return str(int(digitos))
    except ValueError:
        return digitos


# Remove tudo o que não for número no código postal
def limpar_codigo_postal(val):
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return re.sub(r"\D+", "", s)


def sanitizar_registos_supabase(registos: list[dict]) -> list[dict]:
    limpos = []
    for reg in registos:
        novo_reg = {}
        for chave, valor in reg.items():
            # `inactivo` (booleano no Supabase) deve ir sempre como None (NULL), mesmo com 0 ou 1 no CSV
            if chave == "inactivo":
                novo_reg[chave] = None
                continue

            if valor is None or (isinstance(valor, float) and pd.isna(valor)):
                novo_reg[chave] = None
                continue

            texto = str(valor).strip()
            if texto == "" or texto.lower() == "nan":
                novo_reg[chave] = None
                continue

            if chave in COLUNAS_NUMERICAS_SUPABASE:
                digitos = re.sub(r"\D+", "", texto)
                if not digitos:
                    novo_reg[chave] = None
                else:
                    try:
                        novo_reg[chave] = int(digitos)
                    except ValueError:
                        novo_reg[chave] = digitos
            else:
                novo_reg[chave] = texto

        if novo_reg.get("numero") is not None:
            limpos.append(novo_reg)

    return limpos


# Lê o CSV do GitHub apenas para preparação e envio ao Supabase
@st.cache_data
def load_clientes_csv_github(url):
    df_temp = None
    for sep in [",", ";"]:
        try:
            df_temp = pd.read_csv(
                url,
                sep=sep,
                encoding=ENCODING,
                header=1,
                engine="python",
                on_bad_lines="skip",
            )
            if len(df_temp.columns) > 1:
                break
        except Exception:
            continue

    if df_temp is None or df_temp.empty:
        df_temp = pd.read_csv(
            url,
            sep=",",
            encoding=ENCODING,
            engine="python",
            on_bad_lines="skip",
        )

    colunas_em_falta = verificar_colunas_obrigatorias(df_temp, COLUNAS_OBRIGATORIAS_CLIENTES)

    for col in df_temp.columns:
        df_temp[col] = df_temp[col].fillna("").astype(str).str.replace("nan", "", case=False)

    for col in df_temp.columns:
        col_lower = col.strip().lower()
        if any(alvo in col_lower for alvo in ["cliente", "telefone", "telemóvel", "telemovel"]):
            df_temp[col] = df_temp[col].apply(limpar_codigo_cliente)

    for col in df_temp.columns:
        col_norm = normalizar_nome_coluna(col)
        if "cod.postal" in col_norm or "cod postal" in col_norm or "codigo postal" in col_norm:
            df_temp[col] = df_temp[col].apply(limpar_codigo_postal)

    return df_temp, colunas_em_falta


# Lê a tabela `clientes` do Supabase para processamento principal na aplicação
def carregar_clientes_supabase(sb: Client, page_size: int = 1000) -> pd.DataFrame:
    todos_registos = []
    inicio = 0

    while True:
        resposta = (
            sb.table("clientes")
            .select("*")
            .range(inicio, inicio + page_size - 1)
            .execute()
        )
        linhas = resposta.data or []
        if not linhas:
            break

        todos_registos.extend(linhas)
        if len(linhas) < page_size:
            break
        inicio += page_size

    if not todos_registos:
        return pd.DataFrame(columns=["numero", "nome", "morada", "localidade", "telefone", "telemovel", "vendedor", "cod_postal"])

    df_sb = pd.DataFrame(todos_registos)

    if "numero" in df_sb.columns:
        df_sb["numero"] = df_sb["numero"].apply(limpar_codigo_cliente)

    for col in ["telefone", "telemovel"]:
        if col in df_sb.columns:
            df_sb[col] = df_sb[col].apply(lambda v: "" if v is None or pd.isna(v) else limpar_codigo_cliente(v))

    if "cod_postal" in df_sb.columns:
        df_sb["cod_postal"] = df_sb["cod_postal"].apply(lambda v: "" if v is None or pd.isna(v) else limpar_codigo_postal(v))

    # Oculta a coluna `inactivo` na visualização/processamento
    if "inactivo" in df_sb.columns:
        df_sb = df_sb.drop(columns=["inactivo"])

    for col in df_sb.columns:
        if col not in ["numero"]:
            df_sb[col] = df_sb[col].fillna("").astype(str).str.replace("nan", "", case=False)

    return df_sb


# Função para carregar o ficheiro SAGE
@st.cache_data
def load_sage(url):
    df_temp = None
    for sep in [",", ";"]:
        try:
            df_temp = pd.read_csv(
                url,
                sep=sep,
                encoding=ENCODING,
                header=1,
                engine="python",
                on_bad_lines="skip",
            )
            if len(df_temp.columns) > 1:
                break
        except Exception:
            continue

    if df_temp is None or df_temp.empty:
        df_temp = pd.read_csv(
            url,
            sep=",",
            encoding=ENCODING,
            engine="python",
            on_bad_lines="skip",
        )

    for col in df_temp.columns:
        col_lower = col.strip().lower()
        if "cliente" in col_lower or "número" in col_lower or "numero" in col_lower:
            df_temp[col] = df_temp[col].apply(limpar_codigo_cliente)

    return df_temp


def preparar_df_clientes_supabase(df_dados: pd.DataFrame) -> pd.DataFrame:
    if df_dados.empty:
        return pd.DataFrame()

    mapa_por_norm = {
        normalizar_nome_coluna(origem): destino
        for origem, destino in MAPA_COLUNAS_CLIENTES_SUPABASE.items()
    }

    rename_dict = {}
    colunas_mapeadas = []
    for col in df_dados.columns:
        if col == "Venda no Periodo":
            continue
        destino = mapa_por_norm.get(normalizar_nome_coluna(col))
        if destino:
            rename_dict[col] = destino
            colunas_mapeadas.append(col)

    df_prep = df_dados[colunas_mapeadas].rename(columns=rename_dict).copy()

    if "numero" in df_prep.columns:
        df_prep["numero"] = df_prep["numero"].apply(limpar_codigo_cliente)
        df_prep = df_prep[df_prep["numero"] != ""].copy()
        df_prep = df_prep.drop_duplicates(subset=["numero"], keep="first").copy()

    if "cod_postal" in df_prep.columns:
        df_prep["cod_postal"] = df_prep["cod_postal"].apply(limpar_codigo_postal)

    # Garante `inactivo` presente e nulo para envio ao Supabase
    df_prep["inactivo"] = None

    return df_prep


def obter_numeros_existentes_supabase(sb: Client, page_size: int = 1000) -> set[str]:
    existentes = set()
    inicio = 0

    while True:
        resposta = (
            sb.table("clientes")
            .select("numero")
            .range(inicio, inicio + page_size - 1)
            .execute()
        )
        linhas = resposta.data or []
        if not linhas:
            break

        for linha in linhas:
            num_limpo = limpar_codigo_cliente(linha.get("numero"))
            if num_limpo:
                existentes.add(num_limpo)

        if len(linhas) < page_size:
            break
        inicio += page_size

    return existentes


def sincronizar_clientes_csv_para_supabase(sb: Client, df_csv_clientes: pd.DataFrame, batch_size: int = 500) -> dict:
    df_prep = preparar_df_clientes_supabase(df_csv_clientes)
    if df_prep.empty:
        return {
            "avaliados": 0,
            "inseridos": 0,
            "atualizados": 0,
        }

    if "numero" not in df_prep.columns:
        raise ValueError("A coluna mapeada 'numero' não foi encontrada para identificar o cliente.")

    numeros_existentes = obter_numeros_existentes_supabase(sb)
    registos = sanitizar_registos_supabase(df_prep.to_dict(orient="records"))

    if not registos:
        return {
            "avaliados": 0,
            "inseridos": 0,
            "atualizados": 0,
        }

    inseridos = sum(1 for r in registos if str(r["numero"]) not in numeros_existentes)
    atualizados = len(registos) - inseridos

    for i in range(0, len(registos), batch_size):
        lote = registos[i : i + batch_size]
        sb.table("clientes").upsert(lote, on_conflict="numero").execute()

    return {
        "avaliados": len(registos),
        "inseridos": inseridos,
        "atualizados": atualizados,
    }


supabase = init_supabase()

try:
    # 1. Processamento principal a partir da tabela `clientes` no Supabase
    df_clientes = carregar_clientes_supabase(supabase)
    df_sage = load_sage(URL_SAGE)

    col_zona_cli = next((c for c in df_clientes.columns if "descrição" in c.strip().lower() and "zona" in c.strip().lower()), None)
    if not col_zona_cli:
        col_zona_cli = next((c for c in df_clientes.columns if "zona" in c.strip().lower() or "localidade" in c.strip().lower()), None)

    col_doc_sage = next((c for c in df_sage.columns if c.strip().lower() in ["doc", "documento", "doc."]), None)
    col_vend_sage = next((c for c in df_sage.columns if "vendedor" in c.strip().lower()), None)
    col_data_sage = next((c for c in df_sage.columns if "data" in c.strip().lower()), None)

    df_sage_filt = df_sage.copy()
    if col_data_sage:
        df_sage_filt[col_data_sage] = pd.to_datetime(df_sage_filt[col_data_sage], errors="coerce")
        min_date = df_sage_filt[col_data_sage].min()
        max_date = df_sage_filt[col_data_sage].max()
        if pd.isna(min_date):
            min_date = datetime.now() - timedelta(days=90)
        if pd.isna(max_date):
            max_date = datetime.now()
    else:
        min_date = datetime.now() - timedelta(days=90)
        max_date = datetime.now()

    # --- PAINEL LATERAL ---
    st.sidebar.header("🎚️ Filtros")

    vendedores_selecionados = []
    if col_vend_sage:
        vendedores_unicos = sorted(df_sage_filt[col_vend_sage].dropna().astype(str).unique())
        vendedores_selecionados = st.sidebar.multiselect("🦸 Vendedor", options=vendedores_unicos, default=vendedores_unicos)

    zonas_cli_selecionadas = []
    if col_zona_cli:
        zonas_cli_unicas = sorted(df_clientes[col_zona_cli].dropna().astype(str).unique())
        zonas_cli_selecionadas = st.sidebar.multiselect("🌍 Zona / Localidade (Clientes Supabase)", options=zonas_cli_unicas, default=zonas_cli_unicas)

    st.sidebar.header("📊 Quantidade de Clientes")
    qtd_com_mov = st.sidebar.number_input("Com Movimentação", min_value=0, value=3, step=1)
    qtd_sem_mov = st.sidebar.number_input("Sem Movimentação", min_value=0, value=3, step=1)

    st.sidebar.markdown("---")

    default_start = max_date - timedelta(days=90)
    default_end = max_date
    data_inicio, data_fim = st.sidebar.date_input(
        "📅 Intervalo de Datas",
        value=(default_start, default_end),
        min_value=min_date,
        max_value=max_date,
    )

    docs_selecionados = []
    if col_doc_sage:
        docs_unicos = sorted(df_sage_filt[col_doc_sage].dropna().astype(str).unique())
        default_docs = [d for d in docs_unicos if "ft" in d.lower()]
        if not default_docs:
            default_docs = docs_unicos
        docs_selecionados = st.sidebar.multiselect("📄 Documento (SAGE)", options=docs_unicos, default=default_docs)

    # --- APLICAÇÃO DOS FILTROS NO SAGE ---
    if col_doc_sage and docs_selecionados:
        df_sage_filt = df_sage_filt[df_sage_filt[col_doc_sage].astype(str).isin(docs_selecionados)]
    if col_vend_sage and vendedores_selecionados:
        df_sage_filt = df_sage_filt[df_sage_filt[col_vend_sage].astype(str).isin(vendedores_selecionados)]
    if col_data_sage and data_inicio and data_fim:
        df_sage_filt = df_sage_filt[
            (df_sage_filt[col_data_sage] >= pd.to_datetime(data_inicio))
            & (df_sage_filt[col_data_sage] <= pd.to_datetime(data_fim))
        ]

    # --- APLICAÇÃO DOS FILTROS EM CLIENTES (TABELA SUPABASE) ---
    df_clientes_filt = df_clientes.copy()
    if col_zona_cli and zonas_cli_selecionadas:
        df_clientes_filt = df_clientes_filt[df_clientes_filt[col_zona_cli].astype(str).isin(zonas_cli_selecionadas)]

    # --- CRUZAÇÃO E DATAFRAME FINAL ---
    col_valor_sage = next((c for c in df_sage_filt.columns if "valor" in c.strip().lower()), None)
    col_cliente_sage = next(
        (c for c in df_sage_filt.columns if "número" in c.strip().lower() or "numero" in c.strip().lower() or c.strip().lower() == "cliente"),
        None,
    )
    col_cliente_clientes = next(
        (c for c in df_clientes_filt.columns if c.strip().lower() in ["numero", "número", "cliente"]),
        None,
    )

    df_clientes_vendas = df_clientes_filt.copy()
    if col_valor_sage and col_cliente_sage and col_cliente_clientes:
        df_sage_filt[col_valor_sage] = (
            df_sage_filt[col_valor_sage]
            .astype(str)
            .str.replace(",", ".", regex=False)
            .apply(lambda x: "".join(re.findall(r"[\d\.\-]", x)))
        )
        df_sage_filt[col_valor_sage] = pd.to_numeric(df_sage_filt[col_valor_sage], errors="coerce").fillna(0)

        df_agregado = df_sage_filt.groupby(col_cliente_sage, as_index=False)[col_valor_sage].sum()
        df_agregado.rename(columns={col_valor_sage: "Venda no Periodo"}, inplace=True)

        df_clientes_vendas[col_cliente_clientes] = df_clientes_vendas[col_cliente_clientes].astype(str).str.strip()
        df_agregado[col_cliente_sage] = df_agregado[col_cliente_sage].astype(str).str.strip()

        df_clientes_vendas = pd.merge(
            df_clientes_vendas,
            df_agregado,
            left_on=col_cliente_clientes,
            right_on=col_cliente_sage,
            how="left",
        )
        if col_cliente_sage in df_clientes_vendas.columns and col_cliente_sage != col_cliente_clientes:
            df_clientes_vendas = df_clientes_vendas.drop(columns=[col_cliente_sage])

        df_clientes_vendas["Venda no Periodo"] = df_clientes_vendas["Venda no Periodo"].fillna(0)

        df_com_mov = df_clientes_vendas[df_clientes_vendas["Venda no Periodo"] > 0].head(qtd_com_mov)
        df_sem_mov = df_clientes_vendas[df_clientes_vendas["Venda no Periodo"] == 0].head(qtd_sem_mov)

        df_clientes_vendas_final = pd.concat([df_com_mov, df_sem_mov]).reset_index(drop=True)
    else:
        df_clientes_vendas_final = df_clientes_vendas

    colunas_desejadas = []
    for col in df_sage_filt.columns:
        c_low = col.strip().lower()
        if any(k in c_low for k in ["data", "doc.", "documento", "valor", "vendedor", "cliente", "número", "numero"]):
            colunas_desejadas.append(col)

    df_sage_exibicao = df_sage_filt[colunas_desejadas] if colunas_desejadas else df_sage_filt

    # --- EXIBIÇÃO NA INTERFACE ---
    st.subheader("📁 Clientes com Venda no Período (Fonte: Tabela `clientes` no Supabase)")
    st.success(f"Clientes carregados do Supabase e cruzados com sucesso! ({len(df_clientes_vendas_final)} registos exibidos)")
    st.dataframe(df_clientes_vendas_final, use_container_width=True)

    st.markdown("---")

    st.subheader("☁️ Subir / Sincronizar CSV do GitHub para o Supabase (`numero` único)")
    df_csv_github, colunas_cli_em_falta = load_clientes_csv_github(URL_CLIENTES)
    if colunas_cli_em_falta:
        st.warning(
            "Atenção: não foram encontradas as seguintes colunas no CSV de Clientes: "
            + ", ".join(f"`{c}`" for c in colunas_cli_em_falta)
        )

    df_preview_sb = preparar_df_clientes_supabase(df_csv_github)
    st.caption(
        f"Fonte GitHub (`clientes.csv`): {len(df_preview_sb)} registo(s) único(s) por `numero`. "
        "Novos `numero` são inseridos; `numero` já existentes atualizam os restantes campos; `inactivo` vai sempre como `NULL`."
    )
    if not df_preview_sb.empty:
        st.dataframe(df_preview_sb.head(5), use_container_width=True)

    if st.button("🚀 Subir / Atualizar clientes do CSV para o Supabase", type="primary"):
        try:
            res = sincronizar_clientes_csv_para_supabase(supabase, df_csv_github)
            st.session_state["resultado_supabase"] = {"ok": True, "dados": res}
            st.rerun()
        except Exception as erro_envio:
            st.session_state["resultado_supabase"] = {"ok": False, "erro": str(erro_envio)}

    if "resultado_supabase" in st.session_state:
        estado = st.session_state["resultado_supabase"]
        if estado["ok"]:
            dados_res = estado["dados"]
            st.success(
                f"Sincronização concluída! {dados_res['inseridos']} novo(s) adicionado(s) e "
                f"{dados_res['atualizados']} existente(s) atualizado(s) (de {dados_res['avaliados']} avaliados)."
            )
        else:
            st.error(f"Erro ao sincronizar com a tabela `clientes` do Supabase: {estado['erro']}")

    st.markdown("---")

    st.subheader("📁 Ficheiro: SAGE (Filtrado)")
    st.success(f"SAGE.csv carregado com sucesso! ({len(df_sage_exibicao)} linhas exibidas)")
    st.dataframe(df_sage_exibicao, use_container_width=True)

except Exception as e:
    st.error(f"Erro ao carregar ou processar os dados: {e}")
