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
# Usados apenas para subir/sincronizar dados com o Supabase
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

# Mapeamento das colunas do CSV para a tabela `clientes` no Supabase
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

COLUNAS_NUMERICAS_SUPABASE = {"numero", "telefone", "telemovel", "cod_postal"}

# Mapeamento das colunas do CSV SAGE para a tabela `vendas` no Supabase
MAPA_COLUNAS_VENDAS_SUPABASE = {
    "Data": "data",
    "Doc.": "doc",
    "Doc": "doc",
    "Documento": "doc",
    "Artigo": "artigo",
    "Quant": "quantidade",
    "Quantidade": "quantidade",
    "Valor": "valor",
    "Desconto": "desconto",
    "Família": "familia",
    "Familia": "familia",
    "Nome": "nome",
    "Vendedor": "vendedor",
    "Cliente": "numero_cliente",
    "Número": "numero_cliente",
    "Numero": "numero_cliente",
    "Vias": "cancelado",
}

COLUNAS_INT_VENDAS = {"artigo", "quantidade", "numero_cliente"}
COLUNAS_FLOAT_VENDAS = {"valor"}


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
    # Remove sufixos entre parênteses ou colchetes, ex: "Artigo [Doc...]" -> "artigo"
    s = re.sub(r"\[.*?\]|\(.*?\)", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def verificar_colunas_obrigatorias(df, colunas_obrigatorias):
    colunas_existentes_norm = {normalizar_nome_coluna(c) for c in df.columns}
    return [
        col
        for col in colunas_obrigatorias
        if normalizar_nome_coluna(col) not in colunas_existentes_norm
    ]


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


def limpar_codigo_postal(val):
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return re.sub(r"\D+", "", s)


def parse_inteiro_seguro(val):
    if val is None or pd.isna(val):
        return None
    s = str(val).strip()
    if s == "" or s.lower() == "nan":
        return None
    if re.fullmatch(r"-?\d+\.0+", s):
        s = s.split(".")[0]
    match = re.search(r"-?\d+", s)
    if not match:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def parse_float_seguro(val):
    if val is None or pd.isna(val):
        return None
    s = str(val).strip()
    if s == "" or s.lower() == "nan":
        return None
    # Trata vírgula decimal (ex.: "1.234,56" ou "12,34")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    s = re.sub(r"[^\d\.\-]", "", s)
    if not s or s in {"-", ".", "-."}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_cancelado_vias(val) -> bool:
    """Retorna True se `Vias` for -1, caso contrário False."""
    if val is None or pd.isna(val):
        return False
    s = str(val).strip()
    if s == "-1":
        return True
    try:
        return float(s.replace(",", ".")) == -1.0
    except ValueError:
        return False


def parse_data_iso(val):
    if val is None or pd.isna(val):
        return None
    s = str(val).strip()
    if not s or s.lower() == "nan":
        return None
    dt = pd.to_datetime(s, dayfirst=True, errors="coerce")
    if pd.isna(dt):
        dt = pd.to_datetime(s, errors="coerce")
    if pd.isna(dt):
        return None
    return dt.strftime("%Y-%m-%d")


def sanitizar_registos_supabase(registos: list[dict]) -> list[dict]:
    limpos = []
    for reg in registos:
        novo_reg = {}
        for chave, valor in reg.items():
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
        return pd.DataFrame(
            columns=["numero", "nome", "morada", "localidade", "telefone", "telemovel", "vendedor", "cod_postal"]
        )

    df_sb = pd.DataFrame(todos_registos)

    if "numero" in df_sb.columns:
        df_sb["numero"] = df_sb["numero"].apply(limpar_codigo_cliente)

    for col in ["telefone", "telemovel"]:
        if col in df_sb.columns:
            df_sb[col] = df_sb[col].apply(lambda v: "" if v is None or pd.isna(v) else limpar_codigo_cliente(v))

    if "cod_postal" in df_sb.columns:
        df_sb["cod_postal"] = df_sb["cod_postal"].apply(lambda v: "" if v is None or pd.isna(v) else limpar_codigo_postal(v))

    if "inactivo" in df_sb.columns:
        df_sb = df_sb.drop(columns=["inactivo"])

    for col in df_sb.columns:
        if col not in ["numero"]:
            df_sb[col] = df_sb[col].fillna("").astype(str).str.replace("nan", "", case=False)

    return df_sb


# Lê o CSV do GitHub apenas para preparação e envio à tabela `vendas` no Supabase
@st.cache_data
def load_sage_csv_github(url):
    df_temp = None
    for sep in [";", ","]:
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
            sep=";",
            encoding=ENCODING,
            engine="python",
            on_bad_lines="skip",
        )

    return df_temp


