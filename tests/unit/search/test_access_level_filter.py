from unittest.mock import patch

import pytest

from app.search.config import INDEX_NAME

LEVELS = {
    "level-public": "public",
    "level-non-public": "non-public",
    "level-restricted": "restricted public",
}


@pytest.mark.parametrize(
    "param, expected_slug",
    [
        ("public", "level-public"),
        ("non-public", "level-non-public"),
        ("restricted public", "level-restricted"),
        ("Non-Public", "level-non-public"),
    ],
)
def test_search_api_access_level_filter_matches_exact_level(
    interface, db_client, param, expected_slug
):
    client = interface.opensearch.client
    for slug, level in LEVELS.items():
        client.index(
            index=INDEX_NAME,
            id=slug,
            body={"slug": slug, "title": slug, "access_level": level},
        )
    client.indices.refresh(index=INDEX_NAME)

    with patch("app.routes.interface", interface):
        response = db_client.get("/search", query_string={"access_level": param})

    assert response.status_code == 200
    assert [row["slug"] for row in response.get_json()["results"]] == [expected_slug]
