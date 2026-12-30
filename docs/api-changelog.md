# Catalog API Changelog

This changelog documents consumer-facing changes to the Data.gov Catalog API.

Changes that may affect API consumers are documented here, including changes
to endpoints, request parameters, response fields, response formats,
pagination, ordering, authentication, and deprecations.

Issues that result in an entry in this changelog should be labeled
`changelog` in the GSA/data.gov issue tracker.

## Unreleased

### Added

#### Search filter by file format

**Issue:** GSA/data.gov#6614  
**Endpoints:** `GET /search`, `GET /api/v1/search`

Use the repeatable `format` parameter to return datasets that have a
distribution in the given format. For example:
`/api/v1/search?q=finance&format=CSV&format=JSON`. A dataset matches when a
distribution's declared `mediaType`, `format`, or download URL extension maps
to the requested format. Keywords and descriptions are not considered, and
multiple values match any of the formats. Combine with `has_download=true` to
require that the file itself has a `downloadURL`. Supported values: `CSV`,
`JSON`, `XML`, `Excel`, `PDF`, `ZIP`, `TIFF`, `Shapefile`, `NetCDF`, `KML`,
`GeoJSON`, `Images`, `Text`, `API`, `Other`, `Unknown`. Other values return a
validation error.

**Compatibility:** Additive. Requests without `format` are unchanged.

#### Alphabetical dataset search ordering

**Issue:** GSA/data.gov#6512  
**Endpoints:** `GET /search`, `GET /api/v1/search`

Use `sort=title` to order results A-Z by dataset title, case-insensitive.
For example: `/search?q=climate&keyword=temperature&sort=title`. Displayed
titles are unchanged. Datasets without a title appear last. Continue
pagination with the returned `after` cursor using the same query, filters,
and sort.

**Compatibility:** Additive. Existing sort options and the default
(`relevance`) are unchanged.

#### Versioned API routes under /api/v1/ namespace

**Issue:** GSA/data.gov#5610  
**Endpoints:** All API routes now available under `/api/v1/` prefix

All programmatic API routes are now versioned under the `/api/v1/` namespace
for better discoverability and future versioning. This includes:

- `GET /api/v1/search` - Dataset search
- `GET /api/v1/dataset/<slug_or_id>` - Dataset detail
- `GET /api/v1/organizations` - Organizations list
- `GET /api/v1/publishers` - Publishers list
- `GET /api/v1/keywords` - Keywords list
- `GET /api/v1/locations/search` - Locations search
- `GET /api/v1/location/<id>` - Location detail
- `GET /api/v1/harvest_record/<id>` - Harvest record detail
- `GET /api/v1/harvest_record/<id>/raw` - Harvest record raw data
- `GET /api/v1/harvest_record/<id>/transformed` - Harvest record transformed data
- `GET /api/v1/opensearch/health` - OpenSearch health status
- `GET /api/v1/stats` - Catalog statistics

**Compatibility:** Existing routes without the `/v1/` prefix remain functional
for backward compatibility and continue to work exactly as before, returning
the same responses without redirects.

### Changed

#### has_download excludes web-page-only downloads

**Issue:** GSA/data.gov#6614  
**Endpoints:** `GET /search`, `GET /api/v1/search`

`has_download=true` no longer matches datasets whose only downloads are
declared as web pages (`text/html`), about 0.8% of datasets. Downloads declared
as `application/octet-stream` or `placeholder/value` still match and are
reported under the `Unknown` format.

**Compatibility:** Narrows results for `has_download=true`.

#### Organizations list excludes organizations with no datasets

**Issue:** GSA/data.gov#5781  
**Endpoint:** `GET /api/organizations`

This endpoint now excludes organizations that have zero datasets, matching
the behavior of `/organization`. Previously it returned every organization
regardless of dataset count.

**Compatibility:** This is a potentially breaking change for API consumers
that relied on the previous response including organizations with no
datasets.
