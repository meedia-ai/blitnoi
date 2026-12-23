# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
import builtins
import socket
from collections.abc import Callable
from typing import Any, TypeAlias

__version__: str
DEBUG_BUILD: bool

class StopScript(BaseException): ...

class Delta:
    """An element or a block built by a native command, for `enqueue`."""

    def copy(self) -> Delta: ...
    def __reduce__(self) -> tuple[Any, tuple[bytes]]: ...

class RunHandle:
    """Sends deltas for the run a script started, from any thread."""

    def enqueue(
        self,
        delta: Delta,
        delta_path: list[int],
        fragment_id: str = "",
        agent_props: str | None = None,
    ) -> bool: ...

_Size: TypeAlias = int | str

def run(
    script_path: str,
    frontend_dir: str,
    address: str,
    *,
    fallback_address: str | None = None,
    max_upload_size_mb: int = 200,
    xsrf_protection: bool = True,
    disconnected_session_ttl: float = 120.0,
    run_on_save: bool = False,
    http_options: dict[str, Any] | None = None,
    ssl_cert_file: str | None = None,
    ssl_key_file: str | None = None,
    max_concurrent_runs: int = 0,
    overload_max_wait: float = 0.0,
    overload_max_sessions: int = 0,
    page_style: str | None = None,
    page_files: list[tuple[str, bytes]] | None = None,
    page_title: str | None = None,
    page_langs: tuple[list[str], str, str, bool] | None = None,
    durable_sessions: tuple[bool, float, bool] | None = None,
    exit_when_idle: float = 0.0,
    listener: socket.socket | None = None,
    ready_file: tuple[str, str] | None = None,
) -> None: ...
def script_runs_ended(timeout: float) -> bool: ...

class BackgroundServer:
    """A server running on a thread of its own, on a port of the loopback
    interface: the one `st.App` hands requests to."""

    @property
    def port(self) -> int: ...
    def stop(self) -> None: ...

def start(
    script_path: str,
    frontend_dir: str,
    *,
    port: int = 8501,
    max_upload_size_mb: int = 200,
    xsrf_protection: bool = True,
    disconnected_session_ttl: float = 120.0,
    run_on_save: bool = False,
    http_options: dict[str, Any] | None = None,
    max_concurrent_runs: int = 0,
    overload_max_wait: float = 0.0,
    overload_max_sessions: int = 0,
    page_style: str | None = None,
    page_files: list[tuple[str, bytes]] | None = None,
    page_title: str | None = None,
    page_langs: tuple[list[str], str, str, bool] | None = None,
    durable_sessions: tuple[bool, float, bool] | None = None,
) -> BackgroundServer: ...
def notify_source_changed(page_script_hashes: list[str] | None = None) -> None: ...
def attach_run(handle: RunHandle | None = None) -> None: ...
def has_session() -> bool: ...
def page_of_session() -> list[bytes] | None: ...
def page_with_widgets_of_session() -> tuple[list[bytes], bytes] | None: ...
def keep_pages(enabled: bool) -> None: ...
def set_builtin_texts(texts: str) -> None: ...
def script_compile_error(exception: Delta) -> None: ...
def auth_redirect(url: str) -> None: ...
def clear_user_info() -> None: ...
def request_session_eviction(session_id: str) -> bool: ...
def set_client_config(config: str) -> None: ...
def set_custom_theme(theme: str | None = None) -> None: ...
def page_config_changed(
    *,
    title: str,
    favicon: str,
    layout: int,
    initial_sidebar_state: int,
    sidebar_width: int | None,
    menu_items: tuple[str, bool, str, bool, str, bool] | None,
    run_every: float | None = None,
) -> None: ...
def enqueue(
    delta: Delta,
    delta_path: list[int],
    fragment_id: str = "",
    page_script_hash: str | None = None,
    agent_props: str | None = None,
) -> None: ...
def auto_rerun(interval: float, fragment_id: str) -> None: ...
def stop_auto_rerun(fragment_ids: list[str]) -> None: ...
def dialog(
    *,
    title: str,
    dismissible: bool,
    width: int,
    icon: str,
    is_open: bool | None,
    id: str,
    dialog_id: str,
    position: int = ...,
    pixel_width: int | None = None,
) -> Delta: ...
def delta_from_bytes(data: bytes) -> Delta: ...
def transient(elements: list[Delta]) -> Delta: ...
def transparent_block() -> Delta: ...

