import streamlit as st
import pandas as pd
from utilidades import get_db_connection, limpiar_texto_para_busqueda, log_error
import time
from datetime import datetime, timedelta

def obtener_unicos(df, columna):
    """Devuelve una lista ordenada de valores únicos de una columna del DataFrame."""
    return sorted(df[columna].dropna().astype(str).unique())

@st.cache_data(ttl=300)
def cargar_datos_completos():
    """
    Carga todos los datos de la tabla 'libros' desde Supabase en bloques de 1.000,
    ordenados por la clave primaria 'libro_id', y calcula dinámicamente si los 
    libros tienen un descuento activo de forma segura, autocorrigiendo expirados.
    """
    conn = get_db_connection()
    
    try:
        # 1. 🚀 Bucle acotado de paginación para traer todo el catálogo sin riesgo de truncado (Bypass 1000 registros)
        all_data = []
        chunk_size = 1000
        for bloque in range(100): 
            start = bloque * chunk_size
            end = start + chunk_size - 1
            response = conn.table("libros").select("*").order("libro_id").range(start, end).execute()
            if response.data:
                all_data.extend(response.data)
                if len(response.data) < chunk_size:
                    break
            else:
                break
        
        if not all_data:
            return pd.DataFrame()
            
        # Creamos el DataFrame definitivo con el 100% de los libros descargados
        df = pd.DataFrame(all_data)
    
        # Procesamos directamente el DataFrame unificado
        columnas_texto = ['titulo', 'autor', 'editorial', 'genero', 'encuadernacion', 'isbn']
        for col in columnas_texto:
            if col in df.columns:
                df[col] = df[col].fillna("").astype(str).str.strip()
                
        if 'precio' in df.columns:
            df['precio'] = pd.to_numeric(df['precio'], errors='coerce').fillna(0.0)
        
        if 'precio_original' in df.columns:
            df['precio_original'] = pd.to_numeric(df['precio_original'], errors='coerce')
            df['precio_original'] = df['precio_original'].fillna(df['precio'])
        else:
            df['precio_original'] = df['precio']

        if 'stock' in df.columns:
            df['stock'] = pd.to_numeric(df['stock'], errors='coerce').fillna(0).astype(int)
        if 'costo' in df.columns:
            df['costo'] = pd.to_numeric(df['costo'], errors='coerce').fillna(0.0)
        if 'apto_cajita' in df.columns:
            df['apto_cajita'] = df['apto_cajita'].fillna(True).astype(bool)
        if 'destacado' in df.columns:
            df['destacado'] = df['destacado'].fillna(False).astype(bool)
        else:
            df['destacado'] = False
            
        if 'visible_catalogo' in df.columns:
            df['visible_catalogo'] = df['visible_catalogo'].fillna(True).astype(bool)
        else:
            df['visible_catalogo'] = True
            
        # LÓGICA DE DESCUENTOS SEGURA Y POR FECHA
        hoy = pd.Timestamp(datetime.now().date())
        df['Dcto %'] = 0.0
        
        # Validamos si existen las columnas de fecha en Supabase y comparamos con el día de hoy
        if 'descuento_inicio' in df.columns and 'descuento_fin' in df.columns:
            df['f_ini_dt'] = pd.to_datetime(df['descuento_inicio'], errors='coerce') 
            df['f_fin_dt'] = pd.to_datetime(df['descuento_fin'], errors='coerce')
            
            # 🔴 AUTOCORRECCIÓN PROACTIVA EN CALIENTE
            mask_expirado = (
                (df['precio_original'] > df['precio']) & 
                (
                    ((df['f_ini_dt'].notna()) & (df['f_ini_dt'] > hoy)) | 
                    ((df['f_fin_dt'].notna()) & (df['f_fin_dt'] < hoy))
                )
            )
            
            # Restauramos en memoria para visualización inmediata correcta
            if mask_expirado.any():
                df.loc[mask_expirado, 'precio'] = df.loc[mask_expirado, 'precio_original']
                
                                # Sincronizamos en segundo plano a Supabase en sub-lotes pequeños
                try:
                    libros_a_restaurar = df.loc[mask_expirado, ['libro_id', 'precio_original']].copy()
                    libros_a_restaurar.rename(columns={'precio_original': 'precio'}, inplace=True)
                    libros_a_restaurar['libro_id'] = libros_a_restaurar['libro_id'].astype(int)
                    libros_a_restaurar['precio'] = libros_a_restaurar['precio'].astype(float)
                    
                    datos_restaurar = libros_a_restaurar.to_dict(orient='records')
                    if datos_restaurar:
                        # 🚀 Restauración en sub-lotes ultra-seguros para evitar Error 520 al recargar
                        lote_restaurar = 50
                        for i in range(0, len(datos_restaurar), lote_restaurar):
                            sub_lote_rest = datos_restaurar[i:i + lote_restaurar]
                            conn.table("libros").upsert(sub_lote_rest, on_conflict='libro_id').execute()
                            time.sleep(0.05)
                except Exception as ex_db:
                    log_error(
                        vista="vista_inventario",
                        funcion="cargar_datos_completos (restaurar_expirados)",
                        error=f"Error al sincronizar restauración de precios en Supabase: {ex_db}",
                        email_usuario=st.session_state.get('email_usuario', 'Sistema')
                    )
            
            # Volvemos a calcular la máscara de descuentos activos reales
            mask_dcto = (
                (df['precio_original'] > df['precio']) & 
                (df['precio_original'] > 0) & 
                ((df['f_ini_dt'].isna()) | (df['f_ini_dt'] <= hoy)) & 
                ((df['f_fin_dt'].isna()) | (df['f_fin_dt'] >= hoy))
            )
        else:
            mask_dcto = (df['precio_original'] > df['precio']) & (df['precio_original'] > 0)
        
        calculo_dcto = (((df.loc[mask_dcto, 'precio_original'] - df.loc[mask_dcto, 'precio']) / df.loc[mask_dcto, 'precio_original']) * 100)
        df.loc[mask_dcto, 'Dcto %'] = calculo_dcto
        df['Dcto %'] = df['Dcto %'].fillna(0.0).round(0).astype(int)
        
        df['Oferta'] = df['Dcto %'].apply(lambda x: f"🔥 {x}% OFF" if x > 0 else "Estándar")
        
        return df
        
    except Exception as e:
        log_error("vista_inventario", "cargar_datos_completos", e, st.session_state.get('email_usuario', 'Desconocido'))
        return pd.DataFrame()

