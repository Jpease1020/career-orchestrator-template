"""Tests for Notion sync property mapping compatibility."""


def _sample_job() -> dict:
    return {
        "title": "Staff AI Engineer",
        "company": "Acme",
        "label": "APPLY",
        "score": 88,
        "source": "jobspy",
        "location": "Remote",
        "reasoning": "Strong fit for AI systems + platform delivery.",
        "url": "https://example.com/jobs/123",
        "salary_min": 180000,
        "salary_max": 220000,
        "posted_days_ago": 2,
        "applicant_count": 34,
    }


def test_build_page_properties_includes_extended_fields_by_default():
    from apps.job_engine.notion_sync import _build_page_properties

    props = _build_page_properties(_sample_job())

    assert "Name" in props
    assert "Fit" in props
    assert "Fit Notes" in props
    assert "Outreach Status" in props
    assert "Connection" in props


def test_build_page_properties_filters_to_database_schema():
    from apps.job_engine.notion_sync import _build_page_properties

    # Simulates a Notion DB that does not yet include newer optional fields.
    allowed = {
        "Name",
        "Company",
        "Label",
        "Score",
        "Location",
        "Salary",
        "Applied",
        "Referral Attempted",
        "Status",
        "Date Added",
        "Reasoning",
        "Source",
        "URL",
    }

    props = _build_page_properties(_sample_job(), allowed_props=allowed)

    assert set(props.keys()) == allowed
    assert "Fit" not in props
    assert "Fit Notes" not in props


def test_get_database_property_names_supports_legacy_database_properties():
    from apps.job_engine.notion_sync import _get_database_property_names

    class _Databases:
        @staticmethod
        def retrieve(database_id: str) -> dict:
            assert database_id == "db123"
            return {"properties": {"Name": {}, "Score": {}, "Company": {}}}

    class _Client:
        databases = _Databases()

    names = _get_database_property_names(_Client(), "db123")
    assert names == {"Name", "Score", "Company"}


def test_get_database_property_names_supports_database_data_sources_shape():
    from apps.job_engine.notion_sync import _get_database_property_names

    class _Databases:
        @staticmethod
        def retrieve(database_id: str) -> dict:
            assert database_id == "db123"
            return {"properties": None, "data_sources": [{"id": "ds456"}]}

    class _DataSources:
        @staticmethod
        def retrieve(data_source_id: str) -> dict:
            assert data_source_id == "ds456"
            return {"properties": {"Name": {}, "Label": {}, "Status": {}}}

    class _Client:
        databases = _Databases()
        data_sources = _DataSources()

    names = _get_database_property_names(_Client(), "db123")
    assert names == {"Name", "Label", "Status"}


def test_ensure_notion_db_properties_rechecks_confirmed_schema():
    from apps.job_engine.notion_sync import _ensure_notion_db_properties

    class _Databases:
        def __init__(self):
            self.retrieve_calls = 0

        def retrieve(self, database_id: str) -> dict:
            assert database_id == "db123"
            self.retrieve_calls += 1
            return {"properties": {"Name": {}, "Score": {}}}

        @staticmethod
        def update(database_id: str, properties: dict) -> dict:
            assert database_id == "db123"
            assert "Apply Priority" in properties
            return {}

    class _Client:
        def __init__(self):
            self.databases = _Databases()

    client = _Client()
    names = _ensure_notion_db_properties(client, "db123", {"Name", "Score"})

    assert names == {"Name", "Score"}


def test_ensure_notion_db_properties_updates_data_sources_when_present():
    from apps.job_engine.notion_sync import _ensure_notion_db_properties

    class _Databases:
        @staticmethod
        def retrieve(database_id: str) -> dict:
            assert database_id == "db123"
            return {"properties": None, "data_sources": [{"id": "ds456"}]}

    class _DataSources:
        def __init__(self):
            self.updated = []
            self.retrieve_calls = 0

        def update(self, data_source_id: str, properties: dict) -> dict:
            self.updated.append((data_source_id, properties))
            return {}

        def retrieve(self, data_source_id: str) -> dict:
            self.retrieve_calls += 1
            return {
                "properties": {
                    "Name": {},
                    "Apply Priority": {},
                    "Recommended Resume": {},
                }
            }

    class _Client:
        def __init__(self):
            self.databases = _Databases()
            self.data_sources = _DataSources()

    client = _Client()
    names = _ensure_notion_db_properties(client, "db123", {"Name"})

    assert client.data_sources.updated
    assert "Apply Priority" in names
    assert "Recommended Resume" in names
