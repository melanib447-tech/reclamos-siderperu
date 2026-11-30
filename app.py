import base64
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
# Modelos en orden de preferencia. Si uno agota su cuota diaria o no existe, se prueba el siguiente.
# Verifica los nombres y los límites gratuitos en https://ai.dev/rate-limit
MODELOS = ["gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
MAX_REINTENTOS = 3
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

# Matriz de clasificación del Excel "MEDIDAS Y SU CLASIFICACIÓN":
# según procedencia (y el área que el Excel asigna a cada material) se define el motivo oficial.
# El Excel marca con "-" los casos que la matriz no contempla.
MATRIZ_CLASIFICACION = {
    "IMPORTADO": {  # siempre LOGÍSTICA
        "Faltante de Varilla": "Error de estandarizado (Faltante)",
        "Barra corta": "Error de estandarizado (Corta)",
        "Sobrante": "Sobrantes de Producto [L]",
    },
    "NACIONAL_CALIDAD": {
        "Faltante de Varilla": "Faltante de Varilla",
        "Barra corta": "Barra Corta",
        "Sobrante": "Sobrantes de Producto [C]",
    },
    "NACIONAL_LOGISTICA": {
        "Faltante de Varilla": "Faltante de Material [L]",
        "Barra corta": "-",
        "Sobrante": "Sobrantes de Producto [L]",
    },
}

# Para medidas que NO estén en el catálogo Excel (opcional). Ejemplo:
# CATALOGO_MANUAL = {
#     "1/4": {"cod": "CODIGO_SAP_REAL", "producto": "NOMBRE REAL DEL PRODUCTO", "procedencia": "NACIONAL", "area": "CALIDAD"},
# }
CATALOGO_MANUAL = {}

COLUMNAS = ["codigo_sap", "producto", "medida", "procedencia", "motivo", "cantidad", "area", "origen"]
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
    .encabezado {background:#1F4E9C;color:white;padding:22px 28px;border-radius:10px;margin-bottom:18px;}
    .encabezado h1 {color:white;margin:0;font-size:1.8rem;}
    .encabezado p {margin:6px 0 0 0;color:#DCE6F5;}
    h2, h3 {color:#1F4E9C;}
    .stTabs [data-baseweb="tab"] {font-weight:600;font-size:1.05rem;}
    </style>
    <div class="encabezado">
      <h1>Asistente IA – Gestión de Reclamos SIDERPERÚ</h1>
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
- Equivalencia autorizada: 1/4" y 6 mm son la misma medida. Cualquier otra equivalencia solo si está
  en el catálogo entregado; si no, pendiente.
- El campo "motivo" debe ser exactamente "Faltante", "Barra corta" o "Sobrante". La clasificación
  oficial según la matriz la calcula la aplicación a partir de la procedencia y el área.
- La procedencia y el área SOLO se toman del catálogo/matriz entregados. Si no hay catálogo
  o el producto no aparece, procedencia = "Pendiente de validación". No la deduzcas por la medida.
- codigo_sap y producto: tómalos de la descripción impresa del ítem en la guía cuando aparezcan.
- Si una anotación es ilegible, no la completes: agrégala a "pendientes" pidiendo revisión humana.
- Si hay datos contradictorios, agrégalos a "advertencias".
- Nunca afirmes que un reclamo fue aprobado o solucionado.

Responde ÚNICAMENTE con JSON válido con esta forma:
{
  "datos_generales": {"numero_guia": "", "doc_sap": "", "cliente": "", "fecha": ""},
  "reclamos": [
    {"codigo_sap": "", "producto": "", "medida": "", "procedencia": "", "motivo": "",
     "cantidad": 0, "area": "", "origen": "texto exacto de la observación de donde sale"}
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


def clasificar(procedencia, area, motivo) -> str:
    """Motivo oficial de la matriz del Excel según procedencia, área y tipo de motivo.
    Devuelve "" si no hay datos suficientes y "-" si la matriz no contempla ese caso."""
    p = sin_tildes(procedencia if procedencia is not None else "")
    a = sin_tildes(area if area is not None else "")
    if "import" in p:
        perfil = MATRIZ_CLASIFICACION["IMPORTADO"]
    elif "nacional" in p and "calidad" in a:
        perfil = MATRIZ_CLASIFICACION["NACIONAL_CALIDAD"]
    elif "nacional" in p and "logistica" in a:
        perfil = MATRIZ_CLASIFICACION["NACIONAL_LOGISTICA"]
    else:
        return ""
    return perfil.get(normalizar_motivo(motivo if motivo is not None else ""), "")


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
    # (?<![\d.])(?<!\d\s): evita tomar "1/4" dentro de 1.1/4" o 1 1/4"
    for f in re.findall(r"(?<![\d.])(?<!\d\s)\d+\s*/\s*\d+", t):
        claves.add(clave_medida(f))
    for n in re.findall(r"(\d+(?:\.\d+)?)\s*mm", t):
        claves.add(clave_medida(n + "mm"))
    for n in re.findall(r"[ø⌀]\s*(\d+(?:\.\d+)?)", t):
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


def completar_desde_catalogo(reclamos, cat) -> list:
    avisos = []
    filas = []
    if not cat.empty:
        c_cod = buscar_col(cat, ["sap", "codigo", "cod"]) or buscar_col(cat, ["material"])
        c_prod = buscar_col(cat, ["producto", "descrip", "denominacion", "texto"])
        if not c_prod:  # p. ej. columna "SKU_Material"
            c_mat = buscar_col(cat, ["material"])
            c_prod = c_mat if c_mat != c_cod else None
        c_area = buscar_col(cat, ["area"])
        c_med = buscar_col(cat, ["medida", "diametro"])
        c_proc = buscar_col(cat, ["proced"])
        if c_cod:
            for _, f in cat.iterrows():
                cod = txt(f.get(c_cod))
                if es_vacio(cod):
                    continue
                prod = txt(f.get(c_prod)) if c_prod else ""
                med = txt(f.get(c_med)) if c_med else ""
                claves = claves_de_texto(f"{med} {prod}")
                if med:
                    claves.add(clave_medida(med))
                filas.append({
                    "cod": cod,
                    "producto": prod,
                    "procedencia": txt(f.get(c_proc)) if c_proc else "",
                    "area": txt(f.get(c_area)) if c_area else "",
                    "claves": claves,
                })
        else:
            avisos.append("No encontré la columna del código SAP en el catálogo.")
    else:
        avisos.append("No se cargó el catálogo (o no se pudo leer).")

    manual = {clave_medida(k): v for k, v in CATALOGO_MANUAL.items()}
    ref = set()
    for r in reclamos:
        if not es_vacio(r.get("producto")):
            ref |= largos(r["producto"])

    for i, r in enumerate(reclamos, start=1):
        key = clave_medida(r.get("medida", ""))
        cand = []
        if not es_vacio(r.get("codigo_sap")):
            cand = [x for x in filas if x["cod"] == str(r["codigo_sap"]).strip()]
        if not cand:
            cand = [x for x in filas if key in x["claves"]]

        # Si ya se conoce la procedencia, solo se consideran materiales de esa procedencia
        proc_r = "" if es_vacio(r.get("procedencia")) else sin_tildes(r["procedencia"]).strip()
        if cand and proc_r:
            mismas = [x for x in cand if sin_tildes(x["procedencia"]).strip() == proc_r]
            if mismas:
                cand = mismas
            else:
                avisos.append(
                    f"Fila {i}: el catálogo no tiene la medida {r.get('medida')} con procedencia "
                    f"{r.get('procedencia')}. Verifica la procedencia."
                )

        elegido = None
        if cand:
            codigos = {x["cod"] for x in cand}
            cand.sort(key=lambda x: (
                -len(largos(x["producto"]) & ref),
                not sin_tildes(x["producto"]).startswith("bc"),  # a igualdad, prefiere barras BC
            ))
            elegido = cand[0]
            if len(codigos) > 1:
                avisos.append(
                    f"Fila {i}: la medida {r.get('medida')} tiene varios códigos en el catálogo "
                    f"({', '.join(sorted(codigos))}). Se asignó {elegido['cod']}; verifícalo."
                )
        elif key in manual:
            m = manual[key]
            elegido = {"cod": m.get("cod", ""), "producto": m.get("producto", ""),
                       "procedencia": m.get("procedencia", ""), "area": m.get("area", "")}
        else:
            avisos.append(
                f"Fila {i}: la medida {r.get('medida')} no está en el catálogo. "
                "Agrégala al Excel o a CATALOGO_MANUAL en app.py."
            )

        if elegido:
            if es_vacio(r.get("codigo_sap")) and elegido["cod"]:
                r["codigo_sap"] = elegido["cod"]
            if es_vacio(r.get("producto")) and elegido["producto"]:
                r["producto"] = elegido["producto"]
            if es_vacio(r.get("procedencia")) and elegido["procedencia"]:
                r["procedencia"] = elegido["procedencia"]
            # El área la define el Excel para ese material (solo si coincide la procedencia)
            if elegido.get("area") and (
                sin_tildes(r.get("procedencia") or "").strip()
                == sin_tildes(elegido["procedencia"]).strip()
            ):
                r["area"] = elegido["area"]
    return avisos


def procesar_resultado(res: dict, cat) -> dict:
    reclamos = res.get("reclamos", [])
    avisos = []

    # 1. Motivos: mocha/mochas = Barra corta, etc.
    for r in reclamos:
        r["motivo"] = normalizar_motivo(r.get("motivo", ""))

    # 2. Código, producto y procedencia desde el catálogo
    avisos += completar_desde_catalogo(reclamos, cat)

    # 3. Motivo por defecto si la guía no lo indica
    for i, r in enumerate(reclamos, start=1):
        if es_vacio(r.get("motivo")):
            r["motivo"] = MOTIVO_POR_DEFECTO
            avisos.append(
                f"Fila {i}: la guía no indica el motivo; se asignó '{MOTIVO_POR_DEFECTO}' "
                "por regla configurada. Confírmalo."
            )

    # 4. Área: la define el Excel por material. Si falta: IMPORTADO siempre es LOGÍSTICA;
    #    en NACIONAL depende del material (CALIDAD o LOGÍSTICA), así que queda pendiente.
    for r in reclamos:
        if es_vacio(r.get("area")):
            if "import" in sin_tildes(r.get("procedencia") or ""):
                r["area"] = "LOGÍSTICA"
            else:
                r["area"] = "Pendiente de validación"

    # 4b. Casos que la matriz marca con "-"
    for i, r in enumerate(reclamos, start=1):
        if clasificar(r.get("procedencia"), r.get("area"), r.get("motivo")) == "-":
            avisos.append(
                f"Fila {i}: la matriz no contempla el motivo '{r.get('motivo')}' para material "
                "NACIONAL de LOGÍSTICA. Revísalo."
            )

    # 5. Lo que no se pudo completar queda vacío y se avisa en Validación
    for i, r in enumerate(reclamos, start=1):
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
def analizar_con_ia(archivo_bytes: bytes, mime: str, catalogo_txt: str) -> dict:
    """Envía la guía al modelo. Reintenta errores temporales y, si un modelo agotó su cuota
    diaria o no existe, prueba el siguiente de MODELOS."""
    client = genai.Client(api_key=st.secrets["GEMINI_API_KEY"])
    contenido = [
        types.Part.from_bytes(data=archivo_bytes, mime_type=mime),
        "Analiza esta guía de remisión.",
    ]
    if catalogo_txt:
        contenido.append(
            "CATÁLOGO / MATRIZ OFICIAL (única fuente para procedencia, área y equivalencias):\n"
            + catalogo_txt
        )
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        temperature=0,
    )
    detalles = []
    solo_cuota = True  # True mientras todos los fallos sean cuota diaria o modelo inexistente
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
                temporal = (
                    codigo in (429, 500, 503, 504)
                    or "503" in msg
                    or isinstance(e, json.JSONDecodeError)
                ) and not diaria
                if temporal and intento < MAX_REINTENTOS:
                    st.toast(f"El modelo {modelo} está ocupado. Reintentando ({intento}/{MAX_REINTENTOS - 1})…")
                    time.sleep(5 * intento if codigo == 429 else 2 * intento)
                    continue
                if not (diaria or no_existe):
                    solo_cuota = False
                detalles.append(f"{modelo}: {str(e)[:150]}")
                break  # pasa al siguiente modelo
    if solo_cuota and detalles:
        raise RuntimeError(
            "Se agotó la cuota diaria gratuita de la IA en todos los modelos configurados. "
            "Se renueva a medianoche (hora del Pacífico de EE. UU.), alrededor de las 3:00 a. m. en Perú. "
            "Puedes esperar, usar una clave de otro proyecto de Google AI Studio, o activar "
            "facturación en AI Studio (eso pasa a nivel de pago y puede generar costo)."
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
    d["medida_oficial"] = d["medida"].apply(normalizar_medida)
    d["motivo"] = d["motivo"].apply(normalizar_motivo)
    for c in ["procedencia", "area"]:
        d[c] = d[c].fillna("")
    d["clasificacion"] = d.apply(
        lambda f: clasificar(f["procedencia"], f["area"], f["motivo"]), axis=1
    )

    res = (
        d.groupby(["medida_oficial", "procedencia", "area", "motivo", "clasificacion"], dropna=False)
        .agg(
            Total=("cantidad_num", "sum"),
            Operación=(
                "cantidad_num",
                lambda s: " + ".join(str(int(x)) for x in s) + f" = {int(s.sum())}",
            ),
            Original=("medida", lambda s: ", ".join(sorted(set(map(str, s))))),
        )
        .reset_index()
    )
    res.columns = [
        "Medida", "Procedencia", "Área", "Motivo", "Clasificación",
        "Cantidad total", "Operación", "Medidas en la guía",
    ]
    res["Cantidad total"] = res["Cantidad total"].astype(int)

    def limpiar(m):
        return str(m).replace('"', "").replace("”", "").replace("″", "").strip()

    res["Comentario"] = res.apply(
        lambda f: f'{f["Cantidad total"]} de {limpiar(f["Medida"])};', axis=1
    )
    return res


def generar_comentarios(resumen: pd.DataFrame) -> list:
    comentarios = []
    for _, f in resumen.iterrows():
        motivo = str(f["Motivo"])
        unidad = "barras cortas" if "corta" in motivo.lower() else "unidades"
        clasif = str(f["Clasificación"] or "").strip()
        motivo_oficial = clasif if clasif not in ("", "-") else motivo
        area = str(f["Área"] or "").strip()
        destino = f"del área de {area}" if area and "pendiente" not in area.lower() else "del área responsable"
        comentarios.append(
            f'Se identificaron {f["Cantidad total"]} {unidad} de {f["Medida"]}, '
            f"correspondientes al motivo {motivo_oficial}, para revisión {destino};"
        )
    return comentarios


# ------------------------------------------------------------------
# PANTALLAS REUTILIZABLES
# ------------------------------------------------------------------
def mostrar_vista_previa(archivo):
    if archivo.type == "application/pdf":
        b64 = base64.b64encode(archivo.getvalue()).decode()
        st.markdown(
            f'<iframe src="data:application/pdf;base64,{b64}" width="100%" height="520"></iframe>',
            unsafe_allow_html=True,
        )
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
# HISTORIAL (solo resultados; nunca se guardan los PDF ni las imágenes)
# ------------------------------------------------------------------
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
    if numero:  # si la misma guía se analiza otra vez, se reemplaza para no duplicar
        st.session_state["historial"] = [
            h for h in st.session_state["historial"] if h["numero_guia"] != numero
        ]
    st.session_state["historial"].insert(0, nuevo)
    return nuevo["id"]


def abrir_historial(id_):
    for h in st.session_state["historial"]:
        if h["id"] == id_:
            st.session_state["resultado"] = copy.deepcopy(h["resultado"])
            st.session_state["actual_id"] = id_
            st.toast("Guía cargada. Ve a la pestaña «Analizar guía» para verla y editarla.")


def borrar_del_historial(id_):
    st.session_state["historial"] = [h for h in st.session_state["historial"] if h["id"] != id_]
    if st.session_state.get("actual_id") == id_:
        st.session_state.pop("resultado", None)
        st.session_state.pop("actual_id", None)


def vaciar_historial():
    st.session_state["historial"] = []
    st.session_state.pop("resultado", None)
    st.session_state.pop("actual_id", None)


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
                "Área": f["Área"],
                "Motivo": f["Motivo"],
                "Clasificación": f["Clasificación"],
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
        catalogo_txt = catalogo_df.to_csv(index=False) if not catalogo_df.empty else ""
        if cat:
            st.caption(
                f"Catálogo leído: {len(catalogo_df)} filas. "
                f"Columnas: {', '.join(map(str, catalogo_df.columns))}"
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
                datos = analizar_con_ia(archivo.getvalue(), archivo.type, catalogo_txt)
                modelo = datos.pop("_modelo", "")
                resultado = procesar_resultado(datos, catalogo_df)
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

        col_x, col_y = st.columns([1, 1])
        with col_x:
            st.download_button(
                "⬇️ Descargar historial (Excel)",
                data=historial_a_excel(historial),
                file_name="historial_reclamos.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        with col_y:
            st.button("🗑️ Vaciar historial", on_click=vaciar_historial)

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