def actualizar_destacados_batch(df_con_cambios):
    """Actualiza el estado 'destacado' de los libros en la base de datos."""
    conn = get_db_connection()
    updates_count = 0
    datos_para_actualizar = df_con_cambios[['libro_id', 'destacado']].to_dict(orient='records')
    
    if not datos_para_actualizar:
        return 0

    try:
        conn.table("libros").upsert(datos_para_actualizar, on_conflict='libro_id').execute()
        updates_count = len(datos_para_actualizar)
        cargar_datos_completos.clear()
    except Exception as e:
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        log_error(
            vista="vista_inventario",
            funcion="actualizar_destacados_batch",
            error=f"Error masivo al actualizar destacados. Detalle: {e}",
            email_usuario=email_usuario
        )
        st.error(f"Ocurrió un error al guardar: {e}")
        return 0
        
    return updates_count

def crear_nuevo_libro(titulo, autor, editorial, genero, encuadernacion, stock, precio, costo, apto_cajita=True, destacado=False, visible_catalogo=True, isbn=None):
    conn = get_db_connection()
    titulo_limpio = limpiar_texto_para_busqueda(titulo)
    autor_limpio = limpiar_texto_para_busqueda(autor)
    isbn_saneado = isbn.strip() if isbn else None

    try:
        match_libro = None
        # 📌 Prioridad 1: Buscar por ISBN en la base de datos
        if isbn_saneado:
            res_isbn = conn.table("libros").select("libro_id").eq("isbn", isbn_saneado).execute()
            if res_isbn.data:
                match_libro = res_isbn.data[0]

        # 📌 Prioridad 2: Buscar por Título y Autor (Si no hay ISBN o no coincide)
        if not match_libro:
            res_text = conn.table("libros").select("libro_id").eq("titulo", titulo_limpio).eq("autor", autor_limpio).execute()
            if res_text.data:
                match_libro = res_text.data[0]

        if match_libro:
            return False, f"El libro ya existe en tu catálogo general (ID: {match_libro['libro_id']})."

    except Exception as e:
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        log_error(
            vista="vista_inventario",
            funcion="crear_nuevo_libro (verificación duplicado)",
            error=f"Fallo al verificar duplicado para '{titulo_limpio}'. Detalle: {e}",
            email_usuario=email_usuario
        )
        return False, f"Error al verificar duplicados: {str(e)}"

    datos = {
        "titulo": titulo_limpio, "autor": autor_limpio,
        "editorial": limpiar_texto_para_busqueda(editorial), "genero": limpiar_texto_para_busqueda(genero),
        "encuadernacion": limpiar_texto_para_busqueda(encuadernacion), "stock": stock,
        "precio": precio, "precio_original": precio, "costo": costo,
        "apto_cajita": apto_cajita,
        "destacado": destacado,
        "visible_catalogo": visible_catalogo,
        "isbn": isbn.strip() if isbn else None  # <--- Almacenamos el ISBN en Supabase
    }
    try:
        conn.table("libros").insert(datos).execute()
        cargar_datos_completos.clear()
        return True, ""
    except Exception as e:
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        log_error(
            vista="vista_inventario",
            funcion="crear_nuevo_libro (inserción)",
            error=f"Fallo al insertar el libro '{titulo_limpio}'. Detalle: {e}",
            email_usuario=email_usuario
        )
        return False, f"Error al insertar en la base de datos: {str(e)}"

def actualizar_un_libro(libro_id, datos):
    conn = get_db_connection()
    
    # 🔒 VALIDACIÓN DE INTEGRIDAD: El ISBN debe ser único en todo el catálogo
    isbn_val = datos.get('isbn')
    if isbn_val:
        isbn_saneado = isbn_val.strip()
        try:
            # Buscamos si hay OTRO libro con ese mismo ISBN (excluyendo el que estamos editando)
            res_isbn = conn.table("libros").select("libro_id, titulo").eq("isbn", isbn_saneado).neq("libro_id", libro_id).execute()
            if res_isbn.data:
                otro_libro = res_isbn.data[0]
                return False, f"El ISBN '{isbn_saneado}' ya está asignado a otro libro en tu inventario: '{otro_libro['titulo']}' (ID: {otro_libro['libro_id']})."
        except Exception as e:
            return False, f"Fallo al validar la unicidad del ISBN: {e}"

    try:
        conn.table("libros").update(datos).eq("libro_id", libro_id).execute()
        cargar_datos_completos.clear()
        return True, ""
    except Exception as e:
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        error_detalle = f"Fallo al actualizar el libro ID {libro_id}. Datos intentados: {str(datos)}. Detalle: {e}"
        log_error(
            vista="vista_inventario",
            funcion="actualizar_un_libro",
            error=error_detalle,
            email_usuario=email_usuario
        )
        return False, str(e)

