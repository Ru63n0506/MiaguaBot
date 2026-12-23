import os
import json
import base64
import threading
import time
import urllib.request
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import uuid;
import unicodedata

ZONA_HORARIA = ZoneInfo("America/Mexico_City")

def generar_id_venta(fecha=None):
    if fecha is None:
        fecha = datetime.now(ZONA_HORARIA)

    fecha_texto = fecha.strftime("%d-%m-%Y-%H-%M-%S")
    sufijo = uuid.uuid4().hex[:8]

    return f"{fecha_texto}-{sufijo}"

def normalizar_nombre(texto):
    texto = " ".join(str(texto).strip().split()).lower()
    texto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in texto if not unicodedata.combining(c))

import gspread
from google.oauth2.service_account import Credentials

from telegram import Update, ReplyKeyboardMarkup, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    TypeHandler,
    filters
)

# =========================================
# PERMISOS DE USUARIOS
# =========================================

usuarios_texto = os.getenv("USUARIOS_AUTORIZADOS", "")

USUARIOS_AUTORIZADOS = {
    int(usuario.strip())
    for usuario in usuarios_texto.split(",")
    if usuario.strip()
}

print(f"Usuarios autorizados cargados: {len(USUARIOS_AUTORIZADOS)}")

# ==========================================
# VENDEDORES AUTORIZADOS (PARA REGISTRAR VENTAS)
# =========================================

vendedores_texto = os.getenv("VENDEDORES", "")

VENDEDORES = {}

for vendedor in vendedores_texto.split(","):
    if ":" in vendedor:
        usuario_id, nombre = vendedor.split(":", 1)
        VENDEDORES[int(usuario_id.strip())] = nombre.strip()

print(f"Vendedores autorizados cargados: {len(VENDEDORES)}")

# ==========================================
# 1. CREDENCIALES DE GOOGLE SHEETS
# ==========================================

contenido = os.getenv("GOOGLE_CREDENTIALS_BASE64")

if not contenido:
    raise RuntimeError(
        "Falta configurar GOOGLE_CREDENTIALS_BASE64 en Render."
    )

datos_credenciales = json.loads(
    base64.b64decode(contenido).decode("utf-8")
)

credenciales = Credentials.from_service_account_info(
    datos_credenciales,
    scopes=[
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
)

cliente_sheets = gspread.authorize(credenciales)

libro = cliente_sheets.open("Miagua - Registro de Ventas")

hoja = libro.worksheet("Ventas")
hoja_fiados = libro.worksheet("Fiados")
hoja_abonos = libro.worksheet("Abonos")
hoja_deudores = libro.worksheet("Deudores")
hoja_pedidos = libro.worksheet("Pedidos")

COLS_FIADOS = ["ID","Fecha","Cliente","Garrafones","Total","Pagado","Estado","Vendedor"]
COLS_ABONOS = ["Fecha","ID_Fiado","Cliente","Monto","Vendedor"]
COLS_DEUDORES = ["Cliente","Deuda"]
COLS_PEDIDOS = ["ID","Fecha","Cliente","Estado","Vendedor"]

# ==========================================
# Completar ID´s ventas
# ==========================================

def completar_orden_pedidos():
    registros = hoja_pedidos.get_all_values()

    if len(registros) < 2:
        print("Revisión de orden de pedidos: no hay pedidos.")
        return

    encabezado = list(registros[0]) + [""] * (6 - len(registros[0]))

    if encabezado[5].strip().lower() != "orden":
        hoja_pedidos.update_cell(1, 6, "Orden")

    valores = []
    siguiente = 1

    for fila in registros[1:]:
        fila = list(fila) + [""] * (6 - len(fila))
        texto_orden = fila[5].strip()

        if texto_orden:
            try:
                numero = int(float(texto_orden))
                valores.append([numero])
                siguiente = max(siguiente, numero + 1)
                continue
            except ValueError:
                pass

        valores.append([siguiente])
        siguiente += 1

    if valores:
        hoja_pedidos.update(
            range_name=f"F2:F{len(registros)}",
            values=valores
        )

    print("Revisión de orden de pedidos completada.")

def completar_ids_ventas():
    registros = hoja.get_all_values()
    ids_columna = []

    for fila in registros[1:]:

        # Obtener el ID existente, si lo hay
        id_existente = fila[5] if len(fila) > 5 else ""

        # Conservar el ID si ya existe
        if id_existente.strip():
            ids_columna.append([id_existente])
            continue

        # Recuperar la fecha original de la venta
        fecha_texto = fila[0] if fila else ""

        try:
            fecha_venta = datetime.strptime(
                fecha_texto,
                "%d/%m/%Y %H:%M:%S"
            )
        except ValueError:
            fecha_venta = datetime.now(ZONA_HORARIA)

        # Generar el ID y prepararlo para guardarlo
        id_venta = generar_id_venta(fecha_venta)
        ids_columna.append([id_venta])

    # Guardar todos los IDs con una sola solicitud
    if ids_columna:
        hoja.update(
            range_name=f"F2:F{len(registros)}",
            values=ids_columna
        )

    print("Revisión de ID de ventas completada.")

completar_ids_ventas()
completar_orden_pedidos()

# ==========================================
# 1.5 FUNCIONES DE FIADOS, ABONOS Y DEUDORES
# ==========================================

def normalizar_nombre(texto):
    texto = " ".join(str(texto).strip().split()).lower()
    texto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in texto if not unicodedata.combining(c))


def a_numero(valor):
    """Convierte lo que devuelve Sheets ('40', '$40.00', '1,200.50') a float."""
    if valor is None:
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip().replace("$", "").replace(",", "").replace(" ", "")
    if not texto:
        return 0.0
    return float(texto)


def sumar_deuda(cliente, monto):
    monto = round(float(monto), 2)
    filas = hoja_deudores.get_all_values()
    objetivo = normalizar_nombre(cliente)

    for indice, fila in enumerate(filas[1:], start=2):
        nombre_hoja = fila[0] if len(fila) > 0 else ""
        if normalizar_nombre(nombre_hoja) == objetivo:
            deuda_actual = a_numero(fila[1]) if len(fila) > 1 else 0.0
            hoja_deudores.update_cell(indice, 2, round(deuda_actual + monto, 2))
            return

    hoja_deudores.append_row([cliente, monto])


def restar_deuda(cliente, monto):
    monto = round(float(monto), 2)
    filas = hoja_deudores.get_all_values()
    objetivo = normalizar_nombre(cliente)

    for indice, fila in enumerate(filas[1:], start=2):
        nombre_hoja = fila[0] if len(fila) > 0 else ""
        if normalizar_nombre(nombre_hoja) == objetivo:
            deuda_actual = a_numero(fila[1]) if len(fila) > 1 else 0.0
            nueva_deuda = round(deuda_actual - monto, 2)

            if nueva_deuda <= 0.005:
                hoja_deudores.delete_rows(indice)
            else:
                hoja_deudores.update_cell(indice, 2, nueva_deuda)
            return


def crear_fiado(id_venta, fecha, cliente, garrafones, total, vendedor):
    total = round(float(total), 2)

    if total <= 0:
        raise ValueError("El total del fiado debe ser mayor a $0.")

    garrafones = int(garrafones)

    hoja_fiados.append_row([
        id_venta,
        fecha,
        cliente,
        garrafones,
        total,
        0,
        "ACTIVO",
        vendedor
    ])

    sumar_deuda(cliente, total)

    return {
        "id": id_venta,
        "cliente": cliente,
        "garrafones": garrafones,
        "total": total,
        "pagado": 0.0,
        "restante": total,
        "estado": "ACTIVO"
    }


def registrar_abono(id_fiado, monto, vendedor):
    monto = round(float(monto), 2)

    if monto <= 0:
        return {"ok": False, "error": "El abono debe ser mayor a $0."}

    filas = hoja_fiados.get_all_values()
    fila_fiado = None
    indice_fiado = None

    for indice, fila in enumerate(filas[1:], start=2):
        fila = list(fila) + [""] * (8 - len(fila))
        if fila[0].strip() == str(id_fiado).strip():
            fila_fiado = fila
            indice_fiado = indice
            break

    if fila_fiado is None:
        return {"ok": False, "error": "No se encontró ese fiado."}

    estado = fila_fiado[6].strip().upper()
    if estado != "ACTIVO":
        return {"ok": False, "error": "Ese fiado ya está saldado."}

    cliente = fila_fiado[2].strip()
    total = round(a_numero(fila_fiado[4]), 2)
    pagado = round(a_numero(fila_fiado[5]), 2)
    restante = round(total - pagado, 2)

    if monto > restante + 0.005:
        return {
            "ok": False,
            "error": f"El abono (${monto:.2f}) excede lo que falta (${restante:.2f})."
        }

    nuevo_pagado = round(pagado + monto, 2)
    nuevo_restante = round(total - nuevo_pagado, 2)
    nuevo_estado = "SALDADO" if nuevo_restante <= 0.005 else "ACTIVO"

    # Columnas F (Pagado) y G (Estado) de esa fila, en una sola llamada
    hoja_fiados.update(
        range_name=f"F{indice_fiado}:G{indice_fiado}",
        values=[[nuevo_pagado, nuevo_estado]]
    )

    ahora = datetime.now(ZONA_HORARIA)
    hoja_abonos.append_row([
        ahora.strftime("%d/%m/%Y %H:%M:%S"),
        id_fiado,
        cliente,
        monto,
        vendedor
    ])

    restar_deuda(cliente, monto)

    return {
        "ok": True,
        "cliente": cliente,
        "monto": monto,
        "total": total,
        "pagado": nuevo_pagado,
        "restante": nuevo_restante,
        "estado": nuevo_estado
    }

