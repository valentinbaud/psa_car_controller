import typing
from datetime import datetime, timedelta

import dash_bootstrap_components as dbc
from dash import html
from dash.development.base_component import Component
from pandas import DataFrame
from pytz import UTC


def unix_time_millis(date):
    return int(date.timestamp())


def get_marks_from_start_end(start, end):
    nb_marks = 10
    result = []
    time_delta = int((end - start).total_seconds() / nb_marks)
    current = start
    if time_delta > 0:
        while current <= end:
            result.append(current)
            current += timedelta(seconds=time_delta)
        result[-1] = end
        if time_delta < 3600 * 24:
            if time_delta > 3600:
                date_f = '%x %Hh'
            else:
                date_f = '%x %Hh%M'
        else:
            date_f = '%x'
        marks = {}
        for date in result:
            marks[unix_time_millis(date)] = {"label": str(date.strftime(date_f))}
        return marks
    return None


def card_value_div(card_id, unit, value="-"):
    return html.Div([html.Div(value, id=card_id, className="md-kpi-value"),
                     html.Div(unit, className="md-kpi-unit")],
                    className="d-flex flex-row align-items-baseline")


def dash_date_to_datetime(st):
    if isinstance(st, (int, float)):
        return datetime.utcfromtimestamp(st / 1000).replace(tzinfo=UTC)
    return datetime.strptime(st, "%Y-%m-%dT%H:%M:%S.000Z").replace(tzinfo=UTC)


def create_card(card: dict):
    res = []
    for tile, value in card.items():
        rows = value["text"]
        html_text = [html.Div(row, className="d-flex flex-row") for row in rows]
        res.append(html.Div(
            dbc.Card([
                html.Div([
                    html.Div([
                        html.Div(tile, className="md-kpi-title"),
                        html.Div(html_text, style={"whiteSpace": "nowrap"})
                    ], className="flex-grow-1"),
                    html.Div(
                        html.Img(src=value.get("src", Component.UNDEFINED)),
                        className="md-kpi-icon-wrap ms-3"
                    )
                ], className="d-flex align-items-center justify-content-between h-100")
            ], className="h-100 md-kpi-card"),
            className="col-sm-12 col-md-6 col-lg-3 py-2"
        ))
    return res


def diff_dashtable(data, data_previous, row_id_name="row_id"):
    df, df_previous = DataFrame(data=data), DataFrame(data_previous)
    for _df in [df, df_previous]:
        if row_id_name not in _df.columns:
            raise ValueError(f"Column '{row_id_name}' not found in dataframes")
        _df = _df.set_index(row_id_name)
    mask = df.ne(df_previous)
    df_diff = df[mask].dropna(how="all", axis="columns").dropna(how="all", axis="rows")
    changes = []
    for idx, row in df_diff.iterrows():
        row.dropna(inplace=True)
        for change in row.items():
            changes.append(
                {
                    row_id_name: data[idx][row_id_name],
                    "column_name": change[0],
                    "current_value": change[1],
                    "previous_value": df_previous.at[idx, change[0]],
                }
            )
    return changes


def convert_to_number_if_number_else_return_str(value: str) -> typing.Union[float, int, str]:
    if value.isnumeric():
        return int(value)
    try:
        return float(value)
    except ValueError:
        return value
