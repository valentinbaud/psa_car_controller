import base64
from datetime import datetime
from threading import Lock
from typing import List
from urllib.parse import parse_qs, urlparse

import dash_bootstrap_components as dbc
from dash import callback_context, dcc, html
from dash.dependencies import Output, Input, State
from dash.exceptions import PreventUpdate
import time

from psa_car_controller.common import utils
from psa_car_controller.common.mylogger import CustomLogger
from psa_car_controller.psacc.application.car_controller import PSACarController
from psa_car_controller.psacc.application.csv_trip_importer import import_peugeot_csv
from psa_car_controller.psacc.model.car import Cars, Car
from psa_car_controller.psacc.model.charge import Charge

from psa_car_controller.psacc.repository.trips import Trips

from psa_car_controller.psacc.application.charging import Charging
from psa_car_controller.web import figures

from psa_car_controller.web.app import dash_app
from psa_car_controller.psacc.repository.db import Database
from psa_car_controller.web.tools.utils import diff_dashtable, unix_time_millis, get_marks_from_start_end, create_card
from psa_car_controller.web.view.config_oauth import get_oauth_config_layout
from psa_car_controller.web.view.config_views import log_layout, config_layout

# pylint: disable=invalid-name
from psa_car_controller.web.tools.figurefilter import FigureFilter
from psa_car_controller.web.view.control import get_control_tabs

from psa_car_controller import __version__
from psa_car_controller.web.view import api  # pylint: disable=unused-import

logger = CustomLogger.getLogger(__name__)

EMPTY_DIV = "empty-div"
CALLBACK_CREATED = False

trips: Trips = Trips()
chargings: List[dict]
min_date = max_date = min_millis = max_millis = step = marks = cached_layout = None
APP = PSACarController()


def get_default_car() -> Car:
    return APP.myp.vehicles_list[0]


def add_header(el):
    version = "v" + __version__
    github_url = "https://github.com/valentinbaud/psa_car_controller"
    dbc_version = dbc.Button(
        [html.I(className="bi bi-github"), html.Span(version)],
        size='sm',
        color="light",
        className="md-version-chip",
        external_link=True,
        href=github_url
    )
    settings_btn = dcc.Link(
        html.I(className="bi bi-gear-fill"),
        href=dash_app.get_relative_path("/config"),
        className="md-icon-btn",
        title="Settings"
    )
    car_badge = None
    if APP.is_good and APP.myp.vehicles_list:
        car_label = get_default_car().label
        if car_label:
            car_badge = html.Span(car_label, className="badge rounded-pill ms-2",
                                  style={"backgroundColor": "var(--md-primary-container)",
                                         "color": "var(--md-on-primary-container)",
                                         "fontWeight": "500", "fontSize": "0.78rem"})
    return dbc.Row([
        dbc.Col(
            dcc.Link(
                [html.Span(html.I(className="bi bi-ev-front-fill"), className="md-brand-icon"),
                 html.H1('My Car Info', className="md-brand-title"),
                 car_badge],
                href=dash_app.get_relative_path("/"),
                className="md-brand-link"
            ),
            width="auto"
        ),
        dbc.Col(
            html.Div([dbc_version, settings_btn],
                     className="d-flex align-items-center justify-content-end gap-2")
        )
    ], className='align-items-center justify-content-between md-topbar'), el


@dash_app.callback(Output('page-content', 'children'),
                   [Input('url', 'pathname'),
                    Input('url', 'search')])
def display_page(pathname, search):
    prefix = dash_app.config.requests_pathname_prefix or "/"
    pathname = pathname[len(prefix) - 1:]
    query_params = parse_qs(urlparse(search).query)
    no_header = query_params.get("header", None) == ["false"]
    if pathname == "/config_connect":
        page = get_oauth_config_layout(query_params["url"][0])
    elif not APP.is_good or pathname == "/config_login":
        page = config_layout("login")
    elif pathname == "/config":
        page = config_layout()
    elif pathname == "/log":
        page = log_layout()
    elif pathname == "/config_otp":
        page = config_layout("otp")
    elif pathname == "/control":
        page = get_control_tabs(APP)
    else:
        page = serve_layout()
    if no_header:
        return page
    return add_header(page)


