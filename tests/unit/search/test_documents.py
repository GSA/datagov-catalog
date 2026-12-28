from unittest.mock import Mock

import pytest

from app.search.documents import DatasetDocument


@pytest.fixture
def sample_dataset(mock_organization):
    dataset = Mock()
    dataset.id = "dataset-1"
    dataset.slug = "dataset-1"
    dataset.dcat = {
        "title": "Dataset Title",
        "description": "Dataset description",
        "publisher": {"name": "Publisher"},
        "keyword": ["kw-1"],
        "theme": ["theme-1"],
        "identifier": "id-1",
        "distribution": [
            {"title": "CSV download"},
            {"title": "API endpoint"},
        ],
    }
    dataset.last_harvested_date = None
    dataset.translated_spatial = None
    dataset.organization = mock_organization
    dataset.popularity = 7
    dataset.harvest_record_id = None
    dataset.harvest_record = None
    return dataset


def test_dataset_to_document_has_download_when_download_url_present(sample_dataset):
    sample_dataset.dcat["distribution"].append(
        {"title": "Data file", "downloadURL": "https://example.gov/data.csv"}
    )

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["has_download"] is True


def test_dataset_to_document_has_download_false_for_access_url_only(sample_dataset):
    sample_dataset.dcat["distribution"] = [
        {"title": "API endpoint", "accessURL": "https://example.gov/api"}
    ]

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["has_download"] is False


@pytest.mark.parametrize("distribution", [None, [], "not-a-list"])
def test_dataset_to_document_has_download_false_when_distribution_missing(
    sample_dataset, distribution
):
    sample_dataset.dcat["distribution"] = distribution

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["has_download"] is False


def test_dataset_to_document_has_download_false_for_blank_download_url(
    sample_dataset,
):
    sample_dataset.dcat["distribution"] = [{"title": "Blank", "downloadURL": "   "}]

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["has_download"] is False


def test_dataset_to_document_parent_identifier_from_harvest_record(sample_dataset):
    sample_dataset.harvest_record = Mock(parent_identifier="parent-1")

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["parent_identifier"] == "parent-1"


def test_dataset_to_document_parent_identifier_none_without_harvest_record(
    sample_dataset,
):
    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["parent_identifier"] is None


def test_dataset_to_document_indexes_access_level(sample_dataset):
    sample_dataset.dcat["accessLevel"] = "restricted public"

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["access_level"] == "restricted public"


def test_dataset_to_document_lowercases_access_level(sample_dataset):
    sample_dataset.dcat["accessLevel"] = " Non-Public "

    document = DatasetDocument(sample_dataset).dataset_to_document()

    assert document["access_level"] == "non-public"


def test_dataset_to_document_missing_access_level_is_empty(sample_dataset):
    sample_dataset.dcat.pop("accessLevel", None)
    sample_dataset.dcat.pop("accessRights", None)

    document = DatasetDocument(sample_dataset).dataset_to_document()

    assert document["access_level"] == ""


def test_dataset_to_document_normalizes_access_rights(sample_dataset):
    sample_dataset.dcat["accessRights"] = "public"

    dataset_doc = DatasetDocument(sample_dataset)
    document = dataset_doc.dataset_to_document()

    assert document["access_level"] == "public"


def test_has_download_false_when_only_download_is_web_page(sample_dataset):
    sample_dataset.dcat["distribution"] = [
        {"mediaType": "text/html", "downloadURL": "https://example.gov/page"}
    ]

    document = DatasetDocument(sample_dataset).dataset_to_document()

    assert document["has_download"] is False


@pytest.mark.parametrize(
    "media_type", ["application/octet-stream", "placeholder/value"]
)
def test_has_download_true_for_unknown_download_types(sample_dataset, media_type):
    sample_dataset.dcat["distribution"] = [
        {"mediaType": media_type, "downloadURL": "https://example.gov/file"}
    ]

    document = DatasetDocument(sample_dataset).dataset_to_document()

    assert document["has_download"] is True
    assert document["downloadable_formats"] == ["Unknown"]


def test_distribution_formats_include_non_downloadable(sample_dataset):
    sample_dataset.dcat["distribution"] = [
        {"mediaType": "text/csv", "downloadURL": "https://example.gov/a.csv"},
        {"mediaType": "application/json", "accessURL": "https://example.gov/api"},
    ]

    document = DatasetDocument(sample_dataset).dataset_to_document()

    assert document["distribution_formats"] == ["CSV", "JSON"]
    assert document["downloadable_formats"] == ["CSV"]


def test_format_fields_ignore_keywords_and_description(sample_dataset):
    sample_dataset.dcat["keyword"] = ["csv"]
    sample_dataset.dcat["description"] = "Available as CSV"
    sample_dataset.dcat["distribution"] = [
        {"mediaType": "text/html", "downloadURL": "https://example.gov/page"}
    ]

    document = DatasetDocument(sample_dataset).dataset_to_document()

    assert document["distribution_formats"] == []
    assert document["downloadable_formats"] == []