# ==========================================
# 1.6 VERIFICADOR DE DUPLICADOS
# ==========================================

def fecha_de_hoy_texto():
    return datetime.now(ZONA_HORARIA).strftime("%d/%m/%Y")


def es_de_hoy(fecha_texto):
    return str(fecha_texto).strip().startswith(fecha_de_hoy_texto())


def _fila_a_duplicado(fila, col_cliente, col_fecha, col_garrafones, col_total, col_vendedor):
    try:
        garrafones_hoja = int(float(str(fila[col_garrafones]).replace(",", "") or 0))
    except (ValueError, TypeError):
        garrafones_hoja = 0

    try:
        total_hoja = a_numero(fila[col_total])
    except (ValueError, TypeError):
        total_hoja = 0.0

    return {
        "cliente": fila[col_cliente].strip(),
        "fecha": fila[col_fecha].strip(),
        "garrafones": garrafones_hoja,
        "total": total_hoja,
        "vendedor": fila[col_vendedor].strip() if len(fila) > col_vendedor else "",
    }


def buscar_duplicado_venta(cliente):
    objetivo = normalizar_nombre(cliente)

    for fila in hoja.get_all_values()[1:]:
        fila = list(fila) + [""] * 6

        # Solo registros de hoy
        if not es_de_hoy(fila[0]):
            continue

        # Mismo cliente (normalizado)
        if normalizar_nombre(fila[1]) != objetivo:
            continue

        return _fila_a_duplicado(fila, 1, 0, 2, 3, 4)

    return None


def buscar_duplicado_fiado(cliente):
    objetivo = normalizar_nombre(cliente)

    for fila in hoja_fiados.get_all_values()[1:]:
        fila = list(fila) + [""] * 8

        # Solo registros de hoy
        if not es_de_hoy(fila[1]):
            continue

        # Mismo cliente (normalizado)
        if normalizar_nombre(fila[2]) != objetivo:
            continue

        return _fila_a_duplicado(fila, 2, 1, 3, 4, 7)

    return None


def buscar_duplicado(cliente, garrafones=None, total=None, es_fiado=False):
    if es_fiado:
        return buscar_duplicado_fiado(cliente)
    return buscar_duplicado_venta(cliente)


def texto_duplicado(duplicado, es_fiado):
    tipo = "fiado" if es_fiado else "venta"

    return (
        f"⚠️ Este {tipo} ya ha sido registrado\n\n"
        f"Cliente: {duplicado['cliente']}\n"
        f"Garrafones: {duplicado['garrafones']}\n"
        f"Total: ${duplicado['total']:.2f}\n"
        f"Fecha: {duplicado['fecha']}\n"
        f"Vendedor: {duplicado['vendedor']}\n\n"
        f"¿Estás seguro de registrar otro {tipo}?"
    )

# ==========================================
# 1.6.1 BOTÓN DE EDITAR TEMPORAL (10 MINUTOS)
# ==========================================

MINUTOS_BOTON_EDITAR = 10


def quitar_boton_editar(chat_id, message_id):
    url = f"https://api.telegram.org/bot{TOKEN_TELEGRAM}/editMessageReplyMarkup"

    datos = json.dumps({
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_markup": {"inline_keyboard": []}
    }).encode("utf-8")

    try:
        peticion = urllib.request.Request(
            url,
            data=datos,
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(peticion, timeout=15) as respuesta:
            respuesta.read()
    except Exception as e:
        print(f"No se pudo quitar el botón de edición: {e}")


def programar_quitar_boton(chat_id, message_id):
    temporizador = threading.Timer(
        MINUTOS_BOTON_EDITAR * 60,
        quitar_boton_editar,
        args=(chat_id, message_id)
    )
    temporizador.daemon = True
    temporizador.start()

async def guardar_venta_o_fiado(
    mensaje,
    cantidad,
    nombre_cliente,
    total,
    nombre_vendedor,
    es_fiado
):
    # Generar fecha e ID de la venta
    fecha_venta = datetime.now(ZONA_HORARIA)
    fecha_texto = fecha_venta.strftime("%d/%m/%Y %H:%M:%S")
    id_venta = generar_id_venta(fecha_venta)

    # Guardar la venta en Google Sheets
    hoja.append_row([
        fecha_texto,
        nombre_cliente,
        cantidad,
        total,
        nombre_vendedor,
        id_venta
    ])

    if es_fiado:
        try:
            crear_fiado(
                id_venta,
                fecha_texto,
                nombre_cliente,
                cantidad,
                total,
                nombre_vendedor
            )
        except Exception as e:
            print(f"Error al crear fiado: {e}")
            await mensaje.reply_text(
                "❌ No se pudo guardar el fiado. La venta sí quedó registrada.\n"
                "Avisa al administrador."
            )
            return

        enviado = await mensaje.reply_text(
            "💳 ¡Fiado registrado!",
            reply_markup=teclado_editar(id_venta)
        )
    else:
        enviado = await mensaje.reply_text(
            "✅ ¡Venta registrada!",
            reply_markup=teclado_editar(id_venta)
        )

    programar_quitar_boton(enviado.chat_id, enviado.message_id)

# ==========================================
# 1.7 EDITAR REGISTRO
# ==========================================

def buscar_fila_por_id(worksheet, id_registro, columna_id):
    filas = worksheet.get_all_values()

    for indice, fila in enumerate(filas[1:], start=2):
        if (
            len(fila) >= columna_id
            and fila[columna_id - 1].strip() == str(id_registro).strip()
        ):
            return indice

    return None


def leer_registro(id_registro):
    fila_ventas = buscar_fila_por_id(hoja, id_registro, 6)
    fila_fiados = buscar_fila_por_id(hoja_fiados, id_registro, 1)

    if not fila_ventas and not fila_fiados:
        return None

    if fila_fiados:
        fila = list(hoja_fiados.row_values(fila_fiados))
        fila = fila + [""] * (8 - len(fila))

        return {
            "id": id_registro,
            "tipo": "fiado",
            "fila_ventas": fila_ventas,
            "fila_fiados": fila_fiados,
            "fecha": fila[1].strip(),
            "cliente": fila[2].strip(),
            "garrafones": int(a_numero(fila[3])),
            "total": round(a_numero(fila[4]), 2),
            "pagado": round(a_numero(fila[5]), 2),
            "estado": fila[6].strip().upper(),
            "vendedor": fila[7].strip(),
        }

    fila = list(hoja.row_values(fila_ventas))
    fila = fila + [""] * (6 - len(fila))

    return {
        "id": id_registro,
        "tipo": "venta",
        "fila_ventas": fila_ventas,
        "fila_fiados": None,
        "fecha": fila[0].strip(),
        "cliente": fila[1].strip(),
        "garrafones": int(a_numero(fila[2])),
        "total": round(a_numero(fila[3]), 2),
        "pagado": 0.0,
        "estado": "",
        "vendedor": fila[4].strip(),
    }


def teclado_editar(id_registro):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "✏️ Editar",
            callback_data=f"editar:{id_registro}"
        )
    ]])


def teclado_edicion(id_registro):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "Garrafones",
                callback_data=f"editar_campo:garrafones:{id_registro}"
            ),
            InlineKeyboardButton(
                "Total",
                callback_data=f"editar_campo:total:{id_registro}"
            ),
        ],
        [
            InlineKeyboardButton(
                "Cliente",
                callback_data=f"editar_campo:cliente:{id_registro}"
            ),
            InlineKeyboardButton(
                "❌ Cancelar",
                callback_data=f"editar_cancelar:{id_registro}"
            ),
        ],
    ])


