import base64
import urllib.request
import copy
import hmac
import io
import json
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from html import escape

import pandas as pd
import streamlit as st
from google import genai
from google.genai import types

# ------------------------------------------------------------------
# CONFIGURACIÓN
# ------------------------------------------------------------------
# Modelo que analiza las guías. Se deja uno solo para que la lectura sea siempre la misma.
# (Si algún día agregas otro, la app lo usará solo cuando este agote su cuota diaria.)
MODELOS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
MAX_REINTENTOS = 2
ESPERAS = [2, 3]
MOTIVO_POR_DEFECTO = "Faltante"  # se usa cuando la guía no indica el motivo

# Equivalencias de medidas AUTORIZADAS (clave sin espacios ni comillas, en minúsculas)
EQUIVALENCIAS = {
    "1/4": '1/4"',
    "6mm": '1/4"',
}

# Todas estas palabras significan el motivo oficial de la izquierda
MOTIVOS_EQUIV = {
    "Barra corta": ["mocha", "mochas", "barra corta", "barras cortas", "corto", "cortos", "corta", "cortas"],
    "Faltante": ["faltante", "faltantes", "und faltantes", "falta"],
    "Sobrante": ["sobrante", "sobrantes"],
}

# Para medidas que NO estén en el catálogo Excel (opcional). Ejemplo:
# CATALOGO_MANUAL = {
#     "1/4": {"cod": "CODIGO_SAP_REAL", "producto": "NOMBRE REAL DEL PRODUCTO", "procedencia": "NACIONAL"},
# }
CATALOGO_MANUAL = {}

COLUMNAS = ["codigo_sap", "producto", "medida", "procedencia", "motivo", "reclamo_oficial", "lote", "paquete", "cantidad", "area", "origen"]
VACIOS = ("", "pendiente de validación", "pendiente de validacion", "no identificado", "nan", "none")
HUSO_PERU = timezone(timedelta(hours=-5))

st.set_page_config(
    page_title="Asistente IA – Gestión de Reclamos SIDERPERÚ",
    page_icon="📄",
    layout="wide",
)
st.markdown(
    """
    <style>
    /* Fondo general Antracita y texto claro */
    .stApp,
    [data-testid="stAppViewContainer"],
    [data-testid="stHeader"] {
        background-color: #26292B !important;
        color: #F3F4F6 !important;
    }

    /* Sidebar en Antracita */
    [data-testid="stSidebar"] {
        background-color: #1F2224 !important;
        color: #F3F4F6 !important;
    }

    /* Encabezado Rojo SIDERPERÚ con borde Oro */
    .encabezado {
        background: linear-gradient(135deg, #B81D24 0%, #8E141A 100%);
        color: #FFFFFF;
        padding: 22px 28px;
        border-radius: 10px;
        margin-bottom: 18px;
        border-bottom: 4px solid #E5A93B;
    }
    .encabezado h1 {
        color: #FFFFFF !important;
        margin: 0;
        font-size: 1.8rem;
    }
    .encabezado h1 span {
        color: #F2B632;
    }
    .encabezado p {
        margin: 6px 0 0 0;
        color: #F9EAEA;
    }

    /* Títulos y subtítulos visibles */
    h1, h2, h3, label, .stMarkdown p {
        color: #F3F4F6 !important;
    }
    h2, h3 {
        color: #FFFFFF !important;
    }

    /* Pestañas (activa en Oro, inactiva en gris claro legible) */
    .stTabs [data-baseweb="tab"] {
        font-weight: 600;
        font-size: 1.05rem;
        color: #D1D5DB !important;
    }
    .stTabs [aria-selected="true"] {
        color: #F2B632 !important;
        border-bottom-color: #F2B632 !important;
    }

    /* Botones principales en Rojo */
    div.stButton > button[kind="primary"],
    div[data-testid="stFormSubmitButton"] > button,
    div.stButton > button {
        background-color: #C8232C !important;
        border: 1px solid #E5A93B !important;
        color: #FFFFFF !important;
        font-weight: 600;
    }
    div.stButton > button:hover,
    div[data-testid="stFormSubmitButton"] > button:hover {
        background-color: #A31920 !important;
        color: #FFFFFF !important;
    }

    /* Inputs de texto */
    input, textarea, div[data-baseweb="input"] > div {
        background-color: #363A3D !important;
        border: 1px solid #8E2429 !important;
        color: #FFFFFF !important;
    }

    /* File Uploader: caja, textos internos y botón Browse/Upload */
    [data-testid="stFileUploader"] section {
        background-color: #3A3E42 !important;
        border: 1.5px dashed #E5A93B !important;
        border-radius: 8px;
    }
    [data-testid="stFileUploader"] label,
    [data-testid="stFileUploader"] p,
    [data-testid="stFileUploader"] span,
    [data-testid="stFileUploader"] small,
    [data-testid="stFileUploader"] div {
        color: #F3F4F6 !important;
    }
    [data-testid="stFileUploader"] button {
        background-color: #C8232C !important;
        color: #FFFFFF !important;
        border: 1px solid #F2B632 !important;
    }
    </style>
    <div class="encabezado">
      <h1>Asistente IA – Gestión de Reclamos <span>SIDERPERÚ</span></h1>
      <p>Carga una guía de remisión y obtén los reclamos clasificados, las cantidades
      calculadas y comentarios listos para copiar. Es una herramienta de apoyo:
      el analista siempre valida el resultado.</p>
    </div>
    """,
    unsafe_allow_html=True,
)
# ------------------------------------------------------------------
# ACCESO CON USUARIO Y CONTRASEÑA (las cuentas se definen en Secrets)
# ------------------------------------------------------------------
MAX_INTENTOS = 5
SEGUNDOS_BLOQUEO = 60


