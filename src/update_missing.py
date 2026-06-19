import os
import time
import ast
from pathlib import Path
from datetime import datetime

import yaml
import pandas as pd
from dotenv import load_dotenv
from entsoe import EntsoePandasClient

from drive_storage import (
    load_metric_from_drive,
    write_parquet_to_drive,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "output"
CONFIG_FILE = PROJECT_ROOT / "config" / "countries.yaml"

OUTPUT_DIR.mkdir(exist_ok=True)

ERRORS_OUTPUT_FILE = OUTPUT_DIR / "update_errors.xlsx"

load_dotenv(PROJECT_ROOT / ".env")

API_KEY = os.getenv("ENTSOE_API_KEY")

if not API_KEY:
    raise ValueError("ENTSOE_API_KEY not found. Check your .env file")

client = EntsoePandasClient(api_key=API_KEY)

MAX_ATTEMPTS = 4
BASE_SLEEP_SECONDS = 10
REQUEST_PAUSE_SECONDS = 1

REFRESH_CURRENT_MONTH = True
REFRESH_PREVIOUS_MONTH = True


def load_countries_config():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"countries.yaml not found: {CONFIG_FILE}")

    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    if not config or "countries" not in config:
        raise ValueError("countries.yaml must contain the 'countries' section")

    return config["countries"]


def add_error(errors, country, zone, stage, error):
    errors.append({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "country": country,
        "zone": zone,
        "stage": stage,
        "error": str(error),
    })


def normalize_column_name(column):
    # Parquet requires unique string column names.
    # ENTSO-E generation data can come with MultiIndex columns or stringified tuples.
    if isinstance(column, tuple):
        parts = column
    elif isinstance(column, str):
        try:
            parsed = ast.literal_eval(column)

            if isinstance(parsed, tuple):
                parts = parsed
            else:
                return column
        except Exception:
            return column
    else:
        return str(column)

    return " | ".join(str(part) for part in parts if str(part))


def prepare_dataframe_for_parquet(data):
    # Normalize Series/DataFrame before saving to Parquet.
    if data is None:
        return None

    if isinstance(data, pd.Series):
        column_name = data.name if data.name else "value"
        data = data.to_frame(name=column_name)

    if not isinstance(data, pd.DataFrame):
        return data

    data = data.copy()
    data.columns = [normalize_column_name(column) for column in data.columns]

    # If ENTSO-E returns the same generation column twice, merge duplicates.
    if data.columns.duplicated().any():
        data = data.T.groupby(level=0, sort=False).sum(min_count=1).T

    return data


def month_ranges(start, end):
    current = start

    while current < end:
        next_month = current + pd.DateOffset(months=1)
        chunk_end = min(next_month, end)

        yield current, chunk_end

        current = chunk_end