def create_callback():  # noqa: MC0001
    global CALLBACK_CREATED
    if not CALLBACK_CREATED:
        @dash_app.callback(Output(EMPTY_DIV, "children"),
                           [Input("battery-table", "data_timestamp")],
                           [State("battery-table", "data"),
                            State("battery-table", "data_previous")])
        def capture_diffs_in_battery_table(timestamp, data, data_previous):
            if timestamp is None:
                raise PreventUpdate
            diff_data = diff_dashtable(data, data_previous, "start_at")
            for changed_line in diff_data:
                if changed_line['column_name'] == 'price':
                    conn = Database.get_db()
                    charge = Charge(datetime.utcfromtimestamp(changed_line['start_at'] / 1000))
                    charge.price = changed_line['current_value']
                    if APP.myp.vehicles_list:
                        charge.vin = get_default_car().vin
                    if not Database.set_chargings_price(conn, charge):
                        logger.error("Can't find line to update in the database")
                    else:
                        logger.debug("update price %s of %s", changed_line['current_value'], changed_line['start_at'])
                    conn.close()
            return ""  # don't need to update dashboard

        @dash_app.callback([Output("tab_battery_popup_graph", "children"), Output("tab_battery_popup", "is_open")],
                           [Input("battery-table", "active_cell"),
                            Input("tab_battery_popup-close", "n_clicks")],
                           [State('battery-table', 'data'),
                            State("tab_battery_popup", "is_open")])
        def get_battery_curve(active_cell, close, data, is_open):  # pylint: disable=unused-argument
            if is_open is None:
                is_open = False
            if active_cell is not None and active_cell["column_id"] in ["start_level", "end_level"] and not is_open:
                row = data[active_cell["row"]]
                if APP.myp.vehicles_list:
                    return figures.get_battery_curve_fig(row, APP.myp.vehicles_list[0]), True
            return "", False

        @dash_app.callback([Output("tab_trips_popup_graph", "children"), Output("tab_trips_popup", "is_open"), ],
                           [Input("trips-table", "active_cell"),
                            Input("tab_trips_popup-close", "n_clicks")],
                           State("tab_trips_popup", "is_open"))
        def get_altitude_graph(active_cell, close, is_open):  # pylint: disable=unused-argument
            if is_open is None:
                is_open = False
            if active_cell is not None and active_cell["column_id"] in ["altitude_diff"] and not is_open:
                return figures.get_altitude_fig(trips[active_cell["row_id"] - 1]), True
            return "", False

        @dash_app.callback(Output("loading-output-trips", "children"), Input("export-trips-table", "n_clicks"))
        def export_trips_loading_animation(n_clicks):  # pylint: disable=unused-argument
            time.sleep(3)

        @dash_app.callback(Output("loading-output-battery", "children"), Input("export-battery-table", "n_clicks"))
        def export_batt_loading_animation(n_clicks):  # pylint: disable=unused-argument
            time.sleep(3)
        # Emulate click on original Export datatables button, since original button is hard to modify
        dash_app.clientside_callback(
            """
            function(n_clicks) {
                if (n_clicks > 0)
                    document.querySelector("#trips-table button.export").click()
                return ""
            }
            """,
            Output("trips-table", "data-dummy"),
            [Input("export-trips-table", "n_clicks")]
        )
        dash_app.clientside_callback(
            """
            function(n_clicks) {
                if (n_clicks > 0)
                    document.querySelector("#battery-table button.export").click()
                return ""
            }
            """,
            Output("battery-table", "data-dummy"),
            [Input("export-battery-table", "n_clicks")]
        )

        @dash_app.callback(Output("import-trips-modal", "is_open"),
                           [Input("open-import-trips-modal", "n_clicks"),
                            Input("import-trips-modal-close", "n_clicks")],
                           [State("import-trips-modal", "is_open")],
                           prevent_initial_call=True)
        def toggle_import_modal(open_clicks, close_clicks, is_open):  # pylint: disable=unused-argument
            ctx = callback_context
            if not ctx.triggered:
                raise PreventUpdate
            trigger_id = ctx.triggered[0]["prop_id"].split(".")[0]
            if trigger_id == "open-import-trips-modal":
                return True
            return False

        @dash_app.callback(Output("import-trips-status", "children"),
                           [Input("upload-peugeot-csv", "contents")],
                           [State("upload-peugeot-csv", "filename")],
                           prevent_initial_call=True)
        def handle_peugeot_csv_upload(contents, filename):
            if not contents:
                raise PreventUpdate
            if not APP.is_good or not APP.myp.vehicles_list:
                return dbc.Alert("No vehicle configured yet.", color="danger")
            try:
                _, content_string = contents.split(",", 1)
                raw_bytes = base64.b64decode(content_string)
                try:
                    csv_text = raw_bytes.decode("utf-8-sig")
                except UnicodeDecodeError:
                    csv_text = raw_bytes.decode("latin-1")

                report = import_peugeot_csv(csv_text, get_default_car())
                if report["imported"] > 0 or report["reconciled"] > 0:
                    update_trips()

                stat_cards = dbc.Row([
                    dbc.Col(html.Div([
                        html.Div(str(report["imported"]), className="md-import-stat-num text-primary"),
                        html.Div("Imported", className="md-import-stat-label")
                    ], className="md-import-stat"), xs=6, md=3, className="mb-2"),
                    dbc.Col(html.Div([
                        html.Div(str(report["reconciled"]), className="md-import-stat-num text-success"),
                        html.Div("Reconciled", className="md-import-stat-label")
                    ], className="md-import-stat"), xs=6, md=3, className="mb-2"),
                    dbc.Col(html.Div([
                        html.Div(str(report["skipped"]), className="md-import-stat-num text-secondary"),
                        html.Div("Already present", className="md-import-stat-label")
                    ], className="md-import-stat"), xs=6, md=3, className="mb-2"),
                    dbc.Col(html.Div([
                        html.Div(str(report["ignored"]), className="md-import-stat-num text-muted"),
                        html.Div("Ignored (0 km)", className="md-import-stat-label")
                    ], className="md-import-stat"), xs=6, md=3, className="mb-2"),
                ], className="mt-3")

                children = [
                    dbc.Alert(
                        f"Processed {filename or 'CSV'} ({report['total_rows']} rows).",
                        color="success" if not report["errors"] else "warning",
                        className="mt-3 mb-2"
                    ),
                    stat_cards,
                ]

                if report["imported_samples"]:
                    sample_items = [
                        html.Li(
                            f"{s['date']} — {s['distance']:.0f} km (odometer {s['mileage']:.0f} km, "
                            f"{s['fuel_km']:.1f} L/100km)"
                            + (f" — {s['route']}" if s["route"] else ""),
                            className="small text-muted"
                        )
                        for s in report["imported_samples"]
                    ]
                    children.append(html.Div([
                        html.Div("Sample imported trips:", className="fw-medium small mt-3 mb-1"),
                        html.Ul(sample_items, className="mb-2")
                    ]))

                if report["errors"]:
                    children.append(dbc.Alert(
                        [html.Div("Some rows could not be parsed:", className="fw-medium"),
                         html.Ul([html.Li(err, className="small") for err in report["errors"]], className="mb-0")],
                        color="warning", className="mt-2"
                    ))

                if report["imported"] > 0 or report["reconciled"] > 0:
                    children.append(html.Div(
                        dbc.Button(
                            [html.I(className="bi bi-arrow-clockwise me-2"), "Reload dashboard"],
                            color="primary",
                            external_link=True,
                            href=dash_app.get_relative_path("/"),
                            className="mt-3"
                        ),
                        className="text-end"
                    ))
                return html.Div(children)
            except Exception as exc:  # pylint: disable=broad-except
                logger.exception("Failed to import Peugeot CSV:")
                return dbc.Alert(f"Import failed: {exc}", color="danger", className="mt-3")

        CALLBACK_CREATED = True


