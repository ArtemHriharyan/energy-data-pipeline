import pandas as pd


def normalize_to_15min(data):
    df = data.copy()

    if not isinstance(df.index, pd.DatetimeIndex):
        raise ValueError("DataFrame должен иметь DatetimeIndex")

    # ВАЖНО: работаем в локальном времени страны, не переводим в UTC
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)

    df = df.sort_index()

    # Убираем дубли, которые могут появиться на переходах времени
    df = df.groupby(df.index).mean()

    start = df.index.min().floor("D")
    end = df.index.max().ceil("D")

    full_index = pd.date_range(
        start=start,
        end=end,
        freq="15min",
        inclusive="left",
    )

    df = df.reindex(full_index)

    # Заполняем только короткие пропуски после часовых значений:
    # 00:00 -> 00:15, 00:30, 00:45
    # но не тянем значения на большие разрывы
    df = df.ffill(limit=3)

    return df


def remove_feb_29(data):
    df = data.copy()

    return df[~((df.index.month == 2) & (df.index.day == 29))]