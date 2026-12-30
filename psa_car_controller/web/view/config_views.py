import logging
from urllib import parse

from dash import callback_context, html, dcc
from dash.exceptions import PreventUpdate

from psa_car_controller.psa.otp.otp import new_otp_session
from psa_car_controller.psa.setup.headless_oauth import HeadlessOAuthError, get_oauth_code_headless
from psa_car_controller.psacc.application.car_controller import PSACarController
from psa_car_controller.psa.setup.app_decoder import InitialSetup
from psa_car_controller.common.mylogger import LOG_FILE
from psa_car_controller.web.app import dash_app
import dash_bootstrap_components as dbc
from dash.dependencies import Output, Input, State

logger = logging.getLogger(__name__)

app = PSACarController()
INITIAL_SETUP: InitialSetup = None

setup_config_layout = dbc.Row(dbc.Col(md=8, lg=5, className="mx-auto", children=[
    html.Div(className="md-form-card", children=[
        html.H3('PSA Account Configuration', className="mb-4 fw-medium"),
        dbc.Form([
            html.Div(className="mb-3", children=[
                dbc.Label("Car Brand", html_for="psa-app"),
                dcc.Dropdown(
                    id="psa-app",
                    options=[
                        {"label": "Peugeot", "value": "com.psa.mym.mypeugeot"},
                        {"label": "Opel", "value": "com.psa.mym.myopel"},
                        {"label": "Citroën", "value": "com.psa.mym.mycitroen"},
                        {"label": "DS", "value": "com.psa.mym.myds"},
                        {"label": "Vauxhall", "value": "com.psa.mym.myvauxhall"}
                    ],
                )]),
            html.Div(className="mb-3", children=[
                dbc.Label("Email", html_for="psa-email"),
                dbc.Input(type="email", id="psa-email", placeholder="Enter email"),
                dbc.FormText(
                    "PSA account email",
                    color="secondary",
                )]),
            html.Div(className="mb-3", children=[
                dbc.Label("Password", html_for="psa-password"),
                dbc.Input(
                    type="password",
                    id="psa-password",
                    placeholder="Enter password",
                ),
                dbc.FormText(
                    "PSA account password",
                    color="secondary",
                )]),
            html.Div(className="mb-4", children=[
                dbc.Label("Country code", html_for="countrycode"),
                dbc.Input(
                    type="text",
                    id="psa-countrycode",
                    placeholder="Enter your country code",
                ),
                dbc.FormText(
                    "Example: FR for FRANCE or GB for Great Britain...",
                    color="secondary",
                )]),
            dbc.Button("Submit", color="primary", id="submit-form", className="w-100"),
            html.Div(dbc.FormText(
                "After submit be patient, it can take some time...",
                color="secondary"), className="mt-2 text-center"),
            dcc.Loading(
                id="loading-2",
                children=[html.Div([html.Div(id="form_result", className="mt-3")])],
                type="circle",
            ),
        ])
    ])]))

config_otp_layout = dbc.Row(dbc.Col(md=8, lg=5, className="mx-auto", children=[
    html.Div(className="md-form-card", children=[
        html.H3('OTP Configuration', className="mb-4 fw-medium"),
        dbc.Form([
            html.Div(className="mb-4", children=[
                dbc.Label("Click to receive a code by SMS", html_for="ask-sms", className="d-block"),
                dbc.Button("Send SMS", color="primary", id="ask-sms", className="md-tonal-btn"),
                html.Div(id="sms-demand-result", className="mt-2"),
            ]),
            html.Div(className="mb-3", children=[
                dbc.Label("SMS code", html_for="psa-code"),
                dbc.Input(type="text", id="psa-code", placeholder="Enter code received by SMS"),
            ]),
            html.Div(className="mb-4", children=[
                dbc.Label("PIN code", html_for="psa-pin"),
                dbc.Input(
                    type="password",
                    id="psa-pin",
                    placeholder="Enter PIN code",
                ),
                dbc.FormText(
                    "4-digit password",
                    color="secondary",
                ),
            ]),
            dbc.Button("Submit", color="primary", id="finish-otp", className="w-100"),
            html.Div(id="opt-result", className="mt-3"),
            dcc.Location(id="otp-redirect-url", refresh=True),
            dcc.Interval(id="otp-redirect-interval", interval=5000, n_intervals=0, disabled=True),
        ])
    ])]))


def log_layout():
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            log_text = f.read()
    except Exception as e:
        log_text = f"Can't read log file: {e}"
    return html.Div(className="md-surface-card", children=[
        html.H4("Application Logs", className="mb-3 fw-medium"),
        html.Div(log_text, className="md-log-box"),
        html.Div(id="empty-div")
    ])


