import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Annotated, Any

import pandas as pd
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.encoders import jsonable_encoder
from loguru import logger
from nanoid import generate

from app.connectors.duckdb_registry import DuckDBRegistry

from ..dependencies import (
    get_api_key_id,
    get_duckdb_registry,
)

router = APIRouter(tags=["data"])

_SAFE_TABLE_RE = re.compile(r"^[A-Za-z0-9_]+$")
_SUPPORTED_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".ndjson",
    ".parquet",
    ".xlsx",
    ".xls",
}

# 上传安全限制：防止恶意大文件/超大表拖垮内存 DuckDB
MAX_UPLOAD_SIZE_BYTES = 20 * 1024 * 1024  # 单文件最大 20MB
MAX_UPLOAD_ROWS = 500_000  # 单表最大 50 万行

def normalize_text_file_encoding(raw_bytes: bytes) -> bytes:
    """
    将 CSV/TSV 文本文件统一转换成 UTF-8。
    依次尝试 UTF-8、GB18030、GBK。
    """

    # 1. UTF-8
    try:
        text = raw_bytes.decode("utf-8-sig")
        return text.encode("utf-8")
    except UnicodeDecodeError:
        pass

    # 2. GB18030
    try:
        text = raw_bytes.decode("gb18030")
        return text.encode("utf-8")
    except UnicodeDecodeError:
        pass

    # 3. GBK
    try:
        text = raw_bytes.decode("gbk")
        return text.encode("utf-8")
    except UnicodeDecodeError:
        pass

    raise ValueError(
        "无法识别文件编码。请使用 UTF-8、GB18030 或 GBK 编码保存 CSV 文件。"
    )

def make_safe_table_name(raw: str) -> str:
    base = Path(raw).stem
    safe = re.sub(r"[^A-Za-z0-9_]", "_", base)
    prefix = generate(
        alphabet="_abcdefghijklmnopqrst", size=4
    ).lower()
    return f"{prefix}_{safe.lower()}"

def _read_expression(path: str, extension: str) -> str:
    if extension == ".parquet":
        return "read_parquet(?)"

    if extension in {".json", ".jsonl", ".ndjson"}:
        return "read_json_auto(?)"

    if extension == ".tsv":
        return """
            read_csv(
                ?,
                delim='\\t',
                header=true,
                all_varchar=true,
                strict_mode=false
            )
        """

    return """
        read_csv(
            ?,
            delim=',',
            header=true,
            all_varchar=true,
            strict_mode=false
        )
    """

def _read_excel_sheets(
    raw_bytes: bytes,
) -> list[tuple[str, "pd.DataFrame"]]:
    """读取 Excel 文件的所有 sheet。

    Args:
        raw_bytes: Excel 文件原始字节。

    Returns:
        [(原始 sheet 名, DataFrame), ...]
    """
    from io import BytesIO

    try:
        excel_file = BytesIO(raw_bytes)
        sheets = pd.read_excel(
            excel_file, sheet_name=None, engine="openpyxl"
        )
        return list(sheets.items())
    except Exception as exc:
        raise ValueError(
            f"Could not parse Excel file: {exc}"
        ) from exc


def make_safe_sheet_table_name(
    base_table_name: str, sheet_name: str
) -> str:
    """基于基础表名和 sheet 名生成安全的表名。

    例如：abcd_sales_2024_Q1_Sheet1
    """
    safe_sheet = re.sub(
        r"[^A-Za-z0-9_]", "_", str(sheet_name)
    )
    safe_sheet = re.sub(r"_+", "_", safe_sheet).strip("_")
    return f"{base_table_name}_{safe_sheet.lower()}"


def schemas_to_xml_str(
    payload: dict[str, Any],
) -> str:
    root = ET.Element("tables_schema")
    for tbl in payload.get("schemas", []):
        table_el = ET.SubElement(
            root, "table", {"name": tbl["table_name"]}
        )
        for col in tbl.get("schema", []):
            ((col_name, data_type),) = col.items()
            ET.SubElement(
                table_el,
                "column",
                {
                    "name": col_name,
                    "data_type": data_type,
                },
            )

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    return ET.tostring(root, encoding="unicode")


def _validate_table_name(name: str) -> str:
    if not _SAFE_TABLE_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid table name. "
                "Only alphanumeric and underscore "
                "characters are allowed."
            ),
        )
    return name