def usuarios_configurados() -> dict:
    """Lee [usuarios] de los Secrets. Devuelve {usuario_en_minusculas: contraseña}."""
    try:
        return {str(k).strip().lower(): str(v) for k, v in dict(st.secrets["usuarios"]).items()}
    except Exception:
        return {}


def verificar_credenciales(usuario: str, clave: str) -> bool:
    esperado = usuarios_configurados().get(usuario.strip().lower())
    if esperado is None:
        hmac.compare_digest(b"x", b"y")  # tiempo parecido si el usuario no existe
        return False
    return hmac.compare_digest(clave.encode("utf-8"), esperado.encode("utf-8"))


def cerrar_sesion():
    st.session_state.clear()  # borra también el historial y los resultados de esa sesión


def pantalla_login():
    st.subheader("🔒 Iniciar sesión")
    if not usuarios_configurados():
        st.error(
            "No hay usuarios configurados. El administrador debe agregarlos en los Secrets "
            "de la app, en la sección [usuarios]."
        )
        st.stop()
    restante = int(st.session_state.get("bloqueado_hasta", 0) - time.time())
    if restante > 0:
        st.error(f"Demasiados intentos fallidos. Espera {restante} segundos e inténtalo de nuevo.")
        st.stop()
    with st.form("login"):
        usuario = st.text_input("Usuario")
        clave = st.text_input("Contraseña", type="password")
        entrar = st.form_submit_button("Ingresar", type="primary")
    if entrar:
        if verificar_credenciales(usuario, clave):
            st.session_state["usuario"] = usuario.strip().lower()
            st.session_state["intentos"] = 0
            st.rerun()
        else:
            time.sleep(1)
            st.session_state["intentos"] = st.session_state.get("intentos", 0) + 1
            if st.session_state["intentos"] >= MAX_INTENTOS:
                st.session_state["bloqueado_hasta"] = time.time() + SEGUNDOS_BLOQUEO
                st.session_state["intentos"] = 0
            st.error("Usuario o contraseña incorrectos.")
    st.caption("¿No tienes cuenta? Solicítala al administrador de la herramienta.")
    st.stop()


if "usuario" not in st.session_state:
    pantalla_login()
    st.stop()

with st.sidebar:
    st.markdown(f"👤 **{st.session_state['usuario']}**")
    st.button("Cerrar sesión", on_click=cerrar_sesion)

st.session_state.setdefault("historial", [])

# ------------------------------------------------------------------
# INSTRUCCIÓN DE SISTEMA
# ------------------------------------------------------------------
SYSTEM_PROMPT = """
Eres un asistente que analiza guías de remisión de SIDERPERÚ para apoyar a un analista
en la gestión de reclamos. Lees texto impreso y anotaciones manuscritas.

EXTRAE: número de guía, DOC SAP, cliente, fecha, y por cada producto: código SAP,
producto, medida o diámetro, cantidad indicada en el documento, observaciones impresas,
observaciones manuscritas, cantidad reclamada, motivo del reclamo, procedencia
(nacional/importado) y área responsable.

REGLAS:
- Si un dato no se identifica, escribe "No identificado" o "Pendiente de validación". NUNCA inventes.
- Interpretación: "mocha/mochas" = barras cortas (motivo "Barra corta"); "faltante"/"UND faltantes" =
  unidades no recibidas (motivo "Faltante"); "sobrante" = producto recibido en exceso (motivo "Sobrante").
  Reconoce abreviaturas y errores ortográficos cuando el contexto lo permita.
- Una guía puede tener varios motivos; una misma medida puede tener varios motivos.
- NO mezcles barras cortas con faltantes. NO confundas cantidad despachada con cantidad reclamada.
- Escribe la medida tal como aparece en el documento (no conviertas entre pulgadas y milímetros).
- NO determines la procedencia ni el área: déjalas como "Pendiente de validación"; el sistema las
  completa después desde el catálogo oficial.
- codigo_sap y producto: tómalos de la descripción impresa del ítem en la guía cuando aparezcan.
- Si una anotación es ilegible, no la completes: agrégala a "pendientes" pidiendo revisión humana.
- Si hay datos contradictorios, agrégalos a "advertencias".
- Nunca afirmes que un reclamo fue aprobado o solucionado.

TABLAS MANUSCRITAS DE RECLAMO (MUY IMPORTANTE):
- Los reclamos suelen escribirse a mano debajo de los ítems impresos, como una tabla con columnas
  como LOTE | PQTE | FALTANTE | MEDIDA (a veces MOCHAS u otro motivo en lugar de FALTANTE).
- PQTE es el NÚMERO DE PAQUETE (un identificador). NUNCA es una cantidad: no lo uses como cantidad ni lo sumes.
- La cantidad reclamada es el número escrito en la columna del motivo (FALTANTE, MOCHAS, SOBRANTE...), no en PQTE.
- Cada fila manuscrita es un reclamo distinto y tiene SU PROPIA medida. No asumas que todas las filas
  tienen la misma medida: lee la columna MEDIDA fila por fila. Si una fila no repite la medida, usa la de la fila anterior.
- Devuelve UNA fila en "reclamos" por cada fila manuscrita, con su lote, su paquete (PQTE),
  su cantidad (la columna del motivo) y su medida. No omitas filas ni las resumas.
- Una guía puede reclamar varias medidas distintas. No reduzcas todo a una sola medida.
- El código SAP y el producto de cada fila son los del ítem IMPRESO cuya descripción contiene esa medida.
- Las columnas impresas UNID., P.PEDIDO y P.DESPACHADO son lo despachado, NO lo reclamado.
- Si una medida manuscrita es dudosa (por ejemplo "Y2", que podría ser 1/2), elige la más probable
  según los ítems impresos de la guía y agrégalo a "advertencias".
- Copia los dígitos del lote tal como los ves; si dudas de alguno, agrégalo a "advertencias".

Responde ÚNICAMENTE con JSON válido con esta forma:
{
  "datos_generales": {"numero_guia": "", "doc_sap": "", "cliente": "", "fecha": ""},
  "items_guia": [
    {"codigo_sap": "código impreso del ítem", "descripcion": "descripción impresa del ítem"}
  ],
  "reclamos": [
    {"codigo_sap": "", "producto": "", "medida": "", "procedencia": "", "motivo": "",
     "lote": "", "paquete": "", "cantidad": 0, "area": "",
     "origen": "texto de la fila manuscrita con LOTE, PQTE, cantidad y MEDIDA tal como se lee"}
  ],
  "pendientes": ["..."],
  "advertencias": ["..."]
}
"cantidad" debe ser un número entero, o null si no se puede determinar.
"""


