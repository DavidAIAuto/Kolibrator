"""Provider catalogue: which adapters exist and whether each is configured."""

from dataclasses import dataclass

from pydantic import SecretStr

from app.core.config import Settings


@dataclass(frozen=True)
class ProviderInfo:
    name: str
    label: str
    category: str
    implemented: bool
    configured: bool


def _set(v: SecretStr | None) -> bool:
    return bool(v and v.get_secret_value())


def provider_catalogue(s: Settings) -> list[ProviderInfo]:
    return [
        ProviderInfo(
            "twelvedata",
            "Twelve Data",
            "Currency and stock prices",
            True,
            _set(s.twelvedata_api_key),
        ),
        ProviderInfo(
            "fmp",
            "Financial Modeling Prep",
            "Company financials and earnings dates",
            True,
            _set(s.fmp_api_key),
        ),
        ProviderInfo(
            "oanda",
            "OANDA",
            "FX bid/ask",
            False,
            _set(s.oanda_api_key) and bool(s.oanda_account_id),
        ),
        ProviderInfo("massive", "Massive", "Equities (alt.)", False, _set(s.massive_api_key)),
        ProviderInfo(
            "apifootball",
            "API-Football",
            "Injuries and line-ups",
            True,
            _set(s.apifootball_api_key),
        ),
        ProviderInfo(
            "footballdata",
            "football-data.co.uk",
            "Football results, fixtures and odds",
            True,
            True,
        ),
        ProviderInfo(
            "oddsapi", "The Odds API", "Fixtures and bookmaker odds", True, _set(s.odds_api_key)
        ),
        ProviderInfo(
            "footballdataorg",
            "football-data.org",
            "Live football scores",
            True,
            _set(s.football_data_org_api_key),
        ),
        ProviderInfo("fred", "FRED", "Macro series", False, _set(s.fred_api_key)),
        ProviderInfo("anthropic", "Anthropic", "AI explanations", True, _set(s.anthropic_api_key)),
        ProviderInfo("openai", "OpenAI", "AI explanations", True, _set(s.openai_api_key)),
    ]
