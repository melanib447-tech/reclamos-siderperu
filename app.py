import base64
import copy
import hashlib
import hmac
import io
import json
import re
import threading
import time
import unicodedata
import uuid
import urllib.request
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st
from google import genai
from google.genai import types

# ------------------------------------------------------------------
# CONFIGURACIÓN
# ------------------------------------------------------------------
MODELOS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
MAX_REINTENTOS = 2   # intentos por modelo ante alta demanda (503) o límite por minuto
ESPERAS = [2, 4]     # segundos de espera entre intentos
MAX_PAGINAS_VISTA = 6  # páginas del PDF que se muestran en la vista previa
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

CATALOGO_MANUAL = {}

# ------------------------------------------------------------------
# MATRIZ OFICIAL DE RECLAMOS
# ------------------------------------------------------------------
MATRIZ_RECLAMOS = {
    "NACIONAL": {
        "area": "CALIDAD",
        "Faltante": "Faltante de Varilla",
        "Barra corta": "Barra Corta",
        "Sobrante": "Sobrantes de Producto [C]",
    },
    "IMPORTADO": {
        "area": "LOGÍSTICA",
        "Faltante": "Error de estandarizado (Faltante)",
        "Barra corta": "Error de estandarizado (Corta)",
        "Sobrante": "Sobrantes de Producto [L]",
    },
}

# Regla exclusiva para TUBOS
REGLA_TUBOS = {
    "motivo": "Faltante",
    "reclamo_oficial": "Faltante de Material [L]",
    "area": "LOGÍSTICA",
}

COLUMNAS = [
    "codigo_sap", "producto", "medida", "procedencia", "motivo",
    "reclamo_oficial", "lote", "paquete", "cantidad", "area", "origen",
]
VACIOS = ("", "pendiente de validación", "pendiente de validacion", "no identificado", "nan", "none")
HUSO_PERU = timezone(timedelta(hours=-5))

st.set_page_config(
    page_title="Asistente IA – Gestión de Reclamos SIDERPERÚ",
    page_icon="📄",
    layout="wide",
)


def logo_base64(ruta: str = "logo_siderperu.png") -> str:
    """Lee el logo del repositorio y lo devuelve en base64 ('' si el archivo aún no existe)."""
    try:
        p = Path(__file__).parent / ruta
        if not p.exists():
            p = Path(ruta)
        return base64.b64encode(p.read_bytes()).decode("utf-8") if p.exists() else ""
    except Exception:
        return ""


ESTILO_CSS = """
<style>
/* ---------- Fondo claro corporativo y texto oscuro ---------- */
.stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] {
    background-color: #F4F6F9 !important;
    color: #111827 !important;
}
[data-testid="stSidebar"] {
    background-color: #E9EEF5 !important;
    color: #111827 !important;
}
label, .stMarkdown, .stCaption, p, span, li {
    color: #111827;
}
h2, h3 {
    color: #0B2559;
}
.stTabs [data-baseweb="tab"] {
    font-weight: 600;
    font-size: 1.05rem;
}

/* ---------- Tarjetas KPI ---------- */
[data-testid="stMetric"] {
    background-color: #FFFFFF;
    border: 1px solid #DCE3EC;
    border-left: 5px solid #0B2559;
    border-radius: 8px;
    padding: 12px 16px;
    box-shadow: 0 2px 6px rgba(8, 26, 62, 0.06);
}

/* ---------- Encabezado con logo a la izquierda ---------- */
.sider-header {
    background: linear-gradient(90deg, #081A3E 0%, #0E295E 100%);
    padding: 18px 24px;
    border-radius: 10px;
    display: flex;
    align-items: center;
    gap: 20px;
    border-bottom: 4px solid #D90429;
    margin-bottom: 18px;
    box-shadow: 0 4px 12px rgba(8, 26, 62, 0.14);
}
.sider-logo-box {
    background-color: #FFFFFF;
    padding: 8px 14px;
    border-radius: 8px;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
}
.sider-logo-box img {
    height: 42px;
    width: auto;
    display: block;
}
.sider-header-text h1 {
    font-size: 1.65rem !important;
    font-weight: 700 !important;
    margin: 0 0 4px 0 !important;
    padding: 0 !important;
    line-height: 1.2 !important;
}
.sider-header-text p {
    font-size: 0.92rem !important;
    margin: 0 !important;
    line-height: 1.35 !important;
}

.sider-header, .sider-header *, .sider-header h1, .sider-header h2, .sider-header h3,
.sider-header p, .sider-header span, .sider-header div,
.sider-header-text, .sider-header-text * {
    color: #FFFFFF !important;
}
.sider-header .sider-logo-box, .sider-header .sider-logo-box * {
    color: #D90429 !important;
}

/* ---------- Botones ---------- */
.stButton > button, .stDownloadButton > button,
[data-testid="stFormSubmitButton"] > button, [data-testid="stFileUploader"] button {
    background-color: #0B2559 !important;
    border: 1px solid #0B2559 !important;
    border-radius: 6px !important;
    font-weight: 600 !important;
}
.stButton > button, .stButton > button *,
.stDownloadButton > button, .stDownloadButton > button *,
[data-testid="stFormSubmitButton"] > button, [data-testid="stFormSubmitButton"] > button *,
[data-testid="stFileUploader"] button, [data-testid="stFileUploader"] button * {
    color: #FFFFFF !important;
}
.stButton > button:hover, .stDownloadButton > button:hover,
[data-testid="stFormSubmitButton"] > button:hover, [data-testid="stFileUploader"] button:hover {
    background-color: #D90429 !important;
    border-color: #D90429 !important;
}
.stButton > button:hover *, .stDownloadButton > button:hover *,
[data-testid="stFormSubmitButton"] > button:hover *, [data-testid="stFileUploader"] button:hover * {
    color: #FFFFFF !important;
}
</style>
"""

