# cache_utils.py
import streamlit as st
import pandas as pd
from utilidades import get_db_connection
from datetime import datetime

@st.cache_data(ttl=7200)  # Sube el caché de 30 min a 2 horas para velocidad ultra-rápida
def obtener_libros_publicables():
    """
    Filtro Maestro: Obtiene libros visibles, con precio > 0 y con portada marcada en Base de Datos.
    Versión blindada de alto rendimiento que confía en el campo portada_last_updated para evitar
    consultas lentas y costosas de API a los buckets de almacenamiento.
    """
    try:
        conn = get_db_connection()
        
        # 1. Libros visibles y con precio (PAGINADO PARA EVITAR LÍMITE DE 1000)
        all_books = []
        chunk_size = 1000
        for bloque in range(100):
            start = bloque * chunk_size
            end = start + chunk_size - 1
            res = conn.table("libros")\
                .select("*")\
                .eq("visible_catalogo", True)\
                .gt("precio", 0)\
                .order("libro_id")\
                .range(start, end).execute()
            if res.data:
                all_books.extend(res.data)
                if len(res.data) < chunk_size:
                    break
            else:
                break
                
        if not all_books:
            return pd.DataFrame()
            
        df_libros = pd.DataFrame(all_books)

        # 🌟 LÓGICA DE AUTOCORRECCIÓN DE DESCUENTOS EXPIRADOS
        hoy = pd.Timestamp(datetime.now().date())
        
        if 'precio' in df_libros.columns:
            df_libros['precio'] = pd.to_numeric(df_libros['precio'], errors='coerce').fillna(0.0)
        if 'precio_original' in df_libros.columns:
            df_libros['precio_original'] = pd.to_numeric(df_libros['precio_original'], errors='coerce').fillna(df_libros['precio'])
        else:
            df_libros['precio_original'] = df_libros['precio']

        if 'descuento_inicio' in df_libros.columns and 'descuento_fin' in df_libros.columns:
            df_libros['f_ini_dt'] = pd.to_datetime(df_libros['descuento_inicio'], errors='coerce') 
            df_libros['f_fin_dt'] = pd.to_datetime(df_libros['descuento_fin'], errors='coerce')
            
            # Identificar libros cuyo descuento ya no está vigente en la fecha de hoy
            mask_expirado = (
                (df_libros['precio_original'] > df_libros['precio']) & 
                (
                    ((df_libros['f_ini_dt'].notna()) & (df_libros['f_ini_dt'] > hoy)) | 
                    ((df_libros['f_fin_dt'].notna()) & (df_libros['f_fin_dt'] < hoy))
                )
            )
            
            # Restaurar precio en memoria inmediatamente
            if mask_expirado.any():
                df_libros.loc[mask_expirado, 'precio'] = df_libros.loc[mask_expirado, 'precio_original']
                
                # Sincronizar actualización masiva de precios en Supabase de forma transparente
                try:
                    libros_a_restaurar = df_libros.loc[mask_expirado, ['libro_id', 'precio_original']].copy()
                    libros_a_restaurar.rename(columns={'precio_original': 'precio'}, inplace=True)
                    libros_a_restaurar['libro_id'] = libros_a_restaurar['libro_id'].astype(int)
                    libros_a_restaurar['precio'] = libros_a_restaurar['precio'].astype(float)
                    
                    datos_restaurar = libros_a_restaurar.to_dict(orient='records')
                    if datos_restaurar:
                        conn.table("libros").upsert(datos_restaurar, on_conflict='libro_id').execute()
                except Exception as ex_db:
                    print(f"Error al restaurar precios expirados en cache_utils: {ex_db}")

        # 2. 🌟 FILTRADO DE SEGURIDAD EXCLUSIVO: 
        # Confiamos de forma exclusiva en 'portada_last_updated' para saber si tiene portada en B2
        if 'portada_last_updated' in df_libros.columns:
            df_final = df_libros[
                df_libros['portada_last_updated'].notna() & 
                (df_libros['portada_last_updated'].astype(str).str.strip() != "") &
                (df_libros['portada_last_updated'].astype(str).str.lower() != "none") &
                (df_libros['portada_last_updated'].astype(str).str.lower() != "null")
            ].copy()
        else:
            df_final = df_libros.copy()

        # Limpieza de columnas auxiliares de fechas de descuento
        columnas_a_borrar = ['f_ini_dt', 'f_fin_dt']
        df_final.drop(columns=columnas_a_borrar, inplace=True, errors='ignore')
        
        return df_final

    except Exception as e:
        print(f"Error en obtener_libros_publicables: {e}")
        return pd.DataFrame()