def _enforce_row_limit(
    duck_db_conn: Any, table_name: str, filename: str
) -> None:
    """建表后检查行数，超限则删表并拒绝。"""
    try:
        count = duck_db_conn.execute(
            f'SELECT COUNT(*) FROM "{table_name}"'
        ).fetchone()[0]
    except Exception:  # noqa: BLE001
        # 无法统计行数时保守放行（不阻塞正常上传）
        return
    if count > MAX_UPLOAD_ROWS:
        duck_db_conn.execute(f'DROP TABLE "{table_name}"')
        raise HTTPException(
            status_code=413,
            detail=(
                f"File '{filename}' has {count} rows, "
                f"exceeding the limit of "
                f"{MAX_UPLOAD_ROWS} rows."
            ),
        )


@router.post(
    "/upload", status_code=status.HTTP_200_OK
)
async def upload_dataset(
    files: list[UploadFile],
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    duckdb_registry: Annotated[
        DuckDBRegistry,
        Depends(get_duckdb_registry),
    ],
) -> Any:

    # 会话隔离：每个 api_key_id 一个独立的 DuckDB 内存连接
    duck_db_conn = duckdb_registry.get(api_key_id)

    schemas = []
    for file in files:
        filename = file.filename or "uploaded_file.csv"
        extension = Path(filename).suffix.lower()
        if extension not in _SUPPORTED_EXTENSIONS:
            supported = ", ".join(sorted(_SUPPORTED_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported file type '{extension or '[none]'}' for "
                    f"{filename}. Supported types: {supported}."
                ),
            )

        table_name = make_safe_table_name(
            raw=filename
        )

        await file.seek(0)
        raw_bytes = await file.read()

        # 文件大小限制：防止恶意大文件拖垮内存 DuckDB
        if len(raw_bytes) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"File '{filename}' is {len(raw_bytes)} bytes, "
                    f"exceeding the limit of "
                    f"{MAX_UPLOAD_SIZE_BYTES} bytes."
                ),
            )

        # ========================================================
        # Excel 文件：多 sheet，每个 sheet 单独建表
        # ========================================================
        if extension in {".xlsx", ".xls"}:
            try:
                sheets = _read_excel_sheets(raw_bytes)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"Could not parse {filename}: {exc}",
                ) from exc

            for sheet_name, df in sheets:
                sheet_table_name = make_safe_sheet_table_name(
                    table_name, sheet_name
                )
                df = df.dropna(how="all").dropna(
                    axis=1, how="all"
                )

                # pandas 3.0 的 nullable StringDtype 不被
                # DuckDB 识别，转回 object 类型。
                for col in df.select_dtypes(
                    include=["string"]
                ).columns:
                    df[col] = df[col].astype("object")

                duck_db_conn.register("tmp_df", df)
                try:
                    duck_db_conn.execute(
                        f'CREATE TABLE "{sheet_table_name}" '
                        f"AS SELECT * FROM tmp_df"
                    )
                finally:
                    duck_db_conn.unregister("tmp_df")

                _enforce_row_limit(
                    duck_db_conn, sheet_table_name, filename
                )

                cols = duck_db_conn.execute(
                    f'PRAGMA table_info("{sheet_table_name}")'
                ).fetchall()
                schema = [{c[1]: c[2]} for c in cols]
                schemas.append(
                    {
                        "table_name": sheet_table_name,
                        "schema": schema,
                        "source_file": filename,
                        "sheet_name": sheet_name,
                    }
                )
            continue

        # CSV / TSV 是文本文件，需要统一转换为 UTF-8
        if extension in {".csv", ".tsv"}:
            try:
                data_to_write = normalize_text_file_encoding(raw_bytes)
                logger.info(
                    f"{filename}: original_size={len(raw_bytes)}, "
                    f"utf8_size={len(data_to_write)}"
                )

            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"Could not parse {filename}: {exc}"
                ) from exc
        else:
            # JSON / Parquet 等暂时保持原始字节
            data_to_write = raw_bytes

        # ========================================================
        # 创建临时文件
        #
        # Windows ：
        # 必须先关闭临时文件，再让 DuckDB 打开。
        # 否则会报 "File is already open" 错误。
        # ========================================================

        tmp_path = None

        try:
            # ----------------------------------------------------
            # 创建临时文件，但不让它保持打开
            # ----------------------------------------------------

            with tempfile.NamedTemporaryFile(
                    mode="wb",
                    suffix=extension,
                    delete=False,
            ) as tmp:

                tmp_path = tmp.name

                # 只写一次
                tmp.write(data_to_write)
                tmp.flush()

            # ----------------------------------------------------
            # 到这里 tmp 已经关闭
            # DuckDB 现在可以正常打开文件
            # ----------------------------------------------------

            # ----------------------------------------------------
            # DuckDB 读取
            # ----------------------------------------------------

            expression = _read_expression(
                tmp_path,
                extension,
            )

            try:

                duck_db_conn.execute(
                    f"""
                    CREATE TABLE "{table_name}" AS
                    SELECT *
                    FROM {expression}
                    """,
                    [tmp_path],
                )

            except Exception as exc:

                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Could not parse "
                        f"{filename}. "
                        f"Parser error: {exc}"
                    ),
                ) from exc

            _enforce_row_limit(
                duck_db_conn, table_name, filename
            )

        finally:

            # ----------------------------------------------------
            # DuckDB 使用完成后删除临时文件
            # ----------------------------------------------------

            if tmp_path:

                try:

                    Path(tmp_path).unlink(
                        missing_ok=True
                    )

                except Exception as exc:

                    logger.warning(
                        "Failed to delete temporary "
                        f"file {tmp_path}: {exc}"
                    )

        cols = duck_db_conn.execute(
            f'PRAGMA table_info("{table_name}")'
        ).fetchall()
        schema = [{c[1]: c[2]} for c in cols]
        schemas.append(
            {
                "table_name": table_name,
                "schema": schema,
                "source_file": filename,
            }
        )

    return jsonable_encoder(
        {
            "status": "success",
            "tables": [
                {
                    "source_file": schema.get("source_file"),
                    "sheet_name": schema.get("sheet_name"),
                    "table_name": schema["table_name"],
                }
                for schema in schemas
            ],
            "tables_schema_xml": schemas_to_xml_str(
                {"schemas": schemas}
            ),
        }
    )


