import os
import time
from pathlib import Path
from datetime import datetime

import yaml
import pandas as pd
from dotenv import load_dotenv
from entsoe import EntsoePandasClient

from normalizer import normalize_to_15min, remove_feb_29
from pivot_builder import build_yearly_pivot


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "output"
CONFIG_FILE = PROJECT_ROOT / "config" / "countries.yaml"

OUTPUT_DIR.mkdir(exist_ok=True)

DATA_OUTPUT_FILE = OUTPUT_DIR / "energy_data.xlsx"
ERRORS_OUTPUT_FILE = OUTPUT_DIR / "energy_errors.xlsx"

load_dotenv(PROJECT_ROOT / ".env")

API_KEY = os.getenv("ENTSOE_API_KEY")

if not API_KEY:
    raise ValueError("ENTSOE_API_KEY не найден. Проверь файл .env")

client = EntsoePandasClient(api_key=API_KEY)

REQUIRED_FIELDS = [
    "enabled",
    "zone",
    "timezone",
    "sheet_name",
    "start_year",
]

MAX_ATTEMPTS = 4
BASE_SLEEP_SECONDS = 10
REQUEST_PAUSE_SECONDS = 1


def load_countries_config():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"Файл countries.yaml не найден: {CONFIG_FILE}")

    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    if not config or "countries" not in config:
        raise ValueError("В countries.yaml должен быть раздел countries")

    return config["countries"]


def add_error(errors, country, zone, stage, error):
    errors.append({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "country": country,
        "zone": zone,
        "stage": stage,
        "error": str(error),
    })


def validate_country_config(country_name, country_config):
    errors = []

    if not isinstance(country_config, dict):
        errors.append("Настройки страны должны быть словарём")
        return errors

    for field in REQUIRED_FIELDS:
        if field not in country_config:
            errors.append(f"Не заполнено обязательное поле: {field}")

    if "enabled" in country_config and not isinstance(country_config["enabled"], bool):
        errors.append("Поле enabled должно быть true или false")

    if "start_year" in country_config:
        try:
            int(country_config["start_year"])
        except Exception:
            errors.append("Поле start_year должно быть числом")

    return errors


def month_ranges(start, end):
    current = start

    while current < end:
        next_month = current + pd.DateOffset(months=1)
        chunk_end = min(next_month, end)

        yield current, chunk_end

        current = chunk_end


def safe_query_with_retry(country_name, zone, stage, query_func, start, end, errors):
    last_error = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            print(
                f"[QUERY] {country_name} / {stage} / "
                f"{start} → {end} / attempt {attempt}/{MAX_ATTEMPTS}"
            )

            result = query_func(start=start, end=end)

            if result is None:
                print(f"[EMPTY] {country_name} / {stage}: {start} → {end}")
                return None

            if hasattr(result, "empty") and result.empty:
                print(f"[EMPTY] {country_name} / {stage}: {start} → {end}")
                return None

            return result

        except Exception as e:
            last_error = e

            print(
                f"[RETRY] {country_name} / {stage} / "
                f"{start} → {end} / attempt {attempt}/{MAX_ATTEMPTS}: {e}"
            )

            if attempt < MAX_ATTEMPTS:
                time.sleep(BASE_SLEEP_SECONDS * attempt)

    add_error(
        errors,
        country_name,
        zone,
        stage,
        f"Не удалось загрузить период {start} → {end}: {last_error}",
    )

    return None


def query_by_months(country_name, zone, stage, query_func, start, end, errors):
    chunks = []

    for chunk_start, chunk_end in month_ranges(start, end):
        chunk = safe_query_with_retry(
            country_name=country_name,
            zone=zone,
            stage=stage,
            query_func=query_func,
            start=chunk_start,
            end=chunk_end,
            errors=errors,
        )

        if chunk is not None and len(chunk) > 0:
            chunks.append(chunk)
        else:
            add_error(
                errors,
                country_name,
                zone,
                stage,
                f"Пустой или не загруженный период: {chunk_start} → {chunk_end}",
            )

        time.sleep(REQUEST_PAUSE_SECONDS)

    if not chunks:
        add_error(
            errors,
            country_name,
            zone,
            stage,
            f"Нет данных за весь период {start} → {end}",
        )
        return None

    result = pd.concat(chunks)
    result = result.sort_index()

    if isinstance(result.index, pd.DatetimeIndex):
        result = result[~result.index.duplicated(keep="first")]

    return result