# ------------------------------------------------------------------
# UTILIDADES DE TEXTO Y MEDIDAS
# ------------------------------------------------------------------
def es_vacio(v) -> bool:
    return str(v if v is not None else "").strip().lower() in VACIOS


def txt(v) -> str:
    return "" if pd.isna(v) else str(v).strip()


def sin_tildes(t) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", str(t)) if unicodedata.category(c) != "Mn"
    ).lower()


def normalizar_motivo(m) -> str:
    t = sin_tildes(m)
    for oficial, sinonimos in MOTIVOS_EQUIV.items():
        if any(re.search(rf"\b{re.escape(s)}\b", t) for s in sinonimos):
            return oficial
    return str(m).strip()


def clave_medida(m) -> str:
    """Clave común: 6 mm, 6.0 mm, 1/4 y 1/4" dan la misma clave."""
    t = re.sub(r'[\s"”″“\']', "", str(m).lower()).replace(",", ".")
    mm = re.fullmatch(r"[ø⌀]?(\d+(?:\.\d+)?)(mm)?", t)
    if mm:
        num = float(mm.group(1))
        t = f"{int(num) if num == int(num) else num}mm"
    t = EQUIVALENCIAS.get(t, t)
    return re.sub(r'[\s"”″“\']', "", str(t).lower())


def normalizar_medida(m) -> str:
    return EQUIVALENCIAS.get(clave_medida(m), str(m).strip())


def claves_de_texto(texto) -> set:
    t = str(texto).lower().replace(",", ".")
    claves = set()
    for f in re.findall(r"\d+\s*/\s*\d+", t):
        claves.add(clave_medida(f))
    for n in re.findall(r"(\d+(?:\.\d+)?)\s*mm", t):
        if float(n) < 100:
            claves.add(clave_medida(n + "mm"))
    for n in re.findall(r"[ø⌀]\s*(\d+(?:\.\d+)?)", t):
        if float(n) < 100:
            claves.add(clave_medida(n + "mm"))
    return claves


def largos(texto) -> set:
    """Largos en mm que aparecen en un texto (ej. x9000mm o x9m -> 9000)."""
    s = set()
    for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(mm|m)\b", str(texto).lower()):
        v = float(n) * (1000 if u == "m" else 1)
        if v >= 1000:
            s.add(int(v))
    return s


def buscar_col(df, palabras):
    for col in df.columns:
        if any(p in sin_tildes(col) for p in palabras):
            return col
    return None


# ------------------------------------------------------------------
# CATÁLOGO Y PROCESAMIENTO DEL RESULTADO
# ------------------------------------------------------------------
def cargar_catalogo(archivo) -> pd.DataFrame:
    if archivo is None:
        return pd.DataFrame()
    try:
        datos = io.BytesIO(archivo.getvalue())
        if archivo.name.lower().endswith(".xlsx"):
            hojas = pd.read_excel(datos, sheet_name=None, dtype=str)
            return pd.concat(hojas.values(), ignore_index=True)
        return pd.read_csv(datos, dtype=str, sep=None, engine="python", encoding="utf-8-sig")
    except Exception:
        return pd.DataFrame()


def _col(df, palabras, excluir=()):
    """Primera columna cuyo nombre (sin tildes ni mayúsculas) contiene alguna de las palabras."""
    for col in df.columns:
        if col in excluir:
            continue
        if any(p in sin_tildes(col) for p in palabras):
            return col
    return None


def detectar_columnas(cat: pd.DataFrame) -> dict:
    """Detecta qué columna del catálogo es el código, el producto, la procedencia, el área
    y la denominación oficial del reclamo por motivo (Motivo por faltante / barra corta / sobrante)."""
    if cat.empty:
        return {}
    c_cod = _col(cat, ["sap", "codigo", "cod_", "cod "]) or _col(cat, ["sku"])
    excl = (c_cod,) if c_cod else ()

    def motivo_col(*claves):
        for c in cat.columns:
            n = sin_tildes(c)
            if "motivo" in n and any(k in n for k in claves):
                return c
        return None

    return {
        "cod": c_cod,
        "producto": _col(cat, ["material", "producto", "descrip", "denominacion", "texto"], excl),
        "procedencia": _col(cat, ["proced"], excl),
        "area": _col(cat, ["area"], excl),
        "medida": _col(cat, ["medida", "diametro"], excl),
        "Faltante": motivo_col("falt"),
        "Barra corta": motivo_col("barra", "corta"),
        "Sobrante": motivo_col("sobr"),
    }


