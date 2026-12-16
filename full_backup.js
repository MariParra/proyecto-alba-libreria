import { createClient } from '@supabase/supabase-js'
import dotenv from 'dotenv'

// Cargar variables desde el archivo .env local (en GitHub Actions se ignorará de forma segura)
dotenv.config()

// --- 🔐 CONFIGURACIÓN DE CREDENCIALES ---
// process.env leerá automáticamente de tu archivo local .env o de los Secrets de GitHub Actions
const ORIGEN_URL = process.env.ORIGEN_SUPABASE_URL || 'https://mjwwljryowjehktgcmtm.supabase.co'
const ORIGEN_SERVICE_ROLE_KEY = process.env.ORIGEN_SUPABASE_SERVICE_ROLE

const DESTINO_URL = process.env.DESTINO_SUPABASE_URL
const DESTINO_SERVICE_ROLE_KEY = process.env.DESTINO_SUPABASE_SERVICE_ROLE

if (!ORIGEN_SERVICE_ROLE_KEY || !DESTINO_SERVICE_ROLE_KEY) {
  console.error("❌ Error: Faltan las claves de Supabase en las variables de entorno.");
  process.exit(1);
}

const supabaseOrigen = createClient(ORIGEN_URL, ORIGEN_SERVICE_ROLE_KEY)
const supabaseDestino = createClient(DESTINO_URL, DESTINO_SERVICE_ROLE_KEY)

// --- 📋 2. LISTADO DE TABLAS Y SUS CLAVES PRIMARIAS (Importante para evitar duplicados en el upsert) ---
const TABLAS_CONFIG = {
  "clientes": "cliente_id",
  "libros": "libro_id",
  "registro_ventas": "venta_id",
  "asignaciones": "asignacion_id",
  "suscripciones": "suscripcion_id",
  "book_wishlist": "id",
  "book_price_history": "id",
  "costos_no_ventas": "costo_id",
  "cupones": "cupon_id",
  "pizarra_recordatorios": "nota_id",
  "ventas_masivas": "evento_id",
  "historial_cambios_masivos": "id",
  "historial_logs": "id",
  "errores_app": "id",
  "librero_historico": "registro_id",
  "meses_cerrados": "id",
  "tareas_comentarios": "id",
  "tareas_internas": "id"
};

async function ejecutarMigracionEnVivo() {
  console.log('🚀 Iniciando proceso de migración directa base a base en tiempo real...');

  const TAMANO_LOTE = 1000;
  let tablasMigradas = 0;

  for (const [tabla, primaryKey] of Object.entries(TABLAS_CONFIG)) {
    console.log(`\n🔄 Sincronizando tabla: "${tabla}"...`);

    let pagina = 0;
    let seguirDescargando = true;
    let totalFilasMigradas = 0;

    while (seguirDescargando) {
      const desde = pagina * TAMANO_LOTE;
      const hasta = desde + TAMANO_LOTE - 1;

      try {
        // A. Descargar del origen
        const { data, error: errorDescarga } = await supabaseOrigen
          .from(tabla)
          .select('*')
          .order(primaryKey, { ascending: true })
          .range(desde, hasta);

        if (errorDescarga) {
          if (errorDescarga.message.includes('does not exist') || errorDescarga.code === 'PGRST116') {
            console.log(`⚠️ La tabla "${tabla}" no existe en el origen. Saltando...`);
          } else {
            console.error(`❌ Error descargando tabla "${tabla}":`, errorDescarga.message);
          }
          seguirDescargando = false;
          continue;
        }

        if (!data || data.length === 0) {
          seguirDescargando = false;
        } else {
          // B. Subir inmediatamente al destino de forma segura (UPSERT)
          const { error: errorSubida } = await supabaseDestino
            .from(tabla)
            .upsert(data, { onConflict: primaryKey });

          if (errorSubida) {
            console.error(`❌ Error subiendo lote a la tabla "${tabla}" en destino:`, errorSubida.message);
            seguirDescargando = false;
            continue;
          }

          totalFilasMigradas += data.length;
          console.log(`   -> Lote ${pagina + 1}: ${data.length} filas transferidas con éxito (Acumulado: ${totalFilasMigradas})`);

          if (data.length < TAMANO_LOTE) {
            seguirDescargando = false;
          } else {
            pagina++;
          }
        }
      } catch (err) {
        console.error(`❌ Error inesperado procesando tabla "${tabla}":`, err.message);
        seguirDescargando = false;
      }
    }

    if (totalFilasMigradas > 0) {
      console.log(`✅ ¡Éxito total! Tabla "${tabla}" completamente sincronizada (${totalFilasMigradas} filas totales).`);
      tablasMigradas++;
    }
  }

  console.log(`\n🏁 ¡Migración finalizada! Se replicaron con éxito ${tablasMigradas} tablas en tu nuevo proyecto de Supabase.`);
}

ejecutarMigracionEnVivo();