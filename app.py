import base64
from html import escape
import io
import unicodedata
import json
import re
import time

import pandas as pd
import streamlit as st
from google import genai
from google.genai import types

# ------------------------------------------------------------------
# CONFIGURACIÓN
# ------------------------------------------------------------------
MODELO = "gemini-4-hydrogen"  # verifica en Google AI Studio el modelo vigente
MAX_REINTENTOS = 3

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
# INSTRUCCIÓN DE SISTEMA (pega aquí las secciones 1–4 de tu documento
# cuando las tengas; abajo van las reglas de las secciones 4–11)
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
  unidades no recibidas (motivo "Faltante de Varilla"); "sobrante" = producto recibido en exceso (motivo "Sobrante").
  Reconoce abreviaturas y errores ortográficos cuando el contexto lo permita.
- Una guía puede tener varios motivos; una misma medida puede tener varios motivos.
- NO mezcles barras cortas con faltantes. NO confundas cantidad despachada con cantidad reclamada.
- La equivalencia entre medidas (ej. 1/4" y 6 mm) solo si está en el catálogo entregado; si no, pendiente.
- La procedencia y el área SOLO se toman del catálogo/matriz entregados. Si no hay catálogo
  o el producto no aparece, procedencia = "Pendiente de validación". No la deduzcas por la medida.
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
# FUNCIONES
# ------------------------------------------------------------------
def analizar_con_ia(archivo_bytes: bytes, mime: str, catalogo_txt: str) -> dict:
    """Envía la guía al modelo con reintentos limitados ante errores temporales (503, 429...)."""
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
    ultimo_error = None
    for intento in range(1, MAX_REINTENTOS + 1):
        try:
            resp = client.models.generate_content(model=MODELO, contents=contenido, config=config)
            return json.loads(resp.text)
        except Exception as e:
            ultimo_error = e
            codigo = getattr(e, "code", None)
            temporal = codigo in (429, 500, 503, 504) or "503" in str(e)
            if temporal and intento < MAX_REINTENTOS:
                st.toast(f"El modelo está ocupado. Reintentando ({intento}/{MAX_REINTENTOS - 1})…")
                time.sleep(2 * intento)
                continue
            break
    raise RuntimeError(f"No se pudo completar el análisis: {ultimo_error}")


def mostrar_vista_previa(archivo):
    if archivo.type == "application/pdf":
        b64 = base64.b64encode(archivo.getvalue()).decode()
        st.markdown(
            f'<iframe src="data:application/pdf;base64,{b64}" width="100%" height="520"></iframe>',
            unsafe_allow_html=True,
        )
    else:
        st.image(archivo, use_container_width=True)


# Equivalencias de medidas AUTORIZADAS. Solo agrega pares que estén en el catálogo oficial.
# Clave: medida escrita sin espacios ni comillas, en minúsculas -> medida oficial
EQUIVALENCIAS = {
    "1/4": '1/4"',
    "6mm": '1/4"',
}


def normalizar_medida(m) -> str:
    """Unifica medidas equivalentes (ej. 6 mm -> 1/4"). Si no hay equivalencia, deja la original."""
    original = str(m).strip()
    clave = re.sub(r'[\s"”″“\']', "", original.lower())
    return EQUIVALENCIAS.get(clave, original)


def construir_resumen(df: pd.DataFrame) -> pd.DataFrame:
    """Suma por medida + procedencia + motivo (nunca mezcla motivos)."""
    d = df.copy()
    d["cantidad_num"] = pd.to_numeric(d["cantidad"], errors="coerce")
    d = d.dropna(subset=["cantidad_num"])
    if d.empty:
        return pd.DataFrame()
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
        )
        .reset_index()
    )
    res.columns = [
        "Medida", "Procedencia", "Motivo", "Cantidad total", "Operación", "Medidas en la guía",
    ]
    res["Cantidad total"] = res["Cantidad total"].astype(int)

    def limpiar(m):
        return str(m).replace('"', "").replace("”", "").replace("″", "").strip()

    res["Comentario"] = res.apply(
        lambda f: f'{f["Cantidad total"]} de {limpiar(f["Medida"])}', axis=1
    )
    return res


