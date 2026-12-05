"""Process-wide provider singletons built from settings."""

from functools import lru_cache

from pydantic import SecretStr

from app.core.config import get_settings
from app.core.redis import get_redis
from app.providers.apifootball import APIFootballProvider
from app.providers.fmp import FMPProvider
from app.providers.footballdata import FootballDataClient
from app.providers.footballdataorg import FootballDataOrgProvider
from app.providers.oddsapi import OddsAPIProvider
from app.providers.twelvedata import TwelveDataProvider


def _key(v: SecretStr | None) -> str | None:
    return v.get_secret_value() if v else None


@lru_cache
def twelvedata() -> TwelveDataProvider:
    return TwelveDataProvider(_key(get_settings().twelvedata_api_key), get_redis())


@lru_cache
def fmp() -> FMPProvider:
    return FMPProvider(_key(get_settings().fmp_api_key), get_redis())


@lru_cache
def apifootball() -> APIFootballProvider:
    return APIFootballProvider(_key(get_settings().apifootball_api_key), get_redis())


@lru_cache
def oddsapi() -> OddsAPIProvider:
    return OddsAPIProvider(_key(get_settings().odds_api_key), get_redis())


@lru_cache
def footballdata() -> FootballDataClient:
    return FootballDataClient(get_redis())


@lru_cache
def footballdataorg() -> FootballDataOrgProvider:
    return FootballDataOrgProvider(_key(get_settings().football_data_org_api_key), get_redis())
