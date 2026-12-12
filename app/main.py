from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import streamlit as st
import duckdb

from app.core import (
    DuplicateFileError,
    IntegrityError,
    LabForenseError,
    LabStore,
    aggregate_decimal,
    inspect_csv_with_duckdb,
)


st.set_page_config(page_title="LabForense 0.2 Alpha", page_icon="🔎", layout="wide")
store = LabStore(PROJECT_ROOT)
store.initialize()

st.title("🔎 LabForense")
st.caption("MVP 0.2 Alpha · laboratorio local de investigación y análisis reproducible")
st.warning(
    "Prototipo de desarrollo. Utiliza únicamente datos sintéticos en Codespaces. "
    "Los hashes y la bitácora no certifican autenticidad, cadena de custodia legal ni admisibilidad judicial."
)

with st.sidebar:
    st.header("Investigaciones")
    with st.form("create_project_form", clear_on_submit=True):
        new_name = st.text_input("Nombre", max_chars=100)
        new_description = st.text_area("Descripción", max_chars=500)
        create_clicked = st.form_submit_button("Crear investigación", use_container_width=True)
    if create_clicked:
        try:
            store.create_project(new_name, new_description)
            st.success("Investigación creada.")
            st.rerun()
        except LabForenseError as exc:
            st.error(str(exc))

projects = store.list_projects()
if not projects:
    st.info("Crea una investigación desde el panel izquierdo para comenzar.")
    st.stop()

project_labels = {item["project_id"]: item["name"] for item in projects}
selected_project_id = st.sidebar.selectbox(
    "Investigación activa", options=list(project_labels), format_func=lambda key: project_labels[key]
)

summary_tab, ingest_tab, analysis_tab, log_tab, diagnostics_tab = st.tabs(
    ["Resumen", "Adquirir CSV", "Analizar CSV", "Bitácora", "Diagnóstico"]
)

