import streamlit as st
import pandas as pd
import io
import os
import time
import boto3
from PIL import Image
from utilidades import get_db_connection, log_error, limpiar_texto_para_busqueda
from botocore.config import Config

# --- CONFIGURACIÓN DE BACKBLAZE B2 DESDE ST.SECRETS ---
# Asegúrate de agregar estas variables en los secretos de Streamlit (Secrets) o tu archivo .env
B2_KEY_ID = st.secrets.get("backblaze", {}).get("key_id") or os.getenv("B2_KEY_ID")
B2_APPLICATION_KEY = st.secrets.get("backblaze", {}).get("application_key") or os.getenv("B2_APPLICATION_KEY")
B2_ENDPOINT = st.secrets.get("backblaze", {}).get("endpoint") or "https://s3.us-east-005.backblazeb2.com"
B2_BUCKET_NAME = st.secrets.get("backblaze", {}).get("bucket_name") or "alba-libreria-portadas"

def get_b2_client():
    """Inicializa y retorna el cliente boto3 para Backblaze B2 forzando firma v4"""
    return boto3.client(
        service_name='s3',
        endpoint_url=B2_ENDPOINT,
        aws_access_key_id=B2_KEY_ID,
        aws_secret_access_key=B2_APPLICATION_KEY,
        config=Config(signature_version='s3v4')
    )

def generar_url_firmada_b2(nombre_archivo, expiracion_segundos=3600):
    """Genera una URL firmada temporal para visualizar de forma segura archivos en el bucket privado de B2"""
    try:
        b2 = get_b2_client()
        url = b2.generate_presigned_url(
            'get_object',
            Params={'Bucket': B2_BUCKET_NAME, 'Key': nombre_archivo},
            ExpiresIn=expiracion_segundos
        )
        return url
    except Exception:
        return None

# --- FUNCIÓN DE LIMPIEZA ESTANDARIZADA ---
def normalizar_nombre_para_match(texto):
    if not isinstance(texto, str):
        return ""
    texto_limpio = limpiar_texto_para_busqueda(texto)
    return "".join(caracter for caracter in texto_limpio if caracter.isalnum())

def actualizar_portada_individual(libro_id, archivo_subido):
    """
    Convierte automáticamente cualquier imagen subida a formato WebP,
    la sube a Backblaze B2, limpia versiones antiguas y actualiza la BD.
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
        
        b2_client = get_b2_client()
        
        # Eliminar cualquier rastro de imágenes previas en Backblaze B2 (tanto .webp como .jpg)
        for ext_file in [nombre_archivo_webp, nombre_archivo_jpg]:
            try:
                b2_client.delete_object(Bucket=B2_BUCKET_NAME, Key=ext_file)
            except Exception:
                pass 
            
        # Subir el nuevo WebP optimizado directamente a Backblaze B2
        b2_client.put_object(
            Bucket=B2_BUCKET_NAME,
            Key=nombre_archivo_webp,
            Body=webp_bytes,
            ContentType="image/webp"
        )
        
        # Actualizar base de datos para registrar el cambio de fecha de portada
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
    Escanea el bucket de Backblaze B2, convierte archivos JPG existentes 
    a WebP y elimina los originales pesados para mitigar cuotas.
    """
    b2_client = get_b2_client()
    archivos_totales = []
    
    try:
        paginator = b2_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=B2_BUCKET_NAME):
            if 'Contents' in page:
                archivos_totales.extend(page['Contents'])
    except Exception as e:
        st.error(f"Error al listar archivos de Backblaze: {e}")
        return 0, 0
        
    convertidos = 0
    errores = 0
    
    pbar = st.progress(0, text="Iniciando escaneo del almacenamiento en Backblaze...")
    jpg_files = [a for a in archivos_totales if a.get('Key', '').lower().endswith(('.jpg', '.jpeg'))]
    
    if not jpg_files:
        pbar.progress(1.0, text="¡No se encontraron archivos JPG en Backblaze para migrar!")
        return 0, 0

    for idx, archivo in enumerate(jpg_files):
        nombre_original = archivo.get('Key')
        nombre_base = nombre_original.rsplit('.', 1)[0]
        nuevo_nombre = f"{nombre_base}.webp"
        
        pbar.progress((idx + 1) / len(jpg_files), text=f"Convirtiendo retroactivamente {nombre_original}...")
        
        try:
            # Descargar de Backblaze
            response = b2_client.get_object(Bucket=B2_BUCKET_NAME, Key=nombre_original)
            archivo_bytes = response['Body'].read()
            
            image = Image.open(io.BytesIO(archivo_bytes))
            
            buffer_webp = io.BytesIO()
            image.convert('RGB').save(buffer_webp, format="WEBP", quality=80, method=6)
            webp_bytes = buffer_webp.getvalue()
            
            # Subir WebP a Backblaze
            b2_client.put_object(
                Bucket=B2_BUCKET_NAME,
                Key=nuevo_nombre,
                Body=webp_bytes,
                ContentType="image/webp"
            )
            
            # Eliminar JPG original de Backblaze
            b2_client.delete_object(Bucket=B2_BUCKET_NAME, Key=nombre_original)
            convertidos += 1
            time.sleep(0.05)
        except Exception:
            errores += 1
            
    pbar.progress(1.0, text="Mantenimiento de portadas en Backblaze completado.")
    return convertidos, errores