def actualizar_registro(id_registro, campo, valor_nuevo):
    datos = leer_registro(id_registro)

    if not datos:
        return {"ok": False, "error": "No se encontró ese registro."}

    campo = str(campo).strip().lower()

    # ---------- Garrafones ----------
    if campo == "garrafones":
        try:
            valor = int(str(valor_nuevo).strip())
        except ValueError:
            return {"ok": False, "error": "Escribe un número entero de garrafones."}

        if valor <= 0:
            return {"ok": False, "error": "Los garrafones deben ser mayores a 0."}

        hoja.update_cell(datos["fila_ventas"], 3, valor)

        if datos["fila_fiados"]:
            hoja_fiados.update_cell(datos["fila_fiados"], 4, valor)

        return {"ok": True, "datos": leer_registro(id_registro)}

    # ---------- Total ----------
    if campo == "total":
        limpio = str(valor_nuevo).replace("$", "").replace(",", "").strip()

        try:
            valor = round(float(limpio), 2)
        except ValueError:
            return {"ok": False, "error": "Escribe un total válido. Ejemplo: 100 o 100.50"}

        if valor < 0:
            return {"ok": False, "error": "El total no puede ser negativo."}

        if datos["tipo"] == "fiado":
            if valor <= 0:
                return {"ok": False, "error": "El total de un fiado debe ser mayor a $0."}

            if valor < datos["pagado"] - 0.005:
                return {
                    "ok": False,
                    "error": (
                        "El total no puede ser menor a lo ya abonado "
                        f"(${datos['pagado']:.2f})."
                    )
                }

        hoja.update_cell(datos["fila_ventas"], 4, valor)

        if datos["fila_fiados"]:
            hoja_fiados.update_cell(datos["fila_fiados"], 5, valor)

            diferencia = round(valor - datos["total"], 2)

            if diferencia > 0.005:
                sumar_deuda(datos["cliente"], diferencia)
            elif diferencia < -0.005:
                restar_deuda(datos["cliente"], -diferencia)

            restante = round(valor - datos["pagado"], 2)
            nuevo_estado = "SALDADO" if restante <= 0.005 else "ACTIVO"

            if nuevo_estado != datos["estado"]:
                hoja_fiados.update_cell(datos["fila_fiados"], 7, nuevo_estado)

        return {"ok": True, "datos": leer_registro(id_registro)}

    # ---------- Cliente ----------
    if campo == "cliente":
        nuevo = " ".join(str(valor_nuevo).strip().split())

        if not nuevo:
            return {"ok": False, "error": "Escribe el nombre del cliente."}

        if normalizar_nombre(nuevo) == normalizar_nombre(datos["cliente"]):
            return {"ok": False, "error": "Ese es el mismo nombre que ya tiene."}

        restante = round(datos["total"] - datos["pagado"], 2)

        hoja.update_cell(datos["fila_ventas"], 2, nuevo)

        if datos["fila_fiados"]:
            hoja_fiados.update_cell(datos["fila_fiados"], 3, nuevo)

            if datos["estado"] == "ACTIVO" and restante > 0.005:
                restar_deuda(datos["cliente"], restante)
                sumar_deuda(nuevo, restante)

            filas_abonos = hoja_abonos.get_all_values()

            for indice, fila in enumerate(filas_abonos[1:], start=2):
                if len(fila) > 1 and fila[1].strip() == str(id_registro).strip():
                    hoja_abonos.update_cell(indice, 3, nuevo)

        return {"ok": True, "datos": leer_registro(id_registro)}

    return {"ok": False, "error": "Campo desconocido."}

# ==========================================
# 2. CONFIGURACIÓN DEL BOT
# ==========================================

TOKEN_TELEGRAM = os.getenv("TOKEN_TELEGRAM")

if not TOKEN_TELEGRAM:
    raise RuntimeError(
        "Falta configurar TOKEN_TELEGRAM en Render."
    )

URL_RENDER = os.getenv("RENDER_EXTERNAL_URL")

if not URL_RENDER:
    raise RuntimeError(
        "No se encontró RENDER_EXTERNAL_URL en Render."
    )

PUERTO = int(os.getenv("PORT", "10000"))

# ==========================================
# AUTO-PING PARA EVITAR QUE RENDER SE DUERMA
# ==========================================

