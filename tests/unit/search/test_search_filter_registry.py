from app.search.queries import (
    MAIN_CONTEXT,
    SearchCriteria,
    build_filter_clauses,
    build_filter_sections,
    build_parents_with_children_query,
    visible_filter_query_params,
)
from app.search.queries.registry import (
    build_base_query,
    build_multi_match_query,
    build_phrase_query,
)


def test_has_download_filter_parses_and_builds_clause():
    criteria = SearchCriteria.from_request_args(
        {"has_download": "true"}, route_context=MAIN_CONTEXT
    )

    assert criteria.get_filter("has_download") is True
    assert {"term": {"has_download": True}} in build_filter_clauses(criteria)


def test_has_download_filter_defaults_to_inactive():
    criteria = SearchCriteria.from_request_args({}, route_context=MAIN_CONTEXT)

    assert criteria.get_filter("has_download") is None
    assert build_filter_clauses(criteria) == []


def test_has_download_section_is_built_when_active():
    criteria = SearchCriteria.from_values(filters={"has_download": True})

    sections = build_filter_sections(criteria, route_context=MAIN_CONTEXT)
    by_name = {section["name"]: section for section in sections}

    assert by_name["has_download"]["field_name"] == "has_download"
    assert by_name["has_download"]["values"] == ["true"]
    assert by_name["has_download"]["active_summary"] is not None


def test_has_download_is_a_visible_main_context_query_param():
    assert "has_download" in visible_filter_query_params(MAIN_CONTEXT)


def test_collection_filter_builds_top_level_parent_identifier_term():
    criteria = SearchCriteria.from_values(filters={"collection": "parent-1"})

    assert {"term": {"parent_identifier": "parent-1"}} in build_filter_clauses(criteria)


def test_build_parents_with_children_query_filters_and_aggregates_on_parent_identifier():
    query = build_parents_with_children_query(["parent-1", "parent-2"])

    assert query["size"] == 0
    assert query["query"] == {
        "bool": {"filter": [{"terms": {"parent_identifier": ["parent-1", "parent-2"]}}]}
    }
    assert query["aggs"]["parents"]["terms"] == {
        "field": "parent_identifier",
        "size": 2,
    }


def test_search_queries_include_access_level():
    multi_match_fields = build_multi_match_query("restricted public")["multi_match"][
        "fields"
    ]
    phrase_fields = build_phrase_query("restricted public")["bool"]["should"]

    assert "access_level" in multi_match_fields
    assert {
        "match_phrase": {"access_level": {"query": "restricted public"}}
    } in phrase_fields


def test_base_query_requires_phrase_and_word_without_or():
    assert build_base_query('"baby names" california') == {
        "bool": {
            "must": [
                build_phrase_query("baby names"),
                build_multi_match_query("california"),
            ]
        }
    }


def test_base_query_requires_both_phrases_without_or():
    assert build_base_query('"baby names" "birth records"') == {
        "bool": {
            "must": [
                build_phrase_query("baby names"),
                build_phrase_query("birth records"),
            ]
        }
    }


def test_base_query_with_unclosed_quote_requires_every_word():
    assert build_base_query('"baby names california') == {
        "bool": {
            "must": [
                build_multi_match_query('"baby'),
                build_multi_match_query("names"),
                build_multi_match_query("california"),
            ]
        }
    }


def test_base_query_single_phrase_is_unwrapped():
    assert build_base_query('"baby names"') == build_phrase_query("baby names")


def test_base_query_with_or_matches_either_term():
    assert build_base_query('"baby names" OR california') == {
        "bool": {
            "should": [
                build_phrase_query("baby names"),
                build_multi_match_query("california"),
            ],
            "minimum_should_match": 1,
        }
    }


def _has_download_section(**kwargs):
    criteria = kwargs.pop("criteria", SearchCriteria.from_values(filters={}))
    sections = build_filter_sections(criteria, route_context=MAIN_CONTEXT, **kwargs)
    return {section["name"]: section for section in sections}["has_download"]


def test_data_files_section_lists_formats_with_counts():
    section = _has_download_section(contextual_format_counts={"CSV": 5, "JSON": 2})

    assert section["label"] == "Data Files"
    assert section["options"][0].label == "Has a downloadable file"
    assert [option["value"] for option in section["visible_format_options"]] == [
        "CSV",
        "JSON",
    ]
    assert section["visible_format_options"][0]["count"] == 5


def test_data_files_section_active_when_only_format_selected():
    section = _has_download_section(
        criteria=SearchCriteria.from_values(filters={"file_format": ["CSV"]})
    )

    assert section["is_active"] is True
    assert section["selected_formats"] == ["CSV"]
    assert section["active_summary"] == "CSV"


def test_data_files_section_summary_combines_download_and_formats():
    section = _has_download_section(
        criteria=SearchCriteria.from_values(
            filters={"has_download": True, "file_format": ["CSV", "JSON"]}
        )
    )

    assert section["active_summary"] == "Has a downloadable file, 2 selected"


def test_selected_format_without_results_is_still_listed_first():
    section = _has_download_section(
        criteria=SearchCriteria.from_values(filters={"file_format": ["PDF"]}),
        contextual_format_counts={"CSV": 5},
    )

    values = [option["value"] for option in section["visible_format_options"]]
    assert values == ["PDF", "CSV"]
    assert section["visible_format_options"][0]["count"] == 0


def test_formats_beyond_eight_are_collapsed():
    counts = {f"Format{index}": 20 - index for index in range(10)}

    section = _has_download_section(contextual_format_counts=counts)

    assert len(section["visible_format_options"]) == 8
    assert len(section["extra_format_options"]) == 2