def mostrar_gestion_portadas():
    st.markdown("<h2 style='color: #4A4D7E;'>🖼️ Gestión de Portadas</h2>", unsafe_allow_html=True)
    st.write("Sube imágenes para tus libros. El sistema las optimizará automáticamente a **WEBP** y las almacenará de forma privada y ultra-veloz en Backblaze B2.")
    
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
        "⚙️ Mantenimiento WebP (Backblaze)"
    ])

    # ==========================================
    # PESTAÑA 1: INDIVIDUAL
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
                    if st.button("🚀 Optimizar y Subir Portada (Backblaze WEBP)", type="primary", use_container_width=True, key="btn_subir_individual"):
                        contenedor_progreso = st.empty()
                        barra_individual = contenedor_progreso.progress(0, text="Leyendo archivo original...")
                        
                        time.sleep(0.1)
                        barra_individual.progress(0.4, text="Transformando y comprimiendo imagen a WebP... 🔄")
                        
                        exito, error = actualizar_portada_individual(libro_id_seleccionado, archivo_img)
                        
                        if exito:
                            barra_individual.progress(1.0, text="✨ ¡Sincronizado con Backblaze B2!")
                            time.sleep(0.5)
                            contenedor_progreso.empty()
                            
                            st.success("✨ ¡Portada subida y convertida a WebP con éxito en Backblaze B2!")
                            st.snow()
                            
                            # Limpieza de widgets de estado
                            if 'sel_portada_individual' in st.session_state:
                                del st.session_state.sel_portada_individual
                            if 'up_portada_img' in st.session_state:
                                del st.session_state.up_portada_img
                                
                            time.sleep(1.0)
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
                st.markdown("### Portada Actual en Backblaze B2")
                # Se genera una URL firmada temporal de Backblaze para renderizarla de forma segura
                url_firmada = generar_url_firmada_b2(f"{libro_id_seleccionado}.webp")
                
                if url_firmada:
                    st.image(url_firmada, caption="Portada activa (Cargada desde B2)", use_column_width=True)
                else:
                    st.info("Este libro aún no tiene portada subida en Backblaze B2.")

    # ==========================================
    # PESTAÑA 2: MASIVA
    # ==========================================
    with tab_masiva:
        st.markdown("### 📦 Subir múltiples portadas a la vez")
        st.info("💡 Asegúrate de que el nombre de cada archivo coincida con el **título del libro** o sea el **ID exacto**.")
        
        sobreescribir = st.toggle(
            "🔄 Sobreescribir portadas existentes en Backblaze", 
            value=False
        )
        
        archivos_multiples = st.file_uploader(
            "Arrastra aquí todas las portadas (JPG, PNG, WEBP):", 
            type=['jpg', 'jpeg', 'png', 'webp'], 
            accept_multiple_files=True,
            key="up_portadas_masivas"
        )
        
        if archivos_multiples:
            st.write(f"Has seleccionado **{len(archivos_multiples)}** imágenes.")
            
            if st.button("⚡ Procesar Subida Masiva a Backblaze", type="primary", use_container_width=True, key="btn_subir_masiva"):
                mapa_titulos = {normalizar_nombre_para_match(row['titulo']): str(row['libro_id']) for _, row in df_libros.iterrows()}
                portadas_existentes = set()
                
                if not sobreescribir:
                    with st.spinner("Consultando qué portadas ya existen en Backblaze B2..."):
                        try:
                            b2_client = get_b2_client()
                            paginator = b2_client.get_paginator('list_objects_v2')
                            for page in paginator.paginate(Bucket=B2_BUCKET_NAME):
                                if 'Contents' in page:
                                    for obj in page['Contents']:
                                        portadas_existentes.add(obj['Key'])
                        except Exception as e:
                            st.warning(f"No se pudo verificar la lista de Backblaze, se intentará subir todo: {e}")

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
                
                barra_progreso.progress(1.0, text="¡Procesamiento masivo finalizado!")
                
                st.markdown("---")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("✅ Subidas en WEBP", exitos)
                c2.metric("⏭️ Omitidas", omitidos)
                c3.metric("⚠️ Sin Match", len(no_encontrados))
                c4.metric("❌ Errores", len(errores))
                
                if exitos > 0:
                    st.balloons()
                    st.success("¡Las portadas han sido optimizadas e inyectadas a Backblaze B2 en formato WebP!")
                    st.cache_data.clear()
                    
                if no_encontrados:
                    with st.expander("Ver portadas que no hicieron match"):
                        for ne in no_encontrados:
                            st.write(f"- {ne}")
                            
                if errores:
                    with st.expander("Ver errores de subida"):
                        for err in errores:
                            st.write(f"- {err}")

    # ==========================================
    # PESTAÑA 3: MANTENIMIENTO RETROACTIVO
    # ==========================================
    with tab_mantenimiento:
        st.markdown("### ⚙️ Migración y limpieza retroactiva de portadas en Backblaze B2")
        st.warning(
            "⚠️ **Acción Recomendada:** Si tienes portadas subidas en formato `.jpg` dentro de Backblaze, "
            "puedes ejecutar esta herramienta para convertirlas de forma automática a `.webp`."
        )
        
        col_mant1, col_mant2 = st.columns([2, 1])
        with col_mant1:
            st.write(
                "Este asistente buscará secuencialmente todas las portadas con extensión `.jpg` en tu bucket de Backblaze, "
                "creará su respectivo gemelo `.webp` y finalmente removerá el JPG original."
            )
        with col_mant2:
            if st.button("🔄 Iniciar Conversión Masiva a WebP en B2", type="primary", use_container_width=True):
                with st.spinner("Procesando conversión en Backblaze..."):
                    conv, err = ejecutar_conversion_retroactiva()
                    if conv > 0:
                        st.success(f"🎉 ¡Mantenimiento exitoso! Se convirtieron {conv} portadas a WebP en Backblaze.")
                        if err > 0:
                            st.warning(f"Se presentaron {err} inconvenientes aislados.")
                        st.balloons()
                        st.cache_data.clear()
                        time.sleep(1.5)
                        st.rerun()
                    else:
                        st.info("No se encontraron portadas JPG que requieran migración en tu Backblaze.")