no_concurrent_update_trip = Lock()
DATA_READY = False


def update_trips():
    global trips, chargings, cached_layout, min_date, max_date, min_millis, max_millis, step, marks, DATA_READY
    # we allow on thread waiting for no_concurrent_update_trip lock
    with utils.nonblocking(no_concurrent_update_trip) as locked:
        if not locked:
            logger.debug("update_trips already in progress")
            return
        try:
            logger.info("update_trips")
            conn = Database.get_db()
            Database.add_altitude_to_db(conn)
            min_date = None
            max_date = None
            if APP.is_good and APP.myp.vehicles_list:
                car = get_default_car()  # todo handle multiple car
                try:
                    trips_by_vin = Trips.get_trips(Cars([car]))
                    trips = trips_by_vin[car.vin]
                    if len(trips) > 0:
                        min_date = trips[0].start_at
                        max_date = trips[-1].start_at
                        figures.get_figures(trips[0].car)
                except (KeyError, IndexError):
                    logger.info("No trips yet")
                chargings = Charging.get_chargings()
                if len(chargings) == 0:
                    logger.info("No chargings yet")
                    if min_date is None:
                        return
                else:
                    if min_date:
                        min_date = min(min_date, chargings[0]["start_at"])
                        max_date = max(max_date, chargings[-1]["start_at"])
                    else:
                        min_date = chargings[0]["start_at"]
                        max_date = chargings[-1]["start_at"]
                # update for slider
                try:
                    logger.debug("min_date:%s - max_date:%s", min_date, max_date)
                    min_millis = unix_time_millis(min_date)
                    max_millis = unix_time_millis(max_date)
                    step = (max_millis - min_millis) / 100
                    marks = get_marks_from_start_end(min_date, max_date)
                    cached_layout = None  # force regenerate layout
                    figures.get_figures(car)
                except (ValueError, IndexError):
                    logger.error("update_trips (slider): %s", exc_info=True)
                except AttributeError:
                    logger.debug("position table is probably empty :", exc_info=True)
        finally:
            DATA_READY = True
        logger.debug("trips updated !")
        return