def mantener_despierto():
    """Hace una petición HTTP a sí mismo y manda el estatus a la consola de Render."""
    url_render = os.getenv("RENDER_EXTERNAL_URL")
    if not url_render:
        return
    
    while True:
        try:
            # NOTA: Recuerda que esto está en 30 para tus pruebas, 
            # luego cámbialo a 600 para producción (10 minutos).
            time.sleep(30)  
            
            req = urllib.request.Request(
                url_render,
                headers={"User-Agent": "AutoPing-KeepAlive"}
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                print(f"Auto-ping exitoso. Código: {response.status}", flush=True)
                
        except urllib.error.HTTPError as e:
            # Captura el 404 u otros códigos HTTP y los imprime en la consola de Render
            print(f"Auto-ping activo (Servidor despierto, respondió con código: {e.code})", flush=True)
            
        except Exception as e:
            # Si hay un error de red real, también lo manda a la consola
            print(f"Aviso de ping / Despertando: {e}", flush=True)

# ==========================================
# NOTIFICACIÓN DE INICIO (DESPERTAR)
# ==========================================

async def notificar_despertar(application: Application):
    """Se ejecuta automáticamente cuando el bot se enciende/despierta."""
    if USUARIOS_AUTORIZADOS:
        # Toma el primer usuario autorizado de la lista para enviarle la alerta
        admin_id = list(USUARIOS_AUTORIZADOS)[0]
        try: 
            await application.bot.send_message(
                chat_id=admin_id,
                text="🟢 **¡El bot se ha despertado y está en línea!**\n\nListo para recibir operaciones."
            )
            print("Notificación de encendido enviada con éxito.")
        except Exception as e:
            print(f"No se pudo enviar la notificación de inicio: {e}")

# ==========================================
# FUNCION QUE COMPRUEBA LOS PERMISOS
# ==========================================

async def controlar_acceso(update: Update, context: ContextTypes.DEFAULT_TYPE):
    usuario = update.effective_user

    if usuario and usuario.id not in USUARIOS_AUTORIZADOS:
        if update.effective_message:
            await update.effective_message.reply_text(
                "⛔ No tienes autorización para utilizar MiaguaBot."
            )

        from telegram.ext import ApplicationHandlerStop
        raise ApplicationHandlerStop

# ==========================================
# 3. COMANDO /start Y /help
# ==========================================

async def send_welcome(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    teclado = [
        ["Registrar Venta", "Registrar Fiado"],
        ["Consultar Ventas", "Consultar Fiados"],
        ["Pedidos", "Registrar Pedido"],
        ["Corte del Día", "Corte de otro día"],
    ]

    teclado = [
        ["Registrar Pedido", "Registrar Fiado"],
        ["Registrar Venta", "Pedídos"],
        ["Consultar Ventas", "Consultar Fiados"],
        ["Corte del Día", "Corte de otro día"],
    ]

    menu = ReplyKeyboardMarkup(
        teclado,
        resize_keyboard=True
    )

    await update.effective_message.reply_text(
        "Bienvenido al bot de Miagua\n\n"
        "¿Qué deseas hacer?",
        reply_markup=menu
    )


# ==========================================
# 4. COMANDO /hola
# ==========================================

async def send_hola(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    await update.effective_message.reply_text(
        "¡Hola! ¿Cómo estás?"
    )

# ==========================================
# * CONSULTAR VENTAS
# ==========================================

async def consultar_ventas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message

    # Obtener todas las ventas de Google Sheets
    registros = hoja.get_all_records()

    if not registros:
        await mensaje.reply_text("Todavía no hay ventas registradas.")
        return

    # 1. Obtener la fecha actual respetando la zona horaria de CDMX
    ahora_cdmx = datetime.now(ZONA_HORARIA)

    # 2. Formatear la fecha. 
    # Asegúrate de que el formato coincida con cómo guardas la fecha en tu Google Sheet:
    # Si se guarda con barras (ej. "07/11/2026"), usa "%d/%m/%Y"
    # Si se guarda con guiones (ej. "07-11-2026"), usa "%d-%m-%Y"
    hoy_str = ahora_cdmx.strftime("%d/%m/%Y")

    # 3. Filtrar registros que comiencen con la fecha de hoy en CDMX
    ventas_hoy = [v for v in registros if str(v.get("Fecha", "")).startswith(hoy_str)]

    if not ventas_hoy:
        await mensaje.reply_text(f"No hay ventas registradas el día de hoy ({hoy_str}).")
        return

    # Invertir para mostrar las más recientes primero
    ventas_hoy.reverse()

    respuesta = f"📋 VENTAS DE HOY ({hoy_str})\n\n"

    for venta in ventas_hoy:
        fecha = venta.get("Fecha", "Sin fecha")
        cliente = venta.get("Cliente", "Sin cliente")
        garrafones = venta.get("Garrafones", 0)
        total = venta.get("Total", 0)

        respuesta += (
            f"📅 Fecha/Hora: {fecha}\n"
            f"👤 Cliente: {cliente}\n"
            f"💧 Garrafones: {garrafones}\n"
            f"💰 Total: ${total}\n"
            f"━━━━━━━━━━━━━━\n"
        )

    await mensaje.reply_text(respuesta)

# ==========================================
# * Corte del Día
# ==========================================

async def corte_del_dia(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    fecha_consulta=None
):
    mensaje = update.effective_message

    # Obtener las ventas registradas en Google Sheets
    registros = hoja.get_all_records()

    # Fecha actual de Puebla / Ciudad de México
    hoy = fecha_consulta or datetime.now(ZONA_HORARIA).date()

    ventas_hoy = []

    for venta in registros:
        fecha_texto = str(venta.get("Fecha", "")).strip()

        try:
            fecha_venta = datetime.strptime(
                fecha_texto,
                "%d/%m/%Y %H:%M:%S"
            ).date()
        except ValueError:
            continue

        if fecha_venta == hoy:
            ventas_hoy.append(venta)

    # Si no hubo ventas hoy
    if not ventas_hoy:
        await mensaje.reply_text(
            "📊 CORTE DEL DÍA\n\n"
            f"📅 Fecha: {hoy.strftime('%d/%m/%Y')}\n\n"
            "No hay ventas registradas durante el día de hoy."
        )
        return

    # Totales generales
    total_garrafones = 0
    total_dinero = 0.0

    # Acumular ventas por vendedor
    desglose_vendedores = {}

    for venta in ventas_hoy:
        cantidad = int(venta.get("Garrafones", 0) or 0)
        dinero = float(venta.get("Total", 0) or 0)
        nombre_vendedor = str(
            venta.get("Vendedor", "")
        ).strip()

        # Evitar dejar ventas sin identificar
        if not nombre_vendedor:
            nombre_vendedor = "Sin vendedor asignado"

        total_garrafones += cantidad
        total_dinero += dinero

        if nombre_vendedor not in desglose_vendedores:
            desglose_vendedores[nombre_vendedor] = {
                "garrafones": 0,
                "dinero": 0.0
            }

        desglose_vendedores[nombre_vendedor]["garrafones"] += cantidad
        desglose_vendedores[nombre_vendedor]["dinero"] += dinero

    # Construir el mensaje del corte
    respuesta = (
        "📊 CORTE DEL DÍA\n"
        f"📅 Fecha: {hoy.strftime('%d/%m/%Y')}\n\n"
        "💧 TOTAL DE GARRAFONES VENDIDOS\n"
        f"{total_garrafones} garrafones\n\n"
        "💰 TOTAL DE DINERO\n"
        f"${total_dinero:,.2f} MXN\n\n"
        "📋 DESGLOSE POR VENDEDOR\n\n"
    )

    # Ordenar vendedores alfabéticamente
    for nombre, datos in sorted(
        desglose_vendedores.items(),
        key=lambda elemento: elemento[0].casefold()
    ):
        respuesta += (
            f"👤 {nombre}\n"
            f"   💧 Garrafones: {datos['garrafones']}\n"
            f"   💰 Dinero: ${datos['dinero']:,.2f} MXN\n"
            "━━━━━━━━━━━━━━\n"
        )

    # Total final
    respuesta += (
        "🔹 TOTAL\n"
        f"💧 Garrafones: {total_garrafones}\n"
        f"💰 Dinero: ${total_dinero:,.2f} MXN"
    )

    await mensaje.reply_text(respuesta)

# ==========================================
# * CORTES DE OTRO DÍA
# ==========================================

async def solicitar_corte_fecha(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    mensaje = update.effective_message

    # Activar el modo de consulta por fecha
    context.user_data["esperando_fecha_corte"] = True

    await mensaje.reply_text(
        "📅 CORTE DE OTRO DÍA\n\n"
        "Escribe la fecha que deseas consultar "
        "en el formato DD/MM/AAAA.\n\n"
        "Ejemplo: 10/10/2026"
    )

# ==========================================
# 5. PROCESAMIENTO DE MENSAJES
# ==========================================

async def manejar_texto(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    mensaje = update.effective_message
    texto = mensaje.text.strip()

    # Si el vendedor pulsa un botón del menú, se cancelan los modos temporales
    if texto in BOTONES_MENU:
        context.user_data["esperando_venta"] = False
        context.user_data["esperando_fiado"] = False
        context.user_data["esperando_abono"] = False
        context.user_data["esperando_fecha_corte"] = False
        context.user_data["esperando_pedido"] = False
        context.user_data["pendiente_confirmacion"] = None
        context.user_data["editando"] = None
        context.user_data["esperando_entrega"] = None

    # Si el usuario está seleccionando una fecha para el corte
    if (
        context.user_data.get("esperando_fecha_corte")
        and texto not in BOTONES_MENU
    ):

        try:
            fecha_consulta = datetime.strptime(
                texto,
                "%d/%m/%Y"
            ).date()

        except ValueError:
            await mensaje.reply_text(
                "Fecha incorrecta.\n\n"
                "Usa el formato DD/MM/AAAA.\n"
                "Ejemplo: 10/10/2026"
            )
            return

        # Desactivar el modo de selección de fecha
        context.user_data["esperando_fecha_corte"] = False

        # Generar el corte de la fecha elegida
        await corte_del_dia(
            update,
            context,
            fecha_consulta
        )
        return

    # Si el usuario está escribiendo el monto de un abono
    if context.user_data.get("esperando_abono"):

        if texto in BOTONES_MENU:
            context.user_data["esperando_abono"] = False
            # cae al flujo normal del menú

        else:
            try:
                monto = float(
                    texto.replace("$", "").replace(",", "").strip()
                )
            except ValueError:
                await mensaje.reply_text(
                    "Monto inválido.\n\n"
                    "Escribe solo el número. Ejemplo: 15 o 15.50"
                )
                return

            usuario = update.effective_user
            nombre_vendedor = VENDEDORES.get(usuario.id) if usuario else None

            if not nombre_vendedor:
                await mensaje.reply_text(
                    "No tienes un vendedor asignado. "
                    "Contacta al administrador."
                )
                return

            id_fiado = context.user_data["esperando_abono"]
            resultado = registrar_abono(id_fiado, monto, nombre_vendedor)
            context.user_data["esperando_abono"] = False

            if not resultado["ok"]:
                await mensaje.reply_text(f"❌ {resultado['error']}")
                return

            respuesta = (
                "✅ Abono registrado\n\n"
                f"Cliente: {resultado['cliente']}\n"
                f"Abono: ${resultado['monto']:.2f}\n"
                f"Pagado: ${resultado['pagado']:.2f} de ${resultado['total']:.2f}\n"
                f"Restante: ${resultado['restante']:.2f}\n"
                f"Estado: {resultado['estado']}"
            )

            if resultado["estado"] == "SALDADO":
                respuesta += "\n\n🎉 El fiado quedó SALDADO."

            await mensaje.reply_text(respuesta)
            return

    # Si el usuario está capturando la entrega de un pedido
    if context.user_data.get("esperando_entrega"):
        entrega = context.user_data["esperando_entrega"]

        if entrega["paso"] == "garrafones":
            try:
                cantidad = int(str(texto).strip())
            except ValueError:
                cantidad = None

            if cantidad is None or cantidad <= 0:
                await mensaje.reply_text(
                    "❌ Escribe un número entero mayor a 0."
                )
                return

            entrega["garrafones"] = cantidad
            entrega["paso"] = "total"

            await mensaje.reply_text("💲 ?")
            return

        # Paso del total
        limpio = str(texto).replace("$", "").replace(",", "").strip()

        try:
            total = round(float(limpio), 2)
        except ValueError:
            total = None

        if total is None or total < 0:
            await mensaje.reply_text(
                "❌ Escribe un total válido. Ejemplo: 100 o 100.50"
            )
            return

        resultado = registrar_entrega_pedido(
            entrega["id"],
            entrega["garrafones"],
            total,
            entrega["vendedor"]
        )

        context.user_data["esperando_entrega"] = None

        if resultado["ok"]:
            await mensaje.reply_text("✅ VENTA REGISTRADA")
        else:
            await mensaje.reply_text(f"⚠️ {resultado['error']}")

        # Redibujar la lista de pendientes en el mensaje donde se pulsó el botón
        bloques = bloques_pedidos_pendientes()
        primer_texto, primer_teclado = bloques[0]

        try:
            await context.bot.edit_message_text(
                chat_id=entrega["chat_id"],
                message_id=entrega["message_id"],
                text=primer_texto,
                reply_markup=primer_teclado
            )
        except Exception as e:
            print(f"No se pudo actualizar la lista de pedidos: {e}")

        for texto_bloque, teclado in bloques[1:]:
            await context.bot.send_message(
                chat_id=entrega["chat_id"],
                text=texto_bloque,
                reply_markup=teclado
            )
        return

    # Si el usuario está registrando un pedido
    if context.user_data.get("esperando_pedido"):
        cliente = " ".join(texto.split())

        if not cliente:
            await mensaje.reply_text("Escribe el nombre del cliente.")
            return

        usuario = update.effective_user

        if not usuario or usuario.id not in VENDEDORES:
            context.user_data["esperando_pedido"] = False
            await mensaje.reply_text(
                "No tienes un vendedor asignado. "
                "Contacta al administrador."
            )
            return

        nombre_vendedor = VENDEDORES[usuario.id]
        resultado = crear_pedido(cliente, nombre_vendedor)
        context.user_data["esperando_pedido"] = False

        if not resultado["ok"]:
            await mensaje.reply_text(f"❌ {resultado['error']}")
            return

        await mensaje.reply_text(
            "📦 ¡Pedido registrado!"
        )
        return

        # Si el usuario está corrigiendo un registro
    if context.user_data.get("editando"):
        edicion = context.user_data["editando"]

        # Paso 1: se acaba de escribir la cantidad de garrafones
        if edicion["campo"] == "garrafones":
            try:
                valor = int(str(texto).strip())
            except ValueError:
                valor = None

            if valor is None or valor <= 0:
                await mensaje.reply_text(
                    "❌ Escribe un número entero de garrafones mayor a 0."
                )
                return

            edicion["garrafones_nuevo"] = valor
            edicion["campo"] = "total"

            await mensaje.reply_text("Escribe el total nuevo.")
            return

        # Paso 2: venía de garrafones, ahora se pide el total
        if "garrafones_nuevo" in edicion:
            resultado_total = actualizar_registro(
                edicion["id"],
                "total",
                texto
            )

            if not resultado_total["ok"]:
                await mensaje.reply_text(
                    f"❌ {resultado_total['error']}\n\n"
                    "Escribe otro total o pulsa un botón del menú para cancelar."
                )
                return

            actualizar_registro(
                edicion["id"],
                "garrafones",
                edicion["garrafones_nuevo"]
            )

            context.user_data["editando"] = None

            await mensaje.reply_text("✅ Edición guardada")
            return

        # Edición directa de cliente o total
        resultado = actualizar_registro(
            edicion["id"],
            edicion["campo"],
            texto
        )

        if not resultado["ok"]:
            await mensaje.reply_text(
                f"❌ {resultado['error']}\n\n"
                "Escribe otro valor o pulsa un botón del menú para cancelar."
            )
            return

        context.user_data["editando"] = None

        await mensaje.reply_text("✅ Edición guardada")
        return

    # Si el usuario está registrando una venta o un fiado
    if (
        context.user_data.get("esperando_venta")
        or context.user_data.get("esperando_fiado")
    ):
        es_fiado = bool(context.user_data.get("esperando_fiado"))

        try:
            cantidad_texto, resto = texto.split(maxsplit=1)
            nombre_cliente, total_texto = resto.rsplit(maxsplit=1)

        except ValueError:
            await mensaje.reply_text(
                "Formato incorrecto.\n\n"
                "Escribe:\n"
                "Garrafones Nombre del cliente Total\n\n"
            )
            return

        try:
            cantidad = int(cantidad_texto)
            total = float(total_texto)

            if cantidad <= 0 or total < 0:
                raise ValueError

        except ValueError:
            await mensaje.reply_text(
                "La cantidad debe ser un entero positivo "
                "y el total debe ser un número válido.\n\n"
                "Ejemplo:\n"
                "5 Juan Pérez 100"
            )
            return

        if es_fiado and total <= 0:
            await mensaje.reply_text("El total del fiado debe ser mayor a $0.")
            return

        usuario = update.effective_user

        if not usuario or usuario.id not in VENDEDORES:
            await mensaje.reply_text(
                "No tienes un vendedor asignado. "
                "Contacta al administrador."
            )
            return

        nombre_vendedor = VENDEDORES[usuario.id]

        context.user_data["esperando_venta"] = False
        context.user_data["esperando_fiado"] = False

        # ---- Verificador de duplicados del día ----
        duplicado = buscar_duplicado(nombre_cliente, cantidad, total, es_fiado)

        if duplicado:
            context.user_data["pendiente_confirmacion"] = {
                "cantidad": cantidad,
                "cliente": nombre_cliente,
                "total": total,
                "es_fiado": es_fiado,
            }

            await mensaje.reply_text(
                texto_duplicado(duplicado, es_fiado),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ Sí, registrar", callback_data="duplicado_si"),
                    InlineKeyboardButton("❌ No, cancelar", callback_data="duplicado_no"),
                ]])
            )
            return

        # No hay duplicado: guardar directo
        await guardar_venta_o_fiado(
            mensaje,
            cantidad,
            nombre_cliente,
            total,
            nombre_vendedor,
            es_fiado
        )
        return

    # Selección de Registrar Venta
    if texto == "Registrar Venta":
        context.user_data["esperando_venta"] = True
        context.user_data["esperando_fiado"] = False
        context.user_data["pendiente_confirmacion"] = None

        await mensaje.reply_text("Registra una venta")
        return

    # Selección de Registrar Fiado
    if texto == "Registrar Fiado":
        context.user_data["esperando_fiado"] = True
        context.user_data["esperando_venta"] = False
        context.user_data["pendiente_confirmacion"] = None

        await mensaje.reply_text("Registra un fiado")
        return

    # Selección de Consultar Ventas    
    if texto == "Consultar Ventas":
        await consultar_ventas(update, context)
        return

    # Selección de Corte del Día
    if texto == "Corte del Día":
        context.user_data["esperando_fecha_corte"] = False
        await corte_del_dia(update, context)
        return

    if texto == "Corte de otro día":
        await solicitar_corte_fecha(update, context)
        return

    if texto == "Consultar Fiados":
        await menu_fiados(update, context)
        return

    if texto == "Pedidos":
        await menu_pedidos(update, context)
        return

    if texto == "Registrar Pedido":
        usuario = update.effective_user

        if not usuario or usuario.id not in VENDEDORES:
            await mensaje.reply_text(
                "⛔ Solo los vendedores autorizados pueden registrar pedidos."
            )
            return

        context.user_data["esperando_pedido"] = True

        await mensaje.reply_text(
            "📦 REGISTRAR PEDIDO\n\n"
            "Escribe el nombre del cliente."
        )
        return

# ==========================================
# 5.5 BOTONES INLINE (CALLBACKS)
# ==========================================

async def manejar_boton(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    query = update.callback_query
    if not query:
        return

    # Con esto se quita el "relojito" del botón en Telegram
    await query.answer()

    data = query.data or ""

    # Cualquier botón cancela una captura de entrega en curso
    context.user_data["esperando_entrega"] = None

    # ---------- Botón-etiqueta de la pantalla de ordenar ----------
    if data == "orden_noop":
        return

    # ---------- Abrir pantalla de ordenar ----------
    if data == "pedidos_ordenar":
        pantalla = pantalla_ordenar_pedidos()

        if not pantalla:
            await query.edit_message_text(
                "🔀 No hay pedidos pendientes para ordenar.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "⬅️ Volver a pendientes",
                        callback_data="pedidos_pendientes"
                    )
                ]])
            )
            return

        texto_pantalla, teclado_pantalla = pantalla

        await query.edit_message_text(
            texto_pantalla,
            reply_markup=teclado_pantalla
        )
        return

    # ---------- Mover pedido arriba / abajo ----------
    if data.startswith("pedido_subir:") or data.startswith("pedido_bajar:"):
        id_pedido = data.split(":", 1)[1]

        if data.startswith("pedido_subir:"):
            direccion = "arriba"
        else:
            direccion = "abajo"

        resultado = mover_pedido(id_pedido, direccion)

        if not resultado["ok"]:
            await query.message.reply_text(f"⚠️ {resultado['error']}")

        pantalla = pantalla_ordenar_pedidos()

        if not pantalla:
            await query.edit_message_text(
                "🔀 No hay pedidos pendientes para ordenar.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "⬅️ Volver a pendientes",
                        callback_data="pedidos_pendientes"
                    )
                ]])
            )
            return

        texto_pantalla, teclado_pantalla = pantalla

        await query.edit_message_text(
            texto_pantalla,
            reply_markup=teclado_pantalla
        )
        return

    # ---------- Cancelar edición ----------
    if data.startswith("editar_cancelar:"):
        context.user_data["editando"] = None
        await query.edit_message_text("Edición cancelada.")
        return

    # ---------- Abrir el editor de un registro ----------
    if data.startswith("editar:"):
        id_registro = data.split(":", 1)[1]

        usuario = update.effective_user
        if not usuario or usuario.id not in VENDEDORES:
            await query.edit_message_text("⛔ No tienes un vendedor asignado.")
            return

        datos = leer_registro(id_registro)

        if not datos:
            await query.edit_message_text("No se encontró ese registro.")
            return

        # El botón de editar solo sirve durante los primeros 10 minutos
        try:
            fecha_registro = datetime.strptime(
                datos["fecha"],
                "%d/%m/%Y %H:%M:%S"
            )
            ahora = datetime.now(ZONA_HORARIA).replace(tzinfo=None)
            minutos = (ahora - fecha_registro).total_seconds() / 60
        except ValueError:
            minutos = 0

        if minutos > MINUTOS_BOTON_EDITAR:
            await query.edit_message_text("⏱️ El botón para editar ya expiró.")
            return

        context.user_data["editando"] = None

        await query.edit_message_text(
            "✏️ EDITAR",
            reply_markup=teclado_edicion(id_registro)
        )
        return

    # ---------- Elegir qué campo corregir ----------
    if data.startswith("editar_campo:"):
        _, campo, id_registro = data.split(":", 2)

        usuario = update.effective_user
        if not usuario or usuario.id not in VENDEDORES:
            await query.edit_message_text("⛔ No tienes un vendedor asignado.")
            return

        datos = leer_registro(id_registro)

        if not datos:
            await query.edit_message_text("No se encontró ese registro.")
            return

        context.user_data["editando"] = {
            "id": id_registro,
            "campo": campo
        }

        textos = {
            "garrafones": "Escribe la cantidad nueva.",
            "total": "Escribe el total nuevo.",
            "cliente": "Escribe el cliente nuevo.",
        }

        await query.edit_message_text(
            textos.get(campo, "Escribe el valor nuevo.")
        )
        return

    # ---------- Confirmar / cancelar registro duplicado ----------
    if data in ("duplicado_si", "duplicado_no"):
        pendiente = context.user_data.get("pendiente_confirmacion")
        context.user_data["pendiente_confirmacion"] = None

        if not pendiente:
            await query.edit_message_text("Esa confirmación ya no está vigente.")
            return

        if data == "duplicado_no":
            await query.edit_message_text(
                "❌ Registro cancelado. No se guardó nada."
            )
            return

        usuario = update.effective_user
        if not usuario or usuario.id not in VENDEDORES:
            await query.edit_message_text("⛔ No tienes un vendedor asignado.")
            return

        await query.edit_message_text("⏳ Guardando...")

        await guardar_venta_o_fiado(
            query.message,
            pendiente["cantidad"],
            pendiente["cliente"],
            pendiente["total"],
            VENDEDORES[usuario.id],
            pendiente["es_fiado"]
        )
        return

    # ---------- Elegir un fiado y abonar ----------
    if data.startswith("abonar:"):
        id_fiado = data.split(":", 1)[1]

        usuario = update.effective_user
        if not usuario or usuario.id not in VENDEDORES:
            await query.edit_message_text("⛔ No tienes un vendedor asignado.")
            return

        fiado = next((f for f in leer_fiados() if f["id"] == id_fiado), None)

        if not fiado:
            await query.edit_message_text("No se encontró ese fiado.")
            return

        if fiado["estado"] != "ACTIVO":
            await query.edit_message_text("Ese fiado ya está saldado.")
            return

        restante = fiado["total"] - fiado["pagado"]
        context.user_data["esperando_abono"] = id_fiado

        await query.edit_message_text(
            "💳 ABONO A FIADO\n\n"
            f"Cliente: {fiado['cliente']}\n"
            f"Total: ${fiado['total']:.2f}\n"
            f"Pagado: ${fiado['pagado']:.2f}\n"
            f"Restante: ${restante:.2f}\n\n"
            "Escribe el monto del abono.\n"
            "Ejemplo: 15 o 15.50"
        )
        return

    # ---------- Historial completo ----------
    if data == "fiados_historial":
        boton_volver = InlineKeyboardMarkup([[
            InlineKeyboardButton("⬅️ Volver a activos", callback_data="fiados_activos")
        ]])

        fiados = leer_fiados()

        if not fiados:
            await query.edit_message_text(
                "📜 HISTORIAL DE FIADOS\n\nTodavía no hay fiados registrados.",
                reply_markup=boton_volver
            )
            return

        partes = partir_texto(texto_historial(fiados))
        await query.edit_message_text(partes[0], reply_markup=boton_volver)

        for parte in partes[1:]:
            await query.message.reply_text(parte)

        return

    # ---------- Volver a activos ----------
    if data == "fiados_activos":
        bloques = bloques_fiados_activos()
        primer_texto, primer_teclado = bloques[0]

        await query.edit_message_text(primer_texto, reply_markup=primer_teclado)

        for texto_bloque, teclado in bloques[1:]:
            await query.message.reply_text(texto_bloque, reply_markup=teclado)

        return

        # ---------- Cancelar entrega ----------
    if data == "entrega_cancelar":
        await query.edit_message_text("❌ Entrega cancelada.")
        return

    # ---------- Iniciar entrega de un pedido ----------
    if data.startswith("pedido_entregado:"):
        id_pedido = data.split(":", 1)[1]

        usuario = update.effective_user
        if not usuario or usuario.id not in VENDEDORES:
            await query.message.reply_text(
                "⛔ Solo los vendedores autorizados pueden entregar pedidos."
            )
            return

        pedido = next(
            (p for p in leer_pedidos() if p["id"] == id_pedido.strip()),
            None
        )

        if not pedido:
            await query.message.reply_text("⚠️ No se encontró ese pedido.")
            return

        if pedido["estado"] != "PENDIENTE":
            await query.message.reply_text(
                "⚠️ Ese pedido ya fue marcado como entregado."
            )
            return

        context.user_data["esperando_venta"] = False
        context.user_data["esperando_fiado"] = False
        context.user_data["esperando_abono"] = False
        context.user_data["esperando_fecha_corte"] = False
        context.user_data["esperando_pedido"] = False
        context.user_data["pendiente_confirmacion"] = None
        context.user_data["editando"] = None

        context.user_data["esperando_entrega"] = {
            "id": pedido["id"],
            "cliente": pedido["cliente"],
            "paso": "garrafones",
            "garrafones": None,
            "vendedor": VENDEDORES[usuario.id],
            "chat_id": query.message.chat_id,
            "message_id": query.message.message_id,
        }

        await query.message.reply_text(
            "💧 ?",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    "❌ Cancelar",
                    callback_data="entrega_cancelar"
                )
            ]])
        )
        return

    # ---------- Volver a pendientes ----------
    if data == "pedidos_pendientes":
        bloques = bloques_pedidos_pendientes()
        primer_texto, primer_teclado = bloques[0]

        await query.edit_message_text(primer_texto, reply_markup=primer_teclado)

        for texto_bloque, teclado in bloques[1:]:
            await query.message.reply_text(texto_bloque, reply_markup=teclado)
        return

