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

# Mapeamento das colunas do CSV SAGE para a tabela `vendas` no Supabase
MAPA_COLUNAS_VENDAS_SUPABASE = {
    "Data": "data",
    "Doc.": "doc",
    "Doc": "doc",
    "Documento": "doc",
    "Número": "numero_doc",
    "Numero": "numero_doc",
    "Nº": "numero_doc",
    "N.º": "numero_doc",
    "N.o": "numero_doc",
    "Num. Doc": "numero_doc",
    "Artigo": "artigo",
    "Quant": "quantidade",
    "Quantidade": "quantidade",
    "Valor": "valor",
    "Desconto": "desconto",
    "Descontos": "desconto",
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
    "cod_unico",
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


def limpar_numero_doc(val):
    if val is None or pd.isna(val):
        return None
    s = str(val).replace("=", "").replace('"', "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    if s == "" or s.lower() == "nan":
        return None
    return s


def construir_cod_unico(doc_val, num_doc_val):
    d = "" if doc_val is None or pd.isna(doc_val) else str(doc_val).strip()
    n = "" if num_doc_val is None or pd.isna(num_doc_val) else str(num_doc_val).strip()
    if d.lower() == "nan":
        d = ""
    if n.lower() == "nan":
        n = ""
    combinado = f"{d}_{n}".strip("_")
    return combinado if combinado else None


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
    if not s or s.lower() == "nan":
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


@st.cache_data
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


# Função auxiliar pura (sem @st.cache_data) para ler o CSV do SAGE apenas sob clique do botão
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
        "linhas_brutas": len(df_dados) if df_dados is not None else 0,
        "sem_cod_unico": 0,
        "duplicados_cod_unico_removidos": 0,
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
            if col != "cod_unico":
                info_map["colunas_faltando_no_csv"].append(col)

    df_prep["data"] = df_prep["data"].apply(parse_data_iso)

    for col_txt in ["doc", "familia", "nome", "vendedor"]:
        df_prep[col_txt] = df_prep[col_txt].apply(
            lambda v: None
            if v is None
            or pd.isna(v)
            or str(v).replace("=", "").replace('"', "").strip() == ""
            or str(v).replace("=", "").replace('"', "").strip().lower() == "nan"
            else str(v).replace("=", "").replace('"', "").strip()
        )

    df_prep["numero_doc"] = df_prep["numero_doc"].apply(limpar_numero_doc)
    df_prep["desconto"] = df_prep["desconto"].apply(limpar_desconto)

    for col_int in COLUNAS_INT_VENDAS:
        df_prep[col_int] = df_prep[col_int].apply(parse_inteiro_seguro)

    for col_flt in COLUNAS_FLOAT_VENDAS:
        df_prep[col_flt] = df_prep[col_flt].apply(parse_float_seguro)

    df_prep["cancelado"] = df_prep["cancelado"].apply(parse_cancelado_vias).astype(bool)

    df_prep["cod_unico"] = [
        construir_cod_unico(d, n) for d, n in zip(df_prep["doc"], df_prep["numero_doc"])
    ]

    antes_sem_cod = len(df_prep)
    df_prep = df_prep[df_prep["cod_unico"].notna() & (df_prep["cod_unico"] != "")].copy()
    info_map["sem_cod_unico"] = max(0, antes_sem_cod - len(df_prep))

    antes_dedup = len(df_prep)
    df_prep = df_prep.drop_duplicates(subset=["cod_unico"], keep="last").copy()
    info_map["duplicados_cod_unico_removidos"] = max(0, antes_dedup - len(df_prep))

    registrar_log(logs, f"Colunas mapeadas: {info_map['mapeadas']}")
    registrar_log(
        logs,
        f"Linhas brutas: {info_map['linhas_brutas']} | Sem `cod_unico`: {info_map['sem_cod_unico']} | "
        f"Duplicados removidos: {info_map['duplicados_cod_unico_removidos']} | Válidas únicas: {len(df_prep)}",
    )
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
            elif v is None or (isinstance(v, float) and pd.isna(v)):
                limpo[k] = None
            elif k in COLUNAS_INT_VENDAS:
                limpo[k] = parse_inteiro_seguro(v)
            elif k in COLUNAS_FLOAT_VENDAS:
                limpo[k] = parse_float_seguro(v)
            elif k == "desconto":
                limpo[k] = limpar_desconto(v)
            elif k == "numero_doc":
                limpo[k] = limpar_numero_doc(v)
            else:
                txt = str(v).replace("=", "").replace('"', "").strip()
                limpo[k] = None if txt == "" or txt.lower() == "nan" else txt
        if limpo.get("cod_unico"):
            registos.append(limpo)
    return registos


def atualizar_vendas_supabase_do_sage(sb: Client, url_sage: str, batch_size: int = 500) -> dict:
    logs: list[str] = []
    registrar_log(logs, "Atualização incremental/upsert do SAGE (`cod_unico` como chave) iniciada.")

    df_csv_sage, diag = baixar_e_ler_sage_csv(url_sage, logs)
    df_prep, info_map = preparar_df_vendas_supabase(df_csv_sage, logs)
    registos = sanitizar_registos_vendas(df_prep)
    registrar_log(logs, f"Registos únicos (`cod_unico`) prontos para upsert: {len(registos)}")

    if not registos:
        registrar_log(logs, "ERRO: Nenhum registo válido com `cod_unico` encontrado para enviar em `vendas`.")
        raise ValueError("Nenhum registo válido com `cod_unico` encontrado em SAGE.csv.")

    existentes_cod_unico = set()
    inicio = 0
    page_size = 1000
    while True:
        resp_ex = (
            sb.table("vendas")
            .select("cod_unico")
            .range(inicio, inicio + page_size - 1)
            .execute()
        )
        linhas_ex = resp_ex.data or []
        if not linhas_ex:
            break
        for r_ex in linhas_ex:
            c_ex = r_ex.get("cod_unico")
            if c_ex:
                existentes_cod_unico.add(str(c_ex).strip())
        if len(linhas_ex) < page_size:
            break
        inicio += page_size

    novos_qtd = sum(1 for r in registos if str(r["cod_unico"]).strip() not in existentes_cod_unico)
    atualizados_qtd = len(registos) - novos_qtd

    processados = 0
    total_lotes = (len(registos) + batch_size - 1) // batch_size

    for idx_lote, i in enumerate(range(0, len(registos), batch_size), start=1):
        lote = registos[i : i + batch_size]
        try:
            resp_ups = sb.table("vendas").upsert(lote, on_conflict="cod_unico").execute()
            qtd_ret = len(resp_ups.data or lote)
            processados += qtd_ret
            registrar_log(
                logs,
                f"Lote {idx_lote}/{total_lotes}: {len(lote)} enviados, {qtd_ret} confirmados via upsert (`cod_unico`).",
            )
        except Exception as err_ups:
            registrar_log(logs, f"ERRO no lote {idx_lote}/{total_lotes}: {err_ups}")
            registrar_log(logs, f"1.º registo do lote com erro: {lote[0] if lote else 'vazio'}")
            registrar_log(logs, traceback.format_exc())
            raise RuntimeError(f"Erro no upsert do lote {idx_lote}/{total_lotes} em `vendas`: {err_ups}")

    nao_confirmados_envio = max(0, len(registos) - processados)
    descartadas_antes_envio = info_map["sem_cod_unico"] + info_map["duplicados_cod_unico_removidos"]
    nao_inseridos_total = descartadas_antes_envio + nao_confirmados_envio

    registrar_log(
        logs,
        f"Resumo -> Novos: {novos_qtd} | Atualizados: {atualizados_qtd} | "
        f"Não inseridos: {nao_inseridos_total} (sem `cod_unico`: {info_map['sem_cod_unico']}, "
        f"duplicados removidos: {info_map['duplicados_cod_unico_removidos']}, "
        f"não confirmados no envio: {nao_confirmados_envio}).",
    )

    return {
        "linhas_brutas": info_map["linhas_brutas"],
        "avaliados": len(registos),
        "novos": novos_qtd,
        "atualizados": atualizados_qtd,
        "inseridos": processados,
        "nao_inseridos": nao_inseridos_total,
        "sem_cod_unico": info_map["sem_cod_unico"],
        "duplicados_removidos": info_map["duplicados_cod_unico_removidos"],
        "nao_confirmados_envio": nao_confirmados_envio,
        "logs": logs,
        "diag": diag,
        "info_map": info_map,
    }


def carregar_vendas_supabase(sb: Client, page_size: int = 1000) -> tuple[pd.DataFrame, str | None]:
    todos_registos = []
    inicio = 0

    try:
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
    except Exception as e:
        return pd.DataFrame(columns=COLUNAS_VENDAS_SUPA), f"{e}\n{traceback.format_exc()}"

    if not todos_registos:
        return pd.DataFrame(columns=COLUNAS_VENDAS_SUPA), None

    df_sb = pd.DataFrame(todos_registos)

    if "numero_cliente" in df_sb.columns:
        df_sb["numero_cliente"] = df_sb["numero_cliente"].apply(limpar_codigo_cliente)

    if "valor" in df_sb.columns:
        df_sb["valor"] = pd.to_numeric(df_sb["valor"], errors="coerce").fillna(0.0)

    if "cancelado" in df_sb.columns:
        df_sb["cancelado"] = df_sb["cancelado"].fillna(False).astype(bool)
    else:
        df_sb["cancelado"] = False

    return df_sb, None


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


# ==============================================================================
# 1. CARREGAMENTO APENAS A PARTIR DO SUPABASE (SEM RODAR SAGE AO ABRIR)
# ==============================================================================
supabase = init_supabase()

try:
    df_clientes = carregar_clientes_supabase(supabase)
except Exception as e:
    st.error(f"Erro ao carregar `clientes` do Supabase: {e}")
    df_clientes = pd.DataFrame()

df_vendas, erro_leitura_vendas = carregar_vendas_supabase(supabase)
if erro_leitura_vendas:
    st.warning("Não foi possível ler a tabela `vendas` no Supabase agora (veja o log abaixo).")


# ==============================================================================
# 2. FILTROS E CRUZAMENTO DE DADOS
# ==============================================================================
df_clientes_vendas_final = pd.DataFrame()
df_vendas_exibicao = pd.DataFrame()

try:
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

    if min_date > max_date:
        min_date, max_date = max_date, min_date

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

    default_start = min(max(min_date, max_date - timedelta(days=90)), max_date)
    default_end = max_date
    intervalo_datas = st.sidebar.date_input(
        "📅 Intervalo de Datas",
        value=(default_start.date(), default_end.date()),
        min_value=min_date.date(),
        max_value=max_date.date(),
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

    df_clientes_filt = df_clientes.copy()
    if col_zona_cli and zonas_cli_selecionadas and not df_clientes_filt.empty:
        df_clientes_filt = df_clientes_filt[df_clientes_filt[col_zona_cli].astype(str).isin(zonas_cli_selecionadas)]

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

    colunas_desejadas = [c for c in COLUNAS_VENDAS_SUPA if c in df_vendas_filt.columns]
    df_vendas_exibicao = df_vendas_filt[colunas_desejadas] if colunas_desejadas else df_vendas_filt

except Exception as e_filtros:
    st.error(f"Erro ao aplicar filtros ou cruzamento: {e_filtros}")
    with st.expander("Detalhes técnicos (Filtros / Cruzamento)"):
        st.code(traceback.format_exc())


# ==============================================================================
# 3. EXIBIÇÃO PRINCIPAL (DADOS DO SUPABASE)
# ==============================================================================
st.subheader("📁 Clientes com Venda no Período (Fontes: Tabelas `clientes` e `vendas` no Supabase)")
st.dataframe(df_clientes_vendas_final, use_container_width=True)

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
    if not df_preview_sb.empty:
        st.dataframe(df_preview_sb.head(5), use_container_width=True)

    if st.button("🚀 Subir / Atualizar clientes do CSV para o Supabase", type="primary", key="btn_sync_clientes"):
        res_cli = sincronizar_clientes_csv_para_supabase(supabase, df_csv_github)
        st.session_state["resultado_supabase"] = {"ok": True, "dados": res_cli}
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
st.subheader("☁️ Atualizar Dados do SAGE na Tabela `vendas` no Supabase (`cod_unico` único)")
st.caption(
    "A importação do `SAGE.csv` só é executada ao clicar no botão. "
    "`cod_unico` concatena `doc` + `numero_doc`, remove `=` e `\"` em `desconto`, "
    "`Vias == -1` define `cancelado = True`, e novos/existentes são atualizados sem duplicar."
)

clicou_atualizar_sage = st.button(
    "🔄 Atualizar dados do SAGE no Supabase",
    type="secondary",
    key="btn_atualizar_sage_manual",
)

if clicou_atualizar_sage:
    try:
        with st.spinner("A sincronizar dados do SAGE por `cod_unico`..."):
            res_sage = atualizar_vendas_supabase_do_sage(supabase, URL_SAGE)
        st.session_state["resultado_sage_manual"] = {"ok": True, "dados": res_sage}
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
            f"SAGE processado! {d_s['novos']} novo(s), {d_s['atualizados']} atualizado(s) "
            f"e {d_s['nao_inseridos']} não inserido(s) "
            f"(de {d_s['linhas_brutas']} linha(s) lida(s) / {d_s['avaliados']} chave(s) única(s))."
        )
        st.caption(
            f"Detalhe de não inseridos: {d_s['sem_cod_unico']} sem `cod_unico`, "
            f"{d_s['duplicados_removidos']} duplicado(s) removido(s) no lote e "
            f"{d_s['nao_confirmados_envio']} não confirmado(s) no retorno do Supabase."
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

# ==============================================================================
# 6. TABELA VENDAS FINAL (DO SUPABASE)
# ==============================================================================
st.subheader("📁 Vendas (Fonte: Tabela `vendas` no Supabase - Filtrado)")
st.dataframe(df_vendas_exibicao, use_container_width=True)
