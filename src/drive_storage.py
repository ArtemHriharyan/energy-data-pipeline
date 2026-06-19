import time
import os
import io
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload


PROJECT_ROOT = Path(__file__).resolve().parents[1]

load_dotenv(PROJECT_ROOT / ".env")

ROOT_FOLDER_ID = os.getenv("GOOGLE_DRIVE_RAW_FOLDER_ID")

if not ROOT_FOLDER_ID:
    raise ValueError("GOOGLE_DRIVE_RAW_FOLDER_ID не найден в .env")

OAUTH_TOKEN_FILE = PROJECT_ROOT / "credentials" / "token.json"

SCOPES = [
    "https://www.googleapis.com/auth/drive",
]


def get_drive_service():
    if not OAUTH_TOKEN_FILE.exists():
        raise FileNotFoundError(
            f"Не найден OAuth token: {OAUTH_TOKEN_FILE}. "
            f"Сначала нужно создать credentials/token.json"
        )

    credentials = Credentials.from_authorized_user_file(
        OAUTH_TOKEN_FILE,
        SCOPES,
    )

    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())

    return build("drive", "v3", credentials=credentials)


drive_service = get_drive_service()


def escape_drive_query_value(value):
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def find_file(name, parent_id, attempts=5):
    safe_name = escape_drive_query_value(name)

    query = (
        f"name = '{safe_name}' "
        f"and '{parent_id}' in parents "
        f"and trashed = false"
    )

    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            result = drive_service.files().list(
                q=query,
                fields="files(id, name, mimeType)",
                pageSize=10,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()

            files = result.get("files", [])

            if not files:
                return None

            return files[0]

        except Exception as e:
            last_error = e
            print(
                f"[DRIVE FIND RETRY] {name} / "
                f"attempt {attempt}/{attempts}: {e}"
            )

            if attempt < attempts:
                time.sleep(10 * attempt)

    raise last_error


def raw_filename(country_name, metric):
    return f"{country_name}_{metric}.parquet"


def raw_file_exists(country_name, metric):
    filename = raw_filename(country_name, metric)
    return find_file(filename, ROOT_FOLDER_ID) is not None


def read_parquet_from_drive(country_name, metric):
    filename = raw_filename(country_name, metric)
    file = find_file(filename, ROOT_FOLDER_ID)

    if not file:
        return None

    request = drive_service.files().get_media(fileId=file["id"])

    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)

    done = False
    while not done:
        _, done = downloader.next_chunk()

    buffer.seek(0)

    data = pd.read_parquet(buffer)

    if isinstance(data.index, pd.DatetimeIndex):
        data = data.sort_index()
        data = data[~data.index.duplicated(keep="first")]

    return data


def ensure_dataframe(data, metric):
    if isinstance(data, pd.Series):
        data = data.to_frame(name=metric)

    elif isinstance(data, pd.DataFrame):
        data = data.copy()

    else:
        raise TypeError(
            f"Expected pandas DataFrame or Series for metric={metric}, "
            f"got: {type(data)}"
        )

    # Remove duplicate columns
    data = data.loc[:, ~data.columns.duplicated(keep="first")]

    # Price and load should always contain a single column
    if metric in {"price", "load"}:
        if len(data.columns) > 1:
            data = data.iloc[:, [0]]

        data.columns = [metric]

    # Keep generation columns but normalize names
    else:
        data.columns = [str(col) for col in data.columns]

    # Normalize datetime index
    if isinstance(data.index, pd.DatetimeIndex):
        data = data.sort_index()
        data = data[~data.index.duplicated(keep="first")]

    return data


def write_parquet_to_drive(country_name, metric, data, attempts=4):
    filename = raw_filename(country_name, metric)
    data = ensure_dataframe(data, metric)

    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            existing = find_file(filename, ROOT_FOLDER_ID)

            buffer = io.BytesIO()
            data.to_parquet(buffer, engine="pyarrow")
            buffer.seek(0)

            media = MediaIoBaseUpload(
                buffer,
                mimetype="application/octet-stream",
                resumable=True,
            )

            if existing:
                drive_service.files().update(
                    fileId=existing["id"],
                    media_body=media,
                    supportsAllDrives=True,
                ).execute()
            else:
                metadata = {
                    "name": filename,
                    "parents": [ROOT_FOLDER_ID],
                }

                drive_service.files().create(
                    body=metadata,
                    media_body=media,
                    fields="id",
                    supportsAllDrives=True,
                ).execute()

            return

        except Exception as e:
            last_error = e
            print(
                f"[DRIVE RETRY] {country_name} / {metric} / "
                f"{filename} / attempt {attempt}/{attempts}: {e}"
            )

            if attempt < attempts:
                time.sleep(10 * attempt)

    raise last_error


def is_parquet_valid(country_name, metric):
    try:
        data = read_parquet_from_drive(country_name, metric)

        if data is None:
            return False

        if hasattr(data, "empty") and data.empty:
            return False

        if len(data) == 0:
            return False

        return True

    except Exception:
        return False


def load_metric_from_drive(country_name, metric):
    return read_parquet_from_drive(country_name, metric)