# ==========================================
# 5.6 MENÚ DE FIADOS
# ==========================================

BOTONES_MENU = {
    "Registrar Venta",
    "Registrar Fiado",
    "Consultar Ventas",
    "Consultar Fiados",
    "Pedidos",
    "Registrar Pedido",
    "Corte del Día",
    "Corte de otro día"
}

def leer_fiados():
    filas = hoja_fiados.get_all_values()
    fiados = []

    for fila in filas[1:]:
        fila = list(fila) + [""] * (8 - len(fila))
        if not fila[0].strip():
            continue

        fiados.append({
            "id": fila[0].strip(),
            "fecha": fila[1].strip(),
            "cliente": fila[2].strip(),
            "garrafones": fila[3].strip(),
            "total": a_numero(fila[4]),
            "pagado": a_numero(fila[5]),
            "estado": fila[6].strip().upper() or "ACTIVO",
            "vendedor": fila[7].strip(),
        })

    return fiados

def texto_lista_fiados(fiados):
    lineas = []

    for fiado in fiados:
        restante = fiado["total"] - fiado["pagado"]
        lineas.append(
            f"🆔 {fiado['id']}\n"
            f"👤 {fiado['cliente']}\n"
            f"   💧 {fiado['garrafones']} garrafones\n"
            f"   💰 Total: ${fiado['total']:.2f}\n"
            f"   ✅ Pagado: ${fiado['pagado']:.2f}\n"
            f"   ⏳ Restante: ${restante:.2f}\n"
            f"   📅 {fiado['fecha']} · {fiado['vendedor']}\n"
            "━━━━━━━━━━━━━━"
        )

    return "\n".join(lineas)

