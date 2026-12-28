from __future__ import annotations

from app.search.queries.filters.base import (
    API_CONTEXT,
    MAIN_CONTEXT,
    ORGANIZATION_CONTEXT,
    ApiQueryParam,
    FilterDefinition,
    FilterOption,
    get_value,
    parse_bool_param,
    selection_summary,
)

HAS_DOWNLOAD_OPTIONS = (
    FilterOption(
        value="true",
        label="Has a downloadable file",
        input_id="filter-has-download-checkbox",
    ),
)

VISIBLE_FORMAT_COUNT = 8


def _clause(criteria, value: bool) -> dict | None:
    if value:
        return {"term": {"has_download": True}}
    return None


def _format_options(selected: list[str], counts: dict[str, int]) -> list[dict]:
    formats = sorted(
        set(counts) | set(selected),
        key=lambda name: (name not in selected, -counts.get(name, 0), name),
    )
    return [
        {
            "value": name,
            "label": name,
            "count": counts.get(name, 0),
            "input_id": f"filter-format-{name.lower().replace(' ', '-')}",
        }
        for name in formats
    ]


def _active_summary(has_download: bool, selected: list[str]) -> str | None:
    if has_download and not selected:
        return HAS_DOWNLOAD_OPTIONS[0].label
    if has_download:
        return f"{HAS_DOWNLOAD_OPTIONS[0].label}, {selection_summary(selected)}"
    return selection_summary(selected)


def _section(criteria, context) -> dict:
    has_download = bool(criteria.get_filter("has_download"))
    selected = criteria.get_filter("file_format", [])
    options = _format_options(selected, context.get("contextual_format_counts") or {})
    return {
        "field_name": "has_download",
        "values": ["true"] if has_download else [],
        "subtitle": "Downloadable files and file formats",
        "section_id": "filter-has-download",
        "button_id": "has-download-label",
        "is_active": has_download or bool(selected),
        "active_summary": _active_summary(has_download, selected),
        "format_field_name": "format",
        "selected_formats": selected,
        "visible_format_options": options[:VISIBLE_FORMAT_COUNT],
        "extra_format_options": options[VISIBLE_FORMAT_COUNT:],
    }


HAS_DOWNLOAD_FILTER = FilterDefinition(
    name="has_download",
    query_params=("has_download",),
    parse_contexts=(MAIN_CONTEXT, API_CONTEXT, ORGANIZATION_CONTEXT),
    ui_contexts=(MAIN_CONTEXT, ORGANIZATION_CONTEXT),
    label="Data Files",
    renderer="data_files",
    options=HAS_DOWNLOAD_OPTIONS,
    api_query_params=(ApiQueryParam("has_download", field_type="boolean"),),
    parse=lambda args: parse_bool_param(get_value(args, "has_download"), False),
    to_query_pairs=lambda value: [("has_download", "true")] if value else [],
    is_active=lambda value: value is True,
    clause_builder=_clause,
    section_builder=_section,
)