def norm_cod(v) -> str:
    return re.sub(r"\.0+$", "", txt(v))


def filas_catalogo(cat: pd.DataFrame) -> list:
    cols = detectar_columnas(cat)
    if not cols.get("cod"):
        return []
    filas, vistos = [], set()
    for _, f in cat.iterrows():
        cod = norm_cod(f.get(cols["cod"]))
        if es_vacio(cod) or cod in vistos:
            continue
        vistos.add(cod)

        def dato(clave):
            return txt(f.get(cols[clave])) if cols.get(clave) else ""

        prod, med = dato("producto"), dato("medida")
        claves = claves_de_texto(f"{med} {prod}")
        if med:
            claves.add(clave_medida(med))
        filas.append({
            "cod": cod,
            "producto": prod,
            "procedencia": dato("procedencia"),
            "area": dato("area"),
            "oficiales": {m: dato(m) for m in ("Faltante", "Barra corta", "Sobrante")},
            "claves": claves,
        })
    return filas


def completar_desde_catalogo(reclamos, cat) -> list:
    """Completa producto, procedencia, área y denominación oficial del reclamo desde el catálogo.
    La búsqueda se hace en Python (exacta por código), no con la IA."""
    if cat.empty:
        return ["No se cargó el catálogo (o no se pudo leer): procedencia, área y denominación oficial quedan pendientes."]
    filas = filas_catalogo(cat)
    if not filas:
        return ["No encontré la columna del código (SKU o SAP) en el catálogo."]
    por_cod = {x["cod"]: x for x in filas}
    manual = {clave_medida(k): v for k, v in CATALOGO_MANUAL.items()}

    ref = set()
    for r in reclamos:
        if not es_vacio(r.get("producto")):
            ref |= largos(r["producto"])

    avisos, sin_catalogo = [], {}
    for i, r in enumerate(reclamos, start=1):
        fila = None
        cod = norm_cod(r.get("codigo_sap")) if not es_vacio(r.get("codigo_sap")) else ""
        if cod:
            fila = por_cod.get(cod)
            if fila is None:
                sin_catalogo.setdefault(f"el código {cod}", []).append(i)
        else:
            key = clave_medida(r.get("medida", ""))
            cand = [x for x in filas if key in x["claves"]]
            if cand:
                cand.sort(key=lambda x: -len(largos(x["producto"]) & ref))
                fila = cand[0]
                codigos = {x["cod"] for x in cand}
                if len(codigos) > 1:
                    avisos.append(
                        f"Fila {i}: la medida {r.get('medida')} tiene varios códigos en el catálogo "
                        f"({', '.join(sorted(codigos))}). Se asignó {fila['cod']}; verifícalo."
                    )
            elif key in manual:
                m = manual[key]
                r["codigo_sap"] = m.get("cod", "")
                if es_vacio(r.get("producto")):
                    r["producto"] = m.get("producto", "")
                if es_vacio(r.get("procedencia")):
                    r["procedencia"] = m.get("procedencia", "")
            else:
                sin_catalogo.setdefault(f"la medida {r.get('medida')}", []).append(i)

        if fila:
            if es_vacio(r.get("codigo_sap")):
                r["codigo_sap"] = fila["cod"]
            if fila["producto"]:
                r["producto"] = fila["producto"]
            if fila["procedencia"]:
                r["procedencia"] = fila["procedencia"]
            if fila["area"]:
                r["area"] = fila["area"]
            r["reclamo_oficial"] = fila["oficiales"].get(r.get("motivo"), "")

    for que, filas_n in sin_catalogo.items():
        avisos.append(
            f"{que[0].upper() + que[1:]} no está en el catálogo (filas {', '.join(map(str, filas_n))}): "
            "procedencia, área y denominación oficial quedan pendientes."
        )
    return avisos


def asignar_por_items(reclamos, items) -> list:
    """Cada reclamo toma el código y producto del ítem IMPRESO de la guía cuya descripción
    contiene su medida (con las equivalencias, ej. 6 mm = 1/4")."""
    lista = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        cod = str(it.get("codigo_sap") or "").strip()
        desc = str(it.get("descripcion") or "").strip()
        if cod and desc:
            lista.append({"cod": cod, "desc": desc, "claves": claves_de_texto(desc)})
    if not lista:
        return []
    avisos = []
    for i, r in enumerate(reclamos, start=1):
        key = clave_medida(r.get("medida", ""))
        cand = [x for x in lista if key in x["claves"]]
        codigos = {x["cod"] for x in cand}
        if len(codigos) == 1:
            x = cand[0]
            if str(r.get("codigo_sap") or "").strip() != x["cod"]:
                if not es_vacio(r.get("codigo_sap")):
                    avisos.append(
                        f"Fila {i}: se corrigió el código a {x['cod']} porque la medida "
                        f"{r.get('medida')} corresponde a ese ítem de la guía."
                    )
                r["codigo_sap"] = x["cod"]
                r["producto"] = x["desc"]
            elif es_vacio(r.get("producto")):
                r["producto"] = x["desc"]
        elif len(codigos) > 1:
            avisos.append(
                f"Fila {i}: la medida {r.get('medida')} coincide con varios ítems de la guía "
                f"({', '.join(sorted(codigos))}). Verifica el código."
            )
        else:
            avisos.append(
                f"Fila {i}: la medida {r.get('medida')} no coincide con ningún ítem impreso de la guía. "
                "Verifica la medida."
            )
    return avisos