def etiqueta_fiado(fiado):
    restante = fiado["total"] - fiado["pagado"]
    return f"{fiado['cliente'][:22]} · ${restante:.2f}"

def teclado_fiados(fiados):
    filas = []

    for fiado in fiados:
        filas.append([
            InlineKeyboardButton(
                etiqueta_fiado(fiado),
                callback_data=f"abonar:{fiado['id']}"
            )
        ])

    filas.append([
        InlineKeyboardButton("📜 Historial", callback_data="fiados_historial")
    ])

    return InlineKeyboardMarkup(filas)


def bloques_fiados_activos():
    """Devuelve [(texto, teclado)] en bloques de 8 para no pasar el límite de Telegram."""
    activos = [f for f in leer_fiados() if f["estado"] == "ACTIVO"]

    if not activos:
        return [(
            "💳 FIADOS\n\nNo hay fiados activos.",
            InlineKeyboardMarkup([[
                InlineKeyboardButton("📜 Historial", callback_data="fiados_historial")
            ]])
        )]

    bloques = []
    tamano = 8

    for inicio in range(0, len(activos), tamano):
        parte = activos[inicio:inicio + tamano]
        titulo = (
            "💳 FIADOS ACTIVOS\n\n"
            if inicio == 0
            else "💳 FIADOS ACTIVOS (continuación)\n\n"
        )
        bloques.append((titulo + texto_lista_fiados(parte), teclado_fiados(parte)))

    return bloques