class TestSession:
    """A session of an app script that no browser sees, whose runs AppTest
    drives."""

    session_id: str

    def __init__(self, script_path: str, user_info: str) -> None: ...
    def run(
        self,
        widget_states: bytes | None,
        query_string: str,
        page_script_hash: str,
        timeout: float,
        locale: str | None = None,
        fragment_id: str | None = None,
    ) -> tuple[list[bytes], bool]: ...
    def close(self) -> None: ...

def add_uploaded_file(
    session_id: str, file_id: str, name: str, mimetype: str, data: bytes
) -> None: ...

# Browser storage (docs/specs/speci_issue_5105.md).
def client_storage_configure(prefix: str, preload: bool) -> None: ...
def client_storage_mark_used() -> None: ...
def client_storage_send(session_id: str, batch: str, operations: int) -> None: ...
def client_storage_take_reports(session_id: str) -> list[str]: ...
def client_storage_grant(session_id: str, set_cookie: str) -> str: ...
def client_storage_report(session_id: str, report: str) -> None: ...

# Signing in with managed passwords and a directory
# (docs/specs/speci_issue_8518.md). An entry is its name, its attributes by
# st.user key, and the names of its groups; the directory answers
# "accepted" with the entry, "refused" or "unavailable" with why, and the
# steps taken, as (ok, text).
def auth_set_max_hashes(max: int) -> None: ...
def auth_hash_waiting() -> int: ...
def auth_hash_password(
    password: str, memory_kib: int, time: int, wait: float
) -> str: ...
def auth_verify_password(
    password: str, stored: str, memory_kib: int, time: int, wait: float
) -> tuple[bool, bool]: ...
def ldap_authenticate(
    config: dict[str, Any], username: str, password: str
) -> tuple[
    str,
    tuple[str, dict[str, str], list[str]] | None,
    str,
    list[tuple[bool, str]],
]: ...
def ldap_lookup(
    config: dict[str, Any], username: str
) -> tuple[
    str,
    tuple[str, dict[str, str], list[str]] | None,
    str,
    list[tuple[bool, str]],
]: ...
def ldap_probe(config: dict[str, Any]) -> tuple[str, list[tuple[bool, str]]]: ...
def auth_viewer_sessions() -> list[tuple[str, str]]: ...
def auth_set_viewer(session_id: str, user_info: str) -> bool: ...
def auth_close_session(session_id: str, url: str) -> bool: ...
def auth_forget_identities() -> None: ...
def gateway_configure(
    public_keys: str | None,
    *,
    issuer: str = "",
    audience: str = "",
    header: str = "X-Blitnoi-Assertion",
    required: bool = True,
    control_token: str | None = None,
    login_url: str | None = None,
) -> None: ...
def gateway_verify(token: str, path: str = "/") -> tuple[str, str | None]: ...
def gateway_refuse_missing(path: str) -> None: ...
def write_ready_file(path: str, contents: str) -> None: ...
def session_of_caller() -> str | None: ...
def current_run_handle() -> RunHandle | None: ...
def yield_point() -> None: ...
def callbacks_running(running: bool) -> None: ...
def set_async_interrupt(callback: Callable[[], None] | None) -> None: ...
def request_rerun(
    fragment_ids: list[str] = ...,
    fragment_scoped: bool = False,
    page_script_hash: str | None = None,
    replay_triggers: bool = False,
) -> None: ...
def dataset_name(data: bytes) -> str: ...
def element_id_hash(
    element_type: str, user_key: str | None, identity: list[tuple[str, str | bytes]]
) -> str: ...
def is_emoji(text: str) -> bool: ...
def is_material_icon(name: str) -> bool: ...
def leading_emoji(text: str) -> str: ...