def actualizar_libros_batch(df_original, df_editado):
    if df_original.empty or df_editado.empty: return 0
    if 'libro_id' not in df_original.columns or 'libro_id' not in df_editado.columns:
        return 0
        
    df_original_comp = df_original.set_index('libro_id')
    df_editado_comp = df_editado.set_index('libro_id')
    
    cols_comunes = df_original_comp.columns.intersection(df_editado_comp.columns)
    diff_mask = df_original_comp[cols_comunes].ne(df_editado_comp[cols_comunes]).any(axis=1)
    filas_cambiadas = df_editado_comp[diff_mask]
    
    if filas_cambiadas.empty: return 0
    
    conn = get_db_connection()
    updates_count = 0
    
    for libro_id, row in filas_cambiadas.iterrows():
        try:
            datos = {}
            if 'autor' in row: datos['autor'] = limpiar_texto_para_busqueda(str(row['autor']))
            if 'editorial' in row: datos['editorial'] = limpiar_texto_para_busqueda(str(row['editorial']))
            if 'genero' in row: datos['genero'] = limpiar_texto_para_busqueda(str(row['genero']))
            if 'encuadernacion' in row: datos['encuadernacion'] = limpiar_texto_para_busqueda(str(row['encuadernacion']))
            
            # 🔒 VALIDACIÓN DE INTEGRIDAD EN LOTE: Unicidad del ISBN
            if 'isbn' in row: 
                isbn_val = str(row['isbn']).strip() if pd.notna(row['isbn']) and str(row['isbn']).strip() != "" else None
                if isbn_val:
                    # Buscamos si hay OTRO libro con ese mismo ISBN (ID diferente) en Supabase
                    res_isbn = conn.table("libros").select("libro_id, titulo").eq("isbn", isbn_val).neq("libro_id", libro_id).execute()
                    if res_isbn.data:
                        otro_libro = res_isbn.data[0]
                        st.error(f"❌ Error en Fila ID {libro_id}: El ISBN '{isbn_val}' ya está registrado en '{otro_libro['titulo']}' (ID: {otro_libro['libro_id']}).")
                        # Lanzamos excepción para detener el bucle y abortar la subida
                        raise Exception(f"ISBN duplicado '{isbn_val}' detectado en '{otro_libro['titulo']}' (ID: {otro_libro['libro_id']}).")
                datos['isbn'] = isbn_val
                
            if 'stock' in row: datos['stock'] = int(row['stock'])
            if 'costo' in row: datos['costo'] = float(row.get('costo', 0))
            if 'titulo' in row: datos['titulo'] = limpiar_texto_para_busqueda(str(row['titulo']))
            if 'apto_cajita' in row: datos['apto_cajita'] = bool(row['apto_cajita'])
            if 'destacado' in row: datos['destacado'] = bool(row['destacado'])
            if 'visible_catalogo' in row: datos['visible_catalogo'] = bool(row['visible_catalogo'])
            
            if 'precio_original' in row and pd.notna(row['precio_original']):
                nuevo_precio_orig = float(row['precio_original'])
                datos['precio_original'] = nuevo_precio_orig
                porcentaje_dcto_actual = float(df_original_comp.loc[libro_id].get('Dcto %', 0))
                
                if porcentaje_dcto_actual > 0:
                    factor = 1.0 - (porcentaje_dcto_actual / 100.0)
                    datos['precio'] = round(nuevo_precio_orig * factor, 0)
                else:
                    datos['precio'] = nuevo_precio_orig
            
            if 'precio' in row and pd.notna(row['precio']):
                if 'precio' not in datos or datos['precio'] != float(row['precio']):
                    datos['precio'] = float(row['precio'])
                
            if datos:
                conn.table("libros").update(datos).eq("libro_id", libro_id).execute()
                updates_count += 1
                
        except Exception as e:
            email_usuario = st.session_state.get('email_usuario', 'Desconocido')
            log_error(
                vista="vista_inventario",
                funcion="actualizar_libros_batch",
                error=f"Error actualizando libro {libro_id}. Detalle: {e}",
                email_usuario=email_usuario
            )
            # st.error(f"Error actualizando libro {libro_id}: {e}") # Se silencia el log de consola del user para evitar sobrecarga si aborta
            raise e # Elevamos el error para detener el guardado masivo
            
    if updates_count > 0:
        cargar_datos_completos.clear()
        
    return updates_count

def eliminar_libro(libro_id):
    conn = get_db_connection()
    try:
        conn.table("libros").delete().eq("libro_id", libro_id).execute()
        cargar_datos_completos.clear()
        return True, ""
    except Exception as e:
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        error_detalle = f"Fallo al intentar ELIMINAR el libro ID {libro_id}. Detalle: {e}"
        log_error(
            vista="vista_inventario",
            funcion="eliminar_libro",
            error=error_detalle,
            email_usuario=email_usuario
        )
        return False, str(e)

def aplicar_descuento_masivo(lista_ids, porcentaje, fecha_inicio=None, fecha_fin=None, sin_vigencia=False):
    if not lista_ids: 
        return False, "No hay libros seleccionados para aplicar descuento."
    
    conn = get_db_connection()
    factor = 1.0 - (porcentaje / 100.0)
    
    # Formateamos las fechas de antemano o las dejamos nulas si no pierden vigencia
    f_ini_str = None if sin_vigencia else (fecha_inicio.strftime("%Y-%m-%d") if fecha_inicio else None)
    f_fin_str = None if sin_vigencia else (fecha_fin.strftime("%Y-%m-%d") if fecha_fin else None)
    
    try:
        status_text = st.empty()
        progress_bar = st.progress(0.0)
        
        # 1️⃣ DESCARGA SEGURA EN SUB-LOTES (Evita URL larga y Error 520 de Cloudflare)
        status_text.caption("🔍 Analizando catálogo en bloques seguros...")
        libros_data = []
        lote_select = 200
        
        for idx in range(0, len(lista_ids), lote_select):
            sub_ids = lista_ids[idx:idx + lote_select]
            response = conn.table("libros").select("libro_id, precio, precio_original, descuento_inicio, descuento_fin").in_("libro_id", sub_ids).execute()
            if response.data:
                libros_data.extend(response.data)
        
        if not libros_data:
            status_text.empty()
            progress_bar.empty()
            return False, "No se encontraron los registros en la base de datos."

        # 2️⃣ FILTRADO Y CONSTRUCCIÓN DE PAYLOADS CON FILTRADO DE PRECIOS NULOS O CERO
        registros_a_actualizar = []
        for row in libros_data:
            
            raw_original = row.get("precio_original")
            raw_precio = row.get("precio")
            
            # Determinamos el valor numérico base de forma 100% segura
            if raw_original is not None and str(raw_original).strip() != "" and float(raw_original) > 0:
                precio_base = float(raw_original)
            elif raw_precio is not None and str(raw_precio).strip() != "" and float(raw_precio) > 0:
                precio_base = float(raw_precio)
            else:
                precio_base = 0.0
            
            # 🎯 FILTRADO PREVENTIVO: Si el libro no tiene precio o es $0, se descarta del descuento de antemano
            if precio_base <= 0.0:
                continue
            
            # Calculamos el nuevo precio con descuento
            nuevo_precio = round(precio_base * factor, 0)
            
            # Determinamos el precio actual registrado en base de datos para comparar
            if raw_precio is not None and str(raw_precio).strip() != "":
                precio_actual_db = float(raw_precio)
            else:
                precio_actual_db = 0.0
            
            # Comparamos si ya tiene los valores idénticos para no sobreescribir de forma redundante
            ya_actualizado = (
                precio_actual_db == nuevo_precio and
                row.get("descuento_inicio") == f_ini_str and
                row.get("descuento_fin") == f_fin_str
            )
            
            if ya_actualizado:
                continue
            
            datos_libro = {
                "libro_id": int(row["libro_id"]),
                "precio_original": precio_base,
                "precio": nuevo_precio,
                "descuento_inicio": f_ini_str,
                "descuento_fin": f_fin_str
            }
                
            registros_a_actualizar.append(datos_libro)
            
        # 3️⃣ ESCRITURA EN SUB-LOTES (Con Barra de Progreso Activa)
        if registros_a_actualizar:
            total_items = len(registros_a_actualizar)
            lote_size = 25
            
            for i in range(0, total_items, lote_size):
                sub_lote = registros_a_actualizar[i:i + lote_size]
                conn.table("libros").upsert(sub_lote, on_conflict="libro_id").execute()
                
                # Actualización de la barra de progreso en tiempo real
                porcentaje_avance = min(1.0, (i + len(sub_lote)) / total_items)
                progress_bar.progress(porcentaje_avance)
                status_text.caption(f"🚀 Aplicando descuento: {min(total_items, i + len(sub_lote))} de {total_items} libros...")
                time.sleep(0.05)
                
        # Limpieza de elementos visuales
        status_text.empty()
        progress_bar.empty()
            
        cargar_datos_completos.clear()
        
        libros_modificados_cant = len(registros_a_actualizar)
        if libros_modificados_cant > 0:
            mensaje_exito = f"Se actualizó el precio de {libros_modificados_cant} libros con un {porcentaje}% de descuento exitosamente (se omitieron los libros sin precio)."
        else:
            mensaje_exito = "Todos los libros seleccionados ya contaban con este descuento aplicado o no contaban con un precio válido."
            
        return True, mensaje_exito
        
    except Exception as e:
        # Limpieza visual en caso de error
        if 'status_text' in locals(): status_text.empty()
        if 'progress_bar' in locals(): progress_bar.empty()
        
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        error_detalle = f"Fallo en descuento masivo del {porcentaje}%. Detalle: {e}"
        log_error(
            vista="vista_inventario",
            funcion="aplicar_descuento_masivo",
            error=error_detalle,
            email_usuario=email_usuario
        )
        return False, str(e)