def texto_historial(fiados):
    lineas = ["📜 HISTORIAL DE FIADOS\n"]

    for fiado in fiados:
        restante = fiado["total"] - fiado["pagado"]
        lineas.append(
            f"🆔 {fiado['id']}\n"
            f"👤 {fiado['cliente']}\n"
            f"   💰 ${fiado['pagado']:.2f} pagado de ${fiado['total']:.2f}\n"
            f"   📌 {fiado['estado']} · restante ${restante:.2f}\n"
            f"   📅 {fiado['fecha']} · {fiado['vendedor']}\n"
            "━━━━━━━━━━━━━━"
        )

    return "\n".join(lineas)


def partir_texto(texto, limite=3500):
    """Parte un texto largo en pedazos para respetar el límite de 4096 de Telegram."""
    partes = []
    actual = ""

    for linea in texto.split("\n"):
        if actual and len(actual) + len(linea) + 1 > limite:
            partes.append(actual)
            actual = linea
        else:
            actual = f"{actual}\n{linea}" if actual else linea

    if actual:
        partes.append(actual)

    return partes


async def menu_fiados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    context.user_data["esperando_abono"] = False

    for texto_bloque, teclado in bloques_fiados_activos():
        await mensaje.reply_text(texto_bloque, reply_markup=teclado)

def leer_pedidos():
    filas = hoja_pedidos.get_all_values()
    pedidos = []

    for indice, fila in enumerate(filas[1:], start=2):
        fila = list(fila) + [""] * (6 - len(fila))
        if not fila[0].strip():
            continue

        try:
            orden = int(float(fila[5].strip()))
        except ValueError:
            orden = 0

        pedidos.append({
            "id": fila[0].strip(),
            "fecha": fila[1].strip(),
            "cliente": fila[2].strip(),
            "estado": fila[3].strip().upper() or "PENDIENTE",
            "vendedor": fila[4].strip(),
            "orden": orden,
            "fila": indice,
        })

    return pedidos


def filtrar_pendientes(pedidos):
    pendientes = []
    vistos = set()

    for pedido in pedidos:
        if pedido["estado"] != "PENDIENTE":
            continue

        clave = normalizar_nombre(pedido["cliente"])
        if clave in vistos:
            continue

        vistos.add(clave)
        pendientes.append(pedido)

    pendientes.sort(key=lambda p: (p["orden"], p["fila"]))

    return pendientes


def pedidos_pendientes_ordenados():
    return filtrar_pendientes(leer_pedidos())

def crear_pedido(cliente, vendedor):
    cliente = " ".join(str(cliente).strip().split())

    if not cliente:
        return {"ok": False, "error": "Escribe el nombre del cliente."}

    objetivo = normalizar_nombre(cliente)
    pedidos = leer_pedidos()

    for pedido in pedidos:
        if (
            pedido["estado"] == "PENDIENTE"
            and normalizar_nombre(pedido["cliente"]) == objetivo
        ):
            return {
                "ok": False,
                "error": "Ya hay un pedido pendiente para ese cliente."
            }

    fecha_pedido = datetime.now(ZONA_HORARIA)
    fecha_texto = fecha_pedido.strftime("%d/%m/%Y %H:%M:%S")
    id_pedido = generar_id_venta(fecha_pedido)

    siguiente_orden = max((p["orden"] for p in pedidos), default=0) + 1

    hoja_pedidos.append_row([
        id_pedido,
        fecha_texto,
        cliente,
        "PENDIENTE",
        vendedor,
        siguiente_orden
    ])

    return {
        "ok": True,
        "id": id_pedido,
        "fecha": fecha_texto,
        "cliente": cliente,
        "estado": "PENDIENTE",
        "vendedor": vendedor
    }

def mover_pedido(id_pedido, direccion):
    todos = leer_pedidos()
    pendientes = filtrar_pendientes(todos)

    indice = next(
        (i for i, p in enumerate(pendientes) if p["id"] == str(id_pedido).strip()),
        None
    )

    if indice is None:
        return {"ok": False, "error": "No se encontró ese pedido."}

    if direccion == "arriba":
        if indice == 0:
            return {"ok": False, "error": "Ese pedido ya está primero."}
        nuevo_indice = indice - 1
    else:
        if indice >= len(pendientes) - 1:
            return {"ok": False, "error": "Ese pedido ya está al final."}
        nuevo_indice = indice + 1

    pendientes[indice], pendientes[nuevo_indice] = (
        pendientes[nuevo_indice],
        pendientes[indice]
    )

    orden_por_fila = {
        pedido["fila"]: posicion
        for posicion, pedido in enumerate(pendientes, start=1)
    }

    ultima_fila = max((p["fila"] for p in todos), default=1)
    valores = []
    siguiente = len(pendientes) + 1

    for fila in range(2, ultima_fila + 1):
        if fila in orden_por_fila:
            valores.append([orden_por_fila[fila]])
        else:
            valores.append([siguiente])
            siguiente += 1

    if valores:
        hoja_pedidos.update(
            range_name=f"F2:F{ultima_fila}",
            values=valores
        )

    return {"ok": True}

def registrar_entrega_pedido(id_pedido, garrafones, total, vendedor):
    pedido = next(
        (p for p in leer_pedidos() if p["id"] == str(id_pedido).strip()),
        None
    )

    if not pedido:
        return {"ok": False, "error": "No se encontró ese pedido."}

    if pedido["estado"] != "PENDIENTE":
        return {
            "ok": False,
            "error": "Ese pedido ya fue marcado como entregado."
        }

    garrafones = int(garrafones)
    total = round(float(total), 2)

    if garrafones <= 0:
        return {"ok": False, "error": "Los garrafones deben ser mayores a 0."}

    if total < 0:
        return {"ok": False, "error": "El total no puede ser negativo."}

    fecha_venta = datetime.now(ZONA_HORARIA)
    fecha_texto = fecha_venta.strftime("%d/%m/%Y %H:%M:%S")
    id_venta = generar_id_venta(fecha_venta)

    try:
        # 1) Marcar el pedido como entregado
        hoja_pedidos.update_cell(pedido["fila"], 4, "ENTREGADO")

        # 2) Registrar la venta del día
        hoja.append_row([
            fecha_texto,
            pedido["cliente"],
            garrafones,
            total,
            vendedor,
            id_venta
        ])
    except Exception as e:
        print(f"Error al registrar entrega: {e}")
        return {
            "ok": False,
            "error": "No se pudo registrar la entrega completa. Avisa al administrador."
        }

    return {
        "ok": True,
        "cliente": pedido["cliente"],
        "garrafones": garrafones,
        "total": total,
        "id_venta": id_venta
    }

def texto_lista_pedidos(pedidos):
    lineas = []

    for pedido in pedidos:
        lineas.append(
            f"👤 {pedido['cliente']}\n"
            f"📅 {pedido['fecha']}\n"
            f"📝 Registrado por: {pedido['vendedor']}\n"
            "━━━━━━━━━━━━━━"
        )

    return "\n".join(lineas)

def etiqueta_pedido(pedido):
    return f"✅ Entregado: {pedido['cliente'][:30]}"