def detect_resolution(data):
    if data is None or len(data) < 2:
        return "not enough data"

    diffs = pd.Series(data.index).diff().dropna()
    return diffs.value_counts().to_dict()


def print_summary(name, data):
    print("\n" + "=" * 80)
    print(name)

    if data is None or len(data) == 0:
        print("No data")
        return

    print("Rows:", len(data))
    print("Start:", data.index.min())
    print("End:", data.index.max())
    print("Resolution:", detect_resolution(data))
    print("\nPreview:")
    print(data.head())

    if isinstance(data, pd.DataFrame):
        print("\nColumns:")
        for col in data.columns:
            print(" -", col)


def prepare_for_excel(data):
    if data is None:
        return None

    result = data.copy()

    if isinstance(result.index, pd.DatetimeIndex) and result.index.tz is not None:
        result.index = result.index.tz_localize(None)

    return result


def safe_query(country_name, zone, stage, query_func, errors):
    try:
        return query_func()
    except Exception as e:
        add_error(errors, country_name, zone, stage, e)
        print(f"[ERROR] {country_name} / {stage}: {e}")
        return None


def extract_wind_and_solar(generation):
    wind = None
    solar = None

    if isinstance(generation, pd.DataFrame):
        wind_cols = [c for c in generation.columns if "Wind" in str(c)]
        solar_cols = [c for c in generation.columns if "Solar" in str(c)]

        print("\nDetected wind columns:", wind_cols)
        print("Detected solar columns:", solar_cols)

        if wind_cols:
            wind = generation[wind_cols].sum(axis=1)

        if solar_cols:
            solar = generation[solar_cols].sum(axis=1)

    return wind, solar


def build_combined_dataframe(price, load, wind, solar):
    frames = []

    if price is not None and len(price) > 0:
        frames.append(price.rename("price"))

    if load is not None and len(load) > 0:
        if isinstance(load, pd.DataFrame):
            if "Actual Load" in load.columns:
                frames.append(load["Actual Load"].rename("consumption"))
            else:
                frames.append(load.iloc[:, 0].rename("consumption"))
        else:
            frames.append(load.rename("consumption"))

    if wind is not None and len(wind) > 0:
        frames.append(wind.rename("wind"))

    if solar is not None and len(solar) > 0:
        frames.append(solar.rename("solar"))

    if not frames:
        return None

    combined = pd.concat(frames, axis=1, sort=True)
    return combined.sort_index()


def calculate_fill_percent(df, column):
    if df is None or df.empty or column not in df.columns:
        return 0

    return round(df[column].notna().mean() * 100, 2)


def calculate_quality_score(summary_row):
    values = [
        summary_row["price_fill_%"],
        summary_row["consumption_fill_%"],
        summary_row["wind_fill_%"],
        summary_row["solar_fill_%"],
    ]

    return round(sum(values) / len(values), 2)


def make_safe_sheet_name(sheet_name):
    invalid_chars = ["\\", "/", "*", "[", "]", ":", "?"]

    result = str(sheet_name)

    for char in invalid_chars:
        result = result.replace(char, "_")

    return result[:31]