@router.get("/tables")
async def list_tables(
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    duckdb_registry: Annotated[
        DuckDBRegistry,
        Depends(get_duckdb_registry),
    ],
):
    duck_db_conn = duckdb_registry.get(api_key_id)
    tables_info = duck_db_conn.execute(
        """
        SELECT 
            table_name,
            estimated_size,
            column_count
        FROM duckdb_tables()
        WHERE NOT starts_with(table_name, 'duckdb_')
        ORDER BY estimated_size DESC
    """
    ).fetchall()

    tables = []
    for table in tables_info:
        tables.append(
            {
                "name": table[0],
                "rows": table[1],
                "columns": table[2],
            }
        )
    return jsonable_encoder(
        {
            "tables": tables,
            "total_tables": len(tables),
        }
    )


@router.delete("/tables/{table_name}")
async def drop_table(
    table_name: str,
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    duckdb_registry: Annotated[
        DuckDBRegistry,
        Depends(get_duckdb_registry),
    ],
):
    safe_name = _validate_table_name(table_name)
    duck_db_conn = duckdb_registry.get(api_key_id)
    try:
        duck_db_conn.execute(
            f'DROP TABLE "{safe_name}"'
        )
        return {
            "status": "success",
            "message": (
                f"Table '{safe_name}' "
                "dropped successfully"
            ),
        }
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to drop table: {e}",
        )


@router.delete("/tables")
async def clear_all_tables(
    api_key_id: Annotated[
        str, Depends(get_api_key_id)
    ],
    duckdb_registry: Annotated[
        DuckDBRegistry,
        Depends(get_duckdb_registry),
    ],
):
    duck_db_conn = duckdb_registry.get(api_key_id)
    tables = duck_db_conn.execute(
        "SHOW TABLES"
    ).fetchall()

    dropped = []
    for (tbl_name,) in tables:
        try:
            duck_db_conn.execute(
                f'DROP TABLE "{tbl_name}"'
            )
            dropped.append(tbl_name)
        except Exception as e:
            logger.error(
                "Error dropping table "
                "{table_name}: {e}",
                table_name=tbl_name,
                e=e,
            )

    return {
        "status": "success",
        "dropped_tables": dropped,
        "count": len(dropped),
    }