def teclado_pedidos(pedidos):
    filas = []

    for pedido in pedidos:
        filas.append([
            InlineKeyboardButton(
                etiqueta_pedido(pedido),
                callback_data=f"pedido_entregado:{pedido['id']}"
            )
        ])

    if pedidos:
        filas.append([
            InlineKeyboardButton("🔀 Ordenar", callback_data="pedidos_ordenar")
        ])

    if not filas:
        return None

    return InlineKeyboardMarkup(filas)

def bloques_pedidos_pendientes():
    pendientes = pedidos_pendientes_ordenados()

    if not pendientes:
        return [(
            "📦 PEDIDOS PENDIENTES\n\nNo hay pedidos pendientes.",
            teclado_pedidos([])
        )]

    bloques = []
    tamano = 8
    total = len(pendientes)

    for inicio in range(0, total, tamano):
        parte = pendientes[inicio:inicio + tamano]
        titulo = (
            "📦 PEDIDOS PENDIENTES\n\n"
            if inicio == 0
            else "📦 PEDIDOS PENDIENTES (continuación)\n\n"
        )
        bloques.append(
            (
                titulo + texto_lista_pedidos(parte),
                teclado_pedidos(parte)
            )
        )

    return bloques

def texto_ordenar_pedidos(pendientes):
    lineas = ["🔀 ORDENAR PEDIDOS\n"]

    for posicion, pedido in enumerate(pendientes, start=1):
        lineas.append(f"{posicion}. {pedido['cliente']}")

    lineas.append("\nUsa ⬆️ ⬇️ para cambiar el orden.")

    return "\n".join(lineas)


def teclado_ordenar_pedidos(pendientes):
    filas = []
    total = len(pendientes)

    for posicion, pedido in enumerate(pendientes):
        botones = []

        if posicion > 0:
            botones.append(
                InlineKeyboardButton(
                    "⬆️",
                    callback_data=f"pedido_subir:{pedido['id']}"
                )
            )

        if posicion < total - 1:
            botones.append(
                InlineKeyboardButton(
                    "⬇️",
                    callback_data=f"pedido_bajar:{pedido['id']}"
                )
            )

        botones.append(
            InlineKeyboardButton(
                pedido["cliente"],
                callback_data="orden_noop"
            )
        )

        filas.append(botones)

    filas.append([
        InlineKeyboardButton("✅ Listo", callback_data="pedidos_pendientes")
    ])

    return InlineKeyboardMarkup(filas)


def pantalla_ordenar_pedidos():
    pendientes = pedidos_pendientes_ordenados()

    if not pendientes:
        return None

    return (
        texto_ordenar_pedidos(pendientes),
        teclado_ordenar_pedidos(pendientes)
    )

async def menu_pedidos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = update.effective_message
    context.user_data["esperando_pedido"] = False

    for texto_bloque, teclado in bloques_pedidos_pendientes():
        await mensaje.reply_text(texto_bloque, reply_markup=teclado)

# ==========================================
# 5.7 AVISO MATUTINO
# ==========================================

HORA_AVISO_MANANA = 8
HORAS_ANTES_DE_BORRAR_AVISO = 5

ultimo_aviso_manana = None


def resumen_ventas_ayer(ayer):
    cantidad_ventas = 0
    total_garrafones = 0
    total_dinero = 0.0

    for venta in hoja.get_all_records():
        try:
            fecha_venta = datetime.strptime(
                str(venta.get("Fecha", "")).strip(),
                "%d/%m/%Y %H:%M:%S"
            ).date()
        except ValueError:
            continue

        if fecha_venta != ayer:
            continue

        cantidad_ventas += 1
        total_garrafones += int(a_numero(venta.get("Garrafones", 0)))
        total_dinero += a_numero(venta.get("Total", 0))

    return cantidad_ventas, total_garrafones, total_dinero


def texto_aviso_manana():
    ahora = datetime.now(ZONA_HORARIA)
    ayer = (ahora - timedelta(days=1)).date()

    cantidad_ventas, total_garrafones, total_dinero = resumen_ventas_ayer(ayer)

    if cantidad_ventas == 1:
        ventas_texto = "1 venta"
    else:
        ventas_texto = f"{cantidad_ventas} ventas"

    fiados_activos = [
        fiado for fiado in leer_fiados()
        if fiado["estado"] != "SALDADO"
    ]
    saldo_fiados = sum(
        fiado["total"] - fiado["pagado"] for fiado in fiados_activos
    )

    pedidos_pendientes = len(pedidos_pendientes_ordenados())

    return "\n".join([
        "☀️ ¡Buen día!",
        "",
        f"📅 {ahora.strftime('%d/%m/%Y')}",
        (
            f"🧾 Ayer: {ventas_texto} · "
            f"{total_garrafones} 💧 · ${total_dinero:,.2f}"
        ),
        (
            f"💳 Fiados activos: {len(fiados_activos)} · "
            f"${saldo_fiados:,.2f}"
        ),
        f"📦 Pedidos pendientes: {pedidos_pendientes}",
    ])


def enviar_mensaje_telegram(chat_id, texto):
    url = f"https://api.telegram.org/bot{TOKEN_TELEGRAM}/sendMessage"

    datos = json.dumps({
        "chat_id": chat_id,
        "text": texto
    }).encode("utf-8")

    peticion = urllib.request.Request(
        url,
        data=datos,
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(peticion, timeout=15) as respuesta:
        contenido = json.loads(respuesta.read().decode("utf-8"))

    if not contenido.get("ok"):
        raise Exception(
            contenido.get("description", "Telegram rechazó el mensaje.")
        )

    return contenido.get("result", {}).get("message_id")


def borrar_mensaje_telegram(chat_id, message_id):
    url = f"https://api.telegram.org/bot{TOKEN_TELEGRAM}/deleteMessage"

    datos = json.dumps({
        "chat_id": chat_id,
        "message_id": message_id
    }).encode("utf-8")

    try:
        peticion = urllib.request.Request(
            url,
            data=datos,
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(peticion, timeout=15) as respuesta:
            respuesta.read()
    except Exception as e:
        print(f"No se pudo borrar el aviso matutino: {e}", flush=True)


def programar_borrado_aviso(chat_id, message_id):
    temporizador = threading.Timer(
        HORAS_ANTES_DE_BORRAR_AVISO * 3600,
        borrar_mensaje_telegram,
        args=(chat_id, message_id)
    )
    temporizador.daemon = True
    temporizador.start()


def enviar_aviso_manana():
    try:
        texto = texto_aviso_manana()
    except Exception as e:
        print(f"No se pudo armar el aviso matutino: {e}", flush=True)
        return

    for usuario_id in list(USUARIOS_AUTORIZADOS):
        try:
            message_id = enviar_mensaje_telegram(usuario_id, texto)

            if message_id:
                programar_borrado_aviso(usuario_id, message_id)
        except Exception as e:
            print(
                f"No se pudo enviar el aviso matutino a {usuario_id}: {e}",
                flush=True
            )


def bucle_aviso_manana():
    global ultimo_aviso_manana

    while True:
        try:
            ahora = datetime.now(ZONA_HORARIA)
            hoy = ahora.strftime("%d/%m/%Y")

            if ahora.hour >= HORA_AVISO_MANANA and ultimo_aviso_manana != hoy:
                ultimo_aviso_manana = hoy
                enviar_aviso_manana()

        except Exception as e:
            print(f"Error en el aviso matutino: {e}", flush=True)

        time.sleep(30)

# ==========================================
# 6. INICIALIZACIÓN DEL BOT
# ==========================================

def main():
    # Lanzar el hilo de auto-ping en segundo plano
    hilo_ping = threading.Thread(target=mantener_despierto, daemon=True)
    hilo_ping.start()
    print("Hilo de auto-ping iniciado correctamente.")

    hilo_aviso = threading.Thread(target=bucle_aviso_manana, daemon=True)
    hilo_aviso.start()
    print("Hilo de aviso matutino iniciado correctamente.")

    application = (
        Application.builder()
        .token(TOKEN_TELEGRAM)
        .post_init(notificar_despertar)
        .build()
    )

    application.add_handler(
    TypeHandler(Update, controlar_acceso),
    group=-1
    )

    application.add_handler(
        CommandHandler(
            ["start", "help"],
            send_welcome
        )
    )

    application.add_handler(
        CommandHandler(
            "hola",
            send_hola
        )
    )

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            manejar_texto
        )
    )

    application.add_handler(
        CallbackQueryHandler(manejar_boton)
    )

    print("MiaguaBot iniciado con webhooks")

    # Render recibe las actualizaciones mediante HTTPS
    application.run_webhook(
        listen="0.0.0.0",
        port=PUERTO,
        url_path="telegram",
        webhook_url=f"{URL_RENDER.rstrip('/')}/telegram",
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()