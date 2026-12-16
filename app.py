import os
import re
import traceback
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
COLUNAS_CLIENTES_SUPA = [
    "numero",
    "nome",
    "morada",
    "localidade",
    "telefone",
    "telemovel",
    "vendedor",
    "cod_postal",
]

# Mapeamento das colunas do CSV SAGE para a tabela `vendas` no Supabase
MAPA_COLUNAS_VENDAS_SUPABASE = {
    "Data": "data",
    "Doc.": "doc",
    "Doc": "doc",
    "Documento": "doc",
    "Número": "numero_doc",
    "Numero": "numero_doc",
    "Nº": "numero_doc",
    "N.": "numero_doc",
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
    "Vias": "cancelado",
}

COLUNAS_INT_VENDAS = {"artigo", "quantidade", "numero_cliente"}
COLUNAS_FLOAT_VENDAS = {"valor"}
COLUNAS_VENDAS_SUPA = [
    "data",
    "doc",
    "numero_doc",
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


def formatar_euros(valor: float) -> str:
    """Formata um número float no padrão financeiro europeu em euros (ex: 1.234,56 €)."""
    try:
        val = float(valor)
    except (TypeError, ValueError):
        val = 0.0
    texto = f"{val:,.2f}"
    texto = texto.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{texto} €"


def extrair_partes_cp7(cp_raw) -> tuple[str, int] | None:
    """Extrai (4_primeiros_digitos, ultimos_3_digitos_int) de um código postal de 7 dígitos."""
    digitos = limpar_codigo_postal(cp_raw)
    if len(digitos) < 7:
        return None
    cp7 = digitos[:7]
    prefixo4 = cp7[:4]
    try:
        ultimos3 = int(cp7[4:7])
    except ValueError:
        return None
    return prefixo4, ultimos3


def encontrar_sem_mov_mais_proximo(
    row_mov: pd.Series,
    df_sem_mov_pool: pd.DataFrame,
    usados_numeros: set[str],
) -> pd.Series | None:
    """
    Busca um cliente sem movimentação com os mesmos 4 primeiros dígitos do CP
    e os últimos 3 dígitos mais próximos (acima ou abaixo) do cliente movimentado.
    """
    if df_sem_mov_pool.empty:
        return None

    partes_mov = extrair_partes_cp7(row_mov.get("cod_postal", ""))
    if not partes_mov:
        return None

    prefixo4_mov, ultimos3_mov = partes_mov
    num_mov = str(row_mov.get("numero", "")).strip()

    candidatos = []
    for _, cand in df_sem_mov_pool.iterrows():
        num_cand = str(cand.get("numero", "")).strip()
        if num_cand == num_mov:
            continue

        partes_cand = extrair_partes_cp7(cand.get("cod_postal", ""))
        if not partes_cand:
            continue

        prefixo4_cand, ultimos3_cand = partes_cand
        if prefixo4_cand != prefixo4_mov:
            continue

        distancia = abs(ultimos3_cand - ultimos3_mov)
        ja_usado = 1 if (num_cand and num_cand in usados_numeros) else 0
        candidatos.append((ja_usado, distancia, ultimos3_cand, str(cand.get("nome", "")), cand))

    if not candidatos:
        return None

    candidatos.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    melhor_cand = candidatos[0][4]
    num_escolhido = str(melhor_cand.get("numero", "")).strip()
    if num_escolhido:
        usados_numeros.add(num_escolhido)
    return melhor_cand


def registrar_log(logs: list[str], mensagem: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    logs.append(f"[{ts}] {mensagem}")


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


def normalizar_nome_coluna(col) -> str:
    s = str(col).strip().lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\[.*?\]|\(.*?\)", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def verificar_colunas_obrigatorias(df: pd.DataFrame, colunas_obrigatorias: list[str]) -> list[str]:
    colunas_existentes_norm = {normalizar_nome_coluna(c) for c in df.columns}
    return [
        col
        for col in colunas_obrigatorias
        if normalizar_nome_coluna(col) not in colunas_existentes_norm
    ]


def limpar_codigo_cliente(val) -> str:
    if val is None or pd.isna(val):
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


def limpar_codigo_postal(val) -> str:
    if val is None or pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return re.sub(r"\D+", "", s)


def limpar_desconto(val):
    if val is None or pd.isna(val):
        return None
    s = str(val).replace("=", "").replace('"', "").strip()
    if s == "" or s.lower() == "nan":
        return None
    return s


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
    """Devolve True se `Vias` for -1; qualquer outra coisa devolve False."""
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
    if s == "" or s.lower() == "nan":
        return None
    dt = pd.to_datetime(s, dayfirst=True, errors="coerce")
    if pd.isna(dt):
        dt = pd.to_datetime(s, errors="coerce")
    if pd.isna(dt):
        return None
    return dt.strftime("%Y-%m-%d")


def sanitizar_registos_clientes(registos: list[dict]) -> list[dict]:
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


def _paginar_query_supabase(query_builder, page_size: int = 1000) -> list[dict]:
    """Executa uma query do Supabase paginando automaticamente caso ultrapasse 1000 linhas."""
    todos = []
    inicio = 0
    while True:
        resp = query_builder.range(inicio, inicio + page_size - 1).execute()
        linhas = resp.data or []
        if not linhas:
            break
        todos.extend(linhas)
        if len(linhas) < page_size:
            break
        inicio += page_size
    return todos


# ==============================================================================
# CONSULTAS OTIMIZADAS NO SUPABASE (COM CACHE E FILTROS NA QUERY)
# ==============================================================================
@st.cache_data(ttl=300, show_spinner=False)
def obter_metadados_filtros(_sb: Client) -> dict:
    """Carrega apenas as colunas necessárias para popular os filtros da barra lateral."""
    linhas_cli = _paginar_query_supabase(_sb.table("clientes").select("vendedor, localidade"))
    linhas_ven = _paginar_query_supabase(_sb.table("vendas").select("vendedor, doc, data"))

    vendedores = sorted(
        {
            str(r["vendedor"]).strip()
            for r in (linhas_cli + linhas_ven)
            if r.get("vendedor") is not None and str(r["vendedor"]).strip() != ""
        }
    )

    zonas = sorted(
        {
            str(r["localidade"]).strip()
            for r in linhas_cli
            if r.get("localidade") is not None and str(r["localidade"]).strip() != ""
        }
    )

    docs = sorted(
        {
            str(r["doc"]).strip()
            for r in linhas_ven
            if r.get("doc") is not None and str(r["doc"]).strip() != ""
        }
    )

    datas_validas = pd.to_datetime(
        [r["data"] for r in linhas_ven if r.get("data")], errors="coerce"
    ).dropna()

    if not datas_validas.empty:
        min_date = datas_validas.min().to_pydatetime()
        max_date = datas_validas.max().to_pydatetime()
    else:
        min_date = datetime.now() - timedelta(days=90)
        max_date = datetime.now()

    return {
        "vendedores": vendedores,
        "zonas": zonas,
        "docs": docs,
        "min_date": min_date,
        "max_date": max_date,
    }


@st.cache_data(ttl=120, show_spinner=False)
def buscar_clientes_filtrados(
    _sb: Client,
    vendedores: tuple[str, ...],
    zonas: tuple[str, ...],
    prefixo_cp: str,
) -> pd.DataFrame:
    """Consulta `clientes` aplicando os filtros diretamente no Supabase."""
    query = _sb.table("clientes").select(",".join(COLUNAS_CLIENTES_SUPA))

    if vendedores:
        query = query.in_("vendedor", list(vendedores))
    if zonas:
        query = query.in_("localidade", list(zonas))
    if prefixo_cp:
        cp_limpo = limpar_codigo_postal(prefixo_cp)
        if cp_limpo:
            query = query.ilike("cod_postal", f"{cp_limpo}%")

    try:
        registos = _paginar_query_supabase(query)
    except Exception:
        query_base = _sb.table("clientes").select(",".join(COLUNAS_CLIENTES_SUPA))
        if vendedores:
            query_base = query_base.in_("vendedor", list(vendedores))
        if zonas:
            query_base = query_base.in_("localidade", list(zonas))
        registos = _paginar_query_supabase(query_base)

    if not registos:
        return pd.DataFrame(columns=COLUNAS_CLIENTES_SUPA)

    df_sb = pd.DataFrame(registos)

    if "numero" in df_sb.columns:
        df_sb["numero"] = df_sb["numero"].apply(limpar_codigo_cliente)

    for col in ["telefone", "telemovel"]:
        if col in df_sb.columns:
            df_sb[col] = df_sb[col].apply(
                lambda v: "" if v is None or pd.isna(v) else limpar_codigo_cliente(v)
            )

    if "cod_postal" in df_sb.columns:
        df_sb["cod_postal"] = df_sb["cod_postal"].apply(
            lambda v: "" if v is None or pd.isna(v) else limpar_codigo_postal(v)
        )
        if prefixo_cp:
            cp_limpo = limpar_codigo_postal(prefixo_cp)
            if cp_limpo:
                df_sb = df_sb[df_sb["cod_postal"].str.startswith(cp_limpo)].copy()

    for col in df_sb.columns:
        if col != "numero":
            df_sb[col] = df_sb[col].fillna("").astype(str).str.replace("nan", "", case=False)

    return df_sb


@st.cache_data(ttl=120, show_spinner=False)
def buscar_vendas_filtradas(
    _sb: Client,
    vendedores: tuple[str, ...],
    docs: tuple[str, ...],
    data_ini: str | None,
    data_fim: str | None,
    excluir_cancelados: bool,
) -> tuple[pd.DataFrame, str | None]:
    """Consulta `vendas` aplicando os filtros diretamente no Supabase."""
    try:
        query = _sb.table("vendas").select(",".join(COLUNAS_VENDAS_SUPA))

        if excluir_cancelados:
            query = query.eq("cancelado", False)
        if vendedores:
            query = query.in_("vendedor", list(vendedores))
        if docs:
            query = query.in_("doc", list(docs))
        if data_ini:
            query = query.gte("data", data_ini)
        if data_fim:
            query = query.lte("data", data_fim)

        registos = _paginar_query_supabase(query)
    except Exception as e:
        return pd.DataFrame(columns=COLUNAS_VENDAS_SUPA), f"{e}\n{traceback.format_exc()}"

    if not registos:
        return pd.DataFrame(columns=COLUNAS_VENDAS_SUPA), None

    df_sb = pd.DataFrame(registos)

    if "numero_cliente" in df_sb.columns:
        df_sb["numero_cliente"] = df_sb["numero_cliente"].apply(limpar_codigo_cliente)

    if "desconto" in df_sb.columns:
        df_sb["desconto"] = df_sb["desconto"].apply(
            lambda v: "" if v is None or pd.isna(v) else (limpar_desconto(v) or "")
        )

    if "valor" in df_sb.columns:
        df_sb["valor"] = pd.to_numeric(df_sb["valor"], errors="coerce").fillna(0.0)

    if "cancelado" in df_sb.columns:
        df_sb["cancelado"] = df_sb["cancelado"].fillna(False).astype(bool)
    else:
        df_sb["cancelado"] = False

    return df_sb, None


# ==============================================================================
# LEITURA E SINCRONIZAÇÃO DE CSVs (GITHUB -> SUPABASE)
# ==============================================================================
@st.cache_data(ttl=600, show_spinner=False)
def load_clientes_csv_github(url: str):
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


def baixar_e_ler_sage_csv(url: str, logs: list[str]) -> tuple[pd.DataFrame, dict]:
    diag = {
        "url": url,
        "sep_usado": None,
        "header_usado": None,
        "tentativas": [],
        "erro_geral": None,
    }

    for header_opt in [1, 0, 2]:
        for sep in [";", ",", "\t"]:
            try:
                df_try = pd.read_csv(
                    url,
                    sep=sep,
                    encoding=ENCODING,
                    header=header_opt,
                    engine="python",
                    on_bad_lines="skip",
                )
                cols_norm = [normalizar_nome_coluna(c) for c in df_try.columns]
                match_score = sum(
                    1
                    for alvo in ["data", "doc", "valor", "vendedor", "cliente", "vias"]
                    if any(alvo in cn for cn in cols_norm)
                )
                diag["tentativas"].append(
                    {
                        "header": header_opt,
                        "sep": sep,
                        "linhas": len(df_try),
                        "colunas": list(df_try.columns),
                        "score": match_score,
                    }
                )
                if len(df_try.columns) > 1 and match_score >= 3:
                    diag["sep_usado"] = sep
                    diag["header_usado"] = header_opt
                    registrar_log(
                        logs,
                        f"SAGE.csv lido com header={header_opt}, sep={repr(sep)} ({len(df_try)} linhas).",
                    )
                    return df_try, diag
            except Exception as ex:
                diag["tentativas"].append(
                    {
                        "header": header_opt,
                        "sep": sep,
                        "erro": str(ex),
                    }
                )

    validas = [t for t in diag["tentativas"] if "linhas" in t and len(t.get("colunas", [])) > 1]
    if validas:
        melhor = max(validas, key=lambda x: x.get("score", 0))
        df_fallback = pd.read_csv(
            url,
            sep=melhor["sep"],
            encoding=ENCODING,
            header=melhor["header"],
            engine="python",
            on_bad_lines="skip",
        )
        diag["sep_usado"] = melhor["sep"]
        diag["header_usado"] = melhor["header"]
        registrar_log(
            logs,
            f"SAGE.csv lido via fallback com header={melhor['header']}, sep={repr(melhor['sep'])} ({len(df_fallback)} linhas).",
        )
        return df_fallback, diag

    try:
        df_last = pd.read_csv(
            url,
            sep=";",
            encoding=ENCODING,
            engine="python",
            on_bad_lines="skip",
        )
        diag["sep_usado"] = ";"
        diag["header_usado"] = 0
        registrar_log(logs, f"SAGE.csv lido via último recurso ({len(df_last)} linhas).")
        return df_last, diag
    except Exception:
        diag["erro_geral"] = traceback.format_exc()
        registrar_log(logs, f"Falha crítica ao ler SAGE.csv:\n{diag['erro_geral']}")
        return pd.DataFrame(), diag


def preparar_df_vendas_supabase(df_dados: pd.DataFrame, logs: list[str]) -> tuple[pd.DataFrame, dict]:
    info_map = {
        "colunas_csv": list(df_dados.columns) if df_dados is not None else [],
        "mapeadas": {},
        "nao_mapeadas": [],
        "colunas_faltando_no_csv": [],
    }

    if df_dados is None or df_dados.empty:
        registrar_log(logs, "DataFrame SAGE bruto está vazio.")
        return pd.DataFrame(columns=COLUNAS_VENDAS_SUPA), info_map

    mapa_por_norm = {
        normalizar_nome_coluna(origem): destino
        for origem, destino in MAPA_COLUNAS_VENDAS_SUPABASE.items()
    }

    rename_dict = {}
    colunas_mapeadas = []
    for col in df_dados.columns:
        col_norm = normalizar_nome_coluna(col)
        destino = mapa_por_norm.get(col_norm)
        if not destino:
            for prefixo, dest in mapa_por_norm.items():
                if col_norm == prefixo or col_norm.startswith(prefixo + " "):
                    destino = dest
                    break
        if destino and destino not in rename_dict.values():
            rename_dict[col] = destino
            colunas_mapeadas.append(col)
            info_map["mapeadas"][col] = destino
        else:
            info_map["nao_mapeadas"].append(col)

    df_prep = df_dados[colunas_mapeadas].rename(columns=rename_dict).copy()

    for col in COLUNAS_VENDAS_SUPA:
        if col not in df_prep.columns:
            df_prep[col] = None
            info_map["colunas_faltando_no_csv"].append(col)

    df_prep["data"] = df_prep["data"].apply(parse_data_iso)
    df_prep["desconto"] = df_prep["desconto"].apply(limpar_desconto)

    for col_txt in ["doc", "numero_doc", "familia", "nome", "vendedor"]:
        df_prep[col_txt] = df_prep[col_txt].apply(
            lambda v: None
            if v is None or pd.isna(v) or str(v).strip() == "" or str(v).strip().lower() == "nan"
            else str(v).strip()
        )

    for col_int in COLUNAS_INT_VENDAS:
        df_prep[col_int] = df_prep[col_int].apply(parse_inteiro_seguro)

    for col_flt in COLUNAS_FLOAT_VENDAS:
        df_prep[col_flt] = df_prep[col_flt].apply(parse_float_seguro)

    df_prep["cancelado"] = df_prep["cancelado"].apply(parse_cancelado_vias).astype(bool)

    registrar_log(logs, f"Colunas mapeadas: {info_map['mapeadas']}")
    if info_map["nao_mapeadas"]:
        registrar_log(logs, f"Colunas do CSV não mapeadas: {info_map['nao_mapeadas']}")
    if info_map["colunas_faltando_no_csv"]:
        registrar_log(logs, f"Colunas de `vendas` sem correspondência no CSV: {info_map['colunas_faltando_no_csv']}")

    return df_prep[COLUNAS_VENDAS_SUPA].copy(), info_map


def sanitizar_registos_vendas(df_prep: pd.DataFrame) -> list[dict]:
    registos = []
    for row in df_prep.to_dict(orient="records"):
        limpo = {}
        for k, v in row.items():
            if k == "cancelado":
                limpo[k] = bool(v)
            elif k == "desconto":
                limpo[k] = limpar_desconto(v)
            elif v is None or (isinstance(v, float) and pd.isna(v)):
                limpo[k] = None
            elif k in COLUNAS_INT_VENDAS:
                limpo[k] = parse_inteiro_seguro(v)
            elif k in COLUNAS_FLOAT_VENDAS:
                limpo[k] = parse_float_seguro(v)
            else:
                txt = str(v).strip()
                limpo[k] = None if txt == "" or txt.lower() == "nan" else txt
        registos.append(limpo)
    return registos


def atualizar_vendas_supabase_do_sage(sb: Client, url_sage: str, batch_size: int = 500) -> dict:
    logs: list[str] = []
    registrar_log(logs, "Atualização manual do SAGE iniciada pelo utilizador.")

    df_csv_sage, diag = baixar_e_ler_sage_csv(url_sage, logs)
    df_prep, info_map = preparar_df_vendas_supabase(df_csv_sage, logs)
    registos = sanitizar_registos_vendas(df_prep)
    registrar_log(logs, f"Registos sanitizados prontos para inserção: {len(registos)}")

    if not registos:
        registrar_log(logs, "ERRO: Nenhum registo válido encontrado para inserir em `vendas`.")
        raise ValueError("Nenhum registo válido encontrado em SAGE.csv após o mapeamento.")

    deletado = False
    filtros_delete = [
        ("id.not.is.null", lambda q: q.not_.is_("id", "null")),
        ("cancelado.in.[True,False]", lambda q: q.in_("cancelado", [True, False])),
        ("valor.gte.-999999999", lambda q: q.gte("valor", -999999999)),
    ]

    for nome_filtro, fn_filtro in filtros_delete:
        try:
            resp_del = fn_filtro(sb.table("vendas").delete()).execute()
            registrar_log(
                logs,
                f"DELETE executado em `vendas` com filtro `{nome_filtro}` (linhas na resposta: {len(resp_del.data or [])}).",
            )
            deletado = True
            break
        except Exception as err_del:
            registrar_log(logs, f"Falha no DELETE com filtro `{nome_filtro}`: {err_del}")

    if not deletado:
        raise RuntimeError("Não foi possível limpar a tabela `vendas` antes de reenviar os dados.")

    inseridos = 0
    total_lotes = (len(registos) + batch_size - 1) // batch_size

    for idx_lote, i in enumerate(range(0, len(registos), batch_size), start=1):
        lote = registos[i : i + batch_size]
        try:
            resp_ins = sb.table("vendas").insert(lote).execute()
            qtd_ret = len(resp_ins.data or lote)
            inseridos += qtd_ret
            registrar_log(logs, f"Lote {idx_lote}/{total_lotes}: {len(lote)} enviados, {qtd_ret} inseridos.")
        except Exception as err_ins:
            registrar_log(logs, f"ERRO no lote {idx_lote}/{total_lotes}: {err_ins}")
            registrar_log(logs, f"1.º registo do lote com erro: {lote[0] if lote else 'vazio'}")
            registrar_log(logs, traceback.format_exc())
            raise RuntimeError(f"Erro ao inserir lote {idx_lote}/{total_lotes} em `vendas`: {err_ins}")

    registrar_log(logs, f"Atualização concluída: {inseridos} registo(s) gravado(s) em `vendas`.")
    return {
        "avaliados": len(registos),
        "inseridos": inseridos,
        "logs": logs,
        "diag": diag,
        "info_map": info_map,
    }


def preparar_df_clientes_supabase(df_dados: pd.DataFrame) -> pd.DataFrame:
    if df_dados is None or df_dados.empty:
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
        if destino and destino not in rename_dict.values():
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


def obter_numeros_existentes_supabase(sb: Client) -> set[str]:
    linhas = _paginar_query_supabase(sb.table("clientes").select("numero"))
    return {
        limpar_codigo_cliente(linha.get("numero"))
        for linha in linhas
        if limpar_codigo_cliente(linha.get("numero"))
    }


def sincronizar_clientes_csv_para_supabase(sb: Client, df_csv_clientes: pd.DataFrame, batch_size: int = 500) -> dict:
    df_prep = preparar_df_clientes_supabase(df_csv_clientes)
    if df_prep.empty:
        return {"avaliados": 0, "inseridos": 0, "atualizados": 0}

    if "numero" not in df_prep.columns:
        raise ValueError("A coluna mapeada 'numero' não foi encontrada para identificar o cliente.")

    numeros_existentes = obter_numeros_existentes_supabase(sb)
    registos = sanitizar_registos_clientes(df_prep.to_dict(orient="records"))

    if not registos:
        return {"avaliados": 0, "inseridos": 0, "atualizados": 0}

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


def renderizar_linha_cliente(row: pd.Series, df_vendas_filt: pd.DataFrame, chave_base: str) -> None:
    valor_venda = float(row.get("Venda no Periodo", 0.0) or 0.0)
    icone = "🟢" if valor_venda > 0 else "🔴"
    nome_cliente = str(row.get("nome", "")).strip() or "(Sem nome)"
    valor_fmt = formatar_euros(valor_venda)
    num_cli = str(row.get("numero", "")).strip()

    col_info, col_btn = st.columns([4, 1.2])

    with col_info:
        st.markdown(f"**{icone} {nome_cliente}** — `{valor_fmt}`")

    with col_btn:
        chave_detalhe = f"mostrar_detalhe_{chave_base}"
        if chave_detalhe not in st.session_state:
            st.session_state[chave_detalhe] = False

        rotulo_btn = "🔼 Ocultar detalhes" if st.session_state[chave_detalhe] else "🔍 Ver detalhes"
        if st.button(rotulo_btn, key=f"btn_{chave_detalhe}", use_container_width=True):
            st.session_state[chave_detalhe] = not st.session_state[chave_detalhe]
            st.rerun()

    if st.session_state.get(chave_detalhe, False):
        with st.container(border=True):
            c1, c2, c3 = st.columns(3)
            with c1:
                st.write(f"**Nº Cliente:** {num_cli or '—'}")
                st.write(f"**Vendedor:** {row.get('vendedor') or '—'}")
            with c2:
                st.write(f"**Localidade:** {row.get('localidade') or '—'}")
                st.write(f"**Cód. Postal:** {row.get('cod_postal') or '—'}")
            with c3:
                st.write(f"**Telefone:** {row.get('telefone') or '—'}")
                st.write(f"**Telemóvel:** {row.get('telemovel') or '—'}")

            st.write(f"**Morada:** {row.get('morada') or '—'}")

            if not df_vendas_filt.empty and num_cli:
                vendas_cli = df_vendas_filt[df_vendas_filt["numero_cliente"] == num_cli]
                if not vendas_cli.empty:
                    st.caption("Movimentos no período selecionado:")
                    cols_mov = [
                        c for c in ["data", "doc", "numero_doc", "artigo", "nome", "quantidade", "valor"]
                        if c in vendas_cli.columns
                    ]
                    st.dataframe(vendas_cli[cols_mov], use_container_width=True, hide_index=True)


# ==============================================================================
# 1. FILTROS LATERAIS (POPULADOS COM CACHE LEVE)
# ==============================================================================
supabase = init_supabase()

try:
    meta = obter_metadados_filtros(supabase)
except Exception as e_meta:
    st.error(f"Erro ao carregar opções de filtro do Supabase: {e_meta}")
    meta = {
        "vendedores": [],
        "zonas": [],
        "docs": [],
        "min_date": datetime.now() - timedelta(days=90),
        "max_date": datetime.now(),
    }

min_date = meta["min_date"]
max_date = meta["max_date"]
if min_date > max_date:
    min_date, max_date = max_date, min_date

st.sidebar.header("🎚️ Filtros")

vendedores_selecionados = st.sidebar.multiselect(
    "🦸 Vendedor (vazio = todos)",
    options=meta["vendedores"],
    default=[],
)

zonas_selecionadas = st.sidebar.multiselect(
    "🌍 Zona / Localidade (vazio = todas)",
    options=meta["zonas"],
    default=[],
)

prefixo_cp = st.sidebar.text_input(
    "📮 Prefixo Cód. Postal (ex: 4400)",
    value="",
    help="Filtra clientes cujo código postal começa por estes dígitos.",
).strip()

st.sidebar.header("📊 Quantidade de Clientes")
qtd_com_mov = st.sidebar.number_input("Clientes Movimentados", min_value=0, value=3, step=1)

st.sidebar.markdown("---")

default_start = min(max(min_date, max_date - timedelta(days=90)), max_date)
default_end = max_date
intervalo_datas = st.sidebar.date_input(
    "📅 Intervalo de Datas",
    value=(default_start.date(), default_end.date()),
    min_value=min_date.date(),
    max_value=max_date.date(),
)

docs_unicos = meta["docs"]
default_docs = [d for d in docs_unicos if "ft" in d.lower()] or docs_unicos
docs_selecionados = st.sidebar.multiselect(
    "📄 Documento (Vendas Supabase)",
    options=docs_unicos,
    default=default_docs,
)

excluir_cancelados = st.sidebar.checkbox(
    "🚫 Excluir documentos cancelados (`Vias = -1`)",
    value=True,
)


# ==============================================================================
# 2. CONSULTA FILTRADA DIRETO NO SUPABASE, CRUZAMENTO E EMPARELHAMENTO
# ==============================================================================
data_ini_str = None
data_fim_str = None
if isinstance(intervalo_datas, (list, tuple)) and len(intervalo_datas) == 2:
    d_ini, d_fim = intervalo_datas
    if d_ini:
        data_ini_str = d_ini.strftime("%Y-%m-%d")
    if d_fim:
        data_fim_str = d_fim.strftime("%Y-%m-%d")

pares_exibicao: list[tuple[pd.Series, pd.Series | None]] = []
df_vendas_filt = pd.DataFrame()
erro_leitura_vendas = None

try:
    df_clientes_filt = buscar_clientes_filtrados(
        supabase,
        vendedores=tuple(vendedores_selecionados),
        zonas=tuple(zonas_selecionadas),
        prefixo_cp=prefixo_cp,
    )

    df_vendas_filt, erro_leitura_vendas = buscar_vendas_filtradas(
        supabase,
        vendedores=tuple(vendedores_selecionados),
        docs=tuple(docs_selecionados),
        data_ini=data_ini_str,
        data_fim=data_fim_str,
        excluir_cancelados=excluir_cancelados,
    )

    if erro_leitura_vendas:
        st.warning("Não foi possível ler a tabela `vendas` no Supabase agora (veja o log abaixo).")

    if not df_clientes_filt.empty:
        if not df_vendas_filt.empty:
            df_vendas_calc = df_vendas_filt[df_vendas_filt["numero_cliente"] != ""].copy()
            df_agregado = df_vendas_calc.groupby("numero_cliente", as_index=False)["valor"].sum()
            df_agregado.rename(columns={"valor": "Venda no Periodo"}, inplace=True)
        else:
            df_agregado = pd.DataFrame(columns=["numero_cliente", "Venda no Periodo"])

        df_clientes_vendas = pd.merge(
            df_clientes_filt,
            df_agregado,
            left_on="numero",
            right_on="numero_cliente",
            how="left",
        )
        if "numero_cliente" in df_clientes_vendas.columns:
            df_clientes_vendas = df_clientes_vendas.drop(columns=["numero_cliente"])

        df_clientes_vendas["Venda no Periodo"] = df_clientes_vendas["Venda no Periodo"].fillna(0.0)

        df_com_mov = (
            df_clientes_vendas[df_clientes_vendas["Venda no Periodo"] > 0]
            .sort_values(by=["Venda no Periodo", "nome"], ascending=[False, True])
            .head(int(qtd_com_mov))
        )

        df_sem_mov_pool = df_clientes_vendas[df_clientes_vendas["Venda no Periodo"] == 0].copy()
        numeros_sem_mov_usados: set[str] = set()

        for _, row_mov in df_com_mov.iterrows():
            par_sem_mov = encontrar_sem_mov_mais_proximo(
                row_mov=row_mov,
                df_sem_mov_pool=df_sem_mov_pool,
                usados_numeros=numeros_sem_mov_usados,
            )
            pares_exibicao.append((row_mov, par_sem_mov))

except Exception as e_filtros:
    st.error(f"Erro ao aplicar filtros ou cruzamento: {e_filtros}")
    with st.expander("Detalhes técnicos (Filtros / Cruzamento)"):
        st.code(traceback.format_exc())


# ==============================================================================
# 3. EXIBIÇÃO PRINCIPAL (MOVIMENTADO + NÃO MOVIMENTADO PRÓXIMO POR CP)
# ==============================================================================
st.subheader("📁 Clientes Movimentados e Respectivo Cliente Sem Movimentação Próximo")

if not pares_exibicao:
    st.info("Nenhum cliente movimentado encontrado para os filtros selecionados.")
else:
    for idx, (row_mov, row_sem_mov) in enumerate(pares_exibicao):
        num_mov = str(row_mov.get("numero", "")).strip()
        renderizar_linha_cliente(row_mov, df_vendas_filt, chave_base=f"mov_{num_mov}_{idx}")

        if row_sem_mov is not None:
            num_sem = str(row_sem_mov.get("numero", "")).strip()
            renderizar_linha_cliente(row_sem_mov, df_vendas_filt, chave_base=f"sem_{num_sem}_{idx}")
        else:
            st.caption(
                "↳ *Sem cliente não movimentado com os mesmos 4 primeiros dígitos de código postal.*"
            )

        st.divider()

st.markdown("---")

# ==============================================================================
# 4. SINCRONIZAÇÃO DE CLIENTES (CSV -> SUPABASE `clientes`)
# ==============================================================================
st.subheader("☁️ Subir / Sincronizar CSV de Clientes do GitHub para o Supabase (`numero` único)")
try:
    df_csv_github, colunas_cli_em_falta = load_clientes_csv_github(URL_CLIENTES)
    if colunas_cli_em_falta:
        st.warning(
            "Atenção: não foram encontradas as seguintes colunas no CSV de Clientes: "
            + ", ".join(f"`{c}`" for c in colunas_cli_em_falta)
        )

    df_preview_sb = preparar_df_clientes_supabase(df_csv_github)
    st.caption(f"Fonte GitHub (`clientes.csv`): {len(df_preview_sb)} registo(s) único(s) por `numero`.")

    if st.button("🚀 Subir / Atualizar clientes do CSV para o Supabase", type="primary", key="btn_sync_clientes"):
        res_cli = sincronizar_clientes_csv_para_supabase(supabase, df_csv_github)
        st.session_state["resultado_supabase"] = {"ok": True, "dados": res_cli}
        st.cache_data.clear()
        st.rerun()

    if "resultado_supabase" in st.session_state:
        estado_cli = st.session_state["resultado_supabase"]
        if estado_cli["ok"]:
            d_cli = estado_cli["dados"]
            st.success(
                f"Sincronização concluída! {d_cli['inseridos']} novo(s) adicionado(s) e "
                f"{d_cli['atualizados']} existente(s) atualizado(s) (de {d_cli['avaliados']} avaliados)."
            )
        else:
            st.error(f"Erro ao sincronizar `clientes`: {estado_cli['erro']}")
except Exception as err_cli:
    st.error(f"Erro na secção de clientes: {err_cli}")
    with st.expander("Log de erro - Clientes"):
        st.code(traceback.format_exc())

st.markdown("---")

# ==============================================================================
# 5. ATUALIZAÇÃO MANUAL DO SAGE -> SUPABASE `vendas` (SÓ RODA NO CLIQUE)
# ==============================================================================
st.subheader("☁️ Atualizar Dados do SAGE na Tabela `vendas` no Supabase (Apagar e Reenviar)")
st.caption(
    "A importação do `SAGE.csv` só é executada quando clicar no botão abaixo. "
    "`Vias == -1` define `cancelado = True`; qualquer outro valor define `cancelado = False`."
)

clicou_atualizar_sage = st.button(
    "🔄 Atualizar dados do SAGE no Supabase",
    type="secondary",
    key="btn_atualizar_sage_manual",
)

if clicou_atualizar_sage:
    try:
        with st.spinner("A apagar `vendas` e reenviar dados do SAGE..."):
            res_sage = atualizar_vendas_supabase_do_sage(supabase, URL_SAGE)
        st.session_state["resultado_sage_manual"] = {"ok": True, "dados": res_sage}
        st.cache_data.clear()
        st.rerun()
    except Exception as err_sage:
        st.session_state["resultado_sage_manual"] = {
            "ok": False,
            "erro": str(err_sage),
            "trace": traceback.format_exc(),
        }

if "resultado_sage_manual" in st.session_state:
    estado_s = st.session_state["resultado_sage_manual"]
    if estado_s["ok"]:
        d_s = estado_s["dados"]
        st.success(
            f"SAGE atualizado com sucesso! {d_s['inseridos']} linha(s) inserida(s) em `vendas` "
            f"(de {d_s['avaliados']} avaliada(s))."
        )
        with st.expander("📋 Log da última atualização do SAGE"):
            st.code("\n".join(d_s.get("logs", [])), language="text")
    else:
        st.error(f"Erro ao atualizar dados do SAGE: {estado_s['erro']}")
        with st.expander("📋 Detalhes do erro do SAGE", expanded=True):
            st.code(estado_s.get("trace", ""), language="text")

if erro_leitura_vendas:
    with st.expander("📋 Erro de leitura na tabela `vendas`"):
        st.code(erro_leitura_vendas, language="text")

st.markdown("---")
