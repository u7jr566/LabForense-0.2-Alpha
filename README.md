# LabForense 0.2 Alpha

Prototipo reconstruido para aprender, probar y analizar conjuntos CSV sintéticos. No sustituye una herramienta forense certificada, un sistema de preservación de evidencia ni una cadena de custodia legal.

## Qué incluye

- Investigaciones y registros locales en SQLite.
- Conservación del CSV recibido en `projects/<id>/raw/`.
- Límite de carga de 20 MB.
- SHA-256 del archivo recibido y del archivo almacenado.
- Verificación de integridad antes del análisis.
- Copia temporal verificada: las consultas de una sesión de análisis utilizan los bytes capturados y comprobados, no vuelven a abrir el archivo original entre consultas.
- Validación estructural CSV: UTF-8, encabezados no vacíos/no duplicados, número uniforme de campos y detección de separador coma, punto y coma, tabulador o barra vertical.
- Vista previa y lectura DuckDB con todas las columnas como texto (`VARCHAR`) para evitar inferencias que cambien códigos como `00123`.
- Agregación con Python `Decimal`, sin convertir importes a `DOUBLE`; informa valores válidos, nulos y conversiones fallidas. La política acepta hasta 38 dígitos significativos y 18 decimales; los valores fuera de política se cuentan como no válidos.
- Orden de resultados determinista.
- Eventos de adquisición y agregación dentro de transacciones SQLite `BEGIN IMMEDIATE`.
- Detección de archivos `raw/` no registrados, sin borrarlos automáticamente.
- Pruebas automatizadas con `unittest`.
- Configuración incluida para Codespaces y `.gitignore` correcto.

## Limitaciones conocidas

- La coordinación SQLite/sistema de archivos no es una transacción distribuida. Ante un cierre abrupto del proceso puede quedar un archivo huérfano; el diagnóstico lo informa y nunca lo elimina automáticamente.
- La cadena de hashes permite detectar cambios en eventos existentes, pero no detecta por sí sola la eliminación del último evento ni protege contra un administrador que controle la base completa. No existe anclaje externo del hash final.
- No incluye cifrado, autenticación multiusuario, control de acceso, backups/restauración certificados, firma digital, almacenamiento WORM, OCR, IA, scraping ni consola SQL libre.
- La validación CSV actual admite UTF-8/UTF-8-BOM y delimitadores comunes; archivos con codificaciones distintas deben tratarse como no validados, no convertirse silenciosamente.
- La suma decimal tiene una política explícita de precisión; no es un motor contable universal.
- Los tests locales no certifican seguridad, rendimiento con todos los CSV ni admisibilidad judicial.

## Ejecutar en GitHub Codespaces

1. Sube el contenido de esta carpeta a un repositorio nuevo o a una rama de desarrollo separada. No reemplaces el repositorio 0.1.
2. Abre el repositorio en Codespaces. `.devcontainer/devcontainer.json` solicita Python 3.13 y la instalación de `requirements.txt`.
3. Si Codespaces pregunta, selecciona **Rebuild Container** para aplicar la configuración.
4. En la terminal ejecuta:

```bash
python --version
python -m pip check
python -m unittest discover -s tests -v
streamlit run app/main.py --server.address 0.0.0.0 --server.port 8501
```

5. En **Ports**, abre `8501` y mantén su visibilidad en **Private**.

## Ejecutar localmente en Ubuntu

Con Python 3.13:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
streamlit run app/main.py --server.address 127.0.0.1
```

No reemplaces ni reinstales el entorno de `~/LabForense` durante la auditoría de 0.1. Utiliza una copia separada de esta versión.

## Datos y seguridad

**En Codespaces utiliza exclusivamente datos sintéticos.** No subas CSV reales, copias de trabajo, bases SQLite, exportaciones, secretos ni información personal. La configuración `.gitignore` excluye los directorios de datos locales; aun así, revisa `git status` y los archivos preparados antes de cada commit o push. Los puertos deben permanecer privados.

La aplicación crea localmente `database/` y `projects/` al iniciarse. El archivo original se conserva sin transformación dentro de `raw/`; los análisis se realizan sobre una copia temporal verificada.

## Versión

`0.2 Alpha` significa reconstrucción inicial para pruebas. No es una versión estable ni una corrección retrospectiva del snapshot 0.1. Mantén ambos proyectos separados hasta completar la validación comparativa.