# Elements.
def heading(
    tag: str,
    body: str,
    *,
    anchor: str,
    hide_anchor: bool,
    help: str,
    divider: str,
    icon: str,
    wrap: bool,
    width: _Size,
    text_alignment: str,
) -> Delta: ...
def markdown(
    body: str,
    *,
    caption: bool,
    allow_html: bool,
    help: str,
    hide_anchors: bool,
    wrap: bool,
    width: _Size | None,
    text_alignment: str,
    unterminated_parsing: bool = False,
) -> Delta: ...
def text(
    body: str, *, help: str, wrap: bool, width: _Size, text_alignment: str
) -> Delta: ...
def code(
    code_text: str,
    language: str,
    *,
    show_line_numbers: bool,
    wrap_lines: bool,
    height: _Size,
    width: _Size,
) -> Delta: ...
def exception(
    type_name: str,
    message: str,
    stack_trace: list[str],
    *,
    message_is_markdown: bool,
    is_warning: bool,
    is_streamlit_exception: bool,
    width: _Size,
) -> Delta: ...
def alert(body: str, *, format: int, icon: str, title: str, width: _Size) -> Delta: ...
def json(
    body: str, *, expanded: bool, max_expand_depth: int | None, width: _Size
) -> Delta: ...
def metric(
    label: str,
    body: str,
    *,
    delta: str,
    direction: int,
    color: int,
    help: str,
    label_visibility: int,
    show_border: bool,
    chart_data: list[float],
    chart_type: int,
    format: str,
    delta_description: str,
    icon: str,
    width: _Size,
    height: _Size,
) -> Delta: ...
def dataframe(
    data: bytes,
    *,
    styler_uuid: str | None,
    styler_caption: str,
    styler_styles: str,
    styler_display_values: bytes | None,
    columns: str,
    column_order: list[str],
    row_height: int | None,
    placeholder: str | None,
    width: _Size,
    height: _Size | None,
    id: str = "",
    editing_mode: int = 0,
    disabled: bool = False,
    form_id: str = "",
    selection_mode: list[int] = ...,
    selection_state: str | None = None,
    selection_default: str | None = None,
    button_click_widgets: dict[str, str] = ...,
    set_value: bool = False,
    lazy_source_id: str | None = None,
    lazy_row_count: int | None = None,
    lazy_page_size: int = 0,
    lazy_sortable: bool = False,
    lazy_initial_chunk: bytes | None = None,
    alt: str | None = None,
    sparsify: str | None = None,
    ignore_rerun: bool = False,
) -> Delta: ...
def table(
    data: bytes,
    *,
    styler_uuid: str | None,
    styler_caption: str,
    styler_styles: str,
    styler_display_values: bytes | None,
    border_mode: int,
    hide_index: bool,
    hide_header: bool,
    width: _Size,
    height: _Size,
    alt: str | None = None,
) -> Delta: ...
def vega_lite_chart(
    spec: str,
    *,
    data: bytes | None,
    datasets: list[tuple[str, bytes]],
    use_container_width: bool,
    theme: str,
    id: str,
    selection_mode: list[str],
    form_id: str,
    width: _Size,
    height: _Size,
    alt: str | None = None,
) -> Delta: ...
def plotly_chart(
    spec: str,
    *,
    config: str,
    theme: str,
    id: str,
    selection_mode: list[int],
    form_id: str,
    width: _Size,
    height: _Size,
    alt: str | None = None,
) -> Delta: ...
def media_content_id(
    data: bytes, mimetype: str, download_name: str | None = None
) -> str: ...
def media_file_url(file_id: str, extension: str) -> str: ...

class CachedMedia:
    def __init__(
        self, data: bytes, mimetype: str, download_name: str | None = None
    ) -> None: ...
    def register(self, coordinates: str) -> str | None: ...