def get_refresh_start(existing_data, start, timezone):
    if existing_data is None or existing_data.empty:
        return start

    last_datetime = existing_data.index.max()

    if last_datetime.tzinfo is None:
        last_datetime = last_datetime.tz_localize(timezone)

    current_month_start = pd.Timestamp.now(tz=timezone).replace(
        day=1,
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    previous_month_start = current_month_start - pd.DateOffset(months=1)

    if REFRESH_PREVIOUS_MONTH:
        return max(start, previous_month_start)

    if REFRESH_CURRENT_MONTH:
        return max(start, current_month_start)

    return max(start, last_datetime)


def safe_query_with_retry(country_name, zone, metric, query_func, start, end, errors):
    last_error = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            print(
                f"[QUERY] {country_name} / {metric} / "
                f"{start} → {end} / attempt {attempt}/{MAX_ATTEMPTS}"
            )

            result = query_func(start=start, end=end)

            if result is None:
                print(f"[EMPTY] {country_name} / {metric}: {start} → {end}")
                return None

            if hasattr(result, "empty") and result.empty:
                print(f"[EMPTY] {country_name} / {metric}: {start} → {end}")
                return None

            return result

        except Exception as e:
            last_error = e
            error_name = type(e).__name__

            print(
                f"[QUERY ERROR] {country_name} / {metric} / "
                f"{start} → {end}: {error_name}: {repr(e)}"
            )

            # NoMatchingDataError means the API has no data for this period.
            # Retrying the same month will not help.
            if error_name == "NoMatchingDataError":
                return None

            if attempt < MAX_ATTEMPTS:
                time.sleep(BASE_SLEEP_SECONDS * attempt)

    add_error(
        errors,
        country_name,
        zone,
        metric,
        f"Failed to load period {start} → {end}: "
        f"{type(last_error).__name__}: {repr(last_error)}",
    )

    return None


def find_first_available_month(
    country_name,
    zone,
    metric,
    query_func,
    start,
    end,
    errors,
):
    print(
        f"[DISCOVERY] {country_name} / {metric}: "
        f"searching first available month"
    )

    for chunk_start, chunk_end in month_ranges(start, end):
        chunk = safe_query_with_retry(
            country_name=country_name,
            zone=zone,
            metric=metric,
            query_func=query_func,
            start=chunk_start,
            end=chunk_end,
            errors=errors,
        )

        if chunk is not None and len(chunk) > 0:
            print(
                f"[DISCOVERY FOUND] {country_name} / {metric}: "
                f"first available month is {chunk_start:%Y-%m}"
            )
            return chunk_start, chunk

        print(
            f"[DISCOVERY EMPTY] {country_name} / {metric}: "
            f"{chunk_start:%Y-%m}"
        )

        time.sleep(REQUEST_PAUSE_SECONDS)

    add_error(
        errors,
        country_name,
        zone,
        metric,
        "No available data found in discovery range",
    )

    return None, None


def merge_old_and_new(existing_data, new_chunks):
    frames = []

    existing_data = prepare_dataframe_for_parquet(existing_data)

    prepared_chunks = [
        prepare_dataframe_for_parquet(chunk)
        for chunk in new_chunks
        if chunk is not None and len(chunk) > 0
    ]

    if existing_data is not None and len(existing_data) > 0:
        frames.append(existing_data)

    frames.extend(prepared_chunks)

    if not frames:
        return None

    result = pd.concat(frames)
    result = result.sort_index()

    if isinstance(result.index, pd.DatetimeIndex):
        result = result[~result.index.duplicated(keep="last")]

    result = prepare_dataframe_for_parquet(result)

    return result


def update_metric(country_name, zone, timezone, metric, query_func, start, end, errors):
    print("\n" + "-" * 80)
    print(f"[METRIC] {country_name} / {metric}")

    existing_data = load_metric_from_drive(country_name, metric)
    existing_data = prepare_dataframe_for_parquet(existing_data)

    new_chunks = []

    if existing_data is None or existing_data.empty:
        print(f"[NO EXISTING] {country_name} / {metric}")

        refresh_start, first_chunk = find_first_available_month(
            country_name=country_name,
            zone=zone,
            metric=metric,
            query_func=query_func,
            start=start,
            end=end,
            errors=errors,
        )

        if refresh_start is None:
            print(f"[NO DATA FOUND] {country_name} / {metric}")
            return

        if first_chunk is not None and len(first_chunk) > 0:
            new_chunks.append(prepare_dataframe_for_parquet(first_chunk))

        loop_start = refresh_start + pd.DateOffset(months=1)

    else:
        print(f"[EXISTING] {country_name} / {metric}")
        print("Rows:", len(existing_data))
        print("Start:", existing_data.index.min())
        print("End:", existing_data.index.max())

        refresh_start = get_refresh_start(
            existing_data=existing_data,
            start=start,
            timezone=timezone,
        )

        loop_start = refresh_start

    if refresh_start >= end:
        print(f"[UP TO DATE] {country_name} / {metric}")
        return

    print(f"[REFRESH RANGE] {country_name} / {metric}: {refresh_start} → {end}")

    for chunk_start, chunk_end in month_ranges(loop_start, end):
        chunk = safe_query_with_retry(
            country_name=country_name,
            zone=zone,
            metric=metric,
            query_func=query_func,
            start=chunk_start,
            end=chunk_end,
            errors=errors,
        )

        if chunk is not None and len(chunk) > 0:
            new_chunks.append(prepare_dataframe_for_parquet(chunk))
        else:
            add_error(
                errors,
                country_name,
                zone,
                metric,
                f"Empty or failed month: {chunk_start:%Y-%m}",
            )

        time.sleep(REQUEST_PAUSE_SECONDS)

    updated_data = merge_old_and_new(existing_data, new_chunks)

    if updated_data is None or updated_data.empty:
        add_error(
            errors,
            country_name,
            zone,
            metric,
            "No data after update",
        )
        return

    updated_data = prepare_dataframe_for_parquet(updated_data)

    write_parquet_to_drive(
        country_name=country_name,
        metric=metric,
        data=updated_data,
    )

    print(f"[DRIVE SAVED] {country_name}_{metric}.parquet")
    print("Rows:", len(updated_data))
    print("Start:", updated_data.index.min())
    print("End:", updated_data.index.max())


def process_country(country_name, country_config, errors):
    if country_config.get("enabled") is not True:
        print(f"[DISABLED] {country_name}")
        return

    zone = country_config["zone"]
    timezone = country_config["timezone"]
    start_year = int(country_config["start_year"])

    start = pd.Timestamp(f"{start_year}-01-01", tz=timezone)
    end = pd.Timestamp.now(tz=timezone).normalize() + pd.Timedelta(days=1)

    print("\n" + "=" * 100)
    print(f"Country: {country_name}")
    print(f"Zone: {zone}")
    print(f"Update period: {start} → {end}")

    update_metric(
        country_name=country_name,
        zone=zone,
        timezone=timezone,
        metric="price",
        query_func=lambda start, end: client.query_day_ahead_prices(
            zone,
            start=start,
            end=end,
        ),
        start=start,
        end=end,
        errors=errors,
    )

    update_metric(
        country_name=country_name,
        zone=zone,
        timezone=timezone,
        metric="load",
        query_func=lambda start, end: client.query_load(
            zone,
            start=start,
            end=end,
        ),
        start=start,
        end=end,
        errors=errors,
    )

    update_metric(
        country_name=country_name,
        zone=zone,
        timezone=timezone,
        metric="generation",
        query_func=lambda start, end: client.query_generation(
            zone,
            start=start,
            end=end,
        ),
        start=start,
        end=end,
        errors=errors,
    )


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
        errors_df.to_excel(writer, sheet_name="errors", index=False)

    print(f"\nUpdate errors Excel saved: {ERRORS_OUTPUT_FILE}")


def main():
    countries = load_countries_config()
    errors = []

    for country_name, country_config in countries.items():
        process_country(country_name, country_config, errors)

    save_errors_excel(errors)

    print("\nDone.")
    print(f"Countries in config: {len(countries)}")
    print(f"Errors: {len(errors)}")


if __name__ == "__main__":
    main()