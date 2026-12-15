import streamlit as st
import pandas as pd
import io
import os
import time
from PIL import Image
from utilidades import get_db_connection, log_error, limpiar_texto_para_busqueda

# --- FUNCIÓN DE LIMPIEZA ESTANDARIZADA ---
def normalizar_nombre_para_match(texto):
    if not isinstance(texto, str):
        return ""
    texto_limpio = limpiar_texto_para_busqueda(texto)
    return "".join(caracter for caracter in texto_limpio if caracter.isalnum())

def actualizar_portada_individual(libro_id, archivo_subido):
    """
    Convierte automáticamente cualquier imagen subida a formato WebP,
    la sube a Supabase Storage con compresión optimizada y cabecera
    Cache-Control agresiva, limpia versiones antiguas en JPG y actualiza la BD.
    """
    conn = get_db_connection()
    try:
        # Abrir imagen original y asegurar formato compatible
        img = Image.open(archivo_subido)
        rgb_im = img.convert('RGB')
        
        # Guardar en buffer en formato WebP con calidad óptima (80%)
        img_byte_arr = io.BytesIO()
        rgb_im.save(img_byte_arr, format='WEBP', quality=80, method=6)
        webp_bytes = img_byte_arr.getvalue()
        
        nombre_archivo_webp = f"{libro_id}.webp"
        nombre_archivo_jpg = f"{libro_id}.jpg"
        
        # Eliminar cualquier rastro de imágenes previas (tanto .webp como .jpg)
        for ext_file in [nombre_archivo_webp, nombre_archivo_jpg]:
            try:
                conn.storage.from_("portadas").remove([ext_file])
            except:
                pass 
            
        # Subir el nuevo WebP optimizado con caché persistente en navegador (1 año)
        conn.storage.from_("portadas").upload(
            path=nombre_archivo_webp,
            file=webp_bytes,
            file_options={
                "content-type": "image/webp",
                "cache-control": "31536000, public, immutable",
                "upsert": "true"
            }
        )
        
        # Actualizar base de datos para notificar el cambio
        conn.table("libros").update({
            "portada_last_updated": "now()"
        }).eq("libro_id", libro_id).execute()
        
        return True, ""
    except Exception as e:
        email_usuario = st.session_state.get('email_usuario', 'Desconocido')
        log_error(vista="vista_portadas", funcion="actualizar_portada_individual", error=str(e), email_usuario=email_usuario)
        return False, str(e)

def ejecutar_conversion_retroactiva():
    """
    Escanea el bucket 'portadas', convierte archivos JPG existentes 
    a WebP y elimina los originales pesados para mitigar cuotas.
    """
    conn = get_db_connection()
    bucket_name = "portadas"
    
    archivos_totales = []
    offset = 0
    while True:
        try:
            bloque = conn.storage.from_(bucket_name).list(path="", search_options={"limit": 100, "offset": offset})
        except TypeError:
            bloque = conn.storage.from_(bucket_name).list(path="", options={"limit": 100, "offset": offset})
            
        if not bloque:
            break
        archivos_totales.extend(bloque)
        offset += 100
        
    convertidos = 0
    errores = 0
    
    pbar = st.progress(0, text="Iniciando escaneo del almacenamiento...")
    jpg_files = [a for a in archivos_totales if a.get('name', '').lower().endswith(('.jpg', '.jpeg'))]
    
    if not jpg_files:
        pbar.progress(1.0, text="¡No se encontraron archivos JPG para migrar!")
        return 0, 0

    for idx, archivo in enumerate(jpg_files):
        nombre_original = archivo.get('name')
        nombre_base = nombre_original.rsplit('.', 1)[0]
        nuevo_nombre = f"{nombre_base}.webp"
        
        pbar.progress((idx + 1) / len(jpg_files), text=f"Convirtiendo retroactivamente {nombre_original}...")
        
        try:
            # Descargar, transformar, comprimir y guardar en WebP
            archivo_bytes = conn.storage.from_(bucket_name).download(nombre_original)
            image = Image.open(io.BytesIO(archivo_bytes))
            
            buffer_webp = io.BytesIO()
            image.convert('RGB').save(buffer_webp, format="WEBP", quality=80, method=6)
            webp_bytes = buffer_webp.getvalue()
            
            # Subir con caché extendido
            conn.storage.from_(bucket_name).upload(
                path=nuevo_nombre,
                file=webp_bytes,
                file_options={
                    "cache-control": "31536000, public, immutable", 
                    "upsert": "true",
                    "content-type": "image/webp"
                }
            )
            # Eliminar original pesada
            conn.storage.from_(bucket_name).remove([nombre_original])
            convertidos += 1
            time.sleep(0.05)
        except Exception as e:
            errores += 1
            
    pbar.progress(1.0, text="Mantenimiento de portadas completado.")
    return convertidos, errores