def retain_media_file(file_id: str) -> CachedMedia | None: ...
def add_media_file(
    file_id: str,
    data: bytes,
    mimetype: str,
    coordinates: str,
    download_name: str | None = None,
) -> str | None: ...
def add_media_reference(file_id: str, coordinates: str) -> bool: ...
def add_unreferenced_media_file(
    file_id: str, data: bytes, mimetype: str, download_name: str | None
) -> str: ...
def media_file_shown(file_id: str) -> bool: ...
def uploaded_files_of_session(
    file_ids: list[str],
) -> list[tuple[str, str, str, bytes]]: ...
def download_button(
    id: str,
    label: str,
    *,
    help: str,
    url: str,
    deferred_file_id: str | None,
    button_type: str,
    disabled: bool,
    icon: str,
    icon_position: int,
    ignore_rerun: bool,
    shortcut: str,
    wrap: bool | None,
    width: _Size,
    size: int,
) -> Delta: ...
def file_uploader(
    id: str,
    label: str,
    *,
    types: list[str],
    max_upload_size_mb: int,
    multiple_files: bool,
    accept_directory: bool,
    form_id: str,
    disabled: bool,
    label_visibility: int,
    help: str,
    width: _Size,
    ignore_rerun: bool = False,
) -> Delta: ...
def image_list(
    images: list[tuple[str, str, str | None]], *, link: str, width: _Size
) -> Delta: ...
def audio(
    url: str,
    *,
    start_time: int,
    end_time: int,
    loop_: bool,
    autoplay: bool,
    id: str,
    width: _Size,
    alt: str | None = None,
) -> Delta: ...
def video(
    url: str,
    *,
    video_type: int,
    start_time: int,
    end_time: int,
    subtitles: list[tuple[str, str]],
    loop_: bool,
    autoplay: bool,
    muted: bool,
    id: str,
    width: _Size,
    alt: str | None = None,
) -> Delta: ...
def progress(value: int, *, text: str, width: _Size) -> Delta: ...
def toast(body: str, *, icon: str, duration: int) -> Delta: ...
def empty() -> Delta: ...
def status_block(
    *,
    label: str,
    expanded: bool | None,
    icon: str,
    expandable_type: int,
    state: int,
    width: _Size,
) -> Delta: ...
def remove_uploaded_files(file_ids: list[str]) -> None: ...
def chat_message(
    *, name: str, avatar: str, avatar_type: int, width: _Size
) -> Delta: ...
def chat_input(
    id: str,
    placeholder: str,
    *,
    max_chars: int,
    disabled: bool,
    value: str,
    set_value: bool,
    accept_file: int,
    file_type: list[str],
    max_upload_size_mb: int,
    accept_audio: bool,
    audio_sample_rate: int | None,
    submit_mode: int,
    width: _Size,
    height: _Size,
    is_auto_positioned_at_bottom: bool = False,
) -> Delta: ...
def page_info_changed(query_string: str) -> None: ...
def logo(
    *,
    image: str,
    image_type: int,
    link: str,
    icon_image: str,
    icon_image_type: int,
    size: str,
    size_px: int = 0,
    icon_size: str = "",
    icon_size_px: int = 0,
) -> None: ...
def graphviz_chart(
    spec: str,
    *,
    engine: str,
    element_id: str,
    width: _Size,
    height: _Size,
    alt: str | None = None,
) -> Delta: ...
def deck_gl_json_chart(
    json: str,
    *,
    tooltip: str,
    id: str,
    mapbox_token: str,
    selection_mode: list[int],
    form_id: str,
    width: _Size,
    height: _Size,
    alt: str | None = None,
) -> Delta: ...
def set_active_script_hash(page_script_hash: str) -> None: ...
def set_session_pages(pages: list[tuple[str, str, str, str]]) -> None: ...
def set_current_page(page_script_hash: str) -> None: ...
def set_tracing(tracing: bool) -> None: ...
def set_run_outcome(outcome: str, page: str) -> str | None: ...
def enable_app_metrics() -> None: ...
def set_json_logs(json: bool) -> None: ...
def page_not_found(page_name: str) -> None: ...
def navigation(
    *,
    sections: list[str],
    app_pages: list[tuple[str, str, str, bool, str, str, bool, str | None, str]],
    position: int,
    page_script_hash: str,
    expanded: bool,
    visible_items: int | None,
) -> None: ...
def page_link(
    page: str,
    *,
    label: str,
    icon: str,
    page_script_hash: str,
    help: str,
    disabled: bool,
    external: bool,
    query_string: str,
    icon_position: int,
    width: _Size,
) -> Delta: ...
def markdown_element(
    body: str,
    *,
    element_type: int,
    help: str,
    width: _Size,
    gap_size: int | None = None,
    pixel_gap: int | None = None,
) -> Delta: ...
def link_button(
    id: str,
    label: str,
    *,
    url: str,
    help: str,
    button_type: str,
    disabled: bool,
    icon: str,
    icon_position: int,
    shortcut: str,
    ignore_rerun: bool,
    wrap: bool | None,
    width: _Size,
    size: int,
) -> Delta: ...
def menu_button(
    id: str,
    label: str,
    *,
    options: list[str],
    help: str,
    button_type: str,
    disabled: bool,
    icon: str,
    wrap: bool | None,
    width: _Size,
    size: int,
) -> Delta: ...
def feedback(
    id: str,
    *,
    feedback_type: int,
    default: int | None,
    disabled: bool,
    form_id: str,
    value: int | None,
    set_value: bool,
    width: _Size,
    ignore_rerun: bool = False,
    query_param_key: str | None = None,
) -> Delta: ...
def pagination(
    id: str,
    *,
    num_pages: int,
    default: int,
    max_visible_pages: int | None,
    disabled: bool,
    form_id: str,
    value: int,
    set_value: bool,
    width: _Size,
    query_param_key: str | None = None,
    ignore_rerun: bool = False,
) -> Delta: ...
def audio_input(
    id: str,
    label: str,
    *,
    help: str,
    form_id: str,
    disabled: bool,
    label_visibility: int,
    sample_rate: int | None,
    width: _Size,
    ignore_rerun: bool = False,
) -> Delta: ...
def camera_input(
    id: str,
    label: str,
    *,
    help: str,
    form_id: str,
    disabled: bool,
    label_visibility: int,
    resolution_height: int | None,
    width: _Size,
    ignore_rerun: bool = False,
) -> Delta: ...
def date_time_input(
    id: str,
    label: str,
    *,
    default: list[str],
    min: str,
    max: str,
    help: str,
    form_id: str,
    value: list[str],
    set_value: bool,
    disabled: bool,
    label_visibility: int,
    format: str,
    step: int,
    width: _Size,
    query_param_key: str | None = None,
    ignore_rerun: bool = False,
    required: bool = False,
) -> Delta: ...
def spinner(
    text: str,
    *,
    cache: bool,
    show_time: bool,
    width: _Size,
    in_skeleton_slot: bool = False,
) -> Delta: ...
def balloons() -> Delta: ...
def snow() -> Delta: ...
def html(body: str, *, unsafe_allow_javascript: bool, width: _Size | None) -> Delta: ...
def iframe(
    *,
    src: str | None,
    srcdoc: str | None,
    tab_index: int | None,
    width: _Size,
    height: _Size,
    scrolling: bool = True,
    alt: str | None = None,
) -> Delta: ...
def skeleton(*, width: _Size, height: _Size | None) -> Delta: ...
def space(size: _Size) -> Delta: ...
def help_info(
    *,
    name: str,
    type: str,
    doc_string: str,
    value: str,
    members: list[tuple[str, str, str | None, str | None]],
    width: _Size,
) -> Delta: ...
def echarts_chart(
    spec: str,
    *,
    theme: str,
    id: str,
    renderer: int,
    width: _Size,
    height: _Size,
    alt: str | None = None,
    datasets: list[tuple[str, bytes]] = ...,
    form_id: str = "",
    selection_activated: bool = False,
) -> Delta: ...
def component_instance(
    *,
    id: str,
    component_name: str,
    url: str | None,
    form_id: str,
    json_args: str,
    special_args: list[
        tuple[
            str,
            bytes | None,
            tuple[bytes, bytes, bytes, tuple[str, str, str, bytes] | None] | None,
        ]
    ],
    tab_index: int | None,
) -> Delta: ...
def bidi_component(
    *,
    id: str,
    component_name: str,
    js_content: str,
    js_source_path: str,
    html_content: str,
    css_content: str,
    css_source_path: str,
    form_id: str,
    isolate_styles: bool,
    data: str | bytes | tuple[bytes, bool] | tuple[str, list[tuple[str, bytes]]] | None,
    width: _Size,
    height: _Size,
) -> Delta: ...

