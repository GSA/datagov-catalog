"""Exercise negotiated search responses with the real browser HTTP cache."""

import json
from threading import Thread
from unittest.mock import Mock

import pytest
from werkzeug.serving import make_server

from app import HTML_PAGE_MAX_AGE_SECONDS, create_app
from app.search.reader import SearchResult


@pytest.fixture
def search_cache_app(monkeypatch):
    # This server exercises production cache headers without external services.
    monkeypatch.setenv("FLASK_SECRET_KEY", "search-cache-test-secret")
    monkeypatch.setenv("DATABASE_URI", "sqlite://")
    monkeypatch.delenv("SITE_URL", raising=False)
    app = create_app("production")
    app.config["TESTING"] = True
    search = Mock()
    monkeypatch.setattr("app.routes.interface.search_datasets", search)

    @app.get("/_search_cache_test")
    def search_cache_test_page():
        return "<!doctype html><title>Search cache test</title>"

    return app, search


@pytest.mark.parametrize("path", ["/search", "/api/v1/search"])
@pytest.mark.parametrize("is_htmx", [False, True])
def test_search_vary_preserves_existing_headers(search_cache_app, path, is_htmx):
    app, search = search_cache_app
    search.return_value = SearchResult(total=0, results=[], search_after=None)

    @app.after_request
    def existing_vary_header(response):
        response.vary.add("Accept-Encoding")
        return response

    headers = {"HX-Request": "true"} if is_htmx else {}
    response = app.test_client().get(path, headers=headers)

    assert response.status_code == 200
    assert "HX-Request" in response.vary
    assert "Accept-Encoding" in response.vary
    if is_htmx:
        assert response.mimetype == "text/html"
        assert response.cache_control.public
        assert response.cache_control.max_age == HTML_PAGE_MAX_AGE_SECONDS
    else:
        assert response.mimetype == "application/json"
        assert response.json["results"] == []
        assert response.cache_control.max_age is None

    unrelated = app.test_client().get("/_search_cache_test")
    assert "HX-Request" not in unrelated.vary


@pytest.fixture
def search_cache_server(search_cache_app):
    app, search = search_cache_app
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", search
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("path", ["/search", "/api/v1/search"])
@pytest.mark.parametrize("htmx_first", [True, False])
@pytest.mark.parametrize("has_results", [False, True])
def test_search_cache_keeps_html_and_json_separate(
    page, search_cache_server, path, htmx_first, has_results
):
    origin, search = search_cache_server
    datasets = (
        [
            {
                "slug": "synthetic-dataset",
                "dcat": {
                    "title": "Synthetic cache probe",
                    "description": "Only used for the cache regression test.",
                },
                "organization": {
                    "slug": "synthetic-org",
                    "name": "Synthetic organization",
                    "organization_type": "Federal Government",
                },
            }
        ]
        if has_results
        else []
    )
    search.return_value = SearchResult(
        total=len(datasets), results=datasets, search_after=None
    )
    page.goto(f"{origin}/_search_cache_test")

    # Do not use page.route(): Playwright routing disables the HTTP cache.
    responses = page.evaluate(
        """async ({path, htmxFirst}) => {
            const responses = [];
            for (const isHtmx of [htmxFirst, !htmxFirst]) {
                const response = await fetch(path, {
                    headers: isHtmx ? {'HX-Request': 'true'} : {}
                });
                const result = {
                    status: response.status,
                    type: response.headers.get('Content-Type'),
                    vary: response.headers.get('Vary'),
                    body: await response.text()
                };
                if (isHtmx) {
                    // A repeat of the same representation must use the cache.
                    // Check before requesting another variant: browsers may
                    // replace a cached variant rather than retain both.
                    const cached = await fetch(path, {headers: {'HX-Request': 'true'}});
                    result.cachedBody = await cached.text();
                }
                responses.push(result);
            }
            return responses;
        }""",
        {"path": f"{path}?q=synthetic-cache-probe", "htmxFirst": htmx_first},
    )

    html, json_response = responses if htmx_first else responses[::-1]
    assert html["status"] == json_response["status"] == 200
    assert html["type"].startswith("text/html")
    assert json_response["type"].startswith("application/json")
    assert "HX-Request" in (html["vary"] or "")
    assert "HX-Request" in (json_response["vary"] or "")
    assert html["cachedBody"] == html["body"]
    # Both representations must reach the origin, but the repeated HTML fetch
    # must use the cache. This also guards against accidentally disabling it.
    assert search.call_count == 2
    results = json.loads(json_response["body"])["results"]
    assert len(results) == len(datasets)
    if has_results:
        assert results[0]["slug"] == "synthetic-dataset"
        assert "Synthetic cache probe" in html["body"]