def generar_comentarios(resumen: pd.DataFrame) -> list[str]:
    comentarios = []
    for _, f in resumen.iterrows():
        motivo = str(f["Motivo"])
        unidad = "barras cortas" if "corta" in motivo.lower() else "unidades"
        comentarios.append(
            f'Se identificaron {f["Cantidad total"]} {unidad} de {f["Medida"]}, '
            f"correspondientes al motivo {motivo}, para revisión del área responsable."
        )
    return comentarios
# ---------- EQUIVALENCIAS DE MOTIVOS ----------
# Todas estas palabras significan el motivo oficial de la izquierda.
MOTIVOS_EQUIV = {
    "Barra corta": ["mocha", "mochas", "barra corta", "barras cortas", "corto", "cortos", "corta", "cortas"],
    "Faltante de Varilla": ["faltante", "faltantes", "und faltantes", "falta"],
    "Sobrante": ["sobrante", "sobrantes"],
}
VACIOS = ("", "pendiente de validación", "pendiente de validacion", "no identificado", "nan", "none")
PATRON_MEDIDA = r"\d+\s*/\s*\d+|\d+(?:[.,]\d+)?\s*mm"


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
    """Clave para comparar medidas: 6 mm y 1/4" dan la misma clave."""
    t = re.sub(r'[\s"”″“\']', "", str(m).lower())
    t = EQUIVALENCIAS.get(t, t).lower()
    return re.sub(r'[\s"”″“\']', "", t)


def buscar_col(df, palabras):
    for col in df.columns:
        if any(p in sin_tildes(col) for p in palabras):
            return col
    return None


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
    """Completa código SAP, producto y procedencia buscando la medida (con equivalencias) en el catálogo."""
    if cat.empty:
        return ["No se cargó el catálogo: no se pudo completar código, producto ni procedencia."]
    c_cod = buscar_col(cat, ["sap", "codigo"])
    c_prod = buscar_col(cat, ["producto", "descrip", "material"])
    c_med = buscar_col(cat, ["medida", "diametro"])
    c_proc = buscar_col(cat, ["proced"])
    if not c_cod:
        return ["No encontré la columna del código SAP en el catálogo."]

    filas = []
    for _, f in cat.iterrows():
        cod = txt(f.get(c_cod))
        if es_vacio(cod):
            continue
        texto = " ".join(txt(f.get(c)) for c in (c_med, c_prod) if c).lower()
        filas.append({
            "cod": cod,
            "producto": txt(f.get(c_prod)) if c_prod else "",
            "procedencia": txt(f.get(c_proc)) if c_proc else "",
            "medidas": {clave_medida(x) for x in re.findall(PATRON_MEDIDA, texto)},
        })

    avisos = []
    for i, r in enumerate(reclamos, start=1):
        key = clave_medida(r.get("medida", ""))
        if not es_vacio(r.get("codigo_sap")):
            cand = [x for x in filas if x["cod"] == str(r["codigo_sap"]).strip()]
        else:
            cand = [x for x in filas if key in x["medidas"]]
        codigos = {x["cod"] for x in cand}
        if len(codigos) == 1:
            def primero(campo):
                return next((x[campo] for x in cand if x[campo]), "")
            if es_vacio(r.get("codigo_sap")):
                r["codigo_sap"] = cand[0]["cod"]
            if es_vacio(r.get("producto")):
                r["producto"] = primero("producto")
            if es_vacio(r.get("procedencia")):
                r["procedencia"] = primero("procedencia")
        elif len(codigos) > 1:
            avisos.append(
                f"Fila {i}: la medida {r.get('medida')} coincide con varios códigos del catálogo "
                f"({', '.join(sorted(codigos))}). Elige el correcto."
            )
        else:
            avisos.append(f"Fila {i}: la medida {r.get('medida')} no se encontró en el catálogo.")
    return avisos


def procesar_resultado(res: dict, cat) -> dict:
    reclamos = res.get("reclamos", [])
    for r in reclamos:
        r["motivo"] = normalizar_motivo(r.get("motivo", ""))
    avisos = completar_desde_catalogo(reclamos, cat)
    for i, r in enumerate(reclamos, start=1):
        faltan = []
        for campo in ["codigo_sap", "producto", "procedencia", "area"]:
            if es_vacio(r.get(campo)):
                r[campo] = ""
                faltan.append(campo)
        if faltan:
            avisos.append(f"Fila {i}: falta completar {', '.join(faltan)}.")
    res.setdefault("pendientes", []).extend(avisos)
    return res