# Media and uploads.

def media_file(file_id: str) -> tuple[bytes, str] | None: ...
def uploaded_files_info(file_ids: list[str]) -> list[tuple[str, str, str, int]]: ...
def place_uploaded_file(
    file_id: str, root: str, components: list[str], base: str | None = None
) -> tuple[str, int, str] | None: ...
def configure_uploads(
    threshold_mb: int, spool_all: bool, base: str | None = None, eager: bool = False
) -> None: ...
def configure_upload_limits(
    session_mb: int, session_files: int, total_mb: int
) -> None: ...
def spool_uploads_of_session() -> None: ...
def upload_directory() -> str | None: ...
def remove_upload_directory() -> None: ...

# Locale data (CLDR).

def cldr_plural_count(tag: str) -> int: ...
def cldr_plural_index(tag: str, n: int) -> int: ...
def cldr_format_number(tag: str, value: str, grouping: bool) -> str: ...
def cldr_format_percent(tag: str, value: str) -> str: ...
def cldr_format_currency(tag: str, value: str, currency: str) -> str: ...
def cldr_format_date(tag: str, year: int, month: int, day: int, style: str) -> str: ...
def cldr_format_time(
    tag: str, hour: int, minute: int, second: int, style: str
) -> str: ...
def cldr_format_datetime(
    tag: str,
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    second: int,
    style: str,
) -> str: ...
def cldr_autonym(tag: str) -> str: ...
def cldr_is_right_to_left(tag: str) -> bool: ...