def actualizar_visibilidad_batch(df_con_cambios):
    conn = get_db_connection()
    datos_para_actualizar = df_con_cambios[['libro_id', 'visible_catalogo']].to_dict(orient='records')
    if not datos_para_actualizar: return 0
    try:
        conn.table("libros").upsert(datos_para_actualizar, on_conflict='libro_id').execute()
        cargar_datos_completos.clear()
        return len(datos_para_actualizar)
    except Exception as e:
        log_error("vista_inventario", "actualizar_visibilidad_batch", f"Error: {e}", st.session_state.get('email_usuario', 'Desconocido'))
        st.error(f"Error al guardar visibilidad: {e}")
        return 0

def mostrar_inventario():
    if 'inventario_limit_view' not in st.session_state:
        st.session_state.inventario_limit_view = 100

    col_inv1, col_inv2 = st.columns([3, 1])
    with col_inv1:
        st.title("📦 Gestión de Inventario")
    with col_inv2:
        if st.button("🔄 Refrescar Datos", type="secondary", use_container_width=True):
            st.cache_data.clear()
            st.toast("✅ ¡Datos actualizados! La aplicación ha sido refrescada.", icon="🔄")
            time.sleep(1) 
            st.rerun()
            
    df_inventario = cargar_datos_completos()
    
    with st.expander("🔍 Buscador y Filtros", expanded=False):
        busqueda_titulo = st.text_input("Buscar por Título:", placeholder="Ej: El Señor de los Anillos")
        
        col_f1, col_f2 = st.columns(2)
        autores_seleccionados = col_f1.multiselect("Autor(es):", obtener_unicos(df_inventario, 'autor'))
        editoriales_seleccionadas = col_f2.multiselect("Editorial(es):", obtener_unicos(df_inventario, 'editorial'))
        
        col_f3, col_f4 = st.columns(2)
        generos_seleccionados = col_f3.multiselect("Género(s):", obtener_unicos(df_inventario, 'genero'))
        encuadernaciones_seleccionadas = col_f4.multiselect("Encuadernación:", obtener_unicos(df_inventario, 'encuadernacion'))

        st.markdown("---")
        st.markdown("**Filtros Numéricos**")
        col_f5, col_f6 = st.columns(2)
        
        min_p = float(df_inventario['precio'].min()) if not df_inventario.empty else 0.0
        max_p = float(df_inventario['precio'].max()) if not df_inventario.empty else 1.0
        if min_p >= max_p: 
            max_p = min_p + 1.0
        rango_precio = col_f5.slider("Rango de Precio ($):", min_value=min_p, max_value=max_p, value=(min_p, max_p))

        min_s_db = int(df_inventario['stock'].min()) if not df_inventario.empty else 0
        min_s_slider = max(0, min_s_db)
        
        max_s = int(df_inventario['stock'].max()) if not df_inventario.empty else 1
        if min_s_slider >= max_s: 
            max_s = min_s_slider + 1
        rango_stock = col_f6.slider("Rango de Stock:", min_value=min_s_slider, max_value=max_s, value=(min_s_slider, max_s))

        st.markdown("---")
        col_chk1, col_chk2 = st.columns(2)
        solo_descuentos = col_chk1.checkbox("🏷️ Mostrar solo libros con descuento activo", value=False)
        solo_con_stock = col_chk2.checkbox("📦 Mostrar solo libros con stock (> 0)", value=False)
        solo_aptos_cajita = st.checkbox("🎁 Mostrar solo libros aptos para cajitas", value=False)

    df_filtrado = df_inventario.copy()

    if busqueda_titulo: 
        busqueda_limpia = limpiar_texto_para_busqueda(busqueda_titulo)
        df_filtrado = df_filtrado[
            df_filtrado['titulo'].apply(limpiar_texto_para_busqueda).str.contains(busqueda_limpia, case=False, na=False)
        ]

    if autores_seleccionados: 
        df_filtrado = df_filtrado[df_filtrado['autor'].isin(autores_seleccionados)]
    if editoriales_seleccionadas: 
        df_filtrado = df_filtrado[df_filtrado['editorial'].isin(editoriales_seleccionadas)]
    if generos_seleccionados: 
        df_filtrado = df_filtrado[df_filtrado['genero'].isin(generos_seleccionados)]
    if encuadernaciones_seleccionadas: 
        df_filtrado = df_filtrado[df_filtrado['encuadernacion'].isin(encuadernaciones_seleccionadas)]
    
    if not df_filtrado.empty:
        df_filtrado = df_filtrado[df_filtrado['precio'].between(rango_precio[0], rango_precio[1])]
        df_filtrado = df_filtrado[df_filtrado['stock'].between(rango_stock[0], rango_stock[1])]
        
    if solo_descuentos and not df_filtrado.empty:
        df_filtrado = df_filtrado[df_filtrado['Dcto %'] > 0]
    if solo_con_stock and not df_filtrado.empty:
        df_filtrado = df_filtrado[df_filtrado['stock'] > 0]
        
    if solo_aptos_cajita and not df_filtrado.empty:
        if 'apto_cajita' in df_filtrado.columns:
            df_filtrado = df_filtrado[df_filtrado['apto_cajita'] == True]

    st.markdown("### 📊 Métricas del Stock")
    
    with st.expander("📲 Cálculo de métricas", expanded=False):
        st.info("""
        ℹ️ **¿Cómo se calculan los indicadores de este panel?**
        * **Libros Distintos:** Cantidad de títulos únicos registrados bajo la selección y filtros activos actuales.
        * **Unidades en Stock:** Suma total de ejemplares físicos disponibles en el inventario para todos los libros listados.
        * **Valor de Venta Estimado:** Representa el ingreso total potencial de los ejemplares físicos si se liquidaran hoy al público, calculado bajo la fórmula:
        $$\\text{Valor de Venta Estimado} = \\sum (\\text{Stock de cada libro} \\times \\text{Precio de venta actual})$$
        """)
    
    m1, m2, m3 = st.columns(3)
    total_titulos_filtrados = len(df_filtrado)
    total_stock_filtrado = df_filtrado['stock'].sum() if 'stock' in df_filtrado.columns else 0
    valor_inventario_filtrado = (df_filtrado['stock'] * df_filtrado['precio']).sum() if ('stock' in df_filtrado.columns and 'precio' in df_filtrado.columns) else 0
    
    m1.metric("Libros Distintos", f"{total_titulos_filtrados:,}")
    m2.metric("Unidades en Stock", f"{total_stock_filtrado:,} uds.")
    m3.metric("Valor del Inventario (P. Venta)", f"${valor_inventario_filtrado:,.0f}")
    st.markdown("---")
    
    tab_catalogo, tab_editar, tab_crear, tab_desc, tab_eliminar = st.tabs([
        "📋 Catálogo", "✏️ Editar", "➕ Crear", "📉 Descuentos", "🗑️ Eliminar"
    ])

    with tab_catalogo:
        st.markdown(f"### 📋 Catálogo ({len(df_filtrado)} libros)")
        st.caption("💡 Tip: Toca el título de cualquier columna para ordenar los datos ↕️")
        
        columnas_fijas = ['libro_id', 'titulo', 'stock']
        columnas_opcionales_disponibles = [col for col in df_inventario.columns if col not in columnas_fijas + ['created_at', 'Dcto %']]
        
        columnas_por_defecto = ['autor', 'precio_original', 'costo', 'isbn']
        favoritos_disponibles = [c for c in columnas_por_defecto if c in columnas_opcionales_disponibles]
        
        columnas_extra_seleccionadas = st.multiselect(
            "Añadir/Quitar columnas de la tabla:", 
            options=columnas_opcionales_disponibles, 
            default=favoritos_disponibles
        )
        
        columnas_a_mostrar = columnas_fijas + columnas_extra_seleccionadas
        
        def estilizar_catalogo(data):
            estilos = pd.DataFrame('', index=data.index, columns=data.columns)
            con_stock = df_filtrado.loc[data.index, 'stock'] > 0
            for col in data.columns:
                estilos.loc[con_stock, col] = 'background-color: #d7edd2; color: #75956f; font-weight: bold'
            return estilos
            
        df_mostrar_tabla = df_filtrado[columnas_a_mostrar]
        limite_actual = st.session_state.inventario_limit_view
        total_libros_filtrados = len(df_mostrar_tabla)
        df_paginado = df_mostrar_tabla.head(limite_actual)
        
        if 'Oferta' in df_paginado.columns:
            df_estilizado = df_paginado.style.apply(estilizar_catalogo, axis=None)
        else:
            df_estilizado = df_paginado

        config_cols_catalogo = {
            "precio": st.column_config.NumberColumn("Precio", format="$%.0f"),
            "precio_original": st.column_config.NumberColumn("Precio Original", format="$%.0f"),
            "costo": st.column_config.NumberColumn("Costo", format="$%.0f")
        }
        
        st.caption(f"Mostrando los **{len(df_paginado)}** libros más recientes de un total de **{total_libros_filtrados}** encontrados.")
        st.dataframe(df_estilizado, hide_index=True, use_container_width=True, column_config=config_cols_catalogo)

        if total_libros_filtrados > limite_actual:
            col_pag1, col_pag2, col_pag3 = st.columns([1, 2, 1])
            with col_pag2:
                if st.button(f"🔄 Cargar más libros (+100) — Quedan {total_libros_filtrados - limite_actual} por ver", use_container_width=True, key="btn_load_more_inv"):
                    st.session_state.inventario_limit_view += 100
                    st.rerun()
        else:
            st.session_state.inventario_limit_view = 100

    with tab_editar:
        st.markdown("#### ✏️ Modificar Libro")
        modo_edicion = st.radio("Elige la vista de edición:", ["📱 Vista Móvil (Formulario)", "💻 Vista PC (Tabla Editable)"], horizontal=True)
        st.write("")
        
        if modo_edicion == "📱 Vista Móvil (Formulario)":
            dict_libros = dict(zip(df_filtrado['libro_id'], df_filtrado['titulo']))
            
            # UX: Configuración con index=None y placeholder nativo para evitar buscadores pegados
            libro_id_a_editar = st.selectbox(
                "Busca y selecciona un libro para editar:", 
                options=list(dict_libros.keys()),
                format_func=lambda x: dict_libros[x],
                index=None,
                placeholder="Busca y selecciona un libro de la lista...",
                key="sel_editar_id"
            )
            
            if libro_id_a_editar:
                filas_encontradas = df_filtrado[df_filtrado['libro_id'] == libro_id_a_editar]
                
                if filas_encontradas.empty:
                    st.warning("⚠️ El libro seleccionado ya no está disponible en los filtros actuales.")
                else:
                    libro = filas_encontradas.iloc[0]
                    with st.container(border=True):
                        nuevo_titulo = st.text_input("Título:", value=libro['titulo'])
                        
                        opciones_autor = ["➕ Escribir nuevo..."] + obtener_unicos(df_inventario, 'autor')
                        opciones_editorial = ["➕ Escribir nueva..."] + obtener_unicos(df_inventario, 'editorial')
                        opciones_genero = ["➕ Escribir nuevo..."] + obtener_unicos(df_inventario, 'genero')
                        opciones_enc = ["➕ Escribir nueva..."] + obtener_unicos(df_inventario, 'encuadernacion')
                        
                        col1, col2 = st.columns(2)
                        
                        idx_autor = opciones_autor.index(libro['autor']) if libro['autor'] in opciones_autor else 0
                        sel_autor = col1.selectbox("Autor:", opciones_autor, index=idx_autor)
                        if sel_autor == "➕ Escribir nuevo...":
                            nuevo_autor = col1.text_input("Ingresa el nuevo autor:", placeholder="Ej: J.K. Rowling")
                        else:
                            nuevo_autor = sel_autor
                            
                        idx_editorial = opciones_editorial.index(libro['editorial']) if libro['editorial'] in opciones_editorial else 0
                        sel_editorial = col2.selectbox("Editorial:", opciones_editorial, index=idx_editorial)
                        if sel_editorial == "➕ Escribir nueva...":
                            nueva_editorial = col2.text_input("Ingresa la nueva editorial:", placeholder="Ej: Planeta")
                        else:
                            nueva_editorial = sel_editorial
                            
                        col3, col4 = st.columns(2)
                        
                        idx_genero = opciones_genero.index(libro['genero']) if libro['genero'] in opciones_genero else 0
                        sel_genero = col3.selectbox("Género:", opciones_genero, index=idx_genero)
                        if sel_genero == "➕ Escribir nuevo...":
                            nuevo_genero = col3.text_input("Ingresa el nuevo género:", placeholder="Ej: Ficción")
                        else:
                            nuevo_genero = sel_genero
                            
                        idx_enc = opciones_enc.index(libro['encuadernacion']) if libro['encuadernacion'] in opciones_enc else 0
                        sel_enc = col4.selectbox("Encuadernación:", opciones_enc, index=idx_enc)
                        if sel_enc == "➕ Escribir nueva...":
                            nueva_encuadernacion = col4.text_input("Ingresa la nueva encuadernación:")
                        else:
                            nueva_encuadernacion = sel_enc
                            
                        col5, col6, col7, col_isbn = st.columns(4)  # <--- Creamos 4 columnas
                        nuevo_stock = col5.number_input("Stock:", min_value=0, step=1, value=int(libro['stock']))
                        nuevo_costo = col6.number_input("Costo ($):", min_value=0.0, format="%.0f", value=float(libro.get('costo', 0)))
                        nuevo_precio_original = col7.number_input("Precio Orig. ($):", min_value=0.0, format="%.0f", value=float(libro['precio_original']))
                        nuevo_isbn = col_isbn.text_input("ISBN:", value=libro.get('isbn', ''))  # <--- Input para modificar el ISBN

                        
                        st.markdown("📅 **Vigencia del Descuento (Individual)**")
                        col_ed_f1, col_ed_f2 = st.columns(2)
                        f_ini_val = pd.to_datetime(libro.get('descuento_inicio')).date() if pd.notna(libro.get('descuento_inicio')) else datetime.now().date()
                        f_fin_val = pd.to_datetime(libro.get('descuento_fin')).date() if pd.notna(libro.get('descuento_fin')) else datetime.now().date() + timedelta(days=30)
                        nuevo_f_ini = col_ed_f1.date_input("Fecha Inicio:", value=f_ini_val, key="edit_f_ini")
                        nuevo_f_fin = col_ed_f2.date_input("Fecha Fin:", value=f_fin_val, key="edit_f_fin")

                        check_col1, check_col2, check_col3 = st.columns(3)
                        nuevo_apto_cajita = check_col1.checkbox("🎁 Apto Cajitas", value=bool(libro.get('apto_cajita', True)))
                        nuevo_destacado = check_col2.checkbox("⭐ Destacado", value=bool(libro.get('destacado', False)))
                        nuevo_visible = check_col3.checkbox("👁️ Visible en Web", value=bool(libro.get('visible_catalogo', True)))

                        st.write("")
                        
                        if st.button("💾 Guardar Cambios", type="primary", use_container_width=True):
                            if not nuevo_autor or not nueva_editorial or not nuevo_titulo:
                                st.error("⚠️ El Título, Autor y Editorial no pueden estar vacíos.")
                            else:
                                datos_actualizados = {
                                    "titulo": limpiar_texto_para_busqueda(nuevo_titulo),
                                    "autor": limpiar_texto_para_busqueda(nuevo_autor), 
                                    "editorial": limpiar_texto_para_busqueda(nueva_editorial), 
                                    "genero": limpiar_texto_para_busqueda(nuevo_genero), 
                                    "encuadernacion": limpiar_texto_para_busqueda(nueva_encuadernacion), 
                                    "stock": nuevo_stock, 
                                    "costo": nuevo_costo, 
                                    "precio_original": nuevo_precio_original,
                                    "descuento_inicio": nuevo_f_ini.strftime("%Y-%m-%d"),
                                    "descuento_fin": nuevo_f_fin.strftime("%Y-%m-%d"),
                                    "apto_cajita": nuevo_apto_cajita,
                                    "destacado": nuevo_destacado,
                                    "visible_catalogo": nuevo_visible,
                                    "isbn": nuevo_isbn.strip() if nuevo_isbn else None  # <--- Guardamos el ISBN editado
                                }

                                pct_dcto = float(libro.get('Dcto %', 0))
                                if pct_dcto > 0:
                                    datos_actualizados['precio'] = round(nuevo_precio_original * (1.0 - (pct_dcto / 100.0)), 0)
                                else:
                                    datos_actualizados['precio'] = nuevo_precio_original
                                    
                                exito, error = actualizar_un_libro(int(libro['libro_id']), datos_actualizados)
                                if exito:
                                    st.success("¡Libro actualizado correctamente!")
                                    st.snow()
                                    # UX: Autolimpieza de widgets del selectbox de edición de sesión antes de st.rerun
                                    if 'sel_editar_id' in st.session_state:
                                        del st.session_state['sel_editar_id']
                                    time.sleep(1.5)
                                    st.rerun()
                                else:
                                    st.error(f"Error: {error}")
        else:
            st.caption(f"Mostrando {len(df_filtrado)} libros. Haz doble clic en las celdas para modificar (estilo Excel).")
            
            columnas_tabla_pc_todas = [
                "libro_id", "titulo", "autor", "editorial", "genero", "encuadernacion", "isbn", # <--- Agregamos isbn a las columnas de la tabla PC
                "stock", "costo", "precio", "precio_original", 
                "apto_cajita", "destacado", "visible_catalogo"
            ]

            columnas_base = ["libro_id", "titulo"]
            columnas_opcionales = [c for c in columnas_tabla_pc_todas if c in df_filtrado.columns and c not in columnas_base]
            columnas_a_mostrar = st.multiselect(
                    "👀 Mostrar / Ocultar Columnas en Tabla", 
                    columnas_opcionales, 
                    default=["autor", "stock", "precio", "apto_cajita", "destacado", "visible_catalogo"]
                )
            
            columnas_finales = columnas_base + columnas_a_mostrar
            df_mostrar = df_filtrado[columnas_finales].copy().reset_index(drop=True)
            st.session_state.df_original_para_editar = df_mostrar
            
            autores_unicos = obtener_unicos(df_inventario, 'autor')
            editoriales_unicas = obtener_unicos(df_inventario, 'editorial')
            generos_unicos = obtener_unicos(df_inventario, 'genero')
            encuadernaciones_unicas = obtener_unicos(df_inventario, 'encuadernacion')
            
            config_columnas = {
                "autor": st.column_config.SelectboxColumn("Autor", options=autores_unicos, required=True),
                "isbn": st.column_config.TextColumn("ISBN"),
                "editorial": st.column_config.SelectboxColumn("Editorial", options=editoriales_unicas, required=True),
                "genero": st.column_config.SelectboxColumn("Género", options=generos_unicos),
                "encuadernacion": st.column_config.SelectboxColumn("Encuadernación", options=encuadernaciones_unicas),
                "stock": st.column_config.NumberColumn("Stock", step=1),
                "costo": st.column_config.NumberColumn("Costo ($)", format="%.0f"),
                "precio": st.column_config.NumberColumn("Precio ($)", format="%.0f"),
                "precio_original": st.column_config.NumberColumn("Precio Original ($)", format="%.0f"),
                "apto_cajita": st.column_config.CheckboxColumn("¿Apto Cajita? 🎁", default=True),
                "destacado": st.column_config.CheckboxColumn("¿Destacado? 💫", default=False),
                "visible_catalogo": st.column_config.CheckboxColumn("¿Visible en Web? 👁️", default=False)
            }
            
            disabled_finales = [c for c in ["libro_id"] if c in df_mostrar.columns]
            df_editado = st.data_editor(
                df_mostrar, use_container_width=True, hide_index=True, 
                disabled=disabled_finales, column_config=config_columnas
            )
            
            hay_cambios = not df_mostrar.equals(df_editado)
            
            if st.button("💾 Guardar Cambios en Tabla", type="primary", use_container_width=True, disabled=not hay_cambios):
                with st.spinner("Actualizando datos..."):
                    num_actualizados = actualizar_libros_batch(df_filtrado, df_editado)
                    st.success(f"¡Se actualizaron {num_actualizados} libros!")
                    st.snow()
                    time.sleep(1.5)
                    st.rerun()

    with tab_crear:
        with st.form("form_nuevo_libro", clear_on_submit=False):
            val_titulo = st.text_input("Título:", key="n_tit")
            
            # UX: index=None y placeholder nativo para selectboxes de creación
            val_autor_ex = st.selectbox(
                "Autor (Existente):", 
                options=obtener_unicos(df_inventario, 'autor'), 
                index=None, 
                placeholder="Busca y selecciona un autor...", 
                key="n_aut_ex"
            )
            val_autor_nu = st.text_input("O escribe un nuevo Autor:", key="n_aut_nu")
            
            val_edit_ex = st.selectbox(
                "Editorial (Existente):", 
                options=obtener_unicos(df_inventario, 'editorial'), 
                index=None, 
                placeholder="Busca y selecciona una editorial...", 
                key="n_edi_ex"
            )
            val_edit_nu = st.text_input("O escribe una nueva Editorial:", key="n_edi_nu")
            
            val_gen_ex = st.selectbox(
                "Género (Existente):", 
                options=obtener_unicos(df_inventario, 'genero'), 
                index=None, 
                placeholder="Busca y selecciona un género...", 
                key="n_gen_ex"
            )
            val_gen_nu = st.text_input("O escribe un nuevo Género:", key="n_gen_nu")
            
            val_enc_ex = st.selectbox(
                "Encuadernación (Existente):", 
                options=obtener_unicos(df_inventario, 'encuadernacion'), 
                index=None, 
                placeholder="Busca y selecciona una encuadernación...", 
                key="n_enc_ex"
            )
            val_enc_nu = st.text_input("O escribe una nueva Encuadernación:", key="n_enc_nu")
            
            c1, c2, c3, c4 = st.columns(4)  # <--- Ampliamos a 4 columnas
            val_stock = c1.number_input("Stock:", min_value=0, step=1, key="n_sto")
            val_costo = c2.number_input("Costo ($):", min_value=0.0, format="%.0f", key="n_cos")
            val_precio = c3.number_input("Precio ($):", min_value=0.0, format="%.0f", key="n_pre")
            val_isbn = c4.text_input("ISBN (Opcional):", key="n_isbn")  # <--- Entrada del ISBN para el libro nuevo

            
            st.markdown("🌐 **Configuración Pública y Web**")
            check_col1, check_col2, check_col3 = st.columns(3)
            val_apto_cajita = check_col1.checkbox("🎁 Apto Cajitas", value=True, key="n_apto")
            val_destacado = check_col2.checkbox("⭐ Destacado", value=False, key="n_dest")
            val_visible = check_col3.checkbox("👁️ Visible en Web", value=True, key="n_vis")
            
            st.write("")
            col_btn1, col_btn2 = st.columns(2)
            btn_guardar = col_btn1.form_submit_button("➕ Añadir al Catálogo", type="primary", use_container_width=True)
            btn_limpiar = col_btn2.form_submit_button("🧹 Limpiar Formulario", type="secondary", use_container_width=True)
            claves_formulario = ["n_tit", "n_aut_ex", "n_aut_nu", "n_edi_ex", "n_edi_nu", "n_gen_ex", "n_gen_nu", "n_enc_ex", "n_enc_nu", "n_sto", "n_cos", "n_pre", "n_isbn", "n_apto", "n_dest", "n_vis"]  # <--- Agregamos 'n_isbn' a las claves a limpiar


            if btn_limpiar:
                for key in claves_formulario:
                    if key in st.session_state: del st.session_state[key]
                st.rerun()
            if btn_guardar:
                autor_final = val_autor_nu if val_autor_nu else val_autor_ex
                editorial_final = val_edit_nu if val_edit_nu else val_edit_ex
                genero_final = val_gen_nu if val_gen_nu else val_gen_ex
                enc_final = val_enc_nu if val_enc_nu else val_enc_ex
                if val_titulo and autor_final and editorial_final:
                    success, error = crear_nuevo_libro(
                        val_titulo, 
                        autor_final, 
                        editorial_final, 
                        genero_final, 
                        enc_final, 
                        val_stock, 
                        val_precio, 
                        val_costo,
                        apto_cajita=val_apto_cajita,
                        destacado=val_destacado,
                        visible_catalogo=val_visible,
                        isbn=val_isbn  # <--- Pasamos el ISBN recogido del formulario
                    )

                    if success:
                        st.success("🎉 ¡Libro creado exitosamente!")
                        st.snow()
                        
                        # UX: Limpieza de widgets del formulario de creación antes de st.rerun
                        for key in claves_formulario:
                            if key in st.session_state: del st.session_state[key]
                        time.sleep(1.5)
                        st.rerun()
                    else: st.error(f"❌ {error}")
                else: st.warning("⚠️ Título, Autor y Editorial son obligatorios.")

    with tab_desc:
        st.markdown("#### 📉 Aplicar Descuento Masivo")
        st.info(f"Vas a modificar el precio de **{len(df_filtrado)}** libros listados en tu búsqueda actual.")
        porcentaje = st.slider("Porcentaje de descuento (%):", 0, 100, 10, key="slider_descuento")
        st.caption("Nota: Aplicar un 0% restaura los libros a su Precio Original.")
        
        st.markdown("📅 **Vigencia del Descuento Masivo**")
        
        # 1️⃣ NUEVO CHECKBOX: Sin límite de vigencia
        sin_vigencia_chk = st.checkbox("♾️ El descuento es permanente (no pierde vigencia / sin fechas límite)", value=False)
        
        fecha_inicio = datetime.now().date()
        fecha_fin = datetime.now().date() + timedelta(days=30)
        
        if not sin_vigencia_chk:
            col_desc_f1, col_desc_f2 = st.columns(2)
            fecha_inicio = col_desc_f1.date_input("Fecha de Inicio:", value=fecha_inicio, key="f_ini_desc")
            fecha_fin = col_desc_f2.date_input("Fecha de Término:", value=fecha_fin, key="f_fin_desc")
        
        if st.button("🚀 Confirmar y Aplicar Descuento", type="primary", use_container_width=True):
            if not sin_vigencia_chk and fecha_inicio > fecha_fin:
                st.error("Error: La fecha de inicio no puede ser posterior a la fecha de término.")
            elif df_filtrado.empty:
                st.warning("No hay libros visibles o filtrados para aplicar el descuento.")
            else:
                lista_ids = df_filtrado['libro_id'].tolist()
                with st.spinner("Preparando lotes de actualización..."):
                    success, mensaje = aplicar_descuento_masivo(
                        lista_ids, 
                        porcentaje, 
                        fecha_inicio=None if sin_vigencia_chk else fecha_inicio, 
                        fecha_fin=None if sin_vigencia_chk else fecha_fin,
                        sin_vigencia=sin_vigencia_chk
                    )
                if success:
                    st.success(mensaje)
                    st.snow()
                    
                    # UX: Limpieza de inputs de sesión
                    if 'slider_descuento' in st.session_state: 
                        del st.session_state['slider_descuento']
                    time.sleep(2)
                    st.rerun()
                else: 
                    st.error(f"Error al aplicar descuento: {mensaje}")


    with tab_eliminar:
        st.markdown("#### 🗑️ Borrar del Catálogo")
        st.warning("⚠️ Atención: Esta acción no se puede deshacer.")
        titulos_filtrados = df_filtrado['titulo'].tolist()
        
        # UX: index=None y placeholder nativo
        titulo_a_eliminar = st.selectbox(
            "Selecciona un libro de la lista filtrada:", 
            options=titulos_filtrados,
            index=None,
            placeholder="Escribe para buscar el libro a eliminar...",
            key="sel_eliminar_tit"
        )
        if titulo_a_eliminar:
            libro_id = int(df_filtrado[df_filtrado['titulo'] == titulo_a_eliminar].iloc[0]['libro_id'])
            if st.button(f"Eliminar '{titulo_a_eliminar}' permanentemente", type="primary", use_container_width=True):
                success, error = eliminar_libro(libro_id)
                if success: 
                    st.success("El libro fue eliminado de la base de datos.")
                    
                    # UX: Limpieza de widgets antes de st.rerun
                    if 'sel_eliminar_tit' in st.session_state: del st.session_state['sel_eliminar_tit']
                    time.sleep(1.5)
                    st.rerun()
                else: st.error(f"Error: {error}")

if __name__ == "__main__":
    mostrar_inventario()