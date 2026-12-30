from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.search.formats import FORMAT_BUCKETS
from app.search.queries.filters.base import (
    API_CONTEXT,
    MAIN_CONTEXT,
    ORGANIZATION_CONTEXT,
    ApiQueryParam,
    FilterDefinition,
    get_list,
)

FILE_FORMAT_AGGREGATION = "file_formats"
FILE_FORMAT_AGGREGATION_SIZE = len(FORMAT_BUCKETS)


def _target_field(criteria) -> str:
    if criteria.get_filter("has_download"):
        return "downloadable_formats"
    return "distribution_formats"


def _clause(criteria, values: list[str]) -> dict:
    return {"terms": {_target_field(criteria): values}}


def _aggregation(criteria) -> dict:
    return {
        "terms": {
            "field": _target_field(criteria),
            "size": FILE_FORMAT_AGGREGATION_SIZE,
            "min_doc_count": 1,
            "order": {"_count": "desc"},
        }
    }


def _parse_aggregation(raw_aggs: Mapping[str, Any]) -> list[dict]:
    buckets = raw_aggs.get(FILE_FORMAT_AGGREGATION, {}).get("buckets", [])
    return [
        {"format": bucket["key"], "count": bucket["doc_count"]} for bucket in buckets
    ]


FILE_FORMAT_FILTER = FilterDefinition(
    name="file_format",
    query_params=("format",),
    parse_contexts=(MAIN_CONTEXT, API_CONTEXT, ORGANIZATION_CONTEXT),
    ui_contexts=(MAIN_CONTEXT, ORGANIZATION_CONTEXT),
    label="File format",
    api_query_params=(
        ApiQueryParam("format", repeated=True, enum_values=FORMAT_BUCKETS),
    ),
    parse=lambda args: get_list(args, "format"),
    to_query_pairs=lambda values: [("format", value) for value in values],
    clause_builder=_clause,
    aggregation_name=FILE_FORMAT_AGGREGATION,
    aggregation_result_key="file_formats",
    aggregation_builder=_aggregation,
    aggregation_parser=_parse_aggregation,
)