# Blocks.
def form(
    form_id: str,
    *,
    clear_on_submit: bool,
    enter_to_submit: bool,
    border: bool,
    width: _Size,
    height: _Size,
    blitnoi_form_clear: int | None = None,
    blitnoi_form_focus: int | None = None,
) -> Delta: ...
def set_form_rules(
    delta: Delta,
    *,
    validation_error: str | None = None,
    required: str | None = None,
    describes: str | None = None,
) -> None: ...
def set_focus(delta: Delta) -> None: ...
def flex_container(
    *,
    direction: int,
    wrap: bool,
    border: bool,
    gap_size: int | None,
    pixel_gap: int | None,
    scale: float,
    justify: int,
    align: int,
    allow_empty: bool,
    width: _Size | None,
    height: _Size | None,
    id: str | None,
    autoscroll: bool | None,
    grid_cell: tuple[int, int, bool] | None = None,
    loading: bool = False,
    skeleton_height: _Size | None = None,
) -> Delta: ...
def grid_container(
    *,
    columns: int | None,
    min_column_width_px: int | None,
    row_gap_size: int | None,
    row_pixel_gap: int | None,
    column_gap_size: int | None,
    column_pixel_gap: int | None,
    vertical_alignment: int,
    border: bool,
    wrap: bool,
    dense: bool,
    row_height: int | None,
    width: _Size,
    height: _Size,
    id: str | None,
) -> Delta: ...
def column(
    *,
    weight: float,
    gap_size: int | None,
    pixel_gap: int | None,
    vertical_alignment: int,
    show_border: bool,
    show_divider: bool = False,
) -> Delta: ...
def expandable(
    *,
    label: str,
    expanded: bool,
    icon: str,
    id: str | None,
    expandable_type: int,
    block_id: str | None,
    width: _Size,
    query_param_key: str | None = None,
    default_expanded: bool | None = None,
) -> Delta: ...
def tab_container(
    *,
    default_tab_index: int,
    id: str | None,
    block_id: str | None,
    allow_empty: bool,
    width: _Size,
    height: _Size,
    query_param_key: str | None = None,
    default_tab_label: str | None = None,
) -> Delta: ...
def tab(*, label: str) -> Delta: ...
def card(
    *,
    label: str,
    icon: str,
    caption: str,
    help: str,
    border: bool,
    elevated: bool,
    width: _Size,
    height: _Size,
    id: str | None,
) -> Delta: ...
def popover(
    *,
    label: str,
    help: str,
    disabled: bool,
    icon: str,
    popover_type: str,
    open: bool,
    id: str | None,
    wrap: bool | None,
    block_id: str | None,
    width: _Size,
    size: int,
) -> Delta: ...