def preparar_df_vendas_supabase(df_dados: pd.DataFrame) -> pd.DataFrame:
    if df_dados.empty:
        return pd.DataFrame(
            columns=[
                "data",
                "doc",
                "artigo",
                "quantidade",
                "valor",
                "desconto",
                "familia",
                "nome",
                "vendedor",
                "numero_cliente",
                "cancelado",
            ]
        )

    mapa_por_norm = {
        normalizar_nome_coluna(origem): destino
        for origem, destino in MAPA_COLUNAS_VENDAS_SUPABASE.items()
    }

    rename_dict = {}
    colunas_mapeadas = []
    for col in df_dados.columns:
        destino = mapa_por_norm.get(normalizar_nome_coluna(col))
        if destino and destino not in rename_dict.values():
            rename_dict[col] = destino
            colunas_mapeadas.append(col)

    df_prep = df_dados[colunas_mapeadas].rename(columns=rename_dict).copy()

    # Garante todas as colunas previstas no esquema da tabela `vendas`
    colunas_alvo = [
        "data",
        "doc",
        "artigo",
        "quantidade",
        "valor",
        "desconto",
        "familia",
        "nome",
        "vendedor",
        "numero_cliente",
        "cancelado",
    ]
    for col in colunas_alvo:
        if col not in df_prep.columns:
            df_prep[col] = None

    df_prep["data"] = df_prep["data"].apply(parse_data_iso)

    for col_txt in ["doc", "desconto", "familia", "nome", "vendedor"]:
        df_prep[col_txt] = df_prep[col_txt].apply(
            lambda v: None if v is None or pd.isna(v) or str(v).strip() == "" or str(v).strip().lower() == "nan" else str(v).strip()
        )

    for col_int in COLUNAS_INT_VENDAS:
        df_prep[col_int] = df_prep[col_int].apply(parse_inteiro_seguro)

    for col_flt in COLUNAS_FLOAT_VENDAS:
        df_prep[col_flt] = df_prep[col_flt].apply(parse_float_seguro)

    df_prep["cancelado"] = df_prep["cancelado"].apply(parse_cancelado_vias).astype(bool)

    return df_prep[colunas_alvo].copy()


def sanitizar_registos_vendas_supabase(df_prep: pd.DataFrame) -> list[dict]:
    registos = []
    for row in df_prep.to_dict(orient="records"):
        limpo = {}
        for k, v in row.items():
            if k == "cancelado":
                limpo[k] = bool(v)
            elif v is None or (isinstance(v, float) and pd.isna(v)):
                limpo[k] = None
            elif k in COLUNAS_INT_VENDAS:
                val_int = parse_inteiro_seguro(v)
                limpo[k] = val_int
            elif k in COLUNAS_FLOAT_VENDAS:
                val_flt = parse_float_seguro(v)
                limpo[k] = val_flt
            else:
                txt = str(v).strip()
                limpo[k] = None if txt == "" or txt.lower() == "nan" else txt
        registos.append(limpo)
    return registos


def limpar_e_reensirir_vendas_supabase(sb: Client, df_csv_sage: pd.DataFrame, batch_size: int = 500) -> dict:
    df_prep = preparar_df_vendas_supabase(df_csv_sage)
    registos = sanitizar_registos_vendas_supabase(df_prep)

    # Apaga todos os registos existentes na tabela `vendas`
    try:
        sb.table("vendas").delete().not_.is_("id", "null").execute()
    except Exception:
        # Caso a tabela não tenha coluna `id`, apaga filtrando por `cancelado` (sempre booleano)
        sb.table("vendas").delete().in_("cancelado", [True, False]).execute()

    inseridos = 0
    for i in range(0, len(registos), batch_size):
        lote = registos[i : i + batch_size]
        if lote:
            sb.table("vendas").insert(lote).execute()
            inseridos += len(lote)

    return {
        "avaliados": len(registos),
        "inseridos": inseridos,
    }