st.markdown(ESTILO_CSS, unsafe_allow_html=True)

_logo = logo_base64()
_logo_html = (
    f'<div class="sider-logo-box"><img src="data:image/png;base64,{_logo}" alt="SIDERPERÚ"></div>'
    if _logo
    else '<div class="sider-logo-box"><span style="font-weight:800;font-size:1.1rem;">SIDERPERÚ</span></div>'
)
st.markdown(
    f"""
    <div class="sider-header">
        {_logo_html}
        <div class="sider-header-text">
            <h1>Asistente IA – Gestión de Reclamos</h1>
            <p>Carga una guía de remisión y obtén los reclamos clasificados, las cantidades
            calculadas y comentarios listos para copiar. Es una herramienta de apoyo:
            el analista siempre valida el resultado.</p>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

# ------------------------------------------------------------------
# ACCESO CON USUARIO Y CONTRASEÑA
# ------------------------------------------------------------------
MAX_INTENTOS = 5
SEGUNDOS_BLOQUEO = 60


def usuarios_configurados() -> dict:
    try:
        return {str(k).strip().lower(): str(v) for k, v in dict(st.secrets["usuarios"]).items()}
    except Exception:
        return {}


def verificar_credenciales(usuario: str, clave: str) -> bool:
    esperado = usuarios_configurados().get(usuario.strip().lower())
    if esperado is None:
        hmac.compare_digest(b"x", b"y")
        return False
    return hmac.compare_digest(clave.encode("utf-8"), esperado.encode("utf-8"))


def cerrar_sesion():
    st.session_state.clear()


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
- Para TUBOS (productos cuya descripción indica tubo o tubería), el único motivo válido es "Faltante".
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
    t = re.sub(r'[\s"”″“\']', "", str(m).lower()).replace(",", ".")
    mm = re.fullmatch(r"[ø⌀]?(\d+(?:\.\d+)?)(mm)?", t)
    if mm:
        num = float(mm.group(1))
        t = f"{int(num) if num == int(num) else num}mm"
    t = EQUIVALENCIAS.get(t, t)
    return re.sub(r'[\s"”″“\']', "", str(t).lower())


def normalizar_medida(m) -> str:
    return EQUIVALENCIAS.get(clave_medida(m), str(m).strip())


def clasificar_tipo_producto(producto: str, reclamo_oficial: str = "") -> str:
    """Clasifica el producto en Tubos, Varillas u Otros según su descripción y denominación."""
    texto = sin_tildes(f"{producto} {reclamo_oficial}")
    if any(k in texto for k in ("tubo", "tub.", "tub ", "tuberia", "caneria")) or "faltante de material [l]" in texto:
        return "Tubos"
    if any(k in texto for k in ("varilla", "barra", "bc ", "bc-", "corrug", "alambron")):
        return "Varillas"
    return "Otros"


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
    s = set()
    for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(mm|m)\b", str(texto).lower()):
        v = float(n) * (1000 if u == "m" else 1)
        if v >= 1000:
            s.add(int(v))
    return s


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
    for col in df.columns:
        if col in excluir:
            continue
        if any(p in sin_tildes(col) for p in palabras):
            return col
    return None


def detectar_columnas(cat: pd.DataFrame) -> dict:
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


def procedencia_oficial(p) -> str:
    t = sin_tildes(p).strip()
    if t.startswith("nac"):
        return "NACIONAL"
    if t.startswith("imp"):
        return "IMPORTADO"
    return str(p).strip().upper()


def aplicar_matriz(reclamos) -> None:
    """Aplica la matriz oficial y la regla exclusiva de Tubos ('Faltante de Material [L]')."""
    for r in reclamos:
        es_tubo = clasificar_tipo_producto(r.get("producto", ""), r.get("reclamo_oficial", "")) == "Tubos"
        if es_tubo:
            r["motivo"] = REGLA_TUBOS["motivo"]
            r["reclamo_oficial"] = REGLA_TUBOS["reclamo_oficial"]
            r["area"] = REGLA_TUBOS["area"]
            if not es_vacio(r.get("procedencia")):
                r["procedencia"] = procedencia_oficial(r.get("procedencia", ""))
            continue

        regla = MATRIZ_RECLAMOS.get(procedencia_oficial(r.get("procedencia", "")))
        if not regla:
            continue
        r["procedencia"] = procedencia_oficial(r.get("procedencia", ""))
        if regla.get("area"):
            r["area"] = regla["area"]
        oficial = regla.get(r.get("motivo"), "")
        if oficial:
            r["reclamo_oficial"] = oficial


def asignar_por_items(reclamos, items) -> list:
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

    for r in reclamos:
        r["motivo"] = normalizar_motivo(r.get("motivo", ""))

    avisos += asignar_por_items(reclamos, res.get("items_guia", []))
    avisos += revisar_paquetes(reclamos)

    for i, r in enumerate(reclamos, start=1):
        if clasificar_tipo_producto(r.get("producto", ""), r.get("reclamo_oficial", "")) == "Tubos":
            r["motivo"] = REGLA_TUBOS["motivo"]
        elif es_vacio(r.get("motivo")):
            r["motivo"] = MOTIVO_POR_DEFECTO
            avisos.append(
                f"Fila {i}: la guía no indica el motivo; se asignó '{MOTIVO_POR_DEFECTO}' "
                "por regla configurada. Confírmalo."
            )

    avisos += completar_desde_catalogo(reclamos, cat)
    aplicar_matriz(reclamos)

    for r in reclamos:
        if es_vacio(r.get("area")):
            vecinas = [
                x["area"] for x in reclamos
                if not es_vacio(x.get("area"))
                and x.get("procedencia") == r.get("procedencia")
                and x.get("motivo") == r.get("motivo")
            ]
            r["area"] = vecinas[0] if vecinas else "Pendiente de validación"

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
    solo_temporal = True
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
                break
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
    d = df.copy()
    d["cantidad_num"] = pd.to_numeric(d["cantidad"], errors="coerce")
    d = d.dropna(subset=["cantidad_num"])
    if d.empty:
        return pd.DataFrame()
    if "reclamo_oficial" not in d.columns:
        d["reclamo_oficial"] = ""
    if "producto" not in d.columns:
        d["producto"] = ""

    # Asegura regla de Tubos incluso si el analista agregó una fila manual de tubo en la tabla
    for idx, fila in d.iterrows():
        if clasificar_tipo_producto(fila.get("producto", ""), fila.get("reclamo_oficial", "")) == "Tubos":
            d.at[idx, "motivo"] = REGLA_TUBOS["motivo"]
            d.at[idx, "reclamo_oficial"] = REGLA_TUBOS["reclamo_oficial"]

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
        res = res.drop(columns=["Reclamo oficial"])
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
            import pymupdf
            doc = pymupdf.open(stream=archivo.getvalue(), filetype="pdf")
            total = doc.page_count
            for n in range(min(total, MAX_PAGINAS_VISTA)):
                imagen = doc.load_page(n).get_pixmap(dpi=110).tobytes("png")
                st.image(imagen, caption=f"Página {n + 1} de {total}", width="stretch")
            if total > MAX_PAGINAS_VISTA:
                st.caption(f"Se muestran las primeras {MAX_PAGINAS_VISTA} páginas; la IA analiza el PDF completo.")
        except Exception:
            st.info("PDF cargado correctamente. No se pudo mostrar la vista previa "
                    "(agrega 'pymupdf' a requirements.txt), pero el archivo se puede analizar igual.")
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
                st.code(c, language=None)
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
# HISTORIAL PERSISTENTE Y SINCRONIZADO EN GITHUB GIST (MULTIUSUARIO)
# ------------------------------------------------------------------
GIST_ARCHIVO_DEFECTO = "historial_siderperu.json"


@st.cache_resource
def _obtener_lock_gist() -> threading.RLock:
    return threading.RLock()


def _gist_config():
    try:
        token = str(st.secrets.get("GIST_TOKEN", st.secrets.get("GITHUB_TOKEN", ""))).strip()
        gist_id = str(st.secrets.get("GIST_ID", "")).strip()
        nombre = str(st.secrets.get("GIST_FILENAME", GIST_ARCHIVO_DEFECTO)).strip() or GIST_ARCHIVO_DEFECTO
    except Exception:
        return None
    if not token or not gist_id:
        return None
    return token, gist_id, nombre


def _gist_peticion(token: str, gist_id: str, cuerpo=None) -> dict:
    req = urllib.request.Request(
        f"https://api.github.com/gists/{gist_id}",
        data=json.dumps(cuerpo).encode("utf-8") if cuerpo is not None else None,
        method="PATCH" if cuerpo is not None else "GET",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "asistente-reclamos-siderperu",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _gist_leer_lista(token: str, gist_id: str, nombre: str) -> list:
    datos = _gist_peticion(token, gist_id)
    archivo = (datos.get("files") or {}).get(nombre)
    if not archivo:
        return []
    contenido = archivo.get("content") or ""
    if archivo.get("truncated") and archivo.get("raw_url"):
        req = urllib.request.Request(
            archivo["raw_url"],
            headers={"Authorization": f"Bearer {token}", "User-Agent": "asistente-reclamos-siderperu"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            contenido = resp.read().decode("utf-8")
    lista = json.loads(contenido) if contenido.strip() else []
    return [h for h in lista if isinstance(h, dict)] if isinstance(lista, list) else []


def _gist_escribir_lista(token: str, gist_id: str, nombre: str, lista: list) -> None:
    contenido = json.dumps(lista, ensure_ascii=False, default=str)
    _gist_peticion(token, gist_id, {"files": {nombre: {"content": contenido}}})


def cargar_historial_gist(forzar_remoto: bool = True) -> list:
    cfg = _gist_config()
    if cfg is None:
        st.session_state["gist_estado"] = "sin_config"
        return st.session_state.get("historial", [])

    if not forzar_remoto and "historial" in st.session_state:
        return st.session_state["historial"]

    lock = _obtener_lock_gist()
    with lock:
        try:
            lista = _gist_leer_lista(*cfg)
            st.session_state["gist_estado"] = "ok"
            st.session_state["historial"] = lista
            return lista
        except Exception:
            st.session_state["gist_estado"] = "error_lectura"
            return st.session_state.get("historial", [])


def _transaccion_gist(operacion_fn) -> list:
    cfg = _gist_config()
    lock = _obtener_lock_gist()
    with lock:
        if cfg is None:
            st.session_state["gist_estado"] = "sin_config"
            actual = st.session_state.get("historial", [])
            nuevo = operacion_fn(copy.deepcopy(actual))
            st.session_state["historial"] = nuevo
            return nuevo

        token, gist_id, nombre = cfg
        try:
            remoto = _gist_leer_lista(token, gist_id, nombre)
            actualizado = operacion_fn(remoto)

            vistos_ids = set()
            vistos_guias = set()
            limpio = []
            for item in actualizado:
                item_id = str(item.get("id") or "")
                num_guia = str(item.get("numero_guia") or "").strip()
                es_guia_valida = bool(num_guia) and num_guia.lower() not in VACIOS

                if item_id in vistos_ids:
                    continue
                if es_guia_valida and num_guia in vistos_guias:
                    continue

                vistos_ids.add(item_id)
                if es_guia_valida:
                    vistos_guias.add(num_guia)
                limpio.append(item)

            _gist_escribir_lista(token, gist_id, nombre, limpio)
            st.session_state["historial"] = limpio
            st.session_state["gist_estado"] = "ok"
            return limpio
        except Exception:
            st.session_state["gist_estado"] = "error_escritura"
            return st.session_state.get("historial", [])


if "historial" not in st.session_state:
    cargar_historial_gist(forzar_remoto=True)


def guardar_en_historial(res: dict, huella: str = "") -> str:
    dg = res.get("datos_generales", {})
    numero = str(dg.get("numero_guia") or "").strip()
    nuevo_id = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    nuevo = {
        "id": nuevo_id,
        "hora": datetime.now(HUSO_PERU).strftime("%d/%m/%Y %H:%M"),
        "analista": st.session_state.get("usuario", ""),
        "numero_guia": numero or "No identificado",
        "doc_sap": str(dg.get("doc_sap") or ""),
        "cliente": str(dg.get("cliente") or ""),
        "fecha": str(dg.get("fecha") or ""),
        "huella": huella,
        "resultado": copy.deepcopy(res),
    }

    def _insertar(lista_remota: list) -> list:
        filtrada = lista_remota
        if numero and numero.lower() not in VACIOS:
            filtrada = [h for h in lista_remota if str(h.get("numero_guia") or "").strip() != numero]
        if huella:
            filtrada = [h for h in filtrada if h.get("huella") != huella]
        filtrada.insert(0, nuevo)
        return filtrada

    _transaccion_gist(_insertar)
    return nuevo_id


def actualizar_reclamos_en_historial(id_registro: str, nuevos_reclamos: list) -> None:
    def _actualizar(lista_remota: list) -> list:
        for h in lista_remota:
            if h.get("id") == id_registro:
                h.setdefault("resultado", {})["reclamos"] = copy.deepcopy(nuevos_reclamos)
                break
        return lista_remota

    _transaccion_gist(_actualizar)


def abrir_historial(id_):
    historial_actual = cargar_historial_gist(forzar_remoto=True)
    for h in historial_actual:
        if h.get("id") == id_:
            st.session_state["resultado"] = copy.deepcopy(h["resultado"])
            st.session_state["actual_id"] = id_
            st.toast("Guía cargada. Ve a la pestaña «Analizar guía» para verla y editarla.")
            return


def borrar_del_historial(id_):
    def _eliminar(lista_remota: list) -> list:
        return [h for h in lista_remota if h.get("id") != id_]

    _transaccion_gist(_eliminar)
    if st.session_state.get("actual_id") == id_:
        st.session_state.pop("resultado", None)
        st.session_state.pop("actual_id", None)


def buscar_por_huella(huella: str):
    if not huella:
        return None
    historial_actual = cargar_historial_gist(forzar_remoto=True)
    return next((h for h in historial_actual if h.get("huella") == huella), None)


def normalizar_busqueda(t) -> str:
    return re.sub(r"[\s\-_]", "", str(t).lower())


def historial_a_excel(historial) -> bytes:
    filas = []
    for h in historial:
        dg = h.get("resultado", {}).get("datos_generales", {})
        df = pd.DataFrame(h.get("resultado", {}).get("reclamos", []))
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


def _parsear_fecha_registro(texto_fecha: str):
    """Convierte 'dd/mm/yyyy HH:MM' o 'dd/mm/yyyy' o 'yyyy-mm-dd' a objeto date."""
    t = str(texto_fecha or "").strip()
    if not t:
        return None
    solo_fecha = t.split()[0]
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(solo_fecha, fmt).date()
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------
# PESTAÑAS
# ------------------------------------------------------------------
tab1, tab2, tab3 = st.tabs(["📄 Analizar guía", "🕘 Historial", "📊 Reportes"])


# ===================== PESTAÑA 1: ANALIZAR =====================
def _reclamos_normalizados(lista) -> list:
    df = pd.DataFrame(lista).reindex(columns=COLUMNAS)
    for idx, fila in df.iterrows():
        if clasificar_tipo_producto(fila.get("producto", ""), fila.get("reclamo_oficial", "")) == "Tubos":
            df.at[idx, "motivo"] = REGLA_TUBOS["motivo"]
            df.at[idx, "reclamo_oficial"] = REGLA_TUBOS["reclamo_oficial"]
            df.at[idx, "area"] = REGLA_TUBOS["area"]
    return df.astype(object).where(df.notna(), "").to_dict("records")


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
                    f"Se usará → código: {cols_cat['cod']} · producto: {cols_cat.get('producto') or '–'} · "
                    f"procedencia: {cols_cat.get('procedencia') or '–'} · área: {cols_cat.get('area') or '–'}"
                )
        if archivo:
            st.success(f"Archivo cargado: {archivo.name}")
    with col_b:
        if archivo:
            mostrar_vista_previa(archivo)

    st.header("2. Analizar documento")

    huella = hashlib.sha256(archivo.getvalue()).hexdigest() if archivo else ""
    previo = buscar_por_huella(huella) if archivo else None
    forzar = False
    if previo:
        analista_previo = previo.get("analista") or "otro usuario"
        st.info(
            f"Esta guía ya fue analizada el {previo['hora']} por **{analista_previo}**. "
            "Se reutilizará el resultado guardado, sin gastar una solicitud de IA."
        )
        forzar = st.checkbox("Volver a analizar de todos modos", key="forzar_analisis")

    if st.button("Analizar guía", type="primary", disabled=archivo is None):
        if previo and not forzar:
            st.session_state["resultado"] = copy.deepcopy(previo["resultado"])
            st.session_state["actual_id"] = previo["id"]
            st.success("Se reutilizó el resultado guardado de esta guía (no se usó la IA).")
        else:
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
                st.session_state["actual_id"] = guardar_en_historial(resultado, huella)
                st.success(f"Análisis terminado (modelo: {modelo}). Revisa y valida los resultados.")
            except Exception as e:
                st.error(str(e))

    res = st.session_state.get("resultado")
    if res:
        st.header("3. Resultados")
        actual = st.session_state.get("actual_id", "actual")
        df_editado = mostrar_resultado(res, actual, editable=True)
        if not df_editado.empty:
            nuevos = _reclamos_normalizados(df_editado.to_dict("records"))
            registro_local = next(
                (h for h in st.session_state.get("historial", []) if h.get("id") == actual), None
            )
            if registro_local and _reclamos_normalizados(
                registro_local.get("resultado", {}).get("reclamos", [])
            ) != nuevos:
                actualizar_reclamos_en_historial(actual, nuevos)


# ===================== PESTAÑA 2: HISTORIAL =====================
@st.fragment(run_every=8)
def renderizar_panel_historial():
    col_titulo, col_sync = st.columns([4, 1])
    with col_titulo:
        st.header("Historial de guías analizadas")
    with col_sync:
        st.write("")
        if st.button("🔄 Actualizar", key="btn_sync_historial", help="Sincronizar guías analizadas por otros usuarios"):
            cargar_historial_gist(forzar_remoto=True)
            st.rerun()

    historial = cargar_historial_gist(forzar_remoto=True)

    estado_gist = st.session_state.get("gist_estado", "sin_config")
    if estado_gist == "ok":
        st.caption(
            "☁️ Sincronizado automáticamente con GitHub Gist (historial compartido entre todos los analistas). "
            "Incluye solo los resultados, nunca los archivos de las guías."
        )
    elif estado_gist == "sin_config":
        st.warning(
            "El historial no está conectado a GitHub Gist (faltan GIST_TOKEN y GIST_ID en Secrets): "
            "solo dura mientras la página esté abierta. Descarga el Excel si necesitas conservarlo."
        )
    elif estado_gist == "error_lectura":
        st.warning(
            "No se pudo conectar con GitHub Gist en este momento. Mostrando la última copia en caché."
        )
    else:
        st.warning("No se pudo guardar el último cambio en GitHub Gist. Se volverá a intentar en el siguiente cambio.")

    if not historial:
        st.info("Aún no hay guías analizadas. Analiza una en la pestaña «Analizar guía».")
        return

    busqueda = st.text_input(
        "🔎 Buscar por número de guía",
        placeholder="Ejemplo: T001-00108985 o 108985",
        help="También filtra por DOC SAP o cliente.",
        key="busqueda_historial_input",
    )
    q = normalizar_busqueda(busqueda)
    encontradas = [
        h for h in historial
        if not q
        or q in normalizar_busqueda(h.get("numero_guia", ""))
        or q in normalizar_busqueda(h.get("doc_sap", ""))
        or q in normalizar_busqueda(h.get("cliente", ""))
    ]
    st.write(f"Mostrando **{len(encontradas)}** de **{len(historial)}** guías.")

    st.download_button(
        "⬇️ Descargar historial (Excel)",
        data=historial_a_excel(historial),
        file_name="historial_reclamos.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="descargar_historial_excel",
    )

    if not encontradas:
        st.warning("No se encontraron guías con esa búsqueda.")
        return

    for h in encontradas:
        n = len(h.get("resultado", {}).get("reclamos", []))
        titulo = (
            f"{h.get('numero_guia', 'No identificado')} · "
            f"{h.get('cliente') or 'Cliente no identificado'} · "
            f"{h.get('fecha', '')} – {n} reclamo(s)"
        )
        with st.expander(titulo):
            st.caption(f"Analizada el {h.get('hora', '')} por **{h.get('analista') or '–'}**")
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


with tab2:
    renderizar_panel_historial()


# ===================== PESTAÑA 3: REPORTES Y GRÁFICOS =====================
@st.fragment(run_every=8)
def renderizar_panel_reportes():
    col_t, col_b = st.columns([4, 1])
    with col_t:
        st.header("📊 Reporte diario de reclamos")
    with col_b:
        st.write("")
        if st.button("🔄 Actualizar datos", key="btn_sync_reportes"):
            cargar_historial_gist(forzar_remoto=True)
            st.rerun()

    historial = cargar_historial_gist(forzar_remoto=True)
    if not historial:
        st.info("Aún no hay guías analizadas para generar estadísticas. Analiza una guía primero.")
        return

    hoy_peru = datetime.now(HUSO_PERU).date()
    f1, f2, f3 = st.columns([1.2, 1.3, 1.5])
    with f1:
        modo_fecha = st.radio(
            "Tipo de filtro",
            ["Un día específico", "Rango de fechas"],
            horizontal=True,
            key="rep_modo_fecha",
        )
    with f2:
        if modo_fecha == "Un día específico":
            fecha_sel = st.date_input(
                "Selecciona la fecha",
                value=hoy_peru,
                format="DD/MM/YYYY",
                key="rep_fecha_unica",
            )
            fecha_ini, fecha_fin = fecha_sel, fecha_sel
        else:
            rango = st.date_input(
                "Selecciona el rango",
                value=(hoy_peru, hoy_peru),
                format="DD/MM/YYYY",
                key="rep_rango_fechas",
            )
            if isinstance(rango, tuple) and len(rango) == 2:
                fecha_ini, fecha_fin = rango
            elif isinstance(rango, tuple) and len(rango) == 1:
                fecha_ini = fecha_fin = rango[0]
            else:
                fecha_ini = fecha_fin = rango
    with f3:
        criterio_fecha = st.selectbox(
            "Filtrar por",
            ["Fecha de análisis (registro)", "Fecha de emisión de la guía"],
            key="rep_criterio_fecha",
        )

    guias_filtradas = []
    for h in historial:
        campo_fecha = h.get("hora", "") if criterio_fecha.startswith("Fecha de análisis") else h.get("fecha", "")
        dt = _parsear_fecha_registro(campo_fecha)
        if dt and fecha_ini <= dt <= fecha_fin:
            guias_filtradas.append(h)

    etiqueta_periodo = (
        fecha_ini.strftime("%d/%m/%Y")
        if fecha_ini == fecha_fin
        else f"{fecha_ini.strftime('%d/%m/%Y')} al {fecha_fin.strftime('%d/%m/%Y')}"
    )
    st.caption(f"☁️ Datos sincronizados automáticamente con GitHub Gist · Periodo consultado: **{etiqueta_periodo}**")

    if not guias_filtradas:
        st.warning(f"No se encontraron guías reclamadas para el **{etiqueta_periodo}** bajo el criterio seleccionado.")
        return

    registros = []
    resumen_guias = []
    for h in guias_filtradas:
        reclamos = h.get("resultado", {}).get("reclamos", [])
        total_guia = 0
        for r in reclamos:
            cant = pd.to_numeric(r.get("cantidad"), errors="coerce")
            cant_val = int(cant) if pd.notna(cant) else 0
            total_guia += cant_val
            prod = str(r.get("producto") or "").strip()
            oficial = str(r.get("reclamo_oficial") or "").strip()
            tipo_prod = clasificar_tipo_producto(prod, oficial)

            if tipo_prod == "Tubos":
                motivo = REGLA_TUBOS["motivo"]
                reclamo_mostrar = REGLA_TUBOS["reclamo_oficial"]
                area_mostrar = REGLA_TUBOS["area"]
            else:
                motivo = normalizar_motivo(r.get("motivo", "")) or "No identificado"
                reclamo_mostrar = oficial or motivo
                area_mostrar = str(r.get("area") or "Pendiente").strip()

            registros.append({
                "Guía": h.get("numero_guia", "No identificado"),
                "Cliente": h.get("cliente", ""),
                "Analista": h.get("analista", ""),
                "Tipo producto": tipo_prod,
                "Producto": prod or "Sin descripción",
                "Medida": normalizar_medida(r.get("medida", "")) or "Sin medida",
                "Motivo": motivo,
                "Reclamo oficial": reclamo_mostrar,
                "Procedencia": procedencia_oficial(r.get("procedencia", "")) or "PENDIENTE",
                "Área": area_mostrar,
                "Cantidad": cant_val,
            })
        resumen_guias.append({
            "Número de guía": h.get("numero_guia", "No identificado"),
            "DOC SAP": h.get("doc_sap", ""),
            "Cliente": h.get("cliente", ""),
            "Fecha guía": h.get("fecha", ""),
            "Registrada el": h.get("hora", ""),
            "Analista": h.get("analista", ""),
            "Total unidades reclamadas": total_guia,
        })

    df_rep = pd.DataFrame(registros)

    total_guias = len(guias_filtradas)
    total_unidades = int(df_rep["Cantidad"].sum()) if not df_rep.empty else 0

    df_varillas = df_rep[df_rep["Tipo producto"] == "Varillas"] if not df_rep.empty else pd.DataFrame()
    df_tubos = df_rep[df_rep["Tipo producto"] == "Tubos"] if not df_rep.empty else pd.DataFrame()
    df_otros = df_rep[df_rep["Tipo producto"] == "Otros"] if not df_rep.empty else pd.DataFrame()

    total_varillas = int(df_varillas["Cantidad"].sum()) if not df_varillas.empty else 0
    var_cortas = int(df_varillas[df_varillas["Motivo"] == "Barra corta"]["Cantidad"].sum()) if not df_varillas.empty else 0
    var_faltantes = int(df_varillas[df_varillas["Motivo"] == "Faltante"]["Cantidad"].sum()) if not df_varillas.empty else 0
    total_tubos = int(df_tubos["Cantidad"].sum()) if not df_tubos.empty else 0

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Guías reclamadas", f"{total_guias}")
    k2.metric("Total unidades reclamadas", f"{total_unidades}")
    k3.metric(
        "Varillas reclamadas",
        f"{total_varillas}",
        delta=f"Faltantes: {var_faltantes} · Cortas: {var_cortas}",
        delta_color="off",
    )
    k4.metric(
        "Tubos reclamados",
        f"{total_tubos}",
        delta=f"{REGLA_TUBOS['reclamo_oficial']}",
        delta_color="off",
    )

    st.divider()

    st.subheader("1. Resumen por familia de producto (Varillas y Tubos)")
    col_var, col_tub = st.columns(2)

    with col_var:
        st.markdown("#### 🔩 Varillas (Barras cortas y Faltantes)")
        if df_varillas.empty:
            st.info("No hubo reclamos de varillas en esta fecha.")
        else:
            res_var_motivo = (
                df_varillas.groupby("Motivo", as_index=False)["Cantidad"]
                .sum()
                .rename(columns={"Cantidad": "Unidades"})
            )
            st.dataframe(res_var_motivo, width="stretch", hide_index=True)

            res_var_medida = (
                df_varillas.pivot_table(
                    index="Medida",
                    columns="Motivo",
                    values="Cantidad",
                    aggfunc="sum",
                    fill_value=0,
                )
                .reset_index()
            )
            for col_req in ("Faltante", "Barra corta"):
                if col_req not in res_var_medida.columns:
                    res_var_medida[col_req] = 0
            cols_num = [c for c in res_var_medida.columns if c != "Medida"]
            res_var_medida["Total"] = res_var_medida[cols_num].sum(axis=1)
            st.caption("Detalle de varillas por medida:")
            st.dataframe(res_var_medida, width="stretch", hide_index=True)

    with col_tub:
        st.markdown(f"#### 🛠️ Tubos ({REGLA_TUBOS['reclamo_oficial']})")
        if df_tubos.empty:
            st.info("No hubo reclamos de tubos en esta fecha.")
        else:
            res_tub_total = pd.DataFrame([
                {"Reclamo oficial": REGLA_TUBOS["reclamo_oficial"], "Unidades": total_tubos}
            ])
            st.dataframe(res_tub_total, width="stretch", hide_index=True)

            res_tub_medida = (
                df_tubos.groupby(["Medida", "Reclamo oficial"], as_index=False)["Cantidad"]
                .sum()
                .rename(columns={"Cantidad": "Unidades"})
            )
            st.caption("Detalle de tubos por medida:")
            st.dataframe(res_tub_medida, width="stretch", hide_index=True)

    if not df_otros.empty:
        with st.expander(f"Ver otros productos sin clasificar como tubo o varilla ({int(df_otros['Cantidad'].sum())} und.)"):
            st.dataframe(
                df_otros.groupby(["Producto", "Medida", "Motivo"], as_index=False)["Cantidad"].sum(),
                width="stretch",
                hide_index=True,
            )

    st.divider()

    st.subheader("2. Gráficos del periodo")
    if not df_rep.empty and total_unidades > 0:
        g1, g2 = st.columns(2)

        with g1:
            st.markdown("**Varillas vs. Tubos según motivo de reclamo**")
            datos_g1 = (
                df_rep.groupby(["Tipo producto", "Motivo"], as_index=False)["Cantidad"]
                .sum()
            )
            escala_motivos = alt.Scale(
                domain=["Faltante", "Barra corta", "Sobrante"],
                range=["#0B2559", "#D90429", "#0D9488"],
            )
            barras_g1 = (
                alt.Chart(datos_g1)
                .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
                .encode(
                    x=alt.X("Tipo producto:N", title="Familia de producto", axis=alt.Axis(labelAngle=0)),
                    y=alt.Y("Cantidad:Q", title="Unidades reclamadas"),
                    xOffset="Motivo:N",
                    color=alt.Color("Motivo:N", scale=escala_motivos, title="Motivo"),
                    tooltip=["Tipo producto", "Motivo", "Cantidad"],
                )
            )
            etiquetas_g1 = barras_g1.mark_text(dy=-6, fontWeight="bold", color="#111827").encode(
                text="Cantidad:Q"
            )
            st.altair_chart((barras_g1 + etiquetas_g1).properties(height=320), width="stretch")

        with g2:
            st.markdown("**Unidades reclamadas por medida y motivo**")
            datos_g2 = (
                df_rep.groupby(["Medida", "Motivo"], as_index=False)["Cantidad"]
                .sum()
            )
            barras_g2 = (
                alt.Chart(datos_g2)
                .mark_bar(cornerRadiusTopRight=4, cornerRadiusBottomRight=4)
                .encode(
                    y=alt.Y("Medida:N", sort="-x", title="Medida"),
                    x=alt.X("Cantidad:Q", title="Unidades reclamadas"),
                    color=alt.Color("Motivo:N", scale=escala_motivos, title="Motivo"),
                    tooltip=["Medida", "Motivo", "Cantidad"],
                )
            )
            st.altair_chart(barras_g2.properties(height=320), width="stretch")

        g3, g4 = st.columns(2)
        with g3:
            st.markdown("**Distribución por área responsable**")
            datos_area = df_rep.groupby("Área", as_index=False)["Cantidad"].sum()
            dona_area = (
                alt.Chart(datos_area)
                .mark_arc(innerRadius=55, outerRadius=110)
                .encode(
                    theta=alt.Theta("Cantidad:Q"),
                    color=alt.Color(
                        "Área:N",
                        scale=alt.Scale(range=["#0B2559", "#D90429", "#2B6CB0", "#64748B"]),
                        title="Área",
                    ),
                    tooltip=["Área", "Cantidad"],
                )
            )
            st.altair_chart(dona_area.properties(height=280), width="stretch")

        with g4:
            st.markdown("**Unidades reclamadas por guía**")
            datos_guia = (
                df_rep.groupby(["Guía", "Tipo producto"], as_index=False)["Cantidad"]
                .sum()
            )
            barras_guia = (
                alt.Chart(datos_guia)
                .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
                .encode(
                    x=alt.X("Guía:N", title="Número de guía", axis=alt.Axis(labelAngle=-25)),
                    y=alt.Y("Cantidad:Q", title="Unidades"),
                    color=alt.Color(
                        "Tipo producto:N",
                        scale=alt.Scale(
                            domain=["Varillas", "Tubos", "Otros"],
                            range=["#0B2559", "#D90429", "#64748B"],
                        ),
                        title="Producto",
                    ),
                    tooltip=["Guía", "Tipo producto", "Cantidad"],
                )
            )
            st.altair_chart(barras_guia.properties(height=280), width="stretch")

    st.divider()

    st.subheader(f"3. Guías reclamadas ({total_guias})")
    df_guias_dia = pd.DataFrame(resumen_guias)
    st.dataframe(df_guias_dia, width="stretch", hide_index=True)

    st.download_button(
        f"⬇️ Descargar reporte del {etiqueta_periodo.replace('/', '-')} (Excel)",
        data=historial_a_excel(guias_filtradas),
        file_name=f"reporte_reclamos_{fecha_ini.strftime('%Y%m%d')}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="descargar_reporte_dia_excel",
    )


with tab3:
    renderizar_panel_reportes()