# Widgets: keyword arguments mirror the fields of their protobufs.
def button(id: str, label: str, **fields: Any) -> Delta: ...
def checkbox(id: str, label: str, **fields: Any) -> Delta: ...
def slider(id: str, label: str, **fields: Any) -> Delta: ...
def text_input(id: str, label: str, **fields: Any) -> Delta: ...
def text_area(id: str, label: str, **fields: Any) -> Delta: ...
def number_input(id: str, label: str, **fields: Any) -> Delta: ...
def selectbox(id: str, label: str, **fields: Any) -> Delta: ...
def radio(id: str, label: str, **fields: Any) -> Delta: ...
def multiselect(id: str, label: str, **fields: Any) -> Delta: ...
def select_slider(id: str, label: str, **fields: Any) -> Delta: ...
def color_picker(id: str, label: str, **fields: Any) -> Delta: ...
def time_input(id: str, label: str, **fields: Any) -> Delta: ...
def date_input(id: str, label: str, **fields: Any) -> Delta: ...
def button_group(id: str, label: str, **fields: Any) -> Delta: ...

class StorageClient:
    """A storage location and its store (blitnoi.ext.storage)."""

    def __init__(
        self,
        url: str,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        session_token: str | None = None,
    ) -> None: ...
    @property
    def url(self) -> str: ...
    def url_of(self, path: str) -> str: ...
    def join(self, path: str) -> StorageClient: ...
    def read(self, path: str) -> bytes: ...
    def read_range(self, path: str, start: int, length: int) -> bytes: ...
    def read_start(self, path: str, length: int) -> bytes: ...
    def write(
        self,
        path: str,
        data: bytes,
        content_type: str | None = None,
        if_not_exists: bool = False,
    ) -> None: ...
    def compare_exchange(
        self, path: str, expected: bytes | None, value: bytes
    ) -> bool: ...
    def replace_fenced(self, path: str, value: bytes) -> None: ...
    def compare_delete(self, path: str, expected: bytes) -> bool: ...
    def writer(
        self,
        path: str,
        content_type: str | None = None,
        chunk: int = ...,
        concurrent: int = 2,
    ) -> StorageWriter: ...
    def stat(self, path: str) -> tuple[int, str | None, int | None, str | None]: ...
    def exists(self, path: str) -> bool: ...
    def delete(self, path: str) -> None: ...
    def list(self, prefix: str = "") -> builtins.list[str]: ...
    def presign(
        self,
        path: str,
        expires: int,
        content_disposition: str | None = None,
        content_type: str | None = None,
    ) -> str: ...

class StorageWriter:
    """An object being written, part by part."""

    def write(self, data: bytes) -> None: ...
    def close(self) -> None: ...
    def abort(self) -> None: ...

def add_media_path(
    file_id: str,
    path: str,
    mimetype: str,
    coordinates: str,
    download_name: str | None = None,
) -> str | None: ...
def add_media_object(
    file_id: str,
    client: StorageClient,
    path: str,
    mimetype: str,
    coordinates: str,
    download_name: str | None = None,
) -> str | None: ...
def add_unreferenced_media_path(
    file_id: str, path: str, mimetype: str, download_name: str | None
) -> str: ...
def add_unreferenced_media_object(
    file_id: str,
    client: StorageClient,
    path: str,
    mimetype: str,
    download_name: str | None,
) -> str: ...
def store_uploaded_file(
    file_id: str,
    client: StorageClient,
    root: str,
    components: list[str],
    chunk: int,
    concurrent: int,
    delete_on_remove: bool,
) -> tuple[str, int, str] | None: ...
def set_storage_timeout(seconds: float) -> None: ...