def carregar_vendas_supabase(sb: Client, page_size: int = 1000) -> pd.DataFrame:
    todos_registos = []
    inicio = 0

    while True:
        resposta = (
            sb.table("vendas")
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

    colunas_padrao = [
        "data",
        "doc",
        "artigo",
        "quantidade",
        "valor",
        "desconto",
        "familia",
        "nome",
        "vendedor",
        "numero_cliente",
        "cancelado",
    ]
    if not todos_registos:
        return pd.DataFrame(columns=colunas_padrao)

    df_sb = pd.DataFrame(todos_registos)

    if "numero_cliente" in df_sb.columns:
        df_sb["numero_cliente"] = df_sb["numero_cliente"].apply(limpar_codigo_cliente)

    if "valor" in df_sb.columns:
        df_sb["valor"] = pd.to_numeric(df_sb["valor"], errors="coerce").fillna(0.0)

    if "cancelado" in df_sb.columns:
        df_sb["cancelado"] = df_sb["cancelado"].fillna(False).astype(bool)
    else:
        df_sb["cancelado"] = False

    return df_sb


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
    # 1. Processamento principal a partir das tabelas `clientes` e `vendas` no Supabase
    df_clientes = carregar_clientes_supabase(supabase)
    df_vendas = carregar_vendas_supabase(supabase)

    col_zona_cli = next(
        (c for c in df_clientes.columns if "descrição" in c.strip().lower() and "zona" in c.strip().lower()),
        None,
    )
    if not col_zona_cli:
        col_zona_cli = next(
            (c for c in df_clientes.columns if "zona" in c.strip().lower() or "localidade" in c.strip().lower()),
            None,
        )

    col_doc_vendas = "doc" if "doc" in df_vendas.columns else None
    col_vend_vendas = "vendedor" if "vendedor" in df_vendas.columns else None
    col_data_vendas = "data" if "data" in df_vendas.columns else None
    col_valor_vendas = "valor" if "valor" in df_vendas.columns else None
    col_cliente_vendas = "numero_cliente" if "numero_cliente" in df_vendas.columns else None

    df_vendas_filt = df_vendas.copy()
    if col_data_vendas and not df_vendas_filt.empty:
        df_vendas_filt[col_data_vendas] = pd.to_datetime(df_vendas_filt[col_data_vendas], errors="coerce")
        min_date = df_vendas_filt[col_data_vendas].min()
        max_date = df_vendas_filt[col_data_vendas].max()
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
    if col_vend_vendas and not df_vendas_filt.empty:
        vendedores_unicos = sorted(
            v for v in df_vendas_filt[col_vend_vendas].dropna().astype(str).unique() if v.strip() != ""
        )
        vendedores_selecionados = st.sidebar.multiselect(
            "🦸 Vendedor", options=vendedores_unicos, default=vendedores_unicos
        )

    zonas_cli_selecionadas = []
    if col_zona_cli and not df_clientes.empty:
        zonas_cli_unicas = sorted(
            z for z in df_clientes[col_zona_cli].dropna().astype(str).unique() if z.strip() != ""
        )
        zonas_cli_selecionadas = st.sidebar.multiselect(
            "🌍 Zona / Localidade (Clientes Supabase)", options=zonas_cli_unicas, default=zonas_cli_unicas
        )

    st.sidebar.header("📊 Quantidade de Clientes")
    qtd_com_mov = st.sidebar.number_input("Com Movimentação", min_value=0, value=3, step=1)
    qtd_sem_mov = st.sidebar.number_input("Sem Movimentação", min_value=0, value=3, step=1)

    st.sidebar.markdown("---")

    default_start = max(min_date, max_date - timedelta(days=90))
    default_end = max_date
    intervalo_datas = st.sidebar.date_input(
        "📅 Intervalo de Datas",
        value=(default_start, default_end),
        min_value=min_date,
        max_value=max_date,
    )

    docs_selecionados = []
    if col_doc_vendas and not df_vendas_filt.empty:
        docs_unicos = sorted(
            d for d in df_vendas_filt[col_doc_vendas].dropna().astype(str).unique() if d.strip() != ""
        )
        default_docs = [d for d in docs_unicos if "ft" in d.lower()]
        if not default_docs:
            default_docs = docs_unicos
        docs_selecionados = st.sidebar.multiselect(
            "📄 Documento (Vendas Supabase)", options=docs_unicos, default=default_docs
        )

    excluir_cancelados = st.sidebar.checkbox("🚫 Excluir documentos cancelados (`Vias = -1`)", value=True)

    # --- APLICAÇÃO DOS FILTROS EM VENDAS (TABELA SUPABASE) ---
    if excluir_cancelados and "cancelado" in df_vendas_filt.columns and not df_vendas_filt.empty:
        df_vendas_filt = df_vendas_filt[~df_vendas_filt["cancelado"].astype(bool)]
    if col_doc_vendas and docs_selecionados and not df_vendas_filt.empty:
        df_vendas_filt = df_vendas_filt[df_vendas_filt[col_doc_vendas].astype(str).isin(docs_selecionados)]
    if col_vend_vendas and vendedores_selecionados and not df_vendas_filt.empty:
        df_vendas_filt = df_vendas_filt[df_vendas_filt[col_vend_vendas].astype(str).isin(vendedores_selecionados)]
    if col_data_vendas and not df_vendas_filt.empty:
        if isinstance(intervalo_datas, (list, tuple)) and len(intervalo_datas) == 2:
            d_ini, d_fim = intervalo_datas
            if d_ini and d_fim:
                df_vendas_filt = df_vendas_filt[
                    (df_vendas_filt[col_data_vendas] >= pd.to_datetime(d_ini))
                    & (df_vendas_filt[col_data_vendas] <= pd.to_datetime(d_fim))
                ]

    # --- APLICAÇÃO DOS FILTROS EM CLIENTES (TABELA SUPABASE) ---
    df_clientes_filt = df_clientes.copy()
    if col_zona_cli and zonas_cli_selecionadas and not df_clientes_filt.empty:
        df_clientes_filt = df_clientes_filt[df_clientes_filt[col_zona_cli].astype(str).isin(zonas_cli_selecionadas)]

    # --- CRUZAÇÃO E DATAFRAME FINAL ---
    col_cliente_clientes = next(
        (c for c in df_clientes_filt.columns if c.strip().lower() in ["numero", "número", "cliente"]),
        None,
    )

    df_clientes_vendas = df_clientes_filt.copy()
    if col_valor_vendas and col_cliente_vendas and col_cliente_clientes and not df_clientes_vendas.empty:
        if not df_vendas_filt.empty:
            df_vendas_calc = df_vendas_filt.copy()
            df_vendas_calc[col_valor_vendas] = pd.to_numeric(df_vendas_calc[col_valor_vendas], errors="coerce").fillna(0.0)
            df_vendas_calc[col_cliente_vendas] = df_vendas_calc[col_cliente_vendas].apply(limpar_codigo_cliente)
            df_vendas_calc = df_vendas_calc[df_vendas_calc[col_cliente_vendas] != ""]

            df_agregado = df_vendas_calc.groupby(col_cliente_vendas, as_index=False)[col_valor_vendas].sum()
            df_agregado.rename(columns={col_valor_vendas: "Venda no Periodo"}, inplace=True)
        else:
            df_agregado = pd.DataFrame(columns=[col_cliente_vendas, "Venda no Periodo"])

        df_clientes_vendas[col_cliente_clientes] = df_clientes_vendas[col_cliente_clientes].apply(limpar_codigo_cliente)

        df_clientes_vendas = pd.merge(
            df_clientes_vendas,
            df_agregado,
            left_on=col_cliente_clientes,
            right_on=col_cliente_vendas,
            how="left",
        )
        if col_cliente_vendas in df_clientes_vendas.columns and col_cliente_vendas != col_cliente_clientes:
            df_clientes_vendas = df_clientes_vendas.drop(columns=[col_cliente_vendas])

        df_clientes_vendas["Venda no Periodo"] = df_clientes_vendas["Venda no Periodo"].fillna(0.0)

        df_com_mov = df_clientes_vendas[df_clientes_vendas["Venda no Periodo"] > 0].head(qtd_com_mov)
        df_sem_mov = df_clientes_vendas[df_clientes_vendas["Venda no Periodo"] == 0].head(qtd_sem_mov)

        df_clientes_vendas_final = pd.concat([df_com_mov, df_sem_mov]).reset_index(drop=True)
    else:
        df_clientes_vendas_final = df_clientes_vendas

    colunas_desejadas = [
        c
        for c in ["data", "doc", "artigo", "quantidade", "valor", "desconto", "familia", "nome", "vendedor", "numero_cliente", "cancelado"]
        if c in df_vendas_filt.columns
    ]
    df_vendas_exibicao = df_vendas_filt[colunas_desejadas] if colunas_desejadas else df_vendas_filt

    # --- EXIBIÇÃO NA INTERFACE ---
    st.subheader("📁 Clientes com Venda no Período (Fontes: Tabelas `clientes` e `vendas` no Supabase)")
    st.success(
        f"Dados carregados do Supabase e cruzados com sucesso! ({len(df_clientes_vendas_final)} registos exibidos)"
    )
    st.dataframe(df_clientes_vendas_final, use_container_width=True)

    st.markdown("---")

    st.subheader("☁️ Subir / Sincronizar CSV de Clientes do GitHub para o Supabase (`numero` único)")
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

    st.subheader("☁️ Apagar e Reenviar CSV SAGE para a Tabela `vendas` no Supabase")
    df_csv_sage = load_sage_csv_github(URL_SAGE)
    df_preview_vendas = preparar_df_vendas_supabase(df_csv_sage)
    st.caption(
        f"Fonte GitHub (`SAGE.csv`): {len(df_preview_vendas)} linha(s) mapeada(s) para `vendas`. "
        "`Vias == -1` define `cancelado = True` (qualquer outro valor define `cancelado = False`). "
        "Ao clicar no botão, toda a tabela `vendas` é apagada e reenviada."
    )
    if not df_preview_vendas.empty:
        st.dataframe(df_preview_vendas.head(5), use_container_width=True)

    if st.button("🔄 Apagar e Reenviar vendas do CSV para o Supabase", type="secondary"):
        try:
            res_vendas = limpar_e_reensirir_vendas_supabase(supabase, df_csv_sage)
            st.session_state["resultado_vendas_supabase"] = {"ok": True, "dados": res_vendas}
            st.rerun()
        except Exception as erro_vendas:
            st.session_state["resultado_vendas_supabase"] = {"ok": False, "erro": str(erro_vendas)}

    if "resultado_vendas_supabase" in st.session_state:
        estado_v = st.session_state["resultado_vendas_supabase"]
        if estado_v["ok"]:
            dados_v = estado_v["dados"]
            st.success(
                f"Tabela `vendas` atualizada com sucesso! {dados_v['inseridos']} registo(s) inserido(s) "
                f"(de {dados_v['avaliados']} avaliados)."
            )
        else:
            st.error(f"Erro ao apagar/reenviar a tabela `vendas` no Supabase: {estado_v['erro']}")
            
st.write("Colunas lidas no SAGE.csv:", list(df_csv_sage.columns))
st.write("Linhas lidas no CSV:", len(df_csv_sage), "| Linhas preparadas:", len(df_preview_vendas))
    st.markdown("---")

    st.subheader("📁 Vendas (Fonte: Tabela `vendas` no Supabase - Filtrado)")
    st.success(f"Vendas carregadas do Supabase com sucesso! ({len(df_vendas_exibicao)} linhas exibidas)")
    st.dataframe(df_vendas_exibicao, use_container_width=True)

except Exception as e:
    st.error(f"Erro ao carregar ou processar os dados: {e}")
