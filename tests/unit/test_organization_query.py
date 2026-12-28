from sqlalchemy.dialects import postgresql

from app.models import Dataset, Organization


def _add_empty_org(interface):
    interface.db.add(
        Organization(id="org-no-datasets", name="Empty Agency", slug="empty-agency")
    )
    interface.db.commit()


def test_ignore_empty_orgs_matches_orgs_with_datasets(interface_with_dataset):
    _add_empty_org(interface_with_dataset)
    db = interface_with_dataset.db
    expected = {
        org_id
        for (org_id,) in db.query(Dataset.organization_id).distinct()
        if org_id is not None
    }

    query = interface_with_dataset._organization_query(ignore_empty_orgs=True)

    assert {org.id for org in query.all()} == expected
    assert query.count() == len(expected)
    assert "org-no-datasets" not in expected


def test_ignore_empty_orgs_false_includes_empty_orgs(interface_with_dataset):
    _add_empty_org(interface_with_dataset)

    query = interface_with_dataset._organization_query(ignore_empty_orgs=False)

    assert "org-no-datasets" in {org.id for org in query.all()}


def test_ignore_empty_orgs_combines_with_search(interface_with_dataset):
    _add_empty_org(interface_with_dataset)

    query = interface_with_dataset._organization_query(
        search="Empty", ignore_empty_orgs=True
    )

    assert query.all() == []


def test_ignore_empty_orgs_does_not_aggregate_datasets(interface_with_dataset):
    query = interface_with_dataset._organization_query(ignore_empty_orgs=True)
    sql = str(query.statement.compile(dialect=postgresql.dialect())).upper()

    assert "EXISTS" in sql
    assert "GROUP BY" not in sql
