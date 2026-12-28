import json
import logging
import re
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, quote, urlparse
from uuid import uuid4

import pytest
from bs4 import BeautifulSoup
from psycopg.errors import SerializationFailure
from sqlalchemy.exc import OperationalError

from app import HTML_PAGE_MAX_AGE_SECONDS, STATIC_ASSET_MAX_AGE_SECONDS, create_app
from app.database import CatalogDBInterface
from app.database.interface import (
    DB_SERIALIZATION_RETRY_ATTEMPTS,
    DB_SERIALIZATION_RETRY_DELAY_SECONDS,
)
from app.models import Dataset, Organization
from app.search.queries.criteria import SearchCriteria
from app.search.reader import SearchResult
from tests.fixtures import HARVEST_RECORD_ID
from tests.helpers import add_dataset_with_harvest_record


def internal_error_message():
    from app.routes import INTERNAL_ERROR_MESSAGE

    return INTERNAL_ERROR_MESSAGE


def test_static_asset_cache_duration_by_environment():
    production_app = create_app("production")
    local_app = create_app("local")

    assert production_app.config["SEND_FILE_MAX_AGE_DEFAULT"] == 60 * 60 * 24
    assert production_app.config["SEND_FILE_MAX_AGE_DEFAULT"] == (
        STATIC_ASSET_MAX_AGE_SECONDS
    )
    assert local_app.config["SEND_FILE_MAX_AGE_DEFAULT"] == 0

    response = production_app.test_client().get("/js/datetime.js")

    assert response.status_code == 200
    assert response.cache_control.public
    assert response.cache_control.max_age == STATIC_ASSET_MAX_AGE_SECONDS


def test_html_pages_set_one_hour_cache_duration_in_production():
    production_app = create_app("production")
    client = production_app.test_client()

    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0,
        results=[],
        search_after=None,
        aggregations={"keywords": [], "organizations": [], "publishers": []},
    )
    mock_interface.count_all_datasets_in_search.return_value = 0
    mock_interface.get_organizations.return_value = []

    with patch("app.routes.interface", mock_interface):
        for path in ["/", "/openapi/docs", "/does-not-exist"]:
            response = client.get(path)

            assert response.cache_control.public
            assert response.cache_control.max_age == HTML_PAGE_MAX_AGE_SECONDS
            assert response.cache_control.must_revalidate


def test_html_pages_do_not_set_cache_duration_in_local():
    local_app = create_app("local")
    client = local_app.test_client()

    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0,
        results=[],
        search_after=None,
        aggregations={"keywords": [], "organizations": [], "publishers": []},
    )
    mock_interface.count_all_datasets_in_search.return_value = 0
    mock_interface.get_organizations.return_value = []

    with patch("app.routes.interface", mock_interface):
        response = client.get("/")

    assert response.cache_control.max_age is None


def test_api_responses_do_not_set_html_cache_duration(
    db_client, interface_with_dataset
):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/api/dataset/test-health-data")

    assert response.cache_control.max_age is None


def test_dataset_slug_api_endpoint(db_client, interface_with_dataset):
    # check an existing document by slug name and id
    # "test-dataset-2" is the id
    slug_and_id = ["test-health-data", "test-dataset-2"]

    for data in slug_and_id:
        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get(f"/api/dataset/{data}")

        assert response.status_code == 200
        assert len(response.json["results"]) == 1

    # check a non-existent document
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/api/dataset/doesnt-exist")

    assert response.status_code == 404
    assert len(response.json["results"]) == 0


