from copy import deepcopy

import dash_bootstrap_components as dbc
from dash import html
from dash.dash_table import DataTable
import plotly.express as px
import plotly.graph_objects as go
from dash.dash_table.Format import Scheme, Symbol, Group, Format
from dash.dcc import Graph

from psa_car_controller.psacc.application.charging import Charging
from psa_car_controller.psacc.model.car import Car
from psa_car_controller.psacc.repository.trips import Trip
from psa_car_controller.psacc.repository.db import Database
from psa_car_controller.web.app import dash_app

# pylint: disable=invalid-name
from psa_car_controller.web.tools.utils import card_value_div, dash_date_to_datetime

ERROR_DIV = dbc.Alert("No data to show, there is probably no trips recorded yet", color="danger")
PADDING_TOP = {"padding-top": "1em"}
consumption_fig = ERROR_DIV
consumption_df = ERROR_DIV
trips_map = ERROR_DIV
consumption_fig_by_speed = ERROR_DIV
consumption_fig_by_temp = ERROR_DIV
fuel_consumption_fig = ERROR_DIV
fuel_consumption_fig_by_speed = ERROR_DIV
table_fig = ERROR_DIV
info = ""
battery_table = ERROR_DIV

AVG_CHARGE_SPEED = "avg_chg_speed"
AVG_EMISSION_KM = "avg_emission_km"
AVG_EMISSION_KW = "avg_emission_kw"
ELEC_CONSUM_KW = "elec_consum_kw"
ELEC_CONSUM_PRICE = "elec_consum_price"
AVG_CONSUM_KW = "avg_consum_kw"
AVG_CONSUM_PRICE = "avg_consum_price"
AVG_FUEL_CONSUM_KM = "avg_fuel_consum_km"
FUEL_CONSUM_L = "fuel_consum_l"
EV_RATIO = "ev_ratio"
TOTAL_DISTANCE = "total_distance"
CURRENCY = "€"
EXPORT_FORMAT = "csv"

MD_PRIMARY = "#1a73e8"
MD_ACCENT = "#00897b"
MD_FUEL = "#f57c00"


def apply_material_layout(fig):
    fig.update_layout(
        font={"family": "Roboto, -apple-system, BlinkMacSystemFont, sans-serif", "color": "#1f1f1f", "size": 13},
        title={"font": {"size": 17, "color": "#1f1f1f"}, "x": 0.01, "xanchor": "left"},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin={"t": 54, "b": 46, "l": 56, "r": 24},
        hoverlabel={"bgcolor": "#1f1f1f", "font_color": "#ffffff", "bordercolor": "#1f1f1f"},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1},
    )
    fig.update_xaxes(showgrid=False, linecolor="#dadce0", zeroline=False)
    fig.update_yaxes(gridcolor="#e8eaed", linecolor="rgba(0,0,0,0)", zeroline=False)
    return fig


def get_summary_cards(car: Car = None):
    cards = {}
    if car is None or car.has_battery():
        cards["Average electric"] = {
            "text": [card_value_div(AVG_CONSUM_KW, "kWh/100km"),
                     card_value_div(AVG_CONSUM_PRICE, f"{CURRENCY}/100km")],
            "src": dash_app.get_asset_url("images/consumption.svg")
        }
    if car is not None and car.has_fuel():
        cards["Fuel consumption"] = {
            "text": [card_value_div(AVG_FUEL_CONSUM_KM, "L/100km"),
                     card_value_div(FUEL_CONSUM_L, "L")],
            "src": dash_app.get_asset_url("images/fuel.svg")
        }
    if car is not None and car.is_hybrid():
        cards["Electric driving"] = {
            "text": [card_value_div(EV_RATIO, "% EV"),
                     card_value_div(TOTAL_DISTANCE, "km")],
            "src": dash_app.get_asset_url("images/ev-mode.svg")
        }
    if car is None or car.has_battery():
        cards["Electricity used"] = {
            "text": [card_value_div(ELEC_CONSUM_KW, "kWh"),
                     card_value_div(ELEC_CONSUM_PRICE, CURRENCY)],
            "src": dash_app.get_asset_url("images/electricity bill.svg")
        }
        cards["Average charge speed"] = {
            "text": [card_value_div(AVG_CHARGE_SPEED, "kW")],
            "src": dash_app.get_asset_url("images/battery-charge-line.svg")
        }
        cards["Average emission"] = {
            "text": [card_value_div(AVG_EMISSION_KM, "g/km"),
                     card_value_div(AVG_EMISSION_KW, "g/kWh")],
            "src": dash_app.get_asset_url("images/pollution.svg")
        }
    return cards