def serve_layout():
    global cached_layout
    if cached_layout is None:
        while not DATA_READY:
            logger.debug("wait for trips data...")
            time.sleep(3)
        logger.debug("Create new layout")
        fig_filter = FigureFilter()
        try:
            range_slider = dcc.RangeSlider(
                id='date-slider',
                min=min_millis,
                max=max_millis,
                step=step,
                marks=marks,
                value=[min_millis, max_millis],
                allow_direct_input=False,
            )
            figures.CURRENCY = APP.config.General.currency
            figures.EXPORT_FORMAT = APP.config.General.export_format
            car = get_default_car()
            summary_tab = [
                dbc.Container(dbc.Row(id="summary-cards",
                                      children=create_card(figures.get_summary_cards(car))),
                              fluid=True, className="px-0")
            ]
            if car.has_battery():
                summary_tab.extend([
                    html.Div(
                        fig_filter.add_graph(dcc.Graph(id="consumption_fig"), "start_at", ["consumption_km"],
                                             figures.consumption_fig),
                        className="md-surface-card"
                    ),
                    html.Div(
                        fig_filter.add_graph(dcc.Graph(id="consumption_fig_by_speed"), "speed_average",
                                             ["consumption_km"] * 2, figures.consumption_fig_by_speed),
                        className="md-surface-card"
                    ),
                    html.Div(
                        fig_filter.add_graph(dcc.Graph(id="consumption_graph_by_temp"), "consumption_by_temp",
                                             ["consumption_km"] * 2, figures.consumption_fig_by_temp),
                        className="md-surface-card"
                    )
                ])
            if car.has_fuel():
                summary_tab.extend([
                    html.Div(
                        fig_filter.add_graph(dcc.Graph(id="fuel_consumption_fig"), "start_at", ["consumption_fuel_km"],
                                             figures.fuel_consumption_fig),
                        className="md-surface-card"
                    ),
                    html.Div(
                        fig_filter.add_graph(dcc.Graph(id="fuel_consumption_fig_by_speed"), "speed_average",
                                             ["consumption_fuel_km"] * 2, figures.fuel_consumption_fig_by_speed),
                        className="md-surface-card"
                    )
                ])
            maps = html.Div(
                fig_filter.add_map(dcc.Graph(id="trips_map", style={"height": '82vh'}), "lat",
                                   ["long", "start_at_str"], figures.trips_map),
                className="md-map-card"
            )
            fig_filter.add_table("trips", figures.table_fig)
            fig_filter.add_table("chargings", figures.battery_table)
            fig_filter.src = {"trips": trips.get_trips_as_dict(), "chargings": chargings}
            fig_filter.set_clientside_callback(dash_app, {"minimumLength": APP.config.General.minimum_trip_length})
            create_callback()
        except (IndexError, TypeError, NameError, AssertionError, NameError, AttributeError):
            summary_tab = figures.ERROR_DIV
            maps = figures.ERROR_DIV
            logger.warning("Failed to generate figure, there is probably not enough data yet", exc_info_debug=True)
            range_slider = html.Div()
            figures.battery_table = figures.ERROR_DIV

        data_div = html.Div([
            *fig_filter.get_store(),
            html.Div([
                html.Div([
                    html.Div("Date range", className="md-slider-label"),
                    range_slider
                ], className="md-slider-card"),
                dbc.Tabs([
                    dbc.Tab(label="Summary", tab_id="summary", children=summary_tab),
                    dbc.Tab(label="Trips", tab_id="trips", id="tab_trips",
                            children=[html.Div([
                                dbc.Row(
                                    dbc.Col([
                                        dcc.Loading(
                                            id="loading-div-trips",
                                            children=[html.Div([html.Div(id="loading-output-trips")])],
                                            type="circle",
                                            parent_className="export-load-anim"
                                        ),
                                        dbc.Button([html.I(className="bi bi-upload me-2"), "Import Peugeot CSV"],
                                                   id="open-import-trips-modal",
                                                   n_clicks=0,
                                                   size="sm",
                                                   color="light",
                                                   className="mb-3 md-tonal-btn"
                                                   ),
                                        dbc.Button([html.I(className="bi bi-download me-2"), "Export trips data"],
                                                   id="export-trips-table",
                                                   n_clicks=0,
                                                   size="sm",
                                                   color="light",
                                                   className="mb-3 md-tonal-btn"
                                                   )],
                                        className="d-flex align-items-center justify-content-end gap-2"
                                    )
                                ),
                                html.Div(id="tab_trips_fig", children=figures.table_fig),
                            ], className="md-surface-card"),
                                dbc.Modal(
                                [
                                    dbc.ModalHeader("Import missing trips from MyPeugeot CSV"),
                                    dbc.ModalBody([
                                        html.P(
                                            "Upload your MyPeugeot trip export (.csv). Missing trips will be added "
                                            "and existing trips will have their fuel consumption reconciled without "
                                            "creating duplicates.",
                                            className="text-muted small mb-3"
                                        ),
                                        dcc.Upload(
                                            id="upload-peugeot-csv",
                                            accept=".csv",
                                            multiple=False,
                                            children=html.Div([
                                                html.I(className="bi bi-cloud-arrow-up fs-2 text-primary d-block mb-2"),
                                                html.Span("Drag and drop your Peugeot CSV file here, or "),
                                                html.A("browse", className="fw-medium text-primary")
                                            ], className="md-upload-zone")
                                        ),
                                        dcc.Loading(
                                            id="loading-import-trips",
                                            type="circle",
                                            children=html.Div(id="import-trips-status")
                                        ),
                                    ]),
                                    dbc.ModalFooter(
                                        dbc.Button("Close",
                                                   id="import-trips-modal-close",
                                                   className="ms-auto md-tonal-btn")
                                    ),
                                ],
                                id="import-trips-modal",
                                size="lg",
                            ),
                                dbc.Modal(
                                [
                                    dbc.ModalHeader("Altitude"),
                                    dbc.ModalBody(html.Div(
                                                  id="tab_trips_popup_graph")),
                                    dbc.ModalFooter(
                                        dbc.Button("Close",
                                                   id="tab_trips_popup-close",
                                                   className="ms-auto md-tonal-btn")
                                    ),
                                ],
                                id="tab_trips_popup",
                                size="xl",
                            )
                            ]),
                    dbc.Tab(label="Charge", tab_id="charge", id="tab_charge",
                            children=[html.Div([
                                dbc.Row(
                                    dbc.Col([
                                        dcc.Loading(
                                            id="loading-div-battery",
                                            children=[html.Div([html.Div(id="loading-output-battery")])],
                                            type="circle",
                                            parent_className="export-load-anim"
                                        ),
                                        dbc.Button([html.I(className="bi bi-download me-2"), "Export charging data"],
                                                   id="export-battery-table",
                                                   n_clicks=0,
                                                   size="sm",
                                                   color="light",
                                                   className="mb-3 md-tonal-btn"
                                                   )],
                                        className="d-flex align-items-center justify-content-end gap-2"
                                    )
                                ),
                                figures.battery_table,
                            ], className="md-surface-card"),
                                dbc.Modal(
                                [
                                    dbc.ModalHeader(
                                        "Charging speed"),
                                    dbc.ModalBody(html.Div(
                                                  id="tab_battery_popup_graph")),
                                    dbc.ModalFooter(
                                        dbc.Button("Close",
                                                   id="tab_battery_popup-close",
                                                   className="ms-auto md-tonal-btn")
                                    ),
                                ],
                                id="tab_battery_popup",
                                size="xl",
                            )
                            ]),
                    dbc.Tab(label="Map", tab_id="map", children=[maps]),
                    dbc.Tab(label="Control", tab_id="control", children=html.Iframe(
                        src=dash_app.config.requests_pathname_prefix + "control?header=false",
                        style={"position": "relative",
                               "height": "78vh",
                               "width": "100%",
                               "border": "none"}))
                ],
                    id="tabs",
                    active_tab="summary",
                    persistence=True),
                html.Div(id=EMPTY_DIV)
            ])])
        cached_layout = data_div
    return cached_layout


try:
    if APP.is_good:
        Charging.set_default_price(APP.myp.vehicles_list)
        figures.CURRENCY = APP.config.General.currency
        figures.EXPORT_FORMAT = APP.config.General.export_format
        update_trips()
        serve_layout()
    Database.set_db_callback(update_trips)
except (IndexError, TypeError, AttributeError):
    logger.error("Failed to get trips, there is probably not enough data yet:", exc_info=True)

dash_app.layout = dbc.Container(fluid=True, children=[dcc.Location(id='url', refresh=False),
                                                      html.Div(id='page-content')],
                                className="md-app-container")