with summary_tab:
    current_project = next(item for item in projects if item["project_id"] == selected_project_id)
    files = store.list_files(selected_project_id)
    st.subheader(current_project["name"])
    st.write(current_project["description"] or "Sin descripción.")
    col1, col2, col3 = st.columns(3)
    col1.metric("Archivos registrados", len(files))
    col2.metric("Registros declarados", f"{sum(item['row_count'] for item in files):,}")
    col3.metric("Motor analítico", f"DuckDB {duckdb.__version__}")
    if files:
        st.dataframe(
            [
                {
                    "Archivo": item["original_filename"],
                    "Filas": item["row_count"],
                    "Columnas": item["column_count"],
                    "Tamaño (KB)": round(item["size_bytes"] / 1024, 1),
                    "SHA-256": item["sha256"],
                    "Adquirido (UTC)": item["ingested_at_utc"],
                }
                for item in files
            ],
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.caption("Todavía no hay CSV registrados.")

with ingest_tab:
    st.subheader("Adquirir y registrar un CSV")
    st.caption("Se conserva el archivo recibido en raw/. No se transforma ni se sobrescribe.")
    uploaded = st.file_uploader("Selecciona un CSV UTF-8 (máximo 20 MB)", type=["csv"])
    source_title = st.text_input("Título de la fuente (opcional)")
    institution = st.text_input("Institución o autor (opcional)")
    source_url = st.text_input("URL de origen (opcional)")
    if st.button("Preservar y registrar", type="primary", disabled=uploaded is None):
        try:
            result = store.ingest_csv(
                selected_project_id,
                uploaded.name,
                uploaded.getvalue(),
                source_title,
                institution,
                source_url,
            )
            st.success("Archivo registrado.")
            st.code(f"SHA-256: {result['sha256']}")
            st.write(
                f"Filas: {result['row_count']:,} · Columnas: {result['column_count']} · "
                f"Separador: {'TAB' if result['delimiter'] == chr(9) else result['delimiter']}"
            )
            st.rerun()
        except DuplicateFileError as exc:
            st.warning(str(exc))
        except LabForenseError as exc:
            st.error(str(exc))
        except Exception as exc:
            st.error(f"Error inesperado al registrar el CSV: {type(exc).__name__}: {exc}")

with analysis_tab:
    st.subheader("Analizar un archivo registrado")
    files = store.list_files(selected_project_id)
    if not files:
        st.info("Primero registra un CSV en la pestaña Adquirir CSV.")
    else:
        file_options = {item["file_id"]: item for item in files}
        selected_file_id = st.selectbox(
            "Archivo", options=list(file_options),
            format_func=lambda key: file_options[key]["original_filename"],
        )
        file_record = file_options[selected_file_id]
        try:
            with store.verified_snapshot(file_record) as snapshot_path:
                inspection = inspect_csv_with_duckdb(snapshot_path, file_record["delimiter"])
                if inspection["row_count"] != file_record["row_count"]:
                    st.error(
                        "El conteo de DuckDB no coincide con el conteo de adquisición. "
                        "Se bloquean las operaciones agregadas hasta investigar la diferencia."
                    )
                else:
                    st.success("SHA-256 verificado. Las consultas de esta ejecución utilizan una misma copia de análisis.")
                    a, b, c = st.columns(3)
                    a.metric("Filas", f"{inspection['row_count']:,}")
                    b.metric("Columnas", len(inspection["columns"]))
                    c.metric("Tamaño", f"{file_record['size_bytes'] / (1024 * 1024):.2f} MB")
                    st.markdown("#### Vista previa (valores conservados como texto)")
                    st.dataframe(inspection["preview"], hide_index=True, use_container_width=True)
                    st.caption("DuckDB lee todas las columnas como VARCHAR para evitar inferencias automáticas que conviertan códigos o pierdan ceros iniciales.")
                    st.markdown("#### Agregación decimal exacta")
                    columns = inspection["columns"]
                    with st.form(f"aggregate_form_{selected_file_id}"):
                        left, right = st.columns(2)
                        group_column = left.selectbox("Agrupar por", columns)
                        value_column = right.selectbox("Sumar valores", columns)
                        aggregate_clicked = st.form_submit_button("Calcular agregado")
                    if aggregate_clicked:
                        if group_column == value_column:
                            st.warning("Selecciona columnas distintas para categoría y valor.")
                        else:
                            result = aggregate_decimal(
                                snapshot_path, file_record["delimiter"], group_column, value_column
                            )
                            store.log_analysis(
                                selected_project_id,
                                {
                                    "file_id": selected_file_id,
                                    "group_column": group_column,
                                    "value_column": value_column,
                                    "rows": result["rows"],
                                    "valid": result["valid"],
                                    "null": result["null"],
                                    "invalid": result["invalid"],
                                    "category_count": result["category_count"],
                                    "result_limit": 100,
                                },
                            )
                            m1, m2, m3, m4 = st.columns(4)
                            m1.metric("Registros", f"{result['rows']:,}")
                            m2.metric("Valores válidos", f"{result['valid']:,}")
                            m3.metric("Nulos", f"{result['null']:,}")
                            m4.metric("Conversiones fallidas", f"{result['invalid']:,}")
                            st.dataframe(result["results"], hide_index=True, use_container_width=True)
                            if result["category_count"] > result["shown_category_count"]:
                                st.caption("Se muestran las 100 categorías con más registros; los empates se ordenan alfabéticamente.")
                            st.caption(
                                "La suma utiliza Decimal, no DOUBLE. Se excluyen de la suma los valores nulos o no válidos, "
                                "pero sus cantidades se informan por separado."
                            )
        except IntegrityError as exc:
            st.error(str(exc))
        except Exception as exc:
            st.error(f"No se pudo analizar el archivo: {type(exc).__name__}: {exc}")

with log_tab:
    st.subheader("Bitácora de operaciones")
    st.caption("La cadena ayuda a detectar cambios en eventos existentes; no es inalterable y no detecta por sí sola la eliminación del último evento.")
    if st.button("Verificar cadena de hashes", type="primary"):
        valid, count, reason = store.verify_activity_chain()
        if valid:
            st.success(f"Cadena coherente: {count} eventos revisados.")
        else:
            st.error(f"Discrepancia después de {count} eventos: {reason}")
    events = store.list_activity(selected_project_id)
    if events:
        st.dataframe(
            [
                {
                    "N.º": event["sequence"],
                    "Operación": event["action"],
                    "Detalles": event["details_json"],
                    "Fecha UTC": event["timestamp_utc"],
                    "Hash": event["event_hash"],
                }
                for event in events
            ],
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.caption("No hay operaciones registradas para esta investigación.")

with diagnostics_tab:
    st.subheader("Diagnóstico del entorno")
    st.write(f"Python: `{sys.version.split()[0]}`")
    st.write(f"Streamlit: `{st.__version__}`")
    st.write(f"DuckDB: `{duckdb.__version__}`")
    st.write(f"Base SQLite: `{store.db_path}`")
    orphans = store.find_orphaned_raw_files()
    if orphans:
        st.warning("Se encontraron archivos en raw/ sin registro en SQLite. No se eliminaron automáticamente.")
        st.code("\n".join(orphans))
    else:
        st.success("No se detectaron archivos raw/ sin registro en SQLite.")
    st.caption("Este diagnóstico es local y no constituye una auditoría de seguridad ni una certificación forense.")

st.divider()
st.caption("LabForense 0.2 Alpha · Solo datos sintéticos en Codespaces · CSV máximo 20 MB")
