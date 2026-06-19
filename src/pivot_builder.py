import pandas as pd


def build_yearly_pivot(data, country, start_year, end_year):
    if data is None or data.empty:
        return pd.DataFrame()

    df = data.copy()

    if not isinstance(df.index, pd.DatetimeIndex):
        raise ValueError("DataFrame должен иметь DatetimeIndex")

    # Здесь timezone уже не должно быть, но оставим защиту
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)

    df = df.sort_index()

    df["year"] = df.index.year
    df["Month"] = df.index.month
    df["Day"] = df.index.day
    df["Hour"] = df.index.hour
    df["Quarter"] = (df.index.minute // 15) + 1

    # Базовая сетка: 365 дней × 24 часа × 4 квартала
    base_index = pd.date_range(
        start="2001-01-01 00:00",
        end="2002-01-01 00:00",
        freq="15min",
        inclusive="left",
    )

    base = pd.DataFrame({
        "Month": base_index.month,
        "Day": base_index.day,
        "Hour": base_index.hour,
        "Quarter": (base_index.minute // 15) + 1,
    })

    base.insert(0, "country", country)

    metrics = {
        "price": "Price",
        "wind": "Wind",
        "solar": "Solar",
        "consumption": "Consumption",
    }

    result = base.copy()

    years = list(range(start_year, end_year + 1))
    base_keys = ["Month", "Day", "Hour", "Quarter"]
    base_multi_index = base.set_index(base_keys).index

    for metric_col, metric_name in metrics.items():
        if metric_col not in df.columns:
            for year in years:
                result[f"{metric_name} {year}"] = pd.NA
            continue

        pivot = df.pivot_table(
            index=base_keys,
            columns="year",
            values=metric_col,
            aggfunc="mean",
        )

        pivot = pivot.reindex(base_multi_index)

        for year in years:
            col_name = f"{metric_name} {year}"

            if year in pivot.columns:
                result[col_name] = pivot[year].values
            else:
                result[col_name] = pd.NA

    return result