from app.search.queries.filters.access_level import ACCESS_LEVEL_FILTER
from app.search.queries.filters.base import (
    API_CONTEXT,
    MAIN_CONTEXT,
    ORGANIZATION_CONTEXT,
    ApiQueryParam,
    FilterParseError,
    SortValidationError,
)
from app.search.queries.filters.collection import COLLECTION_FILTER
from app.search.queries.filters.file_format import FILE_FORMAT_FILTER
from app.search.queries.filters.geography import GEOGRAPHY_FILTER
from app.search.queries.filters.has_download import HAS_DOWNLOAD_FILTER
from app.search.queries.filters.keyword import KEYWORD_FILTER
from app.search.queries.filters.organization import ORGANIZATION_FILTER
from app.search.queries.filters.organization_type import (
    ORGANIZATION_TYPE_FILTER,
)
from app.search.queries.filters.publisher import PUBLISHER_FILTER
from app.search.queries.filters.spatial_data import SPATIAL_DATA_FILTER
from app.search.queries.filters.theme import THEME_FILTER

__all__ = [
    "API_CONTEXT",
    "ApiQueryParam",
    "FILTERS",
    "FilterParseError",
    "MAIN_CONTEXT",
    "ORGANIZATION_CONTEXT",
    "SortValidationError",
]

FILTERS = (
    ACCESS_LEVEL_FILTER,
    GEOGRAPHY_FILTER,
    KEYWORD_FILTER,
    ORGANIZATION_FILTER,
    ORGANIZATION_TYPE_FILTER,
    PUBLISHER_FILTER,
    SPATIAL_DATA_FILTER,
    COLLECTION_FILTER,
    THEME_FILTER,
    HAS_DOWNLOAD_FILTER,
    FILE_FORMAT_FILTER,
)
