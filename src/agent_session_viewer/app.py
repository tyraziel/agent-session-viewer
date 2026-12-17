"""NiceGUI application — routes and dark theme."""

from nicegui import ui

from agent_session_viewer.config import Config
from agent_session_viewer.pages.history import create_history_page
from agent_session_viewer.pages.memory import create_memory_page
from agent_session_viewer.pages.projects import create_projects_page
from agent_session_viewer.pages.session_detail import create_session_detail_page
from agent_session_viewer.pages.session_list import create_session_list_page

_config: Config | None = None

# Cross-page UI state (projects-page filters). In-memory; lost on restart.
# See docs/filter_state_options.md for why a plain global and not
# app.storage.client (the latter is scoped per page connection).
_ui_state: dict = {"filter": "", "provider": "all"}


def get_config() -> Config:
    return _config or Config()


def get_ui_state() -> dict:
    return _ui_state


def _page_setup():
    ui.dark_mode(True)
    with (
        ui.footer()
        .classes("items-center justify-center")
        .style("background: #0a0a1a; border-top: 1px solid #2a2a4a; padding: 8px;")
    ):
        ui.html(
            "Token cost estimates for "
            '<a href="https://platform.claude.com/docs/en/about-claude/pricing" '
            'target="_blank" '
            'style="color: #9e9e9e; text-decoration: underline;">'
            "Anthropic</a> and "
            '<a href="https://developers.openai.com/api/docs/pricing" '
            'target="_blank" '
            'style="color: #9e9e9e; text-decoration: underline;">'
            "OpenAI</a> models are based on publicly available list prices. "
            " Prices last checked on December 17, 2026.<br>"
            "Actual spend may be higher or lower "
            "due to negotiated rates, billing tier, proxy or gateway providers, "
            "service tier, modality-specific charges, or pricing changes. "
            "<strong>These estimates should not be used for accounting purposes.</strong>"
        ).classes("text-xs text-grey-7 text-center")


def create_app(config: Config | None = None):
    global _config
    _config = config

    @ui.page("/")
    def index():
        _page_setup()
        create_projects_page()

    @ui.page("/history")
    def history():
        _page_setup()
        create_history_page()

    @ui.page("/{provider}/project/{project_name}")
    def project_sessions(provider: str, project_name: str):
        _page_setup()
        create_session_list_page(project_name, provider)

    @ui.page("/{provider}/project/{project_name}/memory")
    def project_memory(provider: str, project_name: str):
        _page_setup()
        create_memory_page(project_name, provider)

    @ui.page("/{provider}/project/{project_name}/session/{session_id}")
    def session_detail(provider: str, project_name: str, session_id: str):
        _page_setup()
        create_session_detail_page(project_name, session_id, provider)