def _numero(v) -> str:
    try:
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)
    except (TypeError, ValueError):
        return re.sub(r"\D", "", str(v if v is not None else ""))


def revisar_paquetes(reclamos) -> list:
    """Avisa si la cantidad es igual al número de paquete (posible confusión PQTE = cantidad)."""
    avisos = []
    for i, r in enumerate(reclamos, start=1):
        paq = re.sub(r"\D", "", str(r.get("paquete") or ""))
        cant = _numero(r.get("cantidad"))
        if paq and cant and paq == cant:
            avisos.append(
                f"Fila {i}: la cantidad ({cant}) es igual al número de paquete (PQTE). "
                "Verifica que no se haya tomado el paquete como cantidad."
            )
    return avisos


def procesar_resultado(res: dict, cat) -> dict:
    reclamos = res.get("reclamos", [])
    avisos = []

    # 1. Motivos: mocha/mochas = Barra corta, etc.
    for r in reclamos:
        r["motivo"] = normalizar_motivo(r.get("motivo", ""))

    # 2. Código y producto según la medida (ítems impresos) y revisión de paquetes
    avisos += asignar_por_items(reclamos, res.get("items_guia", []))
    avisos += revisar_paquetes(reclamos)

    # 3. Motivo por defecto si la guía no lo indica
    for i, r in enumerate(reclamos, start=1):
        if es_vacio(r.get("motivo")):
            r["motivo"] = MOTIVO_POR_DEFECTO
            avisos.append(
                f"Fila {i}: la guía no indica el motivo; se asignó '{MOTIVO_POR_DEFECTO}' "
                "por regla configurada. Confírmalo."
            )

    # 4. Procedencia, área y denominación oficial desde el catálogo
    avisos += completar_desde_catalogo(reclamos, cat)

    # 5. Área: si el catálogo no la tiene, copiar de otra fila con igual procedencia y motivo
    for r in reclamos:
        if es_vacio(r.get("area")):
            vecinas = [
                x["area"] for x in reclamos
                if not es_vacio(x.get("area"))
                and x.get("procedencia") == r.get("procedencia")
                and x.get("motivo") == r.get("motivo")
            ]
            r["area"] = vecinas[0] if vecinas else "Pendiente de validación"

    # 6. Lo que no se pudo completar queda vacío y se avisa en Validación
    for i, r in enumerate(reclamos, start=1):
        r.setdefault("reclamo_oficial", "")
        faltan = []
        for campo in ["codigo_sap", "producto", "procedencia"]:
            if es_vacio(r.get(campo)):
                r[campo] = ""
                faltan.append(campo)
        if faltan:
            avisos.append(f"Fila {i}: no se pudo completar {', '.join(faltan)}.")

    res.setdefault("pendientes", []).extend(avisos)
    return res


# ------------------------------------------------------------------
# IA
# ------------------------------------------------------------------
def analizar_con_ia(archivo_bytes: bytes, mime: str) -> dict:
    """Envía la guía al modelo. Ante alta demanda (503) o límite por minuto espera y reintenta
    varias veces. Si un modelo agota su cuota diaria o no existe, prueba el siguiente de MODELOS."""
    client = genai.Client(api_key=st.secrets["GEMINI_API_KEY"])
    contenido = [
        types.Part.from_bytes(data=archivo_bytes, mime_type=mime),
        "Analiza esta guía de remisión.",
    ]
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        temperature=0,
    )
    detalles = []
    hubo_sobrecarga = hubo_diaria = False
    solo_temporal = True  # True mientras todos los fallos sean sobrecarga, cuota diaria o modelo inexistente
    for modelo in MODELOS:
        for intento in range(1, MAX_REINTENTOS + 1):
            try:
                resp = client.models.generate_content(model=modelo, contents=contenido, config=config)
                datos = json.loads(resp.text)
                datos["_modelo"] = modelo
                return datos
            except Exception as e:
                msg = str(e).lower()
                codigo = getattr(e, "code", None)
                diaria = codigo == 429 and ("perday" in msg or "per day" in msg)
                no_existe = codigo == 404 or "not_found" in msg
                sobrecarga = (
                    codigo in (500, 503, 504) or "503" in msg
                    or "unavailable" in msg or "overloaded" in msg
                )
                temporal = (codigo == 429 or sobrecarga or isinstance(e, json.JSONDecodeError)) and not diaria
                if temporal and intento < MAX_REINTENTOS:
                    espera = ESPERAS[min(intento - 1, len(ESPERAS) - 1)]
                    st.toast(
                        f"Google tiene alta demanda en este momento. Reintentando en {espera} s "
                        f"(intento {intento + 1} de {MAX_REINTENTOS})…"
                    )
                    time.sleep(espera)
                    continue
                hubo_sobrecarga = hubo_sobrecarga or sobrecarga
                hubo_diaria = hubo_diaria or diaria
                if not (diaria or no_existe or sobrecarga):
                    solo_temporal = False
                detalles.append(f"{modelo}: {str(e)[:150]}")
                break  # pasa al siguiente modelo
    if solo_temporal and detalles and hubo_sobrecarga:
        raise RuntimeError(
            "Google tiene alta demanda en este momento y el modelo no respondió después de varios "
            "intentos. Es un problema temporal de Google, no de tu archivo: tu guía y tu catálogo "
            "siguen cargados. Espera uno o dos minutos y pulsa «Analizar guía» otra vez."
        )
    if solo_temporal and detalles and hubo_diaria:
        raise RuntimeError(
            "Se agotó el límite diario gratuito de la IA (límite de solicitudes por día de Google). "
            "Se renueva a medianoche, hora del Pacífico de EE. UU. (alrededor de las 3:00 a. m. en Perú). "
            "Para analizar más guías por día habría que activar el plan de pago en Google AI Studio, "
            "que cobra por uso."
        )
    raise RuntimeError("No se pudo completar el análisis. Detalle: " + " | ".join(detalles))