def test_dataset_slug_api_endpoint_hides_internal_exception(db_client):
    mock_interface = Mock()
    mock_interface.get_document_by_slug.side_effect = Exception(
        "some internal error containing sensitive information"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/dataset/test-health-data")

    assert response.status_code == 500
    assert response.json == {
        "error": "Failed to fetch document by slug",
        "message": internal_error_message(),
    }


def test_location_search_api_endpoint(interface_with_location, db_client):
    with patch("app.routes.interface", interface_with_location):
        response = db_client.get(
            "/api/locations/search", query_string={"q": "", "size": 1}
        )
    assert response.json is not None
    assert "locations" in response.json
    assert "total" in response.json
    assert response.json["size"] == 1
    assert "display_name" in response.json["locations"][0]
    assert "id" in response.json["locations"][0]


def test_location_search_api_endpoint_hides_internal_exception(db_client):
    mock_interface = Mock()
    mock_interface.search_locations.side_effect = Exception(
        "some internal error containing sensitive information"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/locations/search", query_string={"q": "x"})

    assert response.status_code == 400
    assert response.json == {
        "error": "Failed to fetch locations",
        "message": internal_error_message(),
    }
    assert "some internal error containing sensitive information" not in response.text


def test_location_api_by_id(interface_with_location, db_client):
    with patch("app.routes.interface", interface_with_location):
        response = db_client.get("/api/location/1")
    assert response.status_code == 200
    assert response.json["id"] == "1"
    geometry = response.json["geometry"]
    assert isinstance(geometry, dict)
    assert geometry["type"] == "MultiPolygon"
    assert geometry["coordinates"]


@pytest.mark.parametrize("location_id", ["99999999", "notanid"])
def test_location_api_by_id_not_found(db_client, location_id):
    mock_interface = Mock()
    mock_interface.get_location.return_value = None

    with patch("app.routes.interface", mock_interface):
        response = db_client.get(f"/api/location/{location_id}")

    assert response.status_code == 404
    assert response.json == {"error": "Not Found"}
    mock_interface.get_location.assert_called_once_with(location_id)


def test_search_api_endpoint(interface_with_dataset, db_client, opensearch_writer):
    # search relies on Opensearch now
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/search", query_string={"q": "test"})
    assert response.status_code == 200
    assert len(response.json) > 0
    assert "results" in response.json


def test_search_api_response_contains_harvest_record_url(
    interface_with_dataset, db_client, opensearch_writer
):
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/search", query_string={"q": "test"})
    assert response.status_code == 200
    harvest_record_url = response.json["results"][0]["harvest_record"]

    # db_client.application.config['SERVER_NAME']

    assert harvest_record_url.startswith("http://0.0.0.0:8080/harvest_record/")
    assert response.json["results"][0]["harvest_record_raw"] == (
        f"{harvest_record_url}/raw"
    )
    assert response.json["results"][0]["harvest_record_transformed"] == (
        f"{harvest_record_url}/transformed"
    )


def test_search_api_pagination(interface_with_dataset, db_client, opensearch_writer):
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(10):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        dataset_dict["dcat"] = {"title": "test-{i}"}
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    # search relies on Opensearch now
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/search", query_string={"q": "test", "per_page": "5"})
        assert len(response.json["results"]) == 5
        assert "after" in response.json

        response = db_client.get("/search", query_string={"q": "test"})
        # default page size is 20 elements but there are at least 11 datasets
        assert len(response.json["results"]) >= 11


def _search_result_slugs(db_client, query):
    response = db_client.get("/search", query_string={"q": query, "per_page": "100"})
    assert response.status_code == 200
    return {result["slug"] for result in response.json["results"]}


def test_search_api_phrase_plus_word_requires_both(interface_with_dataset, db_client):
    with patch("app.routes.interface", interface_with_dataset):
        slugs = _search_result_slugs(db_client, '"health food" statistics')

    assert "health-food-access" in slugs
    assert "test-health-data" not in slugs
    assert "test-climate-environment" not in slugs


def test_search_api_two_phrases_without_or_requires_both(
    interface_with_dataset, db_client
):
    with patch("app.routes.interface", interface_with_dataset):
        slugs = _search_result_slugs(db_client, '"health food" "national statistics"')

    assert "health-food-access" in slugs
    assert "test-health-data" not in slugs


def test_search_api_unmatched_phrase_plus_word_returns_no_results(
    interface_with_dataset, db_client
):
    with patch("app.routes.interface", interface_with_dataset):
        slugs = _search_result_slugs(db_client, '"zzzqqq nomatch" health')

    assert slugs == set()


def test_search_api_rejects_too_large_per_page(db_client):
    response = db_client.get("/search", query_string={"per_page": "1001"})

    assert response.status_code == 400
    assert response.json["error"] == "Search failed"
    assert response.json["message"] == "per_page must be between 1 and 1000"


def test_search_api_paginate_after(
    interface_with_dataset, db_client, opensearch_writer
):
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(10):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        dataset_dict["dcat"] = {"title": f"test-{i}"}
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    # search relies on Opensearch now
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/search", query_string={"q": "test", "per_page": "1"})
        previous_slug = response.json["results"][0]["slug"]
        assert len(response.json["results"]) == 1
        assert "after" in response.json
        after = response.json["after"]
        # we made 10 new datasets, so we can follow the "after" 9 times and
        # still have an "after"
        for i in range(9):
            response = db_client.get(
                "/search", query_string={"q": "test", "per_page": "1", "after": after}
            )
            assert response.status_code == 200
            assert len(response.json["results"]) == 1
            assert "after" in response.json
            assert response.json["results"][0]["slug"] != previous_slug
            previous_slug = response.json["results"][0]["slug"]
            after = response.json["after"]


def test_search_with_invalid_cursor_returns_400_json(db_client):
    """Test that invalid after cursor returns 400 with JSON error."""
    response = db_client.get("/search?after=NOTAVALIDCURSOR")

    assert response.status_code == 400
    assert response.content_type == "application/json"

    data = response.get_json()
    assert "error" in data
    assert "cursor" in data["error"].lower() or "invalid" in data["error"].lower()


def test_search_with_malformed_cursor_base64_returns_400(db_client):
    """Test that malformed base64 cursor returns 400."""
    response = db_client.get("/search?after=!!!invalid-base64!!!")

    assert response.status_code == 400
    assert response.content_type == "application/json"


def test_search_with_valid_cursor_works(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that valid cursor still works correctly."""
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(5):
        dataset_dict["id"] = str(uuid4())
        dataset_dict["slug"] = f"cursor-test-{i}"
        dataset_dict["dcat"] = {"title": f"cursor test {i}"}
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search", query_string={"q": "cursor", "per_page": "2"}
        )
        assert response.status_code == 200

        data = response.get_json()
        if "after" in data:
            cursor = data["after"]
            response2 = db_client.get(
                "/search",
                query_string={"q": "cursor", "per_page": "2", "after": cursor},
            )

            assert response2.status_code == 200
            data2 = response2.get_json()
            assert "results" in data2


def test_search_without_cursor_still_works(db_client):
    """Test that search without cursor parameter works unchanged."""
    response = db_client.get("/search", query_string={"q": "test"})

    assert response.status_code == 200
    assert response.content_type == "application/json"

    data = response.get_json()
    assert "results" in data
    assert "sort" in data


def test_search_api_by_org_slug(interface_with_dataset, db_client):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search", query_string={"q": "test", "org_slug": "test-org"}
        )
        assert len(response.json["results"]) > 0

        # non-existent org
        response = db_client.get(
            "/search", query_string={"q": "test", "org_slug": "non-existent"}
        )
        assert len(response.json["results"]) == 0


def test_search_api_org_slug_is_case_insensitive(interface_with_dataset, db_client):
    with patch("app.routes.interface", interface_with_dataset):
        lower = db_client.get(
            "/search", query_string={"q": "test", "org_slug": "test-org"}
        )
        upper = db_client.get(
            "/search", query_string={"q": "test", "org_slug": "TEST-ORG"}
        )

    assert len(lower.json["results"]) > 0
    assert [r["slug"] for r in upper.json["results"]] == [
        r["slug"] for r in lower.json["results"]
    ]


def test_get_organization_by_slug_ignores_case(interface_with_organization):
    org = interface_with_organization.get_organization_by_slug("Test-ORG")
    assert org is not None
    assert org.slug == "test-org"


def test_get_organization_by_slug_prefers_exact_match(interface):
    interface.db.add(Organization(id="org-lower", name="Lower", slug="mixed-org"))
    interface.db.add(Organization(id="org-upper", name="Upper", slug="Mixed-Org"))
    interface.db.commit()

    assert interface.get_organization_by_slug("Mixed-Org").id == "org-upper"
    assert interface.get_organization_by_slug("mixed-org").id == "org-lower"


def test_organization_detail_redirects_to_canonical_slug_case(
    db_client, interface_with_dataset
):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/organization/TEST-ORG?q=americorps&keyword=a&keyword=b&slug=x"
        )

    assert response.status_code == 302
    assert response.headers["Location"] == (
        "/organization/test-org?q=americorps&keyword=a&keyword=b&slug=x"
    )


def test_index_page_normalizes_org_slug_case(db_client):
    mock_interface = Mock()
    mock_org = type(
        "Org", (), {"id": "org-1", "slug": "test-org", "name": "Test Org"}
    )()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0, results=[], search_after=None
    )
    mock_interface.get_organization_by_slug.return_value = mock_org
    mock_interface.get_organizations.return_value = []
    mock_interface.total_datasets.return_value = 0
    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/?org_slug=TEST-ORG")

    assert response.status_code == 200
    mock_interface.get_organization_by_slug.assert_called_once_with("TEST-ORG")
    soup = BeautifulSoup(response.text, "html.parser")
    hidden = soup.find("input", {"name": "org_slug", "type": "hidden"})
    assert hidden.get("value") == "test-org"


def test_search_api_by_theme(interface_with_dataset, db_client):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search", query_string={"theme": ["climate", "environment"]}
        )
        assert len(response.json["results"]) == 1

        # non-existent theme
        response = db_client.get("/search", query_string={"theme": ["nonexistent"]})
        assert len(response.json["results"]) == 0


def test_index_page_filters_by_org_slug(db_client):
    mock_interface = Mock()
    mock_org = type(
        "Org", (), {"id": "org-1", "slug": "test-org", "name": "Test Org"}
    )()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0, results=[], search_after=None
    )
    mock_interface.get_organization_by_slug.return_value = mock_org
    mock_interface.get_organizations.return_value = []
    mock_interface.total_datasets.return_value = 0
    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/?org_slug=test-org")

    assert response.status_code == 200
    mock_interface.get_organization_by_slug.assert_called_once_with("test-org")
    args, kwargs = mock_interface.search_datasets.call_args
    assert kwargs == {}
    criteria = args[0]
    assert isinstance(criteria, SearchCriteria)
    assert criteria.get_resolved_filter("organization") == "org-1"

    soup = BeautifulSoup(response.text, "html.parser")
    hidden = soup.find("input", {"name": "org_slug", "type": "hidden"})
    assert hidden is not None
    assert hidden.get("value") == "test-org"


def test_index_page_shows_top_organizations(db_client):
    mock_dataset = {
        "id": "mock-id",
        "slug": "mock-slug",
        "dcat": {
            "title": "Mock Dataset",
            "description": "Mock description",
            "distribution": [],
        },
        "organization": {
            "id": "org-id",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
        },
        "popularity": 42,
    }
    mock_interface = Mock()
    # Aggregations are now embedded on the SearchResult so that a single
    # search_datasets call provides both hits and contextual counts.
    mock_interface.search_datasets.return_value = SearchResult(
        total=1,
        results=[mock_dataset],
        search_after=None,
        aggregations={
            "keywords": [],
            "organizations": [
                {"slug": "org-one", "count": 2345},
                {"slug": "org-two", "count": 100},
            ],
        },
    )
    mock_interface.total_datasets.return_value = 1
    top_orgs = [
        {
            "id": "org-1",
            "name": "Org One",
            "dataset_count": 9999,
            "slug": "org-one",
            "organization_type": "Federal Government",
            "aliases": [],
        },
        {
            "id": "org-2",
            "name": "Org Two",
            "dataset_count": 8888,
            "slug": "org-two",
            "organization_type": "City Government",
            "aliases": [],
        },
    ]
    mock_interface.get_organizations.return_value = top_orgs

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    container = soup.find(id="suggested-organizations")
    assert container is not None
    assert "Popular organizations" in container.get_text(" ", strip=True)
    buttons = container.select("button[data-org-id]")
    assert len(buttons) == 2
    assert "Org One" in buttons[0].get_text(" ", strip=True)
    # Suggestion enrichment must not mutate the source organization rows.
    assert top_orgs[0]["dataset_count"] == 9999
    assert top_orgs[1]["dataset_count"] == 8888


def test_get_organizations_api_returns_data(db_client):
    mock_interface = Mock()
    mock_interface.get_organizations.return_value = [
        {
            "id": "org-1",
            "name": "Org One",
            "slug": "org-one",
            "dataset_count": 5,
            "organization_type": "Federal Government",
            "aliases": ["Org 1"],
            "source_count": 1,
        },
        {
            "id": "org-2",
            "name": "Org Two",
            "slug": "org-two",
            "dataset_count": 0,
            "organization_type": "City Government",
            "aliases": [],
            "source_count": 0,
        },
    ]

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/organizations")

    assert response.status_code == 200
    data = response.get_json()
    assert len(data["organizations"]) == 2
    assert data["organizations"][0]["id"] == "org-1"
    assert data["organizations"][0]["aliases"] == ["Org 1"]

    # harvest source count checks
    assert data["organizations"][0]["source_count"] == 1
    assert data["organizations"][1]["source_count"] == 0

    mock_interface.get_organizations.assert_called_once_with()


def test_get_organizations_api_handles_errors(db_client):
    mock_interface = Mock()
    mock_interface.get_organizations.side_effect = Exception(
        "some internal error containing sensitive information"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/organizations")

    assert response.status_code == 500
    data = response.get_json()
    assert data["error"] == "Failed to fetch organizations"
    assert data["message"] == internal_error_message()
    assert "some internal error containing sensitive information" not in response.text


def test_get_publishers_api_handles_errors(db_client):
    mock_interface = Mock()
    mock_interface.get_top_publishers.side_effect = Exception(
        "some internal error containing sensitive information"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/publishers")

    assert response.status_code == 500
    data = response.get_json()
    assert data["error"] == "Failed to fetch publishers"
    assert data["message"] == internal_error_message()
    assert "some internal error containing sensitive information" not in response.text


def test_get_publishers_api(interface_with_dataset, db_client):

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/api/publishers")
        assert response.status_code == 200
        data = response.get_json()
        assert data["total"] == 20
        assert len(data["publishers"]) == 20

        # out of bounds so no publishers
        response = db_client.get("/api/publishers?from_page=50")
        assert response.status_code == 200
        assert response.get_json() == {
            "publishers": [],
            "total": 20,
        }


def test_get_opensearch_health_api_returns_data(db_client):
    mock_interface = Mock()
    mock_interface.opensearch = Mock()
    mock_interface.opensearch.client = Mock()
    mock_interface.opensearch.client.cluster = Mock()
    mock_interface.opensearch.client.cluster.health.return_value = {"status": "green"}

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/opensearch/health")

    assert response.status_code == 200
    assert response.get_json()["status"] == "green"
    mock_interface.opensearch.client.cluster.health.assert_called_once_with()


def test_get_opensearch_health_api_handles_errors(db_client):
    mock_interface = Mock()
    mock_interface.opensearch = Mock()
    mock_interface.opensearch.client = Mock()
    mock_interface.opensearch.client.cluster = Mock()
    mock_interface.opensearch.client.cluster.health.side_effect = Exception(
        "secret opensearch failure"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/opensearch/health")

    assert response.status_code == 500
    data = response.get_json()
    assert data["status"] == "unknown"
    assert data["error"] == "Failed to fetch OpenSearch cluster health"
    assert data["message"] == internal_error_message()
    assert "secret opensearch failure" not in response.text


def test_get_stats_api_returns_data(db_client):
    mock_interface = Mock()
    mock_interface.get_stats.return_value = {
        "results": {"datasets": 123456, "datasetsWithIsPartOf": 789},
        "metrics": {"orgBarMetric": "%5B%5D", "datasetsBarMetric": "%5B%5D"},
        "meta": {"date": "Thu, 01 Jan 2026 00:00:00 GMT"},
    }

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/stats")

    assert response.status_code == 200
    data = response.get_json()
    assert data["results"]["datasets"] == 123456
    assert data["results"]["datasetsWithIsPartOf"] == 789
    mock_interface.get_stats.assert_called_once_with()


def test_get_stats_api_handles_errors(db_client):
    mock_interface = Mock()
    mock_interface.get_stats.side_effect = Exception(
        "some internal error containing sensitive information"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/stats")

    assert response.status_code == 500
    data = response.get_json()
    assert data["error"] == "Failed to fetch stats"
    assert data["message"] == internal_error_message()
    assert "some internal error containing sensitive information" not in response.text


def test_search_api_spatial_geometry(
    interface_with_dataset, db_client, opensearch_writer
):
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search", query_string={"spatial_geometry": polygon_escaped}
        )
        assert len(response.json["results"]) >= 1


def test_index_spatial_geometry(interface_with_dataset, db_client, opensearch_writer):
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))
    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/", query_string={"spatial_geometry": polygon_escaped}
        )
    soup = BeautifulSoup(response.text, "html.parser")
    dataset_items = soup.find_all("li", class_="usa-collection__item")
    assert len(dataset_items) >= 1


def test_index_includes_top_20_result_geometries_for_map(db_client):
    mock_interface = Mock()
    mock_interface.get_organizations.return_value = []

    datasets = []
    for idx in range(25):
        datasets.append(
            {
                "id": f"dataset-{idx}",
                "slug": f"dataset-{idx}",
                "dcat": {
                    "title": f"Dataset {idx}",
                    "description": "test",
                    "distribution": [],
                },
                "organization": {
                    "name": "Test Org",
                    "slug": "test-org",
                    "organization_type": "Federal Government",
                },
                "spatial_shape": {
                    "type": "Point",
                    "coordinates": [-120.0 + idx, 35.0],
                },
            }
        )
    mock_interface.search_datasets.return_value = SearchResult(
        total=25, results=datasets, search_after=None
    )
    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)

    with patch("app.routes.interface", mock_interface):
        response = db_client.get(
            "/", query_string={"spatial_geometry": polygon_escaped}
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    data_script = soup.find("script", {"id": "geography-search-result-geometries"})
    assert data_script is not None
    payload = json.loads(data_script.text)
    assert len(payload) == 20
    assert payload[0]["type"] == "Point"
    assert payload[19]["coordinates"] == [-101.0, 35.0]


def test_index_omits_result_geometries_for_map_without_geography_filter(db_client):
    mock_interface = Mock()
    mock_interface.get_organizations.return_value = []
    mock_interface.search_datasets.return_value = SearchResult(
        total=1,
        results=[
            {
                "id": "dataset-1",
                "slug": "dataset-1",
                "dcat": {
                    "title": "Dataset 1",
                    "description": "test",
                    "distribution": [],
                },
                "organization": {
                    "name": "Test Org",
                    "slug": "test-org",
                    "organization_type": "Federal Government",
                },
                "spatial_shape": {"type": "Point", "coordinates": [-120.0, 35.0]},
            }
        ],
        search_after=None,
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    data_script = soup.find("script", {"id": "geography-search-result-geometries"})
    assert data_script is not None
    payload = json.loads(data_script.text)
    assert payload == []


def test_index_page_parses_spatial_within_param(db_client):
    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0,
        results=[],
        search_after=None,
        aggregations={"keywords": [], "organizations": []},
    )
    mock_interface.get_organizations.return_value = []

    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)

    with patch("app.routes.interface", mock_interface):
        response = db_client.get(
            "/",
            query_string={
                "spatial_geometry": polygon_escaped,
                "spatial_within": "intersect",
            },
        )

    assert response.status_code == 200
    # The route now makes a single search_datasets call with include_aggregations=True.
    assert mock_interface.search_datasets.call_count == 1
    args, kwargs = mock_interface.search_datasets.call_args
    assert kwargs == {}
    criteria = args[0]
    assert isinstance(criteria, SearchCriteria)
    geography = criteria.get_geography()
    assert geography.get("within", True) is False
    assert geography.get("geometry") == polygon


def test_search_api_parses_spatial_within_param(db_client):
    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0, results=[], search_after=None
    )

    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)

    with patch("app.routes.interface", mock_interface):
        response = db_client.get(
            "/search",
            query_string={
                "spatial_geometry": polygon_escaped,
                "spatial_within": "within",
            },
        )

    assert response.status_code == 200
    args, kwargs = mock_interface.search_datasets.call_args
    assert kwargs == {}
    criteria = args[0]
    assert isinstance(criteria, SearchCriteria)
    geography = criteria.get_geography()
    assert geography.get("within", True) is True
    assert geography.get("geometry") == polygon


def test_search_api_filters_by_access_level(db_client, interface_with_dataset):
    interface_with_dataset.search_datasets = Mock(
        return_value=Mock(results=[], search_after=None)
    )
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search", query_string={"access_level": "restricted public"}
        )

    assert response.status_code == 200

    criteria = interface_with_dataset.search_datasets.call_args[0][0]
    assert criteria.get_filter("access_level") == "restricted public"


def test_search_api_filters_by_access_level_alias(db_client, interface_with_dataset):
    interface_with_dataset.search_datasets = Mock(
        return_value=Mock(results=[], search_after=None)
    )
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search", query_string={"accessLevel": "restricted public"}
        )

    assert response.status_code == 200

    criteria = interface_with_dataset.search_datasets.call_args[0][0]
    assert criteria.get_filter("access_level") == "restricted public"


def test_organization_detail_parses_spatial_within_param(db_client):
    mock_org = type(
        "Org",
        (),
        {
            "id": "org-1",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
            "total_datasets": 0,
            "logo": None,
            "description": "",
        },
    )()
    mock_interface = Mock()
    mock_interface.get_organization_by_slug.return_value = mock_org
    mock_interface.list_datasets_for_organization.return_value = SearchResult(
        total=0, results=[], search_after=None
    )
    mock_interface.get_opensearch_org_dataset_counts.return_value = {}

    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)

    with patch("app.routes.interface", mock_interface):
        response = db_client.get(
            "/organization/test-org",
            query_string={
                "spatial_geometry": polygon_escaped,
                "spatial_within": "0",
            },
        )

    assert response.status_code == 200
    args, kwargs = mock_interface.list_datasets_for_organization.call_args
    assert args == ("org-1",)
    criteria = kwargs["criteria"]
    assert isinstance(criteria, SearchCriteria)
    geography = criteria.get_geography()
    assert geography.get("within", True) is False
    assert geography.get("geometry") == polygon


def test_organization_detail_includes_top_20_result_geometries_for_map(db_client):
    mock_org = type(
        "Org",
        (),
        {
            "id": "org-1",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
            "total_datasets": 0,
            "logo": None,
            "description": "",
        },
    )()
    mock_interface = Mock()
    mock_interface.get_organization_by_slug.return_value = mock_org
    mock_interface.get_opensearch_org_dataset_counts.return_value = {"test-org": 25}

    datasets = []
    for idx in range(25):
        datasets.append(
            {
                "id": f"dataset-{idx}",
                "slug": f"dataset-{idx}",
                "dcat": {
                    "title": f"Dataset {idx}",
                    "description": "test",
                    "distribution": [],
                },
                "organization": {
                    "name": "Test Org",
                    "slug": "test-org",
                    "organization_type": "Federal Government",
                },
                "spatial_shape": {
                    "type": "Point",
                    "coordinates": [-95.0 + idx, 39.0],
                },
            }
        )
    mock_interface.list_datasets_for_organization.return_value = SearchResult(
        total=25, results=datasets, search_after=None
    )
    polygon = {
        "type": "polygon",
        "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]],
    }
    polygon_json = json.dumps(polygon, separators=(",", ":"))
    polygon_escaped = quote(polygon_json)

    with patch("app.routes.interface", mock_interface):
        response = db_client.get(
            "/organization/test-org",
            query_string={"spatial_geometry": polygon_escaped},
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    data_script = soup.find("script", {"id": "geography-search-result-geometries"})
    assert data_script is not None
    payload = json.loads(data_script.text)
    assert len(payload) == 20
    assert payload[0]["coordinates"] == [-95.0, 39.0]
    assert payload[19]["coordinates"] == [-76.0, 39.0]


def test_organization_detail_omits_result_geometries_without_geography_filter(
    db_client,
):
    mock_org = type(
        "Org",
        (),
        {
            "id": "org-1",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
            "total_datasets": 0,
            "logo": None,
            "description": "",
        },
    )()
    mock_interface = Mock()
    mock_interface.get_organization_by_slug.return_value = mock_org
    mock_interface.get_opensearch_org_dataset_counts.return_value = {"test-org": 1}
    mock_interface.list_datasets_for_organization.return_value = SearchResult(
        total=1,
        results=[
            {
                "id": "dataset-1",
                "slug": "dataset-1",
                "dcat": {
                    "title": "Dataset 1",
                    "description": "test",
                    "distribution": [],
                },
                "organization": {
                    "name": "Test Org",
                    "slug": "test-org",
                    "organization_type": "Federal Government",
                },
                "spatial_shape": {"type": "Point", "coordinates": [-95.0, 39.0]},
            }
        ],
        search_after=None,
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    data_script = soup.find("script", {"id": "geography-search-result-geometries"})
    assert data_script is not None
    payload = json.loads(data_script.text)
    assert payload == []


def test_organization_list_shows_type_and_count(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # check metadata description
    meta_desc = soup.find("meta", attrs={"name": "description"})
    assert (
        meta_desc.attrs.get("content") == "The Home of the U.S. Government's Open Data"
    )

    cards = soup.select(".organization-list .usa-card")

    # Only organizations that have datasets are listed; "test org filtered"
    # has none and must be absent.
    headings = {c.select_one(".usa-card__heading").get_text(strip=True) for c in cards}
    assert "test org" in headings
    assert "test org filtered" not in headings

    # Find the "test org" card and verify its type + count rendering.
    card = next(
        c
        for c in cards
        if c.select_one(".usa-card__heading").get_text(strip=True) == "test org"
    )

    body_paragraphs = card.select(".usa-card__body p")
    assert len(body_paragraphs) >= 2

    type_text = body_paragraphs[0].get_text(" ", strip=True)
    assert type_text.startswith("Type:")
    assert type_text.endswith("Federal Government")

    datasets_text = body_paragraphs[1].get_text(" ", strip=True)
    assert datasets_text == "Datasets: 70"

    default_icon = card.find("svg", class_="default-gov-svg-org-item")
    assert default_icon is not None


def test_organization_list_search_empty(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization?q=nonexistentsearchterm")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    cards = soup.select(".organization-list .usa-card")
    assert not cards  # list is empty


def test_organization_list_search_by_alias(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization?q=aliasonly")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    cards = soup.select(".organization-list .usa-card")

    # one org still appears
    assert len(cards) == 1


def test_organization_detail_meta(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    meta_desc = soup.find("meta", attrs={"name": "description"})
    assert meta_desc.attrs.get("content") == "test org"


def test_organization_detail_displays_dataset_count(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    overview_elem = soup.find("ul", class_="usa-summary-box__list")
    overview_items = overview_elem.find_all("li", class_="usa-summary-box__item")

    assert overview_items[1].text.strip() == "Total datasets: 70"


def test_organization_detail_displays_dataset_list(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    dataset_section = soup.find("section", class_="organization-datasets")
    assert dataset_section is not None

    search_button = soup.find("form", attrs={"action": "/organization/test-org"})
    assert search_button is not None

    items = dataset_section.select(".usa-collection__item")
    assert len(items) == 20

    item = items[0]
    title_link = item.select_one(".usa-collection__heading a")
    assert title_link is not None
    assert (
        title_link.get("href")
        == "/dataset/segal-americorps-education-award-detailed-payments-by-institution-2020"
    )
    assert (
        title_link.get_text(strip=True)
        == "Segal AmeriCorps Education Award: Detailed Payments by Institution 2020"
    )

    meta_items = item.select(".usa-collection__meta-item")
    assert meta_items
    organization_meta_text = meta_items[0].get_text(" ", strip=True)
    assert organization_meta_text.startswith("Organization:")
    assert organization_meta_text.endswith("test org")

    description_text = item.select_one(".usa-collection__description").get_text(
        strip=True
    )
    assert description_text.startswith("Summary dataset of detailed payments")


def test_organization_detail_filters_sidebar(db_client, interface_with_dataset):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    filter_form = soup.find("form", {"id": "filter-form"})
    assert filter_form is not None

    hidden_sort = filter_form.find("input", {"name": "sort", "type": "hidden"})
    # no hidden sort. only the sort provided via the filter form.
    # hidden sort adds a duplicate sort query parameter in the url
    assert hidden_sort is None

    sort_select = soup.find("select", {"id": "sort-select"})
    assert sort_select is not None
    assert sort_select.get("form") == "filter-form"

    keyword_section = soup.find("div", {"id": "filter-keywords"})
    assert keyword_section is not None

    publisher_section = soup.find("div", {"id": "filter-publishers"})
    assert publisher_section is not None

    geography_section = soup.find("div", {"id": "filter-geography"})
    assert geography_section is not None
    assert soup.find("div", {"id": "geography-map-expanded-panel"}) is not None
    assert soup.find("button", {"id": "geography-modal-draw-toggle"}) is not None
    assert soup.find("button", {"id": "geography-modal-apply"}) is not None
    assert (
        soup.find(
            "input",
            {"name": "spatial_within", "value": "true", "type": "radio"},
        )
        is not None
    )
    assert (
        soup.find(
            "input",
            {"name": "spatial_within", "value": "false", "type": "radio"},
        )
        is not None
    )

    spatial_section = soup.find("div", {"id": "filter-spatial"})
    assert spatial_section is not None

    # Organization filters and type filters should not render on this page
    assert soup.find("div", {"id": "filter-organization"}) is None
    assert soup.find("div", {"id": "filter-organization-autocomplete"}) is None


@pytest.mark.usefixtures("interface_with_dataset")
def test_index_page_renders(db_client):
    """
    Test that the index page loads correctly and contains the search form.
    """
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # Check page title
    assert "Catalog - Data.gov" in soup.title.string

    assert "Search Data.gov" in soup.find(id="search-query").attrs.get("placeholder")

    meta_desc = soup.find("meta", attrs={"name": "description"})
    assert (
        meta_desc.attrs.get("content") == "The Home of the U.S. Government's Open Data"
    )

    # Check search form exists with expected attributes
    main_search_input = soup.find("input", {"id": "search-query", "name": "q"})
    assert main_search_input is not None

    # Find the form that contains this input (the main search form)
    search_form = main_search_input.find_parent("form")
    assert search_form is not None
    assert search_form.get("method", "").lower() == "get"

    search_input = search_form.find("input", {"id": "search-query", "name": "q"})
    assert search_input is not None

    search_button = search_form.find("button", {"type": "submit"})
    assert search_button is not None

    # misc dataset checks
    org_banner = soup.find("div", class_="dataset-org-banner")
    assert org_banner is not None
    org_banner_type = org_banner.find("span", class_="dataset-org-banner__type")
    assert org_banner_type is not None
    assert org_banner_type.text == "Federal"
    org_banner_rank = org_banner.find("span", class_="dataset-org-banner__rank")
    assert org_banner_rank is not None
    assert org_banner_rank.text == "#1"

    for resource_type in ["json", "rdf+xml", "xml", "csv"]:
        html_resource = soup.find("a", {"data-format": resource_type})
        assert html_resource is not None
        assert (
            html_resource["href"]
            == "/dataset/segal-americorps-education-award-detailed-payments-by-institution-2020"
        )

    # line arrow up is present and has a hover/title with view count
    line_arrow = soup.find("i", class_="fa-arrow-trend-up")
    assert line_arrow is not None


def test_resource_chip_unrecognized_format_shows_generic_badge(db_client):
    """
    An unrecognized file format should render its own short/generic badge
    rather than silently being mislabeled as HTML.
    """

    mock_interface = Mock()
    mock_interface.get_organization_by_slug.return_value = None
    # set up a dataset with an unexpected file type
    mock_interface.search_datasets.return_value = SearchResult(
        total=1,
        results=[
            {
                "id": "fruit-and-tree-nuts-data-id",
                "slug": "fruit-and-tree-nuts-data",
                "dcat": {
                    "title": "Fruit and Tree Nuts Data",
                    "description": "USDA data on fruit and tree nut production.",
                    "distribution": [
                        {
                            "title": "Fruit and Tree Nuts Data",
                            "format": "flibbertigibbet",
                            "downloadURL": "https://example.com/fruit-tree-nuts.flibbertigibbet",
                        }
                    ],
                },
                "organization": {
                    "name": "Department of Agriculture",
                    "slug": "department-of-agriculture",
                    "organization_type": "Federal Government",
                },
                "spatial_shape": None,
            }
        ],
        search_after=None,
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    format_link = soup.find(
        "a",
        attrs={
            "data-format": "flibbertigibbet",
            "data-organization": "Department of Agriculture",
        },
    )
    assert format_link is not None

    assert format_link.get("href") == "/dataset/fruit-and-tree-nuts-data"
    assert format_link.get_text(strip=True).lower() != "html"
    assert format_link.get_text(strip=True) == "FLIB"


def test_index_page_dataset_links_use_slug_not_id(db_client):
    mock_interface = Mock()
    mock_interface.get_organization_by_slug.return_value = None
    mock_interface.search_datasets.return_value = SearchResult(
        total=1,
        results=[
            {
                "id": "dataset-internal-id-123",
                "slug": "public-dataset-slug",
                "dcat": {
                    "title": "Public Dataset",
                    "description": "Dataset description",
                    "distribution": [],
                },
                "organization": {
                    "name": "Department of Agriculture",
                    "slug": "department-of-agriculture",
                    "organization_type": "Federal Government",
                },
                "spatial_shape": None,
            }
        ],
        search_after=None,
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    title_link = soup.select_one(".usa-collection__heading a")
    assert title_link is not None
    assert title_link.get("href") == "/dataset/public-dataset-slug"
    assert "/dataset/dataset-internal-id-123" not in response.text


def test_index_page_meta_tags(db_client):
    # meta tags are there
    response = db_client.get("/")
    soup = BeautifulSoup(response.text, "html.parser")
    assert all(
        soup.select_one(selector) is not None
        for selector in [
            'meta[property="og:title"]',
            'meta[property="og:description"]',
            'meta[property="og:url"]',
            'meta[property="og:image"]',
            'meta[name="twitter:title"]',
            'meta[name="twitter:description"]',
            'meta[name="twitter:url"]',
            'meta[name="twitter:image"]',
        ]
    )


def test_index_page_includes_dataset_total(db_client, interface_with_dataset):
    """
    Test that the index page loads correctly and contains the search form.
    """
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    # includes the dataset count
    dataset_total = soup.find("span", class_="text-heavy")
    assert dataset_total is not None
    assert int(dataset_total.text) > 0


def test_htmx_search_returns_results(interface_with_dataset, db_client):
    """
    Test that searching via HTMX returns HTML results with dataset information.
    """
    with patch("app.routes.interface", interface_with_dataset):
        # Simulate HTMX request with HX-Request header
        response = db_client.get(
            "/search",
            query_string={"q": "test", "per_page": "20"},
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # result contains list items
    dataset_items = soup.find_all("li", class_="usa-collection__item")
    assert len(dataset_items) > 0

    # Check first dataset has expected elements
    first_dataset = dataset_items[0]
    dataset_heading = first_dataset.find("h2", class_="usa-collection__heading")
    assert dataset_heading is not None
    assert "test" in dataset_heading.text.lower()

    # Check dataset has description
    dataset_description = first_dataset.find("p", class_="usa-collection__description")
    assert dataset_description is not None


def test_htmx_search_dataset_links_have_no_query_string(
    interface_with_dataset, db_client
):
    """HTMX search results link directly to dataset detail pages."""
    with patch("app.routes.interface", interface_with_dataset):
        # Simulate HTMX request with HX-Request header
        response = db_client.get(
            "/search",
            query_string={"q": "test", "per_page": "20"},
            headers={"HX-Request": "true"},
        )
    soup = BeautifulSoup(response.text, "html.parser")

    dataset_items = soup.find_all("li", class_="usa-collection__item")
    assert dataset_items
    assert all(
        "?"
        not in item.find("a", href=lambda href: href and "/dataset/" in href).get(
            "href"
        )
        for item in dataset_items
    )


def test_harvest_record_returns_json(interface_with_harvest_record, db_client):
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}")
    harvest_record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    # response doesn't work with response.json
    response_dict = json.loads(response.get_data())
    # action shows up as a part of a harvest record obj and isn't part of the
    #  "raw" endpoint
    assert response_dict["action"] == harvest_record.action


def test_harvest_record_raw_returns_json(interface_with_harvest_record, db_client):
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert response.get_data(as_text=True) == '{\n  "title": "test dataset"\n}'


def test_harvest_record_raw_returns_xml(interface_with_harvest_record, db_client):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_raw = "<xml>value</xml>"
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/xml"
    assert response.get_data(as_text=True) == "<xml>value</xml>"


def test_harvest_record_raw_xml_correct_namespaces(
    interface_with_harvest_record, db_client
):
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(
            "/api/v1/harvest_record/6e0c8a23-2ac5-427b-91e3-dfea4bc5a93d/raw"
        )

    assert response.status_code == 200
    assert response.mimetype == "application/xml"
    # namespaces show up as intended
    assert "gmi" in response.get_data(as_text=True)

    with patch(
        "app.routes.ElementTree.register_namespace",
        return_value=None,
    ):
        with patch(
            "app.routes.interface",
            interface_with_harvest_record,
        ):
            response = db_client.get(
                "/api/v1/harvest_record/6e0c8a23-2ac5-427b-91e3-dfea4bc5a93d/raw"
            )

    assert response.status_code == 200
    assert response.mimetype == "application/xml"

    # namespaces don't show up as intended (defaults are used)
    assert "ns0" in response.get_data(as_text=True)


def test_harvest_record_raw_not_found(interface_with_harvest_record, db_client):
    missing_id = str(uuid4())
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{missing_id}/raw")

    assert response.status_code == 404


def test_harvest_record_raw_json_is_formatted(interface_with_harvest_record, db_client):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_raw = '{"title":"test dataset","tags":["economy","health"],"resources":[{"url":"http://example.com/data.csv","format":"CSV"}]}'
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/json"

    text = response.get_data(as_text=True)
    assert "\n" in text
    assert "  " in text

    parsed = json.loads(text)
    assert parsed["title"] == "test dataset"
    assert len(parsed["tags"]) == 2
    assert len(parsed["resources"]) == 1

    expected_formatted = json.dumps(
        json.loads(record.source_raw), indent=2, ensure_ascii=False
    )
    assert text == expected_formatted


def test_harvest_record_raw_xml_is_formatted(interface_with_harvest_record, db_client):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_raw = "<root><title>test dataset</title><tags><tag>economy</tag><tag>health</tag></tags></root>"
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/xml"

    text = response.get_data(as_text=True)
    assert "\n" in text
    assert "  " in text or "\t" in text

    from xml.etree import ElementTree

    root = ElementTree.fromstring(text)
    assert root.find("title").text == "test dataset"
    assert len(root.find("tags").findall("tag")) == 2


def test_harvest_record_raw_malformed_json_returns_as_text(
    interface_with_harvest_record, db_client
):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_raw = '{"title": "missing closing brace"'
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "text/plain"
    assert response.get_data(as_text=True) == '{"title": "missing closing brace"'


def test_harvest_record_raw_empty_json_object(interface_with_harvest_record, db_client):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_raw = "{}"
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    text = response.get_data(as_text=True)
    assert json.loads(text) == {}


def test_harvest_record_raw_preserves_unicode(interface_with_harvest_record, db_client):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_raw = '{"title":"Données économiques","author":"José García"}'
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    text = response.get_data(as_text=True)

    assert "Données économiques" in text
    assert "José García" in text

    parsed = json.loads(text)
    assert parsed["title"] == "Données économiques"
    assert parsed["author"] == "José García"


def test_harvest_record_transformed_returns_json(
    interface_with_harvest_record, db_client
):
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(
            f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/transformed"
        )

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert response.get_json() == {
        "title": "test dataset",
        "extras": {"foo": "bar"},
    }


def test_harvest_record_transformed_not_found(interface_with_harvest_record, db_client):
    record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    record.source_transform = None
    interface_with_harvest_record.db.commit()

    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(
            f"/api/v1/harvest_record/{HARVEST_RECORD_ID}/transformed"
        )

    assert response.status_code == 404


def test_organization_detail_displays_searched_dataset_no_pagination(
    db_client, interface_with_dataset
):
    """
    search for datasets within the org fewer than the pagination count. the expectation
    is only 11 datasets are returned based on the search so pagination shouldn't appear
    because it's less than the default 20
    """
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org?q=2016")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    dataset_section = soup.find("section", class_="organization-datasets")
    assert dataset_section is not None

    items = dataset_section.select(".usa-collection__item")
    assert len(items) == 11

    item = items[0]
    title_link = item.select_one(".usa-collection__heading a")
    assert title_link is not None
    assert (
        title_link.get("href").split("?")[0]
        == "/dataset/2016-americorps-mes-americorps-member-exit-survey"
    )
    assert (
        title_link.get_text(strip=True)
        == "2016 AmeriCorps MES: AmeriCorps Member Exit Survey"
    )


def test_organization_detail_displays_searched_dataset_with_pagination(
    db_client, interface_with_dataset
):
    """
    search for datasets within an org larger than the pagination count. the expectation is
    pagination occurs, the first page has 20 datasets (the search
    without pagination returns 47 datasets)

    """
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org?q=americorps&results=20")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    dataset_section = soup.find("section", class_="organization-datasets")
    assert dataset_section is not None

    items = dataset_section.select(".usa-collection__item")
    assert len(items) == 20

    # Check that show more results appears
    more_button = soup.find("button", class_="usa-button", attrs={"hx-get": True})
    assert more_button is not None


def test_organization_detail_displays_no_datasets_on_search(
    db_client, interface_with_dataset
):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/organization/test-org?q=nonexistenttermcompletelynothing"
        )

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    dataset_section = soup.find("section", class_="organization-datasets")
    assert dataset_section is not None

    items = dataset_section.select(".usa-collection__item")
    assert len(items) == 0


def test_organization_detail_displays_code_repo_url_when_present(
    db_client, interface_with_organization
):
    """Test organization detail page shows repository link when URL is set."""
    # Add organization with code_repo_url
    org = Organization(
        id="test-org-with-repo",
        name="Test Agency With Repo",
        slug="test-agency-with-repo",
        code_repo_url="https://github.com/test-agency",
    )
    interface_with_organization.db.add(org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/organization/test-agency-with-repo")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Source Code Repository" in html
    assert "https://github.com/test-agency" in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html


def test_organization_detail_hides_code_repo_url_when_null(
    db_client, interface_with_organization
):
    """Test organization detail page does NOT show repository field when URL is null."""
    # Organization fixture already has code_repo_url=None by default
    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Source Code Repository" not in html


def test_organization_detail_hides_code_repo_url_when_empty_string(
    db_client, interface_with_organization
):
    """Test organization detail page does NOT show repository field when URL is empty string."""
    # Add organization with empty code_repo_url
    org = Organization(
        id="test-org-empty-repo",
        name="Test Agency Empty Repo",
        slug="test-agency-empty-repo",
        code_repo_url="",
    )
    interface_with_organization.db.add(org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/organization/test-agency-empty-repo")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Source Code Repository" not in html


def test_gsa_organization_displays_github_link(db_client, interface_with_organization):
    """Test GSA organization shows GitHub repository link (acceptance test)."""
    # GSA organization already exists in fixtures with code_repo_url
    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/organization/gsa")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Source Code Repository" in html
    assert 'href="https://github.com/GSA"' in html


def test_organization_detail_does_not_display_code_repo_exempt(
    db_client, interface_with_organization
):
    """Test organization detail page does NOT show code_repo_exempt flag."""
    # Add organization with both fields
    org = Organization(
        id="test-org-both-fields",
        name="Test Agency Both Fields",
        slug="test-agency-both-fields",
        code_repo_url="https://github.com/test-agency",
        code_repo_exempt=True,
    )
    interface_with_organization.db.add(org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/organization/test-agency-both-fields")

    assert response.status_code == 200
    html = response.data.decode()
    # URL should be visible
    assert "Source Code Repository" in html
    # But exempt flag should NOT be visible
    assert "exempt" not in html.lower()
    assert "OMB" not in html


def test_index_page_has_filters_sidebar(db_client):
    """Test that the index page contains the filters sidebar."""
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # Check for sort dropdown
    sort_select = soup.find("select", {"name": "sort", "id": "sort-select"})
    assert sort_select is not None

    # Check sort has relevance option
    relevance_option = soup.find("option", {"value": "relevance"})
    assert relevance_option is not None

    # Check sort has popularity option
    popularity_option = soup.find("option", {"value": "popularity"})
    assert popularity_option is not None

    # Check sort has last_harvested_date option
    last_harvested_option = soup.find("option", {"value": "last_harvested_date"})
    assert last_harvested_option is not None

    # Check sort has title option
    title_option = soup.find("option", {"value": "title"})
    assert title_option is not None

    # Check sort has distance option (disabled without geography)
    distance_option = soup.find("option", {"value": "distance"})
    assert distance_option is not None
    assert "disabled" in distance_option.attrs

    # Check for organization type filters
    filter_form = soup.find("form", {"id": "filter-form"})
    assert filter_form is not None

    publisher_input = soup.find("input", {"id": "publisher-input"})
    assert publisher_input is not None

    # Check for specific organization type checkboxes
    federal_checkbox = soup.find(
        "input", {"id": "filter-federal", "value": "Federal Government"}
    )
    assert federal_checkbox is not None
    assert federal_checkbox.get("type") == "checkbox"

    city_checkbox = soup.find(
        "input", {"id": "filter-city", "value": "City Government"}
    )
    assert city_checkbox is not None

    state_checkbox = soup.find(
        "input", {"id": "filter-state", "value": "State Government"}
    )
    assert state_checkbox is not None


def test_index_page_query_parameter_preserved_in_form(db_client):
    """Test that query parameters are preserved in the search form."""
    response = db_client.get("/?q=climate&sort=relevance")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # Check search input has the query value
    search_input = soup.find("input", {"name": "q"})
    assert search_input is not None
    assert search_input.get("value") == "climate"

    sort_input = soup.find("input", {"name": "sort", "type": "hidden"})
    assert sort_input is not None
    assert sort_input.get("value") == "relevance"


def test_index_page_popularity_sort_preserved(db_client):
    """Test that popularity sort selection is preserved between requests."""
    response = db_client.get("/?q=climate&per_page=10&sort=popularity")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    sort_select = soup.find("select", {"name": "sort", "id": "sort-select"})
    assert sort_select is not None

    popularity_option = sort_select.find("option", {"value": "popularity"})
    assert popularity_option is not None
    assert "selected" in popularity_option.attrs

    hidden_sort_input = soup.find("input", {"name": "sort", "type": "hidden"})
    assert hidden_sort_input is not None
    assert hidden_sort_input.get("value") == "popularity"


def test_index_page_last_harvested_sort_preserved(db_client):
    """Test that last_harvested_date sort selection is preserved between requests."""
    response = db_client.get("/?q=climate&per_page=10&sort=last_harvested_date")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    sort_select = soup.find("select", {"name": "sort", "id": "sort-select"})
    assert sort_select is not None

    last_harvested_option = sort_select.find("option", {"value": "last_harvested_date"})
    assert last_harvested_option is not None
    assert "selected" in last_harvested_option.attrs

    hidden_sort_input = soup.find("input", {"name": "sort", "type": "hidden"})
    assert hidden_sort_input is not None
    assert hidden_sort_input.get("value") == "last_harvested_date"


def test_index_page_title_sort_preserved(db_client):
    """Test that title sort selection is preserved between requests."""
    response = db_client.get("/?q=climate&per_page=10&sort=title")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    title_option = soup.select_one('#sort-select option[value="title"]')
    assert title_option.get_text(strip=True) == "Title (A-Z)"
    assert "selected" in title_option.attrs

    hidden_sort_input = soup.find("input", {"name": "sort", "type": "hidden"})
    assert hidden_sort_input.get("value") == "title"


def test_organization_page_title_sort_preserved(interface_with_dataset, db_client):
    """Test that title sort selection is preserved on organization pages."""
    organization = interface_with_dataset.db.query(Organization).first()
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            f"/organization/{organization.slug}",
            query_string={"q": "health", "sort": "title"},
        )
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    title_option = soup.select_one('#sort-select option[value="title"]')
    assert "selected" in title_option.attrs


def test_index_page_lists_results_without_query(db_client):
    """Test that datasets render even when no query is provided."""
    mock_dataset = {
        "id": "mock-id",
        "slug": "mock-slug",
        "dcat": {
            "title": "Mock Dataset",
            "description": "Mock description",
            "distribution": [],
        },
        "organization": {
            "id": "org-id",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
        },
        "popularity": 42,
    }
    mock_result = SearchResult(total=1, results=[mock_dataset], search_after=None)
    mock_interface = Mock()
    # mock the count all to be 10, because below we have the `test`
    # keyword set to 10 just to make it make sense.
    mock_interface.count_all_datasets_in_search = 10
    mock_interface.search_datasets.return_value = mock_result

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    heading = soup.find("h2", class_="usa-collection__heading")
    assert heading is not None
    assert "Mock Dataset" in heading.text

    mock_interface.search_datasets.assert_called_once()


def test_index_search_with_query_shows_result_count(interface_with_dataset, db_client):
    """Test that searching shows the count of results found."""
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # Check for results count message
    results_text = soup.find("p", class_="text-base-dark")
    assert results_text is not None
    assert "Found" in results_text.text
    assert "dataset" in results_text.text
    assert 'matching "test"' in results_text.text


def test_index_search_result_includes_organization_link(
    interface_with_dataset, db_client
):
    """Test that each search result includes a link to the organization."""
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # Find first dataset item
    first_item = soup.find("li", class_="usa-collection__item")
    assert first_item is not None

    # Check for organization link in metadata
    org_link = first_item.find("a", href=lambda href: href and "/organization/" in href)
    assert org_link is not None
    assert "test org" in org_link.text


def test_index_search_result_includes_dataset_link(interface_with_dataset, db_client):
    """Test that each search result includes a link to the dataset detail page."""
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # Find first dataset item
    first_item = soup.find("li", class_="usa-collection__item")
    assert first_item is not None

    # Check for dataset link
    dataset_link = first_item.find("a", href=lambda href: href and "/dataset/" in href)
    assert dataset_link is not None

    assert "?" not in dataset_link.get("href")


def test_index_search_result_includes_published_on_in_metrics_line(db_client):
    mock_dataset = {
        "id": "mock-id",
        "slug": "mock-slug",
        "dcat": {
            "title": "Mock Dataset",
            "description": "Mock description",
            "distribution": [],
        },
        "organization": {
            "id": "org-id",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
        },
        "_score": 1.0,
        "popularity": 0,
        "last_harvested_date": "2024-01-15T12:30:00",
    }
    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=1, results=[mock_dataset], search_after=None
    )
    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/?q=test")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    first_item = soup.find("li", class_="usa-collection__item")
    assert first_item is not None
    metadata_line = first_item.find("small", class_="text-base-dark")
    assert metadata_line is not None
    assert (
        "Search relevance: 1.00 | Views last month: 0 | Catalog Last Checked: January 15, 2024 at 12:30 PM"
        in metadata_line.get_text(" ", strip=True)
    )


def test_index_pagination_preserves_query_params(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that pagination links preserve query and filter parameters."""
    # Create multiple datasets for pagination
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(25):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test&sort=relevance")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # Check that pagination links preserve parameters
    next_link = soup.find("button", class_="usa-button", attrs={"hx-get": True})
    href = next_link.get("hx-get")
    assert "q=test" in href
    assert "per_page=20" in href
    assert "sort=relevance" in href


def test_index_search_results_arg(interface_with_dataset, db_client, opensearch_writer):
    """Results controls how many results show up on the page."""
    # Create multiple datasets for pagination
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(25):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test&results=7")
    soup = BeautifulSoup(response.text, "html.parser")

    dataset_items = soup.find_all("li", class_="usa-collection__item")
    assert len(dataset_items) == 7


def test_index_filter_checkboxes_checked_when_selected(db_client):
    """Test that filter checkboxes are checked when organization types are selected."""
    response = db_client.get(
        "/?q=test&org_type=Federal+Government&org_type=State+Government"
    )
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # Check Federal Government checkbox is checked
    federal_checkbox = soup.find("input", {"id": "filter-federal"})
    assert federal_checkbox is not None
    assert "checked" in federal_checkbox.attrs

    # Check State Government checkbox is checked
    state_checkbox = soup.find("input", {"id": "filter-state"})
    assert state_checkbox is not None
    assert "checked" in state_checkbox.attrs

    # Check City Government checkbox is NOT checked
    city_checkbox = soup.find("input", {"id": "filter-city"})
    assert city_checkbox is not None
    assert "checked" not in city_checkbox.attrs

    org_type_button = soup.find("button", {"aria-controls": "filter-organization"})
    assert org_type_button is not None
    assert org_type_button.get("aria-expanded") == "true"
    assert (
        org_type_button.find("span", class_="filter-accordion__active-indicator")
        is not None
    )

    keyword_button = soup.find("button", {"aria-controls": "filter-keywords"})
    assert keyword_button is not None
    assert keyword_button.get("aria-expanded") == "true"


def test_index_filter_sidebar_heading_and_expanded_defaults(db_client):
    """Filter sidebar is labeled; accordion sections are expanded without JS."""
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    search_heading = soup.find("h1", id="catalog-search-heading")
    assert search_heading is not None
    assert search_heading.get_text(strip=True) == "Search datasets"

    heading = soup.find("h2", class_="filter-sidebar__heading")
    assert heading is not None
    assert heading.get_text(strip=True) == "Filters"

    panel = soup.find("aside", {"id": "filter-sidebar-panel"})
    assert panel is not None
    assert panel.has_attr("hidden")

    toggle_all = soup.find("button", {"id": "filter-toggle-all"})
    assert toggle_all is not None
    assert toggle_all.get("aria-label") == "Collapse all filters"

    for section_id in (
        "filter-keywords",
        "filter-geography",
        "filter-publishers",
        "filter-spatial",
        "filter-organization",
        "filter-organization-autocomplete",
    ):
        section = soup.find("div", {"id": section_id})
        assert section is not None
        assert not section.has_attr("hidden")

        button = soup.find("button", {"aria-controls": section_id})
        assert button is not None
        assert button.get("aria-expanded") == "true"


def test_index_filter_sidebar_active_indicator_when_keyword_selected(db_client):
    """Active filters show an applied-value summary and remain usable without JS."""
    response = db_client.get("/?keyword=health")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    keyword_button = soup.find("button", {"aria-controls": "filter-keywords"})
    assert keyword_button is not None
    assert keyword_button.get("aria-expanded") == "true"
    indicator = keyword_button.find("span", class_="filter-accordion__active-indicator")
    assert indicator is not None
    assert indicator.get_text(strip=True) == "health"

    keyword_section = soup.find("div", {"id": "filter-keywords"})
    assert keyword_section is not None
    assert not keyword_section.has_attr("hidden")


def test_index_filter_sidebar_shows_clear_filters_when_active(db_client):
    response = db_client.get("/?keyword=health")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    clear_link = soup.find("a", class_="filter-sidebar__clear")
    assert clear_link is not None
    assert "keyword" not in clear_link.get("href", "")


def test_index_sort_control_in_results_not_sidebar(db_client):
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    sort_select = soup.find("select", {"id": "sort-select"})
    assert sort_select is not None
    assert sort_select.get("form") == "filter-form"
    assert sort_select.find_parent(class_="results-sort") is not None
    assert sort_select.find_parent(class_="filter-sidebar") is None


def test_index_active_organization_filter_expanded_in_html(db_client):
    """Active organization filters render expanded for no-JS access to controls."""
    response = db_client.get("/?org_slug=test-org")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    org_button = soup.find(
        "button", {"aria-controls": "filter-organization-autocomplete"}
    )
    assert org_button is not None
    assert org_button.get("aria-expanded") == "true"
    org_section = soup.find("div", {"id": "filter-organization-autocomplete"})
    assert org_section is not None
    assert not org_section.has_attr("hidden")


def test_index_filter_accordion_script_included(db_client):
    response = db_client.get("/")
    assert response.status_code == 200
    assert re.search(r"/js/filter_accordion\.[^/]+\.js(?:[?#\"']|$)", response.text)


def test_index_filter_mobile_trigger_and_toggle_script(db_client):
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    toggle_button = soup.find("button", {"id": "filter-mobile-toggle"})
    assert toggle_button is not None
    assert toggle_button.get("aria-controls") == "filter-sidebar-panel"
    assert "Show filters" in toggle_button.get_text()

    panel = soup.find("aside", {"id": "filter-sidebar-panel"})
    assert panel is not None
    assert panel.find(class_="filter-sidebar") is not None
    assert panel.has_attr("hidden")

    assert re.search(
        r"/js/filter_sidebar_toggle\.[^/]+\.js(?:[?#\"']|$)", response.text
    )
    assert "js/filter_sidebar_modal.js" not in response.text


def test_index_filter_panel_collapsed_when_filters_active(db_client):
    response = db_client.get("/?keyword=health")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    panel = soup.find("aside", {"id": "filter-sidebar-panel"})
    assert panel is not None
    assert panel.has_attr("hidden")

    toggle_button = soup.find("button", {"id": "filter-mobile-toggle"})
    assert toggle_button.get("aria-expanded") == "false"
    assert "Show filters" in toggle_button.get_text()
    assert toggle_button.find("span", class_="filter-mobile-trigger__badge") is not None


def test_index_filter_mobile_trigger_shows_active_badge(db_client):
    response = db_client.get("/?keyword=health")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    open_button = soup.find("button", {"id": "filter-mobile-toggle"})
    assert open_button is not None
    assert open_button.find("span", class_="filter-mobile-trigger__badge") is not None


def test_index_apply_filters_button_absent(db_client):
    """The Apply Filters button should not render on the homepage sidebar."""
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    apply_button = soup.find(
        "button", {"type": "submit"}, string=lambda s: s and "Apply Filters" in s
    )
    assert apply_button is None


def test_index_dataset_link_has_no_search_state(db_client, interface_with_dataset):
    # Search state stays on the results page, not the dataset link.
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test&results=7")
    # find a dataset link
    soup = BeautifulSoup(response.text, "html.parser")
    dataset_link = soup.find("li", class_="usa-collection__item").find(
        "a", href=lambda href: "/dataset/" in href
    )
    assert "?" not in dataset_link.get("href")
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(dataset_link.get("href"))
    soup = BeautifulSoup(response.text, "html.parser")
    return_link = soup.find("a", class_="return-link")
    assert return_link is not None
    assert return_link.has_attr("hidden")
    assert not return_link.has_attr("href")


def test_header_exists(db_client):
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    # check for usa banner
    usa_banner = soup.find("section", class_="usa-banner")
    assert usa_banner is not None

    nav_bar = soup.find("div", class_="usa-navbar")
    assert nav_bar is not None

    nav_parts = soup.find_all("li", class_="usa-nav__primary-item")
    assert len(nav_parts) == 5


def test_footer_exists(db_client):
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")

    site_footer = soup.find("footer")
    assert site_footer is not None

    datagov_footer = soup.find("div", class_="footer-section-bottom")
    assert datagov_footer is not None

    footer_nav = soup.find(
        "nav", id="menu-footer", attrs={"aria-label": "Footer navigation"}
    )
    assert footer_nav is not None
    github_button = footer_nav.find("a", class_="github-button")
    assert github_button is not None
    assert github_button.find_parent("ul") is None

    gsa_footer = soup.find("div", class_="usa-identifier")
    assert gsa_footer is not None


def test_contact_widget_is_in_landmark(db_client):
    response = db_client.get("/")
    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    contact_landmark = soup.find(
        "aside", id="contact-widget", attrs={"aria-label": "Contact and feedback"}
    )
    assert contact_landmark is not None
    feedback_button = contact_landmark.find("button", id="contact-widget-button")
    assert feedback_button is not None


class TestKeywordSearch:
    """Test keyword search functionality on index page."""

    def test_single_keyword_filter_shows_matching_datasets(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        """Test filtering by a single keyword returns matching datasets."""
        dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
        for i in range(2):
            dataset_dict["id"] = str(i)
            dataset_dict["slug"] = f"test-{i}"
            dataset_dict["dcat"]["title"] = f"test-{i}"
            dataset_dict["dcat"]["keyword"] = ["health", "education"]
            add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
        interface_with_dataset.db.commit()

        # Index datasets in OpenSearch
        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))
        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?keyword=health")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        # Verify at least one dataset is returned
        dataset_items = soup.find_all("li", class_="usa-collection__item")
        assert len(dataset_items) > 0

    def test_multiple_keywords_filter_shows_matching_datasets(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        """Test filtering by multiple keywords returns datasets with all keywords."""
        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?keyword=health&keyword=education")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        results_text = soup.find("p", class_="text-base-dark")
        assert results_text is not None

        # Verify at least one dataset is returned
        dataset_items = soup.find_all("li", class_="usa-collection__item")
        assert len(dataset_items) > 0

    def test_nonexistent_keyword_returns_no_results(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        """Test that filtering by a non-existent keyword returns no results."""
        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?keyword=nonexistentkeyword")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        # Check for no results message
        no_results_alert = soup.find(id="no-datasets-alert")
        assert no_results_alert is not None
        assert "Found" in no_results_alert.text and "0" in no_results_alert.text
        # Expanded geography panel should still exist so pencil button can open it.
        geography_panel = soup.find(id="geography-map-expanded-panel")
        assert geography_panel is not None


class TestPublisherSearch:
    """Test publisher filter functionality on index page."""

    def test_publisher_filter_shows_matching_datasets(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()

        dataset_dict["id"] = "publisher-alpha"
        dataset_dict["slug"] = "publisher-alpha"
        dataset_dict["dcat"] = {
            "title": "Alpha Publisher Dataset",
            "description": "Dataset from Alpha publisher",
            "publisher": {"name": "Agency Alpha"},
            "distribution": [],
        }
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)

        dataset_dict["id"] = "publisher-beta"
        dataset_dict["slug"] = "publisher-beta"
        dataset_dict["dcat"] = {
            "title": "Beta Publisher Dataset",
            "description": "Dataset from Beta publisher",
            "publisher": {"name": "Agency Beta"},
            "distribution": [],
        }
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
        interface_with_dataset.db.commit()

        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?publisher=Agency Alpha")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        titles = [
            item.get_text(" ", strip=True)
            for item in soup.select(".usa-collection__heading")
        ]

        assert any("Alpha Publisher Dataset" in title for title in titles)
        assert not any("Beta Publisher Dataset" in title for title in titles)


class TestOrganizationTypeSearch:
    """Test organization type filter functionality on index page."""

    def test_org_type_filter_shows_matching_datasets(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        interface_with_dataset.db.add(
            Organization(
                id="org-city-test",
                name="City Test Org",
                slug="city-test-org",
                organization_type="City Government",
            )
        )
        interface_with_dataset.db.add(
            Organization(
                id="org-state-test",
                name="State Test Org",
                slug="state-test-org",
                organization_type="State Government",
            )
        )

        dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()

        dataset_dict["id"] = "city-type-dataset"
        dataset_dict["slug"] = "city-type-dataset"
        dataset_dict["organization_id"] = "org-city-test"
        dataset_dict["dcat"] = {
            "title": "City Type Dataset",
            "description": "Dataset from a city government organization",
            "publisher": {"name": "City Agency"},
            "distribution": [],
        }
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)

        dataset_dict["id"] = "state-type-dataset"
        dataset_dict["slug"] = "state-type-dataset"
        dataset_dict["organization_id"] = "org-state-test"
        dataset_dict["dcat"] = {
            "title": "State Type Dataset",
            "description": "Dataset from a state government organization",
            "publisher": {"name": "State Agency"},
            "distribution": [],
        }
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
        interface_with_dataset.db.commit()

        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?org_type=City+Government")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        titles = [
            item.get_text(" ", strip=True)
            for item in soup.select(".usa-collection__heading")
        ]

        assert any("City Type Dataset" in title for title in titles)
        assert not any("State Type Dataset" in title for title in titles)


class TestGeospatialSearch:
    """Test geospatial search functionality on index page."""

    def test_geospatial_filter_shows_dcat_spatial_datasets(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        """
        Test that geospatial filter returns datasets with spatial data in DCAT.
        """
        # Add spatial data to test dataset
        ds = interface_with_dataset.get_dataset_by_slug("test")
        ds.dcat["spatial"] = "-90.155,27.155,-90.26,27.255"
        ds.translated_spatial = None
        interface_with_dataset.db.commit()

        # Index datasets in OpenSearch
        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?q=test&spatial_filter=geospatial")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        # Check that geospatial radio button is selected
        geo_radio = soup.find("input", {"id": "filter-spatial-geo"})
        assert geo_radio is not None
        assert "checked" in geo_radio.attrs

        # Verify results are displayed
        dataset_items = soup.find_all("li", class_="usa-collection__item")
        assert len(dataset_items) > 0

    def test_geospatial_filter_shows_translated_spatial_datasets(
        self, interface_with_dataset, db_client
    ):
        """
        Test that geospatial filter returns datasets with translated_geospatial
        """
        # translated_spatial data is already one test dataset
        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?q=test&spatial_filter=geospatial")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        # Check that geospatial radio button is selected
        geo_radio = soup.find("input", {"id": "filter-spatial-geo"})
        assert geo_radio is not None
        assert "checked" in geo_radio.attrs

        # Verify results are displayed
        dataset_items = soup.find_all("li", class_="usa-collection__item")
        assert len(dataset_items) > 0

    def test_non_geospatial_filter_shows_only_non_spatial_datasets(
        self, interface_with_dataset, db_client, opensearch_writer
    ):
        """Test that non-geospatial filter returns only datasets without spatial data."""
        # Ensure test dataset has no spatial data
        ds = interface_with_dataset.get_dataset_by_slug("test")
        ds.dcat.pop("spatial", None)
        ds.translated_spatial = None
        interface_with_dataset.db.commit()

        # Index datasets in OpenSearch
        opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

        with patch("app.routes.interface", interface_with_dataset):
            response = db_client.get("/?q=test&spatial_filter=non-geospatial")

        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")

        # Check that non-geospatial radio button is selected
        non_geo_radio = soup.find("input", {"id": "filter-spatial-non-geo"})
        assert non_geo_radio is not None
        assert "checked" in non_geo_radio.attrs

        # Verify results are displayed
        dataset_items = soup.find_all("li", class_="usa-collection__item")
        assert len(dataset_items) > 0


def test_htmx_load_more_preserves_filters(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that HTMX 'Show more results' button preserves all filter parameters."""
    # Create enough datasets to trigger pagination
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(30):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        dataset_dict["dcat"]["title"] = f"test-{i}"
        dataset_dict["dcat"]["keyword"] = ["health", "education"]
        dataset_dict["dcat"]["publisher"] = {"name": "Test Publisher"}
        dataset_dict["dcat"]["spatial"] = "-90.155,27.155,-90.26,27.255"
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()

    # Index datasets in OpenSearch
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        # Initial search with filters
        response = db_client.get(
            "/search",
            query_string={
                "q": "test",
                "per_page": "10",
                "org_type": "Federal Government",
                "keyword": "health",
                "publisher": "Test Publisher",
                "spatial_filter": "geospatial",
                "sort": "popularity",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # Find the "Show more results" button
    load_more_button = soup.find(
        "button", string=lambda s: s and "Show more results" in s
    )
    assert load_more_button is not None

    # Verify the button's hx-get URL contains all filter parameters
    hx_get_url = load_more_button.get("hx-get")
    assert hx_get_url is not None

    # Parse the URL to check query parameters
    parsed = urlparse(hx_get_url)
    params = parse_qs(parsed.query)

    assert params.get("q") == ["test"]
    assert params.get("org_type") == ["Federal Government"]
    assert params.get("keyword") == ["health"]
    assert params.get("publisher") == ["Test Publisher"]
    assert params.get("spatial_filter") == ["geospatial"]
    assert params.get("sort") == ["popularity"]
    assert "after" in params
    assert "results" in params

    # Verify the hx-push-url also preserves filters
    hx_push_url = load_more_button.get("hx-push-url")
    assert hx_push_url is not None

    parsed_push = urlparse(hx_push_url)
    push_params = parse_qs(parsed_push.query)

    assert push_params.get("q") == ["test"]
    assert push_params.get("org_type") == ["Federal Government"]
    assert push_params.get("keyword") == ["health"]
    assert push_params.get("publisher") == ["Test Publisher"]


def test_htmx_load_more_with_multiple_keywords(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that multiple keywords are preserved in the load more button."""
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(25):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        dataset_dict["dcat"] = {
            "title": f"test-{i}",
            "keyword": ["health", "education", "employment"],
        }
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()

    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search",
            query_string={
                "q": "test",
                "per_page": "10",
                "keyword": ["health", "education"],
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    load_more_button = soup.find(
        "button", string=lambda s: s and "Show more results" in s
    )
    assert load_more_button is not None

    hx_get_url = load_more_button.get("hx-get")
    parsed = urlparse(hx_get_url)
    params = parse_qs(parsed.query)

    # Verify both keywords are present
    assert set(params.get("keyword", [])) == {"health", "education"}


def test_htmx_load_more_with_multiple_org_types(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that multiple organization types are preserved in the load more button."""
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(25):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"test-{i}"
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()

    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search",
            query_string={
                "q": "test",
                "per_page": "10",
                "org_type": ["Federal Government", "State Government"],
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    load_more_button = soup.find(
        "button", string=lambda s: s and "Show more results" in s
    )
    assert load_more_button is not None

    hx_get_url = load_more_button.get("hx-get")
    parsed = urlparse(hx_get_url)
    params = parse_qs(parsed.query)

    # Verify both org types are present
    assert set(params.get("org_type", [])) == {"Federal Government", "State Government"}


def test_htmx_org_show_more_button_preserves_keywords_and_spatial_filter(
    interface_with_dataset, db_client, opensearch_writer
):
    """
    HTMX 'Show more' on /organization page must carry keywords
    and spatial_filter forward in the button URLs.
    """
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(25):
        dataset_dict["id"] = str(i)
        dataset_dict["slug"] = f"org-test-{i}"
        dataset_dict["dcat"] = {
            "title": f"org-test-{i}",
            "keyword": ["health", "education"],
            "spatial": "-90.155,27.155,-90.26,27.255",
        }
        add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)

    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/search",
            query_string={
                "org_slug": "test-org",
                "per_page": "10",
                "keyword": ["health", "education"],
                "spatial_filter": "geospatial",
                "sort": "popularity",
            },
            headers={"HX-Request": "true"},
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    load_more_button = soup.find(
        "button", string=lambda s: s and "Show more results" in s
    )
    # load more button should be present
    assert load_more_button is not None

    hx_get_url = load_more_button.get("hx-get")
    assert hx_get_url is not None
    params = parse_qs(urlparse(hx_get_url).query)

    # keywords must be forwarded, not dropped or set to empty string
    assert set(params.get("keyword", [])) == {
        "health",
        "education",
    }
    assert "" not in params.get("keyword", []), "Empty string keyword must not appear"

    # spatial_filter must be forwarded
    assert params.get("spatial_filter") == ["geospatial"]

    # hx-push-url should also carry keywords correctly
    hx_push_url = load_more_button.get("hx-push-url")
    assert hx_push_url is not None
    push_params = parse_qs(urlparse(hx_push_url).query)
    assert set(push_params.get("keyword", [])) == {"health", "education"}
    assert push_params.get("spatial_filter") == ["geospatial"]


def test_index_search_message_with_query_only(interface_with_dataset, db_client):
    """Test that search message displays query only when no filters are applied."""
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=climate")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    results_text = soup.find("p", class_="text-base-dark")
    assert results_text is not None
    text = results_text.get_text(strip=True)

    # Should show query in quotes with period, no "and filters"
    assert 'matching "climate".' in text
    assert "and filters" not in text


def test_index_search_message_with_query_and_filters(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that search message displays both query and filters when both are present."""
    # Add dataset with keywords for filtering
    from app.models import Dataset

    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    dataset_dict["id"] = "keyword-test"
    dataset_dict["slug"] = "keyword-test"
    dataset_dict["dcat"] = {
        "title": "Keyword Test",
        "description": "Test dataset with keywords",
        "keyword": ["health", "education"],
    }
    add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?q=test&keyword=health")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    results_text = soup.find("p", class_="text-base-dark")
    assert results_text is not None
    text = results_text.get_text(strip=True)

    # Should show query in quotes with "and filters"
    assert 'matching "test" and filters.' in text


def test_index_search_message_with_filters_only(
    interface_with_dataset, db_client, opensearch_writer
):
    """Test that search message displays filters only when no query is present."""
    # Add dataset with keywords for filtering
    from app.models import Dataset

    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    dataset_dict["id"] = "filter-only-test"
    dataset_dict["slug"] = "filter-only-test"
    dataset_dict["dcat"] = {
        "title": "Filter Only Test",
        "description": "Test dataset for filter-only search",
        "keyword": ["environment"],
    }
    add_dataset_with_harvest_record(interface_with_dataset, dataset_dict)
    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?keyword=environment")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    results_text = soup.find("p", class_="text-base-dark")
    assert results_text is not None
    text = results_text.get_text(strip=True)

    # Should show "filters" without quotes and without "and"
    assert "matching filters." in text
    # Should NOT contain quotes or "and"
    assert '"' not in text
    assert " and " not in text


def test_index_page_shows_advanced_search_tip_when_total_exceeds_10000(db_client):
    """Test that the advanced search tip appears when total results >= 10000."""
    mock_dataset = {
        "id": "mock-id",
        "slug": "mock-slug",
        "dcat": {
            "title": "Mock Dataset",
            "description": "Mock description",
            "distribution": [],
        },
        "organization": {
            "id": "org-id",
            "slug": "test-org",
            "name": "Test Org",
            "organization_type": "Federal Government",
        },
        "popularity": 42,
    }

    # Mock interface to return 10000+ results
    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=10000,  # Exactly at threshold
        results=[mock_dataset] * 20,  # Return some sample results
        search_after=None,
    )
    mock_interface.get_organizations.return_value = []
    mock_interface.total_datasets.return_value = 10000
    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/?q=climate")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # Check that the advanced search tip div exists
    tip_div = soup.find("div", class_="advanced-search-tip")
    assert tip_div is not None

    # Check for the tip title
    tip_title = tip_div.find("div", class_="advanced-search-tip__title")
    assert tip_title is not None
    assert "Search Tips" in tip_title.get_text()

    # Check for the tip text content
    tip_text = tip_div.find("p", class_="advanced-search-tip__text")
    assert tip_text is not None


def test_index_collection(interface_with_dataset, db_client):
    """
    focuses primarily on the general look of things (e.g. the collection card, search title,
    children, counts )
    """

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(
            "/?collection=https://subdomain.domain/parent/example.shp.iso.xml"
        )

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # check to see that we're in a collection
    collection_heading = soup.select_one("#catalog-search-heading")
    assert collection_heading is not None
    assert collection_heading.text == "Search datasets in collection"

    # assertions on the collection card itself
    collection_card = soup.select_one("div.collection-card")
    assert collection_card is not None

    # this record has no parent_identifier of its own, so the badge (which
    # would otherwise link back to the record itself) must not render
    collection_card_view_badge = collection_card.select_one(
        "span.collection-card__badge"
    )
    assert collection_card_view_badge is None

    collection_card_title = collection_card.select_one("h2.collection-card__title")
    assert collection_card_title is not None
    assert collection_card_title.text == "Parent Harvest Record"

    collection_card_view_metadata = collection_card.select_one(
        "a.collection-card__metadata-link"
    )
    assert collection_card_view_metadata is not None
    assert collection_card_view_metadata["href"] == "/dataset/parent-harvest-record"

    collection_card_desc = collection_card.select_one("p.collection-card__description")
    assert collection_card_desc is not None
    assert (
        collection_card_desc.text
        == "National statistics on access to health food resources"
    )

    collection_card_footer = collection_card.select_one("div.collection-card__footer")
    assert collection_card_footer is not None

    # both formats and collection count elements are there
    collection_card_footer_elms = collection_card_footer.find_all(recursive=False)
    assert len(collection_card_footer_elms) == 2

    # collection counts
    assert (
        collection_card_footer_elms[1].text.strip() == "3 datasets in this collection"
    )

    # metrics (e.g. search relevance, view count, published on)
    collection_card_metrics = collection_card.select_one("div.collection-card__metrics")
    assert collection_card_metrics is not None

    # search relevance is not deterministic so just checking the beginning of the str
    assert (
        collection_card_metrics.select_one("small.text-base-dark")
        .text.strip()
        .startswith("Search relevance")
    )

    # collection count without query
    collection_count = soup.select_one("div.usa-prose p.text-base-dark")
    assert collection_count is not None

    # the number "1" and the text are in different elements so there's
    # an awkward space between them
    assert (
        re.sub(r"[\r\n]+", "", collection_count.text.strip())
        == "3                    datasets in this collection"
    )

    collection_datasets = soup.select("li.organization-datasets__item")
    assert collection_datasets is not None
    assert len(collection_datasets) == 3


def test_index_collection_count_exceeds_page_size(
    interface_with_dataset, db_client, opensearch_writer
):
    collection_id = "https://subdomain.domain/parent/example.shp.iso.xml"
    dataset_dict = interface_with_dataset.db.query(Dataset).first().to_dict()
    for i in range(22):
        dataset_dict["id"] = f"collection-child-{i}"
        dataset_dict["slug"] = f"collection-child-{i}"
        dataset_dict["dcat"] = {
            "title": f"collection-child-{i}",
            "identifier": f"collection-child-{i}",
        }
        add_dataset_with_harvest_record(
            interface_with_dataset, dataset_dict, parent_identifier=collection_id
        )
    interface_with_dataset.db.commit()
    opensearch_writer.index_datasets(interface_with_dataset.db.query(Dataset))

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/", query_string={"collection": collection_id})

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    card_count = soup.select_one("span.collection-card__dataset-count")
    assert card_count.text.strip() == "25 datasets in this collection"

    header_count = soup.select_one("div.usa-prose p.text-base-dark")
    assert " ".join(header_count.text.split()) == "25 datasets in this collection"


def test_index_collection_count_uses_thousands_separator(
    interface_with_dataset, db_client
):
    collection_id = "https://subdomain.domain/parent/example.shp.iso.xml"
    search_datasets = interface_with_dataset.search_datasets

    def search_with_large_total(*args, **kwargs):
        result = search_datasets(*args, **kwargs)
        result.total = 6360
        return result

    with (
        patch("app.routes.interface", interface_with_dataset),
        patch.object(
            interface_with_dataset,
            "search_datasets",
            side_effect=search_with_large_total,
        ),
    ):
        response = db_client.get("/", query_string={"collection": collection_id})

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    card_count = soup.select_one("span.collection-card__dataset-count")
    assert card_count.text.strip() == "6,360 datasets in this collection"

    header_count = soup.select_one("div.usa-prose p.text-base-dark")
    assert " ".join(header_count.text.split()) == "6,360 datasets in this collection"


def test_index_collection_root_without_ispartof(interface_with_dataset, db_client):
    """A collection root (data_service/data_series) has no dcat.isPartOf of its own,
    i.e. it doesn't belong to a further parent collection, so the collection card
    should not render a "View Collection" badge (there's nothing else to link to).
    """
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/?collection=https://example.gov/services/climate")

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    collection_card = soup.select_one("div.collection-card")
    assert collection_card is not None

    collection_card_view_badge = collection_card.select_one(
        "span.collection-card__badge"
    )
    assert collection_card_view_badge is None


def test_index_collection_query(interface_with_dataset, db_client):
    # includes collection, tags/keywords, sort, orgs, spatial filter, and spatial within
    url = (
        "/?collection=https%3A%2F%2Fsubdomain.domain%2Fparent%2Fexample.shp.iso.xml"
        "&q=&sort=relevance&spatial_filter="
        "&spatial_geometry=%7B%22type%22%3A%22Polygon%22%2C%22coordinates%22%3A%5B%5B%5B-124.6393521791929%2C28.252679027131766%5D%2C%5B-69.87119275377944%2C28.252679027131766%5D%2C%5B-69.87119275377944%2C51.14446353815073%5D%2C%5B-124.6393521791929%2C51.14446353815073%5D%2C%5B-124.6393521791929%2C28.252679027131766%5D%5D%5D%7D"
        "&spatial_within=false&org_slug=test-org"
    )

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(url)

    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")

    # collection card is visible
    collection_card = soup.select_one("div.collection-card")
    assert collection_card is not None

    # children are present
    collection_datasets = soup.select("li.organization-datasets__item")
    assert collection_datasets is not None
    assert len(collection_datasets) == 1


class TestContextualKeywordSuggestions:
    def _make_mock_interface(
        self,
        contextual_keywords=None,
        contextual_orgs=None,
        contextual_publishers=None,
        top_organizations=None,
        search_total=100,
    ):
        """Build a mock interface with configurable contextual aggregations.

        Aggregations are embedded directly on the SearchResult returned by
        search_datasets, matching the route's use of include_aggregations=True.
        """
        mock = Mock()
        mock.search_datasets.return_value = SearchResult(
            total=search_total,
            results=[],
            search_after=None,
            aggregations={
                "keywords": contextual_keywords or [],
                "organizations": contextual_orgs or [],
                "publishers": contextual_publishers or [],
            },
        )
        mock.get_organizations.return_value = top_organizations or []
        mock.count_all_datasets_in_search.return_value = search_total
        mock.get_organization_by_slug.return_value = None
        return mock

    def _get_index(self, client, mock_interface, query_string=None):
        """GET the index page with a patched interface."""
        with patch("app.routes.interface", mock_interface):
            return client.get("/", query_string=query_string or {})

    def _parse_suggested_publishers(self, html: str) -> list[str]:
        """Extract suggested publisher text values from the response HTML."""
        soup = BeautifulSoup(html, "html.parser")
        container = soup.find(id="suggested-publishers")
        if not container:
            return []
        buttons = container.find_all("button", class_="tag-link--publisher")
        publishers = []
        for btn in buttons:
            count_span = btn.find("span", class_="tag-link__count")
            if count_span:
                count_span.decompose()
            publishers.append(btn.get_text(strip=True))
        return publishers

    def _parse_suggested_keywords(self, html: str) -> list[str]:
        """Extract suggested keyword text values from the response HTML."""
        soup = BeautifulSoup(html, "html.parser")
        container = soup.find(id="suggested-keywords")
        if not container:
            return []
        buttons = container.find_all("button", class_="tag-link--suggested")
        keywords = []
        for btn in buttons:
            count_span = btn.find("span", class_="tag-link__count")
            if count_span:
                count_span.decompose()
            keywords.append(btn.get_text(strip=True))
        return keywords

    def test_suggestions_shown_without_any_filters(
        self, db_client, sample_contextual_keywords
    ):
        """Confirm that suggestions are shown."""
        mock = self._make_mock_interface(contextual_keywords=sample_contextual_keywords)
        response = self._get_index(db_client, mock)
        assert response.status_code == 200
        suggested = self._parse_suggested_keywords(response.data.decode())
        assert "environment" in suggested
        assert "health" in suggested

    def test_suggestions_still_shown_when_keyword_is_selected(
        self, db_client, sample_contextual_keywords
    ):
        """Chips still appear even with an active keyword."""
        mock = self._make_mock_interface(contextual_keywords=sample_contextual_keywords)
        response = self._get_index(db_client, mock, query_string={"keyword": "health"})
        assert response.status_code == 200
        suggested = self._parse_suggested_keywords(response.data.decode())
        assert len(suggested) > 0

    def test_selected_keyword_excluded_from_suggestions(
        self, db_client, sample_contextual_keywords
    ):
        """Confirm that selected keyword is not in suggestion."""
        mock = self._make_mock_interface(contextual_keywords=sample_contextual_keywords)
        response = self._get_index(db_client, mock, query_string={"keyword": "health"})
        suggested = self._parse_suggested_keywords(response.data.decode())
        assert "health" not in suggested
        assert "environment" in suggested

    def test_selected_keyword_exclusion_is_case_insensitive(self, db_client):
        """Selected keywords should exclude differently cased aggregation buckets."""
        mock = self._make_mock_interface(
            contextual_keywords=[
                {"keyword": "Health", "count": 10},
                {"keyword": "environment", "count": 5},
            ]
        )
        response = self._get_index(db_client, mock, query_string={"keyword": "health"})
        suggested = self._parse_suggested_keywords(response.data.decode())
        assert suggested == ["environment"]

    def test_selected_publisher_exclusion_is_case_insensitive(self, db_client):
        """Selected publishers should exclude differently cased aggregation buckets."""
        mock = self._make_mock_interface(
            contextual_publishers=[
                {"name": "EPA", "count": 10},
                {"name": "NOAA", "count": 5},
            ]
        )
        response = self._get_index(db_client, mock, query_string={"publisher": "epa"})
        suggested = self._parse_suggested_publishers(response.data.decode())
        assert suggested == ["NOAA"]

    def test_max_ten_suggestions(self, db_client):
        """Confirm only 10 keywords appear."""
        many_keywords = [{"keyword": f"kw-{i}", "count": 100 - i} for i in range(20)]
        mock = self._make_mock_interface(contextual_keywords=many_keywords)
        response = self._get_index(db_client, mock)
        suggested = self._parse_suggested_keywords(response.data.decode())
        assert len(suggested) <= 10

    def test_malformed_keyword_aggregations_do_not_break_index(self, db_client):
        """Malformed aggregation rows should be ignored, not crash the page."""
        mock = self._make_mock_interface(
            contextual_keywords=[
                {"unexpected": "shape"},
                "not-a-dict",
                {"keyword": "environment", "count": 5},
            ]
        )
        response = self._get_index(db_client, mock)
        assert response.status_code == 200
        assert self._parse_suggested_keywords(response.data.decode()) == ["environment"]

    def test_suggestions_ordered_by_count_desc(
        self, db_client, sample_contextual_keywords
    ):
        """Test that the keywords are properly ordered."""
        mock = self._make_mock_interface(contextual_keywords=sample_contextual_keywords)
        response = self._get_index(db_client, mock)
        suggested = self._parse_suggested_keywords(response.data.decode())
        expected = [kw["keyword"] for kw in sample_contextual_keywords]
        assert suggested == expected


def test_dataset_detail_tag_links_point_to_keyword_search(
    interface_with_dataset, db_client
):
    """
    Each tag in the tags-section should be an anchor whose href
    is /?keyword=<keyword>.
    """
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/dataset/test")

    assert response.status_code == 200

    soup = BeautifulSoup(response.text, "html.parser")
    tags_section = soup.select_one(r"section.usa-section div.tablet\:grid-col-6")
    assert tags_section is not None

    tag_links = tags_section.find_all("a", class_="tag-link")
    assert len(tag_links) > 0

    # The fixture "test" dataset has keywords ["health", "education"]
    expected_keywords = {"Health", "health", "education"}
    found_keywords = set()

    for link in tag_links:
        href = link.get("href", "")
        parsed = urlparse(href)
        assert parsed.path == "/"
        qs = parse_qs(parsed.query)
        assert "keyword" in qs
        assert len(qs["keyword"]) == 1
        found_keywords.add(qs["keyword"][0])

    assert found_keywords == expected_keywords


def test_dataset_detail_includes_landing_page_in_template(
    interface_with_harvest_source, db_client, fixture_data
):
    from app.models import Dataset

    dataset_data = {
        "id": "test-landing-page-display",
        "slug": "test-landing-page-display",
        "dcat": {
            "title": "Test Dataset with Landing Page",
            "description": "Test dataset",
            "landingPage": "https://example.gov/dataset/landing",
            "contactPoint": {"fn": "Test", "hasEmail": "mailto:test@example.gov"},
        },
        "harvest_source_id": fixture_data["harvest_source"]["id"],
        "organization_id": fixture_data["organization"][0]["id"],
    }
    dataset = Dataset(**dataset_data)
    interface_with_harvest_source.db.add(dataset)
    interface_with_harvest_source.db.commit()

    with patch("app.routes.interface", interface_with_harvest_source):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200
    html = response.data.decode()

    assert "https://example.gov/dataset/landing" in html
    assert "Landing Page" in html


def test_dataset_detail_landing_page_string_format(
    interface_with_harvest_source, db_client, fixture_data
):
    from app.models import Dataset

    dataset_data = {
        "id": "test-landing-string",
        "slug": "test-landing-string",
        "dcat": {
            "title": "Test Dataset",
            "description": "Test",
            "landingPage": "https://example.gov/dataset",
            "contactPoint": {"fn": "Test", "hasEmail": "mailto:test@example.gov"},
        },
        "harvest_source_id": fixture_data["harvest_source"]["id"],
        "organization_id": fixture_data["organization"][0]["id"],
    }
    dataset = Dataset(**dataset_data)
    interface_with_harvest_source.db.add(dataset)
    interface_with_harvest_source.db.commit()

    with patch("app.routes.interface", interface_with_harvest_source):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Landing Page" in html
    assert "https://example.gov/dataset" in html


def test_dataset_detail_landing_page_without_distributions(
    interface_with_harvest_source, db_client, fixture_data
):
    from app.models import Dataset

    dataset_data = {
        "id": "test-landing-no-dist",
        "slug": "test-landing-no-dist",
        "dcat": {
            "title": "Test Dataset",
            "description": "Test",
            "landingPage": "https://example.gov/dataset",
            "contactPoint": {"fn": "Test", "hasEmail": "mailto:test@example.gov"},
        },
        "harvest_source_id": fixture_data["harvest_source"]["id"],
        "organization_id": fixture_data["organization"][0]["id"],
    }
    dataset = Dataset(**dataset_data)
    interface_with_harvest_source.db.add(dataset)
    interface_with_harvest_source.db.commit()

    with patch("app.routes.interface", interface_with_harvest_source):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200
    soup = BeautifulSoup(response.data, "html.parser")
    items = soup.select(".resources-list--main .resources-list__item")
    assert len(items) == 1
    assert "resources-list__item--landing-page" in items[0]["class"]
    assert "Resource 1" not in response.data.decode()
    assert "1 resource available" in soup.select_one(".resources-label").text


def test_dataset_detail_landing_page_object_format(
    interface_with_harvest_source, db_client, fixture_data
):
    from app.models import Dataset

    dataset_data = {
        "id": "test-landing-object",
        "slug": "test-landing-object",
        "dcat": {
            "title": "Test Dataset",
            "description": "Test",
            "landingPage": {
                "@type": "dcat:Resource",
                "@id": "https://example.gov/dataset-obj",
            },
            "contactPoint": {"fn": "Test", "hasEmail": "mailto:test@example.gov"},
        },
        "harvest_source_id": fixture_data["harvest_source"]["id"],
        "organization_id": fixture_data["organization"][0]["id"],
    }
    dataset = Dataset(**dataset_data)
    interface_with_harvest_source.db.add(dataset)
    interface_with_harvest_source.db.commit()

    with patch("app.routes.interface", interface_with_harvest_source):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Landing Page" in html
    assert "https://example.gov/dataset-obj" in html


def test_dataset_detail_landing_page_document_access_url_without_distributions(
    interface_with_harvest_source, db_client, fixture_data
):
    from app.models import Dataset

    dataset_data = {
        "id": "test-landing-document",
        "slug": "test-landing-document",
        "dcat": {
            "title": "Test Dataset",
            "description": "Test",
            "landingPage": {
                "@type": "Document",
                "accessURL": "https://example.gov/datasets/sample-dcat-3-0",
            },
            "contactPoint": {"fn": "Test", "hasEmail": "mailto:test@example.gov"},
        },
        "harvest_source_id": fixture_data["harvest_source"]["id"],
        "organization_id": fixture_data["organization"][0]["id"],
    }
    dataset = Dataset(**dataset_data)
    interface_with_harvest_source.db.add(dataset)
    interface_with_harvest_source.db.commit()

    with patch("app.routes.interface", interface_with_harvest_source):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200
    soup = BeautifulSoup(response.data, "html.parser")
    landing_page_link = soup.select_one(
        ".resources-list__item--landing-page .resources-list__actions a"
    )
    assert landing_page_link is not None
    assert landing_page_link["href"] == "https://example.gov/datasets/sample-dcat-3-0"


def test_dataset_detail_without_landing_page(interface_with_dataset, db_client):
    dataset = interface_with_dataset.get_dataset_by_slug("test")
    if "landingPage" in dataset.dcat:
        dataset.dcat.pop("landingPage")
    interface_with_dataset.db.commit()

    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200


def test_dataset_detail_landing_page_has_visit_page_button(
    interface_with_harvest_source, db_client, fixture_data
):
    from app.models import Dataset

    dataset_data = {
        "id": "test-landing-visit",
        "slug": "test-landing-visit",
        "dcat": {
            "title": "Test Dataset",
            "description": "Test",
            "landingPage": "https://example.gov/dataset",
            "contactPoint": {"fn": "Test", "hasEmail": "mailto:test@example.gov"},
        },
        "harvest_source_id": fixture_data["harvest_source"]["id"],
        "organization_id": fixture_data["organization"][0]["id"],
    }
    dataset = Dataset(**dataset_data)
    interface_with_harvest_source.db.add(dataset)
    interface_with_harvest_source.db.commit()

    with patch("app.routes.interface", interface_with_harvest_source):
        response = db_client.get(f"/dataset/{dataset.slug}")

    assert response.status_code == 200
    html = response.data.decode()

    assert "Visit Page" in html
    assert 'href="https://example.gov/dataset"' in html


def test_keywords_api_returns_all_when_no_search(db_client):
    """GET /api/keywords with no search param returns keywords unfiltered."""
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = [
        {"keyword": "earth science", "count": 5},
        {"keyword": "ocean", "count": 3},
    ]

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/keywords?size=10")

    assert response.status_code == 200
    data = response.get_json()
    keyword_values = [item["keyword"] for item in data["keywords"]]
    assert "earth science" in keyword_values
    assert "ocean" in keyword_values
    mock_interface.get_unique_keywords.assert_called_once_with(
        size=10, min_doc_count=1, search=None, keywords=None
    )


@pytest.mark.parametrize("size", ["0", "1001", "-1", "abc"])
def test_keywords_api_rejects_invalid_size(size):
    client = create_app("local").test_client()
    mock_interface = Mock()

    with patch("app.routes.interface", mock_interface):
        response = client.get(f"/api/keywords?size={size}")

    assert response.status_code == 422
    assert "size" in response.get_json()["detail"]["query"]
    mock_interface.get_unique_keywords.assert_not_called()


@pytest.mark.parametrize("size", [1, 1000])
def test_keywords_api_accepts_size_boundaries(size):
    client = create_app("local").test_client()
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = []

    with patch("app.routes.interface", mock_interface):
        response = client.get(f"/api/keywords?size={size}")

    assert response.status_code == 200
    assert response.get_json()["size"] == size
    mock_interface.get_unique_keywords.assert_called_once_with(
        size=size, min_doc_count=1, search=None, keywords=None
    )


def test_keywords_api_uses_default_size():
    client = create_app("local").test_client()
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = []

    with patch("app.routes.interface", mock_interface):
        response = client.get("/api/keywords")

    assert response.status_code == 200
    assert response.get_json()["size"] == 100
    mock_interface.get_unique_keywords.assert_called_once_with(
        size=100, min_doc_count=1, search=None, keywords=None
    )


@pytest.mark.parametrize("min_count,expected_count", [("abc", 1), ("-2", 1)])
def test_keywords_api_preserves_other_query_parameters(min_count, expected_count):
    client = create_app("local").test_client()
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = []

    with patch("app.routes.interface", mock_interface):
        response = client.get(
            "/api/keywords",
            query_string=[
                ("size", "10"),
                ("min_count", min_count),
                ("search", "earth"),
                ("keyword", "climate"),
                ("keyword", "water"),
            ],
        )

    assert response.status_code == 200
    mock_interface.get_unique_keywords.assert_called_once_with(
        size=10,
        min_doc_count=expected_count,
        search="earth",
        keywords=["climate", "water"],
    )


def test_keywords_api_passes_search_param_to_interface(db_client):
    """GET /api/keywords?search=... forwards the search value to the interface."""
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = [
        {"keyword": "earth science", "count": 5},
        {"keyword": "earth science > trees", "count": 2},
    ]

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/keywords?search=earth+science&size=10")

    assert response.status_code == 200
    data = response.get_json()
    keyword_values = [item["keyword"] for item in data["keywords"]]
    assert "earth science" in keyword_values
    assert "earth science > trees" in keyword_values
    mock_interface.get_unique_keywords.assert_called_once_with(
        size=10, min_doc_count=1, search="earth science", keywords=None
    )


def test_keywords_api_hides_internal_exception(db_client):
    mock_interface = Mock()
    mock_interface.get_unique_keywords.side_effect = Exception(
        "some internal error containing sensitive information"
    )

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/keywords?size=10")

    assert response.status_code == 500
    assert response.json == {
        "error": "Failed to fetch keywords",
        "message": internal_error_message(),
    }
    assert "some internal error containing sensitive information" not in response.text


# Tests for /code compliance index page (issue #6087)


def test_code_compliance_index_page_exists(db_client):
    """Test that /code page is accessible."""
    response = db_client.get("/code")
    assert response.status_code == 200


def test_code_page_displays_only_federal_orgs(db_client, interface_with_organization):
    """Test /code page shows only Federal Government organizations."""
    # Add federal org
    federal_org = Organization(
        id="federal-test",
        name="Federal Agency",
        slug="federal-agency",
        organization_type="Federal Government",
    )
    # Add non-federal org
    state_org = Organization(
        id="state-test",
        name="State Agency",
        slug="state-agency",
        organization_type="State Government",
    )
    interface_with_organization.db.add(federal_org)
    interface_with_organization.db.add(state_org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/code")

    html = response.data.decode()
    assert "Federal Agency" in html
    assert "State Agency" not in html


def test_code_page_displays_repo_url_as_link(db_client, interface_with_organization):
    """Test organization with repo URL displays as clickable link."""
    # GSA already exists in fixtures with code_repo_url, so we can just check it
    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/code")

    html = response.data.decode()
    assert 'href="https://github.com/GSA"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html


def test_code_page_displays_exempt_status(db_client, interface_with_organization):
    """Test organization with exempt flag displays 'Exempt'."""
    org = Organization(
        id="exempt-agency",
        name="Exempt Agency",
        slug="exempt-agency",
        organization_type="Federal Government",
        code_repo_exempt=True,
    )
    interface_with_organization.db.add(org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/code")

    html = response.data.decode()
    assert "Exempt" in html


def test_code_page_displays_not_reported_status(db_client, interface_with_organization):
    """Test organization without repo or exempt shows 'Not yet reported'."""
    org = Organization(
        id="unreported-agency",
        name="Unreported Agency",
        slug="unreported-agency",
        organization_type="Federal Government",
        code_repo_url=None,
        code_repo_exempt=False,
    )
    interface_with_organization.db.add(org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/code")

    html = response.data.decode()
    assert "Not yet reported" in html


def test_code_page_sorts_orgs_alphabetically(db_client, interface_with_organization):
    """Test organizations are sorted alphabetically by name."""
    orgs = [
        Organization(
            id="z",
            name="Zebra Agency",
            slug="z",
            organization_type="Federal Government",
        ),
        Organization(
            id="a",
            name="Alpha Agency",
            slug="a",
            organization_type="Federal Government",
        ),
        Organization(
            id="m",
            name="Middle Agency",
            slug="m",
            organization_type="Federal Government",
        ),
    ]
    for org in orgs:
        interface_with_organization.db.add(org)
    interface_with_organization.db.commit()

    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/code")

    html = response.data.decode()
    # Check that Alpha appears before Middle which appears before Zebra
    alpha_pos = html.index("Alpha Agency")
    middle_pos = html.index("Middle Agency")
    zebra_pos = html.index("Zebra Agency")
    assert alpha_pos < middle_pos < zebra_pos


def test_code_page_links_to_org_detail_pages(db_client, interface_with_organization):
    """Test organization names link to their detail pages."""
    # GSA already exists in fixtures, so we can just check it
    with patch("app.routes.interface", interface_with_organization):
        response = db_client.get("/code")

    soup = BeautifulSoup(response.data.decode(), "html.parser")
    org_link = soup.find("a", href="/organization/gsa")
    assert org_link is not None
    assert "General Services Administration" in org_link.text


def test_code_page_includes_share_it_act_context(db_client):
    """Test page includes explanation about SHARE IT Act."""
    response = db_client.get("/code")
    html = response.data.decode()
    assert "SHARE IT Act" in html or "Federal Agency Source Code Repositories" in html


def test_keywords_api_passes_selected_keywords_to_interface(db_client):
    """Selected keywords should narrow autocomplete suggestions to compatible terms."""
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = [
        {"keyword": "volunteering", "count": 8},
    ]

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/keywords?search=vol&size=10&keyword=census")

    assert response.status_code == 200
    data = response.get_json()
    assert data["keywords"] == [{"keyword": "volunteering", "count": 8}]
    mock_interface.get_unique_keywords.assert_called_once_with(
        size=10,
        min_doc_count=1,
        search="vol",
        keywords=["census"],
    )


def test_keywords_api_returns_200_with_empty_results(db_client):
    """GET /api/keywords returns 200 with empty results when no keywords match."""
    mock_interface = Mock()
    mock_interface.get_unique_keywords.return_value = []

    with patch("app.routes.interface", mock_interface):
        response = db_client.get("/api/keywords?keyword=census&keyword=volunteer")

    assert response.status_code == 200
    data = response.get_json()

    assert data["keywords"] == []
    assert data["total"] == 0

    mock_interface.get_unique_keywords.assert_called_once_with(
        size=100,
        min_doc_count=1,
        search=None,
        keywords=["census", "volunteer"],
    )


def test_db_retry_retries_transient_serialization_failure(monkeypatch):
    attempts = {"count": 0, "sleep_calls": []}
    mock_db = Mock()
    interface = CatalogDBInterface(session=mock_db)

    def fake_sleep(seconds):
        attempts["sleep_calls"].append(seconds)

    def action():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OperationalError(
                "SELECT 1",
                {},
                SerializationFailure("transient db failure"),
            )
        return "success"

    monkeypatch.setattr("app.database.interface.time.sleep", fake_sleep)

    assert interface._run_with_db_retry(action, action_name="test action") == "success"
    assert attempts["count"] == 2
    assert attempts["sleep_calls"] == [DB_SERIALIZATION_RETRY_DELAY_SECONDS] * (2**0)
    mock_db.rollback.assert_called_once_with()


def test_db_retry_logs_and_returns_none_after_max_attempts(monkeypatch):
    sleep_calls = []
    mock_db = Mock()
    interface = CatalogDBInterface(session=mock_db)

    def fake_sleep(seconds):
        sleep_calls.append(seconds)

    def action():
        raise OperationalError(
            "SELECT 1",
            {},
            SerializationFailure("persistent db failure"),
        )

    monkeypatch.setattr("app.database.interface.time.sleep", fake_sleep)

    assert interface._run_with_db_retry(action, action_name="test action") is None

    assert mock_db.rollback.call_count == DB_SERIALIZATION_RETRY_ATTEMPTS
    assert len(sleep_calls) == DB_SERIALIZATION_RETRY_ATTEMPTS - 1


def test_db_retry_does_not_retry_unrelated_operational_errors(monkeypatch):
    attempts = {"count": 0}
    mock_db = Mock()
    interface = CatalogDBInterface(session=mock_db)

    def fake_sleep(seconds):
        pytest.fail("sleep should not be called for non-serialization errors")

    def action():
        attempts["count"] += 1
        raise OperationalError(
            "SELECT 1",
            {},
            Exception("FATAL: remaining connection slots are reserved"),
        )

    monkeypatch.setattr("app.database.interface.time.sleep", fake_sleep)

    assert interface._run_with_db_retry(action, action_name="test action") is None

    assert attempts["count"] == 1
    mock_db.rollback.assert_not_called()


def test_search_api_distance_sort_without_spatial_geometry_returns_400(db_client):
    """Test that distance sort without spatial_geometry returns 400 error."""
    response = db_client.get("/search?sort=distance")

    assert response.status_code == 400
    data = response.get_json()
    assert "error" in data
    assert "message" in data
    assert "spatial reference point" in data["message"].lower()
    assert "spatial_geometry" in data["message"]


@pytest.mark.parametrize("form_type", ["default", "feedback", "usagov"])
@pytest.mark.parametrize("htmx", [False, True])
@pytest.mark.parametrize("website", [None, ""])
def test_contact_submit_with_valid_data(db_client, caplog, form_type, htmx, website):
    """Empty or absent honeypots must not block legitimate submissions."""
    data = {
        "name": "John Doe",
        "email": "john@example.com",
        "subject": "Test subject",
        "message": "Test message with more details",
        "form_type": form_type,
    }
    if website is not None:
        data["website"] = website

    with patch("app.routes.send_email", return_value=True) as mock_send:
        response = db_client.post(
            "/contact-submit",
            data=data,
            headers={"HX-Request": "true"} if htmx else {},
            follow_redirects=True,
        )

    assert response.status_code == 200
    assert b"Thank you" in response.data
    mock_send.assert_called_once()
    assert "Submission blocked: honeypot" not in caplog.text


@pytest.mark.parametrize("form_type", ["default", "feedback", "usagov"])
@pytest.mark.parametrize("htmx", [False, True])
@pytest.mark.parametrize("website", ["https://spam.example", " "])
def test_contact_submit_blocks_honeypot(db_client, caplog, form_type, htmx, website):
    """Block before validation and log once without including submitted content."""
    with patch("app.routes.send_email") as mock_send:
        with caplog.at_level(logging.WARNING, logger="app.routes"):
            response = db_client.post(
                "/contact-submit",
                data={"website": website, "form_type": form_type},
                headers={"HX-Request": "true"} if htmx else {},
            )

    assert response.status_code == 302
    assert urlparse(response.location).path == "/"
    mock_send.assert_not_called()
    records = [record for record in caplog.records if record.name == "app.routes"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].getMessage() == "[CONTACT FORM] Submission blocked: honeypot"


def test_contact_honeypots_render_in_all_forms(db_client):
    soup = BeautifulSoup(db_client.get("/contact").data, "html.parser")
    fields = soup.select('input[name="website"]')
    assert len(fields) == 4
    ids = [field["id"] for field in fields]
    assert len(set(ids)) == 4
    for field in fields:
        assert len(soup.select(f'[id="{field["id"]}"]')) == 1
        assert field["type"] == "text"
        assert field["value"] == ""
        assert field["tabindex"] == "-1"
        assert field["autocomplete"] == "off"
        assert "required" not in field.attrs
        assert "disabled" not in field.attrs
        assert field.parent["aria-hidden"] == "true"
        assert "contact-form-honeypot" in field.parent["class"]
        assert field.parent.find("label", attrs={"for": field["id"]}) is not None


def test_contact_submit_requires_all_fields(db_client):
    """Test that contact form requires all fields."""
    response = db_client.post(
        "/contact-submit",
        data={
            "name": "John Doe",
            "email": "john@example.com",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"required" in response.data.lower()


def test_search_api_distance_sort_with_spatial_geometry_returns_200(db_client):
    """Test that distance sort with spatial_geometry works correctly."""
    geojson = {"type": "Point", "coordinates": [-77.0369, 38.9072]}
    encoded_geojson = quote(json.dumps(geojson))

    response = db_client.get(
        f"/search?sort=distance&spatial_geometry={encoded_geojson}"
    )

    assert response.status_code == 200
    data = response.get_json()
    assert "results" in data
    assert data.get("sort") == "distance"


def test_search_api_other_sorts_work_without_spatial_geometry(db_client):
    """Test that other sort options work without spatial_geometry."""
    for sort_option in ["relevance", "popularity", "last_harvested_date"]:
        response = db_client.get(f"/search?sort={sort_option}")

        assert response.status_code == 200
        data = response.get_json()
        assert "results" in data
        assert data.get("sort") == sort_option


def test_search_api_invalid_sort_falls_back_to_relevance(db_client):
    """Test that invalid sort values fall back to relevance (existing behavior)."""
    response = db_client.get("/search?sort=invalid_sort")

    assert response.status_code == 200
    data = response.get_json()
    assert "results" in data
    assert data.get("sort") == "relevance"


def test_homepage_distance_sort_without_spatial_geometry_returns_200(db_client):
    """Test that homepage (web UI) handles distance sort gracefully (no error)."""
    response = db_client.get("/?sort=distance")

    assert response.status_code == 200
    assert b"<!DOCTYPE html>" in response.data or b"<html" in response.data


def test_contact_submit_validates_email_format(db_client):
    """Test that contact form validates email format."""
    response = db_client.post(
        "/contact-submit",
        data={
            "name": "John Doe",
            "email": "invalid-email",
            "subject": "Test",
            "message": "Test message with more details",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"valid email" in response.data.lower()


def test_contact_submit_validates_message_length(db_client):
    """Test that contact form validates minimum message length."""
    response = db_client.post(
        "/contact-submit",
        data={
            "name": "John Doe",
            "email": "john@example.com",
            "subject": "Test",
            "message": "Short",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"at least 10 characters" in response.data.lower()


def test_contact_submit_handles_send_failure(db_client):
    """Test that contact form handles email sending failures gracefully."""
    with patch("app.routes.send_email") as mock_send:
        mock_send.return_value = False

        response = db_client.post(
            "/contact-submit",
            data={
                "name": "John Doe",
                "email": "john@example.com",
                "subject": "Test",
                "message": "Test message with more details",
            },
            follow_redirects=True,
        )

        assert response.status_code == 200
        assert b"error" in response.data.lower()


def test_contact_submit_with_attachments(db_client):
    """Test contact form submission with file attachments."""
    from io import BytesIO

    with patch("app.routes.send_email") as mock_send:
        mock_send.return_value = True

        data = {
            "name": "John Doe",
            "email": "john@example.com",
            "subject": "Test with attachment",
            "message": "Test message with attachment",
            "form_type": "feedback",
        }

        file1 = (BytesIO(b"test file content"), "test.pdf")
        data["attachments"] = file1

        response = db_client.post(
            "/contact-submit",
            data=data,
            content_type="multipart/form-data",
            follow_redirects=True,
        )

        assert response.status_code == 200
        assert b"Thank you" in response.data
        mock_send.assert_called_once()


def test_contact_submit_validates_max_attachments(db_client):
    """Test that contact form enforces maximum attachment limit."""
    from io import BytesIO

    data = {
        "name": "John Doe",
        "email": "john@example.com",
        "subject": "Test",
        "message": "Test message with too many files",
    }

    files = [(BytesIO(b"content"), f"test{i}.pdf") for i in range(6)]
    data["attachments"] = files

    response = db_client.post(
        "/contact-submit",
        data=data,
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"up to 5 files" in response.data.lower()


def test_contact_submit_htmx_request(db_client):
    """Test that contact form returns alert component for HTMX requests."""
    with patch("app.routes.send_email") as mock_send:
        mock_send.return_value = True

        response = db_client.post(
            "/contact-submit",
            data={
                "name": "John Doe",
                "email": "john@example.com",
                "subject": "Test",
                "message": "Test message with more details",
            },
            headers={"HX-Request": "true"},
        )

        assert response.status_code == 200
        assert b"contact-alert" in response.data or b"Thank you" in response.data


def test_contact_submit_rate_limiting(db_client):
    """Test that contact form enforces rate limiting (5 per hour)."""
    with patch("app.routes.send_email") as mock_send:
        mock_send.return_value = True

        # Submit 5 times - all should succeed
        for i in range(5):
            response = db_client.post(
                "/contact-submit",
                data={
                    "name": f"Test User {i}",
                    "email": "test@example.com",
                    "subject": "Test",
                    "message": "Test message with more details",
                },
                follow_redirects=False,
            )
            # Should redirect (302) or succeed (200) for first 5
            assert response.status_code in [200, 302], f"Request {i+1} failed"

        # 6th request should be rate limited
        response = db_client.post(
            "/contact-submit",
            data={
                "name": "Test User 6",
                "email": "test@example.com",
                "subject": "Test",
                "message": "Test message with more details",
            },
            follow_redirects=False,
        )
        assert (
            response.status_code == 429
        ), "Rate limiting did not trigger on 6th request"


def test_contact_submit_rate_limiting_with_proxy(db_client):
    """Test that rate limiting works correctly with X-Forwarded-For headers from proxy."""
    with patch("app.routes.send_email") as mock_send:
        mock_send.return_value = True

        # Simulate requests from client IP 1.2.3.4 through proxy
        # X-Forwarded-For header simulates cloud.gov router + nginx proxy chain
        for i in range(5):
            response = db_client.post(
                "/contact-submit",
                data={
                    "name": f"User {i}",
                    "email": "test@example.com",
                    "subject": "Test",
                    "message": "Test message with more details",
                },
                headers={"X-Forwarded-For": "1.2.3.4, cloudfront-ip, internal-ip"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
                follow_redirects=False,
            )
            assert response.status_code in [200, 302], f"Request {i+1} failed"

        # 6th request from same client IP should be rate limited
        response = db_client.post(
            "/contact-submit",
            data={
                "name": "User 6",
                "email": "test@example.com",
                "subject": "Test",
                "message": "Test message with more details",
            },
            headers={"X-Forwarded-For": "1.2.3.4, cloudfront-ip, internal-ip"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
            follow_redirects=False,
        )
        assert response.status_code == 429, "Rate limiting failed with proxy headers"

        # But a request from a different client IP should succeed
        response = db_client.post(
            "/contact-submit",
            data={
                "name": "Different User",
                "email": "test2@example.com",
                "subject": "Test",
                "message": "Test message with more details",
            },
            headers={"X-Forwarded-For": "5.6.7.8"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
            follow_redirects=False,
        )
        assert response.status_code in [
            200,
            302,
        ], "Different client IP should not be rate limited"


def test_contact_submit_sets_reply_to_header(db_client):
    """Test that contact form sets Reply-To header to submitter's email."""
    with patch("app.routes.send_email") as mock_send:
        mock_send.return_value = True

        submitter_email = "submitter@example.com"
        response = db_client.post(
            "/contact-submit",
            data={
                "name": "Test User",
                "email": submitter_email,
                "subject": "Test Subject",
                "message": "Test message with more details",
            },
            follow_redirects=True,
        )

        assert response.status_code == 200
        assert b"Thank you" in response.data

        # Verify send_email was called with reply_to set to submitter's email
        mock_send.assert_called_once()
        call_args = mock_send.call_args
        assert call_args.kwargs["reply_to"] == submitter_email


def test_contact_submit_413_error_with_htmx(db_client):
    """Test that 413 error handler returns alert component for HTMX requests."""
    from werkzeug.exceptions import RequestEntityTooLarge

    # Simulate a 413 error with HTMX header
    with db_client.application.test_request_context(
        "/contact-submit", method="POST", headers={"HX-Request": "true"}
    ):
        # Trigger the error handler by calling handle_http_exception
        try:
            raise RequestEntityTooLarge()
        except RequestEntityTooLarge as e:
            response = db_client.application.handle_http_exception(e)

            # Should return alert component HTML (response can be string or Response object)
            response_str = (
                response if isinstance(response, str) else response.data.decode()
            )
            assert "contact-alert" in response_str or "Upload too large" in response_str
            # Should NOT be a redirect
            if hasattr(response, "status_code"):
                assert response.status_code != 302


def test_contact_submit_413_error_without_htmx(db_client):
    """Test that 413 error handler redirects for non-HTMX requests."""
    from werkzeug.exceptions import RequestEntityTooLarge

    # Simulate a 413 error without HTMX header
    with db_client.application.test_request_context("/contact-submit", method="POST"):
        # Trigger the error handler
        try:
            raise RequestEntityTooLarge()
        except RequestEntityTooLarge as e:
            response = db_client.application.handle_http_exception(e)

            # Should be a redirect response
            assert response.status_code == 302
            assert "/contact" in response.location


def test_api_v1_search_exists(db_client):
    """Test /api/v1/search route exists and returns JSON."""
    response = db_client.get("/api/v1/search?q=test")
    assert response.status_code == 200
    assert response.content_type == "application/json"
    data = response.get_json()
    assert "results" in data


def test_api_v1_dataset_detail_exists(db_client):
    """Test /api/v1/dataset/<slug_or_id> route exists."""
    response = db_client.get("/api/v1/dataset/test-dataset-slug")
    assert response.status_code in [200, 404]
    assert response.content_type == "application/json"


def test_api_v1_organizations_exists(db_client):
    """Test /api/v1/organizations route exists."""
    response = db_client.get("/api/v1/organizations")
    assert response.status_code == 200
    assert response.content_type == "application/json"
    data = response.get_json()
    assert "organizations" in data


def test_api_v1_publishers_exists(db_client):
    """Test /api/v1/publishers route exists."""
    response = db_client.get("/api/v1/publishers")
    assert response.status_code == 200
    assert response.content_type == "application/json"
    data = response.get_json()
    assert "publishers" in data


def test_api_v1_keywords_exists(db_client):
    """Test /api/v1/keywords route exists."""
    response = db_client.get("/api/v1/keywords")
    assert response.status_code == 200
    assert response.content_type == "application/json"
    data = response.get_json()
    assert "keywords" in data


def test_api_v1_locations_search_exists(db_client):
    """Test /api/v1/locations/search route exists."""
    response = db_client.get("/api/v1/locations/search?q=test")
    assert response.status_code == 200
    assert response.content_type == "application/json"
    data = response.get_json()
    assert "locations" in data


def test_api_v1_location_detail_exists(db_client):
    """Test /api/v1/location/<id> route exists."""
    response = db_client.get("/api/v1/location/123")
    assert response.status_code in [200, 404]
    assert response.content_type == "application/json"


def test_api_v1_opensearch_health_exists(db_client):
    """Test /api/v1/opensearch/health route exists."""
    response = db_client.get("/api/v1/opensearch/health")
    assert response.status_code == 200
    assert response.content_type == "application/json"
    data = response.get_json()
    assert "status" in data


def test_api_v1_stats_exists(db_client):
    """Test /api/v1/stats route exists."""
    response = db_client.get("/api/v1/stats")
    assert response.status_code == 200
    assert response.content_type == "application/json"


def test_api_v1_harvest_record_detail_exists(db_client):
    """Test /api/v1/harvest_record/<id> route exists."""
    response = db_client.get("/api/v1/harvest_record/test-record-id")
    assert response.status_code in [200, 404]
    assert response.content_type == "application/json"


def test_api_v1_harvest_record_raw_exists(db_client):
    """Test /api/v1/harvest_record/<id>/raw route exists."""
    response = db_client.get("/api/v1/harvest_record/test-record-id/raw")
    assert response.status_code in [200, 404]
    assert response.content_type == "application/json"


def test_api_v1_harvest_record_transformed_exists(db_client):
    """Test /api/v1/harvest_record/<id>/transformed route exists."""
    response = db_client.get("/api/v1/harvest_record/test-record-id/transformed")
    assert response.status_code in [200, 404]
    assert response.content_type == "application/json"


def test_backward_compatibility_api_routes(db_client):
    """Test existing /api/* routes still work."""
    routes = [
        "/api/organizations",
        "/api/publishers",
        "/api/keywords",
        "/api/locations/search?q=test",
        "/api/opensearch/health",
        "/api/stats",
    ]
    for route in routes:
        response = db_client.get(route)
        assert response.status_code == 200
        assert response.content_type == "application/json"


def test_backward_compatibility_search_route(db_client):
    """Test existing /search route still works."""
    response = db_client.get("/search?q=test")
    assert response.status_code == 200
    assert response.content_type == "application/json"


def test_harvest_record_backward_compatibility(
    interface_with_harvest_record, db_client
):
    """Test /harvest_record/<id> still works as before (returns JSON, not redirect)."""
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/harvest_record/{HARVEST_RECORD_ID}")

    harvest_record = interface_with_harvest_record.get_harvest_record(HARVEST_RECORD_ID)
    assert response.status_code == 200
    assert response.content_type == "application/json"
    response_dict = json.loads(response.get_data())
    assert response_dict["action"] == harvest_record.action


def test_harvest_record_raw_backward_compatibility(
    interface_with_harvest_record, db_client
):
    """Test /harvest_record/<id>/raw still works as before (returns data, not redirect)."""
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/harvest_record/{HARVEST_RECORD_ID}/raw")

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert response.get_data(as_text=True) == '{\n  "title": "test dataset"\n}'


def test_harvest_record_transformed_backward_compatibility(
    interface_with_harvest_record, db_client
):
    """Test /harvest_record/<id>/transformed still works as before (returns JSON, not redirect)."""
    with patch("app.routes.interface", interface_with_harvest_record):
        response = db_client.get(f"/harvest_record/{HARVEST_RECORD_ID}/transformed")

    assert response.status_code == 200
    assert response.content_type == "application/json"


def _script_index(soup, filename):
    sources = [script.get("src", "") for script in soup.find_all("script")]
    index = next(
        (index for index, src in enumerate(sources) if f"/js/{filename}." in src),
        None,
    )
    assert index is not None, f"{filename}.js is not loaded"
    return index


def _assert_base_autocomplete_loads_first(html):
    soup = BeautifulSoup(html, "html.parser")
    base_index = _script_index(soup, "base_autocomplete")
    assert base_index < _script_index(soup, "filters_autocomplete")
    assert base_index < _script_index(soup, "geography_autocomplete")


def test_index_loads_base_autocomplete_before_filter_scripts(
    db_client, interface_with_dataset
):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/")

    assert response.status_code == 200
    _assert_base_autocomplete_loads_first(response.text)


def test_organization_detail_loads_base_autocomplete_before_filter_scripts(
    db_client, interface_with_dataset
):
    with patch("app.routes.interface", interface_with_dataset):
        response = db_client.get("/organization/test-org")

    assert response.status_code == 200
    _assert_base_autocomplete_loads_first(response.text)


def _search_client_with_formats(formats):
    mock_interface = Mock()
    mock_interface.search_datasets.return_value = SearchResult(
        total=0,
        results=[],
        search_after=None,
        aggregations={
            "keywords": [],
            "organizations": [],
            "publishers": [],
            "file_formats": [
                {"format": name, "count": count} for name, count in formats.items()
            ],
        },
    )
    mock_interface.count_all_datasets_in_search.return_value = 0
    mock_interface.get_organizations.return_value = []
    return mock_interface


def test_index_renders_data_files_filter(db_client):
    mock_interface = _search_client_with_formats({"CSV": 3})

    with patch("app.routes.interface", mock_interface):
        html = db_client.get("/").get_data(as_text=True)

    assert "Data Files" in html
    assert "Has a downloadable file" in html
    assert "File format" in html
    assert "CSV (3)" in html
    assert "Data Access" not in html


def test_index_checks_selected_format(db_client):
    mock_interface = _search_client_with_formats({"CSV": 3, "JSON": 1})

    with patch("app.routes.interface", mock_interface):
        html = db_client.get("/?format=CSV").get_data(as_text=True)

    soup = BeautifulSoup(html, "html.parser")
    checked = [
        box["value"]
        for box in soup.select('input[name="format"]')
        if box.has_attr("checked")
    ]
    assert checked == ["CSV"]


def test_index_filter_form_does_not_duplicate_format_as_hidden_input(db_client):
    mock_interface = _search_client_with_formats({"CSV": 3})

    with patch("app.routes.interface", mock_interface):
        html = db_client.get("/?format=CSV").get_data(as_text=True)

    soup = BeautifulSoup(html, "html.parser")
    assert not soup.select('#filter-form input[type="hidden"][name="format"]')
    assert soup.select('#filter-form input[type="checkbox"][name="format"]')


def test_index_shows_more_formats_when_over_eight(db_client):
    formats = {f"Format{index}": 20 - index for index in range(9)}
    mock_interface = _search_client_with_formats(formats)

    with patch("app.routes.interface", mock_interface):
        html = db_client.get("/").get_data(as_text=True)

    assert "Show more formats" in html