class RedisCacheStore:
    """A Redis server that keeps the shared cache's entries."""

    def __init__(
        self, url: str, prefix: str, timeout: float, ca_pem: bytes | None = None
    ) -> None: ...
    @property
    def location(self) -> str: ...
    def fetch(
        self, function: str, key: str
    ) -> tuple[bytes | None, int, tuple[str, str]]: ...
    def store(
        self,
        function: str,
        key: str,
        value: bytes,
        ttl_ms: int,
        max_entries: int,
        generations: tuple[str, str] | None = None,
    ) -> None: ...
    def delete(self, function: str, key: str) -> None: ...
    def clear(self, function: str) -> int: ...
    def clear_all(self) -> int: ...
    def ping(self) -> None: ...

class ObjectCacheStore:
    """A bucket that keeps the shared cache's entries."""

    def __init__(self, url: str, path: str, timeout: float) -> None: ...
    @property
    def location(self) -> str: ...
    def fetch(
        self, function: str, key: str, ttl_ms: int
    ) -> tuple[bytes | None, int | None, tuple[str, str]]: ...
    def store(
        self,
        function: str,
        key: str,
        value: bytes,
        max_entries: int,
        generations: tuple[str, str] | None = None,
    ) -> None: ...
    def delete(self, function: str, key: str) -> None: ...
    def clear(self, function: str) -> int: ...
    def clear_all(self) -> int: ...
    def ping(self) -> None: ...

def rerun_sessions(
    targets: list[tuple[str, list[str] | None]], min_interval: float
) -> None: ...
def rerun_all_sessions(
    user: str | None, except_session: str | None, min_interval: float
) -> None: ...

class RedisStateStore:
    """The values of bn.ext.server_state in Redis, and their channel."""

    def __init__(
        self, url: str, prefix: str, timeout: float, ca_pem: bytes | None = None
    ) -> None: ...
    @property
    def location(self) -> str: ...
    def get(self, key: str) -> bytes | None: ...
    def get_bounded(self, key: str, max_bytes: int) -> bytes | None: ...
    def compare_exchange(
        self, key: str, expected: bytes | None, value: bytes, ttl_ms: int
    ) -> bool: ...
    def get_expiring(self, key: str) -> tuple[bytes, float | None] | None: ...
    def set(self, key: str, value: bytes, ttl_ms: int, message: str) -> None: ...
    def delete(self, key: str, message: str) -> bool: ...
    def claim(self, key: str, value: bytes) -> bool: ...
    def publish(self, message: str) -> None: ...
    def keys(self) -> list[str]: ...
    def acquire(self, key: str, token: str, lease_ms: int) -> bool: ...
    def renew(self, key: str, token: str, lease_ms: int) -> bool: ...
    def release(self, key: str, token: str) -> None: ...
    def ping(self) -> None: ...
    def subscribe(self) -> RedisStateSubscription: ...

class RedisStateSubscription:
    """The channel of bn.ext.server_state's changes."""

    def next(self, timeout: float) -> bytes | None: ...

def render_snapshot(messages: bytes, widgets: bytes | None = None) -> bytes: ...

class BrowserProtocol:
    def __init__(self, session_id: str) -> None: ...
    def receive(self, data: bytes, now: int) -> None: ...
    def ingest(self, data: bytes, now: int) -> None: ...
    def delta(
        self,
        delta: Delta,
        path: list[int],
        fragment: str,
        active_script_hash: str,
        texts: str | None,
        now: int,
    ) -> None: ...
    def next_frame(self) -> bytes | None: ...
    def next_request(self, now: int) -> bytes | None: ...
    def finish_request(self, success: bool, now: int) -> None: ...

# The sessions of the agent API (Streamlit 1.67).
class AgentRequestCancel:
    def is_set(self) -> bool: ...

def agent_start(user_info: str) -> str | None: ...
def agent_rerun(
    session_id: str,
    client_state: bytes,
    headers: list[tuple[str, str]],
    user_info: str,
) -> bool: ...
def agent_wait(
    session_id: str, timeout: float, cancel: AgentRequestCancel | None = None
) -> str: ...
def agent_settled(session_id: str) -> bool: ...
def agent_exists(session_id: str) -> bool: ...
def agent_messages(session_id: str) -> list[bytes]: ...
def agent_close(session_id: str) -> None: ...
