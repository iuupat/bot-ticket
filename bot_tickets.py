import os
import re
import pytesseract
from PIL import Image
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
import gspread
from oauth2client.service_account import ServiceAccountCredentials
import shutil
import datetime

# ---------------- CONFIGURACIÓN ---------------- #

TOKEN = "8190833897:AAEvRxdODgUSUhrzH4KKjXM10xQW-kJrNc4"
JSON_CRED = "credenciales.json"
SHEET_NAME = "bot ticket nqn"

FOTOS_DIR = r"C:\Users\dgalleguillo\OneDrive - Technology Bureau\Escritorio\rendiciones bot\fotos_tickets"
os.makedirs(FOTOS_DIR, exist_ok=True)

# Tesseract config
TESSERACT_PATH = r"C:\Users\dgalleguillo\AppData\Local\Programs\Tesseract-OCR\tesseract.exe"
pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH
os.environ["TESSDATA_PREFIX"] = r"C:\Users\dgalleguillo\AppData\Local\Programs\Tesseract-OCR\tessdata"

# Google Sheets auth
SCOPES = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/drive",
]
creds_sheets = ServiceAccountCredentials.from_json_keyfile_name(JSON_CRED, SCOPES)
client_sheet = gspread.authorize(creds_sheets)
sheet = client_sheet.open(SHEET_NAME).sheet1


# ---------------- HELPERS OCR / LIMPIEZA ---------------- #

def clean_text(text: str) -> str:
    return text.replace("\t", " ").replace("\r", " ")


def normalize_spaces(num_str: str) -> str:
    return re.sub(r"\s+", "", num_str)


def extract_total(text: str) -> str:
    posibles = []
    for line in text.split("\n"):
        if "TOTAL" in line.upper():
            nums = re.findall(r"([0-9\.\s]+[,\.][0-9]{2})", line)
            for n in nums:
                limpio = re.sub(r"\s+", "", n)
                posibles.append(limpio)

    if not posibles:
        nums2 = re.findall(r"\$?\s*([0-9\.\s]+[,\.][0-9]{2})", text)
        for n in nums2:
            limpio = re.sub(r"\s+", "", n)
            posibles.append(limpio)

    if not posibles:
        return ""

    def key_monto(monto: str) -> int:
        partes = re.split(r"[,\.]", monto)
        if partes:
            entero = re.sub(r"\D", "", partes[0])
            return int(entero) if entero.isdigit() else 0
        return 0

    posibles.sort(key=key_monto, reverse=True)
    return posibles[0]


def extract_fecha(text: str) -> str:
    for line in text.split("\n"):
        if line.strip().lower().startswith("fecha"):
            m = re.search(r"([0-3]?\d[/-][0-1]?\d[/-]\d{2,4})", line)
            if m:
                return m.group(1).strip()

    m2 = re.search(r"\b([0-3]?\d[/-][0-1]?\d[/-]\d{2,4})\b", text)
    if m2:
        return m2.group(1).strip()

    return ""


def extract_razon_social(text: str) -> str:
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    top_lines = lines[:8]
    for l in top_lines:
        if (
            len(l) >= 3
            and l.upper() == l
            and "CUIT" not in l.upper()
            and "IVA" not in l.upper()
            and "P.V." not in l.upper()
            and not re.search(r"\d{5,}", l)
        ):
            return l.strip()
    return top_lines[0] if top_lines else ""


def extract_nro_factura(text: str) -> str:
    m = re.search(r"(?i)Nro\.\s*T\.?\s*([0-9]+)", text)
    if m:
        return m.group(1).strip()

    m2 = re.search(r"(?i)FACTURA\s+[A-Z]\s+([0-9]{3,4}-[0-9]{5,10})", text)
    if m2:
        return m2.group(1).strip()

    m3 = re.search(r"(?i)Nro\.\s*([0-9]{4,})", text)
    if m3:
        return m3.group(1).strip()

    m4 = re.search(r"\b\d{3,4}-\d{4,8}\b", text)
    if m4:
        return m4.group(0).strip()

    return ""


