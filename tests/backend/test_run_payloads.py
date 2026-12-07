from nautionette_backend.run_payloads import recorded_value


def test_preview_is_clipped_after_structured_redaction():
    result = recorded_value({"body": '{"api_key":"mock-secret"}', "text": "x" * 150}, limit=95)
    assert result["state"] == "truncated"
    assert result["redacted"]
    assert len(str(result["value"])) == 95
    assert "mock-secret" not in str(result["value"])
    assert "[redacted]" in str(result["value"])


def test_false_empty_null_and_large_records_are_not_mislabeled_absent():
    for value in (False, 0, "", None, {}, [], "x" * 5000):
        assert recorded_value(value) == {"state": "recorded", "value": value}
    assert recorded_value(object()) == {"state": "undecodable"}


def test_urls_and_bearer_are_masked():
    result = recorded_value(
        "GET https://user:pwd@example.test/?token=test-value Authorization: Bearer secret"
    )
    assert result == {
        "state": "redacted",
        "value": "GET https://[redacted]example.test/?token=[redacted] Authorization: Bearer [redacted]",
    }