def get_figures(car: Car):
    global consumption_fig, trips_map, consumption_fig_by_speed, table_fig, battery_table, consumption_fig_by_temp, \
        fuel_consumption_fig, fuel_consumption_fig_by_speed
    lats = [42, 41]
    lons = [1, 2]
    names = ["undefined", "undefined"]
    trips_map = go.Figure(go.Scattermap(
        mode="lines",
        lat=lats, lon=lons,
        hovertext=names,
        showlegend=False))
    trips_map.update_layout(map={"style": "style.json", "zoom": 12,
                                 "center": {"lat": lats[0], "lon": lons[0]}},
                            margin={"t": 0, "b": 0, "l": 0, "r": 0})
    trips_map.add_trace(go.Scattermap(
        mode="markers",
        marker={"symbol": "marker", "size": 20},
        lon=[lons[0]], lat=[lats[0]],
        showlegend=False, name="Last Position"))
    # table
    nb_format = Format(precision=2, scheme=Scheme.fixed, symbol=Symbol.yes, group=Group.yes)
    style_cell_conditional = []
    if car.is_electric():
        style_cell_conditional.append({'if': {'column_id': 'consumption_fuel_km', }, 'display': 'None', })
    if car.is_thermal():
        style_cell_conditional.append({'if': {'column_id': 'consumption_km', }, 'display': 'None', })
    table_fig = DataTable(
        id='trips-table',
        export_format=EXPORT_FORMAT,
        sort_action='custom',
        sort_by=[{'column_id': 'id', 'direction': 'desc'}],
        style_data={
            'width': '10%',
            'maxWidth': '10%',
            'minWidth': '10%',
            'color': '#3c4043'
        },
        columns=[{'id': 'id', 'name': '#', 'type': 'numeric'},
                 {'id': 'start_at_str', 'name': 'start at', 'type': 'datetime'},
                 {'id': 'duration', 'name': 'duration', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" min").precision(0)},
                 {'id': 'speed_average', 'name': 'avg. speed', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" km/h").precision(0)},
                 {'id': 'consumption_km', 'name': 'avg. elec.', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" kWh/100km")},
                 {'id': 'consumption_fuel_km', 'name': 'avg. fuel', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" L/100km")},
                 {'id': 'distance', 'name': 'distance', 'type': 'numeric',
                  'format': nb_format.symbol_suffix(" km").precision(1)},
                 {'id': 'mileage', 'name': 'mileage', 'type': 'numeric',
                  'format': nb_format},
                 {'id': 'altitude_diff', 'name': 'altitude diff', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" m").precision(0)}
                 ],
        style_data_conditional=[
            {
                'if': {'column_id': ['id']},
                'width': '5%'
            },
            {
                'if': {'column_id': ['altitude_diff']},
                'color': '#1f1f1f'
            },
            {
                'if': {
                    'filter_query': '{consumption_fuel_km} > 0',
                    'column_id': 'consumption_fuel_km'
                },
                'color': '#e65100',
                'fontWeight': '600'
            },
            {
                'if': {
                    'filter_query': '{consumption_km} > 0',
                    'column_id': 'consumption_km'
                },
                'color': '#1a73e8',
                'fontWeight': '500'
            }
        ],
        style_cell_conditional=style_cell_conditional,
        data=[],
        page_size=50
    )
    # consumption_fig
    consumption_fig = px.histogram(x=[0], y=[1], title='Consumption of the car',
                                   histfunc="avg", color_discrete_sequence=[MD_PRIMARY])
    consumption_fig.update_layout(yaxis_title="Consumption (kWh/100km)", xaxis_title="Date", bargap=0.12)
    consumption_fig.update_xaxes(type="date", tickformat="%d/%m/%Y")
    apply_material_layout(consumption_fig)

    consumption_fig_by_speed = px.histogram(data_frame=[{"start_at": 1, "speed_average": 2}], x="start_at",
                                            y="speed_average", histfunc="avg",
                                            title="Consumption by speed",
                                            color_discrete_sequence=[MD_PRIMARY])
    consumption_fig_by_speed.update_traces(xbins_size=15)
    consumption_fig_by_speed.update_layout(bargap=0.08)
    consumption_fig_by_speed.add_trace(go.Scatter(mode="markers", x=[0], y=[0], name="Trips",
                                                  marker={"color": MD_ACCENT, "size": 7, "opacity": 0.75}))
    consumption_fig_by_speed.update_layout(xaxis_title="Average speed (km/h)", yaxis_title="Consumption (kWh/100km)")
    apply_material_layout(consumption_fig_by_speed)
    # battery_table
    battery_table = DataTable(
        id='battery-table',
        export_format=EXPORT_FORMAT,
        sort_action='custom',
        style_data={
            'width': '10%',
            'maxWidth': '10%',
            'minWidth': '10%',
            'color': '#3c4043'
        },
        sort_by=[{'column_id': 'start_at_str', 'direction': 'desc'}],
        columns=[{'id': 'start_at_str', 'name': 'start at', 'type': 'datetime'},
                 {'id': 'stop_at_str', 'name': 'stop at', 'type': 'datetime'},
                 {'id': 'duration_str', 'name': 'duration', 'type': 'text'},
                 {'id': 'duration_min', 'name': 'duration (min)', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" min").precision(0)},
                 {'id': 'start_level', 'name': 'start level', 'type': 'numeric'},
                 {'id': 'end_level', 'name': 'end level', 'type': 'numeric'},
                 {'id': 'co2', 'name': 'CO2', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" g/kWh").precision(1)},
                 {'id': 'kw', 'name': 'consumption', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" kWh").precision(2)},
                 {'id': 'price', 'name': 'price', 'type': 'numeric',
                  'format': deepcopy(nb_format).symbol_suffix(" " + CURRENCY).precision(2), 'editable': True},
                 {'id': 'charging_mode', 'name': 'charging mode', 'type': 'text'},
                 {'id': 'mileage', 'name': 'mileage', 'type': 'numeric', 'format': nb_format},
                 ],
        data=[],
        page_size=50,
        style_data_conditional=[
            {
                'if': {'column_id': ['start_level', "end_level"]},
                'color': '#1f1f1f',
                'fontWeight': '500'
            },
            {
                'if': {
                    'filter_query': '{start_level} < 15',
                    'column_id': 'start_level'
                },
                'color': '#d93025',
                'fontWeight': '600'
            },
            {
                'if': {
                    'filter_query': '{end_level} > 85',
                    'column_id': 'end_level'
                },
                'color': '#188038',
                'fontWeight': '600'
            },
            {
                'if': {
                    'filter_query': '{charging_mode} = "Quick"'
                },
                'backgroundColor': '#e8f0fe'
            },
            {
                'if': {'column_id': 'price'},
                'color': '#1a73e8',
                'fontWeight': '600'
            }
        ],
    )
    consumption_fig_by_temp = px.histogram(x=[0], y=[0],
                                           histfunc="avg", title="Consumption by temperature",
                                           color_discrete_sequence=[MD_PRIMARY])
    consumption_fig_by_temp.update_traces(xbins_size=2)
    consumption_fig_by_temp.update_layout(bargap=0.08)
    consumption_fig_by_temp.add_trace(
        go.Scatter(mode="markers", x=[0], y=[0], name="Trips",
                   marker={"color": MD_ACCENT, "size": 7, "opacity": 0.75}))
    consumption_fig_by_temp.update_layout(xaxis_title="Average temperature (°C)",
                                          yaxis_title="Consumption (kWh/100km)")
    apply_material_layout(consumption_fig_by_temp)

    fuel_consumption_fig = px.histogram(x=[0], y=[1], title='Fuel consumption over time',
                                        histfunc="avg", color_discrete_sequence=[MD_FUEL])
    fuel_consumption_fig.update_layout(yaxis_title="Fuel consumption (L/100km)", xaxis_title="Date", bargap=0.12)
    fuel_consumption_fig.update_xaxes(type="date", tickformat="%d/%m/%Y")
    apply_material_layout(fuel_consumption_fig)

    fuel_consumption_fig_by_speed = px.histogram(data_frame=[{"start_at": 1, "speed_average": 2}], x="start_at",
                                                 y="speed_average", histfunc="avg",
                                                 title="Fuel consumption by speed",
                                                 color_discrete_sequence=[MD_FUEL])
    fuel_consumption_fig_by_speed.update_traces(xbins_size=15)
    fuel_consumption_fig_by_speed.update_layout(bargap=0.08)
    fuel_consumption_fig_by_speed.add_trace(
        go.Scatter(mode="markers", x=[0], y=[0], name="Trips",
                   marker={"color": "#bf360c", "size": 7, "opacity": 0.75}))
    fuel_consumption_fig_by_speed.update_layout(xaxis_title="Average speed (km/h)",
                                                yaxis_title="Fuel consumption (L/100km)")
    apply_material_layout(fuel_consumption_fig_by_speed)
    return True


