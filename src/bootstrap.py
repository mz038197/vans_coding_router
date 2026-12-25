import os

from src.application.audio_capability_list import AudioCapabilityList
from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.api_use_case import ApiUseCase
from src.application.use_cases.auth_use_case import AuthUseCase
from src.application.use_cases.key_check_use_case import KeyCheckUseCase
from src.application.use_cases.live_use_case import LiveUseCase
from src.application.use_cases.lobby_use_case import LobbyHostUseCase
from src.application.use_cases.oauth_use_case import OAuthUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.auth.oauth_signing import (
    OAUTH_SIGNING_KEY_ENV,
    oauth_signing_key_from_environment,
)
from src.infrastructure.config import (
    apply_runtime_settings,
    is_loopback_url,
    load_router_settings,
    resolve_web_search_api_key,
    validate_portal_auth_settings,
)
from src.infrastructure.auth.service_credentials import SERVICE_TOKENS_ENV, service_tokens_from_environment
from src.infrastructure.gateways.anthropic_gateway import AnthropicGateway
from src.infrastructure.gateways.openai_compatible_gateway import OpenAICompatibleGateway
from src.infrastructure.gateways.openai_live import OpenAILiveGateway
from src.infrastructure.gateways.routing_gateway import RoutingGateway
from src.infrastructure.lobby.paths import resolve_lobby_workspace
from src.infrastructure.lobby.registry import ConnectionHub, RoomRegistry
from src.infrastructure.logging.file_request_logger import FileRequestLogger
from src.infrastructure.repositories.factory import build_router_repository
from src.infrastructure.search.tavily_web_fetch import TavilyWebFetch
from src.infrastructure.search.tavily_web_search import TavilyWebSearch
from src.presentation.fastapi.dependencies import AppContainer

_GATEWAYS_BY_PROVIDER_TYPE = {
    "openai_compatible": OpenAICompatibleGateway,
    "anthropic": AnthropicGateway,
}


def build_container(
    request_timeout: float,
    config_path: str | None = None,
) -> AppContainer:
    settings = load_router_settings(config_path)
    validate_portal_auth_settings(settings)
    service_tokens = service_tokens_from_environment(
        os.getenv(SERVICE_TOKENS_ENV),
        production=bool(os.getenv("FLY_APP_NAME")),
    )
    oauth_signing_key = oauth_signing_key_from_environment(
        os.getenv(OAUTH_SIGNING_KEY_ENV),
        production=bool(os.getenv("FLY_APP_NAME")) or not is_loopback_url(settings.public_url),
        clients_registered=bool(settings.oauth.clients),
    )
    api_key_repo = build_router_repository(settings)
    effective_settings = apply_runtime_settings(settings, api_key_repo.get_runtime_settings())
    api_key_repo.settings = effective_settings
    request_logger = FileRequestLogger()
    provider_gateways = {
        name: _GATEWAYS_BY_PROVIDER_TYPE[provider.type](provider, timeout=request_timeout)
        for name, provider in settings.providers.items()
        if provider.enabled and provider.type in _GATEWAYS_BY_PROVIDER_TYPE and provider.base_url
    }
    llm_gateway = RoutingGateway(provider_gateways)
    audio_capabilities = AudioCapabilityList(provider_gateways.get("openrouter"))
    web_search_key = resolve_web_search_api_key(settings.web_search)
    web_search_backend = TavilyWebSearch(web_search_key) if web_search_key else None
    # Web Fetch uses the same provider key: Tavily Extract (ADR-0099).
    web_fetch_backend = TavilyWebFetch(web_search_key) if web_search_key else None

    auth_use_case = AuthUseCase(api_key_repo=api_key_repo)
    api_use_case = ApiUseCase(
        gateway=llm_gateway,
        api_key_repo=api_key_repo,
        logger=request_logger,
        web_search_backend=web_search_backend,
        web_fetch_backend=web_fetch_backend,
        audio_capabilities=audio_capabilities,
    )
    openai_provider = settings.providers.get("openai")
    live_gateway = (
        OpenAILiveGateway(openai_provider, identifier_secret=settings.auth.session_secret)
        if openai_provider is not None and openai_provider.enabled and openai_provider.base_url
        else None
    )
    live_use_case = LiveUseCase(api_use_case, api_key_repo, effective_settings.live, live_gateway)
    portal_use_case = PortalUseCase(
        api_key_repo, settings, llm_gateway=llm_gateway, audio_capabilities=audio_capabilities
    )
    oauth_use_case = (
        OAuthUseCase(api_key_repo, portal_use_case, effective_settings, oauth_signing_key)
        if oauth_signing_key is not None
        else None
    )

    lobby_workspace = resolve_lobby_workspace()
    lobby_registry = RoomRegistry(lobby_workspace)
    lobby_registry.load_from_disk()
    lobby_hub = ConnectionHub()
    lobby_use_case = LobbyHostUseCase(lobby_workspace, lobby_registry, lobby_hub)

    return AppContainer(
        api_key_repo=api_key_repo,
        request_logger=request_logger,
        llm_gateway=llm_gateway,
        auth_use_case=auth_use_case,
        api_use_case=api_use_case,
        portal_use_case=portal_use_case,
        lobby_use_case=lobby_use_case,
        archive_repo=api_key_repo,
        prompt_log_archive_after_days=effective_settings.prompt_logs.archive_after_days,
        prompt_log_delete_after_days=effective_settings.prompt_logs.delete_after_days,
        router_settings=effective_settings,
        key_check_use_case=KeyCheckUseCase(api_key_repo),
        service_tokens=service_tokens,
        key_check_rate_limiter=PerMinuteRateLimiter(settings.key_check.calls_per_minute_per_service),
        oauth_use_case=oauth_use_case,
        live_use_case=live_use_case,
        audio_capabilities=audio_capabilities,
    )