def process_country(country_name, country_config, errors):
    validation_errors = validate_country_config(country_name, country_config)

    zone = country_config.get("zone") if isinstance(country_config, dict) else None

    if validation_errors:
        for error in validation_errors:
            add_error(errors, country_name, zone, "config_validation", error)

        return None, {
            "country": country_name,
            "zone": zone,
            "timezone": None,
            "sheet_name": None,
            "start_year": None,
            "rows": 0,
            "first_datetime": None,
            "last_datetime": None,
            "price_fill_%": 0,
            "consumption_fill_%": 0,
            "wind_fill_%": 0,
            "solar_fill_%": 0,
            "quality_score": 0,
            "status": "config_error",
        }

    if country_config["enabled"] is not True:
        return None, {
            "country": country_name,
            "zone": country_config["zone"],
            "timezone": country_config["timezone"],
            "sheet_name": country_config["sheet_name"],
            "start_year": country_config["start_year"],
            "rows": 0,
            "first_datetime": None,
            "last_datetime": None,
            "price_fill_%": 0,
            "consumption_fill_%": 0,
            "wind_fill_%": 0,
            "solar_fill_%": 0,
            "quality_score": 0,
            "status": "disabled",
        }

    zone = country_config["zone"]
    timezone = country_config["timezone"]
    sheet_name = country_config["sheet_name"]
    start_year = int(country_config["start_year"])

    start = pd.Timestamp(f"{start_year}-01-01", tz=timezone)
    end = pd.Timestamp.now(tz=timezone).normalize() + pd.Timedelta(days=1)

    print("\n" + "=" * 100)
    print(f"Страна: {country_name}")
    print(f"Зона: {zone}")
    print(f"Лист: {sheet_name}")
    print(f"Период: {start} → {end}")

    price = query_by_months(
        country_name=country_name,
        zone=zone,
        stage="query_day_ahead_prices",
        query_func=lambda start, end: client.query_day_ahead_prices(
            zone,
            start=start,
            end=end,
        ),
        start=start,
        end=end,
        errors=errors,
    )

    load = query_by_months(
        country_name=country_name,
        zone=zone,
        stage="query_load",
        query_func=lambda start, end: client.query_load(
            zone,
            start=start,
            end=end,
        ),
        start=start,
        end=end,
        errors=errors,
    )

    generation = query_by_months(
        country_name=country_name,
        zone=zone,
        stage="query_generation",
        query_func=lambda start, end: client.query_generation(
            zone,
            start=start,
            end=end,
        ),
        start=start,
        end=end,
        errors=errors,
    )

    wind, solar = extract_wind_and_solar(generation)

    print_summary(f"{country_name} / PRICE DAY-AHEAD", price)
    print_summary(f"{country_name} / ACTUAL LOAD", load)
    print_summary(f"{country_name} / GENERATION", generation)
    print_summary(f"{country_name} / WIND", wind)
    print_summary(f"{country_name} / SOLAR", solar)

    combined = build_combined_dataframe(price, load, wind, solar)

    if combined is None or combined.empty:
        add_error(errors, country_name, zone, "build_combined_dataframe", "Нет данных для формирования таблицы")

        return None, {
            "country": country_name,
            "zone": zone,
            "timezone": timezone,
            "sheet_name": sheet_name,
            "start_year": start_year,
            "rows": 0,
            "first_datetime": None,
            "last_datetime": None,
            "price_fill_%": 0,
            "consumption_fill_%": 0,
            "wind_fill_%": 0,
            "solar_fill_%": 0,
            "quality_score": 0,
            "status": "no_data",
        }

    normalized = normalize_to_15min(combined)
    normalized = remove_feb_29(normalized)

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
        "start_year": start_year,
        "rows": len(final_table),
        "first_datetime": normalized.index.min().tz_localize(None),
        "last_datetime": normalized.index.max().tz_localize(None),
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
        "sheet_name": make_safe_sheet_name(sheet_name),
        "data": final_table,
    }, summary_row


def save_main_excel(country_tables, summary_rows):
    summary_df = pd.DataFrame(summary_rows)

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

    print(f"\nОсновной Excel сохранён: {DATA_OUTPUT_FILE}")


def save_errors_excel(errors):
    if errors:
        errors_df = pd.DataFrame(errors)
    else:
        errors_df = pd.DataFrame(columns=[
            "timestamp",
            "country",
            "zone",
            "stage",
            "error",
        ])

    with pd.ExcelWriter(ERRORS_OUTPUT_FILE, engine="openpyxl") as writer:
        errors_df.to_excel(
            writer,
            sheet_name="errors",
            index=False,
        )

    print(f"Excel с ошибками сохранён: {ERRORS_OUTPUT_FILE}")


def main():
    countries = load_countries_config()

    country_tables = []
    summary_rows = []
    errors = []

    for country_name, country_config in countries.items():
        country_table, summary_row = process_country(
            country_name,
            country_config,
            errors,
        )

        summary_rows.append(summary_row)

        if country_table is not None:
            country_tables.append(country_table)

    save_main_excel(country_tables, summary_rows)
    save_errors_excel(errors)

    print("\nГотово.")
    print(f"Стран в конфиге: {len(countries)}")
    print(f"Выгружено стран: {len(country_tables)}")
    print(f"Ошибок: {len(errors)}")


if __name__ == "__main__":
    main()