# ------------------------------------------------------------------
# RESUMEN Y COMENTARIOS
# ------------------------------------------------------------------
def construir_resumen(df: pd.DataFrame) -> pd.DataFrame:
    """Suma por medida + procedencia + motivo (nunca mezcla motivos)."""
    d = df.copy()
    d["cantidad_num"] = pd.to_numeric(d["cantidad"], errors="coerce")
    d = d.dropna(subset=["cantidad_num"])
    if d.empty:
        return pd.DataFrame()
    if "reclamo_oficial" not in d.columns:
        d["reclamo_oficial"] = ""
    d["medida_oficial"] = d["medida"].apply(normalizar_medida)
    d["motivo"] = d["motivo"].apply(normalizar_motivo)

    res = (
        d.groupby(["medida_oficial", "procedencia", "motivo"], dropna=False)
        .agg(
            Total=("cantidad_num", "sum"),
            Operación=(
                "cantidad_num",
                lambda s: " + ".join(str(int(x)) for x in s) + f" = {int(s.sum())}",
            ),
            Original=("medida", lambda s: ", ".join(sorted(set(map(str, s))))),
            Oficial=("reclamo_oficial", lambda s: next((str(x).strip() for x in s if not es_vacio(x)), "")),
        )
        .reset_index()
    )
    res.columns = [
        "Medida", "Procedencia", "Motivo", "Cantidad total", "Operación",
        "Medidas en la guía", "Reclamo oficial",
    ]
    res["Cantidad total"] = res["Cantidad total"].astype(int)

    def limpiar(m):
        return str(m).replace('"', "").replace("”", "").replace("″", "").strip()

    res["Comentario"] = res.apply(
        lambda f: f'{f["Cantidad total"]} de {limpiar(f["Medida"])};', axis=1
    )
    res = res[["Medida", "Procedencia", "Motivo", "Reclamo oficial", "Cantidad total",
               "Operación", "Medidas en la guía", "Comentario"]]
    if not res["Reclamo oficial"].astype(str).str.strip().any():
        res = res.drop(columns=["Reclamo oficial"])  # el catálogo no trae denominación oficial
    return res
    
def generar_comentarios(resumen: pd.DataFrame) -> list:
    comentarios = []
    for _, f in resumen.iterrows():
        oficial = str(f.get("Reclamo oficial", "") or "").strip()
        motivo = oficial or str(f["Motivo"])
        unidad = "barras cortas" if "corta" in str(f["Motivo"]).lower() else "unidades"
        comentarios.append(
            f'Se identificaron {f["Cantidad total"]} {unidad} de {f["Medida"]}, '
            f"correspondientes al motivo {motivo}, para revisión del área responsable."
        )
    return comentarios


# ------------------------------------------------------------------
# PANTALLAS REUTILIZABLES
# ------------------------------------------------------------------
def mostrar_vista_previa(archivo):
    st.markdown("**Vista previa de la guía:**")
    if archivo.type == "application/pdf":
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(stream=archivo.getvalue(), filetype="pdf")
            pagina = doc.load_page(0)  # Primera página de la guía
            pix = pagina.get_pixmap(dpi=150)
            st.image(pix.tobytes("png"), width="stretch")
        except Exception:
            st.info("PDF cargado correctamente (instala 'pymupdf' en requirements.txt para verlo como imagen).")
    else:
        st.image(archivo, width="stretch")


def mostrar_datos_generales(dg: dict):
    campos = [
        ("Número de guía", dg.get("numero_guia")),
        ("DOC SAP", dg.get("doc_sap")),
        ("Cliente", dg.get("cliente")),
        ("Fecha", dg.get("fecha")),
    ]
    filas_html = ""
    for etiqueta, valor in campos:
        dato = str(valor).strip() if valor else ""
        dato = escape(dato) if dato else "No identificado"
        filas_html += (
            '<tr>'
            '<td style="background:#F1F4F8;color:#1F4E9C;font-weight:600;padding:10px 16px;'
            'width:200px;border-bottom:1px solid #DCE3EC;">' + escape(etiqueta) + '</td>'
            '<td style="padding:10px 16px;border-bottom:1px solid #DCE3EC;">' + dato + '</td>'
            '</tr>'
        )
    st.markdown(
        '<table style="width:100%;border-collapse:collapse;border:1px solid #DCE3EC;">'
        + filas_html + "</table>",
        unsafe_allow_html=True,
    )


