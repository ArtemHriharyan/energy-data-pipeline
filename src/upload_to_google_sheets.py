import os
import math
from pathlib import Path
from datetime import datetime, date

import numpy as np
import pandas as pd
import gspread
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials

from dataset_builder import build_all_datasets


PROJECT_ROOT = Path(__file__).resolve().parents[1]

load_dotenv(PROJECT_ROOT / ".env")

CREDENTIALS_FILE = PROJECT_ROOT / "credentials" / "service_account.json"
SPREADSHEET_ID = os.getenv("GOOGLE_SHEET_ID")

if not SPREADSHEET_ID:
    raise ValueError("GOOGLE_SHEET_ID не найден в .env")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def authorize_google_sheets():
    credentials = Credentials.from_service_account_file(
        CREDENTIALS_FILE,
        scopes=SCOPES,
    )

    return gspread.authorize(credentials)


def clean_cell(value):
    if value is None:
        return ""

    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass

    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""

    if isinstance(value, np.floating):
        if np.isnan(value) or np.isinf(value):
            return ""

    if isinstance(value, (pd.Timestamp, datetime)):
        if pd.isna(value):
            return ""
        return value.strftime("%Y-%m-%d %H:%M:%S")

    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")

    if value in ["nan", "NaN", "NaT", "None", "<NA>"]:
        return ""

    return value


def clean_dataframe_for_sheets(df):
    df = df.copy()

    df = df.replace([np.inf, -np.inf], "")
    df = df.astype(object)

    for column in df.columns:
        df[column] = df[column].map(clean_cell)

    return df


def get_or_create_worksheet(spreadsheet, sheet_name, rows, cols):
    try:
        worksheet = spreadsheet.worksheet(sheet_name)
        worksheet.clear()

        current_rows = worksheet.row_count
        current_cols = worksheet.col_count

        if current_rows < rows or current_cols < cols:
            worksheet.resize(
                rows=max(rows, current_rows),
                cols=max(cols, current_cols),
            )

        return worksheet

    except gspread.WorksheetNotFound:
        return spreadsheet.add_worksheet(
            title=sheet_name,
            rows=max(rows, 100),
            cols=max(cols, 20),
        )


def upload_dataframe(spreadsheet, sheet_name, df):
    df = clean_dataframe_for_sheets(df)

    worksheet = get_or_create_worksheet(
        spreadsheet=spreadsheet,
        sheet_name=sheet_name,
        rows=len(df) + 1,
        cols=len(df.columns),
    )

    values = [df.columns.tolist()] + df.values.tolist()

    values = [
        [clean_cell(cell) for cell in row]
        for row in values
    ]

    worksheet.update(values)

    print(f"Загружен лист: {sheet_name}")


def sync_export_sheets(spreadsheet, export_sheet_names):
    protected_sheets = {"summary"}
    allowed_sheets = set(export_sheet_names) | protected_sheets

    worksheets = spreadsheet.worksheets()

    for worksheet in worksheets:
        title = worksheet.title

        if title not in allowed_sheets:
            if len(spreadsheet.worksheets()) > 1:
                spreadsheet.del_worksheet(worksheet)
                print(f"Удалён лишний лист: {title}")


def main():
    client = authorize_google_sheets()
    spreadsheet = client.open_by_key(SPREADSHEET_ID)

    country_tables, summary_df = build_all_datasets()

    export_sheet_names = [
        item["sheet_name"]
        for item in country_tables
    ]

    sync_export_sheets(
        spreadsheet=spreadsheet,
        export_sheet_names=export_sheet_names,
    )

    for item in country_tables:
        upload_dataframe(
            spreadsheet=spreadsheet,
            sheet_name=item["sheet_name"],
            df=item["data"],
        )

    upload_dataframe(
        spreadsheet=spreadsheet,
        sheet_name="summary",
        df=summary_df,
    )

    print("Done. Google Sheets is synced with export: true.")


if __name__ == "__main__":
    main()