# ---------------- HANDLERS ---------------- #

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🧾 Bot de Rendiciones activo.\n\n"
        "Mandame una FOTO del ticket o factura.\n"
        "Te voy a pedir:\n"
        "1. Responsable del viático\n"
        "2. Si el PIC es 'servicios' o 'materiales'\n"
        "3. Número de ese PIC\n"
        "Y después lo mando todo al Excel."
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Paso 1:
    - Recibo foto
    - OCR
    - Extraigo TOTAL / FECHA / RAZON / FACTURA
    - Guardo imagen con nombre único
    - Guardo esos datos parciales en user_data
    - Pregunto: ¿Responsable de estos viáticos?
    - Seteo state = WAIT_RESPONSABLE
    """
    temp_path = None
    final_path = None

    try:
        # Descargar imagen temporal
        photo_file = await update.message.photo[-1].get_file()
        temp_path = f"temp_{update.message.from_user.id}.jpg"
        await photo_file.download_to_drive(temp_path)

        # OCR
        text_raw = pytesseract.image_to_string(Image.open(temp_path), lang="spa")
        text = clean_text(text_raw)

        if not text.strip():
            await update.message.reply_text(
                "No pude leer nada del ticket 🤔. Mandame otra foto más clara."
            )
            return

        # Extraer campos del comprobante
        val_total = extract_total(text)
        val_fecha = extract_fecha(text)
        val_razon = extract_razon_social(text)
        val_factura = extract_nro_factura(text)

        # Guardar foto definitiva
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename_final = f"{timestamp}_user{update.message.from_user.id}.jpg"
        final_path = os.path.join(FOTOS_DIR, filename_final)
        shutil.move(temp_path, final_path)
        temp_path = None

        # Guardar datos parciales en memoria
        context.user_data["pendiente_ticket"] = {
            "total": val_total,
            "fecha": val_fecha,
            "razon": val_razon,
            "factura": val_factura,
            "archivo": filename_final,
            "responsable": None,
            "tipo_pic": None,
            "pic_num": None,
        }

        # Siguiente paso: pedir responsable
        context.user_data["state"] = "WAIT_RESPONSABLE"

        await update.message.reply_text(
            "Leí estos datos del ticket:\n"
            f"💵 Total: {val_total or '-'}\n"
            f"📅 Fecha: {val_fecha or '-'}\n"
            f"🏪 Razón social: {val_razon or '-'}\n"
            f"🧾 Nº Factura/Ticket: {val_factura or '-'}\n"
            f"🖼 Archivo: {filename_final}\n\n"
            "👉 Decime el responsable de estos viáticos (nombre y apellido)."
        )

    except Exception as e:
        print("ERROR en handle_photo:", e)
        await update.message.reply_text(
            "❌ Hubo un problema leyendo la imagen. Probá de nuevo."
        )

    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
        # final_path no se borra porque es la copia oficial


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Este handler maneja los pasos guiados:
    - WAIT_RESPONSABLE → guarda responsable y pide tipo de PIC
    - WAIT_TIPO_PIC    → guarda si es servicios/materiales y pide número
    - WAIT_PIC_NUM     → guarda NRO PIC y escribe la fila final en Sheets
    Si no hay estado, avisa que mande una foto primero.
    """
    user_state = context.user_data.get("state")
    data = context.user_data.get("pendiente_ticket")

    # Si no estamos en un flujo activo
    if not user_state or not data:
        await update.message.reply_text(
            "Para cargar un gasto primero mandame la foto del ticket 📸."
        )
        return

    msg = update.message.text.strip()

    # Paso 2: RESPONSABLE
    if user_state == "WAIT_RESPONSABLE":
        data["responsable"] = msg
        context.user_data["state"] = "WAIT_TIPO_PIC"
        await update.message.reply_text(
            "Perfecto 👍\n"
            "¿El PIC es de 'servicios' o de 'materiales'?"
        )
        return

    # Paso 3: TIPO PIC
    if user_state == "WAIT_TIPO_PIC":
        data["tipo_pic"] = msg.lower()
        context.user_data["state"] = "WAIT_PIC_NUM"
        await update.message.reply_text(
            "Decime el número de PIC (solo el número)."
        )
        return

    # Paso 4: NÚMERO DE PIC → guardamos y volcamos al Excel
    if user_state == "WAIT_PIC_NUM":
        data["pic_num"] = msg

        # Antes de grabar, chequeo duplicado por Total + Factura
        existing_rows = sheet.get_all_values()
        repetido = False
        for row in existing_rows:
            # Columnas esperadas:
            # A TIPO PIC | B NRO PIC | C Total | D Fecha | E Razon | F Nro Factura | G Archivo | H Responsable
            if len(row) >= 6:
                old_total = row[2]
                old_factura = row[5]
                if data["total"] and data["factura"] and data["total"] == old_total and data["factura"] == old_factura:
                    repetido = True
                    break

        if not repetido:
            sheet.append_row([
                data["tipo_pic"],    # Columna A: TIPO PIC (servicios / materiales)
                data["pic_num"],     # Columna B: NRO PIC
                data["total"],       # Columna C: TOTAL
                data["fecha"],       # Columna D: FECHA
                data["razon"],       # Columna E: RAZON SOCIAL
                data["factura"],     # Columna F: N° DE FACTURA
                data["archivo"],     # Columna G: ARCHIVO (foto local)
                data["responsable"], # Columna H: RESPONSABLE
            ])
            status_msg = "✅ Gasto cargado en la planilla."
        else:
            status_msg = "⚠️ Este ticket parece ya cargado (mismo Total y misma Factura)."

        # Le confirmo al usuario
        await update.message.reply_text(
            f"{status_msg}\n\n"
            f"👤 Responsable: {data['responsable'] or '-'}\n"
            f"🧾 Nº Factura/Ticket: {data['factura'] or '-'}\n"
            f"🏪 Razón social: {data['razon'] or '-'}\n"
            f"📅 Fecha: {data['fecha'] or '-'}\n"
            f"💵 Total: {data['total'] or '-'}\n"
            f"🔧 Tipo PIC: {data['tipo_pic'] or '-'}\n"
            f"🔢 Nº PIC: {data['pic_num'] or '-'}\n"
            f"🖼 Archivo: {data['archivo'] or '-'}"
        )

        # Limpio el flujo
        context.user_data["state"] = None
        context.user_data["pendiente_ticket"] = None

        return

    # Si el estado no matchea nada raro
    await update.message.reply_text(
        "No entendí este paso. Mandame la foto del ticket de nuevo así empezamos."
    )
    context.user_data["state"] = None
    context.user_data["pendiente_ticket"] = None


# ---------------- INICIO DEL BOT ---------------- #

if __name__ == "__main__":
    app = ApplicationBuilder().token(TOKEN).build()

    # /start
    app.add_handler(CommandHandler("start", start))

    # Foto → arranca el flujo y hace OCR
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))

    # Texto → pasos guiados (responsable → tipo pic → nro pic → guardar)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    print("Bot iniciado...")
    app.run_polling()