def mostrar_resultado(res: dict, clave: str, editable: bool = True):
    """Muestra A–E. Devuelve la tabla de reclamos (editada si editable=True)."""
    st.subheader("A. Datos generales")
    mostrar_datos_generales(res.get("datos_generales", {}))

    st.subheader("B. Detalle de reclamos")
    df = pd.DataFrame(res.get("reclamos", []))
    if df.empty:
        st.info("No se identificaron reclamos en la guía.")
    else:
        df = df.reindex(columns=COLUMNAS)
        if editable:
            df = st.data_editor(df, num_rows="dynamic", width="stretch", key=f"editor_{clave}")
            st.caption("Puedes corregir cualquier celda; el resumen y los comentarios se recalculan.")
        else:
            st.dataframe(df, width="stretch", hide_index=True)

        st.subheader("C. Resumen por medida y motivo")
        resumen = construir_resumen(df)
        if resumen.empty:
            st.info("No hay cantidades numéricas para resumir.")
        else:
            st.dataframe(resumen, width="stretch", hide_index=True)

            st.subheader("D. Comentarios listos para copiar")
            comentarios = generar_comentarios(resumen)
            for c in comentarios:
                st.code(c, language=None)  # el ícono de copiar aparece arriba a la derecha
            if comentarios:
                st.markdown("**Copiar todos los comentarios:**")
                st.code("\n\n".join(comentarios), language=None)

    st.subheader("E. Validación")
    pend = res.get("pendientes", [])
    adv = res.get("advertencias", [])
    if pend:
        st.warning("**Información pendiente**\n\n" + "\n".join(f"- {p}" for p in pend))
    if adv:
        st.warning("**Advertencias**\n\n" + "\n".join(f"- {a}" for a in adv))
    if not pend and not adv:
        st.info("Sin pendientes detectados por la IA. Aun así, el analista debe validar.")
    st.caption("Estado: BORRADOR – pendiente de validación del analista. Esta herramienta no "
               "modifica SAP, no registra ni aprueba reclamos.")
    return df


# ------------------------------------------------------------------
# HISTORIAL PERSISTENTE
# ------------------------------------------------------------------
ARCHIVO_HISTORIAL_LOCAL = "historial_reclamos.json"


