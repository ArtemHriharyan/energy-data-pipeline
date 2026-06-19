from pathlib import Path

import yaml
import pandas as pd

from normalizer import normalize_to_15min, remove_feb_29
from pivot_builder import build_yearly_pivot
from drive_storage import load_metric_from_drive


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = PROJECT_ROOT / "config" / "countries.yaml"


def load_countries_config():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"countries.yaml not found: {CONFIG_FILE}")

    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    if not config or "countries" not in config:
        raise ValueError("countries.yaml must contain the 'countries' section")

    return config["countries"]


def make_safe_name(value):
    invalid_chars = ["\\", "/", "*", "[", "]", ":", "?"]
    result = str(value)

    for char in invalid_chars:
        result = result.replace(char, "_")

    return result[:31]


def is_country_enabled(country_config):
    return country_config.get("enabled") is True


def is_country_export_enabled(country_config):
    return country_config.get("export") is True


def extract_wind_and_solar(generation):
    wind = None
    solar = None

    if isinstance(generation, pd.DataFrame):
        wind_cols = [c for c in generation.columns if "Wind" in str(c)]
        solar_cols = [c for c in generation.columns if "Solar" in str(c)]

        if wind_cols:
            wind = generation[wind_cols].sum(axis=1)

        if solar_cols:
            solar = generation[solar_cols].sum(axis=1)

    return wind, solar


def build_combined_dataframe(price, load, wind, solar):
    frames = []

    if price is not None and len(price) > 0:
        if isinstance(price, pd.DataFrame):
            if "price" in price.columns:
                frames.append(price["price"].rename("price"))
            else:
                frames.append(price.iloc[:, 0].rename("price"))
        else:
            frames.append(price.rename("price"))

    if load is not None and len(load) > 0:
        if isinstance(load, pd.DataFrame):
            if "Actual Load" in load.columns:
                frames.append(load["Actual Load"].rename("consumption"))
            elif "load" in load.columns:
                frames.append(load["load"].rename("consumption"))
            elif "consumption" in load.columns:
                frames.append(load["consumption"].rename("consumption"))
            else:
                frames.append(load.iloc[:, 0].rename("consumption"))
        else:
            frames.append(load.rename("consumption"))

    if wind is not None and len(wind) > 0:
        if isinstance(wind, pd.DataFrame):
            frames.append(wind.iloc[:, 0].rename("wind"))
        else:
            frames.append(wind.rename("wind"))

    if solar is not None and len(solar) > 0:
        if isinstance(solar, pd.DataFrame):
            frames.append(solar.iloc[:, 0].rename("solar"))
        else:
            frames.append(solar.rename("solar"))

    if not frames:
        return None

    return pd.concat(frames, axis=1, sort=True).sort_index()


def calculate_fill_percent(df, column):
    if df is None or df.empty or column not in df.columns:
        return 0

    return round(df[column].notna().mean() * 100, 2)


def get_actual_data_range(df):
    if df is None or df.empty:
        return None, None

    rows_with_data = df.dropna(how="all")

    if rows_with_data.empty:
        return None, None

    first_datetime = rows_with_data.index.min()
    last_datetime = rows_with_data.index.max()

    if isinstance(first_datetime, pd.Timestamp) and first_datetime.tzinfo is not None:
        first_datetime = first_datetime.tz_localize(None)

    if isinstance(last_datetime, pd.Timestamp) and last_datetime.tzinfo is not None:
        last_datetime = last_datetime.tz_localize(None)

    return first_datetime, last_datetime


def calculate_quality_score(summary_row):
    values = [
        summary_row["price_fill_%"],
        summary_row["consumption_fill_%"],
        summary_row["wind_fill_%"],
        summary_row["solar_fill_%"],
    ]

    return round(sum(values) / len(values), 2)


def build_empty_summary_row(country_name, country_config, status):
    return {
        "country": country_name,
        "zone": country_config.get("zone"),
        "timezone": country_config.get("timezone"),
        "sheet_name": make_safe_name(country_config.get("sheet_name", country_name)),
        "enabled": country_config.get("enabled", False),
        "export": country_config.get("export", False),
        "configured_start_year": country_config.get("start_year"),
        "rows": 0,
        "first_datetime": None,
        "last_datetime": None,
        "price_fill_%": 0,
        "consumption_fill_%": 0,
        "wind_fill_%": 0,
        "solar_fill_%": 0,
        "quality_score": 0,
        "status": status,
    }


def build_country_dataset(country_name, country_config):
    if not is_country_enabled(country_config):
        return None, build_empty_summary_row(
            country_name=country_name,
            country_config=country_config,
            status="disabled",
        )

    if not is_country_export_enabled(country_config):
        return None, build_empty_summary_row(
            country_name=country_name,
            country_config=country_config,
            status="not_exported",
        )

    zone = country_config["zone"]
    timezone = country_config["timezone"]
    raw_sheet_name = country_config.get("sheet_name", country_name)
    sheet_name = make_safe_name(raw_sheet_name)
    start_year = int(country_config["start_year"])

    print(f"[BUILD] {country_name}: reading parquet data from Google Drive")

    price = load_metric_from_drive(country_name, "price")
    load = load_metric_from_drive(country_name, "load")
    generation = load_metric_from_drive(country_name, "generation")

    wind, solar = extract_wind_and_solar(generation)

    combined = build_combined_dataframe(price, load, wind, solar)

    if combined is None or combined.empty:
        return None, build_empty_summary_row(
            country_name=country_name,
            country_config=country_config,
            status="no_data",
        )

    normalized = normalize_to_15min(combined)
    normalized = remove_feb_29(normalized)

    first_datetime, last_datetime = get_actual_data_range(normalized)

    end_year = pd.Timestamp.now(tz=timezone).year

    final_table = build_yearly_pivot(
        normalized,
        country=country_name,
        start_year=start_year,
        end_year=end_year,
    )

    summary_row = {
        "country": country_name,
        "zone": zone,
        "timezone": timezone,
        "sheet_name": sheet_name,
        "enabled": country_config.get("enabled", False),
        "export": country_config.get("export", False),
        "configured_start_year": start_year,
        "rows": len(final_table),
        "first_datetime": first_datetime,
        "last_datetime": last_datetime,
        "price_fill_%": calculate_fill_percent(normalized, "price"),
        "consumption_fill_%": calculate_fill_percent(normalized, "consumption"),
        "wind_fill_%": calculate_fill_percent(normalized, "wind"),
        "solar_fill_%": calculate_fill_percent(normalized, "solar"),
        "quality_score": 0,
        "status": "success",
    }

    summary_row["quality_score"] = calculate_quality_score(summary_row)

    if summary_row["quality_score"] < 100:
        summary_row["status"] = "partial_success"

    return {
        "country": country_name,
        "sheet_name": sheet_name,
        "data": final_table,
    }, summary_row


def build_all_datasets():
    countries = load_countries_config()

    country_tables = []
    summary_rows = []

    def build_all_datasets():
    countries = load_countries_config()

    country_tables = []
    summary_rows = []

    for country_name, country_config in countries.items():
        if country_config.get("export") is not True:
            continue

        country_table, summary_row = build_country_dataset(
            country_name=country_name,
            country_config=country_config,
        )

        if country_table is not None:
            country_tables.append(country_table)
            summary_rows.append(summary_row)

    summary_df = pd.DataFrame(summary_rows)

    return country_tables, summary_df