def config_layout(activeTabs="log"):
    return dbc.Tabs(active_tab=activeTabs, children=[
        dbc.Tab([log_layout()], label="Log", tab_id="log"),
        dbc.Tab([setup_config_layout], label="User config", tab_id="login"),
        dbc.Tab([config_otp_layout], label="OTP config", tab_id="otp")])


@dash_app.callback(
    Output("form_result", "children"),
    Input("submit-form", "n_clicks"),
    State("psa-app", "value"),
    State("psa-email", "value"),
    State("psa-password", "value"),
    State("psa-countrycode", "value"))
def connectPSA(n_clicks, app_name, email, password, countrycode):  # pylint: disable=unused-argument
    ctx = callback_context
    if ctx.triggered:
        logger.info("Initial setup...")
        try:
            global INITIAL_SETUP
            INITIAL_SETUP = InitialSetup(app_name, email, password, countrycode)
            auth_url = INITIAL_SETUP.psacc.manager.generate_redirect_url()
            scheme = INITIAL_SETUP.psacc.manager.redirect_uri.split("://")[0]
        except Exception as e:
            logger.exception(e)
            return dbc.Alert(str(e), color="danger")

        # Attempt automatic headless OAuth
        try:
            code = get_oauth_code_headless(auth_url, email, password, scheme)
            INITIAL_SETUP.connect(code)
            return dbc.Alert(["Login successful! ",
                              html.A("Go to OTP config",
                                     href=dash_app.config.requests_pathname_prefix + "config_otp")], color="success")
        except HeadlessOAuthError as e:
            redirect_uri = parse.quote(auth_url)
            return dbc.Alert(
                [
                    html.P("Automatic login failed. Please complete manually: "),
                    html.A(
                        "Go to login",
                        href=f"{dash_app.config.requests_pathname_prefix}config_connect?url={redirect_uri}"),
                    html.Hr(),
                    html.P("Debug information (please include in GitHub issue):"),
                    dbc.Label("Last URL:"),
                    dbc.Input(
                        value=e.url,
                        readonly=True,
                        style={
                            "margin-bottom": "10px"}),
                    dbc.Label("Console Logs:"),
                    dbc.Textarea(
                        value="\n".join(
                            e.logs),
                        style={
                            "height": "100px",
                            "font-family": "monospace",
                            "font-size": "12px",
                            "margin-bottom": "10px"},
                        readonly=True,
                    ),
                    dbc.Label("HTML Content:"),
                    dbc.Textarea(
                        value=e.html,
                        style={
                            "height": "200px",
                            "font-family": "monospace",
                            "font-size": "12px"},
                        readonly=True,
                    ),
                ],
                color="warning")
        except Exception as e:  # pylint: disable=broad-except
            logger.warning("Headless OAuth failed (%s), falling back to manual flow", e)

        # Manual fallback
        redirect_uri = parse.quote(auth_url)
        return dbc.Alert(
            ["Automatic login failed. Please complete manually: ",
             html.A("Go to login",
                    href=f"{dash_app.config.requests_pathname_prefix}config_connect?url={redirect_uri}")],
            color="warning"
        )
    return ""


@dash_app.callback(
    Output("sms-demand-result", "children"),
    Input("ask-sms", "n_clicks"))
def askCode(n_clicks):  # pylint: disable=unused-argument
    ctx = callback_context
    if ctx.triggered:
        try:
            app.myp.remote_client.get_sms_otp_code()
            return dbc.Alert("SMS sent", color="success")
        except Exception as e:
            res = str(e)
            return dbc.Alert(res, color="danger")
    raise PreventUpdate()


@dash_app.callback(
    [Output("opt-result", "children"),
     Output("otp-redirect-interval", "disabled")],
    Input("finish-otp", "n_clicks"),
    State("psa-pin", "value"),
    State("psa-code", "value"))
def finishOtp(n_clicks, code_pin, sms_code):  # pylint: disable=unused-argument
    ctx = callback_context
    if ctx.triggered:
        try:
            otp_session = new_otp_session(sms_code, code_pin, app.myp.remote_client.otp)
            app.myp.remote_client.otp = otp_session
            app.myp.save_config()
            app.start_remote_control()
            home = dash_app.get_relative_path("/")
            alert = dbc.Alert(
                ["OTP config finished! Redirecting to home in 5 seconds… ",
                 html.A("Go to home now", href=home)], color="success")
            return alert, False  # enable the interval -> auto-redirect
        except Exception as e:
            res = str(e)
            logger.exception("finishOtp:")
            return dbc.Alert(res, color="danger"), True  # keep interval disabled on error
    raise PreventUpdate()


@dash_app.callback(
    Output("otp-redirect-url", "href"),
    Input("otp-redirect-interval", "n_intervals"))
def otp_redirect_home(n_intervals):
    if n_intervals and n_intervals > 0:
        return dash_app.get_relative_path("/")
    raise PreventUpdate()