def mostrar_gestion_portadas():
    st.markdown("<h2 style='color: #4A4D7E;'>🖼️ Gestión de Portadas</h2>", unsafe_allow_html=True)
    st.write("Sube imágenes para tus libros. El sistema las optimizará automáticamente a **WEBP** con compresión de última generación y almacenamiento inteligente en caché para reducir el Cached Egress.")
    
    conn = get_db_connection()
    try:
        # BYPASS DE 1000 REGISTROS: Cargamos de forma segura
        all_books = []
        chunk_size = 1000
        for bloque in range(100):
            start = bloque * chunk_size
            end = start + chunk_size - 1
            res = conn.table("libros")\
                .select("libro_id, titulo")\
                .order("libro_id")\
                .range(start, end).execute()
            if res.data:
                all_books.extend(res.data)
                if len(res.data) < chunk_size:
                    break
            else:
                break
                
        if not all_books:
            st.warning("No hay libros en el catálogo.")
            return
            
        df_libros = pd.DataFrame(all_books)
    except Exception as e:
        st.error(f"Error al cargar la lista de libros: {e}")
        return

    tab_individual, tab_masiva, tab_mantenimiento = st.tabs([
        "🎯 Subida Individual", 
        "🚀 Subida Masiva", 
        "⚙️ Mantenimiento WebP (Mitigar Cuota)"
    ])

    # ==========================================
    # PESTAÑA 1: INDIVIDUAL (Auto-WebP)
    # ==========================================
    with tab_individual:
        dict_libros = dict(zip(df_libros['libro_id'], df_libros['titulo']))
        opciones_ids = list(dict_libros.keys())
        
        col1, col2 = st.columns(2)
        
        with col1:
            st.markdown("### 1. Selecciona el Libro")
            libro_id_seleccionado = st.selectbox(
                "Escribe para buscar (título):", 
                options=opciones_ids,
                index=None,
                placeholder="🔍 Escribe o busca un libro...",
                format_func=lambda x: f"{dict_libros[x]} (ID: {x})",
                key="sel_portada_individual"
            )
            
            if libro_id_seleccionado:
                st.markdown("### 2. Sube la Nueva Imagen")
                archivo_img = st.file_uploader(
                    "Formatos soportados: JPG, PNG, WEBP", 
                    type=['jpg', 'jpeg', 'png', 'webp'], 
                    key="up_portada_img"
                )
                
                if archivo_img:
                    if st.button("🚀 Optimizar y Subir Portada (WEBP)", type="primary", use_container_width=True, key="btn_subir_individual"):
                        # --- NUEVA MINI BARRA DE PROGRESO INDIVIDUAL ---
                        contenedor_progreso = st.empty()
                        barra_individual = contenedor_progreso.progress(0, text="Leyendo archivo original...")
                        
                        time.sleep(0.2)
                        barra_individual.progress(0.4, text="Transformando y comprimiendo imagen a WebP de alta fidelidad... 🔄")
                        
                        exito, error = actualizar_portada_individual(libro_id_seleccionado, archivo_img)
                        
                        if exito:
                            barra_individual.progress(1.0, text="✨ ¡Sincronizado con Supabase Storage!")
                            time.sleep(0.5)
                            contenedor_progreso.empty() # Limpiar barra
                            
                            st.success("✨ ¡Portada subida y convertida a WebP con éxito!")
                            st.snow()
                            
                            # Limpieza segura de widget state para evitar renderizados pegados
                            if 'sel_portada_individual' in st.session_state:
                                del st.session_state.sel_portada_individual
                            if 'up_portada_img' in st.session_state:
                                del st.session_state.up_portada_img
                                
                            time.sleep(1.2)
                            st.cache_data.clear()
                            st.rerun()
                        else:
                            contenedor_progreso.empty()
                            st.error(f"❌ Ocurrió un error: {error}")
                                
        with col2:
            if libro_id_seleccionado and 'archivo_img' in locals() and archivo_img is not None:
                st.markdown("### Vista Previa")
                st.image(archivo_img, caption="Así se verá la nueva portada", use_column_width=True)
            elif libro_id_seleccionado:
                st.markdown("### Portada Actual en BD")
                URL_BASE = st.secrets["catalogo_publico"]["supabase_portadas_url"]
                # Intentamos previsualizar la portada WebP; como respaldo asíncrono mostramos el JPG viejo
                url_prev_webp = f"{URL_BASE}{libro_id_seleccionado}.webp"
                st.image(url_prev_webp, caption="Portada activa", use_column_width=True)

    # ==========================================
    # PESTAÑA 2: MASIVA (Auto-WebP)
    # ==========================================
    with tab_masiva:
        st.markdown("### 📦 Subir múltiples portadas a la vez")
        st.info("💡 Asegúrate de que el nombre de cada archivo coincida con el **título del libro** o sea el **ID exacto**. El sistema convertirá cada imagen de manera transparente a **WEBP** al subir.")
        
        sobreescribir = st.toggle(
            "🔄 Sobreescribir portadas existentes en la nube", 
            value=False, 
            help="Si está APAGADO, el sistema saltará los libros que ya tengan portada. Si lo ENCIENDES, reemplazará las viejas."
        )
        
        archivos_multiples = st.file_uploader(
            "Arrastra aquí todas las portadas (JPG, PNG, WEBP):", 
            type=['jpg', 'jpeg', 'png', 'webp'], 
            accept_multiple_files=True,
            key="up_portadas_masivas"
        )
        
        if archivos_multiples:
            st.write(f"Has seleccionado **{len(archivos_multiples)}** imágenes.")
            
            if st.button("⚡ Procesar Subida Masiva a WebP", type="primary", use_container_width=True, key="btn_subir_masiva"):
                mapa_titulos = {normalizar_nombre_para_match(row['titulo']): str(row['libro_id']) for _, row in df_libros.iterrows()}
                portadas_existentes = set()
                
                if not sobreescribir:
                    with st.spinner("Consultando qué portadas ya existen en la nube..."):
                        try:
                            offset = 0
                            while True:
                                try:
                                    bloque = conn.storage.from_("portadas").list(path="", search_options={"limit": 100, "offset": offset})
                                except TypeError:
                                    bloque = conn.storage.from_("portadas").list(path="", options={"limit": 100, "offset": offset})
                                    
                                if not bloque:
                                    break
                                for b in bloque:
                                    if b['name'] != '.emptyFolderPlaceholder':
                                        portadas_existentes.add(b['name'])
                                offset += 100
                        except Exception as e:
                            st.warning(f"No se pudo verificar la nube, se intentará subir todo. Error: {e}")

                exitos = 0
                omitidos = 0
                no_encontrados = []
                errores = []
                
                barra_progreso = st.progress(0, text="Iniciando procesamiento masivo...")
                
                for idx, archivo in enumerate(archivos_multiples):
                    barra_progreso.progress((idx + 1) / len(archivos_multiples), text=f"Procesando {archivo.name}...")
                    
                    nombre_sin_ext, _ = os.path.splitext(archivo.name)
                    nombre_limpio = normalizar_nombre_para_match(nombre_sin_ext)
                    
                    libro_id_match = None
                    if nombre_limpio in mapa_titulos:
                        libro_id_match = mapa_titulos[nombre_limpio]
                    elif nombre_sin_ext.isdigit() and int(nombre_sin_ext) in df_libros['libro_id'].values:
                        libro_id_match = nombre_sin_ext
                        
                    if libro_id_match:
                        nuevo_nombre_archivo_webp = f"{libro_id_match}.webp"
                        
                        if not sobreescribir and nuevo_nombre_archivo_webp in portadas_existentes:
                            omitidos += 1
                            continue
                            
                        exito, error = actualizar_portada_individual(libro_id_match, archivo)
                        if exito:
                            exitos += 1
                        else:
                            errores.append(f"{archivo.name}: {error}")
                    else:
                        no_encontrados.append(archivo.name)
                
                barra_progreso.progress(1.0, text="¡Procesamiento finalizado!")
                
                st.markdown("---")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("✅ Subidas en WEBP", exitos)
                c2.metric("⏭️ Omitidas", omitidos)
                c3.metric("⚠️ Sin Match", len(no_encontrados))
                c4.metric("❌ Errores", len(errores))
                
                if exitos > 0:
                    st.balloons()
                    st.success("¡Las portadas han sido optimizadas e inyectadas a la nube en formato WebP!")
                    st.cache_data.clear()
                    
                if no_encontrados:
                    with st.expander("Ver portadas que no hicieron match con ningún libro"):
                        for ne in no_encontrados:
                            st.write(f"- {ne}")
                            
                if errores:
                    with st.expander("Ver errores de subida"):
                        for err in errores:
                            st.write(f"- {err}")

    # ==========================================
    # PESTAÑA 3: MANTENIMIENTO RETROACTIVO (JPG -> WEBP)
    # ==========================================
    with tab_mantenimiento:
        st.markdown("### ⚙️ Migración y limpieza retroactiva de portadas")
        st.warning(
            "⚠️ **Acción Recomendada:** Si tienes portadas subidas anteriormente en formato `.jpg`, puedes "
            "ejecutar esta herramienta para convertirlas de forma automática a `.webp`. "
            "Esto disminuirá drásticamente tu uso de Cached Egress y optimizará el rendimiento de carga del catálogo público."
        )
        
        col_mant1, col_mant2 = st.columns([2, 1])
        with col_mant1:
            st.write(
                "Este asistente buscará secuencialmente todas las portadas con extensión `.jpg` en tu storage, "
                "creará su respectivo gemelo `.webp` con compresión de última generación y finalmente removerá el original "
                "para optimizar tu almacenamiento."
            )
        with col_mant2:
            if st.button("🔄 Iniciar Conversión Masiva a WebP", type="primary", use_container_width=True):
                with st.spinner("Procesando conversión en la nube..."):
                    conv, err = ejecutar_conversion_retroactiva()
                    if conv > 0:
                        st.success(f"🎉 ¡Mantenimiento exitoso! Se convirtieron {conv} portadas a WebP de forma retroactiva.")
                        if err > 0:
                            st.warning(f"Se presentaron {err} inconvenientes aislados durante la conversión.")
                        st.balloons()
                        st.cache_data.clear()
                        time.sleep(2)
                        st.rerun()
                    else:
                        st.info("No se encontraron portadas JPG que requieran migración. ¡Tu almacenamiento ya está al día!")