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