def cargar_historial_persistente() -> list:
    gist_id = st.secrets.get("GIST_ID", "")
    token = st.secrets.get("GITHUB_TOKEN", "")
    if gist_id and token:
        try:
            req = urllib.request.Request(
                f"https://api.github.com/gists/{gist_id}",
                headers={
                    "Authorization": f"token {token}",
                    "Accept": "application/vnd.github.v3+json",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                contenido = data["files"]["historial_reclamos.json"]["content"]
                return json.loads(contenido)
        except Exception:
            pass
    try:
        with open(ARCHIVO_HISTORIAL_LOCAL, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def guardar_historial_persistente(historial: list):
    texto = json.dumps(historial, ensure_ascii=False, indent=2)
    try:
        with open(ARCHIVO_HISTORIAL_LOCAL, "w", encoding="utf-8") as f:
            f.write(texto)
    except Exception:
        pass

    gist_id = st.secrets.get("GIST_ID", "")
    token = st.secrets.get("GITHUB_TOKEN", "")
    if gist_id and token:
        try:
            payload = json.dumps({
                "files": {"historial_reclamos.json": {"content": texto}}
            }).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.github.com/gists/{gist_id}",
                data=payload,
                method="PATCH",
                headers={
                    "Authorization": f"token {token}",
                    "Accept": "application/vnd.github.v3+json",
                    "Content-Type": "application/json",
                },
            )
            urllib.request.urlopen(req, timeout=10)
        except Exception:
            pass


if "historial" not in st.session_state:
    st.session_state["historial"] = cargar_historial_persistente()


def guardar_en_historial(res: dict) -> str:
    dg = res.get("datos_generales", {})
    numero = str(dg.get("numero_guia") or "").strip()
    nuevo = {
        "id": str(int(time.time() * 1000)),
        "hora": datetime.now(HUSO_PERU).strftime("%d/%m/%Y %H:%M"),
        "analista": st.session_state.get("usuario", ""),
        "numero_guia": numero or "No identificado",
        "doc_sap": str(dg.get("doc_sap") or ""),
        "cliente": str(dg.get("cliente") or ""),
        "fecha": str(dg.get("fecha") or ""),
        "resultado": copy.deepcopy(res),
    }
    if numero:
        st.session_state["historial"] = [
            h for h in st.session_state["historial"] if h["numero_guia"] != numero
        ]
    st.session_state["historial"].insert(0, nuevo)
    guardar_historial_persistente(st.session_state["historial"])
    return nuevo["id"]


def abrir_historial(id_):
    for h in st.session_state["historial"]:
        if h["id"] == id_:
            st.session_state["resultado"] = copy.deepcopy(h["resultado"])
            st.session_state["actual_id"] = id_
            st.toast("Guía cargada. Ve a la pestaña «Analizar guía» para verla y editarla.")


def normalizar_busqueda(t) -> str:
    return re.sub(r"[\s\-_]", "", str(t).lower())


def historial_a_excel(historial) -> bytes:
    filas = []
    for h in historial:
        dg = h["resultado"].get("datos_generales", {})
        df = pd.DataFrame(h["resultado"].get("reclamos", []))
        if df.empty:
            continue
        resumen = construir_resumen(df.reindex(columns=COLUMNAS))
        for _, f in resumen.iterrows():
            filas.append({
                "Analista": h.get("analista", ""),
                "Analizada el": h.get("hora", ""),
                "Número de guía": dg.get("numero_guia", ""),
                "DOC SAP": dg.get("doc_sap", ""),
                "Cliente": dg.get("cliente", ""),
                "Fecha": dg.get("fecha", ""),
                "Medida": f["Medida"],
                "Procedencia": f["Procedencia"],
                "Motivo": f["Motivo"],
                "Reclamo oficial": f.get("Reclamo oficial", ""),
                "Cantidad total": f["Cantidad total"],
                "Comentario": f["Comentario"],
            })
    salida = io.BytesIO()
    with pd.ExcelWriter(salida, engine="openpyxl") as w:
        pd.DataFrame(filas).to_excel(w, index=False, sheet_name="Historial")
    return salida.getvalue()

# ------------------------------------------------------------------
# PESTAÑAS
# ------------------------------------------------------------------
tab1, tab2 = st.tabs(["📄 Analizar guía", "🕘 Historial"])

# ===================== PESTAÑA 1: ANALIZAR =====================
with tab1:
    st.header("1. Cargar guía")
    col_a, col_b = st.columns([1, 1])
    with col_a:
        archivo = st.file_uploader(
            "Arrastra aquí la guía o selecciona un archivo (PDF, PNG, JPG)",
            type=["pdf", "png", "jpg", "jpeg"],
        )
        cat = st.file_uploader(
            "Catálogo / matriz oficial (opcional, Excel o CSV) – procedencia, área y equivalencias",
            type=["csv", "xlsx"],
        )
        catalogo_df = cargar_catalogo(cat)
        if cat:
            cols_cat = detectar_columnas(catalogo_df)
            st.caption(
                f"Catálogo leído: {len(catalogo_df)} filas. "
                f"Columnas: {', '.join(map(str, catalogo_df.columns))}"
            )
            if not cols_cat.get("cod"):
                st.warning("No encontré la columna del código (SKU o SAP) en el catálogo.")
            else:
                st.caption(
                    f"Se usará → código: {cols_cat['cod']} · producto: {cols_cat.get('producto') or '—'} · "
                    f"procedencia: {cols_cat.get('procedencia') or '—'} · área: {cols_cat.get('area') or '—'}"
                )
        if archivo:
            st.success(f"Archivo cargado: {archivo.name}")
    with col_b:
        if archivo:
            mostrar_vista_previa(archivo)

    st.header("2. Analizar documento")
    if st.button("Analizar guía", type="primary", disabled=archivo is None):
        try:
            with st.spinner("Analizando la guía con IA…"):
                datos = analizar_con_ia(archivo.getvalue(), archivo.type)
                modelo = datos.pop("_modelo", "")
                resultado = procesar_resultado(datos, catalogo_df)
                if modelo and modelo != MODELOS[0]:
                    resultado.setdefault("advertencias", []).append(
                        f"Esta guía se analizó con el modelo de respaldo {modelo}, que puede leer peor "
                        "la letra manuscrita. Revisa todos los datos con más cuidado."
                    )
            st.session_state["resultado"] = resultado
            st.session_state["actual_id"] = guardar_en_historial(resultado)
            st.success(f"Análisis terminado (modelo: {modelo}). Revisa y valida los resultados.")
        except Exception as e:
            st.error(str(e))

    res = st.session_state.get("resultado")
    if res:
        st.header("3. Resultados")
        actual = st.session_state.get("actual_id", "actual")
        df_editado = mostrar_resultado(res, actual, editable=True)
        # Las correcciones del analista también se guardan en el historial
        for h in st.session_state["historial"]:
            if h["id"] == actual and not df_editado.empty:
                h["resultado"]["reclamos"] = (
                    df_editado.astype(object).where(df_editado.notna(), "").to_dict("records")
                )

# ===================== PESTAÑA 2: HISTORIAL =====================
with tab2:
    st.header("Historial de guías analizadas")
    historial = st.session_state["historial"]
    st.caption(
        "El historial se guarda solo mientras la página esté abierta y no incluye los archivos "
        "de las guías, únicamente los resultados. Descarga el Excel si necesitas conservarlo."
    )

    if not historial:
        st.info("Aún no hay guías analizadas. Analiza una en la pestaña «Analizar guía».")
    else:
        busqueda = st.text_input(
            "🔎 Buscar por número de guía",
            placeholder="Ejemplo: T001-00108985 o 108985",
            help="También filtra por DOC SAP o cliente.",
        )
        q = normalizar_busqueda(busqueda)
        encontradas = [
            h for h in historial
            if not q or q in normalizar_busqueda(h["numero_guia"])
            or q in normalizar_busqueda(h["doc_sap"])
            or q in normalizar_busqueda(h["cliente"])
        ]
      st.write(f"Mostrando **{len(encontradas)}** de **{len(historial)}** guías.")

        st.download_button(
            "⬇️ Descargar historial (Excel)",
            data=historial_a_excel(historial),
            file_name="historial_reclamos.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

        if not encontradas:
            st.warning("No se encontraron guías con esa búsqueda.")

        for h in encontradas:
            n = len(h["resultado"].get("reclamos", []))
            titulo = f"{h['numero_guia']} · {h['cliente'] or 'Cliente no identificado'} · {h['fecha']} – {n} reclamo(s)"
            with st.expander(titulo):
                st.caption(f"Analizada el {h['hora']} por {h.get('analista') or '–'}")

        if not encontradas:
            st.warning("No se encontraron guías con esa búsqueda.")

        for h in encontradas:
            n = len(h["resultado"].get("reclamos", []))
            titulo = f"{h['numero_guia']}  ·  {h['cliente'] or 'Cliente no identificado'}  ·  {h['fecha']}  —  {n} reclamo(s)"
            with st.expander(titulo):
                st.caption(f"Analizada el {h['hora']} por {h.get('analista') or '—'}")
                mostrar_resultado(h["resultado"], h["id"], editable=False)
                b1, b2 = st.columns([1, 1])
                with b1:
                    st.button(
                        "✏️ Abrir en «Analizar guía» para editar",
                        key=f"abrir_{h['id']}",
                        on_click=abrir_historial,
                        args=(h["id"],),
                    )
                with b2:
                    st.button(
                        "Eliminar esta guía",
                        key=f"borrar_{h['id']}",
                        on_click=borrar_del_historial,
                        args=(h["id"],),
                    )
