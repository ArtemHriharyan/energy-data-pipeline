from pathlib import Path

import pandas as pd

from dataset_builder import build_all_datasets


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "output"

OUTPUT_DIR.mkdir(exist_ok=True)

DATA_OUTPUT_FILE = OUTPUT_DIR / "energy_data.xlsx"


def save_excel(country_tables, summary_df):
    with pd.ExcelWriter(DATA_OUTPUT_FILE, engine="openpyxl") as writer:
        for item in country_tables:
            item["data"].to_excel(
                writer,
                sheet_name=item["sheet_name"],
                index=False,
            )

        summary_df.to_excel(
            writer,
            sheet_name="summary",
            index=False,
        )

    print(f"Excel сохранён: {DATA_OUTPUT_FILE}")


def main():
    country_tables, summary_df = build_all_datasets()
    save_excel(country_tables, summary_df)

    print("Готово.")
    print(f"Выгружено стран: {len(country_tables)}")


if __name__ == "__main__":
    main()