def get_battery_curve_fig(row: dict, car: Car):
    start_date = dash_date_to_datetime(row["start_at"])
    conn = Database.get_db()
    charge = Database.get_charge(car.vin, start_date)
    battery_curves = Charging.get_battery_curve(conn, charge, car)
    battery_curves_dict = list(map(lambda bc: bc.__dict__, battery_curves))
    fig = px.line(battery_curves_dict, x="level", y="speed", color_discrete_sequence=[MD_PRIMARY])
    fig.update_layout(xaxis_title="Battery (%)", yaxis_title="Charging speed (kW)")
    apply_material_layout(fig)
    return html.Div(Graph(figure=fig))


def get_altitude_fig(trip: Trip):
    conn = Database.get_db()
    res = list(map(list, conn.execute("SELECT mileage, altitude FROM position WHERE Timestamp>=? and Timestamp<=?;",
                                      (trip.start_at, trip.end_at)).fetchall()))
    if not res:
        return dbc.Alert("No altitude profile available for this trip (imported from CSV).", color="info")
    start_mileage = res[0][0]
    for line in res:
        line[0] = line[0] - start_mileage
    fig = px.line(res, x=0, y=1, color_discrete_sequence=[MD_ACCENT])
    fig.update_layout(xaxis_title="Distance (km)", yaxis_title="Altitude (m)")
    apply_material_layout(fig)
    return html.Div(Graph(figure=fig))
