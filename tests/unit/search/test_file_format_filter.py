import pytest

from app.search.formats import FORMAT_BUCKETS
from app.search.queries import (
    API_CONTEXT,
    MAIN_CONTEXT,
    FilterParseError,
    SearchCriteria,
    build_aggregation_specs,
    build_filter_clauses,
    parse_filter_aggregations,
    visible_filter_query_params,
)


def test_format_filter_builds_terms_clause_on_distribution_formats():
    criteria = SearchCriteria.from_request_args(
        {"format": "CSV"}, route_context=MAIN_CONTEXT
    )

    assert {"terms": {"distribution_formats": ["CSV"]}} in build_filter_clauses(
        criteria
    )


def test_multiple_formats_are_combined_in_one_terms_clause():
    criteria = SearchCriteria.from_values(filters={"file_format": ["CSV", "JSON"]})

    assert {"terms": {"distribution_formats": ["CSV", "JSON"]}} in build_filter_clauses(
        criteria
    )


def test_format_with_has_download_targets_downloadable_formats():
    criteria = SearchCriteria.from_values(
        filters={"file_format": ["CSV"], "has_download": True}
    )

    clauses = build_filter_clauses(criteria)

    assert {"terms": {"downloadable_formats": ["CSV"]}} in clauses
    assert {"term": {"has_download": True}} in clauses


def test_format_filter_inactive_by_default():
    criteria = SearchCriteria.from_request_args({}, route_context=MAIN_CONTEXT)

    assert build_filter_clauses(criteria) == []


@pytest.mark.parametrize("value", ["Docx9000", "Web page"])
def test_api_rejects_unsupported_format(value):
    with pytest.raises(FilterParseError):
        SearchCriteria.from_request_args({"format": value}, route_context=API_CONTEXT)


def test_api_accepts_every_bucket():
    for bucket in FORMAT_BUCKETS:
        criteria = SearchCriteria.from_request_args(
            {"format": bucket}, route_context=API_CONTEXT
        )
        assert criteria.get_filter("file_format") == [bucket]


def test_aggregation_spec_follows_has_download():
    plain = SearchCriteria.from_values(include_aggregations=True)
    downloads = SearchCriteria.from_values(
        filters={"has_download": True}, include_aggregations=True
    )

    plain_field = build_aggregation_specs(plain)["file_formats"]["terms"]["field"]
    download_field = build_aggregation_specs(downloads)["file_formats"]["terms"][
        "field"
    ]

    assert plain_field == "distribution_formats"
    assert download_field == "downloadable_formats"


def test_aggregation_parser_returns_format_counts():
    raw = {
        "file_formats": {
            "buckets": [
                {"key": "CSV", "doc_count": 4},
                {"key": "JSON", "doc_count": 1},
            ]
        }
    }

    assert parse_filter_aggregations(raw)["file_formats"] == [
        {"format": "CSV", "count": 4},
        {"format": "JSON", "count": 1},
    ]


def test_format_param_is_visible_in_main_context():
    assert "format" in visible_filter_query_params(MAIN_CONTEXT)