# ===================== VERSIÓN MEJORADA =====================
MOTIVO_POR_DEFECTO = "Faltante de varilla"  # se usa cuando la guía no indica el motivo

# Para medidas que NO estén en el catálogo Excel (opcional). Ejemplo:
# CATALOGO_MANUAL = {
#     "1/4": {"cod": "110000123", "producto": "BC SP 1/4x9m NTP 341.031", "procedencia": "NACIONAL"},
# }
CATALOGO_MANUAL = {
    "1/4": {
        "cod": "PON_AQUI_EL_CODIGO_SAP",
        "producto": "BC SP 6mmx9000mm NTP 341.031/ASTM A615",
        "procedencia": "NACIONAL",
    },
}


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


def completar_desde_catalogo(reclamos, cat) -> list:
    avisos = []
    filas = []
    if not cat.empty:
        c_cod = buscar_col(cat, ["sap", "codigo"]) or buscar_col(cat, ["material"])
        c_prod = buscar_col(cat, ["producto", "descrip", "denominacion", "texto"])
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

        elegido = None
        if cand:
            codigos = {x["cod"] for x in cand}
            cand.sort(key=lambda x: -len(largos(x["producto"]) & ref))
            elegido = cand[0]
            if len(codigos) > 1:
                avisos.append(
                    f"Fila {i}: la medida {r.get('medida')} tiene varios códigos en el catálogo "
                    f"({', '.join(sorted(codigos))}). Se asignó {elegido['cod']}; verifícalo."
                )
        elif key in manual:
            m = manual[key]
            elegido = {"cod": m.get("cod", ""), "producto": m.get("producto", ""),
                       "procedencia": m.get("procedencia", "")}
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

    # 4. Área: copiar de otra fila con igual procedencia y motivo; si no, queda pendiente
    for r in reclamos:
        if es_vacio(r.get("area")):
            vecinas = [
                x["area"] for x in reclamos
                if not es_vacio(x.get("area"))
                and x.get("procedencia") == r.get("procedencia")
                and x.get("motivo") == r.get("motivo")
            ]
            r["area"] = vecinas[0] if vecinas else "Pendiente de validación"

    # 5. Lo que no se pudo completar queda vacío y se avisa en la sección 5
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
# SECCIÓN 1 – CARGAR GUÍA
# ------------------------------------------------------------------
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
        st.caption(f"Catálogo leído: {len(catalogo_df)} filas. Columnas: {', '.join(map(str, catalogo_df.columns))}")
    if archivo:
        st.success(f"Archivo cargado: {archivo.name}")
with col_b:
    if archivo:
        mostrar_vista_previa(archivo)

# ------------------------------------------------------------------
# SECCIÓN 2 – ANALIZAR
# ------------------------------------------------------------------
st.header("2. Analizar documento")
if st.button("Analizar guía", type="primary", disabled=archivo is None):
    try:
        with st.spinner("Analizando la guía con IA…"):
            st.session_state["resultado"] = procesar_resultado(
                analizar_con_ia(archivo.getvalue(), archivo.type, catalogo_txt),
                cargar_catalogo(cat),
            )
        st.success("Análisis terminado. Revisa y valida los resultados.")
    except Exception as e:
        st.error(str(e))

# ------------------------------------------------------------------
# RESULTADOS (se conservan en session_state mientras se revisa)
# ------------------------------------------------------------------
res = st.session_state.get("resultado")
if res:
    st.header("3. Resultados")

    st.subheader("A. Datos generales")
    dg = res.get("datos_generales", {})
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

    st.subheader("B. Detalle de reclamos")
    df = pd.DataFrame(res.get("reclamos", []))
    if df.empty:
        st.info("No se identificaron reclamos en la guía.")
    else:
        df = st.data_editor(df, num_rows="dynamic", use_container_width=True, key="editor")
        st.caption("Puedes corregir cualquier celda; el resumen y los comentarios se recalculan.")

        st.subheader("C. Resumen por medida y motivo")
        resumen = construir_resumen(df)
        st.dataframe(resumen, use_container_width=True, hide_index=True)

        st.header("4. Comentarios")
        comentarios = generar_comentarios(resumen)
        for c in comentarios:
            st.code(c, language=None)  # el ícono de copiar aparece arriba a la derecha
        if comentarios:
            st.markdown("**Copiar todos los comentarios:**")
            st.code("\n\n".join(comentarios), language=None)

    st.header("5. Validación")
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
